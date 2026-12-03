# Contributing to runbot-mcp

Thank you for helping. `runbot-mcp` is Runbot's official MCP server; issues and
pull requests are welcome.

## Security

**Do not report security issues in public issues or pull requests.** Write to
**contact@runbot.io** with:

- what an attacker can do, and under which conditions;
- the steps or a proof of concept;
- the version (or commit) affected.

We acknowledge a report as soon as we can and keep you informed until it is
fixed. Please give us reasonable time to release a fix before any disclosure.

Areas we care about most: anything that could sign a payment the user's settings
do not allow, leak the wallet key or a token (into a log, a tool result, an error
or a receipt), reach a URL other than the configured service, or pay on a network
or in an asset other than USDC on Base / Base Sepolia.

## Issues

- **Bug:** use the *Bug report* template. Include versions and the tool result.
- **Feature:** use the *Feature request* template and describe the task first.
- Never paste a private key, a seed phrase, a token, a payment header or a
  signature in an issue.

## Pull requests

1. Fork, then create a branch from `main`.
2. Set up and run the tests:
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -c constraints.txt -e '.[test]'
   .venv/bin/python -m pytest
   ```
   The package supports both MCP SDK majors: also run the suite once with
   `pip install 'mcp>=1.29.1,<2'` before you open the pull request.
3. Add a test for any change of behaviour, especially around payments, limits,
   key storage and URL handling.
4. Keep the plugin standalone: it must not import anything outside this package
   and its declared dependencies.
5. Open the pull request with a short description of what changes and why.

By contributing, you agree that your contribution is licensed under the
Apache License 2.0 (see `LICENSE`), as stated in section 5 of that license.
