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

    #
    # Transport settings: proxies, verify, cert
    #

    def test_transport_defaults_not_passed(self):
        """When no transport settings configured, proxies/verify/cert are not passed"""
        self.message.send()
        self.assertIsNone(self.get_api_call_arg("proxies", required=False))
        self.assertIsNone(self.get_api_call_arg("verify", required=False))
        self.assertIsNone(self.get_api_call_arg("cert", required=False))

    @override_settings(ANYMAIL={"REQUESTS_PROXIES": {"https": "http://proxy:8080"}})
    def test_global_proxies_via_anymail_dict(self):
        """ANYMAIL['REQUESTS_PROXIES'] is passed as proxies to requests"""
        self.message.send()
        self.assertEqual(
            self.get_api_call_arg("proxies"), {"https": "http://proxy:8080"}
        )

    @override_settings(ANYMAIL_REQUESTS_VERIFY=False)
    def test_global_verify_false(self):
        """ANYMAIL_REQUESTS_VERIFY=False is passed through as verify=False"""
        self.message.send()
        self.assertIs(self.get_api_call_arg("verify"), False)

    @override_settings(ANYMAIL={"REQUESTS_CERT": "/path/to/client.pem"})
    def test_global_cert_string(self):
        """ANYMAIL['REQUESTS_CERT'] as a path string is passed through as cert"""
        self.message.send()
        self.assertEqual(self.get_api_call_arg("cert"), "/path/to/client.pem")

    @override_settings(ANYMAIL_REQUESTS_CERT=("/path/cert.pem", "/path/key.pem"))
    def test_global_cert_tuple(self):
        """ANYMAIL_REQUESTS_CERT as a (cert, key) tuple is passed through"""
        self.message.send()
        self.assertEqual(
            self.get_api_call_arg("cert"), ("/path/cert.pem", "/path/key.pem")
        )

    @override_settings(ANYMAIL={"REQUESTS_PROXIES": {}})
    def test_global_empty_proxies_dict(self):
        """An empty proxies dict is passed through (not treated as unset)"""
        self.message.send()
        self.assertEqual(self.get_api_call_arg("proxies"), {})

    @override_settings(
        ANYMAIL={"EXAMPLE_REQUESTS_PROXIES": {"https": "http://esp-proxy:9090"}},
    )
    def test_esp_specific_proxies(self):
        """ESP-specific setting (e.g., EXAMPLE_REQUESTS_PROXIES) is used"""
        self.message.send()
        self.assertEqual(
            self.get_api_call_arg("proxies"), {"https": "http://esp-proxy:9090"}
        )

    @override_settings(
        ANYMAIL={
            "REQUESTS_VERIFY": True,
            "EXAMPLE_REQUESTS_VERIFY": False,
        },
    )
    def test_esp_specific_overrides_global(self):
        """ESP-specific setting overrides the global setting"""
        self.message.send()
        self.assertIs(self.get_api_call_arg("verify"), False)

    def test_kwargs_override_proxies(self):
        """get_connection(requests_proxies=...) overrides settings"""
        connection = mail.get_connection(
            requests_proxies={"http": "http://kwarg-proxy:3128"}
        )
        self.message.connection = connection
        self.message.send()
        self.assertEqual(
            self.get_api_call_arg("proxies"), {"http": "http://kwarg-proxy:3128"}
        )

    def test_kwargs_override_verify_false(self):
        """get_connection(requests_verify=False) overrides settings"""
        connection = mail.get_connection(requests_verify=False)
        self.message.connection = connection
        self.message.send()
        self.assertIs(self.get_api_call_arg("verify"), False)

    @override_settings(ANYMAIL={"REQUESTS_VERIFY": True})
    def test_kwargs_override_global_setting(self):
        """kwargs override the global ANYMAIL setting"""
        connection = mail.get_connection(requests_verify=False)
        self.message.connection = connection
        self.message.send()
        self.assertIs(self.get_api_call_arg("verify"), False)

    def test_transport_settings_not_in_payload(self):
        """Transport settings must not leak into request data, headers, or JSON"""
        connection = mail.get_connection(
            requests_proxies={"https": "http://proxy:8080"},
            requests_verify=False,
            requests_cert="/path/to/cert.pem",
        )
        self.message.connection = connection
        self.message.send()

        # Ensure proxies/verify/cert are not in the data or headers
        data = self.get_api_call_arg("data", required=False)
        headers = self.get_api_call_arg("headers", required=False) or {}
        if data:
            data_str = data if isinstance(data, str) else str(data)
            self.assertNotIn("proxy", data_str.lower())
            self.assertNotIn("/path/to/cert.pem", data_str)
        for header_value in headers.values():
            self.assertNotIn("proxy", str(header_value).lower())
            self.assertNotIn("/path/to/cert.pem", str(header_value))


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
