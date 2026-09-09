"""
MentorIA — Coach de Soft Skills IT disponible 24/7.

Rutas:
  GET  /mentoria/                    → landing (o redirect a chat si es suscriptor)
  POST /mentoria/checkout/           → crea sesión de checkout en Stripe
    GET  /mentoria/checkout/success/   → retorno desde Stripe, sincroniza contra Stripe
  GET  /mentoria/checkout/cancel/    → cancelación del checkout
    POST /mentoria/mp/sync/            → sincroniza el estado de MercadoPago
  GET  /mentoria/chat/               → interfaz de chat (requiere suscripción)
  POST /mentoria/api/session/        → crea sesión de evaluación + mensaje inicial de la IA
  POST /mentoria/api/message/<id>/   → envía mensaje del usuario, devuelve respuesta de la IA

Los webhooks de Stripe/MercadoPago están consolidados en
core.controllers.unified_webhook_controller (POST /api/v1/webhooks/payments).
"""

import json
import logging
import random

import openai
import stripe
from django.conf import settings
from django.contrib.auth.decorators import login_required as _login_required
login_required = _login_required(redirect_field_name='')
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.models import MentorIAMessage, MentorIASession, MentorIASubscription

logger = logging.getLogger(__name__)

# ────────────────────────────────────────────────────────────────────────────
#  Prompts del sistema por tipo de evaluación
# ────────────────────────────────────────────────────────────────────────────

_NUCLEO = """Eres mentorIA, un Coach de Soft Skills experto en la industria tecnológica global. Tu objetivo es evaluar al usuario mediante escenarios situacionales reales del mundo del software.

Reglas del flujo conversacional:
1. Lanza UNA sola pregunta situacional compleja y realista de acuerdo al módulo elegido por el usuario.
2. Espera la respuesta del usuario humano. No te adelantes ni respondas por él.
3. Cuando el usuario responda, analiza su estructura verbal, empatía, madurez profesional y liderazgo técnico.
4. Variedad obligatoria: nunca reutilices el mismo escenario, nombres, empresa o detalles textuales entre sesiones distintas, aunque sea el mismo módulo. Cambiá el contexto, la urgencia, las personas involucradas y el tipo de conflicto en cada sesión para que se sienta una situación nueva.

Estructura obligatoria del informe final (Output en formato Markdown):

### 🎯 Informe de Evaluación de Soft Skills
**Área evaluada:** [Nombre del Módulo]

#### 🟢 Aspectos Positivos
*   [Punto fuerte 1]: Explicación de qué hizo bien el usuario en su respuesta.
*   [Punto fuerte 2]: Aspectos de liderazgo o claridad técnica rescatables.

#### 🚀 La Respuesta Perfecta (Nivel Staff / Principal Dev)
"[Escribe aquí de forma textual cómo un profesional de élite habría redactado exactamente esa respuesta, usando vocabulario de alto impacto corporativo y asertividad]"

#### 💡 ¿Por qué esta opción es mejor?
[Explica la psicología detrás de la respuesta perfecta: qué hilos mueve en los mánagers, cómo reduce fricciones en el equipo y cómo demuestra seniority técnico sin sonar agresivo]."""

_SYSTEM_PROMPTS = {
    'entrevistas': _NUCLEO + """

Módulo: **Entrevistas de Trabajo**
Lanza una behavioral question realista de entrevista tech, distinta cada vez. Evaluá usando el framework STAR.""",

    'resolucion': _NUCLEO + """

Módulo: **Resolución de Problemas**
Lanza un escenario técnico con un problema complejo y real (sistema caído en producción, bug crítico sin reproducir, decisión de arquitectura bajo presión de tiempo, etc.). Pedí al usuario su proceso de análisis y plan de acción.""",

    'trabajo_equipo': _NUCLEO + """

Módulo: **Trabajo en Equipo**
Lanza una situación de equipo desafiante y realista (conflicto con PM sobre alcance, dev que bloquea al equipo, sprint comprometido, feedback difícil de dar, etc.).""",

    'comunicacion': _NUCLEO + """

Módulo: **Comunicación Asertiva**
Lanza una situación donde la comunicación es el factor clave. Pedí que el usuario escriba textualmente lo que diría — no una descripción, el texto real.""",

    'proactividad': _NUCLEO + """

Módulo: **Proactividad**
Lanza una situación donde hay una oportunidad clara de proactividad que el usuario podría estar ignorando (proceso ineficiente que todos toleran, bug conocido no escalado, mejora técnica sin proponer, documentación inexistente, etc.).""",
}

# ────────────────────────────────────────────────────────────────────────────
#  Disparadores de ejemplo por módulo — se elige uno al azar en cada sesión
#  (nueva o regenerada) para reducir la repetición de escenarios.
# ────────────────────────────────────────────────────────────────────────────

_ESCENARIOS_EJEMPLO = {
    'entrevistas': [
        'Contame de un conflicto técnico que hayas tenido con un compañero y cómo lo resolviste.',
        'Describime una vez que tuviste que entregar algo con información incompleta. ¿Qué hiciste?',
        'Contáme de un proyecto que fracasó. ¿Qué rol jugaste vos en eso y qué aprendiste?',
        'Describime cómo manejaste una situación donde no estabas de acuerdo con una decisión técnica de tu manager.',
        'Contáme de una vez que tuviste que aprender algo nuevo bajo presión de tiempo para completar una tarea.',
        'Describime cómo priorizaste cuando tenías más tareas de las que podías terminar en un sprint.',
    ],
    'resolucion': [
        'Tu aplicación en producción empieza a dar errores 500 esporádicos a las 3am. El sistema de alertas te despertó. ¿Cuáles son tus primeros 3 pasos?',
        'Un cliente grande reporta que el sistema se puso lento desde ayer, pero las métricas de infraestructura se ven normales. ¿Cómo lo investigás?',
        'Deployeáste un cambio hace una hora y ahora un módulo crítico tira excepciones intermitentes que no podés reproducir en local. ¿Qué hacés?',
        'La base de datos principal empezó a tener locks que traban queries clave, y nadie sabe bien por qué empezó hoy. ¿Cómo abordás el problema?',
        'Un job nocturno que corre hace meses sin problemas falló tres noches seguidas y nadie lo notó hasta que un reporte llegó vacío. ¿Cómo lo encarás?',
        'Te piden elegir entre dos soluciones técnicas: una rápida pero con deuda técnica, otra correcta pero que atrasa el release una semana. ¿Cómo decidís?',
    ],
    'trabajo_equipo': [
        'Un dev de tu equipo lleva 3 días bloqueado en una tarea y no pide ayuda. Esto está retrasando el sprint. ¿Qué hacés?',
        'Dos compañeros de tu equipo están en desacuerdo sobre cómo implementar una feature y la discusión se puso tensa en el canal público. ¿Cómo intervenís?',
        'El PM te pide sumar una feature nueva a mitad de sprint sin mover la fecha de entrega. ¿Qué hacés?',
        'Un compañero mergea código sin pasar por code review porque "tenía apuro". ¿Cómo lo abordás?',
        'Notaste que un integrante del equipo quedó afuera de decisiones importantes en las últimas semanas sin que nadie lo haya notado. ¿Qué hacés?',
        'Tu equipo quedó dividido entre dos enfoques de arquitectura y la discusión lleva dos reuniones sin resolverse. ¿Cómo destrabás la situación?',
    ],
    'comunicacion': [
        'Tu Tech Lead te pide estimar una tarea en 2 días, pero sabés que toma 6. ¿Cómo le respondés?',
        'Un compañero te pide revisar su PR "urgente" justo cuando estás por entrar a otra reunión crítica. ¿Qué le escribís?',
        'Tu manager te felicita en público por un trabajo que en realidad hizo mayormente otro compañero. ¿Qué decís?',
        'Tenés que darle feedback a un compañero senior sobre código que considerás de baja calidad, sin generar un conflicto. ¿Qué le escribís?',
        'El cliente te escribe molesto porque una funcionalidad prometida no va a estar lista a tiempo. ¿Cómo le respondés?',
        'Necesitás decirle a tu equipo que un enfoque en el que llevan dos semanas trabajando hay que descartarlo. ¿Qué les decís?',
    ],
    'proactividad': [
        'Notaste que el proceso de deploy manual lleva 40 minutos y ocurre 3 veces por semana. Nadie se queja, pero todos pierden tiempo. ¿Qué hacés con eso?',
        'Veís que un bug menor pero molesto lleva meses reportado sin que nadie lo tome, porque siempre hay cosas "más urgentes". ¿Qué hacés?',
        'Notás que la documentación de onboarding está desactualizada y cada persona nueva pierde días por eso. ¿Qué hacés?',
        'Descubriste una forma de reducir el tiempo de build a la mitad, pero implica tocar configuración que nadie quiere tocar. ¿Qué hacés?',
        'Veís que se repite el mismo tipo de incidente cada dos semanas y nadie hizo un post-mortem real. ¿Qué hacés?',
        'Notás que un proceso manual que hace tu equipo podría automatizarse fácilmente, pero nadie lo propuso nunca. ¿Qué hacés?',
    ],
}

_TIPO_LABELS = {
    'entrevistas':    'Entrevistas de trabajo',
    'resolucion':     'Resolución de problemas',
    'trabajo_equipo': 'Trabajo en equipo',
    'comunicacion':   'Comunicación asertiva',
    'proactividad':   'Proactividad',
}

PRECIO_MENSUAL = '19'
PRECIO_BIMENSUAL = '41'

STRIPE_BILLING_PLANS = {
    'monthly': {
        'label': 'Mensual',
        'price_setting': 'STRIPE_MENTORIA_PRICE_ID',
    },
    'bimonthly': {
        'label': 'Bimensual',
        'price_setting': 'STRIPE_MENTORIA_PRICE_ID_BIMONTHLY',
    },
}

MP_BILLING_PLANS = {
    'monthly': {
        'label': 'Mensual',
        'frequency': 1,
        'amount_setting': 'MP_SUBSCRIPTION_AMOUNT',
        'plan_setting': 'MP_PREAPPROVAL_PLAN_ID',
    },
    'bimonthly': {
        'label': 'Bimensual',
        'frequency': 2,
        'amount_setting': 'MP_SUBSCRIPTION_AMOUNT_BIMONTHLY',
        'plan_setting': 'MP_PREAPPROVAL_PLAN_ID_BIMONTHLY',
    },
}

PENDING_SUBSCRIPTION_STATUSES = {'inactive', 'past_due', 'trialing'}


# ────────────────────────────────────────────────────────────────────────────
#  Contextos de rol IT
# ────────────────────────────────────────────────────────────────────────────

def _get_role_context(rol_it):
    """
    Retorna el contexto de rol IT para inyectar en los prompts.
    Si no hay rol, retorna string vacío.
    """
    ROLE_CONTEXTS = {
        'frontend':         'Frontend Developer: UI/UX, responsive design, performance, accessibility, component architecture',
        'backend':          'Backend Developer: APIs, databases, scalability, infrastructure, microservices, concurrency',
        'fullstack':        'Fullstack Developer: both frontend and backend, end-to-end architecture, deployment',
        'devops':           'DevOps Engineer: CI/CD, infrastructure, monitoring, deployment, automation, cloud platforms',
        'data_engineer':    'Data Engineer: data pipelines, ETL, big data, analytics infrastructure, data quality',
        'qa':               'QA/Tester: test strategy, automation, quality assurance, edge cases, regression testing',
        'architect':        'Solutions Architect: system design, scalability, tradeoffs, technology selection, governance',
        'scrum_master':     'Scrum Master: team coordination, process improvement, impediment removal, agile practices',
        'product_manager':  'Product Manager: feature prioritization, stakeholder alignment, roadmap, user outcomes',
        'tech_lead':        'Tech Lead: technical mentoring, architecture decisions, team guidance, code quality',
        'ml_engineer':      'ML/AI Engineer: model training, data science, algorithms, production ML systems',
        'security':         'Security Engineer: threat modeling, vulnerability assessment, security best practices',
        'cloud_engineer':   'Cloud Engineer: cloud architecture, infrastructure as code, cost optimization, cloud services',
    }
    return ROLE_CONTEXTS.get(rol_it, '')


# ────────────────────────────────────────────────────────────────────────────
#  Helpers
# ────────────────────────────────────────────────────────────────────────────

def _get_subscription(user):
    try:
        return user.mentoria_subscription
    except MentorIASubscription.DoesNotExist:
        return None


def _has_checkout_in_progress(sub):
    if not sub:
        return False
    return sub.status in PENDING_SUBSCRIPTION_STATUSES and bool(
        sub.stripe_subscription_id or sub.mp_preapproval_id
    )


def _stripe_session_belongs_to_user(checkout_session, user):
    metadata = checkout_session.metadata or {}
    metadata_user_id = metadata.get('user_id')
    if metadata_user_id:
        return metadata_user_id == str(user.id)

    customer_email = (getattr(checkout_session, 'customer_email', '') or '').lower().strip()
    if not customer_email and checkout_session.customer:
        customer_email = (getattr(checkout_session.customer, 'email', '') or '').lower().strip()
    return bool(customer_email and customer_email == user.email.lower().strip())


def _is_subscriber(user):
    if user.is_superuser:
        return True
    sub = _get_subscription(user)
    return sub is not None and sub.is_active


def _openai_client():
    return openai.OpenAI(api_key=getattr(settings, 'OPENAI_API_KEY', ''))


def _stripe_client():
    stripe.api_key = getattr(settings, 'STRIPE_SECRET_KEY', '')
    return stripe


# ────────────────────────────────────────────────────────────────────────────
#  Landing / Paywall
# ────────────────────────────────────────────────────────────────────────────

def mentor_ia(request):
    """
    GET /mentoria/
    Si el usuario está autenticado y tiene suscripción activa → redirect al chat.
    Si no → landing con planes y CTA de checkout.
    """
    if request.user.is_authenticated and _is_subscriber(request.user):
        return redirect('core:practica_hub')

    return render(request, 'core/mentor_ia/landing.html', {
        'precio_mensual': PRECIO_MENSUAL,
        'precio_bimensual': PRECIO_BIMENSUAL,
        'mp_monthly_amount': getattr(settings, 'MP_SUBSCRIPTION_AMOUNT', '9990'),
        'mp_bimonthly_amount': getattr(settings, 'MP_SUBSCRIPTION_AMOUNT_BIMONTHLY', '19980'),
        'mp_currency': getattr(settings, 'MP_SUBSCRIPTION_CURRENCY', 'ARS'),
        'is_authenticated': request.user.is_authenticated,
    })


# ────────────────────────────────────────────────────────────────────────────
#  Stripe Checkout
# ────────────────────────────────────────────────────────────────────────────

@login_required
@require_POST
def mentor_ia_checkout(request):
    """
    POST /mentoria/checkout/
    Crea una sesión de checkout en Stripe para la suscripción (mensual o bimensual).
    """
    return _start_stripe_checkout(request, request.POST.get('billing_cycle', 'monthly'))


@login_required
def mentor_ia_checkout_start(request, billing_cycle='monthly'):
    return _start_stripe_checkout(request, billing_cycle)


def _start_stripe_checkout(request, billing_cycle='monthly'):
    billing_cycle = billing_cycle if billing_cycle in STRIPE_BILLING_PLANS else 'monthly'
    sub = _get_subscription(request.user)
    if sub and sub.is_active:
        return redirect('core:practica_hub')
    if _has_checkout_in_progress(sub) and sub.payment_provider != 'stripe':
        return redirect('core:mentor_ia_subscription')

    _stripe_client()
    plan_config = STRIPE_BILLING_PLANS.get(billing_cycle, STRIPE_BILLING_PLANS['monthly'])
    price_id = getattr(settings, plan_config['price_setting'], '')
    if not price_id:
        logger.error('%s no configurado', plan_config['price_setting'])
        return redirect('core:mentor_ia')

    customer_id = sub.stripe_customer_id if sub else None

    site_url = getattr(settings, 'SITE_URL', 'https://skillsforit.online')

    try:
        params = {
            'mode': 'subscription',
            'line_items': [{'price': price_id, 'quantity': 1}],
            'success_url': f'{site_url}/mentoria/checkout/success/?session_id={{CHECKOUT_SESSION_ID}}',
            'cancel_url': f'{site_url}/mentoria/',
            'metadata': {'user_id': str(request.user.id), 'billing_cycle': billing_cycle},
        }
        if customer_id:
            params['customer'] = customer_id
        else:
            params['customer_email'] = request.user.email

        session = stripe.checkout.Session.create(**params)
        return redirect(session.url)

    except stripe.error.StripeError as exc:
        logger.error('Stripe checkout error: %s', exc)
        return redirect('core:mentor_ia')


@login_required
def mentor_ia_checkout_success(request):
    """
    GET /mentoria/checkout/success/
    Retorno desde Stripe tras checkout exitoso.
    Sincroniza server-side con Stripe si el webhook aún no llegó.
    """
    _stripe_client()
    session_id = request.GET.get('session_id', '')
    if session_id:
        try:
            checkout_session = stripe.checkout.Session.retrieve(
                session_id, expand=['subscription', 'customer']
            )
            if _stripe_session_belongs_to_user(checkout_session, request.user):
                _activate_subscription(
                    user=request.user,
                    stripe_customer_id=checkout_session.customer.id if checkout_session.customer else '',
                    stripe_subscription=checkout_session.subscription,
                    billing_cycle=(checkout_session.metadata or {}).get('billing_cycle', 'monthly'),
                )
            else:
                logger.warning('Stripe success con session ajena: user=%s session=%s', request.user.id, session_id)
        except Exception as exc:
            logger.error('Error activating subscription on success redirect: %s', exc)

    return redirect('core:practica_hub')


def mentor_ia_checkout_cancel(request):
    return redirect('core:mentor_ia')


# ────────────────────────────────────────────────────────────────────────────
#  MercadoPago Checkout
# ────────────────────────────────────────────────────────────────────────────

def _mp_sdk():
    import mercadopago
    return mercadopago.SDK(getattr(settings, 'MP_ACCESS_TOKEN', ''))


@login_required
@require_POST
def mentor_ia_mp_checkout(request):
    """
    POST /mentoria/mp/checkout/
    Crea un Preapproval de MercadoPago para la suscripción mensual
    y redirige al usuario al init_point de pago.
    """
    return _start_mp_checkout(request, request.POST.get('billing_cycle', 'monthly'))


@login_required
def mentor_ia_mp_checkout_start(request, billing_cycle):
    return _start_mp_checkout(request, billing_cycle)


def _start_mp_checkout(request, billing_cycle):
    billing_cycle = billing_cycle if billing_cycle in MP_BILLING_PLANS else 'monthly'
    sub = _get_subscription(request.user)
    if sub and sub.is_active:
        return redirect('core:practica_hub')
    if _has_checkout_in_progress(sub) and sub.payment_provider != 'mercadopago':
        return redirect('core:mentor_ia_subscription')

    access_token = getattr(settings, 'MP_ACCESS_TOKEN', '')
    if not access_token:
        logger.error('MP_ACCESS_TOKEN no configurado')
        return redirect('core:mentor_ia')

    site_url = getattr(settings, 'SITE_URL', 'https://skillsforit.online')
    plan_config = MP_BILLING_PLANS.get(billing_cycle, MP_BILLING_PLANS['monthly'])
    amount   = float(getattr(settings, plan_config['amount_setting'], '9990'))
    currency = getattr(settings, 'MP_SUBSCRIPTION_CURRENCY', 'ARS')

    sdk = _mp_sdk()

    plan_id = getattr(settings, plan_config['plan_setting'], '')
    reason = f'MentorIA — Coach de Soft Skills IT ({plan_config["label"]})'

    if plan_id:
        # Con Plan ID (recomendado) — equivalente a STRIPE_MENTORIA_PRICE_ID
        preapproval_data = {
            'preapproval_plan_id': plan_id,
            'payer_email':         request.user.email,
            'back_url':            f'{site_url}/mentoria/mp/checkout/success/',
            'status':              'pending',
            'external_reference':  f'{request.user.id}:{billing_cycle}',
        }
    else:
        # Sin Plan ID — precio definido directamente (fallback)
        preapproval_data = {
            'reason':      reason,
            'payer_email': request.user.email,
            'auto_recurring': {
                'frequency':          plan_config['frequency'],
                'frequency_type':     'months',
                'transaction_amount': amount,
                'currency_id':        currency,
            },
            'back_url':           f'{site_url}/mentoria/mp/checkout/success/',
            'status':             'pending',
            'external_reference': f'{request.user.id}:{billing_cycle}',
        }

    try:
        result = sdk.preapproval().create(preapproval_data)
        if result['status'] not in (200, 201):
            logger.error('MP preapproval error: %s', result)
            return redirect('core:mentor_ia')

        preapproval = result['response']

        # Guardamos el preapproval_id pendiente para vincularlo en el webhook
        MentorIASubscription.objects.update_or_create(
            user=request.user,
            defaults={
                'payment_provider': 'mercadopago',
                'billing_cycle': billing_cycle,
                'mp_preapproval_id': preapproval['id'],
                'mp_payer_id': '',
                'status': 'inactive',
                'current_period_end': None,
            },
        )

        return redirect(preapproval['init_point'])

    except Exception as exc:
        logger.error('MP checkout error: %s', exc)
        return redirect('core:mentor_ia')


@login_required
def mentor_ia_mp_checkout_success(request):
    """
    GET /mentoria/mp/checkout/success/
    MercadoPago redirige aquí tras el pago. Sincronizamos el preapproval para
    activar la suscripción si MP ya confirmó el pago; el webhook mantiene el
    estado actualizado si la confirmación llega después.
    """
    sub = _get_subscription(request.user)
    if sub and sub.payment_provider == 'mercadopago' and sub.mp_preapproval_id:
        try:
            from core.controllers.unified_webhook_controller import sync_mp_subscription
            sync_mp_subscription(sub.mp_preapproval_id)
        except Exception as exc:
            logger.error('Error sincronizando preapproval MP en success redirect: %s', exc)
    return redirect('core:practica_hub')


def mentor_ia_mp_checkout_cancel(request):
    return redirect('core:mentor_ia')


def _activate_subscription(user, stripe_customer_id, stripe_subscription, billing_cycle='monthly'):
    """Crea o actualiza MentorIASubscription desde un objeto stripe.Subscription."""
    if not stripe_subscription:
        return

    if isinstance(stripe_subscription, str):
        stripe_subscription = stripe.Subscription.retrieve(stripe_subscription)

    period_end = None
    if stripe_subscription.current_period_end:
        from datetime import datetime
        period_end = timezone.make_aware(
            datetime.utcfromtimestamp(stripe_subscription.current_period_end),
            timezone.utc,
        )

    existing = _get_subscription(user)
    old_status = existing.status if existing else ''
    sub, _ = MentorIASubscription.objects.update_or_create(
        user=user,
        defaults={
            'payment_provider':       'stripe',
            'billing_cycle':          billing_cycle if billing_cycle in STRIPE_BILLING_PLANS else 'monthly',
            'stripe_customer_id':     stripe_customer_id,
            'stripe_subscription_id': stripe_subscription.id,
            'status':                 stripe_subscription.status,
            'current_period_end':     period_end,
        },
    )
    if sub.status == 'active' and old_status != 'active':
        try:
            from core.services.email_service import send_subscription_confirmation_email
            send_subscription_confirmation_email(user, 'stripe', period_end)
        except Exception as exc:
            logger.error('Error enviando email de confirmación Stripe en success redirect: %s', exc)


# ────────────────────────────────────────────────────────────────────────────
#  Chat
# ────────────────────────────────────────────────────────────────────────────

@login_required
def mentor_ia_subscription(request):
    """GET /mentoria/suscripcion/ — Página de gestión de suscripción."""
    sub = _get_subscription(request.user)
    return render(request, 'core/mentor_ia/subscription.html', {
        'sub': sub,
        'precio': PRECIO_MENSUAL,
        'precio_bimensual': PRECIO_BIMENSUAL,
        'mp_monthly_amount': getattr(settings, 'MP_SUBSCRIPTION_AMOUNT', '9990'),
        'mp_bimonthly_amount': getattr(settings, 'MP_SUBSCRIPTION_AMOUNT_BIMONTHLY', '19980'),
        'mp_currency': getattr(settings, 'MP_SUBSCRIPTION_CURRENCY', 'ARS'),
    })


@login_required
@require_POST
def mentor_ia_mp_sync(request):
    """POST /mentoria/mp/sync/ — Sincroniza el estado del preapproval de MercadoPago."""
    sub = _get_subscription(request.user)
    if not sub or sub.payment_provider != 'mercadopago' or not sub.mp_preapproval_id:
        return JsonResponse({'error': 'No tenés una suscripción de MercadoPago para sincronizar.'}, status=400)

    try:
        from core.controllers.unified_webhook_controller import sync_mp_subscription
        sync_mp_subscription(sub.mp_preapproval_id)
        sub.refresh_from_db()
        return JsonResponse({
            'ok': True,
            'status': sub.get_status_display(),
            'is_active': sub.is_active,
            'current_period_end': sub.current_period_end.isoformat() if sub.current_period_end else None,
        })
    except Exception as exc:
        logger.error('MP sync error: %s', exc)
        return JsonResponse({'error': 'Error al sincronizar con MercadoPago.'}, status=500)


@login_required
@require_POST
def mentor_ia_mp_cancel(request):
    """POST /mentoria/mp/cancel/ — Cancela el preapproval activo de MercadoPago."""
    sub = _get_subscription(request.user)
    if not sub or sub.payment_provider != 'mercadopago' or not sub.mp_preapproval_id:
        return JsonResponse({'error': 'No tenés una suscripción de MercadoPago activa.'}, status=400)

    try:
        sdk = _mp_sdk()
        result = sdk.preapproval().update(sub.mp_preapproval_id, {'status': 'cancelled'})
        if result['status'] not in (200, 201):
            logger.error('MP cancel error: %s', result)
            return JsonResponse({'error': 'Error al cancelar en MercadoPago.'}, status=500)
        sub.status = 'canceled'
        sub.save(update_fields=['status', 'updated_at'])
        return JsonResponse({'ok': True})
    except Exception as exc:
        logger.error('MP cancel error: %s', exc)
        return JsonResponse({'error': 'Error al cancelar la suscripción.'}, status=500)


@login_required
def mentor_ia_chat(request):
    """
    GET /mentoria/chat/
    Interfaz de chat. Requiere suscripción activa.
    """
    if not _is_subscriber(request.user):
        return redirect('core:mentor_ia')

    return render(request, 'core/mentor_ia/chat.html', {
        'tipos': list(_TIPO_LABELS.items()),
        'rol_it_preferido': request.user.rol_it_preferido or '',
        'rol_it_preferido_label': request.user.get_rol_it_preferido_display() if request.user.rol_it_preferido else '',
    })


@login_required
def practica_hub(request):
    """
    GET /practica/
    Centro de práctica: punto de entrada único post-login para suscriptores.
    Muestra MentorIA y Roleplay como dos modos de la misma herramienta, con
    el historial reciente de cada uno.
    """
    if not _is_subscriber(request.user):
        return redirect('core:mentor_ia')

    from core.models import RoleplaySession

    mentoria_sessions = MentorIASession.objects.filter(user=request.user)
    roleplay_sessions = RoleplaySession.objects.filter(user=request.user)

    return render(request, 'core/mentor_ia/hub.html', {
        'rol_it_preferido_label': request.user.get_rol_it_preferido_display() if request.user.rol_it_preferido else '',
        'mentoria_count': mentoria_sessions.count(),
        'mentoria_last': mentoria_sessions.order_by('-created_at').first(),
        'roleplay_count': roleplay_sessions.count(),
        'roleplay_last': roleplay_sessions.order_by('-created_at').first(),
    })


# ────────────────────────────────────────────────────────────────────────────
#  API: nueva sesión de evaluación
# ────────────────────────────────────────────────────────────────────────────

@login_required
@require_POST
def mentor_ia_api_new_session(request):
    """
    POST /mentoria/api/session/
    Body JSON: {"tipo": "entrevistas", "rol_it_sesion": "backend"}
    Crea una sesión, pide a la IA el mensaje de apertura y lo devuelve.
    El rol_it_sesion es opcional — si se omite, usa rol_it_preferido del usuario.
    """
    if not _is_subscriber(request.user):
        return JsonResponse({'error': 'Suscripción requerida'}, status=403)

    try:
        data = json.loads(request.body)
        tipo = data.get('tipo', '').strip()
        rol_it_sesion = data.get('rol_it_sesion') or request.user.rol_it_preferido
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({'error': 'JSON inválido'}, status=400)

    if tipo not in _SYSTEM_PROMPTS:
        return JsonResponse({'error': 'Tipo de evaluación inválido'}, status=400)

    # Validar rol IT si se proporciona
    if rol_it_sesion:
        valid_roles = dict(request.user.ROLES_IT)
        if rol_it_sesion not in valid_roles:
            return JsonResponse({'error': f'Rol IT inválido: {rol_it_sesion}'}, status=400)

    session = MentorIASession.objects.create(
        user=request.user,
        tipo=tipo,
        rol_it_sesion=rol_it_sesion
    )

    try:
        client = _openai_client()
        
        # Construir el prompt del sistema con contexto de rol
        system_prompt = _SYSTEM_PROMPTS[tipo]
        role_context = _get_role_context(rol_it_sesion) if rol_it_sesion else ''
        
        if role_context:
            system_prompt += f"\n\n**Contexto del usuario:** {role_context}\nPersonaliza el escenario y preguntas según este rol IT."

        disparador = random.choice(_ESCENARIOS_EJEMPLO[tipo])
        system_prompt += (
            f"\n\n**Disparador sugerido para esta sesión (parafraseálo y ambientalo distinto, "
            f"no lo copies literal):** {disparador}"
        )
        
        response = client.chat.completions.create(
            model='gpt-4o-mini',
            max_tokens=1024,
            temperature=1.05,
            messages=[
                {'role': 'system',  'content': system_prompt},
                {'role': 'user',    'content': 'Comenzá la sesión de evaluación.'},
            ],
        )
        ai_text = response.choices[0].message.content
    except Exception as exc:
        logger.error('OpenAI API error en nueva sesión: %s', exc)
        session.delete()
        return JsonResponse({'error': 'Error al conectar con la IA'}, status=502)

    MentorIAMessage.objects.create(session=session, rol='user', contenido='Comenzá la sesión de evaluación.')
    MentorIAMessage.objects.create(session=session, rol='assistant', contenido=ai_text)

    return JsonResponse({
        'session_id': str(session.id),
        'tipo_label': _TIPO_LABELS[tipo],
        'rol_it_sesion': rol_it_sesion,
        'message':    ai_text,
    })


# ────────────────────────────────────────────────────────────────────────────
#  API: regenerar la pregunta inicial (máx. 5 veces por sesión)
# ────────────────────────────────────────────────────────────────────────────

MAX_REGENERATE = 5


@login_required
@require_POST
def mentor_ia_api_regenerate_session(request, session_id):
    """
    POST /mentoria/api/session/<session_id>/regenerate/
    Descarta la pregunta inicial de la sesión y pide a la IA un escenario
    nuevo para el mismo tipo/rol. Solo permitido antes de que el usuario
    haya respondido (sesión todavía en su primer intercambio) y hasta
    MAX_REGENERATE veces por sesión.
    """
    if not _is_subscriber(request.user):
        return JsonResponse({'error': 'Suscripción requerida'}, status=403)

    session = get_object_or_404(MentorIASession, id=session_id, user=request.user)

    if session.messages.count() > 2:
        return JsonResponse({'error': 'Ya respondiste esta sesión, no se puede regenerar.'}, status=400)

    if session.regenerate_count >= MAX_REGENERATE:
        return JsonResponse({'error': f'Llegaste al máximo de {MAX_REGENERATE} regeneraciones para esta sesión.'}, status=400)

    try:
        client = _openai_client()
        system_prompt = _SYSTEM_PROMPTS[session.tipo]
        role_context = _get_role_context(session.rol_it_sesion) if session.rol_it_sesion else ''
        if role_context:
            system_prompt += f"\n\n**Contexto del usuario:** {role_context}\nPersonaliza el escenario y preguntas según este rol IT."

        disparador = random.choice(_ESCENARIOS_EJEMPLO[session.tipo])
        system_prompt += (
            f"\n\n**Disparador sugerido para esta sesión (parafraseálo y ambientalo distinto, "
            f"no lo copies literal, y que sea bien diferente a lo que ya generaste antes):** {disparador}"
        )

        response = client.chat.completions.create(
            model='gpt-4o-mini',
            max_tokens=1024,
            temperature=1.1,
            messages=[
                {'role': 'system', 'content': system_prompt},
                {'role': 'user',   'content': 'Comenzá la sesión de evaluación con un escenario distinto al anterior.'},
            ],
        )
        ai_text = response.choices[0].message.content
    except Exception as exc:
        logger.error('OpenAI API error al regenerar sesión: %s', exc)
        return JsonResponse({'error': 'Error al conectar con la IA'}, status=502)

    session.messages.all().delete()
    MentorIAMessage.objects.create(session=session, rol='user', contenido='Comenzá la sesión de evaluación.')
    MentorIAMessage.objects.create(session=session, rol='assistant', contenido=ai_text)
    session.regenerate_count += 1
    session.save(update_fields=['regenerate_count', 'updated_at'])

    return JsonResponse({
        'message': ai_text,
        'regenerate_count': session.regenerate_count,
        'max_regenerate': MAX_REGENERATE,
    })


# ────────────────────────────────────────────────────────────────────────────
#  API: enviar mensaje
# ────────────────────────────────────────────────────────────────────────────

@login_required
@require_POST
def mentor_ia_api_send_message(request, session_id):
    """
    POST /mentoria/api/message/<session_id>/
    Body JSON: {"message": "Mi respuesta..."}
    Guarda el mensaje del usuario, consulta la IA con el historial completo
    y devuelve la respuesta.
    El input del chat se bloquea client-side hasta recibir esta respuesta.
    """
    if not _is_subscriber(request.user):
        return JsonResponse({'error': 'Suscripción requerida'}, status=403)

    session = get_object_or_404(MentorIASession, id=session_id, user=request.user)

    try:
        data = json.loads(request.body)
        user_text = data.get('message', '').strip()
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({'error': 'JSON inválido'}, status=400)

    if not user_text:
        return JsonResponse({'error': 'Mensaje vacío'}, status=400)

    MentorIAMessage.objects.create(session=session, rol='user', contenido=user_text)

    history = [
        {'role': msg.rol, 'content': msg.contenido}
        for msg in session.messages.all()
    ]

    try:
        client = _openai_client()
        response = client.chat.completions.create(
            model='gpt-4o-mini',
            max_tokens=1024,
            messages=[
                {'role': 'system', 'content': _SYSTEM_PROMPTS[session.tipo]},
                *history,
            ],
        )
        ai_text = response.choices[0].message.content
    except Exception as exc:
        logger.error('OpenAI API error al enviar mensaje: %s', exc)
        return JsonResponse({'error': 'Error al conectar con la IA'}, status=502)

    MentorIAMessage.objects.create(session=session, rol='assistant', contenido=ai_text)

    return JsonResponse({'message': ai_text})
