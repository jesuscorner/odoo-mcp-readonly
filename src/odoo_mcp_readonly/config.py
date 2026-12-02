"""Configuration from environment variables. See ``.env.example``."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from .rpc import API_MODES, _is_loopback

TRANSPORTS = ("stdio", "streamable-http")
TRUE = frozenset({"1", "true", "yes", "on"})


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class OAuthConfig:
    issuer: str
    jwks_uri: str
    audience: str
    resource_url: str
    allowed_subjects: frozenset[str]
    required_scope: str = "odoo.read"
    allowed_origins: tuple[str, ...] = ()


@dataclass(frozen=True)
class Config:
    odoo_url: str
    odoo_db: str
    odoo_login: str
    odoo_api_key: str = field(repr=False)
    odoo_expected_uid: int | None = None
    odoo_company_id: int | None = None
    odoo_lang: str | None = None
    odoo_tz: str | None = None
    odoo_timeout: float = 20
    odoo_api: str = "auto"
    allowlist_file: str | None = None
    default_limit: int = 20
    max_limit: int = 100
    max_offset: int = 10_000
    transport: str = "stdio"
    host: str = "127.0.0.1"
    port: int = 8000
    http_path: str = "/mcp"
    oauth: OAuthConfig | None = None
    allow_unauthenticated_http: bool = False


def _get(env: Mapping[str, str], name: str, default: str | None = None) -> str | None:
    value = env.get(name, "")
    value = value.strip() if isinstance(value, str) else ""
    return value or default


def _required(env, name) -> str:
    value = _get(env, name)
    if not value:
        raise ConfigError(f"Missing required configuration: {name}")
    return value


def _int(env, name, default=None, minimum=1) -> int | None:
    raw = _get(env, name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    return value


def read_secret_file(path_text: str) -> str:
    path = Path(path_text)
    if path.is_symlink():
        raise ConfigError("ODOO_API_KEY_FILE must not be a symlink")
    if not path.is_file():
        raise ConfigError("ODOO_API_KEY_FILE does not exist")
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise ConfigError("ODOO_API_KEY_FILE must be readable by its owner only (chmod 600)")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise ConfigError("ODOO_API_KEY_FILE is empty")
    return value


def _api_key(env) -> str:
    inline, file_path = _get(env, "ODOO_API_KEY"), _get(env, "ODOO_API_KEY_FILE")
    if bool(inline) == bool(file_path):
        raise ConfigError("Set exactly one of ODOO_API_KEY or ODOO_API_KEY_FILE")
    return inline or read_secret_file(file_path)


def _oauth(env) -> OAuthConfig | None:
    issuer = _get(env, "MCP_OAUTH_ISSUER")
    if not issuer:
        return None
    resource = _required(env, "MCP_OAUTH_RESOURCE_URL")
    jwks_uri = _required(env, "MCP_OAUTH_JWKS_URI")
    for name, value in (("MCP_OAUTH_ISSUER", issuer), ("MCP_OAUTH_RESOURCE_URL", resource),
                        ("MCP_OAUTH_JWKS_URI", jwks_uri)):
        if not value.startswith("https://"):
            raise ConfigError(f"{name} must use HTTPS")
    subjects = frozenset(s.strip() for s in _required(env, "MCP_OAUTH_ALLOWED_SUBJECTS").split(",") if s.strip())
    if not subjects:
        raise ConfigError("MCP_OAUTH_ALLOWED_SUBJECTS needs at least one subject")
    origins = tuple(o.strip() for o in (_get(env, "MCP_ALLOWED_ORIGINS") or "").split(",") if o.strip())
    return OAuthConfig(
        issuer=issuer,
        jwks_uri=jwks_uri,
        audience=_required(env, "MCP_OAUTH_AUDIENCE"),
        resource_url=resource,
        allowed_subjects=subjects,
        required_scope=_get(env, "MCP_OAUTH_REQUIRED_SCOPE", "odoo.read"),
        allowed_origins=origins,
    )


def load_config(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    transport = _get(env, "MCP_TRANSPORT", "stdio")
    if transport not in TRANSPORTS:
        raise ConfigError(f"MCP_TRANSPORT must be one of {', '.join(TRANSPORTS)}")
    if transport == "stdio" and _get(env, "MCP_OAUTH_ISSUER"):
        # stdio carries no bearer token, so every tool would answer not_allowed.
        raise ConfigError(
            "MCP_OAUTH_* applies only to MCP_TRANSPORT=streamable-http; stdio has no bearer token. "
            "Unset MCP_OAUTH_ISSUER for stdio, or set MCP_TRANSPORT=streamable-http"
        )
    oauth = _oauth(env)
    host = _get(env, "MCP_HOST", "127.0.0.1")
    allow_no_auth = (_get(env, "MCP_HTTP_ALLOW_UNAUTHENTICATED", "") or "").lower() in TRUE
    if transport == "streamable-http" and oauth is None:
        if not allow_no_auth:
            raise ConfigError("streamable-http requires OAuth (MCP_OAUTH_*) or MCP_HTTP_ALLOW_UNAUTHENTICATED=true")
        if not _is_loopback(host):
            raise ConfigError("Unauthenticated HTTP may only bind to a loopback address")
    http_path = _get(env, "MCP_HTTP_PATH", "/mcp")
    if oauth is not None:
        http_path = urlsplit(oauth.resource_url).path.rstrip("/") or "/mcp"
    if not http_path.startswith("/"):
        raise ConfigError("MCP_HTTP_PATH must start with '/'")
    timeout = _int(env, "ODOO_TIMEOUT_SECONDS", 20)
    odoo_api = _get(env, "ODOO_API", "auto")
    if odoo_api not in API_MODES:
        raise ConfigError(f"ODOO_API must be one of {', '.join(API_MODES)}")
    return Config(
        odoo_url=_required(env, "ODOO_URL"),
        odoo_db=_required(env, "ODOO_DB"),
        odoo_login=_required(env, "ODOO_LOGIN"),
        odoo_api_key=_api_key(env),
        odoo_expected_uid=_int(env, "ODOO_EXPECTED_UID"),
        odoo_company_id=_int(env, "ODOO_COMPANY_ID"),
        odoo_lang=_get(env, "ODOO_LANG"),
        odoo_tz=_get(env, "ODOO_TZ"),
        odoo_timeout=float(timeout),
        odoo_api=odoo_api,
        allowlist_file=_get(env, "ODOO_ALLOWLIST_FILE"),
        default_limit=_int(env, "MCP_DEFAULT_LIMIT", 20),
        max_limit=_int(env, "MCP_MAX_LIMIT", 100),
        max_offset=_int(env, "MCP_MAX_OFFSET", 10_000, minimum=0),
        transport=transport,
        host=host,
        port=_int(env, "MCP_PORT", 8000),
        http_path=http_path,
        oauth=oauth,
        allow_unauthenticated_http=allow_no_auth,
    )
