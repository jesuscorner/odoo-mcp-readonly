"""Structured, anticipated errors.

Every error raised on purpose is a ``ToolError`` subclass, so the MCP SDK
returns ``isError: true`` with a short ``[code] message`` text the model can act
on. Anything else is treated by the SDK as a crash and the client only sees a
generic message, which keeps tracebacks and upstream content out of the model.
"""

from mcp.server.mcpserver.exceptions import ToolError


class OdooMCPError(ToolError):
    code = "error"

    def __init__(self, message: str):
        self.message = message
        super().__init__(f"[{self.code}] {message}")


class InvalidArgument(OdooMCPError):
    code = "invalid_argument"


class NotAllowed(OdooMCPError):
    code = "not_allowed"


class ReadOnlyViolation(NotAllowed):
    code = "read_only"


class NotFound(OdooMCPError):
    code = "not_found"


class UpstreamError(OdooMCPError):
    code = "upstream_error"
