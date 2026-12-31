"""Windows ACL integration tests (#80).

Tests that runtime directories and files are created with owner-only permissions
on Windows, and that broad access is detected and rejected. Skipped on
non-Windows platforms.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from photoproof.core.security.windows.acl import (
    apply_owner_only_acl,
    check_acl_for_other_principals,
    clear_file_read_only,
    get_current_username,
    is_windows,
    make_file_read_only,
    other_principals,
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="requires Windows security APIs")


@pytest.mark.skipif(not is_windows(), reason="requires Windows")
def test_apply_owner_only_acl(tmp_path: Path) -> None:
    """apply_owner_only_acl removes inheritance and grants only the current user."""
    directory = tmp_path / "runtime"
    directory.mkdir()

    apply_owner_only_acl(str(directory))

    username = get_current_username()
    assert username, "could not determine current Windows username"

    # No principals other than the owner, SYSTEM, Administrators or OWNER RIGHTS.
    offenders = other_principals(str(directory))
    assert offenders == (), f"unexpected principals: {offenders}"

    # check_acl_for_other_principals returns False for an owner-only directory.
    assert not check_acl_for_other_principals(str(directory))


@pytest.mark.skipif(not is_windows(), reason="requires Windows")
def test_check_acl_detects_broad_access(tmp_path: Path) -> None:
    """check_acl_for_other_principals detects Everyone/broad access."""
    directory = tmp_path / "runtime"
    directory.mkdir()

    apply_owner_only_acl(str(directory))

    # Grant Everyone read access.
    import subprocess

    system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    icacls = os.path.join(system_root, "System32", "icacls.exe")
    subprocess.run(
        [icacls, str(directory), "/grant:r", "*S-1-1-0:R"],
        shell=False,
        check=True,
        capture_output=True,
    )

    offenders = other_principals(str(directory))
    assert offenders, "expected Everyone to be detected as an offender"
    assert check_acl_for_other_principals(str(directory)) is True


@pytest.mark.skipif(not is_windows(), reason="requires Windows")
def test_make_file_read_only(tmp_path: Path) -> None:
    """make_file_read_only sets the readonly attribute; clear removes it."""
    path = tmp_path / "readonly.txt"
    path.write_bytes(b"evidence")

    make_file_read_only(str(path))

    # File should be read-only now.
    import ctypes

    kernel32 = ctypes.windll.kernel32
    INVALID = 0xFFFFFFFF
    readonly = 0x01
    attrs = kernel32.GetFileAttributesW(str(path))
    assert attrs != INVALID and attrs & readonly

    clear_file_read_only(str(path))

    attrs = kernel32.GetFileAttributesW(str(path))
    assert attrs != INVALID and not (attrs & readonly)


@pytest.mark.skipif(not is_windows(), reason="requires Windows")
def test_storage_dirs_are_owner_only(tmp_path: Path) -> None:
    """Runtime storage directories are created with owner-only ACLs on Windows."""
    from photoproof.core.storage.store import RUNTIME_DIRS, RuntimeStorage

    store = RuntimeStorage(tmp_path / "runtime")
    created = store.ensure_layout()

    assert set(created) == set(RUNTIME_DIRS)

    for name in [store.root, *(store.root / n for n in RUNTIME_DIRS)]:
        offenders = other_principals(str(name))
        assert offenders == (), f"{name} has unexpected principals: {offenders}"
        assert not check_acl_for_other_principals(str(name))

    # Second call is idempotent.
    assert store.ensure_layout() == []
    assert store.insecure_dirs() == []
