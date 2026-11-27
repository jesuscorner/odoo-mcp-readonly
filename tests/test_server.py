import json

import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from starlette.testclient import TestClient

from fakes import FakeClient
from odoo_mcp_readonly.config import Config, OAuthConfig
from odoo_mcp_readonly.policy import Policy
from odoo_mcp_readonly.server import build_server, http_options
from odoo_mcp_readonly.service import ReadService

EXPECTED_TOOLS = {
    "list_allowed_models", "search_partners", "get_partner", "search_leads", "get_lead",
    "search_projects", "get_project", "search_tasks", "search_products", "search_invoices",
    "get_invoice", "search_read",
}
OAUTH = OAuthConfig(issuer="https://idp.example.com/realms/example",
                    jwks_uri="https://idp.example.com/certs", audience="odoo-mcp-readonly",
                    resource_url="https://mcp.example.com/mcp", allowed_subjects=frozenset({"owner"}))


def config(oauth=None):
    return Config(odoo_url="https://odoo.example.com", odoo_db="db", odoo_login="bot", odoo_api_key="k",
                  transport="streamable-http", oauth=oauth, allow_unauthenticated_http=oauth is None)


class Verifier:
    async def verify_token(self, token):
        scopes = {"read-owner": ["odoo.read"], "noscope-owner": []}.get(token)
        if scopes is None:
            return None
        return AccessToken(token=token, client_id="test", scopes=scopes, subject="owner")


def service():
    return ReadService(FakeClient(), Policy())


@pytest.fixture
def local_server():
    return build_server(service())


@pytest.fixture
def oauth_server():
    return build_server(service(), OAUTH, Verifier())


@pytest.mark.asyncio
async def test_tool_surface_is_exactly_the_read_tools(local_server):
    tools = {t.name: t for t in await local_server.list_tools()}
    assert set(tools) == EXPECTED_TOOLS
    for tool in tools.values():
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False


@pytest.mark.asyncio
async def test_stdio_style_call_returns_page(local_server):
    result = await local_server.call_tool("search_projects", {"query": "web", "limit": 2})
    page = json.loads(result.content[0].text)
    assert page["model"] == "project.project" and page["limit"] == 2


@pytest.mark.asyncio
async def test_structured_error_for_disallowed_model(local_server):
    # Anticipated errors are ToolErrors: the SDK turns them into isError results
    # whose text is shown to the model (checked over HTTP below).
    with pytest.raises(ToolError, match=r"\[not_allowed\] model res.users"):
        await local_server.call_tool("search_read", {"model": "res.users", "fields": ["login"]})


@pytest.mark.asyncio
async def test_invalid_argument_error_text(local_server):
    with pytest.raises(ToolError, match=r"\[invalid_argument\]") as error:
        await local_server.call_tool("search_projects", {"query": "x" * 201})
    assert not isinstance(error.value, UnexpectedToolError)


@pytest.mark.asyncio
@pytest.mark.parametrize("subject,scopes", [("owner", []), ("intruder", ["odoo.read"])])
async def test_scope_and_subject_rechecked_inside_tools(oauth_server, subject, scopes):
    token = AccessToken(token="t", client_id="test", scopes=scopes, subject=subject)
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        with pytest.raises(ToolError, match=r"\[not_allowed\]"):
            await oauth_server.call_tool("search_projects", {})
    finally:
        auth_context_var.reset(reset)


def test_http_denies_anonymous_and_publishes_metadata(oauth_server):
    with TestClient(oauth_server.streamable_http_app(**http_options(config(OAUTH)))) as client:
        response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                               headers={"Host": "localhost:8000"})
        assert response.status_code == 401
        assert "resource_metadata" in response.headers["www-authenticate"]
        metadata = client.get("/.well-known/oauth-protected-resource/mcp", headers={"Host": "localhost:8000"})
        assert metadata.status_code == 200
        assert metadata.json()["authorization_servers"] == [OAUTH.issuer]
        assert metadata.json()["scopes_supported"] == ["odoo.read"]


def test_http_read_with_valid_token_and_rebinding_protection(oauth_server):
    headers = {"Host": "mcp.example.com", "Authorization": "Bearer read-owner",
               "Accept": "application/json, text/event-stream"}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "search_partners", "arguments": {"query": "acme"}}}
    with TestClient(oauth_server.streamable_http_app(**http_options(config(OAUTH)))) as client:
        ok = client.post("/mcp", json=call, headers=headers)
        assert ok.status_code == 200 and not ok.json()["result"].get("isError", False)
        assert client.post("/mcp", json=call, headers={**headers, "Host": "attacker.example"}).status_code == 421
        assert client.post("/mcp", json=call, headers={**headers, "Origin": "https://attacker.example"}).status_code == 403
        bad = client.post("/mcp", headers=headers, json={**call, "params": {
            "name": "search_read", "arguments": {"model": "res.users", "fields": ["login"]}}})
        assert bad.json()["result"]["isError"] is True
        assert "[not_allowed]" in bad.json()["result"]["content"][0]["text"]
        noscope = client.post("/mcp", json=call, headers={**headers, "Authorization": "Bearer noscope-owner"})
        assert noscope.status_code == 403


def test_local_unauthenticated_http_only_accepts_loopback_hosts(local_server):
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
    headers = {"Host": "127.0.0.1:8000", "Accept": "application/json, text/event-stream"}
    with TestClient(local_server.streamable_http_app(**http_options(config()))) as client:
        response = client.post("/mcp", json=body, headers=headers)
        assert response.status_code == 200
        assert response.json()["result"]["serverInfo"]["name"] == "odoo-readonly"
        assert client.post("/mcp", json=body, headers={**headers, "Host": "odoo-mcp.example.com"}).status_code == 421


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,args", [
    ("get_partner", {"partner_id": 2**40}),
    ("search_read", {"model": "res.partner", "domain": [["id", "=", 2**40]]}),
    ("search_read", {"model": "res.partner", "domain": [["name", ["ilike"], "x"]]}),
    ("search_read", {"model": "res.partner", "domain": [["parent_id", "ilike", "acme"]]}),
])
async def test_bad_arguments_are_invalid_argument_not_crashes(local_server, tool, args):
    with pytest.raises(ToolError, match=r"\[invalid_argument\]") as error:
        await local_server.call_tool(tool, args)
    assert not isinstance(error.value, UnexpectedToolError)
