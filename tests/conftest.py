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
