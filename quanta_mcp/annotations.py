"""MCP tool annotations (#3695 n10): what a client may show before a call.

A free tool only reads (``readOnlyHint``); a paid one may sign a USDC payment
from the user's wallet, so it is not read-only. These are hints for the
client's own UI: the plugin's limits and checks do not depend on them.
"""

from __future__ import annotations

from mcp.types import ToolAnnotations  # both SDK majors (2.x re-exports mcp_types)

#: Free, reads the research service: changes nothing there and costs nothing.
FREE_READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
#: Free, answered from the plugin's own files (legal notice, method guide).
LOCAL_READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
#: May sign and send one payment: never read-only, never retried blindly.
PAID = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)

__all__ = ["FREE_READ", "LOCAL_READ", "PAID"]
