#!/usr/bin/env python
"""
Create a pair of bidirectional Windows shortcuts between two directories.

Given two directory paths, creates:
  * <dir_a>/<dir_b's name>.lnk  -> points to dir_b
  * <dir_b>/<dir_a's name>.lnk  -> points to dir_a

The Windows equivalent of create_aliases.py. It needs Windows and pywin32.

Usage:
    python create_links.py <dir_a> <dir_b>
"""

from __future__ import annotations

import argparse
import sys
from importlib import import_module
from pathlib import Path

if __package__ in (None, ""):
    # Run as a file, Python puts utilities/ on the import path rather than
    # the repository root, so the package import below would not resolve.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
# The path line above must run first. Removable if this tool is only run with python -m.
from utilities.create_aliases import paired_link_paths

# pylint: enable=wrong-import-position


class ShortcutCreationError(RuntimeError):
    """Raised when a Windows shortcut cannot be created."""


def make_windows_shortcut(target: Path, shortcut_path: Path) -> None:
    """Create a Windows shortcut at shortcut_path pointing to target.

    Args:
        target: The directory the shortcut opens.
        shortcut_path: Full path (including "<name>.lnk") of the file to create.

    Raises:
        ImportError: If this system has no pywin32.
        ShortcutCreationError: If Windows cannot write the shortcut.
    """
    pythoncom, shell = import_module("pythoncom"), import_module("win32com.shell.shell")
    pythoncom.CoInitialize()
    try:
        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
        link.SetPath(str(target))
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(shortcut_path), 0)
    except pythoncom.com_error as error:
        raise ShortcutCreationError(f"Failed to create {shortcut_path}: {error}") from error


def main(argv: list[str] | None = None) -> int:
    """Create the pair of shortcuts.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv[1:]``.

    Returns:
        0 on success, 1 when this is not Windows or a shortcut cannot be created.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").strip().split("\n", maxsplit=1)[0])
    parser.add_argument("dir_a", type=Path, help="First directory")
    parser.add_argument("dir_b", type=Path, help="Second directory")
    args = parser.parse_args(argv)
    dir_a, dir_b = args.dir_a.resolve(), args.dir_b.resolve()

    try:
        link_in_a, link_in_b = paired_link_paths(dir_a, dir_b, ".lnk")
        for target, shortcut_path in ((dir_b, link_in_a), (dir_a, link_in_b)):
            make_windows_shortcut(target, shortcut_path)
            print(f"Created {shortcut_path}")
    except ImportError:
        print("Error: This tool needs Windows and pywin32: it creates Windows shortcuts. Nothing was changed.", file=sys.stderr)
        return 1
    except (OSError, ShortcutCreationError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
