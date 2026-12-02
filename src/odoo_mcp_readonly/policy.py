"""Model/field allowlist, domain validation and pagination limits.

The policy is the single gate between tool arguments and the Odoo client:
every model, field, domain term and ``order`` clause is checked here before
any request leaves the process.
"""

from __future__ import annotations

import json
import math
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

# Relational fields only accept record ids in domains. Any text or other operator
# makes Odoo run name_search on the related model, which may match fields outside
# the allowlist (res.partner's searches email, ref and VAT) and leak yes/no
# answers about them.
RELATIONAL_TYPES = frozenset({"many2one", "one2many", "many2many"})
RELATIONAL_OPERATORS = frozenset({"=", "!=", "in", "not in"})
FIELD_TYPES = RELATIONAL_TYPES | frozenset({
    "boolean", "integer", "float", "monetary", "char", "text", "html", "date", "datetime",
    "selection", "binary", "image", "json", "properties", "properties_definition",
    "reference", "many2one_reference",
})
# Fields Odoo resolves in domains through _rec_names_search / name_search, which
# may cover fields outside the allowlist. They can be read but not filtered on.
NAME_SEARCH_FIELDS = frozenset({"display_name"})

# XML-RPC integers are 32-bit signed; larger values cannot even be encoded there.
# The same bound applies over JSON-2, so a request behaves the same on both.
MAX_INT = 2**31 - 1
MIN_INT = -(2**31)

MAX_DOMAIN_TERMS = 30
MAX_LIST_VALUES = 200
MAX_TEXT_VALUE = 500
MAX_ORDER_KEYS = 3

# field -> Odoo field type. Types matter for relational fields (see above).
DEFAULT_ALLOWLIST: dict[str, dict[str, str]] = {
    "res.partner": {
        "name": "char", "display_name": "char", "is_company": "boolean",
        "parent_id": "many2one", "commercial_partner_id": "many2one",
        "email": "char", "phone": "char", "website": "char", "street": "char",
        "city": "char", "zip": "char", "state_id": "many2one", "country_id": "many2one",
        "vat": "char", "customer_rank": "integer", "supplier_rank": "integer",
        "category_id": "many2many", "active": "boolean", "company_id": "many2one",
    },
    "crm.lead": {
        "name": "char", "type": "selection", "partner_id": "many2one", "contact_name": "char",
        "partner_name": "char", "email_from": "char", "stage_id": "many2one",
        "user_id": "many2one", "team_id": "many2one", "expected_revenue": "monetary",
        "probability": "float", "date_deadline": "date", "priority": "selection",
        "tag_ids": "many2many", "active": "boolean", "create_date": "datetime",
        "company_id": "many2one",
    },
    "project.project": {
        "name": "char", "partner_id": "many2one", "user_id": "many2one", "date_start": "date",
        "date": "date", "last_update_status": "selection", "tag_ids": "many2many",
        "active": "boolean", "company_id": "many2one",
    },
    "project.task": {
        "name": "char", "project_id": "many2one", "stage_id": "many2one",
        "user_ids": "many2many", "partner_id": "many2one", "date_deadline": "datetime",
        "priority": "selection", "tag_ids": "many2many", "active": "boolean",
        "create_date": "datetime", "company_id": "many2one",
    },
    "product.template": {
        "name": "char", "default_code": "char", "type": "selection", "categ_id": "many2one",
        "list_price": "float", "uom_id": "many2one", "sale_ok": "boolean",
        "purchase_ok": "boolean", "active": "boolean", "company_id": "many2one",
    },
    "account.move": {
        "name": "char", "move_type": "selection", "partner_id": "many2one",
        "invoice_date": "date", "invoice_date_due": "date", "state": "selection",
        "payment_state": "selection", "currency_id": "many2one",
        "amount_untaxed": "monetary", "amount_tax": "monetary", "amount_total": "monetary",
        "amount_residual": "monetary", "invoice_origin": "char", "ref": "char",
        "company_id": "many2one",
    },
    "account.move.line": {
        "move_id": "many2one", "display_type": "selection", "name": "char",
        "product_id": "many2one", "quantity": "float", "price_unit": "float",
        "discount": "float", "price_subtotal": "monetary", "price_total": "monetary",
        "currency_id": "many2one",
    },
}


def _check_model_name(model: Any) -> str:
    if not isinstance(model, str) or len(model) > 120 or not MODEL_RE.match(model):
        raise InvalidArgument("model must be a dotted Odoo model name such as 'res.partner'")
    return model


def _check_field_name(field: Any) -> str:
    if not isinstance(field, str) or len(field) > 120 or not FIELD_RE.match(field):
        raise InvalidArgument(f"invalid field name: {field!r}"[:200])
    return field


def _is_relational_name(field: str) -> bool:
    """Conservative default for untyped allowlists: Odoo names relational fields *_id / *_ids."""
    return field.endswith(("_id", "_ids"))


class Policy:
    def __init__(
        self,
        allowlist: dict[str, list[str] | dict[str, str]] | None = None,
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
        self._relational: dict[str, frozenset[str]] = {}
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
            if isinstance(fields, list) and fields:
                # Untyped: treat *_id / *_ids as relational.
                checked = {_check_field_name(f) for f in fields}
                relational = {f for f in checked if _is_relational_name(f)}
            elif isinstance(fields, dict) and fields:
                # Typed: {"field": "odoo_type"}; the declared type wins.
                checked = {_check_field_name(f) for f in fields}
                for name, kind in fields.items():
                    if not isinstance(kind, str) or kind not in FIELD_TYPES:
                        raise ValueError(f"Field {model}.{name} has unknown type {kind!r}"[:200])
                relational = {f for f, kind in fields.items() if kind in RELATIONAL_TYPES}
            else:
                raise ValueError(f"Model {model} needs a non-empty field list or field -> type mapping")
            denied = checked & DENIED_FIELDS
            if denied:
                raise ValueError(f"Fields {sorted(denied)} can never be exposed")
            if "id" in relational:
                raise ValueError(f"Field {model}.id is the record id, not a relational field")
            checked.add("id")
            self._allow[model] = frozenset(checked)
            self._relational[model] = frozenset(relational)

    @classmethod
    def from_file(cls, path: str | Path, **limits: int) -> "Policy":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data, **limits)

    # -- models and fields -------------------------------------------------
    def models(self) -> dict[str, list[str]]:
        return {model: sorted(fields) for model, fields in sorted(self._allow.items())}

    def relational_fields(self) -> dict[str, list[str]]:
        """Fields that only accept record ids in domains, per model."""
        return {model: sorted(fields) for model, fields in sorted(self._relational.items()) if fields}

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
        relational = self._relational[model]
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
            if field in NAME_SEARCH_FIELDS:
                raise NotAllowed(f"cannot filter on {field}; filter on name or another allowlisted field")
            if not isinstance(operator, str) or operator not in TERM_OPERATORS:
                raise InvalidArgument(f"operator {operator!r} is not supported"[:120])
            if field in relational:
                result.append([field, operator, self._relational_value(field, operator, value)])
            else:
                result.append([field, operator, self._value(value)])
        return result

    @staticmethod
    def _record_id(value: Any) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_INT

    def _relational_value(self, field: str, operator: str, value: Any) -> Any:
        """Relational fields: ``=``/``!=`` an id or false, ``in``/``not in`` a list of ids."""
        hint = (f"{field} is relational: use '=', '!=', 'in' or 'not in' with record ids "
                "(or '='/'!=' false); text matching on related records is not allowed")
        if operator not in RELATIONAL_OPERATORS:
            raise InvalidArgument(hint)
        if operator in ("in", "not in"):
            if not isinstance(value, (list, tuple)) or len(value) > MAX_LIST_VALUES:
                raise InvalidArgument(hint)
            if not all(self._record_id(v) for v in value):
                raise InvalidArgument(hint)
            return list(value)
        if value is False or value is None:
            return False
        if not self._record_id(value):
            raise InvalidArgument(hint)
        return value

    @staticmethod
    def _scalar(value: Any) -> Any:
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, int):
            if not MIN_INT <= value <= MAX_INT:
                raise InvalidArgument("domain integers must fit in 32 bits")
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise InvalidArgument("domain numbers must be finite")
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
            if field in self._relational[model]:
                # Odoo would sort by the related model's own _order fields.
                raise NotAllowed(f"cannot order by relational field {field}")
            clean.append(field + (" " + bits[1].lower() if len(bits) == 2 else ""))
        return ", ".join(clean)
