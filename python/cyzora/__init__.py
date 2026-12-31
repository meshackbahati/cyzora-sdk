"""
Cyzora SDK for Python 3.8+ (standard library only — no external dependencies).

Cyzora is an M-Pesa payment rail. Amounts on the wire are integer cents of whole
shillings (KES 2,500 -> 250000). Every money-moving POST should carry an
idempotency key so a retry cannot double-charge or double-pay.

    from cyzora import Cyzora

    client = Cyzora(secret_key="sk_live_...", webhook_secret="whsec_...")
    charge = client.create_charge(amount_kes=100, phone="0712345678",
                                  account_ref="INV-1", idempotency_key="INV-1")
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Union

__all__ = [
    "Cyzora", "CyzoraError", "normalize_phone", "to_cents", "to_payout_cents", "from_cents",
    "PAYOUT_MIN_CENTS", "WEBHOOK_EVENTS", "METADATA_MAX_KEYS", "normalize_metadata",
]

DEFAULT_BASE_URL = "https://api.cyzora.co.ke/api/v1"
PAYOUT_MIN_CENTS = 3000  # KES 30
METADATA_MAX_KEYS = 20  # most metadata keys the rail accepts on a charge or checkout

#: Known webhook event names. The rail evolves, so also compare raw event strings.
WEBHOOK_EVENTS = {
    "charge_succeeded": "charge.succeeded",
    "charge_failed": "charge.failed",
    "charge_expired": "charge.expired",
    "payout_paid": "payout.paid",
    "payout_failed": "payout.failed",
    "direct_payment_succeeded": "direct_payment.succeeded",
    "direct_payment_failed": "direct_payment.failed",
    "webhook_test": "webhook.test",
}

_PHONE_RE = re.compile(r"^254[17]\d{8}$")


class CyzoraError(Exception):
    """Raised for any non-2xx response or transport failure."""

    def __init__(self, message: str, status: Optional[int] = None, body: Any = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.body = body
        #: Stable error code from the API, e.g. ``insufficient_balance``. Branch on this.
        code = body.get("code") if isinstance(body, dict) else None
        self.code: Optional[str] = code if isinstance(code, str) else None


def normalize_phone(phone: str) -> Optional[str]:
    """Normalize a Kenyan phone number to the 254XXXXXXXXX form the rail expects."""
    if not phone:
        return None
    p = re.sub(r"[\s\-+]", "", str(phone))
    if p.startswith("0"):
        p = "254" + p[1:]
    elif p.startswith("7") or p.startswith("1"):
        p = "254" + p
    return p if _PHONE_RE.match(p) else None


def to_cents(amount_kes: Union[int, float]) -> int:
    """Convert shillings to cents, rounding up to a whole shilling as the rail does for charges."""
    value = float(amount_kes)
    if not math.isfinite(value):
        raise CyzoraError("Amount must be a number.")
    kes = math.ceil(value)
    if kes < 1:
        raise CyzoraError("Amount must be at least KES 1.")
    return kes * 100


def to_payout_cents(amount_kes: Union[int, float], amount_cents: Optional[int] = None) -> int:
    """Reject fractional shillings, which the rail refuses for payouts."""
    cents = float(amount_cents) if amount_cents is not None else float(amount_kes) * 100
    if not math.isfinite(cents) or not cents.is_integer() or int(cents) % 100 != 0:
        raise CyzoraError("Payout amounts must be whole shillings (a multiple of 100 cents).")
    if cents < 1:
        raise CyzoraError("Amount must be at least KES 1.")
    return int(cents)


def normalize_metadata(metadata: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """The rail stores metadata as string pairs and refuses the whole request (HTTP 400)
    if a value is a number, boolean or object, so convert values to strings here.
    None values are dropped; dicts and lists become JSON; at most 20 keys."""
    if not metadata:
        return None
    out: Dict[str, str] = {}
    for k, v in metadata.items():
        if v is None:
            continue
        if isinstance(v, str):
            out[str(k)] = v
        elif isinstance(v, bool):
            out[str(k)] = "true" if v else "false"
        elif isinstance(v, (dict, list, tuple)):
            out[str(k)] = json.dumps(v, separators=(",", ":"))
        else:
            out[str(k)] = str(v)
    if len(out) > METADATA_MAX_KEYS:
        raise CyzoraError(f"metadata can hold at most {METADATA_MAX_KEYS} keys (got {len(out)}).")
    return out or None


def _direct_cents(amount_kes: Union[int, float, None], amount_cents: Optional[int] = None) -> int:
    """Direct payments are refused by the rail unless they are whole shillings, so nothing is rounded."""
    cents = float(amount_cents) if amount_cents is not None else float(amount_kes or 0) * 100
    if not math.isfinite(cents) or not cents.is_integer() or int(cents) % 100 != 0:
        raise CyzoraError("Direct payment amounts must be whole shillings (a multiple of 100 cents).")
    if cents < 100:
        raise CyzoraError("Amount must be at least KES 1.")
    return int(cents)


def _direct_channel_path(name: str) -> str:
    """Path of one direct channel; an empty name would reach a different endpoint."""
    if not name:
        raise CyzoraError("name is required.")
    return f"/direct/channels/{urllib.parse.quote(str(name), safe='')}"


def _direct_channel_body(dest_type: str, dest_number: str, dest_account: Optional[str],
                         label: Optional[str]) -> Dict[str, Any]:
    if dest_type not in ("till", "paybill"):
        raise CyzoraError("dest_type must be till or paybill.")
    if not dest_number:
        raise CyzoraError("dest_number is required.")
    if dest_type == "paybill" and not dest_account:
        raise CyzoraError("dest_account is required for a paybill.")
    body: Dict[str, Any] = {"dest_type": dest_type, "dest_number": str(dest_number)}
    if dest_account:
        body["dest_account"] = str(dest_account)
    if label:
        body["label"] = label
    return body


def _move_cents(amount_kes: Union[int, float, None], amount_cents: Optional[int] = None) -> int:
    """Exact cents for wallet moves: whole cents, greater than zero."""
    cents = float(amount_cents) if amount_cents is not None else round(float(amount_kes or 0) * 100)
    if not math.isfinite(cents) or not float(cents).is_integer() or cents <= 0:
        raise CyzoraError("Amount must be greater than zero.")
    return int(cents)


def from_cents(cents: Union[int, float]) -> float:
    """Convert integer cents back to shillings."""
    return round(float(cents or 0)) / 100


class Cyzora:
    def __init__(
        self,
        secret_key: str,
        base_url: Optional[str] = None,
        webhook_secret: Optional[Union[str, List[str]]] = None,
        timeout: float = 30.0,
        max_retries: int = 2,
    ):
        if not secret_key:
            raise CyzoraError("secret_key is required")
        self.secret_key = secret_key
        self.base_url = (base_url or os.environ.get("CYZORA_API_BASE") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        if webhook_secret is None:
            configured = os.environ.get("CYZORA_WEBHOOK_SECRET")
            self.webhook_secrets: List[str] = [s.strip() for s in configured.split(",") if s.strip()] if configured else []
        elif isinstance(webhook_secret, str):
            self.webhook_secrets = [webhook_secret]
        else:
            self.webhook_secrets = [s for s in webhook_secret if s]

    # -- transport ---------------------------------------------------------
    def _request(
        self,
        path: str,
        method: str = "GET",
        body: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        query: Optional[Dict[str, Any]] = None,
        auth: bool = True,
        raw: bool = False,
    ) -> Any:
        url = f"{self.base_url}{path}"
        if query:
            clean = {k: v for k, v in query.items() if v not in (None, "")}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        headers = {"Accept": "application/json"}
        if auth:
            headers["X-API-Key"] = self.secret_key
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        if idempotency_key:
            headers["Idempotency-Key"] = str(idempotency_key)[:128]

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        # Retrying is only safe when the rail can dedupe: GETs, or POSTs with an idempotency key.
        can_retry = method.upper() == "GET" or bool(idempotency_key)
        attempt = 0
        while True:
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    text = resp.read().decode("utf-8")
                    status = resp.getcode()
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")
                status = e.code
            except urllib.error.URLError as e:
                if can_retry and attempt < self.max_retries:
                    attempt += 1
                    time.sleep(0.25 * (2 ** (attempt - 1)))
                    continue
                raise CyzoraError(f"Could not reach Cyzora: {e.reason}")

            parsed: Any = {}
            if text:
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    parsed = {"raw": text}
            if status < 200 or status >= 300:
                # A 409 with an idempotency key means the first request is still
                # being processed; the docs advise waiting and retrying with it.
                transient = status >= 500 or status == 429 or (status == 409 and bool(idempotency_key))
                if transient and can_retry and attempt < self.max_retries:
                    attempt += 1
                    time.sleep(0.25 * (2 ** (attempt - 1)))
                    continue
                msg = (parsed or {}).get("error") or (parsed or {}).get("message") or f"Cyzora request failed ({status})"
                raise CyzoraError(msg, status, parsed)
            if raw:
                return text
            return parsed

    def request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None,
                idempotency_key: Optional[str] = None, query: Optional[Dict[str, Any]] = None,
                auth: bool = True, raw: bool = False) -> Any:
        """Escape hatch for any endpoint, including new ones the rail adds before
        this SDK ships a typed wrapper. `path` is appended to the base URL."""
        return self._request(path, method=method, body=body, idempotency_key=idempotency_key,
                             query=query, auth=auth, raw=raw)

    # -- charges -----------------------------------------------------------
    def create_charge(
        self,
        amount_kes: Union[int, float],
        phone: str,
        network: str = "mpesa",
        account_ref: Optional[str] = None,
        description: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        amount_cents: Optional[int] = None,
    ) -> Any:
        """Send an M-Pesa STK prompt to a customer's phone.

        `description` is accepted for backwards compatibility but not sent: the rail
        does not store a description on STK charges. `metadata` holds up to 20 keys;
        values are sent as strings."""
        normalized = normalize_phone(phone)
        if not normalized:
            raise CyzoraError("Enter a valid M-Pesa phone number (e.g. 0712 345 678).")
        cents = math.ceil(int(amount_cents) / 100) * 100 if amount_cents is not None else to_cents(amount_kes)
        if cents < 100:
            raise CyzoraError("Amount must be a whole number of shillings, at least KES 1.")
        body: Dict[str, Any] = {"amount": cents, "phone": normalized, "network": network}
        if account_ref:
            body["account_ref"] = str(account_ref)[:64]
        meta = normalize_metadata(metadata)
        if meta:
            body["metadata"] = meta
        return self._request("/charges", "POST", body, idempotency_key)

    def get_charge(self, charge_id: str) -> Any:
        return self._request(f"/charges/{urllib.parse.quote(charge_id, safe='')}")

    def list_charges(self, status: Optional[str] = None, from_date: Optional[str] = None,
                     to_date: Optional[str] = None, mode: Optional[str] = None) -> Any:
        """List charges, newest first (a list). Dates look like 2026-10-01; mode is
        live (default), test or all. A test key only ever sees test charges."""
        return self._request("/charges", query={
            "status": status, "from_date": from_date, "to_date": to_date, "mode": mode,
        })

    def export_charges(self, query: Optional[Dict[str, Any]] = None) -> str:
        """Download charges as CSV; from/to are dates such as 2026-10-01."""
        return self._request("/charges/export", query=query or {}, raw=True)

    def create_checkout_session(
        self,
        amount_kes: Union[int, float],
        account_ref: Optional[str] = None,
        description: Optional[str] = None,
        callback_url: Optional[str] = None,
        cancel_url: Optional[str] = None,
        customer_phone: Optional[str] = None,
        customer_email: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        expires_in: Optional[int] = None,
        idempotency_key: Optional[str] = None,
    ) -> Any:
        """Hosted checkout session (redirect flow) instead of an STK push."""
        body: Dict[str, Any] = {"amount": to_cents(amount_kes)}
        if account_ref:
            body["account_ref"] = str(account_ref)[:64]
        if description:
            body["description"] = str(description)[:200]
        if callback_url:
            body["callback_url"] = callback_url
        if cancel_url:
            body["cancel_url"] = cancel_url
        if customer_phone:
            body["customer_phone"] = normalize_phone(customer_phone) or customer_phone
        if customer_email:
            body["customer_email"] = customer_email
        meta = normalize_metadata(metadata)
        if meta:
            body["metadata"] = meta
        if expires_in:
            body["expires_in"] = int(expires_in)
        return self._request("/transactions/initialize", "POST", body, idempotency_key)

    def verify_transaction(self, reference: str) -> Any:
        return self._request(f"/transactions/verify/{urllib.parse.quote(reference, safe='')}")

    # -- direct payments ---------------------------------------------------
    def create_direct_payment(
        self,
        amount_kes: Union[int, float, None],
        phone: str,
        channel: Optional[str] = None,
        account_ref: Optional[str] = None,
        description: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        amount_cents: Optional[int] = None,
    ) -> Any:
        """Send an M-Pesa prompt that pays your own approved Till or Paybill.

        `channel` names which one; left out, the money goes to "main". It never enters
        the Cyzora wallet. Live keys only: there is no sandbox. Only the first 100
        characters of `idempotency_key` count on this endpoint."""
        normalized = normalize_phone(phone)
        if not normalized:
            raise CyzoraError("Enter a valid M-Pesa phone number (e.g. 0712 345 678).")
        body: Dict[str, Any] = {"amount": _direct_cents(amount_kes, amount_cents), "phone": normalized}
        if channel:
            body["channel"] = channel
        if account_ref:
            body["account_ref"] = str(account_ref)[:64]
        if description:
            body["description"] = str(description)[:140]
        return self._request("/direct/payments", "POST", body, idempotency_key)

    def get_direct_payment(self, id_or_reference: str) -> Any:
        """Fetch a direct payment by id or reference."""
        return self._request(f"/direct/payments/{urllib.parse.quote(id_or_reference, safe='')}")

    def list_direct_payments(self, status: Optional[str] = None, q: Optional[str] = None,
                             channel: Optional[str] = None, from_time: Optional[str] = None,
                             before: Optional[str] = None, limit: Optional[int] = None) -> Any:
        """List direct payments, newest first: {"payments": [...]}.

        `status` is pending, succeeded, failed or unconfirmed. `q` searches the reference,
        M-Pesa receipt, account_ref or the end of the phone number. `from_time` and `before`
        are full timestamps such as 2026-12-30T00:00:00Z; `limit` is 1 to 200 (default 50)."""
        return self._request("/direct/payments", query={
            "status": status, "q": q, "channel": channel, "from": from_time, "before": before, "limit": limit,
        })

    def list_direct_channels(self, q: Optional[str] = None, limit: Optional[int] = None,
                             offset: Optional[int] = None) -> Any:
        """The Tills and Paybills you can be paid on, "main" first: {"channels": [...], "total": n}.

        `q` searches the name, label, number or account; `limit` is 1 to 200 (default 100)."""
        return self._request("/direct/channels", query={"q": q, "limit": limit, "offset": offset})

    def get_direct_channel(self, name: str) -> Any:
        return self._request(_direct_channel_path(name))

    def create_direct_channel(self, name: str, dest_type: str, dest_number: str,
                              dest_account: Optional[str] = None, label: Optional[str] = None) -> Any:
        """Add a channel; a taken name fails with ``channel_exists``.

        The owner must first turn on "Let my system manage channels" in the dashboard (else
        ``api_channels_off``). `name` is 1 to 64 small letters, digits, dashes or underscores,
        not "main". `dest_type` is till or paybill; a paybill needs `dest_account`. Read
        ``status`` in the answer: only an ``approved`` channel can be paid."""
        if not name:
            raise CyzoraError("name is required.")
        body = {"name": name, **_direct_channel_body(dest_type, dest_number, dest_account, label)}
        return self._request("/direct/channels", "POST", body)

    def save_direct_channel(self, name: str, dest_type: str, dest_number: str,
                            dest_account: Optional[str] = None, label: Optional[str] = None) -> Any:
        """Add the channel, or change where it is paid if the name exists. Safe to repeat.
        Left out on a change, the old `label` stays."""
        return self._request(_direct_channel_path(name), "PUT",
                             _direct_channel_body(dest_type, dest_number, dest_account, label))

    def delete_direct_channel(self, name: str) -> None:
        """Remove a channel. Its past payments stay in the list and the report."""
        self._request(_direct_channel_path(name), "DELETE")

    def create_direct_channel_link(self, channel: str, label: Optional[str] = None,
                                   return_url: Optional[str] = None) -> Any:
        """A page where your merchant enters their own Till or Paybill. It works once, for
        24 hours: {"channel", "url", "expires_at"}. `return_url` is a full https address."""
        if not channel:
            raise CyzoraError("channel is required.")
        body: Dict[str, Any] = {"channel": channel}
        if label:
            body["label"] = label
        if return_url:
            body["return_url"] = return_url
        return self._request("/direct/channel-links", "POST", body)

    def get_direct_channel_report(self, from_date: Optional[str] = None, to_date: Optional[str] = None,
                                  q: Optional[str] = None, limit: Optional[int] = None,
                                  offset: Optional[int] = None) -> Any:
        """What each channel received, in cents, largest first: {"received", "paid", "total", "rows", ...}.

        Dates look like 2026-12-01, both days included, at most 366 days apart (default: 30 days
        ending today). `limit` is 1 to 200 (default 50)."""
        return self._request("/direct/reports/channels", query={
            "from": from_date, "to": to_date, "q": q, "limit": limit, "offset": offset,
        })

    def export_direct_channel_report(self, from_date: Optional[str] = None, to_date: Optional[str] = None,
                                     q: Optional[str] = None) -> str:
        """The same report as CSV text, every row. Amounts in the CSV are shillings, not cents.
        The text starts with a byte order mark so Excel reads it as UTF-8."""
        return self._request("/direct/reports/channels", query={
            "from": from_date, "to": to_date, "q": q, "format": "csv",
        }, raw=True)

    def get_direct_state(self) -> Any:
        """Whether direct payments are open, your credits, channels and today's totals."""
        return self._request("/direct")

    def get_direct_insights(self, days: Optional[int] = None) -> Any:
        """Direct payment totals for the last 7, 30 (default) or 90 days."""
        return self._request("/direct/insights", query={"days": days})

    # -- payouts -----------------------------------------------------------
    def create_payout(
        self,
        amount_kes: Union[int, float],
        wallet: Optional[str] = None,
        channel_id: Optional[str] = None,
        destination_type: str = "mobile",
        phone: Optional[str] = None,
        short_code: Optional[str] = None,
        account_ref: Optional[str] = None,
        bank_code: Optional[str] = None,
        account_number: Optional[str] = None,
        account_name: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        amount_cents: Optional[int] = None,
    ) -> Any:
        """Send money out of the platform balance to a mobile/till/paybill/bank destination."""
        cents = to_payout_cents(amount_kes, amount_cents)
        if cents < PAYOUT_MIN_CENTS:
            raise CyzoraError("The smallest payout is KES 30.")
        body: Dict[str, Any] = {"amount": cents}
        wallet = wallet or os.environ.get("CYZORA_PAYOUT_WALLET")
        if wallet:
            body["wallet"] = wallet
        if channel_id:
            body["channel_id"] = channel_id
        else:
            body["destination_type"] = destination_type
            def require(field: str, value: Any) -> None:
                if value is None or str(value) == "":
                    raise CyzoraError(f"{field} is required for {destination_type} payouts.")

            if destination_type == "mobile":
                normalized = normalize_phone(phone or "")
                if not normalized:
                    raise CyzoraError("phone must be a valid M-Pesa number for mobile payouts.")
                body["phone"] = normalized
            elif destination_type == "till":
                require("short_code", short_code)
                body["short_code"] = short_code
            elif destination_type == "paybill":
                require("short_code", short_code)
                require("account_ref", account_ref)
                body["short_code"] = short_code
                body["account_ref"] = account_ref
            elif destination_type == "bank":
                require("bank_code", bank_code)
                require("account_number", account_number)
                require("account_name", account_name)
                body["bank_code"] = bank_code
                body["account_number"] = account_number
                body["account_name"] = account_name
            else:
                raise CyzoraError("destination_type must be mobile, till, paybill or bank.")
        return self._request("/payouts", "POST", body, idempotency_key)

    def get_payout(self, payout_id: str) -> Any:
        return self._request(f"/payouts/{urllib.parse.quote(payout_id, safe='')}")

    def list_payouts(self, query: Optional[Dict[str, Any]] = None) -> Any:
        """List payouts, newest first. Returns a plain list (not {"data": [...]}).
        The rail does not filter this list yet; `query` is forwarded as-is."""
        return self._request("/payouts", query=query or {})

    def list_payout_batches(self) -> Any:
        """Bulk payout batches (created in the dashboard). Read-only by API key."""
        return self._request("/payouts/batches")

    def get_payout_batch(self, batch_id: str) -> Any:
        return self._request(f"/payouts/batches/{urllib.parse.quote(batch_id, safe='')}")

    def get_wallets(self) -> Any:
        """Balances (in cents) for collections, collections_pending and payouts wallets."""
        return self._request("/wallets")

    # -- wallet moves ------------------------------------------------------
    def preview_wallet_move(self, amount_kes: Union[int, float, None] = None,
                            amount_cents: Optional[int] = None) -> Any:
        """Preview moving money from Collections into the Payouts wallet."""
        return self._request("/wallets/move/preview", query={"amount": _move_cents(amount_kes, amount_cents)})

    def move_to_payouts(self, amount_kes: Union[int, float, None] = None, idempotency_key: Optional[str] = None,
                        amount_cents: Optional[int] = None) -> Any:
        """Move money from Collections into the Payouts wallet. Live keys only."""
        return self._request("/wallets/move", "POST", {"amount": _move_cents(amount_kes, amount_cents)},
                             idempotency_key)

    def list_wallet_transfers(self, limit: Optional[int] = None) -> Any:
        """Past Collections -> Payouts moves: {"data": [...]}."""
        return self._request("/wallets/transfers", query={"limit": limit})

    def list_subsidiaries(self) -> Any:
        """Subsidiary businesses this account can top up: {"data": [...]}."""
        return self._request("/wallets/subsidiaries")

    def preview_subsidiary_transfer(self, subsidiary_id: str, amount_kes: Union[int, float, None] = None,
                                    from_wallet: Optional[str] = None, amount_cents: Optional[int] = None) -> Any:
        """Preview topping up a subsidiary's Payouts wallet. from_wallet: collections | payouts."""
        if not subsidiary_id:
            raise CyzoraError("subsidiary_id is required.")
        return self._request("/wallets/subsidiary-transfers/preview", query={
            "subsidiary_id": subsidiary_id, "from_wallet": from_wallet,
            "amount": _move_cents(amount_kes, amount_cents),
        })

    def create_subsidiary_transfer(self, subsidiary_id: str, amount_kes: Union[int, float, None] = None,
                                   from_wallet: Optional[str] = None, idempotency_key: Optional[str] = None,
                                   amount_cents: Optional[int] = None) -> Any:
        """Top up a subsidiary's Payouts wallet from this account. Live keys only."""
        if not subsidiary_id:
            raise CyzoraError("subsidiary_id is required.")
        body: Dict[str, Any] = {"subsidiary_id": subsidiary_id, "amount": _move_cents(amount_kes, amount_cents)}
        if from_wallet:
            body["from_wallet"] = from_wallet
        return self._request("/wallets/subsidiary-transfers", "POST", body, idempotency_key)

    def list_subsidiary_transfers(self, limit: Optional[int] = None) -> Any:
        """Past subsidiary top-ups: {"data": [...]}."""
        return self._request("/wallets/subsidiary-transfers", query={"limit": limit})

    def list_payout_channels(self) -> Any:
        return self._request("/payout-channels")

    def list_payout_banks(self) -> Any:
        return self._request("/payout-banks")

    def payout_fee_preview(self, amount_kes: Union[int, float], destination_type: str = "mobile",
                           wallet: Optional[str] = None) -> Any:
        """Preview the fee using the rail's `destination` parameter and the payout wallet."""
        return self._request("/payouts/fee-preview", query={
            "amount": to_payout_cents(amount_kes), "destination": destination_type, "wallet": wallet,
        })

    def verify_statement(self, code: str) -> Any:
        """Verify a 12-character statement code; this public endpoint needs no API key."""
        return self._request(f"/public/statements/verify/{urllib.parse.quote(code, safe='')}", auth=False)

    # -- webhooks ----------------------------------------------------------
    def verify_webhook_signature(self, raw_body: Union[str, bytes], signature: Optional[str]) -> bool:
        """
        Verify a webhook signature. `raw_body` must be the exact bytes received and
        `signature` the X-Cyzora-Signature header (hex HMAC-SHA256). Returns True if it
        matches any configured webhook secret (timing-safe).
        """
        if not self.webhook_secrets or not signature or raw_body in (None, ""):
            return False
        body = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body
        sig = str(signature).strip().encode("utf-8")
        for secret in self.webhook_secrets:
            expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest().encode("utf-8")
            if hmac.compare_digest(expected, sig):
                return True
        return False

    def construct_webhook_event(self, raw_body: Union[str, bytes], signature: Optional[str],
                                event_header: Optional[str] = None) -> Any:
        """
        Verify the signature (against every configured secret) and parse the body in
        one call. Raises CyzoraError if the signature is invalid or the body is not
        JSON. `raw_body` must be the exact bytes received. When `event_header` is the
        X-Cyzora-Event value, it must agree with the event in the body.
        """
        if not self.verify_webhook_signature(raw_body, signature):
            raise CyzoraError("Webhook signature verification failed", 401)
        body = raw_body.decode("utf-8") if isinstance(raw_body, (bytes, bytearray)) else raw_body
        try:
            event = json.loads(body)
        except json.JSONDecodeError:
            raise CyzoraError("Webhook body is not valid JSON", 400)
        if event_header and isinstance(event, dict) and event.get("event") != event_header:
            raise CyzoraError("Webhook event header does not match the body", 400)
        return event
