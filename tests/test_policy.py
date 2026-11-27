import json

import pytest

from odoo_mcp_readonly.errors import InvalidArgument, NotAllowed
from odoo_mcp_readonly.policy import DEFAULT_ALLOWLIST, Policy


@pytest.fixture
def policy():
    return Policy({"res.partner": ["name", "email", "is_company"]}, default_limit=10, max_limit=50, max_offset=100)


def test_default_allowlist_loads():
    assert set(Policy().models()) == set(DEFAULT_ALLOWLIST)


def test_from_file(tmp_path):
    path = tmp_path / "allow.json"
    path.write_text(json.dumps({"res.partner": ["name"]}))
    assert Policy.from_file(path).models() == {"res.partner": ["id", "name"]}


@pytest.mark.parametrize("allow", [
    {"ir.config_parameter": ["key", "value"]},
    {"res.users.apikeys": ["name"]},
    {"res.users": ["login", "password"]},
    {"res.partner": []},
    {"not a model": ["name"]},
    {"res.partner": ["partner_id.email"]},
    {},
])
def test_dangerous_or_malformed_allowlists_rejected(allow):
    with pytest.raises(ValueError):
        Policy(allow)


def test_model_not_allowlisted(policy):
    with pytest.raises(NotAllowed):
        policy.model("account.move")


def test_strict_fields(policy):
    assert policy.fields("res.partner", ["name", "id"]) == ["name", "id"]
    assert policy.fields("res.partner", None) == ["email", "id", "is_company", "name"]
    with pytest.raises(NotAllowed):
        policy.fields("res.partner", ["name", "vat"])


def test_lenient_fields_drop_hidden(policy):
    assert policy.fields("res.partner", ["name", "vat"], strict=False) == ["name"]


def test_field_list_sent_to_odoo_is_never_empty(policy):
    # An empty list would make Odoo return every field of the model.
    assert policy.fields("res.partner", ["vat", "comment"], strict=False) == ["id"]
    assert policy.fields("res.partner", [], strict=True)


def test_domain_accepts_valid_terms(policy):
    domain = ["|", ["name", "ilike", "acme"], ("email", "=", None), "!", ["id", "in", [1, 2]]]
    assert policy.domain("res.partner", domain) == [
        "|", ["name", "ilike", "acme"], ["email", "=", None], "!", ["id", "in", [1, 2]]]


@pytest.mark.parametrize("domain,error", [
    ([["vat", "=", "x"]], NotAllowed),
    ([["parent_id.email", "=", "x"]], InvalidArgument),
    ([["name", "child_of", 1]], InvalidArgument),
    ([["name", "=", {"a": 1}]], InvalidArgument),
    ([["name", "=", "x" * 501]], InvalidArgument),
    ([["id", "in", list(range(201))]], InvalidArgument),
    (["OR"], InvalidArgument),
    ([["name", "="]], InvalidArgument),
    ([["name", "=", "x"]] * 31, InvalidArgument),
    ("name = x", InvalidArgument),
])
def test_domain_rejects(policy, domain, error):
    with pytest.raises(error):
        policy.domain("res.partner", domain)


def test_limits(policy):
    assert policy.limit(None) == 10
    assert policy.offset(None) == 0
    for bad in (0, 51, -1, True, "5"):
        with pytest.raises(InvalidArgument):
            policy.limit(bad)
    for bad in (-1, 101, False):
        with pytest.raises(InvalidArgument):
            policy.offset(bad)


def test_order(policy):
    assert policy.order("res.partner", None) == "id desc"
    assert policy.order("res.partner", "name ASC, id") == "name asc, id"
    for bad in ("vat desc", "name; drop", "name sideways", "a,b,c,d", "name desc nulls"):
        with pytest.raises((InvalidArgument, NotAllowed)):
            policy.order("res.partner", bad)
