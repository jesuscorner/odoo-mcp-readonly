"""Bounded, read-only client for Odoo's external API.

Two transports are supported: JSON-2 (``POST /json/2/<model>/<method>``, Odoo 19
and later) and XML-RPC (``/xmlrpc/2``, every version up to its removal, which
Odoo has scheduled for version 22). With ``api="auto"`` the client asks for
JSON-2 first and falls back to XML-RPC only when the server answers that the
route does not exist (a 404 or a redirect, never followed). The fallback goes
to the same base URL, so the key is not sent anywhere new.

Whatever the transport, there is exactly one path to model methods
(``_execute_kw``) and it refuses any method outside ``READ_METHODS`` before
doing network I/O. The client exposes no generic "call" method. The only other
requests are the identity checks: ``common.authenticate`` over XML-RPC, and
``res.users/context_get`` over JSON-2, which returns the caller's user id,
language and time zone.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import ssl
import urllib.error
import urllib.request
import xmlrpc.client
from urllib.parse import urlsplit

from . import __version__
from .errors import InvalidArgument, ReadOnlyViolation, UpstreamError

logger = logging.getLogger(__name__)

READ_METHODS = frozenset({"search_read", "read"})
# JSON-2 takes named arguments only; these are the names of the positional ones.
POSITIONAL = {"search_read": ("domain",), "read": ("ids",)}
API_MODES = ("auto", "json2", "xmlrpc")
MODEL_NAME = re.compile(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)*")
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
LOOPBACK_NAMES = frozenset({"localhost"})


class OdooError(UpstreamError):
    pass


class _RedirectRefused(OdooError):
    pass


class _Json2Unavailable(Exception):
    """The server has no JSON-2 route (Odoo 18 or earlier)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise _RedirectRefused("Odoo redirect refused")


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
        api: str = "auto",
    ) -> None:
        if not database or not login or not api_key:
            raise ValueError("Odoo database, login and API key are required")
        if api not in API_MODES:
            raise ValueError(f"api must be one of {', '.join(API_MODES)}")
        for name, value in (("expected_uid", expected_uid), ("company_id", company_id)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                raise ValueError(f"{name} must be a positive integer when set")
        self.url = validate_odoo_url(url)
        self.database, self.login, self._key = database, login, api_key
        self.expected_uid, self.company_id = expected_uid, company_id
        self.lang, self.tz, self.timeout = lang, tz, timeout
        self.api = api
        self.transport: str | None = None  # "json2" or "xmlrpc" once the identity is checked
        self.uid: int | None = None
        handlers = [_NoRedirect()]
        if self.url.startswith("https://"):
            handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        self.opener = urllib.request.build_opener(*handlers)

    def __repr__(self) -> str:  # never show the key
        return f"OdooReadClient(url={self.url!r}, database={self.database!r}, login={self.login!r})"

    # -- JSON-2 transport (Odoo 19 and later) -------------------------------
    def _json2(self, model: str, method: str, payload: dict, *, probe: bool = False):
        if not MODEL_NAME.fullmatch(model):
            raise InvalidArgument("invalid model name")
        try:
            body = json.dumps(payload, allow_nan=False).encode()
        except (TypeError, ValueError) as error:
            logger.warning("Odoo request not encodable: %s", type(error).__name__)
            raise InvalidArgument("a value cannot be sent to Odoo") from None
        request = urllib.request.Request(
            f"{self.url}/json/2/{model}/{method}", body,
            {
                "Authorization": f"bearer {self._key}",
                "Content-Type": "application/json; charset=utf-8",
                "X-Odoo-Database": self.database,
                "User-Agent": f"odoo-mcp-readonly/{__version__}",
            },
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise OdooError("Odoo response exceeded the size limit")
            return json.loads(raw)
        except _RedirectRefused as error:
            # Odoo 18 and earlier answer an unknown route with a redirect or a 404.
            if probe:
                raise _Json2Unavailable from None
            logger.warning("Odoo request refused: %s", error.message)
            raise
        except OdooError as error:
            logger.warning("Odoo request refused: %s", error.message)
            raise
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if probe and status == 404:
                raise _Json2Unavailable from None
            # The error body carries the exception text and a traceback: log the status only.
            logger.warning("Odoo answered HTTP %d", status)
            raise OdooError("Odoo rejected the request; see server logs") from None
        except Exception as error:
            logger.warning("Odoo request failed: %s", type(error).__name__)
            raise OdooError("Odoo request failed; see server logs") from None

    # -- XML-RPC transport ---------------------------------------------------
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
        if self.api != "xmlrpc":
            try:
                self._identify_json2()
                return
            except _Json2Unavailable:
                if self.api == "json2":
                    logger.warning("Odoo has no JSON-2 route")
                    raise OdooError("This Odoo does not serve the JSON-2 API (it needs Odoo 19 or later)") from None
        self._identify_xmlrpc()

    def _identify_json2(self) -> None:
        # The API key alone identifies the user, so check it is the configured one.
        context = self._json2("res.users", "context_get", {}, probe=True)
        uid = context.get("uid") if isinstance(context, dict) else None
        if isinstance(uid, bool) or not isinstance(uid, int) or uid <= 0:
            raise OdooError("Unexpected Odoo identity")
        if self.expected_uid is not None and uid != self.expected_uid:
            raise OdooError("Unexpected Odoo identity")
        users = self._json2("res.users", "read", {"ids": [uid], "fields": ["login", "company_ids"], "context": {}})
        user = users[0] if isinstance(users, list) and len(users) == 1 else None
        if not isinstance(user, dict) or user.get("login") != self.login:
            raise OdooError("Unexpected Odoo identity")
        companies = user.get("company_ids")
        if self.company_id is not None and (not isinstance(companies, list) or self.company_id not in companies):
            raise OdooError("The configured company is not available to this Odoo user")
        self.uid, self.transport = uid, "json2"
        logger.info("Odoo API: JSON-2")

    def _identify_xmlrpc(self) -> None:
        uid = self._rpc("common", "authenticate", [self.database, self.login, self._key, {}])
        if not uid or (self.expected_uid is not None and uid != self.expected_uid):
            raise OdooError("Unexpected Odoo identity")
        self.uid, self.transport = uid, "xmlrpc"
        if self.company_id is not None:
            users = self._execute_kw("res.users", "read", [[uid]], {"fields": ["company_ids"]})
            if len(users) != 1 or self.company_id not in users[0].get("company_ids", []):
                self.uid = self.transport = None
                raise OdooError("The configured company is not available to this Odoo user")
        logger.info("Odoo API: XML-RPC")

    def _context(self) -> dict:
        context: dict = {}
        if self.company_id is not None:
            context["allowed_company_ids"] = [self.company_id]
        if self.lang:
            context["lang"] = self.lang
        if self.tz:
            context["tz"] = self.tz
        return context

    # -- the only path to model methods ------------------------------------
    def _execute_kw(self, model: str, method: str, args: list, kwargs: dict | None = None):
        if method not in READ_METHODS:
            raise ReadOnlyViolation(f"method {method!r} is not a read method"[:120])
        if self.uid is None:
            self._authenticate()
        kwargs = dict(kwargs or {})
        kwargs["context"] = self._context()  # callers cannot inject context
        if self.transport == "json2":
            names = POSITIONAL[method]
            if len(args) != len(names):
                raise InvalidArgument("unexpected arguments")
            return self._json2(model, method, {**dict(zip(names, args)), **kwargs})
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
