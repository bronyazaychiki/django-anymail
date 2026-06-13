import base64
from contextlib import contextmanager
from datetime import datetime, timezone
from textwrap import dedent
from unittest import mock, skipIf, skipUnless
from unittest.mock import ANY

import requests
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
from anymail.webhooks import resend as resend_webhooks
from anymail.webhooks.resend import ResendInboundWebhookView

from .test_resend_webhooks import SVIX_INSTALLED, ResendWebhookTestCase, svix_secret
from .utils import sample_email_content, sample_image_content
from .webhook_cases import WebhookBasicAuthTestCase

TEST_EMAIL_ID = "56761188-7520-42d8-8898-ff6fc54ce618"
TEST_API_URL = f"https://api.resend.com/emails/receiving/{TEST_EMAIL_ID}"
TEST_INBOUND_SECRET = svix_secret("TEST_INBOUND_SECRET") if SVIX_INSTALLED else None

# A minimal, valid raw MIME message used by several download tests:
SIMPLE_RAW_MIME = (
    "From: Sender <from@example.com>\r\n"
    "To: recipient@example.org\r\n"
    "Subject: Raw subject\r\n"
    "Message-ID: <raw@example.com>\r\n"
    "MIME-Version: 1.0\r\n"
    "Content-Type: text/plain\r\n"
    "\r\n"
    "Raw body\r\n"
).encode("utf-8")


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
        raw_mime = dedent("""\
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
        """).replace("\n", "\r\n")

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

    # --- Helpers for the download-link tests below ---

    def _minimal_event(self, email_id=TEST_EMAIL_ID):
        return {
            "type": "email.received",
            "created_at": "2024-02-22T23:41:12.126Z",
            "data": {"email_id": email_id},
        }

    def _metadata(self, **overrides):
        """A baseline email-metadata API response, with field overrides."""
        data = {
            "id": TEST_EMAIL_ID,
            "from": "from@example.com",
            "to": ["to@example.org"],
            "cc": [],
            "bcc": [],
            "reply_to": [],
            "subject": "Subject",
            "html": None,
            "text": None,
            "headers": {},
            "attachments": [],
        }
        data.update(overrides)
        return data

    def _request_for(self, url_substring):
        """Return the single recorded request whose URL contains url_substring."""
        matches = [
            call.request
            for call in responses.calls
            if url_substring in call.request.url
        ]
        self.assertEqual(
            len(matches),
            1,
            msg="expected exactly one request containing %r, got %r"
            % (url_substring, [call.request.url for call in responses.calls]),
        )
        return matches[0]

    @contextmanager
    def _spy_requests_get(self):
        """Spy on the requests.get used by the webhook (still calls the real one)."""
        real_get = resend_webhooks.requests.get
        with mock.patch.object(
            resend_webhooks.requests, "get", wraps=real_get
        ) as mock_get:
            yield mock_get

    # --- Timeout (ANYMAIL_REQUESTS_TIMEOUT) ---

    @responses.activate
    def test_requests_timeout_applied_to_metadata_and_raw(self):
        """Metadata and raw MIME downloads use ANYMAIL_REQUESTS_TIMEOUT."""
        raw_url = "https://api.resend.com/inbound/raw/sample.eml"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(raw={"download_url": raw_url}),
        )
        responses.add(
            responses.GET, raw_url, content_type="message/rfc822", body=SIMPLE_RAW_MIME
        )

        with override_settings(ANYMAIL_REQUESTS_TIMEOUT=42):
            with self._spy_requests_get() as mock_get:
                response = self.client_post_signed(
                    "/anymail/resend/inbound/", self._minimal_event()
                )

        self.assertEqual(response.status_code, 200)
        timeouts = [call.kwargs.get("timeout") for call in mock_get.call_args_list]
        self.assertEqual(timeouts, [42, 42])

    @responses.activate
    def test_requests_timeout_applied_to_attachment(self):
        """Attachment downloads use ANYMAIL_REQUESTS_TIMEOUT."""
        att_url = "https://api.resend.com/inbound/attachments/att-1"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "test.txt",
                        "content_type": "text/plain",
                        "content_id": None,
                        "download_url": att_url,
                    }
                ]
            ),
        )
        responses.add(
            responses.GET, att_url, content_type="text/plain", body=b"attached"
        )

        with override_settings(ANYMAIL_REQUESTS_TIMEOUT=7):
            with self._spy_requests_get() as mock_get:
                response = self.client_post_signed(
                    "/anymail/resend/inbound/", self._minimal_event()
                )

        self.assertEqual(response.status_code, 200)
        timeouts = [call.kwargs.get("timeout") for call in mock_get.call_args_list]
        self.assertEqual(timeouts, [7, 7])

    @responses.activate
    def test_requests_timeout_none_means_no_timeout(self):
        """ANYMAIL_REQUESTS_TIMEOUT=None imposes no timeout (passes timeout=None)."""
        raw_url = "https://api.resend.com/inbound/raw/sample.eml"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(raw={"download_url": raw_url}),
        )
        responses.add(
            responses.GET, raw_url, content_type="message/rfc822", body=SIMPLE_RAW_MIME
        )

        with override_settings(ANYMAIL_REQUESTS_TIMEOUT=None):
            with self._spy_requests_get() as mock_get:
                response = self.client_post_signed(
                    "/anymail/resend/inbound/", self._minimal_event()
                )

        self.assertEqual(response.status_code, 200)
        timeouts = [call.kwargs.get("timeout") for call in mock_get.call_args_list]
        self.assertEqual(timeouts, [None, None])

    @responses.activate
    def test_requests_timeout_defaults_to_30(self):
        """Without an explicit setting, downloads use the default 30s timeout."""
        raw_url = "https://api.resend.com/inbound/raw/sample.eml"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(raw={"download_url": raw_url}),
        )
        responses.add(
            responses.GET, raw_url, content_type="message/rfc822", body=SIMPLE_RAW_MIME
        )

        with self._spy_requests_get() as mock_get:
            response = self.client_post_signed(
                "/anymail/resend/inbound/", self._minimal_event()
            )

        self.assertEqual(response.status_code, 200)
        timeouts = [call.kwargs.get("timeout") for call in mock_get.call_args_list]
        self.assertEqual(timeouts, [30, 30])

    # --- Authentication of raw MIME / attachment download URLs ---

    @responses.activate
    def test_raw_mime_relative_url_authenticated(self):
        """A relative raw download_url is resolved against RESEND_API_URL and authed."""
        # Relative path (no scheme/host) must join to the configured API host:
        resolved = "https://api.resend.com/inbound/raw/sample.eml"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(raw={"download_url": "inbound/raw/sample.eml"}),
        )
        responses.add(
            responses.GET, resolved, content_type="message/rfc822", body=SIMPLE_RAW_MIME
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        raw_request = self._request_for("inbound/raw/sample.eml")
        self.assertEqual(raw_request.url, resolved)  # correctly joined
        self.assertEqual(raw_request.headers["Authorization"], "Bearer test-api-key")

    @responses.activate
    def test_raw_mime_third_party_url_not_authenticated(self):
        """A third-party (presigned) raw download_url must NOT receive the API key."""
        raw_url = "https://cdn.example.com/raw/sample.eml?token=presigned-token"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(raw={"download_url": raw_url}),
        )
        responses.add(
            responses.GET, raw_url, content_type="message/rfc822", body=SIMPLE_RAW_MIME
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        raw_request = self._request_for("cdn.example.com")
        self.assertNotIn("Authorization", raw_request.headers)
        # ... but the message was still parsed from the downloaded raw MIME:
        message = self.get_kwargs(self.inbound_handler)["event"].message
        self.assertEqual(message.subject, "Raw subject")

    @responses.activate
    def test_attachment_same_host_absolute_url_authenticated(self):
        """A same-host attachment download_url gets the API key."""
        att_url = "https://api.resend.com/inbound/attachments/att-1"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "test.txt",
                        "content_type": "text/plain",
                        "content_id": None,
                        "download_url": att_url,
                    }
                ]
            ),
        )
        responses.add(
            responses.GET, att_url, content_type="text/plain", body=b"attached"
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        att_request = self._request_for("attachments/att-1")
        self.assertEqual(att_request.headers["Authorization"], "Bearer test-api-key")

    @responses.activate
    def test_attachment_relative_url_authenticated(self):
        """A relative attachment download_url is joined to RESEND_API_URL and authed."""
        resolved = "https://api.resend.com/inbound/attachments/att-1"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "test.txt",
                        "content_type": "text/plain",
                        "content_id": None,
                        "download_url": "/inbound/attachments/att-1",
                    }
                ]
            ),
        )
        responses.add(
            responses.GET, resolved, content_type="text/plain", body=b"attached"
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        att_request = self._request_for("attachments/att-1")
        self.assertEqual(att_request.url, resolved)
        self.assertEqual(att_request.headers["Authorization"], "Bearer test-api-key")

    @responses.activate
    def test_attachment_third_party_url_not_authenticated(self):
        """A third-party attachment download_url must NOT receive the API key."""
        att_url = "https://cdn.example.com/att-1?token=presigned-token"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "test.txt",
                        "content_type": "text/plain",
                        "content_id": None,
                        "download_url": att_url,
                    }
                ]
            ),
        )
        responses.add(
            responses.GET, att_url, content_type="text/plain", body=b"attached"
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        att_request = self._request_for("cdn.example.com")
        self.assertNotIn("Authorization", att_request.headers)

    @responses.activate
    def test_custom_api_url_relative_download_authenticated(self):
        """Downloads are joined against a custom RESEND_API_URL and authed by host."""
        custom_base = "https://eu.resend.example/v9/"
        metadata_url = f"{custom_base}emails/receiving/{TEST_EMAIL_ID}"
        resolved_raw = f"{custom_base}raw/sample.eml"
        with override_settings(ANYMAIL_RESEND_API_URL=custom_base):
            responses.add(
                responses.GET,
                metadata_url,
                match=[header_matcher({"Authorization": "Bearer test-api-key"})],
                json=self._metadata(raw={"download_url": "raw/sample.eml"}),
            )
            responses.add(
                responses.GET,
                resolved_raw,
                content_type="message/rfc822",
                body=SIMPLE_RAW_MIME,
            )

            response = self.client_post_signed(
                "/anymail/resend/inbound/", self._minimal_event()
            )
            self.assertEqual(response.status_code, 200)

            raw_request = self._request_for("raw/sample.eml")
            self.assertEqual(raw_request.url, resolved_raw)
            self.assertEqual(
                raw_request.headers["Authorization"], "Bearer test-api-key"
            )

    # --- Inline attachment content (no download needed) ---

    @responses.activate
    def test_attachment_inline_base64_content(self):
        """Attachments carrying base64 content are built without a download."""
        image_content = sample_image_content()
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "image.png",
                        "content_type": "image/png",
                        "content_id": "img001",
                        # Inline base64 content; no download_url:
                        "base64": base64.b64encode(image_content).decode("ascii"),
                    }
                ]
            ),
        )

        # No download is registered: if the code attempted one, responses would
        # raise ConnectionError and the webhook would fail.
        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        message = self.get_kwargs(self.inbound_handler)["event"].message
        inline = message.content_id_map["img001"]
        self.assertEqual(inline.get_filename(), "image.png")
        self.assertEqual(inline.get_content_type(), "image/png")
        self.assertEqual(inline.get_content_bytes(), image_content)
        # Exactly one request (the metadata fetch); no attachment download:
        self.assertEqual(len(responses.calls), 1)

    @responses.activate
    def test_attachment_inline_plain_content(self):
        """Attachments carrying plain `content` are built without a download."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "note.txt",
                        "content_type": "text/plain",
                        "content_id": None,
                        "content": "Hello inline attachment",
                    }
                ]
            ),
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        message = self.get_kwargs(self.inbound_handler)["event"].message
        attachments = message.attachments
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "note.txt")
        self.assertEqual(attachments[0].get_content_text(), "Hello inline attachment")
        self.assertEqual(len(responses.calls), 1)

    @responses.activate
    def test_attachment_inline_message_rfc822_parsed_recursively(self):
        """An inline message/rfc822 attachment is parsed recursively, no download."""
        email_content = sample_email_content()
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": "original.eml",
                        "content_type": "message/rfc822",
                        "content_id": None,
                        "base64": base64.b64encode(email_content).decode("ascii"),
                    }
                ]
            ),
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        message = self.get_kwargs(self.inbound_handler)["event"].message
        attachments = message.attachments
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_content_type(), "message/rfc822")
        self.assertEqualIgnoringHeaderFolding(
            attachments[0].get_content_bytes(), email_content
        )
        self.assertEqual(len(responses.calls), 1)

    @responses.activate
    def test_attachment_unicode_filename_preserved(self):
        """Unicode attachment filenames survive construction from parsed fields."""
        filename = "réçu détaillé café.txt"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(
                attachments=[
                    {
                        "id": "att-1",
                        "filename": filename,
                        "content_type": "text/plain",
                        "content_id": None,
                        "content": "body",
                    }
                ]
            ),
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        message = self.get_kwargs(self.inbound_handler)["event"].message
        self.assertEqual(message.attachments[0].get_filename(), filename)

    # --- Empty cc/bcc and reply_to preservation (parsed-fields path) ---

    @responses.activate
    def test_parsed_fields_empty_cc_bcc_and_reply_to(self):
        """Empty cc/bcc yield no addresses; reply_to is applied."""
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(
                cc=[],
                bcc=[],
                reply_to=["reply@example.com"],
                subject="No cc/bcc",
            ),
        )

        response = self.client_post_signed(
            "/anymail/resend/inbound/", self._minimal_event()
        )
        self.assertEqual(response.status_code, 200)

        message = self.get_kwargs(self.inbound_handler)["event"].message
        self.assertEqual(message.cc, [])
        self.assertEqual(message.bcc, [])
        self.assertEqual(message["Reply-To"], "reply@example.com")

    # --- Download failures must error (for retry) without leaking secrets ---

    @responses.activate
    def test_download_failure_raises_without_leaking_token_or_key(self):
        """A failed download raises (so Resend retries) but hides token and key."""
        token = "super-secret-presigned-token"
        raw_url = f"https://cdn.example.com/raw/sample.eml?token={token}"
        responses.add(
            responses.GET,
            TEST_API_URL,
            json=self._metadata(raw={"download_url": raw_url}),
        )
        responses.add(responses.GET, raw_url, status=404)

        with self.assertRaises(requests.HTTPError) as cm:
            self.client_post_signed("/anymail/resend/inbound/", self._minimal_event())

        message = str(cm.exception)
        # The download failure surfaces (causing a 5xx -> Resend retry) ...
        self.assertIn("cdn.example.com", message)
        # ... but neither the download token nor the API key leak:
        self.assertNotIn(token, message)
        self.assertNotIn("token=", message)
        self.assertNotIn("test-api-key", message)
        # The original (token-bearing) exception is dropped from the chain:
        self.assertIsNone(cm.exception.__cause__)
        self.assertTrue(cm.exception.__suppress_context__)

    @responses.activate
    def test_metadata_fetch_failure_raises_without_leaking_key(self):
        """A failed metadata fetch raises, without leaking the API key."""
        responses.add(responses.GET, TEST_API_URL, status=500)

        with self.assertRaises(requests.HTTPError) as cm:
            self.client_post_signed("/anymail/resend/inbound/", self._minimal_event())
        self.assertNotIn("test-api-key", str(cm.exception))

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
