import json
import os
import sys
import tempfile
import types
import uuid
from io import BytesIO
from unittest.mock import patch

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'skillsforit.settings')

import django
from django.core.exceptions import ValidationError
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import Client, RequestFactory, override_settings
from django.urls import include, path

django.setup()

from core.controllers import ats_controller, auth_controller, habilidad_controller, hotmart_controller, payments_controller, roleplay_controller
from core.models import AnalysisReport, Categoria, Habilidad, User
from core.services.payment_service import validate_mp_signature


def result(name, ok, detail):
	status = 'PASS' if ok else 'FAIL'
	print(f'{status} | {name} | {detail}')


def make_request(path='/', method='get', user=None, data=None):
	factory = RequestFactory()
	request = getattr(factory, method)(path, data=data or {})
	request.user = user
	request.session = {}
	return request


def test_sqli_orm_filter():
	payload = "1 OR 1=1--"
	try:
		list(User.objects.filter(id=payload))
	except (ValueError, TypeError, ValidationError):
		result('SQLi ORM integer filter', True, 'payload rechazado antes de construir SQL peligroso')
		return
	result('SQLi ORM integer filter', False, 'payload no fue rechazado')


def test_ats_report_authorization():
	suffix = uuid.uuid4().hex[:8]
	owner = User.objects.create_user(username=f'audit_owner_{suffix}', email=f'audit_owner_{suffix}@example.com', password='Audit12345!')
	intruder = User.objects.create_user(username=f'audit_intruder_{suffix}', email=f'audit_intruder_{suffix}@example.com', password='Audit12345!')
	report = AnalysisReport.objects.create(user=owner, cv_raw_text='cv', free_content={}, paid_content={})
	request = make_request(user=intruder)
	try:
		ats_controller._get_authorized_report(request, report.id)
	except PermissionDenied:
		result('URL authorization ATS report', True, 'otro usuario recibe PermissionDenied')
		return
	result('URL authorization ATS report', False, 'otro usuario pudo acceder por UUID')


def test_ats_success_does_not_confirm_payment():
	report = AnalysisReport.objects.create(cv_raw_text='cv', free_content={}, paid_content={})
	request = make_request(
		f'/ats-evaluator/checkout/{report.id}/success/mercadopago/?payment_id=fake&status=approved',
		user=type('Anonymous', (), {'is_staff': False, 'is_authenticated': False})(),
	)
	request.session = {'ats_report_ids': [str(report.id)]}
	with patch.object(ats_controller.messages, 'info'), patch.object(ats_controller, 'redirect') as redirect_mock:
		ats_controller.ats_payment_success(request, report.id, 'mercadopago')
	report.refresh_from_db()
	result(
		'ATS payment callback bypass',
		not report.is_paid and redirect_mock.called,
		f'is_paid={report.is_paid}; retorno no confirma pago',
	)


def test_upload_size_limit():
	big_pdf = SimpleUploadedFile('cv.pdf', b'%PDF-' + b'a' * (ats_controller.MAX_CV_UPLOAD_BYTES + 1), content_type='application/pdf')
	factory = RequestFactory()
	request = factory.post('/ats-evaluator/', {'cv': big_pdf})
	request.user = type('Anonymous', (), {'is_authenticated': False})()
	request.session = {}
	with patch.object(ats_controller.messages, 'error') as error_mock, patch.object(ats_controller, 'render'):
		ats_controller.ats_evaluator(request)
	result('PDF upload limit', error_mock.called, 'archivo mayor a 5 MB rechazado')


def test_csrf_flags():
	checks = {
		'create_payment_session': payments_controller.create_payment_session,
		'create_portal_session': payments_controller.create_portal_session,
		'roleplay_start_session': roleplay_controller.roleplay_start_session,
		'roleplay_send_message': roleplay_controller.roleplay_send_message,
		'roleplay_update_user_role': roleplay_controller.roleplay_update_user_role,
		'roleplay_regenerate_scenario': roleplay_controller.roleplay_regenerate_scenario,
	}
	unsafe = [name for name, view in checks.items() if getattr(view, 'csrf_exempt', False)]
	result('CSRF authenticated endpoints', not unsafe, f'csrf_exempt pendientes={unsafe}')


def test_webhook_fail_closed():
	request = RequestFactory().post('/webhooks/mercadopago/', data=json.dumps({'id': 'evt'}), content_type='application/json')
	request.META['HTTP_X_SIGNATURE'] = 'ts=1,v1=fake'
	request.META['HTTP_X_REQUEST_ID'] = 'request'
	with override_settings(MP_WEBHOOK_SECRET=''):
		result('MP webhook missing secret', validate_mp_signature(request) is False, 'sin secreto falla cerrado')

	request = RequestFactory().post('/api/webhooks/hotmart/?hottok=secret', data=json.dumps({'event': 'PURCHASE_APPROVED'}), content_type='application/json')
	with override_settings(HOTMART_WEBHOOK_TOKEN='secret'):
		result('Hotmart token in URL', hotmart_controller._validate_token(request) is False, 'query string no autentica')


def install_test_urlconf():
	def ok_view(request):
		return HttpResponse('ok')

	core_patterns = [
		path('habilidades/', habilidad_controller.lista_habilidades, name='lista_habilidades'),
		path('login/', auth_controller.login_view, name='login'),
		path('logout/', auth_controller.logout_view, name='logout'),
		path('mentoria/', ok_view, name='mentor_ia'),
		path('api/v1/payments/create-session', payments_controller.create_payment_session, name='create_payment_session'),
	]
	module = types.ModuleType('security_audit_urlconf')
	module.urlpatterns = [
		path('', include((core_patterns, 'core'), namespace='core')),
	]
	sys.modules[module.__name__] = module
	return module.__name__


def test_url_sqli_payload():
	suffix = uuid.uuid4().hex[:8]
	categoria = Categoria.objects.create(nombre=f'Audit {suffix}')
	Habilidad.objects.create(nombre=f'Python {suffix}', descripcion='Skill', categoria=categoria, activo=True)
	client = Client(raise_request_exception=False)
	response = client.get('/habilidades/', {'categoria': "1 OR 1=1--"})
	result(
		'URL SQLi categoria parameter',
		response.status_code < 500,
		f'status={response.status_code}; no debe producir error 500 ante payload malicioso',
	)


def test_login_logout_sessions():
	suffix = uuid.uuid4().hex[:8]
	email = f'login_audit_{suffix}@example.com'
	User.objects.create_user(username=f'login_audit_{suffix}', email=email, password='Audit12345!')
	client = Client(raise_request_exception=False)
	with patch.object(auth_controller, 'render') as render_mock:
		render_mock.return_value = HttpResponse('invalid login', status=200)
		bad = client.post('/login/', {'username': email, 'password': "' OR '1'='1", 'action': 'login'})
		bad_auth = '_auth_user_id' in client.session
	good = client.post('/login/', {'username': email, 'password': 'Audit12345!', 'action': 'login'})
	good_auth = '_auth_user_id' in client.session
	client.get('/logout/')
	still_auth_after_get = '_auth_user_id' in client.session
	client.post('/logout/')
	logged_out_after_post = '_auth_user_id' not in client.session
	result('Login SQLi password payload', not bad_auth and bad.status_code in (200, 302), f'status={bad.status_code}; authenticated={bad_auth}')
	result('Login valid credentials', good_auth and good.status_code == 302, f'status={good.status_code}; authenticated={good_auth}')
	result('Logout GET does not destroy session', still_auth_after_get, f'authenticated_after_get={still_auth_after_get}')
	result('Logout POST destroys session', logged_out_after_post, f'logged_out_after_post={logged_out_after_post}')


def test_csrf_http_enforced():
	suffix = uuid.uuid4().hex[:8]
	user = User.objects.create_user(username=f'csrf_audit_{suffix}', email=f'csrf_audit_{suffix}@example.com', password='Audit12345!')
	client = Client(enforce_csrf_checks=True)
	client.force_login(user)
	response = client.post('/api/v1/payments/create-session', data=json.dumps({'pasarela': 'stripe'}), content_type='application/json')
	result('CSRF enforced on payment API', response.status_code == 403, f'status={response.status_code}')


def main():
	urlconf = install_test_urlconf()
	with override_settings(ROOT_URLCONF=urlconf, ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1']):
		test_sqli_orm_filter()
		test_url_sqli_payload()
		test_login_logout_sessions()
		test_csrf_http_enforced()
		test_ats_report_authorization()
		test_ats_success_does_not_confirm_payment()
		test_upload_size_limit()
		test_csrf_flags()
		test_webhook_fail_closed()


if __name__ == '__main__':
	main()
