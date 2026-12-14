# Registry facts — runbot-mcp

What MCP directories (the official MCP Registry, Smithery, Glama, mcp.so, PulseMCP)
need to list this server. The registry entry itself is [`server.json`](server.json).
`tests/test_registry_facts.py` checks this page against the plugin's own tool registry,
so a tool added to the server without a row below fails the suite.

| Fact | Value |
|---|---|
| Registry name | `io.github.runbot-io/runbot-mcp` |
| Package | PyPI `runbot-mcp` (run with `uvx runbot-mcp`) |
| Transport | stdio (a local process started by the MCP client) |
| Service it talks to | the research service at `https://mcp.runbot.io` (`RUNBOT_RESEARCH_URL`) |
| Auth | none: no account, no sign-up, no token. Paid calls are paid on the spot in USDC on Base with x402, from a wallet key kept on the user's machine (OS keychain) |
| Price | per call, quoted by the service (`quanta_start`, or `quanta_research_call` with `quote_only=true`) before anything is signed; settled only if the job succeeds |
| Spending limits | none by default; optional per-call, per-session and per-day limits enforced locally (`RUNBOT_WALLET_LIMIT_*`) |
| Retention | a research job and its result are kept 24 hours on the service, then deleted; receipts and files stay on the user's machine |
| What it stores about the user | nothing that identifies them: no account, wallet address, IP address or email |
| Trading | none: the research service has no order path and holds no funds |
| Account / A2A door | private beta, not listed. The account tools (`RUNBOT_A2A_URL` + `RUNBOT_A2A_TOKEN_FILE`) belong to a partner account and are not part of this listing |
| License | Apache-2.0 |

## Tools (research-only mode, the mode this listing installs)

| Tool | Free / paid | What it does |
|---|---|---|
| `quanta_start` | free | What the service does, its price list, the user's payment choice and local wallet state. Call it first. |
| `quanta_tour` | free | How to write a valid strategy file: markets, indicator catalogue, strategy schema, a showcase backtest. |
| `quanta_legal` | free | The legal notice and its version. |
| `quanta_guide` | free | An optional method guide for building, validating and reporting a strategy. |
| `quanta_research_call` | per skill | Runs one research skill. Free: `strategy.validate`, `markets.read`. Paid per call: `backtest.run`, `backtest.what_if`, `optimize.run`; `expert.ask` is coming (not open yet on the public service). |
| `quanta_research_job` | free | Reads a research job: its state, result and payment receipt. |
| `quanta_research_pay` | paid | Pays again for a job whose result was withheld (its first settle was refused). |
| `quanta_wallet_status` | free | The local wallet settings, limits and what was spent. Never the key. |
