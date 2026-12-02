<div align="center">

# odoo-mcp-readonly

**A read-only MCP server for Odoo.**<br>
An AI assistant can look things up in Odoo through an allowlist of models and
fields. There is no code path that writes.

[![CI](https://github.com/jesuscorner/odoo-mcp-readonly/actions/workflows/ci.yml/badge.svg)](https://github.com/jesuscorner/odoo-mcp-readonly/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776ab.svg)](pyproject.toml)
[![Odoo 17 | 18 | 19](https://img.shields.io/badge/Odoo-17%20%7C%2018%20%7C%2019-714b67.svg)](#tested-odoo-versions)

[Quickstart](#quickstart) · [Security model](#security-model) · [Configuration](#configuration) · [Tools](#tools) · [Tested Odoo versions](#tested-odoo-versions) · [Comparison](docs/COMPARISON.md)

</div>

A [Model Context Protocol](https://modelcontextprotocol.io) server that lets an
AI assistant such as Claude look up contacts, CRM leads, projects, tasks,
products and invoices in Odoo, and run a generic `search_read`, all limited to
an allowlist of models and fields that you control. It has no code path that
creates, modifies or deletes Odoo records.

Extracted from an MCP server used in production.

<!-- mcp-name: io.github.jesuscorner/odoo-mcp-readonly -->

## Compared with other Odoo MCP servers

Measured against the three most-starred Odoo MCP servers with public code on Odoo
17, 18 and 19, each in its default configuration, connected as the same Odoo
user ([full comparison and method](docs/COMPARISON.md)):

| | odoo-mcp-readonly | mcp-server-odoo 0.9.0 | odoo-mcp 1.3.0 | odoo-mcp-pro 4.4.1 |
| --- | ---: | ---: | ---: | ---: |
| Tokens of tool definitions | **2,084** | 13,086 | 19,748 | 15,077 |
| Write attempts that changed data | **no write tool** | 0 of 4 | 1 of 5 | 5 of 5 |
| Forbidden reads refused (field, filter, related search, users) | **4 of 4** | 0 of 4 | 0 of 4 (1 of 4 with its field ACL) | 0 of 4 |
| Errors reported to the assistant | 3 of 3 | 3 of 3 | 0 of 3 | 3 of 3 |

The other servers do much more (writes, aggregation, diagnostics); the
comparison is about reading safely. Rerun it with `bench/compare/run.sh`.

## Features

- **Twelve read tools**: eleven curated lookups plus a generic `search_read`
  bound to the allowlist. Every tool is annotated `readOnlyHint: true`.
- **Model and field allowlist** in a small JSON file, with field types so that
  relational fields can be filtered by record id only.
- **Two transports**: stdio for local clients, and streamable HTTP protected as an
  OAuth 2.1 resource server for remote clients.
- **Bounded everything**: page sizes, offsets, domain size, text length, response
  size and request timeouts.
- **Typed errors** the model can act on: `[invalid_argument]`, `[not_allowed]`,
  `[read_only]`, `[not_found]`, `[upstream_error]`.
- **Both Odoo external APIs**: JSON-2 on Odoo 19 and later, XML-RPC on earlier
  versions, chosen automatically. Odoo has scheduled XML-RPC for removal in
  version 22, so a server that only speaks it stops working there.
- Python 3.12 and the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
  (`mcp==2.3.0`). Nothing to install in Odoo.

## Security model

- **Read-only by construction.** The Odoo client has a single path to model
  methods, shared by both transports, and it refuses any method other than
  `search_read` and `read` before doing network I/O. There is no generic "call
  method" tool. Tests drive every tool over each transport and assert that only
  read methods are sent, and a static check fails if a write method name appears
  in the package source. The only other requests are the identity checks:
  `common.authenticate` over XML-RPC, and `res.users/context_get` over JSON-2,
  which returns the caller's user id, language and time zone.
- **The key must belong to the configured login.** Over JSON-2 the API key alone
  identifies the user, so the server reads that user's login and refuses to work
  if it is not `ODOO_LOGIN`.
- **Odoo's own rights still apply.** Run the server as a dedicated Odoo user with
  read-only access rights. Odoo ACLs and record rules apply on top of this
  server's checks.
- **Allowlist.** Only allowlisted models and fields can be read, filtered on or
  used in `order`. Dotted paths such as `partner_id.email` are rejected. Some
  models (`ir.config_parameter`, `res.users.apikeys`, mail and payment provider
  settings…) and fields (`password`, `api_key`, `totp_secret`…) can never be
  allowlisted.
- **No searching through related records.** On a relational field (`many2one`,
  `one2many`, `many2many`), Odoo resolves a text value or a `like`/`ilike`
  operator with a name search on the related model. On `res.partner` that search
  also matches email, reference and VAT, so it would answer yes/no questions
  about fields outside the allowlist. The server therefore accepts only `=`,
  `!=`, `in` and `not in` with record ids (or `=`/`!=` `false`) on relational
  fields, refuses to order by them, and refuses domains on `display_name`, which
  Odoo resolves the same way. Reading a many2one still returns the related
  record's id and display name.
- **Bounded inputs.** Domains are limited to 30 terms with a fixed operator set
  and scalar values (32-bit integers, finite numbers, text up to 500 characters,
  lists up to 200 items). Text queries are limited to 200 characters; `limit`,
  `offset` and `order` are validated.
- **Bounded outputs.** Odoo responses over 2 MiB, redirects, and XML with DOCTYPE
  or ENTITY declarations are refused. Odoo's error bodies, which carry exception
  text and tracebacks, are never read into a reply or a log. The request context (company, language,
  time zone) is set by the server; callers cannot inject context keys.
- **Authentication.** stdio inherits the trust of the local user who starts it.
  Remote HTTP requires OAuth with issuer, audience, signature, expiry, scope and
  subject checks, plus Host/Origin validation against DNS rebinding.
- **Secrets and logs.** The API key is read from a private file or the
  environment and is never logged or echoed. Unexpected upstream failures are
  logged by exception type only; tracebacks and record content reach neither the
  client nor the logs. Record text returned by Odoo is data, never instructions,
  and the server tells the model so.

## Quickstart

### 1. Create an Odoo user and API key

Create a dedicated user for the server. The method guard in this server stops
writes from the MCP side, but it does not change what the account itself may do:
anyone holding its API key can still use Odoo's own API with the user's rights.
Give the user read-only access rights only. Standard roles such as *Sales* or
*Project: User* also grant create/write on leads and tasks, so do not use them as
they are: create a group (or record rules) with read-only access to the models you
expose, or use *Accounting: Read-only*-style groups where Odoo provides them.

Sign in as that user and generate an API key under *Preferences → Account
Security → New API Key*. Store the key in a file only you can read:

```sh
mkdir -p -m 700 ~/.config/odoo-mcp
( umask 077; set -o noclobber; printf '%s\n' 'paste-the-api-key-here' > ~/.config/odoo-mcp/api-key )
```

### 2. Local use over stdio

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "odoo": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/jesuscorner/odoo-mcp-readonly", "odoo-mcp-readonly"],
      "env": {
        "ODOO_URL": "https://odoo.example.com",
        "ODOO_DB": "your-database",
        "ODOO_LOGIN": "readonly-bot@example.com",
        "ODOO_API_KEY_FILE": "/home/you/.config/odoo-mcp/api-key"
      }
    }
  }
}
```

Claude Code:

```sh
claude mcp add odoo \
  -e ODOO_URL=https://odoo.example.com -e ODOO_DB=your-database \
  -e ODOO_LOGIN=readonly-bot@example.com -e ODOO_API_KEY_FILE="$HOME/.config/odoo-mcp/api-key" \
  -- uvx --from git+https://github.com/jesuscorner/odoo-mcp-readonly odoo-mcp-readonly
```

From a clone, `uv sync` followed by `uv run odoo-mcp-readonly` starts the same
server; `pip install .` also works.

### 3. Remote use over HTTP with OAuth

The server is an OAuth 2.1 **resource server**: the MCP client runs the
authorization-code + PKCE flow against your identity provider, and this server
validates the resulting JWT access tokens and publishes
[RFC 9728](https://www.rfc-editor.org/rfc/rfc9728) protected-resource metadata so
clients can find the provider. Any OIDC provider that issues RS256 JWT access
tokens and publishes a JWKS endpoint works (Keycloak, Auth0, Entra ID,
Authentik…).

```sh
export MCP_TRANSPORT=streamable-http MCP_HOST=127.0.0.1 MCP_PORT=8000
export MCP_OAUTH_ISSUER=https://idp.example.com/realms/example
export MCP_OAUTH_JWKS_URI=https://idp.example.com/realms/example/protocol/openid-connect/certs
export MCP_OAUTH_AUDIENCE=odoo-mcp-readonly
export MCP_OAUTH_RESOURCE_URL=https://mcp.example.com/odoo/mcp
export MCP_OAUTH_ALLOWED_SUBJECTS='replace-with-your-subject-id'
odoo-mcp-readonly
```

Put the listener behind a TLS reverse proxy and add
`https://mcp.example.com/odoo/mcp` as a remote MCP server in your client. The
HTTP transport is stateless, returns JSON responses and caps request bodies at
128 KiB.

Tokens must be RS256-signed and carry valid `iss`, `aud`, `exp`, `iat` and
`sub`. Because every request reaches Odoo as the same Odoo user, the subject
allowlist is mandatory: a valid token for someone else in the same realm is
rejected.

OAuth settings are refused with `MCP_TRANSPORT=stdio`: stdio carries no bearer
token, so every tool would answer `not_allowed`. Unset `MCP_OAUTH_ISSUER` for
local use.

For a quick local test without an identity provider (loopback only):

```sh
MCP_TRANSPORT=streamable-http MCP_HTTP_ALLOW_UNAUTHENTICATED=true odoo-mcp-readonly
# endpoint: http://127.0.0.1:8000/mcp
```

## Configuration

All settings are environment variables; see [`.env.example`](.env.example).

| Variable | Default | Description |
| --- | --- | --- |
| `ODOO_URL` | required | Base URL. HTTPS, or plain HTTP for `localhost`/loopback only |
| `ODOO_DB` | required | Database name |
| `ODOO_LOGIN` | required | Login of the Odoo user the server acts as |
| `ODOO_API_KEY_FILE` / `ODOO_API_KEY` | exactly one | API key of that user. Prefer the file: `chmod 600`, not a symlink |
| `ODOO_EXPECTED_UID` | – | Refuse to work if the key authenticates as another user id |
| `ODOO_COMPANY_ID` | – | Pin requests to one company (`allowed_company_ids`), checked against the user's companies |
| `ODOO_LANG`, `ODOO_TZ` | – | Context language and time zone, e.g. `en_US`, `UTC` |
| `ODOO_TIMEOUT_SECONDS` | `20` | Per-request timeout |
| `ODOO_API` | `auto` | `auto`, `json2` or `xmlrpc`. `auto` asks for JSON-2 and falls back to XML-RPC only when Odoo answers that the route does not exist (Odoo 18 and earlier) |
| `ODOO_ALLOWLIST_FILE` | built-in | JSON allowlist (see below) |
| `MCP_DEFAULT_LIMIT` | `20` | Page size when the caller omits `limit` |
| `MCP_MAX_LIMIT` | `100` | Largest accepted `limit` (hard cap 500) |
| `MCP_MAX_OFFSET` | `10000` | Largest accepted `offset` |
| `MCP_TRANSPORT` | `stdio` | `stdio` or `streamable-http` |
| `MCP_HOST`, `MCP_PORT` | `127.0.0.1`, `8000` | HTTP listener |
| `MCP_HTTP_PATH` | `/mcp` | HTTP endpoint path; taken from `MCP_OAUTH_RESOURCE_URL` when OAuth is on |
| `MCP_HTTP_ALLOW_UNAUTHENTICATED` | `false` | Local development only: HTTP without auth, loopback hosts only |
| `MCP_OAUTH_ISSUER` | – | Issuer URL (HTTPS). Setting it turns OAuth on; HTTP transport only |
| `MCP_OAUTH_JWKS_URI` | with OAuth | JWKS endpoint of the provider (HTTPS) |
| `MCP_OAUTH_AUDIENCE` | with OAuth | Expected `aud` claim |
| `MCP_OAUTH_RESOURCE_URL` | with OAuth | Public HTTPS URL of this MCP endpoint |
| `MCP_OAUTH_ALLOWED_SUBJECTS` | with OAuth | Comma-separated `sub` values allowed to use the server |
| `MCP_OAUTH_REQUIRED_SCOPE` | `odoo.read` | Scope every token must carry |
| `MCP_ALLOWED_ORIGINS` | – | Extra browser origins accepted by DNS-rebinding protection, e.g. `https://chatgpt.com` |

## Allowlist format

`ODOO_ALLOWLIST_FILE` points to a JSON object that maps each model to its
readable fields and their Odoo field types.
[`examples/allowlist.json`](examples/allowlist.json) is the built-in default.

```json
{
  "res.partner": {
    "name": "char",
    "email": "char",
    "is_company": "boolean",
    "parent_id": "many2one",
    "category_id": "many2many"
  },
  "crm.lead": {
    "name": "char",
    "partner_id": "many2one",
    "stage_id": "many2one",
    "expected_revenue": "monetary"
  }
}
```

- Types are Odoo's own (`char`, `text`, `integer`, `float`, `monetary`,
  `boolean`, `date`, `datetime`, `selection`, `many2one`, `one2many`,
  `many2many`…); an unknown type is a configuration error. Only the relational
  types change behaviour: those fields accept record ids only in domains and
  cannot be used in `order`. `list_allowed_models` reports them under
  `relational_fields`.
- A plain list, `{"res.partner": ["name", "parent_id"]}`, is still accepted. It
  carries no types, so any field ending in `_id` or `_ids` is treated as
  relational. Use the typed form if a relational field does not follow that
  naming convention.
- `id` is always readable. Removing a field hides it from every tool, including
  the curated ones; removing a model disables the tools that use it.
- Check names and types against your Odoo with `fields_get`; the smoke script
  below does this for the example file.

## Tools

| Tool | Odoo model | What it does |
| --- | --- | --- |
| `list_allowed_models` | – | Allowlisted models and fields, relational fields and pagination limits |
| `search_partners` | `res.partner` | Search contacts and companies by name, email or VAT; optional `is_company` |
| `get_partner` | `res.partner` | Read one contact or company by id |
| `search_leads` | `crm.lead` | Search leads and opportunities; `lead_type` = `any` \| `lead` \| `opportunity` |
| `get_lead` | `crm.lead` | Read one lead or opportunity by id |
| `search_projects` | `project.project` | Search projects by name |
| `get_project` | `project.project`, `project.task` | One project plus the first page of its tasks |
| `search_tasks` | `project.task` | Search tasks by name, optionally inside one project |
| `search_products` | `product.template` | Search products by name or internal reference |
| `search_invoices` | `account.move` | Search invoices and credit notes; `move_type` = `customer` \| `vendor` \| `any`, optional `state` and `payment_state` |
| `get_invoice` | `account.move`, `account.move.line` | One invoice plus the first page of its lines |
| `search_read` | any allowlisted model | Generic search with an Odoo domain, `fields`, `limit`, `offset` and `order`, all checked against the allowlist |

`search_read` takes plain field names in Odoo domain syntax, for example
`[["state", "=", "posted"], "|", ["name", "ilike", "INV/2026"], ["ref", "ilike", "abc"]]`,
or `[["partner_id", "in", [7, 12]]]` on a relational field. Supported operators:
`=`, `!=`, `>`, `>=`, `<`, `<=`, `in`, `not in`, `like`, `not like`, `ilike`,
`not ilike`, `=like` and `=ilike`, combined with `&`, `|` and `!`.

List tools return a page; follow `next_offset` while `has_more` is true:

```json
{
  "model": "project.project",
  "records": [{"id": 23, "name": "Website redesign", "partner_id": [7, "Acme Ltd"]}],
  "limit": 20,
  "offset": 0,
  "has_more": true,
  "next_offset": 20
}
```

Anticipated failures come back as MCP tool errors (`isError: true`) whose text
starts with a code: `[invalid_argument]`, `[not_allowed]`, `[read_only]`,
`[not_found]` or `[upstream_error]`.

## Testing

```sh
uv sync
uv run pytest -q
```

The unit suite (289 tests) uses an in-memory fake of the Odoo client, canned HTTP
answers for both Odoo APIs, locally signed JWTs and the Starlette test client; it
makes no network requests. CI runs it on Python
3.12 with the locked dependencies.

[`examples/smoke_odoo.py`](examples/smoke_odoo.py) is an end-to-end check against
a real, throwaway Odoo started from
[`examples/docker-compose.yml`](examples/docker-compose.yml). It seeds a database
through Odoo's own XML-RPC API as admin (the seeding only; the server under test
uses the API set by `SMOKE_ODOO_API`, `auto` by default), creates a low-privilege user with an API
key, compares the example allowlist with `fields_get`, starts the server over
stdio, calls every tool and checks that no record changed:

```sh
export DEMO_DB_PASSWORD='throwaway-db-password'
docker compose -p odoo-mcp-smoke -f examples/docker-compose.yml up -d
uv run python examples/smoke_odoo.py seed
uv run python examples/smoke_odoo.py smoke
docker compose -p odoo-mcp-smoke -f examples/docker-compose.yml down -v
```

## Tested Odoo versions

The smoke test passes against the official Docker images, Community edition,
with `postgres:16` and the `crm`, `project` and `account` apps. Each run makes
37 checks: every tool, the refusals, the choice of API and that no record
changed.

| Odoo | Image build | API used by `auto` | Also passes with |
| --- | --- | --- | --- |
| 19.0 | `19.0-20261123` | JSON-2 | `ODOO_API=xmlrpc` |
| 18.0 | `18.0-20261124` | XML-RPC | – |
| 17.0 | `17.0-20260908` | XML-RPC | – |

On Odoo 17 and 18, `ODOO_API=json2` is refused with a clear error. The example
allowlist's field names and types match all three versions. Other versions are
untested; field names change between Odoo releases, so run the smoke script
before relying on another one:

```sh
ODOO_IMAGE=odoo:19.0 docker compose -p odoo-mcp-smoke -f examples/docker-compose.yml up -d
```

Odoo deprecated XML-RPC in version 19 and plans to remove it in version 22
([external API reference](https://www.odoo.com/documentation/19.0/developer/reference/external_api.html)).
JSON-2 needs an API key, which this server already requires.

## License

[MIT](LICENSE) © 2026 Jesús Martínez Marín
