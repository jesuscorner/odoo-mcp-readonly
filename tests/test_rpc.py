import io
import logging
import xmlrpc.client

import pytest

from odoo_mcp_readonly.errors import InvalidArgument
from odoo_mcp_readonly.rpc import OdooError, OdooReadClient


@pytest.mark.parametrize("url", [
    "http://odoo.example.com",
    "https://user:password@odoo.example.com",
    "https://odoo.example.com?key=secret",
    "ftp://odoo.example.com",
])
def test_insecure_destinations_refused(url):
    with pytest.raises(ValueError):
        OdooReadClient(url, "db", "bot", "private-test-key")


@pytest.mark.parametrize("url", ["http://localhost:8069", "http://127.0.0.1:8069"])
def test_plain_http_only_for_loopback(url):
    assert OdooReadClient(url, "db", "bot", "private-test-key").url == url


def client(**kwargs):
    # This file covers the XML-RPC transport; tests/test_json2.py covers JSON-2 and the choice.
    kwargs.setdefault("api", "xmlrpc")
    return OdooReadClient("https://odoo.example.com", "db", "bot", "private-test-key", **kwargs)


def test_repr_hides_key():
    assert "private-test-key" not in repr(client())


@pytest.mark.parametrize("uid,companies", [(8, [1]), (7, [2]), (False, [1])])
def test_wrong_identity_or_company_fails_before_business_call(uid, companies):
    c = client(expected_uid=7, company_id=1)
    calls = []

    def rpc(endpoint, method, args):
        calls.append((endpoint, method, args[3] if endpoint == "object" else None))
        return uid if method == "authenticate" else [{"company_ids": companies}]

    c._rpc = rpc
    with pytest.raises(OdooError):
        c.search_read("res.partner", [], ["name"], 5)
    assert all(model in (None, "res.users") for _, _, model in calls)


def test_context_is_forced_and_kwargs_bounded():
    c = client(company_id=3, lang="en_US", tz="UTC")
    c.uid = 7
    calls = []
    c._rpc = lambda endpoint, method, args: calls.append((endpoint, method, args)) or []
    c.search_read("res.partner", [["name", "ilike", "a"]], ["name"], 5, 10, "name asc")
    endpoint, method, args = calls[0]
    assert (endpoint, method) == ("object", "execute_kw")
    assert args[3:5] == ["res.partner", "search_read"]
    assert args[6] == {"fields": ["name"], "limit": 5, "offset": 10, "order": "name asc",
                       "context": {"allowed_company_ids": [3], "lang": "en_US", "tz": "UTC"}}


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


@pytest.mark.parametrize("body", [
    b"x" * (2 * 1024 * 1024 + 1),
    b"<!DOCTYPE response><methodResponse/>",
    b"invalid xml",
], ids=["oversized", "doctype", "invalid"])
def test_bad_or_oversized_xml_errors_are_bounded(body):
    c = client()

    class Opener:
        def open(self, request, timeout):
            return Response(body)

    c.opener = Opener()
    with pytest.raises(OdooError) as error:
        c._rpc("object", "execute_kw", [])
    assert "private-test-key" not in str(error.value)


def test_valid_response_is_parsed():
    c = client()
    body = xmlrpc.client.dumps(([{"id": 42}],), methodresponse=True).encode()

    class Opener:
        def open(self, request, timeout):
            return Response(body)

    c.opener = Opener()
    assert c._rpc("object", "execute_kw", []) == [{"id": 42}]


class FailingOpener:
    def __init__(self, error=None, body=None):
        self.error, self.body, self.calls = error, body, 0

    def open(self, request, timeout):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return Response(self.body)


@pytest.mark.parametrize("value", [2**31, -(2**40), 10**30])
def test_unencodable_integers_are_invalid_argument_before_network(value):
    c = client()
    c.opener = FailingOpener(body=b"")
    with pytest.raises(InvalidArgument):
        c._rpc("object", "execute_kw", ["db", 7, "private-test-key", "res.partner", "read", [[value]], {}])
    assert c.opener.calls == 0


def test_specific_odoo_errors_keep_their_message(caplog):
    c = client()
    c.opener = FailingOpener(body=b"x" * (2 * 1024 * 1024 + 1))
    with caplog.at_level(logging.WARNING, logger="odoo_mcp_readonly.rpc"):
        with pytest.raises(OdooError, match="size limit"):
            c._rpc("object", "execute_kw", [])
    assert "size limit" in caplog.text


def test_redirects_keep_their_message():
    c = client()
    c.opener = FailingOpener(error=OdooError("Odoo redirect refused"))
    with pytest.raises(OdooError, match="redirect refused"):
        c._rpc("object", "execute_kw", [])


def test_fault_is_mapped_and_logged_without_upstream_text(caplog):
    c = client()
    fault = xmlrpc.client.dumps(xmlrpc.client.Fault(2, "Traceback ... secret-record-content"),
                                methodresponse=True).encode()
    c.opener = FailingOpener(body=fault)
    with caplog.at_level(logging.WARNING, logger="odoo_mcp_readonly.rpc"):
        with pytest.raises(OdooError, match="rejected") as error:
            c._rpc("object", "execute_kw", [])
    assert "secret-record-content" not in str(error.value)
    assert "Fault" in caplog.text
    assert "secret-record-content" not in caplog.text and "private-test-key" not in caplog.text


def test_unexpected_failures_log_only_the_exception_type(caplog):
    c = client()
    c.opener = FailingOpener(error=ConnectionResetError("peer said private-test-key"))
    with caplog.at_level(logging.WARNING, logger="odoo_mcp_readonly.rpc"):
        with pytest.raises(OdooError, match="see server logs"):
            c._rpc("object", "execute_kw", [])
    assert "ConnectionResetError" in caplog.text
    assert "private-test-key" not in caplog.text
