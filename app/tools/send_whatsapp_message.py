"""Send a single WhatsApp text message through the Cloud API."""

import logging
import os
import re
import time
from typing import Any

import httpx
from langchain_core.tools import tool

from app.tools.reservation_tools import _normalize_phone_number

API_VERSION_PATTERN = re.compile(r"^v\d+\.\d+$")
PHONE_NUMBER_ID_PATTERN = re.compile(r"^\d+$")
REQUEST_TIMEOUT_SECONDS = 10.0
MAX_RETRIES = 2
INITIAL_BACKOFF_SECONDS = 0.05
TRANSIENT_HTTP_STATUSES = {429, 500, 502, 503, 504}
WHATSAPP_API_BASE_URL = "https://graph.facebook.com"
logger = logging.getLogger(__name__)


def _result(
    status: str, recipient: str | None, message: str
) -> dict[str, Any]:
    return {"status": status, "recipient": recipient, "message": message}


@tool
def send_whatsapp_message(to_phone: str, message_body: str) -> dict[str, Any]:
    """Send one text message to a validated recipient using WhatsApp Cloud API."""
    phone_digits = _normalize_phone_number(to_phone)
    if phone_digits is None:
        return _result("error", None, "Enter a valid recipient phone number.")
    recipient = f"+{phone_digits}"

    if not isinstance(message_body, str) or not message_body.strip():
        return _result("error", recipient, "message_body cannot be empty.")
    if len(message_body) > 4096:
        return _result("error", recipient, "message_body cannot exceed 4096 characters.")

    access_token = os.environ.get("WHATSAPP_ACCESS_TOKEN", "").strip()
    phone_number_id = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    api_version = os.environ.get("WHATSAPP_API_VERSION", "").strip()
    missing_configuration = [
        name
        for name, value in (
            ("WHATSAPP_ACCESS_TOKEN", access_token),
            ("WHATSAPP_PHONE_NUMBER_ID", phone_number_id),
            ("WHATSAPP_API_VERSION", api_version),
        )
        if not value
    ]
    if missing_configuration:
        return _result(
            "error",
            recipient,
            "WhatsApp is not configured; missing "
            + ", ".join(missing_configuration)
            + ".",
        )
    if not PHONE_NUMBER_ID_PATTERN.fullmatch(phone_number_id):
        return _result("error", recipient, "WHATSAPP_PHONE_NUMBER_ID is invalid.")
    if not API_VERSION_PATTERN.fullmatch(api_version):
        return _result("error", recipient, "WHATSAPP_API_VERSION is invalid.")

    endpoint = f"{WHATSAPP_API_BASE_URL}/{api_version}/{phone_number_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": phone_digits,
        "type": "text",
        "text": {"preview_url": False, "body": message_body},
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }
    last_error = "Unable to connect to the WhatsApp API."
    for attempt in range(MAX_RETRIES + 1):
        try:
            response = httpx.post(
                endpoint,
                json=payload,
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.TimeoutException:
            last_error = "The WhatsApp request timed out."
            logger.warning("whatsapp_request_timeout", extra={"attempt": attempt + 1})
            if attempt < MAX_RETRIES:
                time.sleep(INITIAL_BACKOFF_SECONDS * (2**attempt))
                continue
            return _result("error", recipient, last_error)
        except httpx.RequestError:
            last_error = "Unable to connect to the WhatsApp API."
            logger.warning("whatsapp_request_error", extra={"attempt": attempt + 1})
            if attempt < MAX_RETRIES:
                time.sleep(INITIAL_BACKOFF_SECONDS * (2**attempt))
                continue
            return _result("error", recipient, last_error)

        if response.status_code in {401, 403}:
            return _result(
                "error",
                recipient,
                "WhatsApp authentication failed; check the configured credentials.",
            )
        if response.status_code in TRANSIENT_HTTP_STATUSES:
            last_error = (
                "WhatsApp API rate limit reached; please try again shortly."
                if response.status_code == 429
                else f"WhatsApp API returned HTTP {response.status_code}."
            )
            logger.warning(
                "whatsapp_transient_http_error",
                extra={"status_code": response.status_code, "attempt": attempt + 1},
            )
            if attempt < MAX_RETRIES:
                time.sleep(INITIAL_BACKOFF_SECONDS * (2**attempt))
                continue
            return _result("error", recipient, last_error)
        if not response.is_success:
            return _result(
                "error",
                recipient,
                f"WhatsApp API returned HTTP {response.status_code}.",
            )
        return _result("sent", recipient, "WhatsApp message sent successfully.")

    return _result("error", recipient, last_error)
