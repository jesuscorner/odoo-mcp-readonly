# Security policy

## Supported versions

Security fixes go into the latest release. Earlier versions are not patched.

| Version | Supported |
| --- | --- |
| 0.2.x | yes |
| < 0.2 | no |

## Reporting a vulnerability

Please report privately through GitHub:
[Report a vulnerability](https://github.com/jesuscorner/odoo-mcp-readonly/security/advisories/new).
Do not open a public issue for a security problem.

Include the version, the configuration (transport, OAuth on or off, allowlist),
the Odoo version, and the smallest request that shows the problem. You will get
an answer within seven days. Once a fix is released, the advisory is published
with credit to the reporter unless you prefer otherwise.

## What counts

The server makes promises that a report can break. In scope, among others:

- any way to create, modify or delete an Odoo record through the server;
- reading a model or field outside the allowlist, directly or by inference (for
  example a filter that answers yes/no about a field that is not allowed);
- reaching the HTTP transport without a valid token, or with a token for a
  subject that is not allowed;
- the API key, a token, a traceback or record content appearing in a log or in a
  reply where the documentation says it does not.

Out of scope: what the Odoo user itself is allowed to do through Odoo's own API
with its key (give it read-only rights, see the README), and problems in Odoo or
in the identity provider.
