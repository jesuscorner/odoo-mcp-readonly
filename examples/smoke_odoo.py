"""End-to-end smoke test against a throwaway Odoo (see docker-compose.yml).

Not part of the package and not collected by pytest. It talks to Odoo's own
XML-RPC API as the admin user to seed data, then launches odoo-mcp-readonly over
stdio as a dedicated low-privilege user and drives it with the MCP client.

    docker compose -p odoo-mcp-smoke -f examples/docker-compose.yml up -d   # ODOO_IMAGE=odoo:19.0 for another version
    uv run python examples/smoke_odoo.py seed     # create DB, modules, data, bot user
    uv run python examples/smoke_odoo.py smoke    # run the MCP checks
    docker compose -p odoo-mcp-smoke -f examples/docker-compose.yml down -v

Only for a disposable local Odoo: it creates a database and users with fixed
throwaway passwords.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xmlrpc.client
from pathlib import Path

URL = os.environ.get("SMOKE_ODOO_URL", "http://127.0.0.1:8069")
DB = os.environ.get("SMOKE_ODOO_DB", "mcpdemo")
MASTER = os.environ.get("SMOKE_ODOO_MASTER_PASSWORD", "admin")
API = os.environ.get("SMOKE_ODOO_API", "auto")  # auto, json2 or xmlrpc: passed to the server as ODOO_API
ADMIN_PASSWORD = "smoke-admin"
BOT_LOGIN = "mcp-bot"
BOT_PASSWORD = "smoke-bot-password"
CONTAINER = os.environ.get("SMOKE_ODOO_CONTAINER", "odoo-mcp-smoke-odoo-1")
DB_ARGS = ["--db_host", "db", "--db_user", "odoo", "--db_password", os.environ.get("DEMO_DB_PASSWORD", "change-me")]
STATE = Path(tempfile.gettempdir()) / "odoo-mcp-smoke"
SECRET_REF = "SECRET-REF-4711"  # res.partner.ref is NOT in the allowlist
ALLOWLIST = Path(__file__).with_name("allowlist.json")


def proxy(endpoint: str) -> xmlrpc.client.ServerProxy:
    return xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/{endpoint}", allow_none=True)


class Admin:
    def __init__(self) -> None:
        self.uid = proxy("common").authenticate(DB, "admin", ADMIN_PASSWORD, {})
        assert self.uid, "admin login failed"
        self.obj = proxy("object")

    def __call__(self, model, method, *args, **kwargs):
        return self.obj.execute_kw(DB, self.uid, ADMIN_PASSWORD, model, method, list(args), kwargs)

    def xmlid(self, module: str, name: str) -> int:
        rows = self("ir.model.data", "search_read", [["module", "=", module], ["name", "=", name]],
                    fields=["res_id"])
        assert rows, f"{module}.{name} not found"
        return rows[0]["res_id"]


# -- seeding ------------------------------------------------------------------
def seed() -> None:
    if DB not in proxy("db").list():
        print(f"creating database {DB} (no demo data)...")
        proxy("db").create_database(MASTER, DB, False, "en_US", ADMIN_PASSWORD, "admin", "US")
    admin = Admin()
    todo = admin("ir.module.module", "search",
                 [["name", "in", ["crm", "project", "account"]], ["state", "!=", "installed"]])
    if todo:
        print("installing crm, project, account (takes a few minutes)...")
        admin("ir.module.module", "button_immediate_install", todo)
        admin = Admin()

    if not admin("res.partner", "search", [["ref", "=", SECRET_REF]]):
        acme = admin("res.partner", "create", {
            "name": "Acme Robotics", "is_company": True, "email": "hello@acme.example",
            "city": "Valencia", "vat": "ESB12345678", "ref": SECRET_REF})
        admin("res.partner", "create", {"name": "Ada Lovelace", "parent_id": acme,
                                        "email": "ada@acme.example", "phone": "+34 600 000 000"})
        globex = admin("res.partner", "create", {"name": "Globex Corporation", "is_company": True,
                                                 "email": "info@globex.example", "city": "Murcia"})
        admin("crm.lead", "create", {"name": "Robot fleet maintenance", "type": "opportunity",
                                     "partner_id": acme, "expected_revenue": 12000, "probability": 40})
        admin("crm.lead", "create", {"name": "Website enquiry from Globex", "type": "lead",
                                     "partner_id": globex, "contact_name": "Hank Scorpio",
                                     "email_from": "hank@globex.example"})
        project = admin("project.project", "create", {"name": "Acme ERP rollout", "partner_id": acme})
        for name in ("Kick-off workshop", "Data migration"):
            admin("project.task", "create", {"name": name, "project_id": project})
        product = admin("product.product", "create", {"name": "Consulting hour", "default_code": "CONS-H",
                                                      "type": "service", "list_price": 40})
        move = admin("account.move", "create", {
            "move_type": "out_invoice", "partner_id": acme,
            "invoice_line_ids": [(0, 0, {"product_id": product, "quantity": 10, "price_unit": 40})]})
        admin("account.move", "action_post", [move])

    groups = [admin.xmlid(m, n) for m, n in (
        ("base", "group_user"),
        ("sales_team", "group_sale_salesman_all_leads"),
        ("project", "group_project_user"),
        ("account", "group_account_readonly"),
    )]
    bot = admin("res.users", "search", [["login", "=", BOT_LOGIN]])
    if not bot:
        # The groups field of res.users was renamed in Odoo 19.
        user_fields = admin("res.users", "fields_get", [], attributes=["type"])
        groups_field = "group_ids" if "group_ids" in user_fields else "groups_id"
        admin("res.users", "create", {"name": "MCP read-only bot", "login": BOT_LOGIN,
                                      "password": BOT_PASSWORD, groups_field: [(6, 0, groups)]})
    print("seeded:", {m: admin(m, "search_count", []) for m in
                      ("res.partner", "crm.lead", "project.project", "project.task", "account.move")})
    create_api_key()
    check_allowlist_types(admin)


def create_api_key() -> None:
    """Odoo only issues API keys from a session with a fresh identity check, so use odoo shell."""
    code = (
        "import datetime, inspect\n"
        f"user = env['res.users'].search([('login', '=', '{BOT_LOGIN}')])\n"
        "keys = env['res.users.apikeys'].with_user(user)\n"
        "args = [None, 'odoo-mcp-readonly smoke']\n"
        "if len(inspect.signature(keys._generate).parameters) > 2:  # Odoo 18 added an expiry date\n"
        "    args.append(datetime.datetime.now() + datetime.timedelta(days=1))\n"
        "key = keys._generate(*args)\n"
        "env.cr.commit()\n"
        "print('APIKEY=' + key)\n"
    )
    done = subprocess.run(["docker", "exec", "-i", CONTAINER, "odoo", "shell", "-d", DB, *DB_ARGS, "--no-http"],
                          input=code, capture_output=True, text=True)
    if done.returncode != 0 or "APIKEY=" not in done.stdout:
        sys.exit("could not create the API key with odoo shell:\n" + done.stderr[-2000:])
    out = done.stdout
    key = next(line.split("=", 1)[1] for line in out.splitlines() if line.startswith("APIKEY="))
    STATE.mkdir(mode=0o700, exist_ok=True)
    path = STATE / "api-key"
    path.write_text(key + "\n")
    path.chmod(0o600)
    print(f"API key for {BOT_LOGIN} written to {path} (chmod 600)")


def check_allowlist_types(admin: Admin) -> None:
    """Compare examples/allowlist.json with this Odoo's real field names and types."""
    allowlist = json.loads(ALLOWLIST.read_text(encoding="utf-8"))
    problems = []
    for model, fields in allowlist.items():
        real = admin(model, "fields_get", [], attributes=["type"])
        for name, kind in fields.items():
            if name not in real:
                problems.append(f"{model}.{name}: missing")
            elif real[name]["type"] != kind:
                problems.append(f"{model}.{name}: declared {kind}, Odoo says {real[name]['type']}")
    version = proxy("common").version()["server_version"]
    print(f"allowlist vs Odoo {version} fields_get:", "OK" if not problems else problems)
    if problems:
        sys.exit(1)


# -- smoke --------------------------------------------------------------------
def check(label: str, condition: bool, detail: object = "") -> None:
    print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail != "" else ""))
    if not condition:
        check.failed = True  # type: ignore[attr-defined]


def snapshot(admin: Admin) -> dict:
    models = ("res.partner", "crm.lead", "project.project", "project.task", "account.move")
    out = {}
    for model in models:
        rows = admin(model, "search_read", [], fields=["write_date"], order="write_date desc", limit=1,
                     context={"active_test": False})
        out[model] = (admin(model, "search_count", [], context={"active_test": False}),
                      rows[0]["write_date"] if rows else None)
    return out


async def smoke() -> None:
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    from odoo_mcp_readonly.errors import ReadOnlyViolation
    from odoo_mcp_readonly.rpc import OdooError, OdooReadClient

    admin = Admin()
    before = snapshot(admin)
    key_file = STATE / "api-key"
    env = {"ODOO_URL": URL, "ODOO_DB": DB, "ODOO_LOGIN": BOT_LOGIN, "ODOO_API_KEY_FILE": str(key_file),
           "ODOO_ALLOWLIST_FILE": str(ALLOWLIST), "MCP_TRANSPORT": "stdio", "ODOO_API": API}
    command = shutil.which("odoo-mcp-readonly")
    assert command, "run with `uv run` so the odoo-mcp-readonly script is on PATH"
    check.failed = False  # type: ignore[attr-defined]

    async with Client(StdioServerParameters(command=command, env=env)) as client:
        def payload(result):
            return json.loads(result.content[0].text)

        tools = (await client.list_tools()).tools
        check("12 tools, all readOnlyHint and not destructive",
              len(tools) == 12 and all(t.annotations.read_only_hint and not t.annotations.destructive_hint
                                       for t in tools), sorted(t.name for t in tools))

        models = payload(await client.call_tool("list_allowed_models", {}))
        check("list_allowed_models reports relational fields",
              "partner_id" in models["relational_fields"]["crm.lead"], len(models["models"]))

        partners = payload(await client.call_tool("search_partners", {"query": "acme"}))
        names = sorted(r["name"] for r in partners["records"])
        check("search_partners finds Acme company and contact", "Acme Robotics" in names, names)
        acme = next(r for r in partners["records"] if r["name"] == "Acme Robotics")
        check("search_partners does not return non-allowlisted ref", "ref" not in acme)

        detail = payload(await client.call_tool("get_partner", {"partner_id": acme["id"]}))["partner"]
        check("get_partner reads email and city", (detail["email"], detail["city"]) ==
              ("hello@acme.example", "Valencia"), {k: detail[k] for k in ("id", "name", "email", "city")})

        leads = payload(await client.call_tool("search_leads", {"lead_type": "opportunity"}))
        check("search_leads returns the opportunity",
              [r["name"] for r in leads["records"]] == ["Robot fleet maintenance"],
              [(r["name"], r["partner_id"]) for r in leads["records"]])
        lead = payload(await client.call_tool("get_lead", {"lead_id": leads["records"][0]["id"]}))["lead"]
        check("get_lead", lead["expected_revenue"] == 12000, (lead["name"], lead["probability"]))

        projects = payload(await client.call_tool("search_projects", {"query": "ERP"}))
        project = payload(await client.call_tool("get_project", {"project_id": projects["records"][0]["id"]}))
        check("get_project returns its two tasks", len(project["tasks"]["records"]) == 2,
              sorted(t["name"] for t in project["tasks"]["records"]))

        products = payload(await client.call_tool("search_products", {"query": "CONS"}))
        check("search_products by internal reference",
              [p["default_code"] for p in products["records"]] == ["CONS-H"])

        invoices = payload(await client.call_tool("search_invoices", {"state": "posted"}))
        check("search_invoices finds the posted invoice", len(invoices["records"]) == 1,
              [(i["name"], i["amount_total"], i["payment_state"]) for i in invoices["records"]])
        invoice = payload(await client.call_tool("get_invoice", {"invoice_id": invoices["records"][0]["id"]}))
        check("get_invoice returns the product line", [ln["quantity"] for ln in invoice["lines"]["records"]] == [10])

        page = payload(await client.call_tool("search_read", {
            "model": "crm.lead", "domain": [["partner_id", "=", acme["id"]]], "fields": ["name", "partner_id"]}))
        check("search_read with relational id filter", len(page["records"]) == 1, page["records"])

        for model in models["models"]:
            result = await client.call_tool("search_read", {"model": model, "limit": 1})
            check(f"search_read {model} with every allowlisted field", not result.is_error,
                  "" if not result.is_error else result.content[0].text)

        async def error_text(name, args):
            result = await client.call_tool(name, args)
            return result.content[0].text if result.is_error else None

        oracle = await error_text("search_read", {"model": "crm.lead",
                                                  "domain": [["partner_id", "ilike", SECRET_REF]]})
        check("relational ilike oracle refused", oracle is not None and "[invalid_argument]" in oracle, oracle)
        direct = admin("crm.lead", "search_count", [["partner_id", "ilike", SECRET_REF]])
        check("(the same domain sent straight to Odoo does leak: matches by partner ref)", direct == 1, direct)
        text = await error_text("search_read", {"model": "res.partner", "domain": [["ref", "=", SECRET_REF]]})
        check("filter on non-allowlisted field refused", text and "[not_allowed]" in text, text)
        text = await error_text("search_read", {"model": "res.users", "fields": ["login"]})
        check("non-allowlisted model refused", text and "[not_allowed]" in text, text)
        text = await error_text("get_partner", {"partner_id": 2**40})
        check("oversized id is invalid_argument", text and "[invalid_argument]" in text, text)
        text = await error_text("search_read", {"model": "res.partner", "domain": [["name", ["ilike"], "x"]]})
        check("list operator is invalid_argument", text and "[invalid_argument]" in text, text)
        text = await error_text("get_partner", {"partner_id": 999999})
        check("missing record is not_found", text and "[not_found]" in text, text)
        for name in ("create", "write", "unlink", "execute_kw"):
            result = await client.call_tool(name, {"model": "res.partner", "values": {"name": "x"}})
            check(f"no '{name}' tool", result.is_error, result.content[0].text[:80])

    # Which API the client picks on this Odoo, and that both transports return the same rows.
    key = key_file.read_text().strip()
    major = int(proxy("common").version()["server_version"].split(".")[0])
    has_json2 = major >= 19
    rows = {}
    for mode in ("auto", "json2", "xmlrpc"):
        probe = OdooReadClient(URL, DB, BOT_LOGIN, key, api=mode)
        try:
            rows[mode] = probe.search_read("crm.lead", [["partner_id", "=", acme["id"]]],
                                           ["name", "partner_id", "expected_revenue"], 5, 0, "id asc")
            expected = "xmlrpc" if mode == "xmlrpc" or not has_json2 else "json2"
            check(f"api={mode} uses {expected}", probe.transport == expected, probe.transport)
        except OdooError as error:
            check("api=json2 is refused cleanly where Odoo has no JSON-2 route",
                  mode == "json2" and not has_json2 and "JSON-2" in error.message, error.message)
    check("every transport returns the same records",
          "auto" in rows and all(r == rows["auto"] for r in rows.values()), sorted(rows))
    wrong = OdooReadClient(URL, DB, "someone-else", key, api=API)
    try:
        wrong.search_read("res.partner", [], ["name"], 1)
        check("a key that belongs to another login is refused", False)
    except OdooError as error:
        check("a key that belongs to another login is refused",
              wrong.uid is None and error.message == "Unexpected Odoo identity", error.message)

    # The client library itself refuses writes before any network I/O, against the real server.
    rpc = OdooReadClient(URL, DB, BOT_LOGIN, key, api=API)
    try:
        rpc._execute_kw("res.partner", "write", [[acme["id"]], {"name": "pwned"}])
        check("client refuses write", False)
    except ReadOnlyViolation as error:
        check("client refuses write before network", rpc.uid is None, error)

    after = snapshot(admin)
    check("Odoo data unchanged (counts and last write_date per model)", before == after, after)
    if check.failed:  # type: ignore[attr-defined]
        sys.exit(1)
    print("smoke OK against Odoo", proxy("common").version()["server_version"], f"(ODOO_API={API})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["seed", "smoke"])
    step = parser.parse_args().step
    if step == "seed":
        seed()
    else:
        asyncio.run(smoke())


if __name__ == "__main__":
    main()
