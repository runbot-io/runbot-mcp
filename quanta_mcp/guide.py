"""The optional method guide for agents (#3389 C1): a text file, not code.

The text lives in ``quanta_mcp/guide/guide.<lang>.md`` (package data; English,
and French since 1.0.8 (#3389 C2) with the same section ids). A section starts with a marker line
``<!-- section: <id> [account] -->`` followed by its ``## `` heading; a section
marked ``account`` needs an account tool (Expeditions) and is left out when
the server runs research-only. A single line ending ``<!-- account -->``
speaks of what only an account has (a strategy id in the app) and is left out
the same way (#3695 m17). Every line of a section starts
``- Suggested:`` or ``- Engine fact:`` (French: ``- Suggestion :`` or
``- Fait moteur :``, :data:`LINE_PREFIXES_BY_LANG`); the backend checks each engine fact
against the constant it states (a test of the engine side, not shipped here).

The legal notice is not copied into the guide: :func:`guide_view` puts the
notice in force (:mod:`quanta_mcp.legal`) at its head. There is no reviewed
French notice yet: a French guide carries the English notice, as
:func:`quanta_mcp.legal.notice_short` serves it for any language it lacks.

Read once, at import: no file is opened per call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from quanta_mcp import __version__, legal

#: The languages shipped; the first is the default.
LANGS: tuple[str, ...] = ("en", "fr")

GUIDE_DIR = Path(__file__).resolve().parent / "guide"

#: The two prefixes a section line may carry, per language (suggestion, engine fact).
LINE_PREFIXES_BY_LANG: dict[str, tuple[str, str]] = {
    "en": ("- Suggested:", "- Engine fact:"),
    "fr": ("- Suggestion :", "- Fait moteur :"),
}

#: The English prefixes (the default language).
LINE_PREFIXES: tuple[str, ...] = LINE_PREFIXES_BY_LANG["en"]

_MARKER = re.compile(r"^<!--\s*section:\s*([a-z][a-z0-9_-]*)((?:\s+[a-z]+)*)\s*-->\s*$")
_COMMENT = re.compile(r"<!--.*?-->\s*\n?", re.DOTALL)
#: #3695 m17: the flag that ends an account-only line.
_LINE_FLAG = re.compile(r"\s*<!--\s*account\s*-->\s*$")


@dataclass(frozen=True)
class Section:
    id: str
    account_only: bool
    text: str  # markdown, comments removed: the heading then its lines
    research_text: str = ""  # the same without the account-only lines (#3695 m17)


@dataclass(frozen=True)
class Guide:
    intro: str
    sections: tuple[Section, ...]


def _strip(text: str) -> str:
    return _COMMENT.sub("", text).strip()


def parse(raw: str, lang: str = "en") -> Guide:
    """Split a guide file into its intro and sections. Raises ``RuntimeError``
    on a malformed file (no section, a section without its heading, a line
    without one of the language's :data:`LINE_PREFIXES_BY_LANG`, an unknown
    marker flag)."""
    prefixes = LINE_PREFIXES_BY_LANG[lang]
    intro_lines: list[str] = []
    sections: list[tuple[str, bool, list[str]]] = []
    for line in raw.splitlines():
        marker = _MARKER.match(line)
        if marker:
            flags = marker.group(2).split()
            if any(f != "account" for f in flags):
                raise RuntimeError(f"guide: unknown section flag in {line!r}")
            sections.append((marker.group(1), "account" in flags, []))
        elif sections:
            sections[-1][2].append(line)
        else:
            intro_lines.append(line)
    if not sections:
        raise RuntimeError("guide: no section")
    out = []
    for sid, account_only, lines in sections:
        flagged = [bool(_LINE_FLAG.search(line)) for line in lines]
        if any(f and not line.startswith(prefixes) for f, line in zip(flagged, lines)):
            raise RuntimeError(f"guide: section {sid} flags a line that is not a Suggested or Engine fact line")
        lines = [_LINE_FLAG.sub("", line) for line in lines]
        body = _strip("\n".join(lines))
        rows = [r for r in body.splitlines() if r.strip()]
        if not rows or not rows[0].startswith("## "):
            raise RuntimeError(f"guide: section {sid} has no heading")
        bad = [r for r in rows[1:] if not r.startswith(prefixes)]
        if bad:
            raise RuntimeError(f"guide: section {sid} has a line that is neither Suggested nor Engine fact: {bad[0]!r}")
        research = _strip("\n".join(line for line, f in zip(lines, flagged) if not f))
        if len([r for r in research.splitlines() if r.strip()]) < 2:
            raise RuntimeError(f"guide: section {sid} has no line left in research-only mode")
        out.append(Section(sid, account_only, body, research))
    ids = [s.id for s in out]
    if len(set(ids)) != len(ids):
        raise RuntimeError("guide: duplicate section id")
    return Guide(_strip("\n".join(intro_lines)), tuple(out))


def _load(lang: str) -> Guide:
    return parse((GUIDE_DIR / f"guide.{lang}.md").read_text(encoding="utf-8"), lang)


_GUIDES: dict[str, Guide] = {lang: _load(lang) for lang in LANGS}
if len({tuple(s.id for s in g.sections) for g in _GUIDES.values()}) != 1:
    raise RuntimeError("guide: the languages do not have the same sections")


def _lang(lang: Optional[str]) -> str:
    return lang if lang in _GUIDES else LANGS[0]


def section_ids(*, research_only: bool = False, lang: Optional[str] = "en") -> list[str]:
    """The sections served in this mode, in file order."""
    guide = _GUIDES[_lang(lang)]
    return [s.id for s in guide.sections if not (research_only and s.account_only)]


def guide_view(section: Optional[str] = None, *, research_only: bool = False, lang: Optional[str] = "en") -> dict:
    """What ``quanta_guide`` returns: the legal notice first, then the whole
    guide or one section. An unknown section (or an account-only one on a
    research-only server) answers ``unknown_section`` with the sections served.
    An unknown language reads English."""
    used = _lang(lang)
    guide = _GUIDES[used]
    served = [s for s in guide.sections if not (research_only and s.account_only)]
    ids = [s.id for s in served]
    head = {"version": __version__, "lang": used,
            "legal": {"version": legal.NOTICE_VERSION, "notice": legal.notice_short(used)}}
    if section is not None and section not in ids:
        return {**head, "error": "unknown_section", "code": "unknown_section", "section": section, "sections": ids}
    chosen = served if section is None else [s for s in served if s.id == section]
    parts = ([guide.intro] if section is None else []) + [s.research_text if research_only else s.text
                                                           for s in chosen]
    return {**head, "sections": ids, "text": "\n\n".join(parts)}


GUIDE_DESCRIPTION = (
    "Free, no wallet, no token: an OPTIONAL method guide for building, validating and reporting a strategy "
    "(suggestions, and engine facts such as the optimization lengths), with the legal notice at its head. "
    "lang: \"en\" (default) or \"fr\" (French). section (optional) returns one part; the answer lists the "
    "sections. Nothing in it is mandatory, and it names no indicator.")

#: The one sentence of the connection instructions (both modes) that points at it.
INSTRUCTIONS_SENTENCE = (
    " An optional method guide (how to build, validate and report a strategy) is free: quanta_guide.")


def register(server, *, research_only: bool = False) -> None:
    """Add the free ``quanta_guide`` tool to an MCP server."""
    from quanta_mcp.annotations import LOCAL_READ  # #3695 n10

    @server.tool(description=GUIDE_DESCRIPTION, annotations=LOCAL_READ)
    async def quanta_guide(section: Optional[str] = None, lang: str = "en") -> dict:
        return guide_view(section, research_only=research_only, lang=lang)


__all__ = [
    "GUIDE_DESCRIPTION",
    "INSTRUCTIONS_SENTENCE",
    "LANGS",
    "LINE_PREFIXES",
    "LINE_PREFIXES_BY_LANG",
    "guide_view",
    "parse",
    "register",
    "section_ids",
]
