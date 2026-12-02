"""The server must be unable to change data in Odoo.

Three independent checks:
1. the client refuses every non-read method before any network I/O;
2. driving every MCP tool end to end only ever sends read methods to Odoo;
3. no write method name or call appears anywhere in the package source.
"""

import ast
import inspect
import json
from pathlib import Path

import pytest

import odoo_mcp_readonly
from odoo_mcp_readonly.errors import ReadOnlyViolation
from odoo_mcp_readonly.policy import Policy
from odoo_mcp_readonly.rpc import READ_METHODS, OdooReadClient
from odoo_mcp_readonly.server import build_server
from odoo_mcp_readonly.service import ReadService

WRITE_METHODS = [
    "create", "write", "unlink", "copy", "copy_data", "name_create", "load",
    "toggle_active", "action_archive", "action_unarchive", "action_post", "action_confirm",
    "button_draft", "button_cancel", "message_post", "message_subscribe", "sudo",
    "with_user", "execute", "execute_kw", "action_register_payment", "_write",
]
SRC = Path(odoo_mcp_readonly.__file__).parent


class RecordingClient(OdooReadClient):
    """Replaces both transports and records every (endpoint, method) that would be sent."""

    def __init__(self, api="xmlrpc"):
        super().__init__("https://odoo.example.com", "db", "bot", "test-key", api=api)
        self.sent = []

    def _rpc(self, endpoint, method, args):
        odoo_method = args[4] if endpoint == "object" else method
        self.sent.append((endpoint, odoo_method))
        if method == "authenticate":
            return 7
        return [{"id": 1, "name": "Example", "move_type": "out_invoice"}]

    def _json2(self, model, method, payload, *, probe=False):
        self.sent.append(("json2", method))
        if method == "context_get":
            return {"uid": 7, "lang": "en_US", "tz": False}
        return [{"id": 1, "name": "Example", "move_type": "out_invoice", "login": "bot", "company_ids": [1]}]


ALLOWED_REQUESTS = {
    "xmlrpc": {("common", "authenticate"), ("object", "search_read"), ("object", "read")},
    # context_get is the identity check: it returns the caller's uid, language and time zone.
    "json2": {("json2", "context_get"), ("json2", "search_read"), ("json2", "read")},
}


def test_read_method_set_is_minimal():
    assert READ_METHODS == {"search_read", "read"}


@pytest.mark.parametrize("api", ["xmlrpc", "json2", "auto"])
@pytest.mark.parametrize("method", WRITE_METHODS)
def test_client_refuses_write_methods_before_network(method, api):
    client = RecordingClient(api)
    with pytest.raises(ReadOnlyViolation):
        client._execute_kw("res.partner", method, [[1]], {})
    assert client.sent == []  # not even authentication happened


def test_client_has_no_generic_call_surface():
    public = {name for name, _ in inspect.getmembers(OdooReadClient, callable) if not name.startswith("_")}
    assert public == {"search_read", "read"}


SAMPLE_ARGS = {
    "list_allowed_models": {},
    "search_partners": {"query": "acme", "is_company": True},
    "get_partner": {"partner_id": 1},
    "search_leads": {"query": "x", "lead_type": "opportunity"},
    "get_lead": {"lead_id": 1},
    "search_projects": {"query": "x"},
    "get_project": {"project_id": 1},
    "search_tasks": {"query": "x", "project_id": 1},
    "search_products": {"query": "x"},
    "search_invoices": {"state": "posted"},
    "get_invoice": {"invoice_id": 1},
    "search_read": {"model": "res.partner", "domain": [["name", "ilike", "x"]], "fields": ["name"]},
}


@pytest.mark.parametrize("api", ["xmlrpc", "json2"])
@pytest.mark.asyncio
async def test_every_tool_only_sends_read_methods(api):
    client = RecordingClient(api)
    server = build_server(ReadService(client, Policy()))
    tools = {t.name for t in await server.list_tools()}
    assert tools == set(SAMPLE_ARGS), "a new tool needs a sample call in this test"
    for name, args in SAMPLE_ARGS.items():
        result = await server.call_tool(name, args)
        assert not result.is_error, (name, result.content[0].text)
        json.loads(result.content[0].text)
    assert client.sent, "the tools should have reached the fake transport"
    assert set(client.sent) <= ALLOWED_REQUESTS[api], set(client.sent) - ALLOWED_REQUESTS[api]
    assert "search_read" in {method for _, method in client.sent}


def _source_files():
    files = sorted(SRC.rglob("*.py"))
    assert files
    return files


@pytest.mark.parametrize("path", _source_files(), ids=lambda p: p.name)
def test_no_write_method_appears_in_source(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    forbidden = set(WRITE_METHODS) - {"execute_kw"}  # the XML-RPC transport entry point itself
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert node.value not in forbidden, f"{path.name}:{node.lineno} contains {node.value!r}"
        if isinstance(node, ast.Attribute):
            assert node.attr not in forbidden, f"{path.name}:{node.lineno} accesses .{node.attr}"
