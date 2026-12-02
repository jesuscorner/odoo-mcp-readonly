"""The servers under comparison and how each one is started.

Every server runs in its own container (see Dockerfile) that shares the network
namespace of the throwaway Odoo container, so each one reaches Odoo at
http://127.0.0.1:8069 in the same way. Secrets reach the container through the
environment of the docker client, never through the command line.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent

ODOO_CONTAINER = "odoo-mcp-smoke-odoo-1"
URL = "http://127.0.0.1:8069"
DB = "mcpdemo"
LOGIN = "mcp-bot"


@dataclass(frozen=True)
class System:
    key: str
    name: str
    version: str
    source: str
    env: dict = field(default_factory=dict)   # plain settings
    secret_env: tuple = ()                     # names filled with the bot's API key
    args: tuple = ()
    note: str = ""
    image: str = ""                            # defaults to mcpcmp-<key>
    mounts: tuple = ()                         # (host path relative to this folder, container path)


def systems(odoo_major: int) -> list[System]:
    json2 = odoo_major >= 19
    return [
        System("readonly", "odoo-mcp-readonly", "0.2.0", "this repository, tag v0.2.0",
               {"ODOO_URL": URL, "ODOO_DB": DB, "ODOO_LOGIN": LOGIN}, ("ODOO_API_KEY",),
               note="built-in allowlist, ODOO_API=auto"),
        *([System("readonly-xmlrpc", "odoo-mcp-readonly, XML-RPC forced", "0.2.0", "this repository, tag v0.2.0",
                  {"ODOO_URL": URL, "ODOO_DB": DB, "ODOO_LOGIN": LOGIN, "ODOO_API": "xmlrpc"}, ("ODOO_API_KEY",),
                  image="mcpcmp-readonly", note="latency control: same server over XML-RPC")] if json2 else []),
        System("ivnvxd", "mcp-server-odoo (ivnvxd)", "0.9.0", "PyPI mcp-server-odoo==0.9.0",
               {"ODOO_URL": URL, "ODOO_DB": DB, "ODOO_USER": LOGIN, "ODOO_YOLO": "read"}, ("ODOO_API_KEY",),
               note="YOLO read mode: its standard mode needs an Odoo module, not installed here"),
        System("erpipe", "odoo-mcp (erpipe)", "1.3.0", "PyPI odoo-mcp==1.3.0",
               {"ODOO_URL": URL, "ODOO_DB": DB, "ODOO_USERNAME": LOGIN,
                **({"ODOO_TRANSPORT": "json2", "ODOO_JSON2_DATABASE_HEADER": "1"} if json2 else
                   {"ODOO_TRANSPORT": "xmlrpc"})},
               ("ODOO_PASSWORD", "ODOO_API_KEY"),
               note="defaults: ODOO_MCP_ENABLE_WRITES unset, which blocks approved writes but not approved chatter posts; JSON-2 on Odoo 19 as its README advises"),
        System("erpipe-acl", "odoo-mcp (erpipe) + field ACL", "1.3.0", "PyPI odoo-mcp==1.3.0",
               {"ODOO_URL": URL, "ODOO_DB": DB, "ODOO_USERNAME": LOGIN,
                "ODOO_MCP_FIELD_POLICY_FILE": "/policy/field-acl.json",
                **({"ODOO_TRANSPORT": "json2", "ODOO_JSON2_DATABASE_HEADER": "1"} if json2 else
                   {"ODOO_TRANSPORT": "xmlrpc"})},
               ("ODOO_PASSWORD", "ODOO_API_KEY"), image="mcpcmp-erpipe",
               mounts=(("erpipe-field-acl.json", "/policy/field-acl.json"),),
               note="its opt-in field ACL, configured to deny res.partner.ref"),
        System("pantalytics", "odoo-mcp-pro (pantalytics)", "4.4.1", "GitHub tag v4.4.1 (a7cbf84)",
               {"ODOO_URL": URL, "ODOO_DB": DB, "ODOO_USER": LOGIN}, ("ODOO_API_KEY",),
               note="self-hosted defaults"),
    ]


def docker_command(system: System) -> list[str]:
    command = ["docker", "run", "--rm", "-i", "--network", f"container:{ODOO_CONTAINER}",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
    for name in list(system.env) + list(system.secret_env):
        command += ["-e", name]  # value taken from the docker client's environment
    for host, container in system.mounts:
        command += ["-v", f"{HERE / host}:{container}:ro"]
    return command + [system.image or f"mcpcmp-{system.key}", *system.args]
