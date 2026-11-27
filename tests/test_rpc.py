import io
import xmlrpc.client

import pytest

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
