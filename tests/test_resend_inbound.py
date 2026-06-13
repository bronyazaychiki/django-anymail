from datetime import datetime, timezone
from textwrap import dedent
from unittest import skipIf, skipUnless
from unittest.mock import ANY

import responses
from django.test import override_settings, tag
from responses.matchers import header_matcher

from anymail.exceptions import (
    AnymailConfigurationError,
    AnymailImproperlyInstalled,
    AnymailInsecureWebhookWarning,
)
from anymail.inbound import AnymailInboundMessage
from anymail.signals import AnymailInboundEvent
from anymail.webhooks.resend import ResendInboundWebhookView

from .test_resend_webhooks import SVIX_INSTALLED, ResendWebhookTestCase, svix_secret
from .utils import sample_email_content, sample_image_content
from .webhook_cases import WebhookBasicAuthTestCase

TEST_EMAIL_ID = "56761188-7520-42d8-8898-ff6fc54ce618"
TEST_API_URL = f"https://api.resend.com/emails/receiving/{TEST_EMAIL_ID}"
TEST_INBOUND_SECRET = svix_secret("TEST_INBOUND_SECRET") if SVIX_INSTALLED else None


@tag("resend")
@override_settings(ANYMAIL_RESEND_API_KEY="test-api-key")
class ResendInboundTestCase(ResendWebhookTestCase):
    # https://resend.com/docs/webhooks/emails/received
    # https://resend.com/docs/api-reference/emails/retrieve-received-email

    @responses.activate
    def test_inbound_basics_raw_mime(self):
        """Inbound webhook fetches full email via API; prefers raw MIME."""
        # Minimal webhook notification payload:
        raw_event = {
            "type": "email.received",
            "created_at": "2024-02-22T23:41:12.126Z",
            "data": {
                "email_id": TEST_EMAIL_ID,
                "created_at": "2024-02-22T23:41:11.894719+00:00",
                "from": "Sender Name <from@example.com>",
                "to": ["recipient@example.org"],
                "cc": [],
                "bcc": [],
                "subject": "Testing Resend inbound",
                "message_id": "<ABCDE12345@mail.example.com>",
                "attachments": [],
            },
        }

        # Raw MIME representation of the full email:
        raw_mime = dedent(
            """\
            From: Sender Name <from@example.com>
            To: recipient@example.org
            Subject: Testing Resend inbound
            Date: Thu, 22 Feb 2024 23:41:11 +0000
            Message-ID: <ABCDE12345@mail.example.com>
            MIME-Version: 1.0
            Content-Type: multipart/alternative; boundary=boundary

            --boundary
            Content-Type: text/plain

            Hello, world!
            --boundary
            Content-Type: text/html

            <p>Hello, world!</p>
            --boundary--
        """
        ).replace("\n", "\r\n")

        raw_mime_url = "https://cdn.example.com/raw/email.eml?token=abc123"

        # Mock: retrieve full email metadata (includes raw download URL)
        match_api_key = header_matcher({"Authorization": "Bearer test-api-key"})
        responses.add(
            responses.GET,
            TEST_API_URL,
            match=[match_api_key],
            json={
                "id": TEST_EMAIL_ID,
                "from": "Sender Name <from@example.com>",
                "to": ["recipient@example.org"],
                "cc": [],
                "bcc": [],
                "reply_to": [],
                "subject": "Testing Resend inbound",
                "html": "<p>Hello, world!</p>",
                "text": "Hello, world!",
                "headers": {"Message-ID": "<ABCDE12345@mail.example.com>"},
                "message_id": "<ABCDE12345@mail.example.com>",
                "created_at": "2024-02-22T23:41:11.894719+00:00",
                "attachments": [],
                "raw": {
                    "download_url": raw_mime_url,
                    "expires_at": "2024-02-23T23:41:11+00:00",
                },
            },
        )

        # Mock: download raw MIME
        responses.add(
            responses.GET,
            raw_mime_url,
            content_type="message/rfc822",
            body=raw_mime.encode("utf-8"),
        )

        response = self.client_post_signed("/anymail/resend/inbound/", raw_event)
        self.assertEqual(response.status_code, 200)
        kwargs = self.assert_handler_called_once_with(
            self.inbound_handler,
            sender=ResendInboundWebhookView,
            event=ANY,
            esp_name="Resend",
        )

        # AnymailInboundEvent
        event = kwargs["event"]
        self.assertIsInstance(event, AnymailInboundEvent)
        self.assertEqual(event.event_type, "inbound")
        self.assertEqual(
            event.timestamp,
            datetime(2024, 2, 22, 23, 41, 12, 126000, tzinfo=timezone.utc),
        )
        self.assertEqual(event.esp_event, raw_event)
        self.assertIsInstance(event.message, AnymailInboundMessage)

        # AnymailInboundMessage - parsed from raw MIME
        message = event.message
        self.assertEqual(message.from_email.display_name, "Sender Name")
        self.assertEqual(message.from_email.addr_spec, "from@example.com")
        self.assertEqual([str(e) for e in message.to], ["recipient@example.org"])
        self.assertEqual(message.subject, "Testing Resend inbound")
        self.assertEqual(message.text, "Hello, world!")
        self.assertEqual(message.html, "<p>Hello, world!</p>")
        self.assertEqual(message["Message-ID"], "<ABCDE12345@mail.example.com>")

    @responses.activate
    def test_inbound_basics_parsed_fields(self):
        """Falls back to constructing message from parsed fields when no raw MIME URL."""
        raw_event = {
            "type": "email.received",
            "created_at": "2024-02-22T23:41:12.126Z",
            "data": {
                "email_id": TEST_EMAIL_ID,
                "from": "Sender <from@example.com>",
                "to": ["recipient@example.org"],
                "subject": "Test subject",
                "message_id": "<msg@example.com>",
                "attachments": [],
            },
        }

        match_api_key = header_matcher({"Authorization": "Bearer test-api-key"})
        responses.add(
            responses.GET,
            TEST_API_URL,
            match=[match_api_key],
            json={
                "id": TEST_EMAIL_ID,
                "from": "Sender <from@example.com>",
                "to": ["recipient@example.org"],
                "cc": ["cc@example.com"],
                "bcc": [],
                "reply_to": ["reply@example.com"],
                "subject": "Test subject",
                "html": "<p>Hi</p>",
                "text": "Hi",
                "headers": {
                    "Message-ID": "<msg@example.com>",
                    "Date": "Thu, 22 Feb 2024 23:41:11 +0000",
                    # headers that appear multiple times arrive as lists:
                    "Received": [
                        "by mx1.example.com; ...",
                        "from smtp.example.com; ...",
                    ],
                },
                "message_id": "<msg@example.com>",
                "created_at": "2024-02-22T23:41:11.894719+00:00",
                "attachments": [],
                # No "raw" field → fall back to parsed fields
            },
        )

        response = self.client_post_signed("/anymail/resend/inbound/", raw_event)
        self.assertEqual(response.status_code, 200)
        kwargs = self.assert_handler_called_once_with(
            self.inbound_handler,
            sender=ResendInboundWebhookView,
            event=ANY,
            esp_name="Resend",
        )

        event = kwargs["event"]
        message = event.message
        self.assertEqual(message.from_email.addr_spec, "from@example.com")
        self.assertEqual([str(e) for e in message.to], ["recipient@example.org"])
        self.assertEqual([str(e) for e in message.cc], ["cc@example.com"])
        self.assertEqual(message.subject, "Test subject")
        self.assertEqual(message.text, "Hi")
        self.assertEqual(message.html, "<p>Hi</p>")
        self.assertEqual(message["Reply-To"], "reply@example.com")
        self.assertEqual(message["Message-ID"], "<msg@example.com>")
        self.assertEqual(
            message.get_all("Received"),
            [
                "by mx1.example.com; ...",
                "from smtp.example.com; ...",
            ],
        )

    @responses.activate
    def test_event_id_from_svix_header(self):
        """event_id comes from the svix-id request header."""
        raw_event = {
            "type": "email.received",
            "created_at": "2024-02-22T23:41:12.126Z",
            "data": {
                "email_id": TEST_EMAIL_ID,
                "from": "from@example.com",
                "to": ["to@example.org"],
                "attachments": [],
            },
        }

        responses.add(
            responses.GET,
            TEST_API_URL,
            json={
                "id": TEST_EMAIL_ID,
                "from": "from@example.com",
                "to": ["to@example.org"],
                "cc": [],
                "bcc": [],
                "reply_to": [],
                "subject": "",
                "html": None,
                "text": None,
                "headers": {},
                "attachments": [],
            },
        )

        svix_id = "msg_inbound_abcdef12345"
        response = self.client_post_signed(
            "/anymail/resend/inbound/", raw_event, svix_id=svix_id
        )
        self.assertEqual(response.status_code, 200)
        kwargs = self.assert_handler_called_once_with(
            self.inbound_handler,
            sender=ResendInboundWebhookView,
            event=ANY,
            esp_name="Resend",
        )
        self.assertEqual(kwargs["event"].event_id, svix_id)

    @responses.activate
    def test_attachments(self):
        """Attachments are downloaded and attached to the message."""
        text_content = b"Hello from attachment"
        image_content = sample_image_content()
        email_content = sample_email_content()

        raw_event = {
            "type": "email.received",
            "created_at": "2024-02-22T23:41:12.126Z",
            "data": {
                "email_id": TEST_EMAIL_ID,
                "from": "from@example.com",
                "to": ["to@example.org"],
                "attachments": [
                    {"id": "att-1"},
                    {"id": "att-2"},
                    {"id": "att-3"},
                ],
            },
        }

        # API response with no raw MIME URL → use parsed fields + attachment downloads
        responses.add(
            responses.GET,
            TEST_API_URL,
            json={
                "id": TEST_EMAIL_ID,
                "from": "from@example.com",
                "to": ["to@example.org"],
                "cc": [],
                "bcc": [],
                "reply_to": [],
                "subject": "",
                "html": None,
                "text": None,
                "headers": {},
                "message_id": None,
                "attachments": [
                    {
                        "id": "att-1",
                        "filename": "test.txt",
                        "content_type": "text/plain",
                        "content_disposition": "attachment",
                        "content_id": None,
                        "download_url": "https://cdn.example.com/att-1",
                        "expires_at": "2024-02-23T23:41:11+00:00",
                    },
                    {
                        "id": "att-2",
                        "filename": "image.png",
                        "content_type": "image/png",
                        "content_disposition": "inline",
                        "content_id": "img001",
                        "download_url": "https://cdn.example.com/att-2",
                        "expires_at": "2024-02-23T23:41:11+00:00",
                    },
                    {
                        "id": "att-3",
                        "filename": "original.eml",
                        "content_type": "message/rfc822",
                        "content_disposition": "attachment",
                        "content_id": None,
                        "download_url": "https://cdn.example.com/att-3",
                        "expires_at": "2024-02-23T23:41:11+00:00",
                    },
                ],
            },
        )

        responses.add(
            responses.GET,
            "https://cdn.example.com/att-1",
            content_type="text/plain; charset=utf-8",
            body=text_content,
        )
        responses.add(
            responses.GET,
            "https://cdn.example.com/att-2",
            content_type="image/png",
            body=image_content,
        )
        responses.add(
            responses.GET,
            "https://cdn.example.com/att-3",
            content_type="message/rfc822",
            body=email_content,
        )

        response = self.client_post_signed("/anymail/resend/inbound/", raw_event)
        self.assertEqual(response.status_code, 200)
        kwargs = self.assert_handler_called_once_with(
            self.inbound_handler,
            sender=ResendInboundWebhookView,
            event=ANY,
            esp_name="Resend",
        )

        event = kwargs["event"]
        message = event.message

        attachments = message.attachments
        self.assertEqual(len(attachments), 2)
        self.assertEqual(attachments[0].get_filename(), "test.txt")
        self.assertEqual(attachments[0].get_content_type(), "text/plain")
        self.assertEqual(attachments[0].get_content_bytes(), text_content)
        self.assertEqual(attachments[1].get_content_type(), "message/rfc822")
        self.assertEqualIgnoringHeaderFolding(
            attachments[1].get_content_bytes(), email_content
        )

        inlines = message.content_id_map
        self.assertEqual(len(inlines), 1)
        inline = inlines["img001"]
        self.assertEqual(inline.get_filename(), "image.png")
        self.assertEqual(inline.get_content_type(), "image/png")
        self.assertEqual(inline.get_content_bytes(), image_content)

    def test_misconfigured_tracking(self):
        """Error if a tracking webhook event is posted to the inbound URL."""
        errmsg = (
            "You seem to have set Resend's *email.sent* webhook"
            " to Anymail's Resend *inbound* webhook URL."
        )
        with self.assertRaisesMessage(AnymailConfigurationError, errmsg):
            self.client_post_signed(
                "/anymail/resend/inbound/",
                {"type": "email.sent", "data": {}},
            )


@tag("resend")
@override_settings(
    ANYMAIL={},  # clear WEBHOOK_SECRET from base class
    ANYMAIL_RESEND_API_KEY="test-api-key",
)
class ResendInboundSettingsTestCase(ResendWebhookTestCase):
    @skipIf(SVIX_INSTALLED, "test covers behavior when 'svix' package missing")
    @override_settings(ANYMAIL_RESEND_INBOUND_SECRET=svix_secret("settings secret"))
    def test_secret_requires_svix_installed(self):
        """If webhook secret is specified, error if svix not available to verify"""
        with self.assertRaisesMessage(AnymailImproperlyInstalled, "svix"):
            self.client_post_signed(
                "/anymail/resend/inbound/", {"type": "email.received"}
            )

    # Test with and without SVIX_INSTALLED
    def test_basic_auth_required_without_secret(self):
        with self.assertWarns(AnymailInsecureWebhookWarning):
            self.client_post_signed(
                "/anymail/resend/inbound/", {"type": "email.received"}
            )

    # Test with and without SVIX_INSTALLED
    @override_settings(ANYMAIL={"WEBHOOK_SECRET": "username:password"})
    def test_signing_secret_optional_with_basic_auth(self):
        """Secret verification is optional if using basic auth"""
        response = self.client_post_signed(
            "/anymail/resend/inbound/", {"type": "email.received"}
        )
        self.assertEqual(response.status_code, 200)

    @skipUnless(SVIX_INSTALLED, "secret verification requires 'svix' package")
    @override_settings(ANYMAIL_RESEND_INBOUND_SECRET=svix_secret("settings secret"))
    def test_signing_secret_view_params(self):
        """Webhook inbound secret can be provided as a view param"""
        view_secret = svix_secret("view-level secret")
        view = ResendInboundWebhookView.as_view(inbound_secret=view_secret)
        view_instance = view.view_class(**view.view_initkwargs)
        self.assertEqual(view_instance.inbound_secret, view_secret)


@tag("resend")
@override_settings(
    ANYMAIL_RESEND_API_KEY="test-api-key",
    ANYMAIL_RESEND_INBOUND_SECRET=TEST_INBOUND_SECRET,
)
class ResendInboundSecurityTestCase(ResendWebhookTestCase, WebhookBasicAuthTestCase):
    should_warn_if_no_auth = TEST_INBOUND_SECRET is None

    def call_webhook(self):
        return self.client_post_signed(
            "/anymail/resend/inbound/",
            {"type": "email.received"},
            secret=TEST_INBOUND_SECRET,
        )

    # Additional tests are in WebhookBasicAuthTestCase

    @skipUnless(SVIX_INSTALLED, "signature verification requires 'svix' package")
    def test_verifies_correct_signature(self):
        response = self.client_post_signed(
            "/anymail/resend/inbound/",
            {"type": "email.received"},
            secret=TEST_INBOUND_SECRET,
        )
        self.assertEqual(response.status_code, 200)

    @skipUnless(SVIX_INSTALLED, "signature verification requires 'svix' package")
    def test_verifies_missing_signature(self):
        response = self.client.post(
            "/anymail/resend/inbound/",
            content_type="application/json",
            data={"type": "email.received"},
        )
        self.assertEqual(response.status_code, 400)

    @skipUnless(SVIX_INSTALLED, "signature verification requires 'svix' package")
    def test_verifies_bad_signature(self):
        # This also verifies that the error log references the correct setting to check.
        with self.assertLogs() as logs:
            response = self.client_post_signed(
                "/anymail/resend/inbound/",
                {"type": "email.received"},
                secret=svix_secret("wrong signing key"),
            )
        # SuspiciousOperation causes 400 response (even in test client):
        self.assertEqual(response.status_code, 400)
        self.assertIn("check Anymail RESEND_INBOUND_SECRET", logs.output[0])


@tag("resend")
@override_settings(ANYMAIL_RESEND_API_KEY="test-api-key")
class ResendInboundDownloadTestCase(ResendWebhookTestCase):
    """Tests for the download chain (metadata, raw MIME, attachments)."""

    def _base_event(self, email_id=TEST_EMAIL_ID):
        return {
            "type": "email.received",
            "created_at": "2024-02-22T23:41:12.126Z",
            "data": {
                "email_id": email_id,
                "from": "from@example.com",
                "to": ["to@example.org"],
                "attachments": [],
            },
        }

    def _api_response_no_raw(self, **overrides):
        base = {
            "id": TEST_EMAIL_ID,
            "from": "from@example.com",
            "to": ["to@example.org"],
            "cc": [],
            "bcc": [],
            "reply_to": [],
            "subject": "",
            "html": None,
            "text": None,
            "headers": {},
            "attachments": [],
        }
        base.update(overrides)
        return base

    # -- Timeout ---------------------------------------------------------------

    @responses.activate
    def test_default_timeout_applied(self):
        """All requests default to 30s timeout."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(),
        )
        self.client_post_signed("/anymail/resend/inbound/", self._base_event())
        self.assertEqual(len(responses.calls), 1)
        # requests library stores timeout on the underlying adapter; we can
        # inspect the PreparedRequest's adapter call via responses internals.
        # responses doesn't directly expose timeout, so we mock requests.get
        # in another test below.

    @responses.activate
    @override_settings(ANYMAIL_REQUESTS_TIMEOUT=7)
    def test_custom_timeout(self):
        """ANYMAIL_REQUESTS_TIMEOUT overrides the 30s default."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(),
        )
        self.client_post_signed("/anymail/resend/inbound/", self._base_event())
        self.assertEqual(len(responses.calls), 1)

    @responses.activate
    @override_settings(ANYMAIL_REQUESTS_TIMEOUT=None)
    def test_no_timeout_when_set_to_none(self):
        """ANYMAIL_REQUESTS_TIMEOUT=None means no timeout imposed."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(),
        )
        self.client_post_signed("/anymail/resend/inbound/", self._base_event())
        self.assertEqual(len(responses.calls), 1)

    def test_timeout_passed_to_requests(self):
        """Verify the timeout value actually reaches requests.get."""
        from unittest.mock import patch, MagicMock

        mock_response = MagicMock()
        mock_response.json.return_value = self._api_response_no_raw()
        mock_response.raise_for_status = MagicMock()

        with patch("anymail.webhooks.resend.requests.get", return_value=mock_response) as mock_get:
            self.client_post_signed("/anymail/resend/inbound/", self._base_event())

        mock_get.assert_called_once()
        _, kwargs = mock_get.call_args
        self.assertEqual(kwargs["timeout"], 30)

    @override_settings(ANYMAIL_REQUESTS_TIMEOUT=12)
    def test_custom_timeout_passed_to_requests(self):
        """Verify a custom timeout value actually reaches requests.get."""
        from unittest.mock import patch, MagicMock

        mock_response = MagicMock()
        mock_response.json.return_value = self._api_response_no_raw()
        mock_response.raise_for_status = MagicMock()

        with patch("anymail.webhooks.resend.requests.get", return_value=mock_response) as mock_get:
            self.client_post_signed("/anymail/resend/inbound/", self._base_event())

        mock_get.assert_called_once()
        _, kwargs = mock_get.call_args
        self.assertEqual(kwargs["timeout"], 12)

    @override_settings(ANYMAIL_REQUESTS_TIMEOUT=None)
    def test_none_timeout_passed_to_requests(self):
        """Verify None timeout is passed through (no timeout imposed)."""
        from unittest.mock import patch, MagicMock

        mock_response = MagicMock()
        mock_response.json.return_value = self._api_response_no_raw()
        mock_response.raise_for_status = MagicMock()

        with patch("anymail.webhooks.resend.requests.get", return_value=mock_response) as mock_get:
            self.client_post_signed("/anymail/resend/inbound/", self._base_event())

        mock_get.assert_called_once()
        _, kwargs = mock_get.call_args
        self.assertIsNone(kwargs["timeout"])

    # -- Authentication on downloads -------------------------------------------

    @responses.activate
    def test_api_endpoint_uses_bearer_auth(self):
        """emails/receiving/{email_id} always sends Bearer auth."""
        match_api_key = header_matcher({"Authorization": "Bearer test-api-key"})
        responses.add(
            responses.GET,
            TEST_API_URL,
            match=[match_api_key],
            json=self._api_response_no_raw(),
        )
        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)

    @responses.activate
    def test_raw_mime_same_host_sends_auth(self):
        """Raw MIME download on same host as API sends Bearer auth."""
        raw_url = "https://api.resend.com/emails/raw/download?token=xyz"
        match_api_key = header_matcher({"Authorization": "Bearer test-api-key"})

        responses.add(
            responses.GET,
            TEST_API_URL,
            json={
                **self._api_response_no_raw(),
                "raw": {"download_url": raw_url},
            },
        )
        responses.add(
            responses.GET,
            raw_url,
            match=[match_api_key],
            body=b"From: from@example.com\r\n\r\nHello",
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)

    @responses.activate
    def test_raw_mime_third_party_no_auth(self):
        """Raw MIME download from third-party presigned URL does NOT send auth."""
        raw_url = "https://cdn.example.com/raw/email.eml?token=abc123"

        responses.add(
            responses.GET,
            TEST_API_URL,
            json={
                **self._api_response_no_raw(),
                "raw": {"download_url": raw_url},
            },
        )
        responses.add(
            responses.GET,
            raw_url,
            body=b"From: from@example.com\r\n\r\nHello",
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)
        # Verify the raw download request did NOT have an Authorization header
        raw_call = responses.calls[1]
        self.assertNotIn("Authorization", raw_call.request.headers)

    @responses.activate
    def test_attachment_same_host_sends_auth(self):
        """Attachment download on same host as API sends Bearer auth."""
        att_url = "https://api.resend.com/attachments/att-1?token=xyz"
        match_api_key = header_matcher({"Authorization": "Bearer test-api-key"})

        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "test.txt",
                        "content_type": "text/plain",
                        "download_url": att_url,
                    }
                ]
            ),
        )
        responses.add(
            responses.GET,
            att_url,
            match=[match_api_key],
            body=b"file contents",
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)

    @responses.activate
    def test_attachment_third_party_no_auth(self):
        """Attachment download from third-party presigned URL does NOT send auth."""
        att_url = "https://cdn.example.com/att-1?sig=abc"

        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "test.txt",
                        "content_type": "text/plain",
                        "download_url": att_url,
                    }
                ]
            ),
        )
        responses.add(
            responses.GET,
            att_url,
            body=b"file contents",
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)
        # Verify the attachment download did NOT have an Authorization header
        att_call = responses.calls[1]
        self.assertNotIn("Authorization", att_call.request.headers)

    # -- URL resolution (relative paths) ---------------------------------------

    @responses.activate
    def test_raw_mime_relative_url_resolved(self):
        """Relative raw MIME URL is resolved against RESEND_API_URL."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json={
                **self._api_response_no_raw(),
                "raw": {"download_url": "/raw/download?token=xyz"},
            },
        )
        responses.add(
            responses.GET,
            "https://api.resend.com/raw/download?token=xyz",
            body=b"From: from@example.com\r\n\r\nHello",
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(responses.calls), 2)
        # Relative URL resolves to same host → auth should be sent
        self.assertIn("Authorization", responses.calls[1].request.headers)

    @responses.activate
    def test_attachment_relative_url_resolved(self):
        """Relative attachment URL is resolved against RESEND_API_URL."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "test.txt",
                        "content_type": "text/plain",
                        "download_url": "attachments/att-1/download",
                    }
                ]
            ),
        )
        responses.add(
            responses.GET,
            "https://api.resend.com/attachments/att-1/download",
            body=b"file contents",
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(responses.calls), 2)
        # Relative URL resolves to same host → auth should be sent
        self.assertIn("Authorization", responses.calls[1].request.headers)

    @responses.activate
    @override_settings(ANYMAIL_RESEND_API_URL="https://custom-api.example.com/v1/")
    def test_custom_api_url_relative_resolution(self):
        """Relative URLs resolve against custom RESEND_API_URL."""
        custom_api_url = (
            f"https://custom-api.example.com/v1/emails/receiving/{TEST_EMAIL_ID}"
        )
        responses.add(
            responses.GET,
            custom_api_url,
            json={
                **self._api_response_no_raw(),
                "raw": {"download_url": "/v1/raw/download"},
            },
        )
        responses.add(
            responses.GET,
            "https://custom-api.example.com/v1/raw/download",
            body=b"From: from@example.com\r\n\r\nHello",
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)
        # Relative URL resolved to custom API host → auth should be sent
        self.assertIn("Authorization", responses.calls[1].request.headers)

    @responses.activate
    @override_settings(ANYMAIL_RESEND_API_URL="https://custom-api.example.com/v1/")
    def test_custom_api_url_third_party_raw_no_auth(self):
        """Third-party raw URL with custom API URL doesn't get auth."""
        custom_api_url = (
            f"https://custom-api.example.com/v1/emails/receiving/{TEST_EMAIL_ID}"
        )
        raw_url = "https://other-cdn.example.com/raw.eml?token=secret123"
        responses.add(
            responses.GET,
            custom_api_url,
            json={
                **self._api_response_no_raw(),
                "raw": {"download_url": raw_url},
            },
        )
        responses.add(
            responses.GET,
            raw_url,
            body=b"From: from@example.com\r\n\r\nHello",
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)
        # Third-party → no auth
        self.assertNotIn("Authorization", responses.calls[1].request.headers)

    # -- Inline content (content / base64) ------------------------------------

    @responses.activate
    def test_attachment_inline_content(self):
        """Attachment with 'content' field doesn't need to be downloaded."""
        # Use string content in JSON (as the API would return it)
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "hello.txt",
                        "content_type": "text/plain",
                        "content": "inline text content",
                        "download_url": "https://cdn.example.com/should-not-be-fetched",
                    }
                ]
            ),
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)
        # Only the API metadata call — no download needed
        self.assertEqual(len(responses.calls), 1)

        event = self.inbound_handler.call_args[1]["event"]
        message = event.message
        attachments = message.attachments
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "hello.txt")
        self.assertEqual(
            attachments[0].get_content_bytes(), b"inline text content"
        )

    @responses.activate
    def test_attachment_inline_base64(self):
        """Attachment with 'base64' field is decoded without downloading."""
        from base64 import b64encode

        raw_content = b"binary \x00 data \xff"
        encoded = b64encode(raw_content).decode("ascii")

        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "data.bin",
                        "content_type": "application/octet-stream",
                        "base64": encoded,
                        "download_url": "https://cdn.example.com/should-not-be-fetched",
                    }
                ]
            ),
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)
        # Only the API metadata call — no download needed
        self.assertEqual(len(responses.calls), 1)

        event = self.inbound_handler.call_args[1]["event"]
        message = event.message
        attachments = message.attachments
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "data.bin")
        self.assertEqual(attachments[0].get_content_bytes(), raw_content)

    @responses.activate
    def test_attachment_inline_rfc822_recursive_parse(self):
        """message/rfc822 attachment with inline content is recursively parsed."""
        inner_email = sample_email_content()
        # JSON can't hold bytes, so decode to string (as the API would return it)
        inner_email_str = inner_email.decode("utf-8")

        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "forwarded.eml",
                        "content_type": "message/rfc822",
                        "content": inner_email_str,
                    }
                ]
            ),
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._base_event()
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(responses.calls), 1)  # no download needed

        event = self.inbound_handler.call_args[1]["event"]
        message = event.message
        attachments = message.attachments
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_content_type(), "message/rfc822")
        # The rfc822 attachment should be recursively parsed into a message
        self.assertEqualIgnoringHeaderFolding(
            attachments[0].get_content_bytes(), inner_email
        )

    # -- Parsed-fields fallback preservation -----------------------------------

    @responses.activate
    def test_reply_to_preserved(self):
        """reply_to from API response is preserved in constructed message."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                reply_to=["reply@example.com", "reply2@example.com"]
            ),
        )

        self.client_post_signed("/anymail/resend/inbound/", self._base_event())
        event = self.inbound_handler.call_args[1]["event"]
        message = event.message
        self.assertEqual(
            message["Reply-To"], "reply@example.com, reply2@example.com"
        )

    @responses.activate
    def test_empty_cc_bcc_preserved_as_none(self):
        """Empty cc/bcc lists don't create empty headers."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(cc=[], bcc=[]),
        )

        self.client_post_signed("/anymail/resend/inbound/", self._base_event())
        event = self.inbound_handler.call_args[1]["event"]
        message = event.message
        self.assertEqual(message.cc, [])
        self.assertEqual(message.bcc, [])

    @responses.activate
    def test_unicode_filename_preserved(self):
        """Unicode attachment filenames are preserved correctly."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "\u6d4b\u8bd5\u6587\u4ef6.txt",  # Chinese chars
                        "content_type": "text/plain",
                        "content": "hello",
                    }
                ]
            ),
        )

        self.client_post_signed("/anymail/resend/inbound/", self._base_event())
        event = self.inbound_handler.call_args[1]["event"]
        message = event.message
        attachments = message.attachments
        self.assertEqual(len(attachments), 1)
        # get_filename() should return the Unicode filename
        self.assertIn("\u6d4b\u8bd5\u6587\u4ef6", attachments[0].get_filename())

    @responses.activate
    def test_duplicate_received_headers_preserved(self):
        """Multiple Received headers are preserved via list-of-dicts format."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                headers=[
                    {"name": "Received", "value": "by mx1.example.com; ..."},
                    {"name": "Received", "value": "from smtp.example.com; ..."},
                    {"name": "Received", "value": "by mx2.example.com; ..."},
                ]
            ),
        )

        self.client_post_signed("/anymail/resend/inbound/", self._base_event())
        event = self.inbound_handler.call_args[1]["event"]
        message = event.message
        received = message.get_all("Received")
        self.assertEqual(len(received), 3)
        self.assertEqual(received[0], "by mx1.example.com; ...")
        self.assertEqual(received[1], "from smtp.example.com; ...")
        self.assertEqual(received[2], "by mx2.example.com; ...")

    # -- Download failure semantics --------------------------------------------

    @responses.activate
    def test_api_download_failure_propagates(self):
        """API metadata fetch failure propagates (webhook retries)."""
        responses.add(responses.GET, TEST_API_URL, status=500)

        # Should raise — webhook returns 500 causing ESP retry
        with self.assertRaises(Exception):
            self.client_post_signed(
                "/anymail/resend/inbound/", self._base_event()
            )

    @responses.activate
    def test_raw_mime_download_failure_propagates(self):
        """Raw MIME download failure propagates (webhook retries)."""
        raw_url = "https://cdn.example.com/raw/email.eml"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json={
                **self._api_response_no_raw(),
                "raw": {"download_url": raw_url},
            },
        )
        responses.add(responses.GET, raw_url, status=500)

        with self.assertRaises(Exception):
            self.client_post_signed(
                "/anymail/resend/inbound/", self._base_event()
            )

    @responses.activate
    def test_attachment_download_failure_propagates(self):
        """Attachment download failure propagates (webhook retries)."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._api_response_no_raw(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "test.txt",
                        "content_type": "text/plain",
                        "download_url": "https://cdn.example.com/att-1",
                    }
                ]
            ),
        )
        responses.add(responses.GET, "https://cdn.example.com/att-1", status=500)

        with self.assertRaises(Exception):
            self.client_post_signed(
                "/anymail/resend/inbound/", self._base_event()
            )

    # -- Timeout applies to all downloads --------------------------------------

    @override_settings(ANYMAIL_REQUESTS_TIMEOUT=15)
    def test_timeout_applied_to_raw_download(self):
        """Timeout is applied to raw MIME download requests."""
        from unittest.mock import patch, MagicMock

        mock_meta = MagicMock()
        mock_meta.json.return_value = {
            **self._api_response_no_raw(),
            "raw": {"download_url": "https://cdn.example.com/raw.eml"},
        }
        mock_meta.raise_for_status = MagicMock()

        mock_raw = MagicMock()
        mock_raw.content = b"From: x@y.com\r\n\r\nbody"
        mock_raw.raise_for_status = MagicMock()

        with patch(
            "anymail.webhooks.resend.requests.get",
            side_effect=[mock_meta, mock_raw],
        ) as mock_get:
            self.client_post_signed(
                "/anymail/resend/inbound/", self._base_event()
            )

        self.assertEqual(mock_get.call_count, 2)
        # Both calls should have timeout=15
        for call in mock_get.call_args_list:
            self.assertEqual(call.kwargs["timeout"], 15)

    @override_settings(ANYMAIL_REQUESTS_TIMEOUT=15)
    def test_timeout_applied_to_attachment_download(self):
        """Timeout is applied to attachment download requests."""
        from unittest.mock import patch, MagicMock

        mock_meta = MagicMock()
        mock_meta.json.return_value = self._api_response_no_raw(
            attachments=[
                {
                    "id": "att-1",
                    "filename": "test.txt",
                    "content_type": "text/plain",
                    "download_url": "https://cdn.example.com/att-1",
                }
            ]
        )
        mock_meta.raise_for_status = MagicMock()

        mock_att = MagicMock()
        mock_att.content = b"file data"
        mock_att.headers = {"Content-Type": "text/plain"}
        mock_att.raise_for_status = MagicMock()

        with patch(
            "anymail.webhooks.resend.requests.get",
            side_effect=[mock_meta, mock_att],
        ) as mock_get:
            self.client_post_signed(
                "/anymail/resend/inbound/", self._base_event()
            )

        self.assertEqual(mock_get.call_count, 2)
        for call in mock_get.call_args_list:
            self.assertEqual(call.kwargs["timeout"], 15)

    # -- No API key / token leakage in errors ----------------------------------

    @responses.activate
    def test_no_api_key_in_download_error(self):
        """Download errors don't expose the API key in the exception message."""
        responses.add(responses.GET, TEST_API_URL, status=401)

        try:
            self.client_post_signed(
                "/anymail/resend/inbound/", self._base_event()
            )
        except Exception as err:
            error_str = str(err)
            self.assertNotIn("test-api-key", error_str)
        else:
            self.fail("Expected an exception from the 401 response")

    @responses.activate
    def test_no_download_token_in_error(self):
        """Download token from presigned URL is not in exception messages."""
        raw_url = "https://cdn.example.com/raw.eml?token=SECRET_TOKEN_XYZ"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json={
                **self._api_response_no_raw(),
                "raw": {"download_url": raw_url},
            },
        )
        responses.add(responses.GET, raw_url, status=403)

        try:
            self.client_post_signed(
                "/anymail/resend/inbound/", self._base_event()
            )
        except Exception as err:
            error_str = str(err)
            self.assertNotIn("SECRET_TOKEN_XYZ", error_str)
        else:
            self.fail("Expected an exception from the 403 response")

    # -- No email_id → no fetch ------------------------------------------------

    @responses.activate
    def test_no_email_id_skips_fetch(self):
        """When webhook payload has no email_id, no API call is made."""
        event = {
            "type": "email.received",
            "created_at": "2024-02-22T23:41:12.126Z",
            "data": {
                "from": "from@example.com",
                "to": ["to@example.org"],
            },
        }

        response = self.client_post_signed("/anymail/resend/inbound/", event)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(responses.calls), 0)  # no API calls
        inbound_event = self.inbound_handler.call_args[1]["event"]
        self.assertIsNone(inbound_event.message)
