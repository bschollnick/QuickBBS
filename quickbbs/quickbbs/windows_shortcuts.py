"""Reading Windows shortcut (.lnk) files, with pywin32."""

from __future__ import annotations

from importlib import import_module
from types import ModuleType

from quickbbs.common import LinkTypeNotSupportedError


def windows_shortcut_targets(shortcut_path: str) -> list[str]:
    """
    Return the paths a Windows shortcut may open, best first.

    Args:
        shortcut_path: Path to the .lnk file

    Returns:
        The target's present location, when Windows can find it, and the path
        written in the shortcut. Empty when the target is not on a disk.

    Raises:
        LinkTypeNotSupportedError: If this system has no pywin32
        ValueError: If the file cannot be read as a shortcut
    """
    try:
        pythoncom, shell = import_module("pythoncom"), import_module("win32com.shell.shell")
    except ImportError as e:
        raise LinkTypeNotSupportedError(f"Windows shortcuts cannot be followed on this system: {e}") from e

    # COM is started once per thread; a repeated call does nothing.
    pythoncom.CoInitialize()
    try:
        return _read_targets(pythoncom, shell, shortcut_path)
    except pythoncom.com_error as e:
        raise ValueError(f"Error reading shortcut: {e}") from e


def _read_targets(pythoncom: ModuleType, shell: ModuleType, shortcut_path: str) -> list[str]:
    """Load the shortcut and return its present and stored targets, without duplicates."""
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
    link.QueryInterface(pythoncom.IID_IPersistFile).Load(shortcut_path)
    stored_target = link.GetPath(0)[0]
    try:
        # NOSEARCH: Windows may follow a folder it tracked, but not pick one with a similar name.
        link.Resolve(0, shell.SLR_NO_UI | shell.SLR_NOUPDATE | shell.SLR_NOSEARCH)
        present_target = link.GetPath(0)[0]
    except pythoncom.com_error:
        present_target = ""
    return [target for target in dict.fromkeys((present_target, stored_target)) if target]
