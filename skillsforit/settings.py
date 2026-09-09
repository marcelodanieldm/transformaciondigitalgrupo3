import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / '.env')

# ── Seguridad ────────────────────────────────────────────────────────────────
SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-insecure-key-cambiar-en-produccion')
DEBUG      = os.environ.get('DEBUG', 'False') == 'True'

if not DEBUG and SECRET_KEY == 'dev-insecure-key-cambiar-en-produccion':
    raise ImproperlyConfigured('SECRET_KEY debe configurarse en producción')

ALLOWED_HOSTS = ['localhost', '127.0.0.1', '149.50.152.192'] + os.environ.get('ALLOWED_HOSTS', '').split(',') if os.environ.get('ALLOWED_HOSTS') else ['localhost', '127.0.0.1', '149.50.152.192']

# ── Aplicaciones ─────────────────────────────────────────────────────────────
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'core',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'skillsforit.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS':    [BASE_DIR / 'core' / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'skillsforit.wsgi.application'

# ── Base de datos ─────────────────────────────────────────────────────────────
# En Railway se setea DATABASE_URL automáticamente al agregar PostgreSQL.
# En local usa SQLite.
DATABASE_URL = os.environ.get('DATABASE_URL', '')

if DATABASE_URL:
    import dj_database_url
    DATABASES = {'default': dj_database_url.parse(DATABASE_URL, conn_max_age=600)}
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME':   BASE_DIR / 'db.sqlite3',
        }
    }

# ── Auth ──────────────────────────────────────────────────────────────────────
AUTH_USER_MODEL = 'core.User'
LOGIN_URL       = '/login/'
LOGIN_REDIRECT_URL = '/mentoria/'

AUTHENTICATION_BACKENDS = [
    'core.controllers.auth_controller.EmailBackend',
    'django.contrib.auth.backends.ModelBackend',
]

GOOGLE_OAUTH_CLIENT_ID = os.environ.get('GOOGLE_OAUTH_CLIENT_ID', '')

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# ── Internacionalización ──────────────────────────────────────────────────────
LANGUAGE_CODE = 'es-ar'
TIME_ZONE     = 'America/Argentina/Buenos_Aires'
USE_I18N      = True
USE_TZ        = True

# ── Archivos estáticos ────────────────────────────────────────────────────────
STATIC_URL  = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static'] if (BASE_DIR / 'static').exists() else []
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get('DATA_UPLOAD_MAX_MEMORY_SIZE', 5 * 1024 * 1024))
FILE_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get('FILE_UPLOAD_MAX_MEMORY_SIZE', 5 * 1024 * 1024))

# ── CSRF ──────────────────────────────────────────────────────────────────────
CSRF_TRUSTED_ORIGINS = os.environ.get(
    'CSRF_TRUSTED_ORIGINS',
    'https://skillsforit.online,https://*.railway.app',
).split(',')
CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in CSRF_TRUSTED_ORIGINS if origin.strip()]

# ── Seguridad en producción ───────────────────────────────────────────────────
CSRF_COOKIE_SAMESITE    = 'Lax'
SESSION_COOKIE_SAMESITE = 'Lax'

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_SSL_REDIRECT     = os.environ.get('SECURE_SSL_REDIRECT', 'True') == 'True'
    SESSION_COOKIE_SECURE   = True
    CSRF_COOKIE_SECURE      = True
    SECURE_HSTS_SECONDS            = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD            = True

# Cabeceras de seguridad válidas siempre (dev y prod)
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS             = 'DENY'

# ── Email (Resend SMTP relay) ─────────────────────────────────────────────────
EMAIL_BACKEND       = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST          = 'smtp.resend.com'
EMAIL_PORT          = 465
EMAIL_USE_SSL       = True
EMAIL_HOST_USER     = 'resend'
EMAIL_HOST_PASSWORD = os.environ.get('RESEND_API_KEY', '')

# ── Claves de terceros (desde variables de entorno) ───────────────────────────
OPENAI_API_KEY      = os.environ.get('OPENAI_API_KEY', '')
RESEND_API_KEY      = os.environ.get('RESEND_API_KEY', '')
DEFAULT_FROM_EMAIL  = os.environ.get('DEFAULT_FROM_EMAIL', 'SkillsForIT <info@skillsforit.com>')
EBOOK_WELCOME_COUPON = os.environ.get('EBOOK_WELCOME_COUPON', 'SKILLS20')
EBOOK_MP_AMOUNT      = os.environ.get('EBOOK_MP_AMOUNT', '19990')
EBOOK_MP_CURRENCY    = os.environ.get('EBOOK_MP_CURRENCY', 'ARS')
SUPPORT_URL         = os.environ.get('SUPPORT_URL', 'https://skillsforit.online/soporte/')
SITE_URL            = os.environ.get('SITE_URL', 'https://skillsforit.online')

STRIPE_SECRET_KEY            = os.environ.get('STRIPE_SECRET_KEY', '')
STRIPE_WEBHOOK_SECRET        = os.environ.get('STRIPE_WEBHOOK_SECRET', '')
STRIPE_MENTORIA_PRICE_ID     = os.environ.get('STRIPE_MENTORIA_PRICE_ID', '')
STRIPE_MENTORIA_PRICE_ID_BIMONTHLY = os.environ.get('STRIPE_MENTORIA_PRICE_ID_BIMONTHLY', '')
STRIPE_MENTORIA_WEBHOOK_SECRET = os.environ.get('STRIPE_MENTORIA_WEBHOOK_SECRET', '')

MP_ACCESS_TOKEN          = os.environ.get('MP_ACCESS_TOKEN', '')
MP_WEBHOOK_SECRET        = os.environ.get('MP_WEBHOOK_SECRET', '')
MP_PREAPPROVAL_PLAN_ID   = os.environ.get('MP_PREAPPROVAL_PLAN_ID', '')
MP_PREAPPROVAL_PLAN_ID_BIMONTHLY = os.environ.get('MP_PREAPPROVAL_PLAN_ID_BIMONTHLY', '')
MP_SUBSCRIPTION_AMOUNT   = os.environ.get('MP_SUBSCRIPTION_AMOUNT', '39999')
MP_SUBSCRIPTION_AMOUNT_BIMONTHLY = os.environ.get('MP_SUBSCRIPTION_AMOUNT_BIMONTHLY', '69999')
MP_SUBSCRIPTION_CURRENCY = os.environ.get('MP_SUBSCRIPTION_CURRENCY', 'ARS')

HOTMART_WEBHOOK_TOKEN = os.environ.get('HOTMART_WEBHOOK_TOKEN', '')

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
