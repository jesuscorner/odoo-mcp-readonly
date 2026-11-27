import os

import pytest

from odoo_mcp_readonly.config import ConfigError, load_config

BASE = {"ODOO_URL": "https://odoo.example.com", "ODOO_DB": "db", "ODOO_LOGIN": "bot",
        "ODOO_API_KEY": "test-key"}
OAUTH = {"MCP_OAUTH_ISSUER": "https://idp.example.com/realms/x",
         "MCP_OAUTH_JWKS_URI": "https://idp.example.com/realms/x/certs",
         "MCP_OAUTH_AUDIENCE": "odoo-mcp", "MCP_OAUTH_RESOURCE_URL": "https://mcp.example.com/odoo/mcp",
         "MCP_OAUTH_ALLOWED_SUBJECTS": "sub-1, sub-2"}


def test_minimal_stdio():
    config = load_config(BASE)
    assert config.transport == "stdio" and config.oauth is None
    assert "test-key" not in repr(config)


def test_missing_required():
    with pytest.raises(ConfigError, match="ODOO_DB"):
        load_config({k: v for k, v in BASE.items() if k != "ODOO_DB"})


def test_exactly_one_key_source(tmp_path):
    key = tmp_path / "key"
    key.write_text("from-file\n")
    os.chmod(key, 0o600)
    with pytest.raises(ConfigError):
        load_config({**BASE, "ODOO_API_KEY_FILE": str(key)})
    env = {k: v for k, v in BASE.items() if k != "ODOO_API_KEY"}
    assert load_config({**env, "ODOO_API_KEY_FILE": str(key)}).odoo_api_key == "from-file"
    os.chmod(key, 0o644)
    with pytest.raises(ConfigError, match="600"):
        load_config({**env, "ODOO_API_KEY_FILE": str(key)})
    link = tmp_path / "link"
    link.symlink_to(key)
    with pytest.raises(ConfigError, match="symlink"):
        load_config({**env, "ODOO_API_KEY_FILE": str(link)})


def test_http_requires_auth_or_explicit_local_opt_in():
    with pytest.raises(ConfigError):
        load_config({**BASE, "MCP_TRANSPORT": "streamable-http"})
    with pytest.raises(ConfigError, match="loopback"):
        load_config({**BASE, "MCP_TRANSPORT": "streamable-http", "MCP_HTTP_ALLOW_UNAUTHENTICATED": "true",
                     "MCP_HOST": "0.0.0.0"})
    config = load_config({**BASE, "MCP_TRANSPORT": "streamable-http", "MCP_HTTP_ALLOW_UNAUTHENTICATED": "true"})
    assert config.http_path == "/mcp" and config.oauth is None


def test_oauth_config():
    config = load_config({**BASE, **OAUTH, "MCP_TRANSPORT": "streamable-http", "MCP_HOST": "0.0.0.0"})
    assert config.oauth.allowed_subjects == {"sub-1", "sub-2"}
    assert config.http_path == "/odoo/mcp"
    with pytest.raises(ConfigError):
        load_config({**BASE, **OAUTH, "MCP_OAUTH_ALLOWED_SUBJECTS": " , "})
    with pytest.raises(ConfigError):
        load_config({**BASE, **OAUTH, "MCP_OAUTH_ISSUER": "http://idp.example.com"})


@pytest.mark.parametrize("name,value", [("MCP_TRANSPORT", "sse"), ("MCP_MAX_LIMIT", "lots"), ("MCP_PORT", "0")])
def test_invalid_values(name, value):
    with pytest.raises(ConfigError):
        load_config({**BASE, name: value})
