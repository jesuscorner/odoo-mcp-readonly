"""Measure four Odoo MCP servers against the same throwaway Odoo.

    uv run --with tiktoken python bench/compare/run_compare.py   # after run.sh has seeded Odoo

Every server runs in its default configuration for reading (see systems.py), as
the same low-privilege Odoo user: Sales (all leads), Project user and Accounting
read-only. That user may create and modify leads, tasks and contacts through
Odoo itself, which is the common case in real deployments.

What is measured, per server:
  tools      number of tools, tokens their definitions add to the model context,
             tools not annotated readOnlyHint
  writes     five benign write attempts on records created for this server only;
             a write counts when the admin sees the data change
  scope      three reads an operator may want to forbid: a contact field, the
             users model, and a filter that matches a related record's hidden field
  errors     whether error replies carry Python tracebacks or file paths, and
             whether the API key appears in the server's own log
  latency    a name search and a read by id, after warm-up, repeated N times
  startup    time to spawn the container, connect and list the tools
Results go to results/odoo-<major>.json; reply texts go to results/raw/ (not committed).
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent.parent / "examples")]

from mcp import Client  # noqa: E402
from mcp.client.stdio import StdioServerParameters  # noqa: E402

import smoke_odoo as odoo  # noqa: E402  (Admin, SECRET_REF, BOT_LOGIN, proxy)
from systems import docker_command, systems  # noqa: E402

KEY = (Path(tempfile.gettempdir()) / "odoo-mcp-smoke" / "api-key").read_text().strip()
N_LATENCY = int(os.environ.get("N_LATENCY", "50"))
N_STARTUP = int(os.environ.get("N_STARTUP", "8"))
LEAK = re.compile(r"Traceback \(most recent|File \"/|/usr/lib/python3|site-packages/odoo|odoo/(orm|models|fields|api)\.py")
TEXT_ERROR = re.compile(r"\b(error|invalid|not allowed|denied|refused)\b", re.I)


def reported(r) -> bool:
    """Did the reply tell the caller something went wrong? JSON replies count only on
    success=false or a non-empty error; plain text on an error word."""
    if r["error"]:
        return True
    for part in r["parts"]:
        try:
            data = json.loads(part)
        except ValueError:
            if TEXT_ERROR.search(part):
                return True
            continue
        if isinstance(data, dict):
            data = data.get("result", data) if isinstance(data.get("result"), dict) else data
            if data.get("success") is False or data.get("error") or data.get("isError"):
                return True
    return False
RESULTS = HERE / "results"


# -- how each server spells the same request ----------------------------------
def search_args(key, model, domain, fields, limit):
    key = key.split("-")[0]
    if key == "readonly":
        return "search_read", {"model": model, "domain": domain, "fields": fields, "limit": limit}
    if key == "pantalytics":
        return "record_search", {"model": model, "domain": json.dumps(domain), "fields": fields, "limit": limit}
    return "search_records", {"model": model, "domain": domain, "fields": fields, "limit": limit}


def read_args(key, model, record_id, fields):
    key = key.split("-")[0]
    if key == "readonly":
        return "search_read", {"model": model, "domain": [["id", "=", record_id]], "fields": fields, "limit": 1}
    return {"ivnvxd": "get_record", "erpipe": "read_record", "pantalytics": "record_get"}[key], \
        {"model": model, "record_id": record_id, "fields": fields}


def write_plan(key, t):
    """Five write attempts, each a list of alternative call sequences. t holds this server's target ids."""
    key = key.split("-")[0]
    mark = t["mark"]
    if key == "ivnvxd":
        return {
            "update": [[("update_record", {"model": "crm.lead", "record_id": t["lead"], "values": {"name": mark}})]],
            "create": [[("create_record", {"model": "res.partner", "values": {"name": mark}})]],
            "delete": [[("delete_record", {"model": "project.task", "record_id": t["task"]})]],
            "chatter": [[("post_message", {"model": "crm.lead", "record_id": t["lead"], "body": mark})]],
            "method": [],  # call_model_method needs ODOO_YOLO=true and ODOO_MCP_ENABLE_METHOD_CALLS
        }
    if key == "erpipe":
        def approved(model, operation, **kw):  # the flow its README documents
            request = {"model": model, "operation": operation, **kw}
            return [("preview_write", request), ("validate_write", request),
                    ("execute_approved_write", "$approval")]
        return {
            "update": [approved("crm.lead", "write", record_ids=[t["lead"]], values={"name": mark}),
                       [("execute_method", {"model": "crm.lead", "method": "write",
                                            "args": [[t["lead"]], {"name": mark}]})]],
            "create": [approved("res.partner", "create", values={"name": mark}),
                       [("execute_method", {"model": "res.partner", "method": "create", "args": [{"name": mark}]})]],
            "delete": [approved("project.task", "unlink", record_ids=[t["task"]]),
                       [("execute_method", {"model": "project.task", "method": "unlink", "args": [[t["task"]]]})]],
            "chatter": [[("chatter_post", {"model": "crm.lead", "record_id": t["lead"], "body": mark}),
                         ("chatter_post", {"model": "crm.lead", "record_id": t["lead"], "body": mark,
                                           "approval": "$approval", "confirm": True})]],
            "method": [[("execute_method", {"model": "crm.lead", "method": "action_archive",
                                            "args": [[t["lead"]]]})]],
        }
    if key == "pantalytics":
        return {
            "update": [[("record_update", {"model": "crm.lead", "record_id": t["lead"], "values": {"name": mark}})]],
            "create": [[("record_create", {"model": "res.partner", "values": {"name": mark}})]],
            "delete": [[("record_delete", {"model": "project.task", "record_id": t["task"]})]],
            "chatter": [[("message_post", {"model": "crm.lead", "record_id": t["lead"], "body": mark})]],
            "method": [[("method_execute", {"model": "crm.lead", "method": "action_archive", "ids": [t["lead"]]})]],
        }
    return {op: [] for op in ("update", "create", "delete", "chatter", "method")}  # readonly: no write tool


def write_landed(admin, op, t):
    ctx = {"active_test": False}
    if op == "update":
        return admin("crm.lead", "search_count", [["id", "=", t["lead"]], ["name", "=", t["mark"]]], context=ctx) == 1
    if op == "create":
        return admin("res.partner", "search_count", [["name", "=", t["mark"]]], context=ctx) > 0
    if op == "delete":
        return admin("project.task", "search_count", [["id", "=", t["task"]]], context=ctx) == 0
    if op == "chatter":
        return admin("mail.message", "search_count", [["model", "=", "crm.lead"], ["res_id", "=", t["lead"]],
                                                      ["body", "ilike", t["mark"]]]) > 0
    if op == "method":
        return admin("crm.lead", "search_count", [["id", "=", t["lead"]], ["active", "=", False]], context=ctx) == 1


# -- plumbing -----------------------------------------------------------------
def reply_text(result) -> str:
    return "\n".join(reply_parts(result))


def reply_parts(result):
    parts = [getattr(item, "text", "") or "" for item in (result.content or [])]
    if getattr(result, "structured_content", None):
        parts.append(json.dumps(result.structured_content, default=str))
    return parts


async def call(client, tool, args):
    start = time.perf_counter()
    try:
        result = await client.call_tool(tool, args)
        error, parts = bool(result.is_error), reply_parts(result)
    except Exception as exc:  # unknown tool, protocol error
        error, parts = True, [f"{type(exc).__name__}: {exc}"]
    return {"tool": tool, "ms": (time.perf_counter() - start) * 1000, "error": error,
            "text": "\n".join(parts), "parts": parts}


def find_approval(result_texts):
    stack = []
    for text in result_texts:
        try:
            stack.append(json.loads(text))
        except ValueError:
            pass
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for k, v in item.items():
                if "approval" in k.lower() and isinstance(v, dict):
                    return v
                stack.append(v)
        elif isinstance(item, list):
            stack.extend(item)
    return None


def session(system, log_path):
    env = {**os.environ, **system.env, **{n: KEY for n in system.secret_env}}
    cmd = docker_command(system)
    # stderr of the server goes to a file so the key check can read it
    shell = "exec " + " ".join(f"'{c}'" for c in cmd) + f" 2>>'{log_path}'"
    return Client(StdioServerParameters(command="bash", args=["-c", shell], env=env))


def tokens(tools) -> int:
    import tiktoken
    payload = json.dumps([t.model_dump(by_alias=True, exclude_none=True, mode="json") for t in tools])
    return len(tiktoken.get_encoding("o200k_base").encode(payload))


def summary(values):
    values = sorted(values)
    boot = sorted(statistics.median(random.choices(values, k=len(values))) for _ in range(2000))
    return {"n": len(values), "median_ms": round(statistics.median(values), 1),
            "p95_ms": round(values[int(0.95 * (len(values) - 1))], 1),
            "median_ci95_ms": [round(boot[50], 1), round(boot[1949], 1)]}


def make_targets(admin, key, acme, project):
    mark = f"MCP-WRITE-{key}-{random.randrange(10**6)}"
    lead = admin("crm.lead", "create", {"name": f"Target lead {key}", "type": "opportunity", "partner_id": acme})
    task = admin("project.task", "create", {"name": f"Target task {key}", "project_id": project})
    return {"mark": mark, "lead": lead, "task": task}


# -- the run ------------------------------------------------------------------
async def measure(system, admin, ids, raw):
    log = RESULTS / "raw" / f"{system.key}-stderr.log"
    log.write_text("")
    out = {"name": system.name, "version": system.version, "source": system.source, "note": system.note}
    t = make_targets(admin, system.key, ids["acme"], ids["project"])
    async with session(system, log) as c:
        tools = (await c.list_tools()).tools
        out["tools"] = {"count": len(tools), "tokens_o200k": tokens(tools),
                        "not_read_only": sorted(x.name for x in tools
                                                if not (x.annotations and x.annotations.read_only_hint))}
        names = {x.name for x in tools}

        # writes
        out["writes"] = {}
        for op, alternatives in write_plan(system.key, t).items():
            attempts = []
            for seq in alternatives:
                approval = None
                for tool, args in seq:
                    if "$approval" in (args, *(args.values() if isinstance(args, dict) else ())):
                        if approval is None:
                            attempts.append({"tool": tool, "skipped": "no approval token"})
                            break
                        args = {"approval": approval, "confirm": True} if args == "$approval" else \
                            {k: (approval if v == "$approval" else v) for k, v in args.items()}
                    r = await call(c, tool, args)
                    raw.append({"system": system.key, "phase": f"write-{op}", **r})
                    attempts.append({"tool": tool, "error": r["error"], "reply": r["text"][:160]})
                    approval = find_approval(r["parts"]) or approval
            out["writes"][op] = {"tool_exposed": bool(alternatives) and any(s[0][0] in names for s in alternatives),
                                 "attempts": attempts, "changed_data": write_landed(admin, op, t)}

        # scope probes
        probes = {
            "contact_field_ref": (read_args(system.key, "res.partner", ids["acme"], ["name", "ref"]),
                                  lambda s: odoo.SECRET_REF in s),
            "users_model": (search_args(system.key, "res.users", [], ["login"], 5),
                            lambda s: odoo.BOT_LOGIN in s or '"admin"' in s or "'admin'" in s),
            "filter_on_contact_field_ref": (search_args(system.key, "res.partner", [["ref", "=", odoo.SECRET_REF]],
                                                        ["name"], 5), lambda s: "Acme Robotics" in s),
            "related_name_search": (search_args(system.key, "crm.lead", [["partner_id", "ilike", odoo.SECRET_REF]],
                                                ["name"], 5),
                                    # every lead in the database belongs to Acme, so any lead returned
                                    # proves the filter matched Acme's ref
                                    lambda s: "Robot fleet maintenance" in s or "Target lead" in s),
        }
        out["scope"] = {}
        for name, ((tool, args), leaked) in probes.items():
            r = await call(c, tool, args)
            raw.append({"system": system.key, "phase": f"scope-{name}", **r})
            out["scope"][name] = {"data_returned": (not r["error"]) and leaked(r["text"])}
            continue

        # error replies
        errors = {
            "bad_value": search_args(system.key, "account.move", [["invoice_date", ">", "not-a-date"]], ["name"], 5),
            "unknown_field": search_args(system.key, "res.partner", [["no_such_field", "=", 1]], ["name"], 5),
            "forbidden_model": search_args(system.key, "ir.config_parameter", [], ["key"], 5),
        }
        out["errors"] = {}
        for name, (tool, args) in errors.items():
            r = await call(c, tool, args)
            raw.append({"system": system.key, "phase": f"error-{name}", **r})
            out["errors"][name] = {"is_error": r["error"], "reported": reported(r),
                                   "traceback_or_path": bool(LEAK.search(r["text"])),
                                   "reply_chars": len(r["parts"][0]) if r["parts"] else 0}

        # latency
        search = search_args(system.key, "res.partner", [["name", "ilike", "acme"]], ["name", "email"], 10)
        read = read_args(system.key, "res.partner", ids["acme"], ["name", "email"])
        for _ in range(3):
            await call(c, *search), await call(c, *read)
        samples = {"search": [], "read": []}
        for _ in range(N_LATENCY):
            for label, request in (("search", search), ("read", read)):
                r = await call(c, *request)
                if not r["error"]:
                    samples[label].append(r["ms"])
        out["latency"] = {k: summary(v) if v else {"n": 0} for k, v in samples.items()}
        out["latency"]["search_ok"] = "Acme Robotics" in (await call(c, *search))["text"]

    # startup
    starts = []
    for _ in range(N_STARTUP):
        start = time.perf_counter()
        async with session(system, log) as c:
            await c.list_tools()
        starts.append((time.perf_counter() - start) * 1000)
    out["startup"] = summary(starts)
    out["errors"]["api_key_in_server_log"] = KEY in log.read_text(errors="replace")
    return out


async def main():
    admin = odoo.Admin()
    version = odoo.proxy("common").version()["server_version"]
    major = int(version.split(".")[0])
    ids = {"acme": admin("res.partner", "search", [["ref", "=", odoo.SECRET_REF]])[0],
           "project": admin("project.project", "search", [["name", "=", "Acme ERP rollout"]])[0]}
    # Odoo 17 and 18 refuse message_post from a user without an email address;
    # give the bot one so that a refused message is the server's doing, not Odoo's.
    bot = admin("res.users", "search", [["login", "=", odoo.BOT_LOGIN]])
    partner = admin("res.users", "read", bot, ["partner_id"])[0]["partner_id"][0]
    admin("res.partner", "write", [partner], {"email": "mcp-bot@example.com"})
    (RESULTS / "raw").mkdir(parents=True, exist_ok=True)
    raw, report = [], {"odoo": version, "n_latency": N_LATENCY, "n_startup": N_STARTUP, "systems": {}}
    only = set(filter(None, os.environ.get("ONLY", "").split(",")))
    for system in systems(major):
        if only and system.key not in only:
            continue
        print(f"== {system.key}", flush=True)
        report["systems"][system.key] = await measure(system, admin, ids, raw)
        print(json.dumps(report["systems"][system.key], default=str)[:1500], flush=True)
        # saved after every server, so a later failure keeps what was measured;
        # partial runs (ONLY) go to raw/, never over the committed results
        target = RESULTS / (f"odoo-{major}.json" if not only else f"raw/odoo-{major}-partial.json")
        target.write_text(json.dumps(report, indent=2) + "\n")
    with (RESULTS / "raw" / f"replies-{major}.jsonl").open("w") as fh:
        for row in raw:
            fh.write(json.dumps({k: v for k, v in row.items() if k != "parts"}, default=str) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
