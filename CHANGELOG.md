# Changelog

## 1.0.11

Docs, method guide and agent UX (research MCP audit of 2026-12-13, lot P2).

- The README says where the plugin runs: Claude Code or Claude Desktop on a computer, not claude.ai on the
  web. It has a Claude Desktop configuration block to copy, and now describes 1.0.10: `set-key --replace`, the
  optional `max_usd` (no default ceiling), `ack` and `set-key` in a terminal, and the `exact` scheme only.
- The strategy expert (`expert.ask`) is marked "coming" in the README, `server.json` and `REGISTRY.md`: the
  public service has not opened it yet.
- The rule on live trading is written in the README's "Going live" and in both guides: creating and deploying a
  live trading bot is not available to residents of regulated countries such as France.
- A paid result read through `quanta_research_job` (and a paid answer that carries a result) has
  `past_results_note`: results on past data; past results do not predict future results.
- Every refusal the plugin answers on your machine carries `code` (the field the service's refusals use) beside
  `error` (same value, kept). The call, job and pay tool descriptions say how a failure reads.
- A queued or running job carries `poll_after_s` (10 s; 30 s for `optimize.run`), and the descriptions say it.
- The `quanta_research_call` description gives an input example (`{"strategy": <file>, "start", "end"}`) and
  points at `quanta_start` and `quanta_tour` instead of an HTTP route the plugin cannot reach.
- The method guide (English and French): the optimisation length is any `duration_secs` from 120 to 3600, as
  the service sells it (the account app offers 120, 300, 900 or 3600). Lines that read close to a
  recommendation were reworded as method. A guide line can carry an account flag: a research-only server
  leaves it out (the strategy id in the app).
- `runbot-mcp --version` and `--help` answer without any setting (exit 0); any other argument is refused with
  the usage. `runbot-mcp-wallet --version` too. The MCP `serverInfo` is `runbot` with the package version
  (was `quanta`, no version).
- Tool annotations: the free tools are `readOnlyHint: true`; `quanta_research_call` and `quanta_research_pay`,
  which may sign a payment, are not.
- `payment_choice.user_message` speaks to the user ("you can set one") and names the network the service
  charges on (Base mainnet on the production service) instead of offering both.
- `constraints.txt` now pins every package of a default install, the x402 signer's stack and the keychain
  included (before: the MCP SDK's only). The README documents a pinned install with uvx, pipx or pip.
- Python 3.14: in the classifiers and in CI, with 3.13.
- Tests: in an interpreter without the x402 signer, the tests that sign are skipped with the reason instead of
  failing.

## 1.0.10

Payment safety and the wallet (research MCP audit of 2026-12-13).

- `runbot-mcp-wallet set-key` no longer replaces a stored key. If a key is already in your keychain or key file,
  it prints that key's address and stops without changing anything. To replace the key on purpose, back it up
  first, then run `set-key --replace`. Before, running step 1 again (`--generate` especially) silently replaced
  the key of a funded address.
- An optional `max_usd` for `quanta_research_call` and `quanta_research_pay`. If the service asks more than this
  amount at payment time, the call is refused (`above_max_usd`) and nothing is signed. `quote_only` returns the
  value to pass (`would_pay.max_usd_to_pass`). This is not a default ceiling: without `max_usd`, the call works
  as before, within your own limits only.
- `ack` and `set-key` must be run in a terminal: a confirmation word piped in (`echo agree | ...`) is refused.
- `set-key` and `ack` check the key store before printing the notice. Without a keychain, you learn it before
  typing `agree`. A paid call refused for a missing acknowledgement also says when there is no wallet key, and
  points to `set-key`, which does both in one step.
- The per-session limit counts like the daily one. A refused or uncharged payment stops counting when its
  authorisation expires, not when the plugin restarts.
- A damaged receipt file no longer stops `quanta_research_job` or `quanta_research_pay` from returning the
  service's answer. If a receipt cannot be written after a payment was sent, the answer and its `job_id` are
  still returned. Either way, the result carries a named `receipt_warnings` entry.
- If `RUNBOT_WALLET_RPC_URL` does not answer while signing, the error now names it and says what to do (retry,
  or unset it). Before, it was a bare `KeyError`.
- `quote_only` explains its two durations: `quote.validity_s` (how long the price is held) and
  `would_pay.authorisation_validity_s` (how long the signed authorisation stays valid; you can cap it with
  `RUNBOT_WALLET_MAX_VALIDITY_S`).
- `payment_choice.first_run` stays true after a payment that was never sent (`not_sent`).
- The `upto` scheme (Permit2) is no longer signed: the service offers `exact` only. It will be turned back on
  when a paid tool needs it.

## 1.0.9

- A local acknowledgement of the legal notice before a paid research call. `runbot-mcp-wallet set-key` now
  prints the notice and stores the key only once you type `agree`; it records `{version, at}` beside the key
  (keychain entry `runbot-mcp/x402-wallet-legal-ack`, or `<your key file>.legal-ack.json`, mode 600). The new
  `runbot-mcp-wallet ack` does the same without touching the key: run it if you wrote your key file yourself
  (`RUNBOT_WALLET_KEY_FILE`), or when the notice changes version. A paid `quanta_research_call` or
  `quanta_research_pay` without an acknowledgement of the notice in force is refused on your machine
  (`legal_ack_required`, with the full notice and the one command to run); nothing is signed. Free tools and
  `quote_only` are unaffected. `runbot-mcp-wallet status` shows `legal_ack`. This is a reminder, not a
  control: it lives on your machine, and anything that does not go through this plugin's wallet (a direct HTTP
  call to the service) skips it.

## 1.0.8

- The method guide in French: `quanta_guide(section?, lang)` takes `lang="fr"` (default `"en"`; any other value
  reads English). Same sections, same lines, translated; a French line starts "Suggestion :" (method) or
  "Fait moteur :" (checked against the engine's constants, like the English ones). The text ships as
  `quanta_mcp/guide/guide.fr.md`. The legal notice at its head stays the English one until a reviewed French
  text exists.

## 1.0.7

- An optional method guide for agents: the new free tool `quanta_guide(section?)` returns how to build,
  validate, bank and report a strategy, the legal notice at its head. Every line is either "Suggested:" (method)
  or "Engine fact:" (checked against the engine's constants); it names no indicator. Sections: `build`,
  `validate`, `report`, and `expeditions` (account mode only: a research-only server leaves it out). The text
  ships as `quanta_mcp/guide/guide.en.md` (English only for now). One sentence of the connection instructions,
  in both modes, points at it.

## 1.0.6

- A legal notice (interim text, version `mcp-legal-2026-12-10-interim`): not investment advice, no custody of
  your funds or keys, whether you may use the service depends on your jurisdiction (check it is legal where
  you live), you can lose everything you put at risk. Its short form opens the connection instructions in
  both modes and the first-run payment message of `quanta_start`; the new free tool `quanta_legal` returns
  the full text with its version. The text ships as `quanta_mcp/legal/notice.en.md` (English only for now).

## 1.0.5

- `runbot-mcp-wallet set-key --generate` tells you to back up the new key: where it lives, and that losing it
  loses the funds on its address. The key itself is never printed.
- `quanta_start`'s `local_wallet` carries `fund_with`: USDC on Base only (contract
  `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`), no ETH needed, and the address to send it to.
- A settled research job and its receipt carry `explorer_url` (basescan.org on Base, sepolia.basescan.org on
  Base Sepolia); `runbot-mcp-wallet receipts` shows it too.
- When the service has not opened the strategy expert, the answer says "expert.ask is not open yet on this
  service".
- `quanta_bot_trades` describes price-feed gaps (`feed_gaps`, causes `lag`, `reinit`, `down`).
- `quanta_research_call`'s description names `optimize.run`'s inputs (`duration_secs` required, `speed` and
  its premium) and the `contract_feed_indicator_market` refusal, which `strategy.validate` now reports too.
- Packaging ready for PyPI: SPDX license expression, the sdist carries the tests and `constraints.txt`.
  README: `uvx runbot-mcp` first, the git form as fallback; the default registration sets
  `RUNBOT_WALLET_RPC_URL`.

## 1.0.4 and earlier

See the repository history.
