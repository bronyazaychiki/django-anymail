import importlib

from django.conf import settings
from django.core import checks

from anymail.utils import get_anymail_setting


def _get_resend_secret(setting_name):
    """Return the value of a Resend signing secret from settings, or None.

    Reads from both ANYMAIL dict and ANYMAIL_ prefix. Empty strings and None
    are treated as unconfigured.
    """
    anymail_settings = getattr(settings, "ANYMAIL", {}) or {}
    value = anymail_settings.get(setting_name)
    if not value:
        value = getattr(settings, f"ANYMAIL_{setting_name}", None)
    if value in (None, ""):
        return None
    return value


def _svix_is_installed():
    """Return True if the svix package is importable."""
    try:
        importlib.import_module("svix.webhooks")
    except ImportError:
        return False
    return True


def check_deprecated_settings(app_configs, **kwargs):
    errors = []

    anymail_settings = getattr(settings, "ANYMAIL", {})

    # anymail.W001: reserved [was deprecation warning that became anymail.E001]

    # anymail.E001: rename WEBHOOK_AUTHORIZATION to WEBHOOK_SECRET
    if "WEBHOOK_AUTHORIZATION" in anymail_settings:
        errors.append(
            checks.Error(
                "The ANYMAIL setting 'WEBHOOK_AUTHORIZATION' has been renamed"
                " 'WEBHOOK_SECRET' to improve security.",
                hint="You must update your settings.py.",
                id="anymail.E001",
            )
        )
    if hasattr(settings, "ANYMAIL_WEBHOOK_AUTHORIZATION"):
        errors.append(
            checks.Error(
                "The ANYMAIL_WEBHOOK_AUTHORIZATION setting has been renamed"
                " ANYMAIL_WEBHOOK_SECRET to improve security.",
                hint="You must update your settings.py.",
                id="anymail.E001",
            )
        )

    if (
        getattr(settings, "EMAIL_BACKEND", "")
        == "anymail.backends.sendgrid.EmailBackend"
    ):
        errors.append(
            checks.Warning(
                "django-anymail has dropped official support for SendGrid.",
                hint="See https://github.com/anymail/django-anymail/issues/432.",
                id="anymail.W003",
            )
        )

    return errors


def check_insecure_settings(app_configs, **kwargs):
    errors = []

    # anymail.W002: DEBUG_API_REQUESTS can leak private information
    if get_anymail_setting("debug_api_requests", default=False) and not settings.DEBUG:
        errors.append(
            checks.Warning(
                "You have enabled the ANYMAIL setting DEBUG_API_REQUESTS, which can "
                "leak API keys and other sensitive data into logs or the console.",
                hint="You should not use DEBUG_API_REQUESTS in production deployment.",
                id="anymail.W002",
            )
        )

    return errors


def check_resend_svix_installed(app_configs, **kwargs):
    """anymail.E004: svix is required when Resend signing secrets are configured."""
    errors = []

    signing_secret = _get_resend_secret("RESEND_SIGNING_SECRET")
    inbound_secret = _get_resend_secret("RESEND_INBOUND_SECRET")

    if (signing_secret or inbound_secret) and not _svix_is_installed():
        errors.append(
            checks.Error(
                "You have configured a Resend webhook signing secret, but the"
                " 'svix' package is not installed. Resend webhook signature"
                " validation requires svix.",
                hint=(
                    "Install django-anymail with the resend extra:"
                    " pip install 'django-anymail[resend]'"
                    " (or install svix separately: pip install svix)."
                ),
                id="anymail.E004",
            )
        )

    return errors
