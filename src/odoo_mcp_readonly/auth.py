"""OAuth 2.1 resource-server token verification (JWT access tokens via JWKS).

The MCP client runs the authorization-code + PKCE flow against your identity
provider; this server only validates the resulting bearer token. It works with
any OIDC provider that issues RS256 JWT access tokens and publishes a JWKS
endpoint (Keycloak, Auth0, Entra ID, Authentik, ...).

Because every request reaches Odoo through one configured Odoo user, the
verifier also pins the token subject to an explicit allowlist.
"""

from __future__ import annotations

import logging

import anyio
import jwt
from mcp.server.auth.provider import AccessToken

from . import __version__

logger = logging.getLogger(__name__)


class JWTTokenVerifier:
    def __init__(
        self,
        issuer_url: str,
        jwks_uri: str,
        audience: str,
        allowed_subjects: frozenset[str] | set[str],
        required_scope: str = "odoo.read",
    ) -> None:
        if not all((issuer_url, jwks_uri, audience, required_scope)) or not allowed_subjects:
            raise ValueError("Issuer, JWKS URI, audience, scope and at least one subject are required")
        self.issuer_url = issuer_url
        self.audience = audience
        self.allowed_subjects = frozenset(allowed_subjects)
        self.required_scope = required_scope
        self._jwks_client = jwt.PyJWKClient(
            jwks_uri,
            timeout=5,
            headers={"User-Agent": f"odoo-mcp-readonly/{__version__}", "Accept": "application/json"},
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        # PyJWKClient does blocking I/O: keep lookup and verification off the event loop.
        return await anyio.to_thread.run_sync(self._verify_token, token)

    def _verify_token(self, token: str) -> AccessToken | None:
        try:
            signing_key = self._jwks_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                issuer=self.issuer_url,
                audience=self.audience,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
            if claims["sub"] not in self.allowed_subjects:
                logger.warning("Token rejected: subject not allowed")
                return None
            if any(not isinstance(claims[n], int) or isinstance(claims[n], bool) for n in ("exp", "iat")):
                return None
            scope = claims.get("scope", "")
            if not isinstance(scope, str):
                return None
            scopes = sorted(set(scope.split()) & {self.required_scope})
            client_id = claims.get("azp", claims.get("client_id", claims["sub"]))
            if not isinstance(client_id, str) or not client_id:
                return None
            return AccessToken(
                token=token,
                client_id=client_id,
                scopes=scopes,
                expires_at=claims["exp"],
                resource=self.audience,
                subject=claims["sub"],
                claims=claims,
            )
        except (jwt.PyJWTError, ValueError, TypeError) as error:
            # Log only the category; never tokens or claims.
            logger.warning("Token rejected: %s", type(error).__name__)
            return None
