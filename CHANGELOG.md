# Changelog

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
