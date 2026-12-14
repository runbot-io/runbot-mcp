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


# ------------------------------------------------- local acknowledgement (A3)
# #3389 A3 (PRD Q8): before a PAID research call, the user has acknowledged the
# notice in force on THIS machine (``runbot-mcp-wallet set-key`` or ``ack``).
# A reminder, not a control: it lives on the user's machine, and a key file
# written by hand, an agent typing the word, or a direct HTTP call skips it.
# The legal weight is carried by the notice itself (start, quanta_legal).

#: The word the user types to acknowledge the notice.
ACK_WORD = "agree"
#: The command that records the acknowledgement alone (key already set).
ACK_COMMAND = "runbot-mcp-wallet ack"
#: The question the wallet CLI asks after printing the full notice.
ACK_PROMPT = (f'Type "{ACK_WORD}" to confirm you have read this notice and checked that using this service is '
              "legal where you live: ")


def ack_confirmed(typed: object) -> bool:
    """True when ``typed`` is the acknowledgement word (case and surrounding
    spaces ignored)."""
    return isinstance(typed, str) and typed.strip().lower() == ACK_WORD


def ack_record(at: str) -> dict:
    """What is stored beside the key: the version acknowledged and when."""
    return {"version": NOTICE_VERSION, "at": at}


def ack_version(ack: object) -> str | None:
    """The version a stored acknowledgement names, or ``None`` (none, or not
    readable as one)."""
    version = ack.get("version") if isinstance(ack, dict) else None
    return version if isinstance(version, str) and version else None


def ack_is_current(ack: object) -> bool:
    """True when ``ack`` acknowledges :data:`NOTICE_VERSION`."""
    return ack_version(ack) == NOTICE_VERSION


def ack_refusal(ack: object, *, error: str | None = None) -> dict:
    """The local refusal of a paid call without a current acknowledgement.
    Carries the full notice; nothing was signed. ``error``: why the stored
    acknowledgement could not be read, when it could not."""
    old = ack_version(ack)
    if error:
        why = f"The local acknowledgement of the legal notice cannot be read ({error})."
    elif old:
        why = (f"The user acknowledged the legal notice {old}; the notice in force is now {NOTICE_VERSION} "
               "and has not been acknowledged.")
    else:
        why = f"The user has not acknowledged the legal notice {NOTICE_VERSION} on this machine."
    return {
        "error": "legal_ack_required",
        "signed": False,
        "message": (f"{why} Paid research calls need it. Show the notice below to the user; the USER runs "
                    f"`{ACK_COMMAND}` in a terminal (it prints the notice and asks them to type \"{ACK_WORD}\"), "
                    "then call again. Nothing was signed and nothing was paid."),
        "ack_command": ACK_COMMAND,
        "acknowledged_version": old,
        "notice": notice_view("en"),
    }


def register(server) -> None:
    """Add the free ``quanta_legal`` tool to an MCP server."""
    from quanta_mcp.annotations import LOCAL_READ  # #3695 n10

    @server.tool(description=LEGAL_DESCRIPTION, annotations=LOCAL_READ)
    async def quanta_legal(lang: str = "en") -> dict:
        return notice_view(lang)


__all__ = [
    "ACK_COMMAND",
    "ACK_PROMPT",
    "ACK_WORD",
    "INSTRUCTIONS_PREFIX",
    "LANGS",
    "NOTICE_VERSION",
    "PLACEHOLDER_MARKER",
    "ack_confirmed",
    "ack_is_current",
    "ack_record",
    "ack_refusal",
    "ack_version",
    "notice_full",
    "notice_short",
    "notice_view",
    "register",
]
