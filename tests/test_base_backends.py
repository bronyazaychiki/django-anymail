from unittest import mock

from django.core import mail
from django.test import SimpleTestCase, override_settings, tag

from anymail.backends.base_requests import AnymailRequestsBackend, RequestsPayload
from anymail.message import AnymailMessage, AnymailRecipientStatus
from tests.utils import AnymailTestMixin

from .mock_requests_backend import RequestsBackendMockAPITestCase


class MinimalRequestsBackend(AnymailRequestsBackend):
    """(useful only for these tests)"""

    esp_name = "Example"
    api_url = "https://httpbingo.org/post"  # helpful echoback endpoint for live testing

    def __init__(self, **kwargs):
        super().__init__(self.api_url, **kwargs)

    def build_message_payload(self, message, defaults):
        _payload_init = getattr(message, "_payload_init", {})
        return MinimalRequestsPayload(message, defaults, self, **_payload_init)

    def parse_recipient_status(self, response, payload, message):
        return {"to@example.com": AnymailRecipientStatus("message-id", "sent")}


class MinimalRequestsPayload(RequestsPayload):
    def init_payload(self):
        pass

    def _noop(self, *args, **kwargs):
        pass

    set_from_email = _noop
    set_recipients = _noop
    set_subject = _noop
    set_reply_to = _noop
    set_extra_headers = _noop
    set_text_body = _noop
    set_html_body = _noop
    add_attachment = _noop


@override_settings(EMAIL_BACKEND="tests.test_base_backends.MinimalRequestsBackend")
class RequestsBackendBaseTestCase(RequestsBackendMockAPITestCase):
    """Test common functionality in AnymailRequestsBackend"""

    def setUp(self):
        super().setUp()
        self.message = AnymailMessage(
            "Subject", "Text Body", "from@example.com", ["to@example.com"]
        )

    def test_minimal_requests_backend(self):
        """Make sure the testing backend defined above actually works"""
        self.message.send()
        self.assert_esp_called("https://httpbingo.org/post")

    def test_timeout_default(self):
        """All requests have a 30 second default timeout"""
        self.message.send()
        timeout = self.get_api_call_arg("timeout")
        self.assertEqual(timeout, 30)

    @override_settings(ANYMAIL_REQUESTS_TIMEOUT=5)
    def test_timeout_setting(self):
        """You can use the Anymail setting REQUESTS_TIMEOUT to override the default"""
        self.message.send()
        timeout = self.get_api_call_arg("timeout")
        self.assertEqual(timeout, 5)

    @mock.patch(f"{__name__}.MinimalRequestsBackend.create_session")
    def test_create_session_error_fail_silently(self, mock_create_session):
        # If create_session fails and fail_silently is True,
        # make sure _send doesn't raise a misleading error.
        mock_create_session.side_effect = ValueError("couldn't create session")
        sent = self.message.send(fail_silently=True)
        self.assertEqual(sent, 0)

    def test_requests_transport_params_default(self):
        """Without settings, no proxies/verify/cert are passed to requests
        (so requests uses its own defaults)"""
        self.message.send()
        (args, kwargs) = self.mock_request.call_args
        self.assertNotIn("proxies", kwargs)
        self.assertNotIn("verify", kwargs)
        self.assertNotIn("cert", kwargs)

    @override_settings(
        ANYMAIL={
            "REQUESTS_PROXIES": {"https": "https://proxy.example.com:3128"},
            "REQUESTS_VERIFY": "/path/to/ca-bundle.crt",
            "REQUESTS_CERT": ("/path/to/client.crt", "/path/to/client.key"),
        }
    )
    def test_requests_transport_params_global_settings(self):
        """Global REQUESTS_* Anymail settings are passed through to requests
        (a cert 2-tuple is forwarded as-is)"""
        self.message.send()
        self.assertEqual(
            self.get_api_call_arg("proxies"),
            {"https": "https://proxy.example.com:3128"},
        )
        self.assertEqual(self.get_api_call_arg("verify"), "/path/to/ca-bundle.crt")
        self.assertEqual(
            self.get_api_call_arg("cert"),
            ("/path/to/client.crt", "/path/to/client.key"),
        )

    @override_settings(
        ANYMAIL={
            "EXAMPLE_REQUESTS_PROXIES": {"https": "https://esp-proxy.example.com:3128"},
            "EXAMPLE_REQUESTS_VERIFY": False,
            "EXAMPLE_REQUESTS_CERT": "/path/to/example-client.pem",
        }
    )
    def test_requests_transport_params_esp_settings(self):
        """ESP-specific <ESP>_REQUESTS_* Anymail settings are passed through to
        requests (verify=False and a single-file cert path are forwarded as-is)"""
        self.message.send()
        self.assertEqual(
            self.get_api_call_arg("proxies"),
            {"https": "https://esp-proxy.example.com:3128"},
        )
        self.assertEqual(self.get_api_call_arg("verify"), False)
        self.assertEqual(self.get_api_call_arg("cert"), "/path/to/example-client.pem")

    @override_settings(
        ANYMAIL={
            "REQUESTS_VERIFY": "/global/ca-bundle.crt",
            "EXAMPLE_REQUESTS_VERIFY": "/esp/ca-bundle.crt",
        }
    )
    def test_requests_transport_params_esp_overrides_global(self):
        """An ESP-specific setting takes precedence over the global setting"""
        self.message.send()
        self.assertEqual(self.get_api_call_arg("verify"), "/esp/ca-bundle.crt")

    def test_requests_transport_params_connection_kwargs(self):
        """get_connection kwargs set the requests params (an empty proxies dict
        and verify=False are forwarded exactly as given)"""
        self.message.connection = mail.get_connection(
            requests_proxies={},
            requests_verify=False,
            requests_cert="/kwargs/client.pem",
        )
        self.message.send()
        self.assertEqual(self.get_api_call_arg("proxies"), {})
        self.assertEqual(self.get_api_call_arg("verify"), False)
        self.assertEqual(self.get_api_call_arg("cert"), "/kwargs/client.pem")

    @override_settings(
        ANYMAIL={
            "REQUESTS_VERIFY": "/global/ca-bundle.crt",
            "EXAMPLE_REQUESTS_VERIFY": "/esp/ca-bundle.crt",
        }
    )
    def test_requests_transport_params_kwargs_override_settings(self):
        """A get_connection kwarg overrides both global and ESP-specific settings"""
        self.message.connection = mail.get_connection(requests_verify=False)
        self.message.send()
        self.assertEqual(self.get_api_call_arg("verify"), False)

    @override_settings(ANYMAIL={"REQUESTS_VERIFY": False})
    def test_requests_transport_params_not_in_payload(self):
        """Transport params must not leak into the request body, data, or headers"""
        self.message._payload_init = dict(
            data={"field": "value"},
            headers={"X-Custom": "header"},
        )
        self.message.send()
        self.assertEqual(self.get_api_call_arg("verify"), False)
        self.assertEqual(self.get_api_call_data(), {"field": "value"})
        self.assertEqual(self.get_api_call_headers(), {"X-Custom": "header"})
        # No transport params should have ended up in the payload pieces:
        self.assertNotIn("verify", self.get_api_call_data())
        self.assertNotIn("verify", self.get_api_call_headers())


@tag("live")
@override_settings(EMAIL_BACKEND="tests.test_base_backends.MinimalRequestsBackend")
class RequestsBackendLiveTestCase(AnymailTestMixin, SimpleTestCase):
    @override_settings(ANYMAIL_DEBUG_API_REQUESTS=True)
    def test_debug_logging(self):
        message = AnymailMessage(
            "Subject", "Text Body", "from@example.com", ["to@example.com"]
        )
        message._payload_init = dict(
            data="Request body",
            headers={
                "Content-Type": "text/plain",
                "Accept": "application/json",
            },
        )
        with self.assertPrints("===== Anymail API request") as outbuf:
            message.send()

        # Header order and response data vary too much to do a full comparison,
        # but make sure that the output contains some expected pieces of the request
        # and the response
        output = outbuf.getvalue()
        self.assertIn("\nPOST https://httpbingo.org/post\n", output)
        self.assertIn("\nUser-Agent: django-anymail/", output)
        self.assertIn("\nAccept: application/json\n", output)
        self.assertIn("\nContent-Type: text/plain\n", output)  # request
        self.assertIn("\n\nRequest body\n", output)
        self.assertIn("\n----- Response\n", output)
        self.assertIn("\nHTTP 200 OK\n", output)
        self.assertIn("\ncontent-type: application/json", output.lower())  # response

    def test_no_debug_logging(self):
        # Make sure it doesn't output anything when DEBUG_API_REQUESTS is not set
        message = AnymailMessage(
            "Subject", "Text Body", "from@example.com", ["to@example.com"]
        )
        message._payload_init = dict(
            data="Request body",
            headers={
                "Content-Type": "text/plain",
                "Accept": "application/json",
            },
        )
        with self.assertPrints("", match="equal"):
            message.send()
