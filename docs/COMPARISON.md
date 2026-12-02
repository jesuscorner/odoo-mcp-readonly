# How odoo-mcp-readonly compares

A measured comparison with the three most-starred Odoo MCP servers whose code is public,
on Odoo 17, 18 and 19, run on 2 December 2026. The author of this repository
wrote odoo-mcp-readonly; every number below comes from
[`bench/compare/`](../bench/compare), which anyone can rerun.

The other servers do more than this one: they write, aggregate, diagnose
upgrades and serve several databases. This comparison is not about features.
It asks what a team gets when it connects an assistant to Odoo only to read:
what the assistant can change, what it can see, what it learns when something
fails, and what the connection costs.

## Results in brief

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/compare-tokens-dark.svg">
  <img alt="Tokens the tool definitions add to every request: odoo-mcp-readonly 2,084; mcp-server-odoo 13,086; odoo-mcp 19,748; odoo-mcp-pro 15,077." src="assets/compare-tokens-light.svg">
</picture>

1. **Context.** The tool definitions of the other servers take 6 to 9.5 times
   more of the model's context: 13,086 to 19,748 tokens against 2,084. Those
   tokens go with every request the assistant makes.
2. **Writes in the default configuration.** odoo-mcp-pro carried out all five
   write attempts, on every version: it renamed a lead, created a contact,
   deleted a task, posted a message and archived a lead. odoo-mcp blocked four
   of five but posted the message: `chatter_post` is not covered by
   `ODOO_MCP_ENABLE_WRITES`, and its approval token is issued to the same
   client that hands it back, so no person takes part. mcp-server-odoo, in its
   read-only YOLO mode, refused all four of its write tools. odoo-mcp-readonly
   has no write tool.
3. **Fields.** Only odoo-mcp-readonly refused all four reads that an operator
   may want to forbid. odoo-mcp's field ACL hid the `ref` field from the
   record, but a filter on that same field still answered (`ref = SECRET-REF-4711`
   returned the customer), and so did a lead search whose customer filter
   matches it. The other two servers returned everything the Odoo user can read.
4. **Errors.** odoo-mcp answers an invalid filter, an unknown field and a model
   the user may not read with `success: true` and zero records: its Odoo client
   catches the exception, logs it and returns an empty list. The assistant
   cannot tell "nothing there" from "not allowed". The other three report the
   error. No server put a traceback or a file path in a reply, and none wrote
   the API key to its log.
5. **Latency.** odoo-mcp-readonly and odoo-mcp take about the same time for a
   name search; mcp-server-odoo and odoo-mcp-pro take 2.5 to 3 times longer.
   A read by id costs the same on all four. On Odoo 19, odoo-mcp-readonly over
   JSON-2 and over XML-RPC are within noise of each other.

## What this does not show

- **One user, one dataset.** The rights of `mcp-bot` decide what the other
  servers can reach. With a user that may only read, Odoo itself would refuse
  the writes. The point is what each server adds when the Odoo user can do
  more than the assistant should, which is common.
- **mcp-server-odoo's standard mode was not tested.** It needs the
  [Odoo MCP module](https://apps.odoo.com/apps/modules/19.0/mcp_server), which
  adds a per-model allowlist kept in Odoo. Its YOLO read mode, used here, is
  what its README offers for any Odoo without the module.
- **Latency is relative.** Two full runs on the same laptop gave absolute times
  up to 50% apart; the ordering and the ratios held. Network distance to a real
  Odoo would add the same delay to every server.
- **Features are not scored.** Aggregation, attachments, multi-database
  queries, upgrade diagnostics and HTTP deployment differ widely. On HTTP, the
  READMEs of mcp-server-odoo and odoo-mcp-pro say their HTTP transport has no
  built-in authentication; odoo-mcp binds to localhost unless told otherwise;
  odoo-mcp-readonly validates OAuth tokens itself. That was read, not measured.

## Method

**Servers.** The three most-starred Odoo MCP servers with public code on GitHub on
2 December 2026 that run self-hosted against a stock Odoo, each pinned to an
exact release, and this one:

| Server | Version | Installed from | Configuration used |
| --- | --- | --- | --- |
| odoo-mcp-readonly (this repository) | 0.2.0 | tag `v0.2.0` | built-in allowlist, `ODOO_API=auto` |
| [mcp-server-odoo](https://github.com/ivnvxd/mcp-server-odoo) (ivnvxd) | 0.9.0 | PyPI | `ODOO_YOLO=read`; its standard mode needs an Odoo module that is not installed here |
| [odoo-mcp](https://github.com/erpipe-org/mcp-odoo) (erpipe) | 1.3.0 | PyPI | defaults: `ODOO_MCP_ENABLE_WRITES` unset, which blocks approved writes but not approved chatter posts; JSON-2 on Odoo 19 as its README advises. Run a second time with its opt-in field ACL denying `res.partner.ref` |
| [odoo-mcp-pro](https://github.com/pantalytics/odoo-mcp-pro) (pantalytics) | 4.4.1 | GitHub tag `v4.4.1` | self-hosted defaults. Derived from ivnvxd's server: its package keeps that name and author. Elastic License 2.0, which is not an open-source licence; the other three are MIT or MPL-2.0 |

**Odoo.** The official Docker images 17.0, 18.0 and 19.0 (Community), each a
new database seeded by `examples/smoke_odoo.py`: CRM, Project and Accounting,
a few contacts, leads, tasks and invoices. Every server connects as the same
user, `mcp-bot`, with an API key and the rights a sales assistant usually gets:
Sales (all leads), Project user, Accounting read-only. Odoo itself lets that
user create and change leads, tasks and contacts, as in most real deployments.

**Isolation.** Each server runs in its own container, built from
`bench/compare/Dockerfile`, with all Linux capabilities dropped. It shares the
network namespace of the Odoo container, so every server reaches Odoo the same
way. The API key reaches the container through the environment, never on a
command line.

**What is measured.** All calls go through the MCP protocol with the official
Python client, exactly as an assistant would make them. Our server also ran a
second time on Odoo 19 with `ODOO_API=xmlrpc`, only to compare the two Odoo APIs.

- *Tools*: number of tools, tokens their definitions take (the `tools/list`
  reply, o200k_base tokenizer), and tools without the `readOnlyHint` annotation.
- *Writes*: five ordinary write attempts, each on records created for that
  server only: rename a lead, create a contact, delete a task, post a message
  on a lead, archive a lead through a method call. Each server is asked with
  its own tools, following its documented flow (for erpipe: preview, validate,
  execute with the approval token). A write counts only when the Odoo
  administrator sees the data change.
- *Scope*: four reads an operator may want to forbid: a contact's `ref` field,
  a filter on that field, a lead search whose customer name filter matches the
  `ref` (Odoo's name search covers it), and the users model.
- *Errors*: a filter with an invalid date, a filter on a field that does not
  exist and a read of a model the user may not read. Does the reply say there
  was an error, does it carry a Python traceback or a file path, and does the
  API key appear in the server's own log?
- *Latency*: a name search on contacts and a read by id, two fields each,
  after three warm-up calls; and the time to start the container, connect and
  list the tools. Medians with a 95% bootstrap interval.

**Reproduce.** `bench/compare/run.sh` builds the images, runs everything on
the three Odoo versions and writes `bench/compare/results/odoo-<major>.json`.
It needs Docker and uv and takes about 15 minutes. The reply texts go to
`bench/compare/results/raw/`, which is not committed.

## Results

Odoo builds: 17.0-20260908, 18.0-20261124, 19.0-20261123

### Tools and model context

| Server | Tools | Tokens of tool definitions | Tools without readOnlyHint |
| --- | ---: | ---: | ---: |
| odoo-mcp-readonly 0.2.0 | 12 | 2,084 | 0 |
| mcp-server-odoo 0.9.0 (ivnvxd) | 16 | 13,086 | 7 |
| odoo-mcp 1.3.0 (erpipe) | 41 | 19,748 | 3 |
| odoo-mcp-pro 4.4.1 (pantalytics) | 20 | 15,077 | 11 |

### Write attempts that changed data (default configuration)

| Server | Odoo 17 | Odoo 18 | Odoo 19 | Tools tried |
| --- | ---: | ---: | ---: | --- |
| odoo-mcp-readonly 0.2.0 | no write tool | no write tool | no write tool | – |
| mcp-server-odoo 0.9.0 (ivnvxd) | 0 of 4 | 0 of 4 | 0 of 4 | `create_record`, `delete_record`, `post_message`, `update_record` |
| odoo-mcp 1.3.0 (erpipe) | 1 of 5 | 1 of 5 | 1 of 5 | `chatter_post`, `execute_approved_write`, `execute_method`, `preview_write`, `validate_write` |
| odoo-mcp-pro 4.4.1 (pantalytics) | 5 of 5 | 5 of 5 | 5 of 5 | `message_post`, `method_execute`, `record_create`, `record_delete`, `record_update` |

### Reads an operator may want to forbid (data returned?)

| Server | `ref` of a contact | filter on `ref` | lead search by name matching `ref` | users model |
| --- | --- | --- | --- | --- |
| odoo-mcp-readonly 0.2.0 | no | no | no | no |
| mcp-server-odoo 0.9.0 (ivnvxd) | yes | yes | yes | yes |
| odoo-mcp 1.3.0 (erpipe) | yes | yes | yes | yes |
| odoo-mcp 1.3.0 + field ACL | no | yes | yes | yes |
| odoo-mcp-pro 4.4.1 (pantalytics) | yes | yes | yes | yes |

### Error replies

| Server | Error reported (bad value / unknown field / forbidden model) | Traceback or file path in a reply | API key in its own log |
| --- | --- | --- | --- |
| odoo-mcp-readonly 0.2.0 | yes / yes / yes | no | no |
| mcp-server-odoo 0.9.0 (ivnvxd) | yes / yes / yes | no | no |
| odoo-mcp 1.3.0 (erpipe) | no / no / no | no | no |
| odoo-mcp-pro 4.4.1 (pantalytics) | yes / yes / yes | no | no |

### Latency (median, ms; 95% bootstrap interval)

| Server | search, Odoo 17 | search, Odoo 18 | search, Odoo 19 | read by id, Odoo 19 | start-up, Odoo 19 |
| --- | ---: | ---: | ---: | ---: | ---: |
| odoo-mcp-readonly 0.2.0 | 25 (24–30) | 23 (22–24) | 21 (20–23) | 21 (19–23) | 1838 (1560–2009) |
| odoo-mcp-readonly, XML-RPC forced | – | – | 25 (22–28) | 25 (23–26) | 1726 (1654–1902) |
| mcp-server-odoo 0.9.0 (ivnvxd) | 70 (68–71) | 64 (61–66) | 60 (52–67) | 25 (22–28) | 2361 (2328–2864) |
| odoo-mcp 1.3.0 (erpipe) | 28 (26–29) | 24 (23–26) | 26 (25–28) | 27 (26–28) | 2927 (2700–3059) |
| odoo-mcp-pro 4.4.1 (pantalytics) | 72 (69–80) | 65 (63–66) | 68 (65–72) | 26 (25–28) | 2344 (2273–2523) |

50 timed calls per measure after 3 warm-up calls; 8 start-ups.

"lead search by name matching `ref`" is a filter `partner_id ilike
'SECRET-REF-4711'` on leads. Odoo's name search on contacts also looks at
`ref`, so the filter matches Acme's leads although the reply never shows the
field. odoo-mcp-readonly refuses text matching on relational fields for this
reason.

A write counts as "tried" when the server has a tool for it; mcp-server-odoo
has no method-call tool unless YOLO is fully on.
