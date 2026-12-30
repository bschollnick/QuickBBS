"""Reading .lnk files. pywin32 is replaced by a stand-in, so these run on every system."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from quickbbs.common import LinkTypeNotSupportedError
from quickbbs.fileindex import FileIndex
from quickbbs.windows_shortcuts import windows_shortcut_targets

pytestmark = pytest.mark.api


class ComError(Exception):
    """Stands in for pythoncom.com_error."""


@pytest.fixture(name="link")
def fixture_link(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Install a stand-in for pywin32 and return its shell link object."""
    link = MagicMock()
    pythoncom = MagicMock(com_error=ComError)
    pythoncom.CoCreateInstance.return_value = link
    shell = SimpleNamespace(CLSID_ShellLink=1, IID_IShellLink=2, SLR_NO_UI=1, SLR_NOUPDATE=8, SLR_NOSEARCH=16)
    monkeypatch.setitem(sys.modules, "pythoncom", pythoncom)
    monkeypatch.setitem(sys.modules, "win32com", MagicMock())
    monkeypatch.setitem(sys.modules, "win32com.shell", MagicMock())
    monkeypatch.setitem(sys.modules, "win32com.shell.shell", shell)
    return link


def test_a_moved_target_is_tried_before_the_stored_one(link: MagicMock) -> None:
    """The stored path is read before Windows looks for the target, which replaces it."""
    link.GetPath.side_effect = [("C:\\old", None), ("C:\\new", None)]
    assert windows_shortcut_targets("x.lnk") == ["C:\\new", "C:\\old"]
    link.Resolve.assert_called_once_with(0, 1 | 8 | 16)


def test_a_missing_target_leaves_the_stored_path(link: MagicMock) -> None:
    """Resolve() fails when the target is gone."""
    link.GetPath.return_value = ("D:\\Albums\\Zoë", None)
    link.Resolve.side_effect = ComError
    assert windows_shortcut_targets("x.lnk") == ["D:\\Albums\\Zoë"]


def test_a_shortcut_to_something_without_a_path_has_no_target(link: MagicMock) -> None:
    """A shortcut to a printer, for example."""
    link.GetPath.return_value = ("", None)
    assert not windows_shortcut_targets("x.lnk")


def test_a_damaged_file_raises_value_error(link: MagicMock) -> None:
    """The error process_link_file() handles."""
    link.QueryInterface.return_value.Load.side_effect = ComError("bad file")
    with pytest.raises(ValueError, match="bad file"):
        windows_shortcut_targets("x.lnk")
    assert FileIndex.process_link_file(Path("x.lnk"), SimpleNamespace(fileext=".lnk"), "x.lnk") is None


def test_without_pywin32_it_is_not_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every system but Windows."""
    monkeypatch.setitem(sys.modules, "pythoncom", None)
    with pytest.raises(LinkTypeNotSupportedError):
        windows_shortcut_targets("x.lnk")


def test_targets_go_through_the_same_matching_as_aliases(link: MagicMock) -> None:
    """The second target is used when the first has no gallery directory."""
    link.GetPath.side_effect = [("C:\\old", None), ("C:\\new", None)]
    directory = object()
    with patch("quickbbs.directoryindex.DirectoryIndex.find_by_physical_path", side_effect=[None, directory]) as find:
        assert FileIndex.process_link_file(Path("x.lnk"), SimpleNamespace(fileext=".lnk"), "x.lnk") is directory
    assert [call.args[0] for call in find.call_args_list] == ["C:\\new", "C:\\old"]
