"""Online payment with Chapa (telebirr, CBE Birr, M-Pesa, cards...), so nobody has to check
receipt screenshots.

How it works:
  1. The Mini App asks for "Pay online". We save the order as a pending payment and ask Chapa for a
     checkout page (POST /v1/transaction/initialize). The app opens that page.
  2. The customer pays. Chapa calls our callback (GET /chapa/callback) and, if a webhook is set in the
     Chapa dashboard, our webhook (POST /chapa/webhook). The app also keeps asking us.
  3. Whichever comes first, we ask Chapa itself whether the payment went through
     (GET /v1/transaction/verify/<tx_ref>) and only then create the order, once.

Set CHAPA_SECRET_KEY (test keys start with CHASECK_TEST-) in the hosting settings to turn it on.
CHAPA_WEBHOOK_SECRET is the "secret hash" from the Chapa dashboard's Webhooks tab (optional).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets

import httpx

log = logging.getLogger("greenhouse-bot")


class ChapaError(RuntimeError):
    pass


class Chapa:
    def __init__(self, secret_key: str, api_base: str = "https://api.chapa.co", webhook_secret: str = "") -> None:
        self.secret_key = secret_key
        self.api_base = api_base.rstrip("/")
        self.webhook_secret = webhook_secret

    @property
    def test_mode(self) -> bool:
        return "TEST" in self.secret_key.upper()

    @staticmethod
    def new_tx_ref(prefix: str) -> str:
        return f"{re.sub(r'[^A-Za-z0-9]', '', prefix)[:6] or 'GH'}-{secrets.token_hex(6)}"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.secret_key}", "Content-Type": "application/json"}

    async def initialize(self, *, tx_ref: str, amount_cents: int, currency: str, first_name: str,
                         phone: str, callback_url: str, return_url: str, title: str, description: str) -> str:
        """The checkout page for this payment."""
        body = {
            "amount": f"{amount_cents / 100:.2f}", "currency": currency, "tx_ref": tx_ref,
            "first_name": (first_name or "Customer")[:50], "callback_url": callback_url, "return_url": return_url,
            # Chapa's titles allow letters, numbers, spaces and a few signs only
            "customization": {"title": re.sub(r"[^A-Za-z0-9 ._-]", "", title)[:16] or "Order",
                              "description": re.sub(r"[^A-Za-z0-9 ._-]", "", description)[:50] or "Order"},
        }
        digits = re.sub(r"\D", "", phone or "")
        if digits.startswith("251") and len(digits) == 12:
            digits = "0" + digits[3:]
        if re.fullmatch(r"0[79]\d{8}", digits):  # Chapa wants 09xxxxxxxx or 07xxxxxxxx
            body["phone_number"] = digits
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.post(f"{self.api_base}/v1/transaction/initialize", json=body, headers=self._headers())
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise ChapaError(f"Chapa is not reachable right now ({e.__class__.__name__}).")
        url = (data.get("data") or {}).get("checkout_url") if isinstance(data, dict) else None
        if r.status_code >= 400 or not url:
            msg = data.get("message") if isinstance(data, dict) else ""
            # (the status only: Chapa's answer can repeat the customer's name or phone)
            log.warning("Chapa initialize failed: HTTP %s", r.status_code)
            raise ChapaError(f"Online payment failed to start: {msg if isinstance(msg, str) else 'please try again'}")
        return url

    async def verify(self, tx_ref: str) -> dict | None:
        """Chapa's record of a payment ({"status": "success", "amount": ..., "currency": ...}), or None."""
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.get(f"{self.api_base}/v1/transaction/verify/{tx_ref}", headers=self._headers())
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            log.warning("Chapa verify failed for %s: %s", tx_ref, e)
            return None
        if r.status_code >= 400 or not isinstance(data, dict) or not isinstance(data.get("data"), dict):
            return None
        return data["data"]

    def signature_ok(self, body: bytes, headers) -> bool:
        """A webhook really comes from Chapa: HMAC-SHA256 of the body with the secret. (An HMAC of the secret
        itself is the same for every request, so anyone who saw one could replay it: not accepted.)"""
        if not self.webhook_secret:
            return False
        key = self.webhook_secret.encode()
        of_body = hmac.new(key, body, hashlib.sha256).hexdigest()
        got = [headers.get("x-chapa-signature") or "", headers.get("chapa-signature") or ""]
        return any(g and hmac.compare_digest(g.strip().lower(), of_body) for g in got)


def paid_enough(record: dict | None, amount_cents: int, currency: str) -> bool:
    if not record or str(record.get("status", "")).lower() != "success":
        return False
    try:
        paid = int(round(float(record.get("amount")) * 100))
    except (TypeError, ValueError):
        return False
    cur = str(record.get("currency") or currency).upper()
    return cur == currency.upper() and paid >= amount_cents
