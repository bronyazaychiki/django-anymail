from unittest import mock

from django.core import checks
from django.test import SimpleTestCase
from django.test.utils import override_settings

from anymail.checks import (
    check_deprecated_settings,
    check_insecure_settings,
    check_resend_signature_dependencies,
)

from .utils import AnymailTestMixin


class DeprecatedSettingsTests(AnymailTestMixin, SimpleTestCase):
    @override_settings(ANYMAIL={"WEBHOOK_AUTHORIZATION": "abcde:12345"})
    def test_webhook_authorization(self):
        errors = check_deprecated_settings(None)
        self.assertEqual(
            errors,
            [
                checks.Error(
                    "The ANYMAIL setting 'WEBHOOK_AUTHORIZATION' has been renamed"
                    " 'WEBHOOK_SECRET' to improve security.",
                    hint="You must update your settings.py.",
                    id="anymail.E001",
                )
            ],
        )

    @override_settings(ANYMAIL_WEBHOOK_AUTHORIZATION="abcde:12345", ANYMAIL={})
    def test_anymail_webhook_authorization(self):
        errors = check_deprecated_settings(None)
        self.assertEqual(
            errors,
            [
                checks.Error(
                    "The ANYMAIL_WEBHOOK_AUTHORIZATION setting has been renamed"
                    " ANYMAIL_WEBHOOK_SECRET to improve security.",
                    hint="You must update your settings.py.",
                    id="anymail.E001",
                )
            ],
        )

    @override_settings(EMAIL_BACKEND="anymail.backends.sendgrid.EmailBackend")
    def test_sendgrid_unsupported(self):
        errors = check_deprecated_settings(None)
        self.assertEqual(
            errors,
            [
                checks.Warning(
                    "django-anymail has dropped official support for SendGrid.",
                    hint="See https://github.com/anymail/django-anymail/issues/432.",
                    id="anymail.W003",
                )
            ],
        )


class InsecureSettingsTests(AnymailTestMixin, SimpleTestCase):
    @override_settings(ANYMAIL={"DEBUG_API_REQUESTS": True})
    def test_debug_api_requests_deployed(self):
        errors = check_insecure_settings(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.W002")

    @override_settings(ANYMAIL={"DEBUG_API_REQUESTS": True}, DEBUG=True)
    def test_debug_api_requests_debug(self):
        errors = check_insecure_settings(None)
        self.assertEqual(len(errors), 0)  # no warning in DEBUG (non-production) config


# A clearly fake secret. It must never appear in any error message, hint, or
# assertion output (only ever passed to assertNotIn to prove it isn't leaked).
FAKE_SIGNING_SECRET = "whsec_THIS_IS_A_FAKE_SECRET_DO_NOT_LOG"


def svix_missing():
    """Patch checks so svix appears not installed."""
    return mock.patch("anymail.checks.find_spec", return_value=None)


def svix_installed():
    """Patch checks so svix appears installed (without importing it)."""
    return mock.patch(
        "anymail.checks.find_spec", return_value=mock.Mock(name="svix-module-spec")
    )


class ResendSignatureDependenciesTests(AnymailTestMixin, SimpleTestCase):
    """anymail.E004: Resend webhook signing secret requires the svix package."""

    def assertSecretNotLeaked(self, errors):
        for error in errors:
            self.assertNotIn(FAKE_SIGNING_SECRET, error.msg)
            self.assertNotIn(FAKE_SIGNING_SECRET, str(error.hint or ""))

    @override_settings(ANYMAIL={"RESEND_SIGNING_SECRET": FAKE_SIGNING_SECRET})
    def test_tracking_secret_without_svix(self):
        with svix_missing():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")
        self.assertIn("svix", errors[0].hint)
        self.assertSecretNotLeaked(errors)

    @override_settings(ANYMAIL={"RESEND_INBOUND_SECRET": FAKE_SIGNING_SECRET})
    def test_inbound_secret_without_svix(self):
        with svix_missing():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")
        self.assertSecretNotLeaked(errors)

    @override_settings(
        ANYMAIL={
            "RESEND_SIGNING_SECRET": FAKE_SIGNING_SECRET,
            "RESEND_INBOUND_SECRET": FAKE_SIGNING_SECRET,
        }
    )
    def test_both_secrets_report_single_error_without_svix(self):
        # It's a single missing dependency, so report it once.
        with svix_missing():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")
        self.assertSecretNotLeaked(errors)

    @override_settings(
        ANYMAIL_RESEND_SIGNING_SECRET=FAKE_SIGNING_SECRET, ANYMAIL={}
    )
    def test_prefixed_tracking_setting_without_svix(self):
        # The ANYMAIL_ prefix form must be detected just like the ANYMAIL dict.
        with svix_missing():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")
        self.assertSecretNotLeaked(errors)

    @override_settings(
        ANYMAIL_RESEND_INBOUND_SECRET=FAKE_SIGNING_SECRET, ANYMAIL={}
    )
    def test_prefixed_inbound_setting_without_svix(self):
        with svix_missing():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")
        self.assertSecretNotLeaked(errors)

    @override_settings(ANYMAIL={"RESEND_SIGNING_SECRET": FAKE_SIGNING_SECRET})
    def test_secret_with_svix_installed(self):
        with svix_installed():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(errors, [])

    @override_settings(ANYMAIL={"RESEND_INBOUND_SECRET": FAKE_SIGNING_SECRET})
    def test_inbound_secret_with_svix_installed(self):
        with svix_installed():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(errors, [])

    @override_settings(ANYMAIL={"WEBHOOK_SECRET": "abcde:12345"})
    def test_webhook_secret_only_does_not_require_svix(self):
        # Anymail's shared-secret WEBHOOK_SECRET does not use svix.
        with svix_missing():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(errors, [])

    @override_settings(ANYMAIL={})
    def test_no_resend_config_does_not_require_svix(self):
        with svix_missing():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(errors, [])

    @override_settings(ANYMAIL={"RESEND_SIGNING_SECRET": ""})
    def test_empty_string_secret_is_not_configured(self):
        with svix_missing():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(errors, [])

    @override_settings(ANYMAIL={"RESEND_INBOUND_SECRET": None})
    def test_none_secret_is_not_configured(self):
        with svix_missing():
            errors = check_resend_signature_dependencies(None)
        self.assertEqual(errors, [])

    @override_settings(ANYMAIL={"RESEND_SIGNING_SECRET": FAKE_SIGNING_SECRET})
    def test_does_not_regress_deprecated_or_insecure_checks(self):
        # The existing checks must be unaffected by a Resend signing secret,
        # and the new check must not emit their codes.
        with svix_missing():
            new_errors = check_resend_signature_dependencies(None)
            deprecated_errors = check_deprecated_settings(None)
            insecure_errors = check_insecure_settings(None)
        self.assertEqual([e.id for e in new_errors], ["anymail.E004"])
        self.assertEqual(deprecated_errors, [])
        self.assertEqual(insecure_errors, [])

    @override_settings(
        ANYMAIL={
            "WEBHOOK_AUTHORIZATION": "abcde:12345",
            "RESEND_SIGNING_SECRET": FAKE_SIGNING_SECRET,
        }
    )
    def test_deprecated_check_still_fires_alongside_resend_check(self):
        # Old anymail.E001 deprecation must still be reported, independently.
        with svix_missing():
            deprecated_errors = check_deprecated_settings(None)
            new_errors = check_resend_signature_dependencies(None)
        self.assertEqual([e.id for e in deprecated_errors], ["anymail.E001"])
        self.assertEqual([e.id for e in new_errors], ["anymail.E004"])
