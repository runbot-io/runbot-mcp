# Changelog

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
