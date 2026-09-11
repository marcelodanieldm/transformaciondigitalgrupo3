import json
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import include, path

from core.controllers import (
	ats_controller,
	auth_controller,
	habilidad_controller,
	hotmart_controller,
	payments_controller,
	roleplay_controller,
)
from core.models import AnalysisReport, Categoria, Habilidad, User
from core.services.payment_service import validate_mp_signature


def _ok_view(request):
	return HttpResponse('ok')


core_patterns = [
	path('habilidades/', habilidad_controller.lista_habilidades, name='lista_habilidades'),
	path('login/', auth_controller.login_view, name='login'),
	path('logout/', auth_controller.logout_view, name='logout'),
	path('auth/google/', auth_controller.google_oauth_login, name='google_oauth_login'),
	path('password-reset/', _ok_view, name='password_reset'),
	path('mentoria/', _ok_view, name='mentor_ia'),
	path('api/v1/payments/create-session', payments_controller.create_payment_session, name='create_payment_session'),
]

urlpatterns = [
	path('', include((core_patterns, 'core'), namespace='core')),
]


@override_settings(ROOT_URLCONF='core.tests', ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class WebSecurityTests(TestCase):
	def test_orm_rejects_sqli_payload_for_uuid_filter(self):
		with self.assertRaises((ValueError, TypeError, ValidationError)):
			list(User.objects.filter(id="1 OR 1=1--"))

	def test_categoria_query_rejects_sqli_payload_without_500(self):
		categoria = Categoria.objects.create(nombre='Audit')
		Habilidad.objects.create(nombre='Python', descripcion='Skill', categoria=categoria, activo=True)

		response = self.client.get('/habilidades/', {'categoria': "1 OR 1=1--"})

		self.assertEqual(response.status_code, 302)
		self.assertEqual(response['Location'], '/habilidades/')

	def test_login_rejects_sqli_password_payload(self):
		User.objects.create_user(username='login_audit', email='login_audit@example.com', password='Audit12345!')

		with patch.object(auth_controller, 'render', return_value=HttpResponse('invalid login', status=200)):
			response = self.client.post('/login/', {
				'username': 'login_audit@example.com',
				'password': "' OR '1'='1",
				'action': 'login',
			})

		self.assertEqual(response.status_code, 200)
		self.assertNotIn('_auth_user_id', self.client.session)

	def test_login_and_logout_session_flow(self):
		User.objects.create_user(username='session_audit', email='session_audit@example.com', password='Audit12345!')

		response = self.client.post('/login/', {
			'username': 'session_audit@example.com',
			'password': 'Audit12345!',
			'action': 'login',
		})

		self.assertEqual(response.status_code, 302)
		self.assertIn('_auth_user_id', self.client.session)

		self.client.get('/logout/')
		self.assertIn('_auth_user_id', self.client.session)

		self.client.post('/logout/')
		self.assertNotIn('_auth_user_id', self.client.session)

	@override_settings(GOOGLE_OAUTH_CLIENT_ID='google-client.test')
	@patch('core.controllers.auth_controller.id_token.verify_oauth2_token')
	@patch('core.controllers.auth_controller.google_requests.Request')
	def test_google_oauth_login_creates_user_and_session(self, mock_google_request, mock_verify_token):
		mock_verify_token.return_value = {
			'email': 'GoogleUser@example.com',
			'email_verified': True,
			'given_name': 'Google',
			'family_name': 'User',
		}

		response = self.client.post(
			'/auth/google/',
			data=json.dumps({'credential': 'valid-token', 'next': '/mentoria/'}),
			content_type='application/json',
		)

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json(), {'ok': True, 'next': '/mentoria/'})
		self.assertIn('_auth_user_id', self.client.session)

		user = User.objects.get(email='googleuser@example.com')
		self.assertEqual(user.first_name, 'Google')
		self.assertEqual(user.last_name, 'User')
		mock_verify_token.assert_called_once()

	@override_settings(GOOGLE_OAUTH_CLIENT_ID='google-client.test')
	@patch('core.controllers.auth_controller.id_token.verify_oauth2_token')
	@patch('core.controllers.auth_controller.google_requests.Request')
	def test_google_oauth_login_rejects_unsafe_next_url(self, mock_google_request, mock_verify_token):
		mock_verify_token.return_value = {
			'email': 'safe-next@example.com',
			'email_verified': True,
		}

		response = self.client.post(
			'/auth/google/',
			data=json.dumps({'credential': 'valid-token', 'next': 'https://evil.example/phish'}),
			content_type='application/json',
		)

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json()['next'], '/mentoria/')
		self.assertIn('_auth_user_id', self.client.session)

	@override_settings(GOOGLE_OAUTH_CLIENT_ID='')
	def test_google_oauth_login_requires_client_id(self):
		response = self.client.post(
			'/auth/google/',
			data=json.dumps({'credential': 'valid-token', 'next': '/mentoria/'}),
			content_type='application/json',
		)

		self.assertEqual(response.status_code, 503)
		self.assertEqual(response.json()['error'], 'Google OAuth no configurado.')

	@override_settings(GOOGLE_OAUTH_CLIENT_ID='google-client.test')
	def test_google_oauth_login_requires_credential(self):
		response = self.client.post(
			'/auth/google/',
			data=json.dumps({'next': '/mentoria/'}),
			content_type='application/json',
		)

		self.assertEqual(response.status_code, 400)
		self.assertEqual(response.json()['error'], 'Token de Google requerido.')
		self.assertNotIn('_auth_user_id', self.client.session)

	@override_settings(GOOGLE_OAUTH_CLIENT_ID='google-client.test')
	@patch('core.controllers.auth_controller.id_token.verify_oauth2_token')
	def test_google_oauth_login_rejects_unverified_email(self, mock_verify_token):
		mock_verify_token.return_value = {
			'email': 'unverified@example.com',
			'email_verified': False,
		}

		response = self.client.post(
			'/auth/google/',
			data=json.dumps({'credential': 'valid-token', 'next': '/mentoria/'}),
			content_type='application/json',
		)

		self.assertEqual(response.status_code, 400)
		self.assertEqual(response.json()['error'], 'El email de Google no está verificado.')
		self.assertFalse(User.objects.filter(email='unverified@example.com').exists())

	@override_settings(GOOGLE_OAUTH_CLIENT_ID='google-client.test')
	@patch('core.controllers.auth_controller.id_token.verify_oauth2_token', side_effect=ValueError)
	def test_google_oauth_login_rejects_invalid_token(self, mock_verify_token):
		response = self.client.post(
			'/auth/google/',
			data=json.dumps({'credential': 'invalid-token', 'next': '/mentoria/'}),
			content_type='application/json',
		)

		self.assertEqual(response.status_code, 400)
		self.assertEqual(response.json()['error'], 'Token de Google inválido.')
		self.assertNotIn('_auth_user_id', self.client.session)

	@override_settings(GOOGLE_OAUTH_CLIENT_ID='google-client.test')
	def test_login_template_renders_google_button_when_configured(self):
		response = self.client.get('/login/')

		self.assertContains(response, 'https://accounts.google.com/gsi/client')
		self.assertContains(response, 'g-login-btn')
		self.assertContains(response, 'g-register-btn')

	@override_settings(GOOGLE_OAUTH_CLIENT_ID='')
	def test_login_template_hides_google_button_when_not_configured(self):
		response = self.client.get('/login/')

		self.assertNotContains(response, 'https://accounts.google.com/gsi/client')
		self.assertNotContains(response, 'g-login-btn')
		self.assertNotContains(response, 'g-register-btn')

	def test_payment_api_enforces_csrf(self):
		user = User.objects.create_user(username='csrf_audit', email='csrf_audit@example.com', password='Audit12345!')
		client = Client(enforce_csrf_checks=True)
		client.force_login(user)

		response = client.post(
			'/api/v1/payments/create-session',
			data=json.dumps({'pasarela': 'stripe'}),
			content_type='application/json',
		)

		self.assertEqual(response.status_code, 403)

	def test_ats_report_requires_owner_or_session(self):
		owner = User.objects.create_user(username='audit_owner', email='audit_owner@example.com', password='Audit12345!')
		intruder = User.objects.create_user(username='audit_intruder', email='audit_intruder@example.com', password='Audit12345!')
		report = AnalysisReport.objects.create(user=owner, cv_raw_text='cv', free_content={}, paid_content={})
		request = RequestFactory().get('/')
		request.user = intruder
		request.session = {}

		with self.assertRaises(PermissionDenied):
			ats_controller._get_authorized_report(request, report.id)

	def test_ats_success_url_does_not_confirm_payment(self):
		report = AnalysisReport.objects.create(cv_raw_text='cv', free_content={}, paid_content={})
		request = RequestFactory().get(
			f'/ats-evaluator/checkout/{report.id}/success/mercadopago/?payment_id=fake&status=approved'
		)
		request.user = type('Anonymous', (), {'is_staff': False, 'is_authenticated': False})()
		request.session = {'ats_report_ids': [str(report.id)]}

		with patch.object(ats_controller.messages, 'info'), patch.object(ats_controller, 'redirect'):
			ats_controller.ats_payment_success(request, report.id, 'mercadopago')

		report.refresh_from_db()
		self.assertFalse(report.is_paid)

	def test_pdf_upload_limits_size_and_content(self):
		big_pdf = SimpleUploadedFile(
			'cv.pdf',
			b'%PDF-' + b'a' * (ats_controller.MAX_CV_UPLOAD_BYTES + 1),
			content_type='application/pdf',
		)
		fake_pdf = SimpleUploadedFile('cv.pdf', b'not a pdf', content_type='application/pdf')

		self.assertEqual(ats_controller._validate_pdf_upload(big_pdf), 'El PDF no puede superar los 5 MB.')
		self.assertEqual(ats_controller._validate_pdf_upload(fake_pdf), 'El archivo no parece ser un PDF válido.')

	def test_authenticated_endpoints_are_not_csrf_exempt(self):
		checks = {
			'create_payment_session': payments_controller.create_payment_session,
			'create_portal_session': payments_controller.create_portal_session,
			'roleplay_start_session': roleplay_controller.roleplay_start_session,
			'roleplay_send_message': roleplay_controller.roleplay_send_message,
			'roleplay_update_user_role': roleplay_controller.roleplay_update_user_role,
			'roleplay_regenerate_scenario': roleplay_controller.roleplay_regenerate_scenario,
		}

		unsafe = [name for name, view in checks.items() if getattr(view, 'csrf_exempt', False)]
		self.assertEqual(unsafe, [])

	def test_webhooks_fail_closed_without_unsafe_query_tokens(self):
		request = RequestFactory().post(
			'/webhooks/mercadopago/',
			data=json.dumps({'id': 'evt'}),
			content_type='application/json',
		)
		request.META['HTTP_X_SIGNATURE'] = 'ts=1,v1=fake'
		request.META['HTTP_X_REQUEST_ID'] = 'request'

		with override_settings(MP_WEBHOOK_SECRET=''):
			self.assertFalse(validate_mp_signature(request))

		request = RequestFactory().post(
			'/api/webhooks/hotmart/?hottok=secret',
			data=json.dumps({'event': 'PURCHASE_APPROVED'}),
			content_type='application/json',
		)
		with override_settings(HOTMART_WEBHOOK_TOKEN='secret'):
			self.assertFalse(hotmart_controller._validate_token(request))
