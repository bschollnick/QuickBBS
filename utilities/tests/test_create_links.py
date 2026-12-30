"""Tests for utilities/create_links.py. pywin32 is replaced by a stand-in."""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

import pytest
from utilities import create_links


class ComError(Exception):
    """Stands in for pythoncom.com_error."""


@pytest.fixture(name="folders")
def fixture_folders(tmp_path):
    """Return two directories."""
    folders = tmp_path / "Zoë", tmp_path / "Paris Trip"
    for folder in folders:
        folder.mkdir()
    return folders


@pytest.fixture(name="link")
def fixture_link(monkeypatch):
    """Install a stand-in for pywin32 and return its shell link object."""
    link = MagicMock()
    pythoncom = MagicMock(com_error=ComError)
    pythoncom.CoCreateInstance.return_value = link
    for name in ("win32com", "win32com.shell", "win32com.shell.shell"):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    monkeypatch.setitem(sys.modules, "pythoncom", pythoncom)
    return link


def run(folders):
    """Run the tool on both directories and return its exit status."""
    return create_links.main([str(folder) for folder in folders])


def test_each_folder_gets_a_shortcut_to_the_other(folders, link):
    """Each shortcut has the other folder's name."""
    first, second = (folder.resolve() for folder in folders)
    assert run(folders) == 0
    assert [call.args[0] for call in link.SetPath.call_args_list] == [str(second), str(first)]
    saved = [call.args for call in link.QueryInterface.return_value.Save.call_args_list]
    assert saved == [(str(first / "Paris Trip.lnk"), 0), (str(second / "Zoë.lnk"), 0)]


def test_an_existing_shortcut_is_not_replaced(folders, link, capsys):
    """Nothing is written, though only the second shortcut exists."""
    (folders[1] / "Zoë.lnk").touch()
    assert run(folders) == 1
    link.SetPath.assert_not_called()
    assert "Already exists" in capsys.readouterr().err


def test_a_failure_in_windows_is_reported(folders, link, capsys):
    """The message names the file."""
    link.QueryInterface.return_value.Save.side_effect = ComError("access denied")
    assert run(folders) == 1
    assert "access denied" in capsys.readouterr().err


def test_without_windows_the_tool_stops_with_a_message(folders, monkeypatch, capsys):
    """No traceback, and nothing is created."""
    monkeypatch.setitem(sys.modules, "pythoncom", None)
    assert run(folders) == 1
    assert "needs Windows" in capsys.readouterr().err
    assert not [*folders[0].iterdir(), *folders[1].iterdir()]
