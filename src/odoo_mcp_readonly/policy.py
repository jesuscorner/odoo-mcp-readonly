"""Model/field allowlist, domain validation and pagination limits.

The policy is the single gate between tool arguments and the Odoo client:
every model, field, domain term and ``order`` clause is checked here before
any request leaves the process.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .errors import InvalidArgument, NotAllowed

MODEL_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
FIELD_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

# Never exposable, whatever the configuration says.
DENIED_MODELS = frozenset({
    "ir.config_parameter",
    "res.users.apikeys",
    "res.users.apikeys.description",
    "auth_totp.device",
    "ir.mail_server",
    "fetchmail.server",
    "payment.provider",
})
DENIED_FIELDS = frozenset({
    "password",
    "new_password",
    "api_key",
    "api_key_ids",
    "totp_secret",
    "signup_token",
    "oauth_access_token",
})

LOGICAL_OPERATORS = frozenset({"&", "|", "!"})
TERM_OPERATORS = frozenset({
    "=", "!=", ">", ">=", "<", "<=",
    "in", "not in",
    "like", "not like", "ilike", "not ilike", "=like", "=ilike",
})

MAX_DOMAIN_TERMS = 30
MAX_LIST_VALUES = 200
MAX_TEXT_VALUE = 500
MAX_ORDER_KEYS = 3

DEFAULT_ALLOWLIST: dict[str, list[str]] = {
    "res.partner": [
        "name", "display_name", "is_company", "parent_id", "commercial_partner_id",
        "email", "phone", "website", "street", "city", "zip", "state_id", "country_id",
        "vat", "customer_rank", "supplier_rank", "category_id", "active", "company_id",
    ],
    "crm.lead": [
        "name", "type", "partner_id", "contact_name", "partner_name", "email_from",
        "stage_id", "user_id", "team_id", "expected_revenue", "probability",
        "date_deadline", "priority", "tag_ids", "active", "create_date", "company_id",
    ],
    "project.project": [
        "name", "partner_id", "user_id", "date_start", "date", "last_update_status",
        "tag_ids", "active", "company_id",
    ],
    "project.task": [
        "name", "project_id", "stage_id", "user_ids", "partner_id", "date_deadline",
        "priority", "tag_ids", "active", "create_date", "company_id",
    ],
    "product.template": [
        "name", "default_code", "type", "categ_id", "list_price", "uom_id",
        "sale_ok", "purchase_ok", "active", "company_id",
    ],
    "account.move": [
        "name", "move_type", "partner_id", "invoice_date", "invoice_date_due", "state",
        "payment_state", "currency_id", "amount_untaxed", "amount_tax", "amount_total",
        "amount_residual", "invoice_origin", "ref", "company_id",
    ],
    "account.move.line": [
        "move_id", "display_type", "name", "product_id", "quantity", "price_unit",
        "discount", "price_subtotal", "price_total", "currency_id",
    ],
}


def _check_model_name(model: Any) -> str:
    if not isinstance(model, str) or len(model) > 120 or not MODEL_RE.match(model):
        raise InvalidArgument("model must be a dotted Odoo model name such as 'res.partner'")
    return model


def _check_field_name(field: Any) -> str:
    if not isinstance(field, str) or len(field) > 120 or not FIELD_RE.match(field):
        raise InvalidArgument(f"invalid field name: {field!r}"[:200])
    return field


class Policy:
    def __init__(
        self,
        allowlist: dict[str, list[str]] | None = None,
        *,
        default_limit: int = 20,
        max_limit: int = 100,
        max_offset: int = 10_000,
    ) -> None:
        if not 1 <= default_limit <= max_limit <= 500:
            raise ValueError("Require 1 <= default_limit <= max_limit <= 500")
        if max_offset < 0:
            raise ValueError("max_offset must be >= 0")
        self.default_limit = default_limit
        self.max_limit = max_limit
        self.max_offset = max_offset
        self._allow: dict[str, frozenset[str]] = {}
        source = DEFAULT_ALLOWLIST if allowlist is None else allowlist
        if not isinstance(source, dict) or not source:
            raise ValueError("The allowlist must be a non-empty mapping of model -> fields")
        try:
            self._load(source)
        except InvalidArgument as error:
            raise ValueError(f"Invalid allowlist: {error.message}") from None

    def _load(self, source: dict) -> None:
        for model, fields in source.items():
            model = _check_model_name(model)
            if model in DENIED_MODELS:
                raise ValueError(f"Model {model} can never be exposed")
            if not isinstance(fields, list) or not fields:
                raise ValueError(f"Model {model} needs a non-empty field list")
            checked = {_check_field_name(f) for f in fields}
            denied = checked & DENIED_FIELDS
            if denied:
                raise ValueError(f"Fields {sorted(denied)} can never be exposed")
            checked.add("id")
            self._allow[model] = frozenset(checked)

    @classmethod
    def from_file(cls, path: str | Path, **limits: int) -> "Policy":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data, **limits)

    # -- models and fields -------------------------------------------------
    def models(self) -> dict[str, list[str]]:
        return {model: sorted(fields) for model, fields in sorted(self._allow.items())}

    def is_allowed(self, model: str) -> bool:
        return model in self._allow

    def model(self, model: Any) -> str:
        model = _check_model_name(model)
        if model not in self._allow:
            raise NotAllowed(f"model {model} is not in the allowlist")
        return model

    def fields(self, model: str, requested: list[str] | None, *, strict: bool = True) -> list[str]:
        """Return the fields to read.

        ``strict`` (generic tool): any non-allowlisted field is an error.
        Non-strict (curated tools): silently keep the allowlisted subset, so an
        operator can hide a field just by removing it from the configuration.
        """
        allowed = self._allow[self.model(model)]
        if not requested:
            return sorted(allowed)
        if not isinstance(requested, list) or len(requested) > 100:
            raise InvalidArgument("fields must be a list of at most 100 names")
        names = [_check_field_name(f) for f in requested]
        if strict:
            hidden = sorted(set(names) - allowed)
            if hidden:
                raise NotAllowed(f"fields not allowlisted for {model}: {', '.join(hidden)}"[:300])
            return list(dict.fromkeys(names))
        # Never return an empty list: Odoo reads *every* field when fields == [].
        return [f for f in dict.fromkeys(names) if f in allowed] or ["id"]

    def has_field(self, model: str, field: str) -> bool:
        return field in self._allow.get(model, ())

    # -- domains -----------------------------------------------------------
    def domain(self, model: str, domain: Any) -> list:
        allowed = self._allow[self.model(model)]
        if domain is None:
            return []
        if not isinstance(domain, list) or len(domain) > MAX_DOMAIN_TERMS:
            raise InvalidArgument(f"domain must be a list of at most {MAX_DOMAIN_TERMS} items")
        result: list = []
        for item in domain:
            if isinstance(item, str):
                if item not in LOGICAL_OPERATORS:
                    raise InvalidArgument("domain strings must be '&', '|' or '!'")
                result.append(item)
                continue
            if not isinstance(item, (list, tuple)) or len(item) != 3:
                raise InvalidArgument("each domain term must be [field, operator, value]")
            field, operator, value = item
            _check_field_name(field)  # rejects dotted paths such as partner_id.email
            if field not in allowed:
                raise NotAllowed(f"field {field} is not allowlisted for {model}")
            if operator not in TERM_OPERATORS:
                raise InvalidArgument(f"operator {operator!r} is not supported"[:120])
            result.append([field, operator, self._value(value)])
        return result

    @staticmethod
    def _scalar(value: Any) -> Any:
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, str):
            if len(value) > MAX_TEXT_VALUE:
                raise InvalidArgument(f"domain text values are limited to {MAX_TEXT_VALUE} characters")
            return value
        raise InvalidArgument("domain values must be scalars or lists of scalars")

    def _value(self, value: Any) -> Any:
        if isinstance(value, (list, tuple)):
            if len(value) > MAX_LIST_VALUES:
                raise InvalidArgument(f"domain lists are limited to {MAX_LIST_VALUES} values")
            return [self._scalar(v) for v in value]
        return self._scalar(value)

    # -- pagination --------------------------------------------------------
    def limit(self, limit: Any) -> int:
        if limit is None:
            return self.default_limit
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= self.max_limit:
            raise InvalidArgument(f"limit must be an integer between 1 and {self.max_limit}")
        return limit

    def offset(self, offset: Any) -> int:
        if offset is None:
            return 0
        if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= self.max_offset:
            raise InvalidArgument(f"offset must be an integer between 0 and {self.max_offset}")
        return offset

    def order(self, model: str, order: Any) -> str:
        if order is None or order == "":
            return "id desc"
        if not isinstance(order, str) or len(order) > 200:
            raise InvalidArgument("order must be a short string such as 'name asc, id desc'")
        allowed = self._allow[self.model(model)]
        keys = [part.strip() for part in order.split(",")]
        if len(keys) > MAX_ORDER_KEYS:
            raise InvalidArgument(f"order accepts at most {MAX_ORDER_KEYS} keys")
        clean = []
        for key in keys:
            bits = key.split()
            if not 1 <= len(bits) <= 2 or (len(bits) == 2 and bits[1].lower() not in ("asc", "desc")):
                raise InvalidArgument("each order key must be 'field' or 'field asc|desc'")
            field = _check_field_name(bits[0])
            if field not in allowed:
                raise NotAllowed(f"cannot order by non-allowlisted field {field}")
            clean.append(field + (" " + bits[1].lower() if len(bits) == 2 else ""))
        return ", ".join(clean)
