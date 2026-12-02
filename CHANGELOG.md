# Changelog

## Unreleased

- `docs/COMPARISON.md`: a measured comparison with three other Odoo MCP servers
  on Odoo 17, 18 and 19, reproducible with `bench/compare/run.sh`.

## 0.2.0 (2026-12-02)

- **JSON-2 support.** The server now speaks Odoo's JSON-2 external API
  (`POST /json/2/<model>/<method>`, Odoo 19 and later) as well as XML-RPC, which
  Odoo has scheduled for removal in version 22. `ODOO_API=auto` (the default)
  asks for JSON-2 and falls back to XML-RPC only when Odoo answers that the
  route does not exist; `json2` and `xmlrpc` force one.
- Over JSON-2 the API key alone identifies the user, so the server checks that
  the key belongs to `ODOO_LOGIN` before any other request.
- The read-only guard is shared by both transports. The tests that drive every
  tool and assert that only read methods are sent now run over each of them.
- The end-to-end smoke test runs against Odoo 17, 18 and 19
  (`ODOO_IMAGE=odoo:19.0`), over each API the version offers.

## 0.1.0 (2026-11-27)

- First public version: twelve read tools, model and field allowlist, stdio and
  OAuth-protected streamable HTTP, bounded inputs and outputs.
