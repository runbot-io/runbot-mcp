"""Environment settings: ``RUNBOT_*`` names first, ``QUANTA_*`` as fallbacks.

The plugin was first distributed as ``quanta-mcp`` and read ``QUANTA_*``
variables. Since 1.0.0 it is ``runbot-mcp`` and reads ``RUNBOT_<NAME>``; an
existing registration that still sets ``QUANTA_<NAME>`` keeps working. When
both are set, the ``RUNBOT_`` one wins. An empty value counts as unset.
"""

from __future__ import annotations

from typing import Mapping, Optional, Tuple

PREFIX = "RUNBOT_"
LEGACY_PREFIX = "QUANTA_"


def lookup(env: Mapping[str, str], name: str) -> Tuple[str, Optional[str]]:
    """``(variable, value)`` for ``name`` (without prefix). ``variable`` is the
    name actually read (for error messages); ``value`` is ``None`` when unset."""
    for prefix in (PREFIX, LEGACY_PREFIX):
        value = env.get(prefix + name)
        if value is not None and value.strip() != "":
            return prefix + name, value
    return PREFIX + name, None


def setting(env: Mapping[str, str], name: str, default: Optional[str] = None) -> Optional[str]:
    """The value of ``RUNBOT_<name>``, else ``QUANTA_<name>``, else ``default``."""
    value = lookup(env, name)[1]
    return default if value is None else value


def is_set(env: Mapping[str, str], name: str) -> bool:
    return lookup(env, name)[1] is not None


__all__ = ["PREFIX", "LEGACY_PREFIX", "lookup", "setting", "is_set"]
