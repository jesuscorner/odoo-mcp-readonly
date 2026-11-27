import json
import math
from pathlib import Path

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


@pytest.mark.parametrize("operator", [["="], {"op": "="}, None, 1, ("in",)])
def test_non_string_operator_is_invalid_argument(policy, operator):
    # A list used to reach the set lookup and raise TypeError (a generic crash).
    with pytest.raises(InvalidArgument):
        policy.domain("res.partner", [["name", operator, "x"]])


@pytest.mark.parametrize("value", [2**31, -(2**31) - 1, 10**40, [1, 2**31], math.inf, math.nan])
def test_domain_numbers_must_be_encodable(policy, value):
    # XML-RPC cannot encode integers beyond 32 bits (OverflowError before the fix).
    with pytest.raises(InvalidArgument):
        policy.domain("res.partner", [["id", "in" if isinstance(value, list) else "=", value]])


def test_domain_accepts_32_bit_bounds(policy):
    assert policy.domain("res.partner", [["id", "<=", 2**31 - 1], ["id", ">=", -(2**31)]])


TYPED = {"res.partner": {"name": "char", "email": "char", "parent_id": "many2one",
                         "category_id": "many2many", "child_ids": "one2many",
                         "x_external_id": "char", "display_name": "char"}}


@pytest.fixture
def typed():
    return Policy(TYPED)


@pytest.mark.parametrize("term", [
    ["parent_id", "ilike", "acme"],
    ["parent_id", "like", "acme"],
    ["parent_id", "=like", "a%"],
    ["parent_id", "not ilike", "acme"],
    ["parent_id", "=", "Acme Ltd"],
    ["parent_id", "!=", "acme@example.com"],
    ["parent_id", "in", ["Acme"]],
    ["parent_id", "in", [1, "Acme"]],
    ["parent_id", "in", 3],
    ["parent_id", "=", True],
    ["parent_id", "=", 0],
    ["parent_id", "=", 2**31],
    ["parent_id", ">", 3],
    ["category_id", "ilike", "vip"],
    ["child_ids", "=", "someone@example.com"],
    ["child_ids", "in", [None]],
])
def test_relational_fields_only_accept_record_ids(typed, term):
    # Text on a relational field makes Odoo name_search the related model, which on
    # res.partner also matches email/ref/vat: a yes/no oracle outside the allowlist.
    with pytest.raises(InvalidArgument, match="relational"):
        typed.domain("res.partner", [term])


def test_relational_fields_accept_ids_and_false(typed):
    domain = [["parent_id", "=", 7], ["parent_id", "!=", False], ["parent_id", "=", None],
              ["category_id", "in", [1, 2]], ["child_ids", "not in", [3]], ["parent_id", "!=", 9]]
    assert typed.domain("res.partner", domain) == [
        ["parent_id", "=", 7], ["parent_id", "!=", False], ["parent_id", "=", False],
        ["category_id", "in", [1, 2]], ["child_ids", "not in", [3]], ["parent_id", "!=", 9]]


def test_declared_type_wins_over_name_heuristic(typed):
    assert typed.domain("res.partner", [["x_external_id", "ilike", "abc"]])


def test_untyped_allowlist_treats_id_suffixes_as_relational():
    policy = Policy({"res.partner": ["name", "parent_id", "category_id", "child_ids"]})
    assert policy.relational_fields() == {"res.partner": ["category_id", "child_ids", "parent_id"]}
    assert policy.domain("res.partner", [["name", "ilike", "acme"]])
    with pytest.raises(InvalidArgument, match="relational"):
        policy.domain("res.partner", [["parent_id", "ilike", "acme"]])


def test_display_name_cannot_be_filtered(typed):
    # Odoo resolves display_name through _rec_names_search (email, ref, vat... on res.partner).
    with pytest.raises(NotAllowed, match="display_name"):
        typed.domain("res.partner", [["display_name", "ilike", "acme"]])
    assert "display_name" in typed.fields("res.partner", ["display_name"])


def test_cannot_order_by_relational_field(typed):
    with pytest.raises(NotAllowed, match="relational"):
        typed.order("res.partner", "parent_id desc")


@pytest.mark.parametrize("allow", [
    {"res.partner": {"name": "chr"}},
    {"res.partner": {"name": 1}},
    {"res.partner": {"name": ["char"]}},
    {"res.partner": {"name": {"type": "char"}}},
    {"res.partner": {"id": "many2one"}},
    {"res.partner": {}},
])
def test_typed_allowlist_rejects_bad_types(allow):
    with pytest.raises(ValueError):
        Policy(allow)


def test_default_allowlist_declares_relational_fields():
    relational = Policy().relational_fields()
    assert "partner_id" in relational["crm.lead"] and "tag_ids" in relational["crm.lead"]
    assert "move_id" in relational["account.move.line"]
    assert "name" not in relational["res.partner"]


def test_example_allowlist_matches_the_built_in_default():
    path = Path(__file__).resolve().parents[1] / "examples" / "allowlist.json"
    assert json.loads(path.read_text(encoding="utf-8")) == DEFAULT_ALLOWLIST
