from unittest import mock

from django.core import checks
from django.test import SimpleTestCase
from django.test.utils import override_settings

from anymail.checks import (
    check_deprecated_settings,
    check_insecure_settings,
    check_resend_svix_installed,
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


_SVIX_MISSING = "anymail.checks._svix_is_installed"


class ResendSvixCheckTests(AnymailTestMixin, SimpleTestCase):
    """Tests for the anymail.E004 system check (Resend webhook svix dependency)."""

    # -- svix missing, secrets configured -> E004 ----------------------------

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL={"RESEND_SIGNING_SECRET": "whsec_test"})
    def test_svix_missing_tracking_secret_dict(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")
        self.assertIn("svix", errors[0].msg)
        # The actual secret must not appear in the error message or hint
        self.assertNotIn("whsec_test", errors[0].msg)
        self.assertNotIn("whsec_test", errors[0].hint)

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL={"RESEND_INBOUND_SECRET": "whsec_inbound"})
    def test_svix_missing_inbound_secret_dict(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")
        self.assertNotIn("whsec_inbound", errors[0].msg)
        self.assertNotIn("whsec_inbound", errors[0].hint)

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL_RESEND_SIGNING_SECRET="whsec_prefix", ANYMAIL={})
    def test_svix_missing_tracking_secret_prefix(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")
        self.assertNotIn("whsec_prefix", errors[0].msg)

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL_RESEND_INBOUND_SECRET="whsec_prefix_in", ANYMAIL={})
    def test_svix_missing_inbound_secret_prefix(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")
        self.assertNotIn("whsec_prefix_in", errors[0].msg)

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(
        ANYMAIL={
            "RESEND_SIGNING_SECRET": "whsec_track",
            "RESEND_INBOUND_SECRET": "whsec_in",
        }
    )
    def test_svix_missing_both_secrets_single_error(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].id, "anymail.E004")

    # -- svix installed, secrets configured -> no error -----------------------

    @mock.patch(_SVIX_MISSING, return_value=True)
    @override_settings(ANYMAIL={"RESEND_SIGNING_SECRET": "whsec_test"})
    def test_svix_installed_tracking_secret(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    @mock.patch(_SVIX_MISSING, return_value=True)
    @override_settings(ANYMAIL={"RESEND_INBOUND_SECRET": "whsec_test"})
    def test_svix_installed_inbound_secret(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    @mock.patch(_SVIX_MISSING, return_value=True)
    @override_settings(
        ANYMAIL={
            "RESEND_SIGNING_SECRET": "whsec_track",
            "RESEND_INBOUND_SECRET": "whsec_in",
        }
    )
    def test_svix_installed_both_secrets(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    # -- no secrets configured -> no error (regardless of svix) ---------------

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL={})
    def test_svix_missing_no_secrets(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    @mock.patch(_SVIX_MISSING, return_value=False)
    def test_svix_missing_no_anymail_setting(self, _mock):
        # No ANYMAIL setting at all
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    # -- empty string / None treated as unconfigured -------------------------

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL={"RESEND_SIGNING_SECRET": ""})
    def test_svix_missing_empty_string_dict(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL={"RESEND_SIGNING_SECRET": None})
    def test_svix_missing_none_dict(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL_RESEND_SIGNING_SECRET="", ANYMAIL={})
    def test_svix_missing_empty_string_prefix(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL_RESEND_INBOUND_SECRET=None, ANYMAIL={})
    def test_svix_missing_none_prefix(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    # -- WEBHOOK_SECRET alone must not trigger E004 --------------------------

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL={"WEBHOOK_SECRET": "some-shared-secret"})
    def test_svix_missing_only_webhook_secret(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertEqual(errors, [])

    # -- hint content --------------------------------------------------------

    @mock.patch(_SVIX_MISSING, return_value=False)
    @override_settings(ANYMAIL={"RESEND_SIGNING_SECRET": "whsec_test"})
    def test_hint_mentions_install_extra(self, _mock):
        errors = check_resend_svix_installed(None)
        self.assertIn("django-anymail[resend]", errors[0].hint)
        self.assertIn("svix", errors[0].hint)

    # -- regression: existing checks still work ------------------------------

    def test_deprecated_check_still_runs(self):
        """Ensure adding the new check didn't break existing checks."""
        errors = check_deprecated_settings(None)
        # With default test settings, no deprecation errors expected
        self.assertIsInstance(errors, list)

    def test_insecure_check_still_runs(self):
        errors = check_insecure_settings(None)
        self.assertIsInstance(errors, list)
