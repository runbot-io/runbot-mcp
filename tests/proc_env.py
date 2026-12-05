"""The environment a child ``python -m quanta_mcp.server`` gets in the tests.

The tests start the server with a minimal environment (nothing of the
developer's own ``RUNBOT_*`` settings leaks in). On Windows a child Python
cannot even start without ``SYSTEMROOT``, and finds the user's profile through
``USERPROFILE`` / ``APPDATA``: those are carried over there, and only there."""

from __future__ import annotations

import os

_WINDOWS = ("SYSTEMROOT", "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "PATHEXT", "COMSPEC")


def base_env(**extra: object) -> dict:
    env = {"PATH": os.environ.get("PATH", "")}
    if os.name == "nt":
        env.update({k: os.environ[k] for k in _WINDOWS if k in os.environ})
    env.update({k: str(v) for k, v in extra.items()})
    return env
