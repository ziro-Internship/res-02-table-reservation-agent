import importlib
from unittest.mock import Mock

import httpx
import pytest

from app.tools.send_whatsapp_message import send_whatsapp_message

send_whatsapp_module = importlib.import_module("app.tools.send_whatsapp_message")

TOKEN = "test-token-must-not-leak"
PHONE_NUMBER_ID = "1234567890"
API_VERSION = "v22.0"
PHONE = "+1 (555) 0101"
NORMALIZED_PHONE = "+15550101"
API_ENDPOINT = (
    f"https://graph.facebook.com/{API_VERSION}/{PHONE_NUMBER_ID}/messages"
)


@pytest.fixture
def http_post(monkeypatch: pytest.MonkeyPatch) -> Mock:
    mocked_post = Mock(return_value=httpx.Response(200, json={"messages": [{"id": "wamid.test"}]}))
    monkeypatch.setattr(send_whatsapp_module.httpx, "post", mocked_post)
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", TOKEN)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", PHONE_NUMBER_ID)
    monkeypatch.setenv("WHATSAPP_API_VERSION", API_VERSION)
    return mocked_post


def test_sends_valid_text_message_with_expected_payload(http_post: Mock):
    result = send_whatsapp_message.invoke(
        {"to_phone": PHONE, "message_body": "Your reservation is confirmed."}
    )

    assert result == {
        "status": "sent",
        "recipient": NORMALIZED_PHONE,
        "message": "WhatsApp message sent successfully.",
    }
    http_post.assert_called_once_with(
        API_ENDPOINT,
        json={
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": "15550101",
            "type": "text",
            "text": {
                "preview_url": False,
                "body": "Your reservation is confirmed.",
            },
        },
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        },
        timeout=10.0,
    )


@pytest.mark.parametrize("status_code", [401, 403])
def test_authentication_failures_do_not_expose_token(
    http_post: Mock, status_code: int
):
    http_post.return_value = httpx.Response(status_code)

    result = send_whatsapp_message.invoke(
        {"to_phone": PHONE, "message_body": "Test"}
    )

    assert result["status"] == "error"
    assert "authentication failed" in result["message"]
    assert TOKEN not in str(result)


def test_http_error_is_returned_without_api_body_or_secrets(http_post: Mock):
    http_post.return_value = httpx.Response(500, text=TOKEN)

    result = send_whatsapp_message.invoke(
        {"to_phone": PHONE, "message_body": "Test"}
    )

    assert result == {
        "status": "error",
        "recipient": NORMALIZED_PHONE,
        "message": "WhatsApp API returned HTTP 500.",
    }
    assert TOKEN not in str(result)


def test_network_timeout_returns_safe_error(http_post: Mock):
    http_post.side_effect = httpx.TimeoutException("timeout")

    result = send_whatsapp_message.invoke(
        {"to_phone": PHONE, "message_body": "Test"}
    )

    assert result["status"] == "error"
    assert result["message"] == "The WhatsApp request timed out."
    assert TOKEN not in str(result)


def test_network_error_returns_safe_error(http_post: Mock):
    request = httpx.Request("POST", API_ENDPOINT)
    http_post.side_effect = httpx.ConnectError("connection failed", request=request)

    result = send_whatsapp_message.invoke(
        {"to_phone": PHONE, "message_body": "Test"}
    )

    assert result["status"] == "error"
    assert result["message"] == "Unable to connect to the WhatsApp API."
    assert TOKEN not in str(result)


@pytest.mark.parametrize("to_phone", ["", "not-a-phone", "+1-55-ABCD"])
def test_invalid_phone_does_not_call_whatsapp_api(http_post: Mock, to_phone: str):
    result = send_whatsapp_message.invoke(
        {"to_phone": to_phone, "message_body": "Test"}
    )

    assert result["status"] == "error"
    assert result["recipient"] is None
    http_post.assert_not_called()


@pytest.mark.parametrize("message_body", ["", "   "])
def test_empty_message_does_not_call_whatsapp_api(
    http_post: Mock, message_body: str
):
    result = send_whatsapp_message.invoke(
        {"to_phone": PHONE, "message_body": message_body}
    )

    assert result["status"] == "error"
    assert "cannot be empty" in result["message"]
    http_post.assert_not_called()


@pytest.mark.parametrize(
    "missing_variable",
    [
        "WHATSAPP_ACCESS_TOKEN",
        "WHATSAPP_PHONE_NUMBER_ID",
        "WHATSAPP_API_VERSION",
    ],
)
def test_missing_configuration_does_not_call_api(
    http_post: Mock,
    monkeypatch: pytest.MonkeyPatch,
    missing_variable: str,
):
    monkeypatch.delenv(missing_variable)

    result = send_whatsapp_message.invoke(
        {"to_phone": PHONE, "message_body": "Test"}
    )

    assert result["status"] == "error"
    assert missing_variable in result["message"]
    assert TOKEN not in str(result)
    http_post.assert_not_called()


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("WHATSAPP_PHONE_NUMBER_ID", "not-an-id"),
        ("WHATSAPP_API_VERSION", "latest"),
    ],
)
def test_invalid_api_configuration_is_rejected(
    http_post: Mock,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
):
    monkeypatch.setenv(variable, value)

    result = send_whatsapp_message.invoke(
        {"to_phone": PHONE, "message_body": "Test"}
    )

    assert result["status"] == "error"
    assert "invalid" in result["message"]
    http_post.assert_not_called()


def test_message_over_api_limit_is_rejected(http_post: Mock):
    result = send_whatsapp_message.invoke(
        {"to_phone": PHONE, "message_body": "x" * 4097}
    )

    assert result["status"] == "error"
    assert "4096" in result["message"]
    http_post.assert_not_called()
