"""The optional method guide (#3389 C1): a text file served by the free tool
``quanta_guide`` in both modes, the legal notice at its head.

Pinned here: the file's shape (every section line is "Suggested:" or "Engine
fact:"), the lines the PRD requires, the mode filter, the tool's answers.
The engine facts are checked against the engine's constants on the engine
side (not shipped with the plugin), which also runs the banned-token test
(indicator catalogue, the report's banned words).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fake_door import FakeDoor
from mcp_compat import Client
from test_research_only import FakeFreeResearch, _door

from quanta_mcp import guide, legal
from quanta_mcp.client import A2AClient, DoorConfig
from quanta_mcp.server import INSTRUCTIONS, RESEARCH_ONLY_INSTRUCTIONS, build_research_server, build_server

PKG = Path(__file__).resolve().parents[1]
GUIDE_FILE = PKG / "quanta_mcp" / "guide" / "guide.en.md"


def _out(res) -> dict:
    out = res.structured_content if getattr(res, "structured_content", None) is not None \
        else json.loads(res.content[0].text)
    return out.get("result", out) if isinstance(out, dict) and set(out) == {"result"} else out


def _servers(tmp_path, token_file):
    account = build_server(A2AClient(DoorConfig("https://q.example", token_file), transport=FakeDoor().transport()))
    research = build_research_server(_door(tmp_path, FakeFreeResearch()))
    return {"account": account, "research": research}


# ------------------------------------------------------------------ the file

def test_every_section_line_is_a_suggestion_or_an_engine_fact():
    parsed = guide.parse(GUIDE_FILE.read_text(encoding="utf-8"))
    assert [s.id for s in parsed.sections] == ["build", "validate", "report", "expeditions"]
    for section in parsed.sections:
        rows = [r for r in section.text.splitlines() if r.strip()]
        assert rows[0].startswith("## ") and len(rows) > 1, section.id
        for row in rows[1:]:
            assert row.startswith(guide.LINE_PREFIXES), row


@pytest.mark.parametrize("raw,match", [
    ("intro\n", "no section"),
    ("<!-- section: a -->\n- Suggested: x\n", "no heading"),
    ("<!-- section: a -->\n## A\nfree text\n", "neither Suggested nor Engine fact"),
    ("<!-- section: a paid -->\n## A\n- Suggested: x\n", "unknown section flag"),
    ("<!-- section: a -->\n## A\n- Suggested: x\n<!-- section: a -->\n## B\n- Suggested: y\n", "duplicate"),
])
def test_a_malformed_guide_is_refused(raw, match):
    with pytest.raises(RuntimeError, match=match):
        guide.parse(raw)


def test_the_guide_says_it_is_optional_and_carries_the_required_lines():
    text = guide.guide_view()["text"]
    assert "optional" in text and "nothing in it is mandatory" in text
    assert "at a similar ratio prefer the variant that trades more" in text  # PRD MI-9
    notify = [r for r in text.splitlines() if "notify" in r]
    assert len(notify) == 1 and "correlation" in notify[0]  # PRD MI-9
    assert "200 bets a month on GLGL" in text  # PRD MI-10: GLGL counts settled bets
    # Q10: softened — the stake line explains the ratio, never tells to raise the stake.
    stake = [r for r in text.splitlines() if "stake" in r]
    assert stake and all("double" not in r and "triple" not in r and "beats" not in r for r in stake)
    assert any("linearly" in r and "liquidation" in r and "the user's decision" in r for r in stake)
    # C0 (#3501): a copy keeps every parameter — no "re-read the version history" line.
    assert "version history" not in text and "imperfect" not in text


def test_no_partner_name_in_the_guide():
    for lang in guide.LANGS:
        for text in (GUIDE_FILE.read_text(encoding="utf-8"), guide.GUIDE_DESCRIPTION, guide.INSTRUCTIONS_SENTENCE):
            assert "apevsbot" not in text.lower() and "cola larga" not in text.lower()


# --------------------------------------------------------------- the serving

def test_the_legal_notice_heads_the_guide_and_is_not_copied():
    view = guide.guide_view()
    assert view["legal"] == {"version": legal.NOTICE_VERSION, "notice": legal.notice_short("en")}
    assert list(view)[:3] == ["version", "lang", "legal"]
    assert legal.notice_short("en") not in GUIDE_FILE.read_text(encoding="utf-8")  # one source: legal/


def test_research_only_leaves_out_the_account_sections():
    assert guide.section_ids() == ["build", "validate", "report", "expeditions"]
    assert guide.section_ids(research_only=True) == ["build", "validate", "report"]
    research = guide.guide_view(research_only=True)
    assert "Expedition" not in research["text"] and research["sections"] == ["build", "validate", "report"]
    refused = guide.guide_view("expeditions", research_only=True)
    assert refused["error"] == "unknown_section" and refused["sections"] == ["build", "validate", "report"]


def test_both_instruction_strings_point_at_the_guide_once():
    for text in (INSTRUCTIONS, RESEARCH_ONLY_INSTRUCTIONS):
        assert text.count("quanta_guide") == 1 and text.endswith(guide.INSTRUCTIONS_SENTENCE)
        assert text.startswith(legal.INSTRUCTIONS_PREFIX)  # A1: the notice still comes first


@pytest.mark.parametrize("mode", ["account", "research"])
async def test_quanta_guide_answers_in_both_modes(tmp_path, token_file, mode):
    server = _servers(tmp_path, token_file)[mode]
    async with Client(server) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        whole = _out(await c.call_tool("quanta_guide", {}))
        one = _out(await c.call_tool("quanta_guide", {"section": "validate"}))
        unknown = _out(await c.call_tool("quanta_guide", {"section": "nope"}))
    assert "quanta_guide" in names
    sections = ["build", "validate", "report"] + (["expeditions"] if mode == "account" else [])
    assert whole["sections"] == sections and whole["legal"]["version"] == legal.NOTICE_VERSION
    assert whole["text"].startswith("# Method guide") and "## Validate" in whole["text"]
    assert one["text"].startswith("## Validate") and "## Build" not in one["text"]
    assert unknown["error"] == "unknown_section" and unknown["sections"] == sections
    assert "<!--" not in whole["text"]


# ------------------------------------------------------------ French (C2)

GUIDE_FR = PKG / "quanta_mcp" / "guide" / "guide.fr.md"


def test_french_has_the_english_section_ids_and_flags():
    en = guide.parse(GUIDE_FILE.read_text(encoding="utf-8"), "en")
    fr = guide.parse(GUIDE_FR.read_text(encoding="utf-8"), "fr")
    assert [(s.id, s.account_only) for s in fr.sections] == [(s.id, s.account_only) for s in en.sections]
    assert "fr" in guide.LANGS


def test_every_french_line_carries_a_french_prefix():
    suggested, fact = guide.LINE_PREFIXES_BY_LANG["fr"]
    assert (suggested, fact) == ("- Suggestion :", "- Fait moteur :")
    en = guide.parse(GUIDE_FILE.read_text(encoding="utf-8"), "en")
    fr = guide.parse(GUIDE_FR.read_text(encoding="utf-8"), "fr")
    for s_en, s_fr in zip(en.sections, fr.sections):
        rows_en = [r for r in s_en.text.splitlines()[1:] if r.strip()]
        rows_fr = [r for r in s_fr.text.splitlines()[1:] if r.strip()]
        # same lines, same kinds, same order: a translation, not a rewrite
        assert [r.startswith("- Engine fact:") for r in rows_en] == [r.startswith(fact) for r in rows_fr], s_fr.id
        assert all(r.startswith((suggested, fact)) for r in rows_fr)
        assert not any(r.startswith(guide.LINE_PREFIXES) for r in rows_fr)
    with pytest.raises(RuntimeError, match="neither Suggested nor Engine fact"):
        guide.parse("<!-- section: a -->\n## A\n- Suggested: x\n", "fr")


def test_the_french_guide_carries_the_required_lines():
    text = guide.guide_view(lang="fr")["text"]
    assert text.startswith("# Guide de méthode") and "facultatif" in text and "rien n'y est obligatoire" in text
    assert "à ratio similaire, préférez la variante qui trade le plus" in text  # PRD MI-9
    notify = [r for r in text.splitlines() if "prévenez" in r]
    assert len(notify) == 1 and "corrélation" in notify[0]
    assert "200 paris par mois sur GLGL" in text and "300 paris réglés" in text  # GLGL = bets
    stake = [r for r in text.splitlines() if re.search(r"\bmise\b", r)]
    assert len(stake) == 1 and "linéairement" in stake[0] and "liquidation" in stake[0]
    assert "la décision de l'utilisateur" in stake[0]
    assert all(w not in stake[0] for w in ("doubl", "tripl", "bat "))
    # the Q10 flag travels with the line (the comment is stripped when served)
    raw = GUIDE_FR.read_text(encoding="utf-8")
    assert "Pending legal review (#3389 Q10)" in raw and "<!--" not in text


def test_no_french_promise_word_and_no_partner_name():
    lowered = GUIDE_FR.read_text(encoding="utf-8").lower()
    assert not any(w in lowered for w in ("garanti", "prouvé", "sans risque", "profit assuré", "certain de gagner"))
    assert "apevsbot" not in lowered and "cola larga" not in lowered


def test_french_serves_the_english_legal_notice():
    """No reviewed French notice exists: the French guide carries the notice in force, in English."""
    view = guide.guide_view(lang="fr")
    assert view["lang"] == "fr"
    assert view["legal"] == {"version": legal.NOTICE_VERSION, "notice": legal.notice_short("en")}
    assert "fr" not in legal.LANGS


def test_french_research_only_leaves_out_the_account_sections():
    assert guide.section_ids(lang="fr") == ["build", "validate", "report", "expeditions"]
    research = guide.guide_view(research_only=True, lang="fr")
    assert research["sections"] == ["build", "validate", "report"]
    assert "Expédition" not in research["text"] and "Expedition" not in research["text"]
    refused = guide.guide_view("expeditions", research_only=True, lang="fr")
    assert refused["error"] == "unknown_section" and refused["sections"] == ["build", "validate", "report"]


def test_an_unknown_language_reads_english():
    for lang in ("de", "", None, "FR"):
        view = guide.guide_view(lang=lang)
        assert view["lang"] == "en" and view["text"].startswith("# Method guide")


@pytest.mark.parametrize("mode", ["account", "research"])
async def test_quanta_guide_answers_in_french(tmp_path, token_file, mode):
    server = _servers(tmp_path, token_file)[mode]
    async with Client(server) as c:
        whole = _out(await c.call_tool("quanta_guide", {"lang": "fr"}))
        one = _out(await c.call_tool("quanta_guide", {"section": "validate", "lang": "fr"}))
        default = _out(await c.call_tool("quanta_guide", {}))
        other = _out(await c.call_tool("quanta_guide", {"lang": "xx"}))
    sections = ["build", "validate", "report"] + (["expeditions"] if mode == "account" else [])
    assert whole["lang"] == "fr" and whole["sections"] == sections
    assert whole["text"].startswith("# Guide de méthode")
    assert one["text"].startswith("## Valider") and "## Construire" not in one["text"]
    assert default["lang"] == "en" and other["lang"] == "en"
