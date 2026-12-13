"""The package stands on its own (#3281 A6): a wheel built from this
directory, offline, carries every module and both entry points, depends on
nothing of the Quanta backend, and the INSTALLED copy — outside the checkout —
boots research-only over stdio. Nothing is published."""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from proc_env import base_env

PKG = Path(__file__).resolve().parents[1]
#: Top-level names of the Runbot backend: none may be imported.
BACKEND_NAMES = ("services", "db", "api", "agents", "platforms", "config", "models", "main")


@pytest.fixture(scope="module")
def wheel(tmp_path_factory) -> Path:
    src = tmp_path_factory.mktemp("src")
    # A copy: an in-tree setuptools build leaves build/ and *.egg-info behind.
    for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE"):
        shutil.copy(PKG / name, src / name)
    shutil.copytree(PKG / "quanta_mcp", src / "quanta_mcp", ignore=shutil.ignore_patterns("__pycache__"))
    out = tmp_path_factory.mktemp("dist")
    p = subprocess.run([sys.executable, "-m", "pip", "wheel", "--quiet", "--disable-pip-version-check", "--no-deps",
                        "--no-build-isolation", "--no-index", "-w", str(out), str(src)],
                       capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stdout + p.stderr
    wheels = list(out.glob("runbot_mcp-*.whl"))
    assert len(wheels) == 1
    return wheels[0]


@pytest.fixture(scope="module")
def installed(wheel, tmp_path_factory) -> Path:
    target = tmp_path_factory.mktemp("site")
    p = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-deps",
                        "--no-index", "--target", str(target), str(wheel)], capture_output=True, text=True,
                       timeout=300)
    assert p.returncode == 0, p.stdout + p.stderr
    return target


def _dist_file(wheel: Path, name: str) -> str:
    with zipfile.ZipFile(wheel) as z:
        member = next(n for n in z.namelist() if n.endswith(f".dist-info/{name}"))
        return z.read(member).decode()


def test_the_wheel_carries_every_module_and_no_test(wheel):
    with zipfile.ZipFile(wheel) as z:
        names = set(z.namelist())
    modules = {f"quanta_mcp/{p.name}" for p in (PKG / "quanta_mcp").glob("*.py")}
    assert modules <= names
    assert not any(n.startswith("tests/") for n in names)
    assert any(n.endswith("LICENSE") and ".dist-info/" in n for n in names)  # Apache-2.0 ships with the wheel
    # #3389 A1: the legal notice texts are package data, read at import.
    assert "quanta_mcp/legal/notice.en.md" in names
    assert "quanta_mcp/guide/guide.en.md" in names  # #3389 C1
    assert "quanta_mcp/guide/guide.fr.md" in names  # #3389 C2


def test_the_wheel_metadata_and_entry_points(wheel):
    meta = Parser().parsestr(_dist_file(wheel, "METADATA"))
    assert meta["Name"] == "runbot-mcp" and meta["Version"] == "1.0.10"
    assert "Apache-2.0" in (meta.get("License") or meta.get("License-Expression") or "")
    urls = meta.get_all("Project-URL") or []
    assert "Homepage, https://github.com/runbot-io/runbot-mcp" in urls
    assert "Issues, https://github.com/runbot-io/runbot-mcp/issues" in urls
    assert meta["Requires-Python"] == ">=3.10"
    assert "research" in meta["Summary"].lower()
    requires = meta.get_all("Requires-Dist") or []
    assert any(r.startswith("mcp") for r in requires) and any(r.startswith("httpx") for r in requires)
    # No dependency on anything of the Quanta backend.
    assert not any(r.split()[0].lower().startswith(("quanta-backend", "runbot")) for r in requires)
    assert meta.get_payload().lstrip().startswith("# runbot-mcp")  # the README is the long description
    entry = configparser.ConfigParser()
    entry.read_string(_dist_file(wheel, "entry_points.txt"))
    assert dict(entry["console_scripts"]) == {"runbot-mcp": "quanta_mcp.server:main",
                                              "runbot-mcp-wallet": "quanta_mcp.wallet:main"}


def test_the_installed_copy_imports_nothing_of_the_backend(installed, tmp_path):
    code = (
        "import sys, os\n"
        "import quanta_mcp.server, quanta_mcp.research, quanta_mcp.wallet, quanta_mcp.limits, quanta_mcp.receipts\n"
        f"assert os.path.realpath(quanta_mcp.server.__file__).startswith(os.path.realpath({str(installed)!r}))\n"
        f"bad = sorted(m for m in sys.modules if m.split('.')[0] in {BACKEND_NAMES!r})\n"
        "print(','.join(bad))\n")
    p = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=120,
                       env={**os.environ, "PYTHONPATH": str(installed)})
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == ""


async def test_the_installed_copy_boots_research_only(installed, tmp_path):
    env = base_env(HOME=tmp_path, PYTHONPATH=installed, RUNBOT_RESEARCH_URL="https://research.example")
    # The console script's own target, run from outside the checkout.
    params = StdioServerParameters(command=sys.executable,
                                   args=["-c", "import sys; from quanta_mcp.server import main; sys.exit(main())"],
                                   env=env, cwd=str(tmp_path))
    with open(tmp_path / "stderr.log", "w") as err:
        async with stdio_client(params, errlog=err) as (read, write):
            async with ClientSession(read, write) as c:
                await c.initialize()
                names = {t.name for t in (await c.list_tools()).tools}
    assert names == {"quanta_start", "quanta_tour", "quanta_research_call", "quanta_research_job",
                     "quanta_research_pay", "quanta_wallet_status", "quanta_legal", "quanta_guide"}
