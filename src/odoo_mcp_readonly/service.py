"""Curated read operations built on the policy and the read-only client."""

from __future__ import annotations

from typing import Any

from .errors import InvalidArgument, NotFound
from .policy import MAX_INT, Policy

PARTNER = "res.partner"
LEAD = "crm.lead"
PROJECT = "project.project"
TASK = "project.task"
PRODUCT = "product.template"
INVOICE = "account.move"
INVOICE_LINE = "account.move.line"

PARTNER_FIELDS = ["name", "is_company", "parent_id", "email", "phone", "city", "country_id",
                  "vat", "customer_rank", "supplier_rank", "active"]
PARTNER_DETAIL = PARTNER_FIELDS + ["display_name", "commercial_partner_id", "website", "street",
                                   "zip", "state_id", "category_id", "company_id"]
LEAD_FIELDS = ["name", "type", "partner_id", "contact_name", "email_from", "stage_id", "user_id",
               "team_id", "expected_revenue", "probability", "date_deadline", "priority", "active"]
PROJECT_FIELDS = ["name", "partner_id", "user_id", "date_start", "date", "last_update_status", "active"]
TASK_FIELDS = ["name", "project_id", "stage_id", "user_ids", "partner_id", "date_deadline",
               "priority", "active"]
PRODUCT_FIELDS = ["name", "default_code", "type", "categ_id", "list_price", "uom_id",
                  "sale_ok", "purchase_ok", "active"]
INVOICE_FIELDS = ["name", "move_type", "partner_id", "invoice_date", "invoice_date_due", "state",
                  "payment_state", "currency_id", "amount_untaxed", "amount_tax", "amount_total",
                  "amount_residual", "invoice_origin", "ref"]
INVOICE_LINE_FIELDS = ["display_type", "name", "product_id", "quantity", "price_unit", "discount",
                       "price_subtotal", "price_total"]

MOVE_TYPES = {
    "customer": ["out_invoice", "out_refund"],
    "vendor": ["in_invoice", "in_refund"],
    "any": ["out_invoice", "out_refund", "in_invoice", "in_refund"],
}
INVOICE_STATES = frozenset({"draft", "posted", "cancel"})
PAYMENT_STATES = frozenset({"not_paid", "in_payment", "paid", "partial", "reversed"})


def record_id(value: Any, name: str = "id") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_INT:
        raise InvalidArgument(f"{name} must be a positive 32-bit integer")
    return value


def query_text(value: Any, maximum: int = 200) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > maximum:
        raise InvalidArgument(f"query must be text of at most {maximum} characters")
    return value.strip()


class ReadService:
    def __init__(self, client, policy: Policy) -> None:
        self.client, self.policy = client, policy

    # -- helpers -----------------------------------------------------------
    def _text_filter(self, model: str, query: str, candidates: list[str]) -> list:
        """OR an ``ilike`` over the candidate fields that are allowlisted."""
        if not query:
            return []
        fields = [f for f in candidates if self.policy.has_field(model, f)]
        if not fields:
            raise InvalidArgument(f"text search is not available for {model} with this allowlist")
        return ["|"] * (len(fields) - 1) + [[f, "ilike", query] for f in fields]

    def _page(self, model: str, domain: list, fields: list[str] | None, limit=None, offset=None,
              order=None, *, strict: bool = False) -> dict:
        model = self.policy.model(model)
        domain = self.policy.domain(model, domain)
        fields = self.policy.fields(model, fields, strict=strict)
        limit, offset = self.policy.limit(limit), self.policy.offset(offset)
        order = self.policy.order(model, order)
        rows = self.client.search_read(model, domain, fields, limit + 1, offset, order)
        has_more = len(rows) > limit
        return {
            "model": model,
            "records": rows[:limit],
            "limit": limit,
            "offset": offset,
            "has_more": has_more,
            "next_offset": offset + limit if has_more else None,
        }

    def _one(self, model: str, rid: int, fields: list[str], extra: list | None = None) -> dict:
        page = self._page(model, [["id", "=", rid]] + (extra or []), fields, 1, 0)
        if not page["records"]:
            raise NotFound(f"{model} {rid} does not exist or is not visible")
        return page["records"][0]

    # -- partners ----------------------------------------------------------
    def search_partners(self, query="", is_company=None, limit=None, offset=None) -> dict:
        domain = self._text_filter(PARTNER, query_text(query), ["name", "email", "vat"])
        if is_company is not None:
            if not isinstance(is_company, bool):
                raise InvalidArgument("is_company must be true, false or null")
            domain.append(["is_company", "=", is_company])
        return self._page(PARTNER, domain, PARTNER_FIELDS, limit, offset, "name asc, id desc")

    def get_partner(self, partner_id) -> dict:
        return {"partner": self._one(PARTNER, record_id(partner_id, "partner_id"), PARTNER_DETAIL)}

    # -- CRM -----------------------------------------------------------------
    def search_leads(self, query="", lead_type="any", limit=None, offset=None) -> dict:
        domain = self._text_filter(LEAD, query_text(query), ["name", "partner_name", "contact_name", "email_from"])
        if lead_type in ("lead", "opportunity"):
            domain.append(["type", "=", lead_type])
        elif lead_type != "any":
            raise InvalidArgument("lead_type must be 'any', 'lead' or 'opportunity'")
        return self._page(LEAD, domain, LEAD_FIELDS, limit, offset)

    def get_lead(self, lead_id) -> dict:
        return {"lead": self._one(LEAD, record_id(lead_id, "lead_id"), LEAD_FIELDS + ["partner_name", "tag_ids", "create_date"])}

    # -- projects and tasks --------------------------------------------------
    def search_projects(self, query="", limit=None, offset=None) -> dict:
        domain = self._text_filter(PROJECT, query_text(query), ["name"])
        return self._page(PROJECT, domain, PROJECT_FIELDS, limit, offset, "name asc, id desc")

    def get_project(self, project_id, task_limit=None) -> dict:
        pid = record_id(project_id, "project_id")
        project = self._one(PROJECT, pid, PROJECT_FIELDS + ["tag_ids", "company_id"])
        tasks = self._page(TASK, [["project_id", "=", pid]], TASK_FIELDS, task_limit, 0)
        return {"project": project, "tasks": tasks}

    def search_tasks(self, query="", project_id=None, limit=None, offset=None) -> dict:
        domain = self._text_filter(TASK, query_text(query), ["name"])
        if project_id is not None:
            domain.append(["project_id", "=", record_id(project_id, "project_id")])
        return self._page(TASK, domain, TASK_FIELDS, limit, offset)

    # -- products ------------------------------------------------------------
    def search_products(self, query="", limit=None, offset=None) -> dict:
        domain = self._text_filter(PRODUCT, query_text(query), ["name", "default_code"])
        return self._page(PRODUCT, domain, PRODUCT_FIELDS, limit, offset, "name asc, id desc")

    # -- invoices (read only) ----------------------------------------------
    def search_invoices(self, query="", move_type="customer", state=None, payment_state=None,
                        limit=None, offset=None) -> dict:
        if move_type not in MOVE_TYPES:
            raise InvalidArgument("move_type must be 'customer', 'vendor' or 'any'")
        domain = self._text_filter(INVOICE, query_text(query), ["name", "ref", "invoice_origin"])
        domain.append(["move_type", "in", MOVE_TYPES[move_type]])
        if state is not None:
            if state not in INVOICE_STATES:
                raise InvalidArgument(f"state must be one of {sorted(INVOICE_STATES)}")
            domain.append(["state", "=", state])
        if payment_state is not None:
            if payment_state not in PAYMENT_STATES:
                raise InvalidArgument(f"payment_state must be one of {sorted(PAYMENT_STATES)}")
            domain.append(["payment_state", "=", payment_state])
        return self._page(INVOICE, domain, INVOICE_FIELDS, limit, offset)

    def get_invoice(self, invoice_id, line_limit=None) -> dict:
        iid = record_id(invoice_id, "invoice_id")
        invoice = self._one(INVOICE, iid, INVOICE_FIELDS + ["company_id"],
                            [["move_type", "in", MOVE_TYPES["any"]]])
        lines = self._page(INVOICE_LINE, [["move_id", "=", iid], ["display_type", "in", ["product", "line_section", "line_note"]]],
                           INVOICE_LINE_FIELDS, line_limit, 0, "id asc")
        return {"invoice": invoice, "lines": lines}

    # -- generic, allowlist-bound ------------------------------------------
    def search_read(self, model, domain=None, fields=None, limit=None, offset=None, order=None) -> dict:
        return self._page(model, domain or [], fields, limit, offset, order, strict=True)

    def allowed_models(self) -> dict:
        return {
            "models": self.policy.models(),
            # Filter these only with '=', '!=', 'in', 'not in' and record ids.
            "relational_fields": self.policy.relational_fields(),
            "default_limit": self.policy.default_limit,
            "max_limit": self.policy.max_limit,
            "max_offset": self.policy.max_offset,
        }
