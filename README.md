# runbot-mcp — the official Runbot MCP server

<!-- mcp-name: io.github.runbot-io/runbot-mcp -->

> **Where it runs:** it needs Claude Code or Claude Desktop on a computer (or another
> MCP client that starts local programs, such as Codex), not claude.ai on the web. It is a
> program on your machine, next to your wallet key.

`runbot-mcp` lets an AI assistant (Claude Code, Claude Desktop, Codex, or any
[MCP](https://modelcontextprotocol.io) client) research trading strategies on
Runbot's servers:

- **check** a strategy file against the engine's rules;
- **backtest** it over a past period, or test a change without saving anything (what-if);
- **optimise** its parameters (up to five variants to compare; nothing is applied);
- **ask the strategy expert** (coming: not open yet on the public service), an AI that
  explains, reviews or drafts strategies.

Your assistant writes or edits the strategy itself, from the schema and catalogue
the free `tour` returns.

**No account. No sign-up. No token.** Each paid call is paid on the spot in
**USDC on Base** with the open [x402](https://x402.org) payment protocol, from a
wallet on your own machine. Your strategies, your results and your payment
receipts stay on **your** computer.

## What Runbot does, and what it does not do

Please read this before you start.

- **Runbot does not take or execute trading orders.** The research service has no
  order path: it cannot deploy a bot, place a trade or touch an exchange account.
- **Runbot holds no custody of funds.** Runbot never holds, receives or moves your
  trading funds. The only money Runbot receives is the price of a research call you
  chose to pay, settled on-chain after the call succeeded.
- **Runbot gives no investment advice.** Backtests and optimisations describe how a
  set of rules would have behaved on past data. Past results do not predict future
  results. The strategy expert works on strategy rules and historical results: it
  does not tell you what to buy or sell, and it does not watch markets for you.
- **Live trading is offered by partners, depending on your jurisdiction.** If you
  want to run a strategy with real funds, Runbot points you to an independent
  partner offering live execution where you live. The partner is a separate company
  with its own terms, its own account and its own legal responsibilities. Runbot is
  not a party to that relationship.
- **Coming soon: a self-hosted version.** A version of Runbot you run on your own
  infrastructure, built to fit your jurisdiction's rules, is in preparation.

What the research service stores about you: **nothing that identifies you** — no
account, no wallet address, no IP address, no email. A research job is kept for 24
hours so your assistant can fetch its result, then deleted. The blockchain is the
record of payments.

## Legal notice

This service gives research and information, not investment advice. It never holds your funds or your keys. Whether you may use it depends on your jurisdiction: check that it is legal where you live before you use it. You can lose everything you put at risk.

The full notice ships with the plugin (`quanta_mcp/legal/notice.en.md`); the
free tool `quanta_legal`
returns it with its version (`mcp-legal-2026-12-10-interim`), and its short form opens
the instructions your assistant receives when it connects. This is an interim
text: a reviewed version will replace it under a new version.

Before your first paid research call, you acknowledge this notice on your machine:
`runbot-mcp-wallet set-key` prints it and asks you to type `agree`, and
`runbot-mcp-wallet ack` does the same on its own (if you wrote your key file yourself,
or when the notice changes version). Both must be run **in a terminal**: an answer piped
in (`echo agree | …`) is refused. The acknowledgement and its version are stored
beside your key (keychain entry `runbot-mcp/x402-wallet-legal-ack`, or
`<your key file>.legal-ack.json`, mode 600). Without an acknowledgement of the notice
in force, a paid call is refused on your machine with the notice and that command,
and nothing is signed; free tools and price quotes never ask. **This is a reminder,
not a control**: it lives on your machine, and calling the service directly, without
this plugin's wallet, skips it.

## Install

You need Python 3.10 or later and an MCP client. Run it without installing, with
[uv](https://docs.astral.sh/uv/), from PyPI:

```bash
uvx runbot-mcp
```

or install it once with [pipx](https://pipx.pypa.io):

```bash
pipx install runbot-mcp
```

Fallback, straight from the source repository (the same code, without PyPI):

```bash
uvx --from git+https://github.com/runbot-io/runbot-mcp runbot-mcp
pipx install git+https://github.com/runbot-io/runbot-mcp
```

The x402 signer and the OS-keychain support are part of the default install.

**Pinned install (recommended for a wallet).** `pyproject.toml` declares version
ranges, and `uvx` and `pipx` resolve the newest versions inside them. The plugin holds
your wallet key, so you may prefer the exact stack the test suite runs on:
[`constraints.txt`](https://github.com/runbot-io/runbot-mcp/blob/main/constraints.txt)
pins every package a default install pulls in (the MCP SDK, the x402 signer and its
Ethereum libraries, the keychain). Download it once, then pass it:

```bash
uvx --constraints constraints.txt runbot-mcp
pipx install runbot-mcp --pip-args="--constraint constraints.txt"
pip install -c constraints.txt runbot-mcp
```

With uvx, use the file's absolute path in the registration below
(`-- uvx --constraints /path/to/constraints.txt runbot-mcp`).

`runbot-mcp --version` prints the installed version; `runbot-mcp --help` says how it is
configured. Neither needs any setting.

## Register it with your assistant

Claude Code:

```bash
claude mcp add runbot -e RUNBOT_RESEARCH_URL=https://mcp.runbot.io \
    -e RUNBOT_WALLET_RPC_URL=https://mainnet.base.org \
    -- uvx runbot-mcp
```

Codex:

```bash
codex mcp add runbot --env RUNBOT_RESEARCH_URL=https://mcp.runbot.io \
    --env RUNBOT_WALLET_RPC_URL=https://mainnet.base.org \
    -- uvx runbot-mcp
```

Claude Desktop: open **Settings → Developer → Edit Config** (the file
`claude_desktop_config.json`), add the `runbot` entry below inside `mcpServers`, save,
and restart Claude Desktop. If Claude Desktop does not find `uvx`, give its full path
(`which uvx` on macOS and Linux, `where uvx` on Windows).

```json
{
  "mcpServers": {
    "runbot": {
      "command": "uvx",
      "args": ["runbot-mcp"],
      "env": {
        "RUNBOT_RESEARCH_URL": "https://mcp.runbot.io",
        "RUNBOT_WALLET_RPC_URL": "https://mainnet.base.org"
      }
    }
  }
}
```

claude.ai on the web cannot start a program on your computer, so it cannot run this
plugin: use Claude Code or Claude Desktop.

`RUNBOT_WALLET_RPC_URL` is a public Base RPC: it lets `quanta_start` show your
wallet's USDC balance (any Base RPC works; the plugin can pay without it). With
pipx, replace everything after `--` by `runbot-mcp` (in Claude Desktop: `"command":
"runbot-mcp"`, no `args`); with the git fallback, by
`uvx --from git+https://github.com/runbot-io/runbot-mcp runbot-mcp`.
Configuration is by environment only: no tool argument and no server answer can
change it.

## First run: choosing how to pay

The first time, your assistant calls the free `quanta_start` tool. It shows you
the service's price list and asks how you want to pay. It never chooses for you.

**Option 1 — pay per call with x402 (no account).**

1. Create a wallet key for the plugin, kept in your operating system's keychain:
   ```bash
   runbot-mcp-wallet set-key --generate   # or: set-key (hidden prompt) to import one
   runbot-mcp-wallet address --full
   ```
   `set-key` first prints the legal notice and asks you to type `agree` (above). Run it
   in a terminal. (Through uvx: `uvx --from runbot-mcp runbot-mcp-wallet …`.)
   `set-key` never replaces a key already stored: it prints that key's address and
   stops. To replace it on purpose, back the old key up first, then run
   `runbot-mcp-wallet set-key --replace` (the funds on the old address are lost
   without that backup).
   Use a wallet dedicated to this, holding only what you intend to spend.
   **Back up the key** `set-key --generate` created: it lives only in your OS
   keychain (service `runbot-mcp`, account `x402-wallet`; Keychain Access on macOS,
   Credential Manager on Windows, Seahorse on a Linux desktop) or in your
   `RUNBOT_WALLET_KEY_FILE`. Losing it loses the funds on its address. The command
   never prints the key.
2. Send **USDC on Base only** (contract `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`)
   to that address. **No ETH needed**: the payment is a signed USDC authorisation.
   `quanta_start` repeats this, with your address, in `local_wallet.fund_with`.
3. Optionally set your own spending limits (below).

Your key never leaves your machine. Only a signed payment authorisation for one call
is sent, and **it is settled only if the job succeeds**. A failed job costs nothing.

Before paying, your assistant can ask for the price without signing anything
(`quote_only=true`), show it to you, then pay with `max_usd` set to the price you
accepted: if the service asks more at payment time, the call is refused
(`above_max_usd`) and nothing is signed. `max_usd` is optional and there is **no
default ceiling**: without it, only your own limits (below) apply.

**Option 2 — you do not want to use x402.** You can use prepaid credits through an
account with a Runbot partner instead. If the plugin is configured with
`RUNBOT_PARTNER_DOC_URL`, `quanta_start` points to that partner's own guide;
otherwise it only says partner credits exist, and never invents a link.

Never paste a private key, a seed phrase or an access token into a chat with your
assistant.

## Settings

Set them in the registration (`-e NAME=value` for Claude Code, `--env NAME=value`
for Codex). **There is no spending limit by default**; any limit you set is
enforced on your machine, and a call above it is refused with nothing signed.

| Setting | Default | Meaning |
|---|---|---|
| `RUNBOT_RESEARCH_URL` | — | the research service (`https://`); set alone, the plugin runs research-only |
| `RUNBOT_PARTNER_DOC_URL` | — | a partner's guide for paying with credits instead of x402 |
| `RUNBOT_WALLET_LIMIT_PER_CALL_USD` | no limit | the most one payment may be |
| `RUNBOT_WALLET_LIMIT_PER_SESSION_USD` | no limit | per plugin process |
| `RUNBOT_WALLET_LIMIT_PER_DAY_USD` | no limit | the last 24 h, rolling, across sessions |
| `RUNBOT_WALLET_MAX_VALIDITY_S` | the service's `maxTimeoutSeconds` | the longest an authorisation may stay valid |
| `RUNBOT_WALLET_TESTNET_ONLY` | `false` | `true` refuses Base mainnet (real USDC) |
| `RUNBOT_WALLET_KEY_FILE` | — (OS keychain) | an explicit key file (mode 600; on Windows its folder's access rights apply) on a machine with no keychain |
| `RUNBOT_WALLET_RECEIPTS_DIR` | `$XDG_DATA_HOME/runbot-mcp/receipts`, else `~/.local/share/runbot-mcp/receipts` (the same on Linux, macOS and Windows) | where receipts are written |
| `RUNBOT_WALLET_RPC_URL` | — | optional Base RPC: lets `quanta_start` show your USDC balance |

The plugin pays on the network the service's payment request names: **Base
mainnet** for the production service, **Base Sepolia** (test USDC) for a test one.
Only USDC is ever paid, and only on those two networks. Boolean settings take
exactly `true` or `false`.

The plugin signs the `exact` x402 scheme only: one authorisation for the exact price
quoted, never more. (The `upto` scheme, a ceiling with the actual cost settled below
it, is not signed since 1.0.10: the service offers `exact` only.)

**Renamed from `quanta-mcp`.** Each `RUNBOT_*` setting also accepts its former
`QUANTA_*` name (`RUNBOT_` wins when both are set), a key stored by `quanta-mcp` in
the keychain is still read, and an existing `quanta-mcp` receipts directory is kept
in use.

The key goes to the **OS keychain** (macOS Keychain, Windows Credential Locker,
Secret Service on a Linux desktop). There is no silent fallback to a file, and
keyring's `fail` and plaintext backends are refused: on a machine without a
keychain, set `RUNBOT_WALLET_KEY_FILE` yourself.

**Windows.** A key file or token file is checked for mode 600 on Linux and macOS
only: Windows reports every writable file as `0o666` and protects files with
access rights (ACLs) instead, so there the check is not applied. Keep such a file
under your own user profile.

**Where the settings are read.** The plugin reads them from its registration; the
`runbot-mcp-wallet` command reads the same variables from the shell you run it in.
`runbot-mcp-wallet status` says so and names the setting that decided
`mainnet_allowed`; ask `quanta_wallet_status()` to see what the plugin applies.

## Tools

**Free, no wallet needed:** `quanta_start` (what the service does, its price list,
your payment choice, and `local_wallet`: whether a key is set up and, with
`RUNBOT_WALLET_RPC_URL`, its USDC balance; a balance that cannot be read is said,
never guessed), `quanta_tour` (markets, indicator catalogue, strategy schema),
`quanta_legal` (the legal notice and its version),
`quanta_guide` (an optional method guide: how to build, validate and report a strategy;
`lang="fr"` for French),
and through `quanta_research_call`: `strategy.validate`, `markets.read`.

**Paid per call:** through `quanta_research_call(skill_id, input)` —
`backtest.run`, `backtest.what_if`, `optimize.run`; `expert.ask` (the strategy expert)
is **coming**: the public service has not opened it yet and says so ("expert.ask is
not open yet on this service") before anything is quoted or signed. Prices come from
the service (`quanta_start`), never from this page.

Around them: `quanta_research_job(job_id)` (a job's state, result and, once settled,
its transaction and `explorer_url`), `quanta_research_pay(job_id)` (pay again for a withheld result),
`quanta_wallet_status()` (your settings and what was spent; never the key).

A refusal is an ordinary answer with a `code` field (a refusal made on your machine
also carries the same value in `error`). A job still queued or running carries
`poll_after_s`, how long to wait before reading it again. A paid result carries
`past_results_note`: results on past data; past results do not predict future results.

**How a paid call goes.** The first call answers *402* with the exact price, how
long it is valid and the expected duration. The plugin checks your settings, signs
once, and sends the call again. When the job succeeds the payment is settled and the
result released. If the service is busy it says so **before** you sign anything,
and so it does for a strategy the engine would refuse or an indicator reading a
market `markets.read` does not list: nothing is signed or charged.

**Going live.** The research service never trades. A deploy or live request answers
`live_trading_at_partner` with the partner's link and the steps: the strategy file
you validated here is the file the partner's app imports. Creating and deploying a
live trading bot is not available to residents of regulated countries such as France.

## Receipts and your files

- Each payment writes one **receipt file** (job, tool, amount, transaction, time,
  state). `runbot-mcp-wallet receipts` lists them; `runbot-mcp-wallet status` shows
  your settings and what you spent.
- Results stay on the service for **24 hours** only. Ask your assistant to save each
  strategy file and each result in your project folder.
- Where they are: `RUNBOT_WALLET_RECEIPTS_DIR` if you set it, else
  `$XDG_DATA_HOME/runbot-mcp/receipts`, else `~/.local/share/runbot-mcp/receipts` in
  your home folder — the same path on every system: `/Users/<you>/.local/share/runbot-mcp/receipts`
  on macOS (not `~/Library`), `C:\Users\<you>\.local\share\runbot-mcp\receipts` on
  Windows. `runbot-mcp-wallet status` prints the one in use.
- To check a payment, open its `explorer_url` (on the settled job answer, its
  receipt and `runbot-mcp-wallet receipts`): basescan.org for Base,
  sepolia.basescan.org for Base Sepolia.

## Optional: partner account mode

If you have an account with a Runbot partner that offers agent access, the partner's
app can issue a grant token for this plugin (the `mcp` door). Save it in a file only
you can read (`chmod 600`), then add:

| Setting | Meaning |
|---|---|
| `RUNBOT_A2A_URL` | the partner app's base URL (`https://`) |
| `RUNBOT_A2A_TOKEN_FILE` | the path of the token file (never the token itself) |

The plugin then also has the account tools (`quanta_portfolio`, `quanta_converse`,
`quanta_backtest`, `quanta_optimize`, `quanta_bots`, …), paid with the account's
credits, under the partner's own terms, policy and approvals. Both modes can be set
together; half an account (one of the two settings) is refused at start. Follow the
partner's own guide for the account, its funding and any live trading.

## Develop

```bash
git clone https://github.com/runbot-io/runbot-mcp && cd runbot-mcp
python3 -m venv .venv && .venv/bin/pip install -c constraints.txt -e '.[test]'
.venv/bin/python -m pytest
```

The suite runs on both MCP SDK majors (`mcp` 1.x and 2.x) and on Python 3.10 to 3.14.
In an interpreter without the x402 signer, the tests that sign are skipped with the
reason (install the `test` extra to run them). See
[CONTRIBUTING.md](https://github.com/runbot-io/runbot-mcp/blob/main/CONTRIBUTING.md).

## License

Apache License 2.0 — see [LICENSE](https://github.com/runbot-io/runbot-mcp/blob/main/LICENSE) and [NOTICE](https://github.com/runbot-io/runbot-mcp/blob/main/NOTICE). The license does
not grant permission to use the Runbot name or logo.
