#!/usr/bin/env python
"""
Create a pair of bidirectional macOS Finder aliases between two directories.

Given two directory paths, creates:
  * <dir_a>/<dir_b's basename>.alias  -> points to dir_b
  * <dir_b>/<dir_a's basename>.alias  -> points to dir_a

Both alias files are real Finder aliases (bookmark-based, survive the target
being renamed or moved), and both are tagged with a Finder label color.

Usage:
    python create_aliases.py <dir_a> <dir_b> [--label grey]
"""

# pylint: disable=no-name-in-module  # pyobjc uses dynamic imports

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    from Foundation import NSURL, NSURLBookmarkCreationSuitableForBookmarkFile
except ImportError:
    NSURL = NSURLBookmarkCreationSuitableForBookmarkFile = None

MACOS_ONLY_MESSAGE = "Error: This tool needs macOS: it works with Finder aliases. Nothing was changed."

# Finder label numbers, in the order they appear in Finder's label menu.
FINDER_LABELS: dict[str, int] = {
    "none": 0,
    "grey": 1,
    "gray": 1,
    "green": 2,
    "purple": 3,
    "blue": 4,
    "yellow": 5,
    "red": 6,
    "orange": 7,
}


class AliasCreationError(RuntimeError):
    """Raised when a Finder alias cannot be created or labeled."""


def aliases_supported() -> bool:
    """Return whether this system has the Foundation framework, which reads and writes Finder aliases."""
    return NSURL is not None


def make_finder_alias(target: Path, alias_path: Path, label: int | None = None) -> None:
    """Create a Finder alias file at alias_path pointing to target.

    Args:
        target: The directory or file the alias should resolve to.
        alias_path: Full path (including "<name>.alias") for the file to create.
        label: Finder label color number (0=none, 1=grey, 2=green, 3=purple,
            4=blue, 5=yellow, 6=red, 7=orange). None leaves the label unset.

    Raises:
        AliasCreationError: If bookmark creation, writing, or labeling fails.
    """
    target_url = NSURL.fileURLWithPath_(str(target))
    bookmark, error = target_url.bookmarkDataWithOptions_includingResourceValuesForKeys_relativeToURL_error_(
        NSURLBookmarkCreationSuitableForBookmarkFile,
        None,
        None,
        None,
    )
    if bookmark is None:
        raise AliasCreationError(f"Failed to create bookmark for {target}: {error}")

    alias_url = NSURL.fileURLWithPath_(str(alias_path))
    ok, error = NSURL.writeBookmarkData_toURL_options_error_(bookmark, alias_url, 0, None)
    if not ok:
        raise AliasCreationError(f"Failed to write alias at {alias_path}: {error}")

    if label is not None:
        set_finder_label(alias_path, label)


def set_finder_label(path: Path, label: int) -> None:
    """Set the Finder label color of a file or directory.

    Args:
        path: The file or directory to label.
        label: Finder label color number, as listed in ``FINDER_LABELS``.

    Raises:
        AliasCreationError: If the label cannot be set.
    """
    ok, error = NSURL.fileURLWithPath_(str(path)).setResourceValue_forKey_error_(label, "NSURLLabelNumberKey", None)
    if not ok:
        raise AliasCreationError(f"Failed to set label on {path}: {error}")


def finder_label(path: Path) -> int:
    """Return the Finder label color number of a file, 0 when it has none."""
    ok, label, _ = NSURL.fileURLWithPath_(str(path)).getResourceValue_forKey_error_(None, "NSURLLabelNumberKey", None)
    return int(label) if ok and label is not None else 0


def paired_link_paths(dir_a: Path, dir_b: Path, extension: str) -> tuple[Path, Path]:
    """Return the path in each directory for a link file named after the other.

    Args:
        dir_a: First directory.
        dir_b: Second directory.
        extension: The link file's extension, with its dot.

    Returns:
        Tuple of (path_in_a, path_in_b).

    Raises:
        FileNotFoundError: If either directory does not exist.
        NotADirectoryError: If either path is not a directory.
        FileExistsError: If either link file already exists.
    """
    for directory in (dir_a, dir_b):
        if not directory.exists():
            raise FileNotFoundError(f"No such directory: {directory}")
        if not directory.is_dir():
            raise NotADirectoryError(f"Not a directory: {directory}")

    paths = dir_a / f"{dir_b.name}{extension}", dir_b / f"{dir_a.name}{extension}"
    for path in paths:
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"Already exists: {path}")
    return paths


def create_bidirectional_aliases(dir_a: Path, dir_b: Path, label: int | None = None) -> tuple[Path, Path]:
    """Create aliases in dir_a pointing to dir_b and vice versa.

    Args:
        dir_a: First directory.
        dir_b: Second directory.
        label: Finder label color number to apply to both aliases, or None.

    Returns:
        Tuple of (alias_in_a, alias_in_b) paths created.

    Raises:
        FileNotFoundError: If either directory does not exist.
        NotADirectoryError: If either path is not a directory.
        FileExistsError: If either destination alias path already exists.
        AliasCreationError: If alias creation fails.
    """
    alias_in_a, alias_in_b = paired_link_paths(dir_a, dir_b, ".alias")
    make_finder_alias(dir_b, alias_in_a, label=label)
    make_finder_alias(dir_a, alias_in_b, label=label)

    return alias_in_a, alias_in_b


def main() -> int:
    """Parse arguments and create the bidirectional alias pair."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dir_a", type=Path, help="First directory")
    parser.add_argument("dir_b", type=Path, help="Second directory")
    parser.add_argument(
        "--label",
        default="grey",
        choices=sorted(FINDER_LABELS),
        help="Finder label color to apply to both aliases (default: grey)",
    )
    args = parser.parse_args()
    if not aliases_supported():
        print(MACOS_ONLY_MESSAGE, file=sys.stderr)
        return 1

    dir_a = args.dir_a.resolve()
    dir_b = args.dir_b.resolve()
    label = FINDER_LABELS[args.label]

    try:
        alias_in_a, alias_in_b = create_bidirectional_aliases(dir_a, dir_b, label=label)
    except (FileNotFoundError, NotADirectoryError, FileExistsError, AliasCreationError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Created {alias_in_a}")
    print(f"Created {alias_in_b}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
