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
