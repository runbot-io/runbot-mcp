"""MCP Registry listing (#3528): ``server.json`` and ``REGISTRY.md`` follow the
plugin. Nothing here calls a registry or PyPI: publishing is an operator gesture.

* ``server.json`` versions (top level and the PyPI package) equal the
  ``pyproject.toml`` version, and its name is the one the README's
  ``mcp-name:`` marker declares (the registry checks that marker on PyPI);
* it validates against the registry's JSON schema, pinned in
  ``tests/fixtures/server.schema.2025-12-11.json``;
* every env var it lists is one the plugin reads, and is documented;
* ``REGISTRY.md`` lists exactly the tools the research-only server registers
  (the mode the listing installs), each marked free, paid or per skill.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from mcp_compat import Client

from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import ResearchDoor
from quanta_mcp.server import build_research_server
from quanta_mcp.wallet import KeyStore, Wallet

PKG = Path(__file__).resolve().parents[1]
SCHEMA = Path(__file__).resolve().parent / "fixtures" / "server.schema.2025-12-11.json"


def _server_json() -> dict:
    return json.loads((PKG / "server.json").read_text(encoding="utf-8"))


def _pyproject_version() -> str:
    # A regex, not tomllib: the package supports Python 3.10.
    text = (PKG / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"$', text, re.MULTILINE)
    assert match, "no version in pyproject.toml"
    return match.group(1)


def _pypi_package(doc: dict) -> dict:
    packages = [p for p in doc["packages"] if p["registryType"] == "pypi"]
    assert len(packages) == 1
    return packages[0]


def test_server_json_version_is_the_pyproject_version():
    doc = _server_json()
    version = _pyproject_version()
    assert doc["version"] == version
    package = _pypi_package(doc)
    assert package["version"] == version
    assert package["identifier"] == "runbot-mcp"
    assert package["transport"] == {"type": "stdio"}


def test_readme_carries_the_mcp_name_marker_of_server_json():
    readme = (PKG / "README.md").read_text(encoding="utf-8")
    names = re.findall(r"mcp-name:\s*(\S+?)(?:\s|-->)", readme)
    assert names == [_server_json()["name"]]


def test_server_json_validates_against_the_registry_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    doc = _server_json()
    assert doc["$schema"] == schema["$id"]
    jsonschema.Draft7Validator(schema, format_checker=jsonschema.FormatChecker()).validate(doc)


def test_listed_env_vars_are_read_by_the_plugin_and_documented():
    source = "\n".join(p.read_text(encoding="utf-8") for p in (PKG / "quanta_mcp").glob("*.py"))
    readme = (PKG / "README.md").read_text(encoding="utf-8")
    for var in _pypi_package(_server_json())["environmentVariables"]:
        name = var["name"]
        assert name.startswith("RUNBOT_")
        assert f'"{name.removeprefix("RUNBOT_")}"' in source, name
        assert f"`{name}`" in readme, name
        # The account door is private beta: never part of the listing.
        assert not name.startswith("RUNBOT_A2A_"), name


def _registry_rows() -> dict[str, str]:
    text = (PKG / "REGISTRY.md").read_text(encoding="utf-8")
    section = text.split("## Tools", 1)[1]
    return {m.group(1): m.group(2).strip() for m in re.finditer(r"^\| `(quanta_\w+)` \| ([^|]+) \|", section, re.MULTILINE)}


async def test_registry_md_lists_every_research_only_tool(tmp_path):
    receipts = ReceiptStore(tmp_path / "receipts")
    door = ResearchDoor("https://research.example", Wallet(KeyStore(tmp_path / "wallet.key")),
                        Budget(Limits.from_env({}), receipts.spent_since), receipts)
    async with Client(build_research_server(door)) as c:
        tools = {t.name for t in (await c.list_tools()).tools}
    rows = _registry_rows()
    assert set(rows) == tools
    for name, price in rows.items():
        assert price in {"free", "paid", "per skill"}, name
