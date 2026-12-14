import importlib.util
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_door import TOKEN  # noqa: E402


@pytest.fixture
def token_file(tmp_path):
    p = tmp_path / "quanta.token"
    p.write_text(TOKEN + "\n")
    os.chmod(p, 0o600)
    return p


#: #3695 n9: the x402 signer is a default dependency, absent from an interpreter
#: that did not install this package's extras (e.g. Runbot's backend venv).
SIGNER_MISSING = importlib.util.find_spec("x402") is None
SIGNER_SKIP_REASON = ("the x402 signer is not installed in this interpreter: "
                      "pip install -c constraints.txt -e '.[test]' (README, Develop)")


@pytest.fixture(autouse=True)
def _skip_without_the_signer(monkeypatch):
    """#3695 n9: a test that reaches the signer is SKIPPED, with the reason,
    where x402 is missing, instead of failing on a ``wallet_unavailable``
    answer. Only the tests that sign are skipped; the rest still run."""
    if SIGNER_MISSING:
        from quanta_mcp.wallet import Wallet

        def _no_signer(*args, **kwargs):
            pytest.skip(SIGNER_SKIP_REASON)

        monkeypatch.setattr(Wallet, "sign", _no_signer)


@pytest.fixture(autouse=True)
def _legal_ack_assumed(monkeypatch):
    """#3389 A3: the local legal acknowledgement is tested in test_legal_ack.py,
    which turns it back on; every other test pays as an acknowledged user."""
    from quanta_mcp.research import ResearchDoor
    monkeypatch.setattr(ResearchDoor, "require_legal_ack", False)


@pytest.fixture(autouse=True)
def _cli_at_a_terminal(monkeypatch):
    """#3694 m5: ``ack`` / ``set-key`` refuse a stdin that is not a terminal,
    and pytest's stdin never is one. Every CLI test types at a terminal; the
    refusal itself is tested in test_payment_safety_3694.py."""
    from quanta_mcp import wallet
    monkeypatch.setattr(wallet, "_stdin_is_terminal", lambda: True)
