"""Private files on the user's machine: one atomic writer, one permission check.

Both work the same on Linux, macOS and Windows (#3423 B1, G5).

**Writing** (:func:`write_private`): the text goes to a temporary file in the
target's own directory, is flushed to disk, and replaces the target in one
``os.replace``. The temporary file is created by ``tempfile.mkstemp``, which
opens it readable and writable by its creator only on POSIX. ``os.fchmod``
then pins mode 0600 where it exists; Windows has no ``os.fchmod`` before
Python 3.13, and there the file takes the ACL of its directory (the user's
profile), which is what keeps it private. The descriptor is always CLOSED
before the file is replaced or removed: Windows refuses to delete or replace
an open file, and that refusal (a ``PermissionError``) used to hide the real
error and leave a ``.tmp`` file behind. On any failure the temporary file is
removed and the original error is raised.

**Checking** (:func:`readable_by_others`): on POSIX a secret file (the wallet
key file, the A2A token file) is refused when any group or other bit is set.
On Windows the POSIX bits say nothing: ``os.stat`` builds ``st_mode`` from the
read-only attribute alone, so every writable file reports ``0o666`` whoever
can read it. Access there is an ACL, which Python's standard library does not
read, so the check is not applied rather than refusing every file. A file in
the user's profile is private to that user by the default ACL.
"""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Union

#: Whether ``st_mode`` carries real group/other permission bits on this OS.
#: A module constant so a test can play the Windows rule on a POSIX box.
POSIX_PERMISSIONS = os.name != "nt"

PRIVATE_MODE = 0o600


def write_private(path: Union[str, Path], text: str, *, prefix: str = ".tmp-") -> None:
    """Write ``text`` (UTF-8, ``\\n`` line ends) to ``path`` atomically, readable
    by the user only. Leaves no temporary file, on success or on failure."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
    try:
        try:
            fchmod = getattr(os, "fchmod", None)  # absent on Windows before Python 3.13
            if fchmod is not None:
                fchmod(fd, PRIVATE_MODE)
            f = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except BaseException:
            os.close(fd)
            raise
        with f:  # closed before the replace (Windows cannot replace an open file)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass  # already gone, or not removable: the original error is the one to report
        raise


def readable_by_others(st: os.stat_result) -> bool:
    """True when a POSIX ``st`` grants any group or other permission. Always
    False on Windows, whose ``st_mode`` carries no such bits (module docstring)."""
    return POSIX_PERMISSIONS and bool(stat.S_IMODE(st.st_mode) & 0o077)


__all__ = ["POSIX_PERMISSIONS", "PRIVATE_MODE", "readable_by_others", "write_private"]
