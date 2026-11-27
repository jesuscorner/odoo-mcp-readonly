"""Bounded, read-only XML-RPC client for Odoo's external API.

There is exactly one path to ``/xmlrpc/2/object`` (``_execute_kw``) and it
refuses any method outside ``READ_METHODS`` before doing network I/O. The
client exposes no generic "call" method.
"""

from __future__ import annotations

import ipaddress
import logging
import ssl
import urllib.request
import xmlrpc.client
from urllib.parse import urlsplit

from .errors import InvalidArgument, ReadOnlyViolation, UpstreamError

logger = logging.getLogger(__name__)

READ_METHODS = frozenset({"search_read", "read"})
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
LOOPBACK_NAMES = frozenset({"localhost"})


class OdooError(UpstreamError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise OdooError("Odoo redirect refused")


def _is_loopback(host: str) -> bool:
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_odoo_url(url: str) -> str:
    parts = urlsplit(url)
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("ODOO_URL must be a plain base URL without credentials, query or fragment")
    if parts.scheme == "https" or (parts.scheme == "http" and _is_loopback(parts.hostname)):
        return url.rstrip("/")
    raise ValueError("ODOO_URL must use HTTPS (plain HTTP is accepted only for localhost)")


class OdooReadClient:
    def __init__(
        self,
        url: str,
        database: str,
        login: str,
        api_key: str,
        *,
        expected_uid: int | None = None,
        company_id: int | None = None,
        lang: str | None = None,
        tz: str | None = None,
        timeout: float = 20,
    ) -> None:
        if not database or not login or not api_key:
            raise ValueError("Odoo database, login and API key are required")
        for name, value in (("expected_uid", expected_uid), ("company_id", company_id)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                raise ValueError(f"{name} must be a positive integer when set")
        self.url = validate_odoo_url(url)
        self.database, self.login, self._key = database, login, api_key
        self.expected_uid, self.company_id = expected_uid, company_id
        self.lang, self.tz, self.timeout = lang, tz, timeout
        self.uid: int | None = None
        handlers = [_NoRedirect()]
        if self.url.startswith("https://"):
            handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        self.opener = urllib.request.build_opener(*handlers)

    def __repr__(self) -> str:  # never show the key
        return f"OdooReadClient(url={self.url!r}, database={self.database!r}, login={self.login!r})"

    # -- transport ---------------------------------------------------------
    def _rpc(self, endpoint: str, method: str, args: list):
        try:
            body = xmlrpc.client.dumps(tuple(args), methodname=method, allow_none=True).encode()
        except (OverflowError, TypeError, ValueError) as error:
            # e.g. integers beyond 32 bits; nothing has been sent.
            logger.warning("Odoo request not encodable: %s", type(error).__name__)
            raise InvalidArgument("a value cannot be sent to Odoo (integers must fit in 32 bits)") from None
        request = urllib.request.Request(
            f"{self.url}/xmlrpc/2/{endpoint}", body, {"Content-Type": "text/xml"}
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise OdooError("Odoo response exceeded the size limit")
            upper = raw.upper()
            if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
                raise OdooError("XML declarations refused")
            return xmlrpc.client.loads(raw)[0][0]
        except OdooError as error:
            # Our own bounded messages (size limit, redirect, XML declarations).
            logger.warning("Odoo request refused: %s", error.message)
            raise
        except xmlrpc.client.Fault as fault:
            # Odoo-side errors (access rights, invalid domain...). The fault text can
            # carry tracebacks and record content: log the category only.
            logger.warning("Odoo returned a fault: %s", type(fault).__name__)
            raise OdooError("Odoo rejected the request; see server logs") from None
        except Exception as error:
            # Never forward or log upstream tracebacks, record content or credentials.
            logger.warning("Odoo request failed: %s", type(error).__name__)
            raise OdooError("Odoo request failed; see server logs") from None

    # -- identity ----------------------------------------------------------
    def _authenticate(self) -> None:
        uid = self._rpc("common", "authenticate", [self.database, self.login, self._key, {}])
        if not uid or (self.expected_uid is not None and uid != self.expected_uid):
            raise OdooError("Unexpected Odoo identity")
        self.uid = uid
        if self.company_id is not None:
            users = self._execute_kw("res.users", "read", [[uid]], {"fields": ["company_ids"]})
            if len(users) != 1 or self.company_id not in users[0].get("company_ids", []):
                self.uid = None
                raise OdooError("The configured company is not available to this Odoo user")

    def _context(self) -> dict:
        context: dict = {}
        if self.company_id is not None:
            context["allowed_company_ids"] = [self.company_id]
        if self.lang:
            context["lang"] = self.lang
        if self.tz:
            context["tz"] = self.tz
        return context

    # -- the only path to the object endpoint -----------------------------
    def _execute_kw(self, model: str, method: str, args: list, kwargs: dict | None = None):
        if method not in READ_METHODS:
            raise ReadOnlyViolation(f"method {method!r} is not a read method"[:120])
        if self.uid is None:
            self._authenticate()
        kwargs = dict(kwargs or {})
        kwargs["context"] = self._context()  # callers cannot inject context
        return self._rpc(
            "object", "execute_kw",
            [self.database, self.uid, self._key, model, method, args, kwargs],
        )

    # -- public read API ---------------------------------------------------
    def search_read(self, model: str, domain: list, fields: list[str], limit: int,
                    offset: int = 0, order: str = "id desc") -> list[dict]:
        return self._execute_kw(
            model, "search_read", [domain],
            {"fields": fields, "limit": limit, "offset": offset, "order": order},
        )

    def read(self, model: str, ids: list[int], fields: list[str]) -> list[dict]:
        return self._execute_kw(model, "read", [ids], {"fields": fields})
