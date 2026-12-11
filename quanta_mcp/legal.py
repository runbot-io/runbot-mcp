"""The legal notice of this plugin (#3389 A1): a versioned text, not code.

The text lives in ``quanta_mcp/legal/notice.<lang>.md`` (package data; English
only for now: a language is added by shipping its file and listing it in
:data:`LANGS`, once its translation is reviewed). Each
file starts with ``<!-- notice-version: … -->``, which must equal
:data:`NOTICE_VERSION`; its first ``## `` section is the short notice (a few
sentences, prepended to the connection instructions), the whole body is the
full notice (the free tool ``quanta_legal``). Swapping the text = replace the
files and bump :data:`NOTICE_VERSION`; nothing else changes.

Read once, at import: no file is opened per call.
"""

from __future__ import annotations

import re
from pathlib import Path

#: The notice in force. Bumped with every text change (the files carry it too).
NOTICE_VERSION = "mcp-legal-2026-12-10-interim"

#: The languages shipped; the first is the default. A reviewed translation is
#: added here with its ``notice.<lang>.md`` file.
LANGS: tuple[str, ...] = ("en",)

#: A text still carrying this marker is not publishable
#: (scripts/mcp/publish_runbot_mcp.sh refuses it).
PLACEHOLDER_MARKER = "LEGAL-NOTICE-PLACEHOLDER"

NOTICE_DIR = Path(__file__).resolve().parent / "legal"

_VERSION_LINE = re.compile(r"^<!--\s*notice-version:\s*(\S+)\s*-->\s*$")


def _load(lang: str) -> tuple[str, str]:
    """``(short, full)`` of one language's file. Raises ``RuntimeError`` when
    the file's version is not :data:`NOTICE_VERSION` (a half-swapped text)."""
    lines = (NOTICE_DIR / f"notice.{lang}.md").read_text(encoding="utf-8").splitlines()
    head = _VERSION_LINE.match(lines[0]) if lines else None
    if head is None or head.group(1) != NOTICE_VERSION:
        raise RuntimeError(f"notice.{lang}.md is not version {NOTICE_VERSION}")
    body = "\n".join(lines[1:]).strip()
    sections = re.split(r"^## .*$", body, flags=re.MULTILINE)
    if len(sections) < 2 or not sections[1].strip():
        raise RuntimeError(f"notice.{lang}.md has no short section")
    short = " ".join(sections[1].split())
    return short, body


_TEXTS: dict[str, tuple[str, str]] = {lang: _load(lang) for lang in LANGS}


def _lang(lang: str | None) -> str:
    return lang if lang in _TEXTS else LANGS[0]


def notice_short(lang: str | None = "en") -> str:
    """The short notice, one paragraph (an unknown language reads English)."""
    return _TEXTS[_lang(lang)][0]


def notice_full(lang: str | None = "en") -> str:
    """The whole notice, markdown (an unknown language reads English)."""
    return _TEXTS[_lang(lang)][1]


def notice_view(lang: str | None = "en") -> dict:
    """What ``quanta_legal`` returns."""
    used = _lang(lang)
    return {"version": NOTICE_VERSION, "lang": used, "text": notice_full(used)}


#: The line prepended to the connection instructions of both modes.
INSTRUCTIONS_PREFIX = (
    f"LEGAL NOTICE ({NOTICE_VERSION}), make sure the user has seen it: {notice_short('en')} "
    "quanta_legal returns the full text. ")

LEGAL_DESCRIPTION = (
    "Free, no wallet, no token: the legal notice of this service (not investment advice, no custody, "
    "check it is legal where you live, risk of loss), with its version (in English). "
    "Show it to the user when they ask about the terms or before their first paid call.")


def register(server) -> None:
    """Add the free ``quanta_legal`` tool to an MCP server."""

    @server.tool(description=LEGAL_DESCRIPTION)
    async def quanta_legal(lang: str = "en") -> dict:
        return notice_view(lang)


__all__ = [
    "INSTRUCTIONS_PREFIX",
    "LANGS",
    "NOTICE_VERSION",
    "PLACEHOLDER_MARKER",
    "notice_full",
    "notice_short",
    "notice_view",
    "register",
]
