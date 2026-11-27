import pytest

from fakes import FakeClient
from odoo_mcp_readonly.errors import InvalidArgument, NotAllowed, NotFound
from odoo_mcp_readonly.policy import Policy
from odoo_mcp_readonly.service import ReadService


@pytest.fixture
def service():
    return ReadService(FakeClient(), Policy(default_limit=5, max_limit=20))


def last(service):
    return service.client.calls[-1]


def test_pagination_fetches_one_extra_and_reports_next_offset():
    rows = [{"id": i} for i in range(10)]
    svc = ReadService(FakeClient(rows), Policy(default_limit=5, max_limit=20))
    page = svc.search_projects(limit=3, offset=6)
    assert last(svc)[4:6] == (4, 6)
    assert len(page["records"]) == 3
    assert page["has_more"] is True and page["next_offset"] == 9
    page = svc.search_projects(limit=20)
    assert page["has_more"] is False and page["next_offset"] is None


def test_partner_text_search_builds_or_domain(service):
    service.search_partners("acme", is_company=True)
    _, model, domain, fields, *_ = last(service)
    assert model == "res.partner"
    assert domain == ["|", "|", ["name", "ilike", "acme"], ["email", "ilike", "acme"],
                      ["vat", "ilike", "acme"], ["is_company", "=", True]]
    assert "email" in fields


def test_curated_tools_respect_a_reduced_allowlist():
    svc = ReadService(FakeClient(), Policy({"res.partner": ["name", "is_company"]}))
    svc.search_partners("acme")
    _, _, domain, fields, *_ = last(svc)
    assert domain == [["name", "ilike", "acme"]]
    assert set(fields) == {"name", "is_company"}
    with pytest.raises(NotAllowed):
        svc.search_leads()


def test_leads_type_filter(service):
    service.search_leads(lead_type="opportunity")
    assert last(service)[2] == [["type", "=", "opportunity"]]
    with pytest.raises(InvalidArgument):
        service.search_leads(lead_type="won")


def test_get_project_reads_project_and_tasks(service):
    result = service.get_project(23, task_limit=4)
    models = [c[1] for c in service.client.calls]
    assert models == ["project.project", "project.task"]
    assert service.client.calls[1][2] == [["project_id", "=", 23]]
    assert result["tasks"]["limit"] == 4


def test_invoices_are_scoped_to_invoice_types(service):
    service.search_invoices(move_type="vendor", state="posted", payment_state="not_paid")
    assert last(service)[2] == [["move_type", "in", ["in_invoice", "in_refund"]],
                                ["state", "=", "posted"], ["payment_state", "=", "not_paid"]]
    service.get_invoice(7)
    header, lines = service.client.calls[-2:]
    assert header[2] == [["id", "=", 7], ["move_type", "in", ["out_invoice", "out_refund", "in_invoice", "in_refund"]]]
    assert lines[1] == "account.move.line" and lines[2][0] == ["move_id", "=", 7]
    for bad in ({"move_type": "entry"}, {"state": "paid"}, {"payment_state": "maybe"}):
        with pytest.raises(InvalidArgument):
            service.search_invoices(**bad)


def test_not_found():
    svc = ReadService(FakeClient(rows=[]), Policy())
    with pytest.raises(NotFound):
        svc.get_partner(99)


@pytest.mark.parametrize("bad_id", [0, -1, True, "12", None, 2**31, 10**30])
def test_invalid_ids_make_no_request(service, bad_id):
    with pytest.raises(InvalidArgument):
        service.get_partner(bad_id)
    assert not service.client.calls


def test_generic_search_read_is_strict(service):
    service.search_read("res.partner", [["name", "=", "x"]], ["name"], 2, 0, "name asc")
    assert last(service)[1:] == ("res.partner", [["name", "=", "x"]], ["name"], 3, 0, "name asc")
    with pytest.raises(NotAllowed):
        service.search_read("res.users", [], ["login"])
    with pytest.raises(NotAllowed):
        service.search_read("res.partner", [], ["name", "comment"])
    with pytest.raises(NotAllowed):
        service.search_read("res.partner", [["comment", "ilike", "x"]], ["name"])
    assert len(service.client.calls) == 1


def test_query_length_bounded(service):
    with pytest.raises(InvalidArgument):
        service.search_projects("x" * 201)


def test_allowed_models_reports_relational_fields(service):
    result = service.allowed_models()
    assert "partner_id" in result["relational_fields"]["crm.lead"]
    assert set(result["relational_fields"]) <= set(result["models"])


def test_curated_text_search_never_filters_relational_fields(service):
    service.search_leads("acme")
    service.search_invoices("INV")
    relational = service.policy.relational_fields()
    for _, model, domain, *_ in service.client.calls:
        for term in domain:
            if isinstance(term, (list, tuple)) and term[0] in relational.get(model, []):
                assert term[1] in ("=", "!=", "in", "not in")
