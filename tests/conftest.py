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
