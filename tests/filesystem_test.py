"""
Copyright (C) 2026 Cisco Systems, Inc. and/or its affiliates. All rights reserved.

Tests for cross-platform filesystem helpers.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
"""

import os
import stat
from unittest.mock import Mock, patch

import pytest

from mussels.mussels import Mussels
from mussels.utils.filesystem import _remove_readonly, remove_tree


def test_clean_all_removes_readonly_cookbook_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data_dir = tmp_path / "mussels-data"
    mussels = Mussels(data_dir=str(data_dir))
    pack = data_dir / "cookbooks" / "example" / ".git" / "objects" / "pack" / "example.pack"
    pack.parent.mkdir(parents=True)
    pack.write_bytes(b"read-only fixture")
    pack.chmod(stat.S_IREAD)

    try:
        mussels.clean_all()
        assert not data_dir.exists()
    finally:
        if pack.exists():
            pack.chmod(stat.S_IREAD | stat.S_IWRITE)
        mussels.filehandler.close()
        if mussels.filehandler in mussels.logger.handlers:
            mussels.logger.removeHandler(mussels.filehandler)


@patch("mussels.utils.filesystem.shutil.rmtree")
def test_remove_tree_uses_readonly_handler(rmtree):
    remove_tree("example")

    rmtree.assert_called_once_with("example", onerror=_remove_readonly)


@patch("mussels.utils.filesystem.platform.system", return_value="Windows")
@patch("mussels.utils.filesystem.os.chmod")
@patch("mussels.utils.filesystem.os.lstat")
@patch("mussels.utils.filesystem.os.unlink")
def test_remove_readonly_retries_on_windows(unlink, path_stat, chmod, system):
    path_stat.return_value.st_mode = stat.S_IREAD
    error = PermissionError("read-only")

    _remove_readonly(unlink, "example", (PermissionError, error, None))

    chmod.assert_called_once_with("example", stat.S_IREAD | stat.S_IWRITE)
    unlink.assert_called_once_with("example")


@patch("mussels.utils.filesystem.platform.system", return_value="Windows")
@patch("mussels.utils.filesystem.os.chmod")
@patch("mussels.utils.filesystem.os.lstat")
def test_remove_readonly_preserves_writable_entry_error(path_stat, chmod, system):
    path_stat.return_value.st_mode = stat.S_IWRITE
    error = PermissionError("access denied")

    with pytest.raises(PermissionError) as raised:
        _remove_readonly(os.unlink, "example", (PermissionError, error, None))

    assert raised.value is error
    chmod.assert_not_called()


@patch("mussels.utils.filesystem.platform.system", return_value="Windows")
@patch("mussels.utils.filesystem.os.chmod")
@patch("mussels.utils.filesystem.os.lstat")
def test_remove_readonly_does_not_chmod_symlink_target(path_lstat, chmod, system):
    path_lstat.return_value.st_mode = stat.S_IFLNK | stat.S_IREAD
    error = PermissionError("access denied")

    with pytest.raises(PermissionError) as raised:
        _remove_readonly(os.unlink, "example-link", (PermissionError, error, None))

    assert raised.value is error
    path_lstat.assert_called_once_with("example-link")
    chmod.assert_not_called()


@patch("mussels.utils.filesystem.platform.system", return_value="Windows")
@patch("mussels.utils.filesystem.os.chmod")
@patch("mussels.utils.filesystem.os.lstat")
def test_remove_readonly_preserves_scandir_error(path_stat, chmod, system):
    error = PermissionError("scan denied")

    with pytest.raises(PermissionError) as raised:
        _remove_readonly(os.scandir, "example", (PermissionError, error, None))

    assert raised.value is error
    path_stat.assert_not_called()
    chmod.assert_not_called()


@patch("mussels.utils.filesystem.platform.system", return_value="Linux")
def test_remove_readonly_preserves_posix_error(system):
    error = PermissionError("permission denied")

    with pytest.raises(PermissionError) as raised:
        _remove_readonly(Mock(), "example", (PermissionError, error, None))

    assert raised.value is error


@patch("mussels.utils.filesystem.platform.system", return_value="Windows")
def test_remove_readonly_preserves_other_windows_errors(system):
    error = OSError("file is busy")

    with pytest.raises(OSError) as raised:
        _remove_readonly(Mock(), "example", (OSError, error, None))

    assert raised.value is error
