"""#3423 B1 + G5: the private atomic writer and the permission check behave on
Windows. Windows is played on a POSIX box: ``os.fchmod`` removed (it does not
exist there before Python 3.13), and ``os.replace`` / ``os.unlink`` refusing a
file that is still open (what Windows does, with a ``PermissionError``)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fake_door import TOKEN
from quanta_mcp import files
from quanta_mcp.client import ConfigError, read_token
from quanta_mcp.receipts import ReceiptError, ReceiptStore
from quanta_mcp.wallet import KeyStore, WalletError

KEY = "ab" * 32


@pytest.fixture
def windows_io(monkeypatch):
    """No ``os.fchmod``, and replace/unlink refuse a file whose handle is open."""
    monkeypatch.delattr(os, "fchmod", raising=False)
    opened: list = []
    real_fdopen, real_replace, real_unlink = os.fdopen, os.replace, os.unlink

    def fdopen(fd, *a, **kw):
        f = real_fdopen(fd, *a, **kw)
        opened.append(f)
        return f

    def _refuse_if_open(path):
        if any(not f.closed for f in opened):
            raise PermissionError(13, "The process cannot access the file because it is being used", str(path))

    def replace(src, dst):
        _refuse_if_open(src)
        real_replace(src, dst)

    def unlink(path):
        _refuse_if_open(path)
        real_unlink(path)

    monkeypatch.setattr(os, "fdopen", fdopen)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "unlink", unlink)
    return opened


def _leftovers(d: Path) -> list[str]:
    return sorted(p.name for p in d.iterdir() if p.name.endswith(".tmp"))


def test_write_private_without_fchmod_writes_and_leaves_no_temp(tmp_path, windows_io):
    target = tmp_path / "secret.txt"
    files.write_private(target, "line\n", prefix=".x-")
    assert target.read_bytes() == b"line\n"  # \n kept, never \r\n
    assert _leftovers(tmp_path) == []
    assert windows_io and all(f.closed for f in windows_io)


def test_write_private_sets_mode_600_where_fchmod_exists(tmp_path):
    if not hasattr(os, "fchmod"):
        pytest.skip("no os.fchmod on this platform")
    target = tmp_path / "secret.txt"
    files.write_private(target, "x")
    assert target.stat().st_mode & 0o777 == 0o600


def test_a_failed_replace_raises_the_real_error_and_leaves_no_temp(tmp_path, windows_io, monkeypatch):
    def broken_replace(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", broken_replace)
    target = tmp_path / "secret.txt"
    target.write_text("old")
    with pytest.raises(OSError) as info:
        files.write_private(target, "new")
    assert info.value.errno == 28  # the real cause, not a PermissionError from the cleanup
    assert target.read_text() == "old"
    assert _leftovers(tmp_path) == []


def test_a_failed_write_closes_before_cleanup(tmp_path, windows_io, monkeypatch):
    def broken_fsync(fd):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(os, "fsync", broken_fsync)
    with pytest.raises(OSError) as info:
        files.write_private(tmp_path / "secret.txt", "new")
    assert info.value.errno == 5
    assert not isinstance(info.value, PermissionError)
    assert _leftovers(tmp_path) == []


def test_a_receipt_is_written_without_fchmod(tmp_path, windows_io):
    store = ReceiptStore(tmp_path / "receipts")
    receipt = store.create(tool="backtest.run", resource="/research/skills/backtest.run", scheme="exact",
                           network="eip155:84532", asset="0x" + "0" * 40, pay_to="0x" + "1" * 40,
                           amount_atomic=20_000, valid_before=2_000_000_000)
    store.update(receipt, state="authorised", job_id="rj_x")
    [saved] = store.all()
    assert saved["state"] == "authorised" and saved["receipt_id"] == receipt["receipt_id"]
    assert _leftovers(tmp_path / "receipts") == []


def test_a_receipt_that_cannot_be_written_names_the_real_error(tmp_path, windows_io, monkeypatch):
    def broken_replace(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", broken_replace)
    store = ReceiptStore(tmp_path / "receipts")
    with pytest.raises(ReceiptError, match=r"\(OSError\)"):
        store.create(tool="t", resource="/r", scheme="exact", network="eip155:84532", asset="0x" + "0" * 40,
                     pay_to="0x" + "1" * 40, amount_atomic=1, valid_before=1)
    assert _leftovers(tmp_path / "receipts") == []


def test_the_key_file_is_stored_without_fchmod(tmp_path, windows_io, monkeypatch):
    monkeypatch.setattr(files, "POSIX_PERMISSIONS", False)
    p = tmp_path / "wallet.key"
    KeyStore(p).store(KEY)
    assert KeyStore(p).load() == KEY
    assert _leftovers(tmp_path) == []


# ------------------------------------------------------------------ G5: the check

def test_on_windows_a_0o666_key_file_is_read(tmp_path, monkeypatch):
    p = tmp_path / "wallet.key"
    p.write_text(KEY + "\n")
    os.chmod(p, 0o666)
    monkeypatch.setattr(files, "POSIX_PERMISSIONS", False)
    assert KeyStore(p).load() == KEY


def test_on_windows_a_0o666_token_file_is_read(tmp_path, monkeypatch):
    p = tmp_path / "quanta.token"
    p.write_text(TOKEN + "\n")
    os.chmod(p, 0o666)
    monkeypatch.setattr(files, "POSIX_PERMISSIONS", False)
    assert read_token(p) == TOKEN


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_on_posix_the_check_is_unchanged(tmp_path):
    key, token = tmp_path / "wallet.key", tmp_path / "quanta.token"
    key.write_text(KEY)
    token.write_text(TOKEN)
    for mode in (0o644, 0o640, 0o604, 0o660, 0o666):
        os.chmod(key, mode)
        os.chmod(token, mode)
        with pytest.raises(WalletError, match="chmod 600"):
            KeyStore(key).load()
        with pytest.raises(ConfigError, match="mode 600"):
            read_token(token)
    os.chmod(key, 0o600)
    os.chmod(token, 0o600)
    assert KeyStore(key).load() == KEY and read_token(token) == TOKEN


def test_posix_permissions_follow_the_os():
    assert files.POSIX_PERMISSIONS is (os.name != "nt")
