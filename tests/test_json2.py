"""The JSON-2 transport (Odoo 19 and later) and the choice between it and XML-RPC."""

import io
import json
import logging
import urllib.error

import pytest

from odoo_mcp_readonly.errors import InvalidArgument
from odoo_mcp_readonly.rpc import OdooError, OdooReadClient

KEY = "private-test-key"
ME = [{"id": 7, "login": "bot", "company_ids": [1, 3]}]


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def http_error(status, body=b'{"name": "x", "message": "secret-record-content", "debug": "Traceback"}'):
    return urllib.error.HTTPError("https://odoo.example.com", status, "error", {}, io.BytesIO(body))


class Opener:
    """Answers each request from a table keyed by URL path; records what was sent."""

    def __init__(self, answers):
        self.answers, self.requests = answers, []

    def open(self, request, timeout):
        path = request.full_url.removeprefix("https://odoo.example.com")
        self.requests.append((request.get_method(), path, dict(request.header_items()),
                              request.data.decode() if request.data else None))
        answer = self.answers[path]
        if isinstance(answer, Exception):
            raise answer
        return Response(answer if isinstance(answer, bytes) else json.dumps(answer).encode())


def client(answers, **kwargs):
    c = OdooReadClient("https://odoo.example.com", "db", "bot", KEY, **kwargs)
    c.opener = Opener(answers)
    return c


IDENTITY = {"/json/2/res.users/context_get": {"uid": 7, "lang": "en_US", "tz": False},
            "/json/2/res.users/read": ME}


def test_search_read_sends_named_arguments_with_forced_context():
    c = client({**IDENTITY, "/json/2/res.partner/search_read": [{"id": 42, "name": "Acme"}]},
               company_id=3, lang="en_US", tz="UTC")
    rows = c.search_read("res.partner", [["name", "ilike", "a"]], ["name"], 5, 10, "name asc")
    assert rows == [{"id": 42, "name": "Acme"}]
    assert (c.transport, c.uid) == ("json2", 7)
    method, path, headers, body = c.opener.requests[-1]
    assert (method, path) == ("POST", "/json/2/res.partner/search_read")
    assert json.loads(body) == {"domain": [["name", "ilike", "a"]], "fields": ["name"], "limit": 5, "offset": 10,
                                "order": "name asc",
                                "context": {"allowed_company_ids": [3], "lang": "en_US", "tz": "UTC"}}
    assert headers["Authorization"] == f"bearer {KEY}"
    assert headers["X-odoo-database"] == "db"
    assert headers["Content-type"].startswith("application/json")


def test_read_sends_ids():
    c = client({**IDENTITY, "/json/2/res.partner/read": [{"id": 42, "name": "Acme"}]})
    assert c.read("res.partner", [42], ["name"]) == [{"id": 42, "name": "Acme"}]
    assert json.loads(c.opener.requests[-1][3]) == {"ids": [42], "fields": ["name"], "context": {}}


def test_the_key_never_appears_in_a_url_or_body():
    c = client({**IDENTITY, "/json/2/res.partner/read": []})
    c.read("res.partner", [1], ["name"])
    for _, path, _, body in c.opener.requests:
        assert KEY not in path and KEY not in (body or "")
    assert KEY not in repr(c)


def test_identity_is_checked_once():
    c = client({**IDENTITY, "/json/2/res.partner/read": []})
    c.read("res.partner", [1], ["name"])
    c.read("res.partner", [2], ["name"])
    assert [path for _, path, _, _ in c.opener.requests].count("/json/2/res.users/context_get") == 1


def xmlrpc_identity(c, uid=7):
    calls = []

    def rpc(endpoint, method, args):
        calls.append((endpoint, method))
        return uid if method == "authenticate" else [{"id": 1}]

    c._rpc = rpc
    return calls


def redirect():
    from odoo_mcp_readonly.rpc import _NoRedirect

    try:  # what the opener raises when Odoo answers 3xx
        _NoRedirect().redirect_request(None, None, 303, "See Other", {}, "https://odoo.example.com/web/login")
    except OdooError as error:
        return error


# Seen on real servers: Odoo 17 and 18 answer the unknown route with a redirect or a 404.
@pytest.mark.parametrize("answer", [http_error(404), redirect()], ids=["404", "redirect"])
def test_auto_falls_back_to_xmlrpc_only_when_the_route_does_not_exist(answer):
    c = client({"/json/2/res.users/context_get": answer})
    calls = xmlrpc_identity(c)
    assert c.search_read("res.partner", [], ["name"], 1) == [{"id": 1}]
    assert c.transport == "xmlrpc"
    assert calls == [("common", "authenticate"), ("object", "execute_kw")]


@pytest.mark.parametrize("status", [401, 403, 500, 502])
def test_auto_does_not_fall_back_on_other_errors(status):
    c = client({"/json/2/res.users/context_get": http_error(status)})
    calls = xmlrpc_identity(c)
    with pytest.raises(OdooError):
        c.search_read("res.partner", [], ["name"], 1)
    assert calls == [] and c.uid is None


@pytest.mark.parametrize("answer", [http_error(404), redirect()], ids=["404", "redirect"])
def test_json2_forced_fails_cleanly_on_an_older_odoo(answer):
    c = client({"/json/2/res.users/context_get": answer}, api="json2")
    calls = xmlrpc_identity(c)
    with pytest.raises(OdooError, match="JSON-2"):
        c.search_read("res.partner", [], ["name"], 1)
    assert calls == []


def test_xmlrpc_forced_never_asks_for_json2():
    c = client({}, api="xmlrpc")
    xmlrpc_identity(c)
    c.search_read("res.partner", [], ["name"], 1)
    assert c.opener.requests == [] and c.transport == "xmlrpc"


def test_unknown_api_mode_refused():
    with pytest.raises(ValueError):
        OdooReadClient("https://odoo.example.com", "db", "bot", KEY, api="jsonrpc")


@pytest.mark.parametrize("context,users,kwargs", [
    ({"uid": 8}, [{"id": 8, "login": "bot", "company_ids": [1]}], {"expected_uid": 7}),
    ({"uid": 7}, [{"id": 7, "login": "someone-else", "company_ids": [1]}], {}),
    ({"uid": 7}, ME, {"company_id": 2}),
    ({"uid": False}, ME, {}),
    ({"uid": True}, ME, {}),
    ({}, ME, {}),
    ([], ME, {}),
    ({"uid": 7}, [], {}),
    ({"uid": 7}, [None], {}),
    ({"uid": 7}, ["bot"], {}),
    ({"uid": 7}, {"login": "bot"}, {}),
    ({"uid": 7}, [{"id": 7, "login": "bot", "company_ids": False}], {"company_id": 1}),
], ids=["other-uid", "other-login", "company-not-allowed", "no-uid", "bool-uid", "empty", "not-a-dict", "no-user",
        "null-row", "text-row", "not-a-list", "companies-not-a-list"])
def test_wrong_identity_fails_before_any_business_call(context, users, kwargs):
    c = client({"/json/2/res.users/context_get": context, "/json/2/res.users/read": users,
                "/json/2/res.partner/search_read": [{"id": 1}]}, **kwargs)
    with pytest.raises(OdooError):
        c.search_read("res.partner", [], ["name"], 5)
    assert c.uid is None and c.transport is None
    assert all(path.startswith("/json/2/res.users/") for _, path, _, _ in c.opener.requests)


def ready(answers):
    c = client(answers)
    c.uid, c.transport = 7, "json2"
    return c


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 500])
def test_http_errors_are_bounded_and_logged_by_status_only(status, caplog):
    c = ready({"/json/2/res.partner/read": http_error(status)})
    with caplog.at_level(logging.WARNING, logger="odoo_mcp_readonly.rpc"):
        with pytest.raises(OdooError, match="rejected") as error:
            c.read("res.partner", [1], ["name"])
    assert str(status) in caplog.text
    for text in (str(error.value), caplog.text):
        assert "secret-record-content" not in text and "Traceback" not in text and KEY not in text


@pytest.mark.parametrize("body", [b"x" * (2 * 1024 * 1024 + 1), b"not json", b""],
                         ids=["oversized", "invalid", "empty"])
def test_bad_or_oversized_responses_are_bounded(body):
    c = ready({"/json/2/res.partner/read": body})
    with pytest.raises(OdooError) as error:
        c.read("res.partner", [1], ["name"])
    assert KEY not in str(error.value)


def test_unexpected_failures_log_only_the_exception_type(caplog):
    c = ready({"/json/2/res.partner/read": ConnectionResetError(f"peer said {KEY}")})
    with caplog.at_level(logging.WARNING, logger="odoo_mcp_readonly.rpc"):
        with pytest.raises(OdooError, match="see server logs"):
            c.read("res.partner", [1], ["name"])
    assert "ConnectionResetError" in caplog.text and KEY not in caplog.text


@pytest.mark.parametrize("model", ["res.partner/../res.users", "res.partner?x=1", "Res.Partner", "", "res..partner",
                                   "res.partner/write", "res.partner#"])
def test_model_names_that_could_change_the_url_are_refused_before_network(model):
    c = ready({})
    with pytest.raises(InvalidArgument):
        c.read(model, [1], ["name"])
    assert c.opener.requests == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), object()])
def test_values_json_cannot_carry_are_invalid_argument_before_network(value):
    c = ready({})
    with pytest.raises(InvalidArgument):
        c.search_read("res.partner", [["id", "=", value]], ["name"], 1)
    assert c.opener.requests == []


def test_a_redirect_after_the_identity_check_is_an_error_not_a_fallback():
    c = ready({"/json/2/res.partner/read": redirect()})
    with pytest.raises(OdooError, match="redirect refused"):
        c.read("res.partner", [1], ["name"])
    assert c.transport == "json2"
