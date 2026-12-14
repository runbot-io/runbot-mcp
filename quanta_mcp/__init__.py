"""runbot-mcp — the official Runbot MCP server (import package ``quanta_mcp``).

A stdio MCP server (Claude Code, Codex, any MCP client) that is an A2A CLIENT
of one Quanta A2A endpoint: every tool call becomes one JSON-RPC request to
``/api/a2a``, so it goes through the same chokepoint, policy, caps and audit
as any A2A caller. It never imports the backend.

With ``RUNBOT_RESEARCH_URL`` (pre-1.0: ``QUANTA_RESEARCH_URL``) it is also an
x402 client of Runbot's research service; set alone, it runs research-only: no account and no token (#3281 A6).
"""

__version__ = "1.0.11"
