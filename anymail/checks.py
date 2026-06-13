from importlib.util import find_spec

from django.conf import settings
from django.core import checks

from anymail.utils import get_anymail_setting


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


def check_resend_signature_dependencies(app_configs, **kwargs):
    errors = []

    # anymail.E004: Resend webhook signature validation requires the svix package.
    # If a Resend webhook signing secret is configured (for either tracking or
    # inbound webhooks), but svix isn't installed, signature validation will fail
    # at runtime. Catch that here so `manage.py check` reports it up front.
    #
    # get_anymail_setting handles both the ANYMAIL dict ("RESEND_SIGNING_SECRET")
    # and the ANYMAIL_ prefix (ANYMAIL_RESEND_SIGNING_SECRET) forms. An empty
    # string or None means the secret is not configured.
    resend_signing_secrets = [
        secret
        for secret in (
            get_anymail_setting("signing_secret", esp_name="Resend", default=None),
            get_anymail_setting("inbound_secret", esp_name="Resend", default=None),
        )
        if secret
    ]
    if resend_signing_secrets and find_spec("svix") is None:
        # Important: never include the actual secret value in this message.
        errors.append(
            checks.Error(
                "Resend webhook signature validation requires the svix package,"
                " which does not appear to be installed. You have set a Resend"
                " webhook signing secret (Anymail's RESEND_SIGNING_SECRET or"
                " RESEND_INBOUND_SECRET setting), but Anymail cannot verify Resend"
                " webhook signatures without svix.",
                hint="Install svix by running"
                " `python -m pip install 'django-anymail[resend]'`"
                " (or `python -m pip install svix`). Alternatively, remove the"
                " Resend signing secret setting if you are not using Resend's"
                " webhook signature validation.",
                id="anymail.E004",
            )
        )

    return errors
