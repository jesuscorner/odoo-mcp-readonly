# odoo-mcp-readonly

An [MCP](https://modelcontextprotocol.io) server that lets AI assistants such as
Claude or ChatGPT query an Odoo instance **read-only**: contacts, CRM leads and
opportunities, projects and tasks, products and invoices, plus a generic
`search_read` limited to an allowlist of models and fields that you control.

Extracted from an MCP server used in production at Dynaptia. This public version
keeps only the read path: it has no tool, method or code path that creates,
modifies or deletes Odoo records.

- Python 3.12, official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (`mcp==2.3.0`)
- Talks to Odoo through its XML-RPC external API (`/xmlrpc/2/common`, `/xmlrpc/2/object`)
- Transports: **stdio** (local) and **streamable HTTP** (remote, OAuth 2.1 protected)

## Tools

| Tool | Odoo model | What it does |
| --- | --- | --- |
| `list_allowed_models` | – | Models and fields this server may read, plus pagination limits |
| `search_partners` | `res.partner` | Search contacts/companies by name, email or VAT; optional `is_company` filter |
| `get_partner` | `res.partner` | Read one contact or company by ID |
| `search_leads` | `crm.lead` | Search leads and opportunities; `lead_type` = `any` \| `lead` \| `opportunity` |
| `get_lead` | `crm.lead` | Read one lead or opportunity by ID |
| `search_projects` | `project.project` | Search projects by name |
| `get_project` | `project.project`, `project.task` | One project plus the first page of its tasks |
| `search_tasks` | `project.task` | Search tasks by name, optionally inside one project |
| `search_products` | `product.template` | Search products by name or internal reference |
| `search_invoices` | `account.move` | Search invoices/credit notes; `move_type` = `customer` \| `vendor` \| `any`, optional `state` and `payment_state` |
| `get_invoice` | `account.move`, `account.move.line` | One invoice plus the first page of its lines |
| `search_read` | any allowlisted model | Generic search with an Odoo domain, field list, `limit`, `offset` and `order`, all checked against the allowlist |

Every tool is annotated `readOnlyHint: true`, `destructiveHint: false`.
List tools return a page:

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

Anticipated failures come back as MCP tool errors (`isError: true`) with a short,
machine-readable prefix: `[invalid_argument]`, `[not_allowed]`, `[read_only]`,
`[not_found]` or `[upstream_error]`. Upstream tracebacks, record content and
credentials are never included in error messages.

## Install

From a clone of this repository:

```sh
# with uv (recommended)
uv sync
uv run odoo-mcp-readonly

# or with pip
python3.12 -m venv .venv && . .venv/bin/activate
pip install .
odoo-mcp-readonly
```

Run straight from a Git URL with `uvx`:

```sh
uvx --from git+https://github.com/jesuscorner/odoo-mcp-readonly odoo-mcp-readonly
```

## Configuration

All configuration is read from environment variables; see [`.env.example`](.env.example).

### Odoo connection

| Variable | Required | Description |
| --- | --- | --- |
| `ODOO_URL` | yes | Base URL. HTTPS is required; plain HTTP is accepted only for `localhost`/loopback |
| `ODOO_DB` | yes | Database name |
| `ODOO_LOGIN` | yes | Login of the Odoo user the server acts as |
| `ODOO_API_KEY_FILE` / `ODOO_API_KEY` | exactly one | API key of that user. Prefer the file (must be `chmod 600`, not a symlink) |
| `ODOO_EXPECTED_UID` | no | Refuse to run if the key authenticates as a different user ID |
| `ODOO_COMPANY_ID` | no | Pin requests to one company (`allowed_company_ids`); verified against the user's companies |
| `ODOO_LANG`, `ODOO_TZ` | no | Context language and time zone, e.g. `en_US`, `UTC` |
| `ODOO_TIMEOUT_SECONDS` | no | Per-request timeout (default 20) |

Create a dedicated Odoo user for the server and give it **read-only access rights**
on the models you expose. Generate its API key under *Preferences → Account
Security → New API Key*.

### Read policy

| Variable | Default | Description |
| --- | --- | --- |
| `ODOO_ALLOWLIST_FILE` | built-in | JSON file mapping model → list of readable fields (see [`examples/allowlist.json`](examples/allowlist.json)) |
| `MCP_DEFAULT_LIMIT` | 20 | Page size when the caller does not pass `limit` |
| `MCP_MAX_LIMIT` | 100 | Largest accepted `limit` (hard cap 500) |
| `MCP_MAX_OFFSET` | 10000 | Largest accepted `offset` |

Removing a field from the allowlist hides it from every tool, including the
curated ones; removing a model disables the tools that use it.

### Transport

| Variable | Default | Description |
| --- | --- | --- |
| `MCP_TRANSPORT` | `stdio` | `stdio` or `streamable-http` |
| `MCP_HOST`, `MCP_PORT` | `127.0.0.1`, `8000` | HTTP listener |
| `MCP_HTTP_PATH` | `/mcp` | HTTP endpoint path (taken from `MCP_OAUTH_RESOURCE_URL` when OAuth is on) |
| `MCP_HTTP_ALLOW_UNAUTHENTICATED` | `false` | Local development only: HTTP without auth, loopback hosts only |

### OAuth 2.1 (remote HTTP)

Streamable HTTP refuses to start without OAuth unless you explicitly opt into
unauthenticated loopback mode. The server acts as an OAuth **resource server**:
the MCP client runs the authorization-code + PKCE flow against your identity
provider, and this server validates the resulting JWT access tokens and publishes
[RFC 9728](https://www.rfc-editor.org/rfc/rfc9728) protected-resource metadata so
clients can discover the provider. Any OIDC provider that issues RS256 JWT access
tokens and exposes a JWKS endpoint works (Keycloak, Auth0, Entra ID, Authentik…).

| Variable | Description |
| --- | --- |
| `MCP_OAUTH_ISSUER` | Issuer URL (HTTPS); setting it turns OAuth on |
| `MCP_OAUTH_JWKS_URI` | JWKS endpoint of the provider |
| `MCP_OAUTH_AUDIENCE` | Expected `aud` claim |
| `MCP_OAUTH_RESOURCE_URL` | Public HTTPS URL of this MCP endpoint, e.g. `https://mcp.example.com/odoo/mcp` |
| `MCP_OAUTH_ALLOWED_SUBJECTS` | Comma-separated `sub` values allowed to use the server (required) |
| `MCP_OAUTH_REQUIRED_SCOPE` | Scope every token must carry (default `odoo.read`) |
| `MCP_ALLOWED_ORIGINS` | Extra browser origins accepted by DNS-rebinding protection, e.g. `https://chatgpt.com` |

Tokens must be RS256-signed and carry valid `iss`, `aud`, `exp`, `iat` and `sub`.
Because every request reaches Odoo as the same configured Odoo user, the subject
allowlist is mandatory: a valid token from someone else in the same realm is
rejected. Put the HTTP listener behind a TLS reverse proxy.

## Running

### stdio (Claude Desktop, Claude Code, other local clients)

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

With Claude Code:

```sh
claude mcp add odoo \
  -e ODOO_URL=https://odoo.example.com -e ODOO_DB=your-database \
  -e ODOO_LOGIN=readonly-bot@example.com -e ODOO_API_KEY_FILE=$HOME/.config/odoo-mcp/api-key \
  -- uvx --from git+https://github.com/jesuscorner/odoo-mcp-readonly odoo-mcp-readonly
```

### Streamable HTTP

```sh
export MCP_TRANSPORT=streamable-http MCP_HOST=127.0.0.1 MCP_PORT=8000
export MCP_OAUTH_ISSUER=https://idp.example.com/realms/example
export MCP_OAUTH_JWKS_URI=https://idp.example.com/realms/example/protocol/openid-connect/certs
export MCP_OAUTH_AUDIENCE=odoo-mcp-readonly
export MCP_OAUTH_RESOURCE_URL=https://mcp.example.com/odoo/mcp
export MCP_OAUTH_ALLOWED_SUBJECTS=<your-subject-id>
odoo-mcp-readonly
```

Then add `https://mcp.example.com/odoo/mcp` as a remote MCP server / connector in
your client. The HTTP transport is stateless and returns JSON responses; request
bodies are capped at 128 KiB.

For a quick local test without an identity provider:

```sh
MCP_TRANSPORT=streamable-http MCP_HTTP_ALLOW_UNAUTHENTICATED=true odoo-mcp-readonly
# endpoint: http://127.0.0.1:8000/mcp
```

### Demo Odoo (optional)

[`examples/docker-compose.yml`](examples/docker-compose.yml) starts a throwaway
Odoo with PostgreSQL on `http://localhost:8069` for trying the server locally.
Create a database with demo data, add an API key to a user, and point `ODOO_URL`
at `http://localhost:8069`.

## Security model

- **Read-only by construction.** The Odoo client has a single path to
  `/xmlrpc/2/object`, and it refuses any method other than `search_read` and
  `read` before doing network I/O. There is no generic "call method" tool.
  Tests drive every tool end to end and assert that only read methods reach the
  transport, and a static check fails if a write method name appears in the source.
- **Defence in depth.** Run the server as a dedicated Odoo user with read-only
  access rights; Odoo's own ACLs and record rules still apply on top of this
  server's checks.
- **Model and field allowlist.** Only allowlisted models and fields can be read,
  filtered on or used in `order`. Dotted paths such as `partner_id.email` are
  rejected so related records cannot be reached around the allowlist. Some models
  (`ir.config_parameter`, `res.users.apikeys`, mail/payment provider settings…) and
  fields (`password`, `api_key`, `totp_secret`…) can never be allowlisted.
- **Bounded inputs.** Domains are limited to 30 terms with a fixed operator set
  and scalar values (text ≤ 500 characters, lists ≤ 200 items); text queries are
  limited to 200 characters; `limit`, `offset` and `order` are validated.
- **Bounded outputs.** Odoo responses over 2 MiB, redirects and XML with DOCTYPE or
  ENTITY declarations are refused. The request context (company, language, time
  zone) is set by the server; callers cannot inject context keys.
- **Authentication.** stdio inherits the trust of the local user who launches it.
  Remote HTTP requires OAuth with issuer, audience, signature, expiry, scope and
  subject checks, plus Host/Origin validation against DNS rebinding.
- **Secrets.** The API key is read from a private file or the environment and is
  never logged or echoed. Record text returned by Odoo is data, never instructions;
  the server tells the model so in its instructions.

## Development

```sh
uv sync
uv run pytest -q
```

Tests use an in-memory fake of the Odoo client, locally signed JWTs and the
Starlette test client; they make no network requests.

## License

[MIT](LICENSE) © 2026 Jesús Martínez Marín
