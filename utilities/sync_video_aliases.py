#!/usr/bin/env python
"""Keep Finder aliases between the videos tree and the people tree current.

A person with a folder in both trees gets an alias inside each folder that
opens the other: ``<folder>-people.alias`` in the videos folder and
``<folder>-videos.alias`` in the people folder, both with a grey label.

Missing aliases are created. An alias that is broken or opens the wrong
folder is removed and recreated. Folders are never created, renamed, moved
or deleted. Names that are only similar are reported and not linked.

Run with ``--dry-run`` to report without writing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

if __package__ in (None, ""):
    # Run as a file, Python puts utilities/ on the import path rather than
    # the repository root, so the package imports below would not resolve.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
# The path line above must run first. Removable if this tool is only run with python -m.
from utilities.create_aliases import (
    FINDER_LABELS,
    MACOS_ONLY_MESSAGE,
    AliasCreationError,
    aliases_supported,
    finder_label,
    make_finder_alias,
    set_finder_label,
)
from utilities.people_sort_filer import IGNORED_PARTITIONS, PeopleIndex, suffix_stripped_key
from utilities.sort_filer_core import fuzzy_match, index_key, resolve_macos_alias

# pylint: enable=wrong-import-position

GREY = FINDER_LABELS["grey"]
ALIAS_FILE = re.compile(r"[. ]alias$", re.IGNORECASE)
# Reading folders is nearly all disk wait, so a few are read at once.
FOLDER_READERS = 4
PARENTHESES = re.compile(r"\(.*?\)")


class Link(NamedTuple):
    """One alias file and the existing path it opens, None when broken."""

    path: Path
    target: Path | None


@dataclass(frozen=True)
class ConfirmedPairs:
    """Decisions about names that differ between the trees.

    Attributes:
        same: People folder key by videos folder key, for the same person.
        different: Pairs of (videos key, people key) that are two people.
    """

    same: dict[str, str] = field(default_factory=dict)
    different: frozenset[tuple[str, str]] = frozenset()


@dataclass
class Plan:
    """The changes that bring both trees up to date.

    Attributes:
        remove: Alias files to remove, each with the reason.
        create: Alias files to create, each with the folder it opens.
        relabel: Correct aliases that have no Finder label.
        review: Findings that need a decision; nothing is changed for them.
        pairs: The (videos folder, people folder) pairs that were matched.
    """

    remove: list[tuple[Path, str]] = field(default_factory=list)
    create: list[tuple[Path, Path]] = field(default_factory=list)
    relabel: list[Path] = field(default_factory=list)
    review: list[str] = field(default_factory=list)
    pairs: list[tuple[Path, Path]] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        """Return True when there is nothing to change or decide."""
        return not (self.remove or self.create or self.relabel or self.review)


def load_pairs(path: Path) -> ConfirmedPairs:
    """Read the confirmed pairs from a JSON file.

    Args:
        path: A file holding ``same_person`` and ``different_people``, each
            a list of ``[videos folder name, people folder name]``.

    Returns:
        The pairs, held as ``index_key()`` values.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    return ConfirmedPairs(
        same={index_key(video): index_key(person) for video, person in data.get("same_person", [])},
        different=frozenset((index_key(video), index_key(person)) for video, person in data.get("different_people", [])),
    )


def _subfolders(folder: Path) -> list[Path]:
    """Return the visible folders directly inside a folder, sorted."""
    with os.scandir(folder) as entries:
        return sorted(Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."))


def video_folders(root: Path) -> list[Path]:
    """Return the folders that may belong to a person.

    These are the folders inside each single-letter folder, and every other
    folder at the top level.
    """
    folders: list[Path] = []
    for top in _subfolders(root):
        folders.extend(_subfolders(top) if len(top.name) == 1 else [top])
    return folders


def read_links(folder: Path) -> list[Link]:
    """Return the Finder aliases directly inside a folder."""
    with os.scandir(folder) as entries:
        names = sorted(entry.name for entry in entries if ALIAS_FILE.search(entry.name) and entry.is_file(follow_symlinks=False))
    links = []
    for name in names:
        if name.startswith("."):
            continue
        target = resolve_macos_alias(folder / name)
        links.append(Link(folder / name, Path(target) if target and os.path.exists(target) else None))
    return links


def _read_all_links(folders: Iterable[Path]) -> dict[Path, list[Link]]:
    """Return the Finder aliases inside each folder."""
    folders = list(folders)
    with ThreadPoolExecutor(FOLDER_READERS) as readers:
        return dict(zip(folders, readers.map(read_links, folders)))


def _opens(link: Link, folder: Path) -> bool:
    """Return True when an alias opens this folder."""
    return link.target is not None and os.path.samefile(link.target, folder)


def _is_named_for(link: Link, kind: str) -> bool:
    """Return True when an alias is named as a link to the ``kind`` tree."""
    return re.search(rf"[\s_-]{kind}[. ]alias$", link.path.name, re.IGNORECASE) is not None


def _people_named(folder_name: str, index: PeopleIndex, pairs: ConfirmedPairs) -> list[Path]:
    """Return the people folders a videos folder name identifies."""
    key = index_key(folder_name)
    if key in pairs.same:
        return [entry.path for entry in index.exact.get(pairs.same[key], [])]
    for candidate in (key, index_key(PARENTHESES.sub("", folder_name))):
        if candidate in index.exact:
            return [entry.path for entry in index.exact[candidate]]
        if candidate in index.aliases:
            return [index.aliases[candidate].path]
    return [entry.path for entry in index.stripped.get(suffix_stripped_key(folder_name), [])]


def _match_folders(
    videos: dict[Path, list[Link]], people: dict[Path, list[Link]], index: PeopleIndex, pairs: ConfirmedPairs, plan: Plan
) -> dict[Path, Path]:
    """Return the people folder for each videos folder, reporting the uncertain ones."""
    # Resolved paths compare equal when an alias reports a folder in different case.
    people_by_path = {str(path).casefold(): path for path in people}
    linked_from = {str(link.target).casefold(): person for person, links in people.items() for link in links if link.target}
    matched: dict[Path, Path] = {}
    for video, links in videos.items():
        found = _people_named(video.name, index, pairs)
        linked = [people_by_path[str(link.target).casefold()] for link in links if str(link.target).casefold() in people_by_path]
        linked += [linked_from[str(video).casefold()]] if str(video).casefold() in linked_from else []
        if len(found) > 1:
            found = [path for path in found if path in linked] or found
        if not found:
            found = linked[:1]
        if len(found) == 1:
            matched[video] = found[0]
        elif found:
            plan.review.append(f"several people folders match {video}: {', '.join(map(str, found))}")
        else:
            near = fuzzy_match(index_key(video.name), index)
            if near is not None and (index_key(video.name), index_key(near.name)) not in pairs.different:
                plan.review.append(f"similar names, same person? {video} and {near.path}")
    return matched


def _plan_side(folder: Path, links: list[Link], other: Path, kind: str, plan: Plan) -> None:
    """Add the changes that leave ``folder`` with a working alias to ``other``."""
    correct = [link for link in links if _opens(link, other)]
    wrong = [link for link in links if link not in correct and _is_named_for(link, kind)]
    for link in wrong:
        plan.remove.append((link.path, "broken" if link.target is None else f"opens {link.target}"))
    plan.relabel.extend(link.path for link in correct if finder_label(link.path) == 0)
    if correct:
        return
    alias_path = folder / f"{folder.name}-{kind}.alias"
    # samefile, because on a case-insensitive volume the wrong alias may hold this name in different case.
    if alias_path.exists() and not any(os.path.samefile(alias_path, link.path) for link in wrong):
        plan.review.append(f"cannot create {alias_path}: a file with that name exists")
        return
    plan.create.append((alias_path, other))


def build_plan(videos_root: Path, people_root: Path, pairs: ConfirmedPairs = ConfirmedPairs()) -> Plan:
    """Compare both trees and return the changes they need.

    Args:
        videos_root: The videos tree.
        people_root: The people tree, holding ``<letter>/<person>`` folders.
        pairs: Confirmed decisions about names that differ.

    Returns:
        The plan. Nothing is written.
    """
    plan = Plan()
    index = PeopleIndex.build(people_root, IGNORED_PARTITIONS)
    people = _read_all_links(entry.path for entries in index.exact.values() for entry in entries)
    videos = _read_all_links(video_folders(videos_root))
    matched = _match_folders(videos, people, index, pairs, plan)

    by_person: defaultdict[Path, list[Path]] = defaultdict(list)
    for video, person in matched.items():
        by_person[person].append(video)
    for person, folders in by_person.items():
        if len(folders) > 1:
            plan.review.append(f"several videos folders match {person}: {', '.join(map(str, folders))}")
            continue
        plan.pairs.append((folders[0], person))
        _plan_side(folders[0], videos[folders[0]], person, "people", plan)
        _plan_side(person, people[person], folders[0], "videos", plan)

    unmatched = [(links, "people") for folder, links in videos.items() if folder not in matched]
    unmatched += [(links, "videos") for folder, links in people.items() if folder not in by_person]
    for links, kind in unmatched:
        plan.review.extend(f"broken, and no matching folder: {link.path}" for link in links if link.target is None and _is_named_for(link, kind))
    return plan


def apply_plan(plan: Plan) -> list[str]:
    """Carry out a plan and check that every new alias opens its folder.

    Args:
        plan: The changes to make.

    Returns:
        One message per change that failed. The other changes are still made.
    """
    failures: list[str] = []
    for alias_path, _ in plan.remove:
        try:
            alias_path.unlink()
        except OSError as error:
            failures.append(f"could not remove {alias_path}: {error}")
    for alias_path, folder in plan.create:
        if alias_path.exists():
            failures.append(f"could not create {alias_path}: a file with that name exists")
            continue
        try:
            make_finder_alias(folder, alias_path, label=GREY)
        except AliasCreationError as error:
            failures.append(str(error))
            continue
        target = resolve_macos_alias(alias_path)
        if target is None or not os.path.exists(target) or not os.path.samefile(target, folder):
            failures.append(f"{alias_path} does not open {folder}")
    for alias_path in plan.relabel:
        try:
            set_finder_label(alias_path, GREY)
        except AliasCreationError as error:
            failures.append(str(error))
    return failures


def _print_section(title: str, lines: Iterable[str]) -> None:
    """Print a titled list, or nothing when it is empty."""
    lines = list(lines)
    if lines:
        print(f"\n{title}")
        print("\n".join(f"  {line}" for line in lines))


def print_plan(plan: Plan, *, dry_run: bool) -> None:
    """Print the plan, one line per change."""
    mark = "[dry-run] " if dry_run else ""
    _print_section(f"{mark}Remove", (f"{path}  ({reason})" for path, reason in plan.remove))
    _print_section(f"{mark}Create", (f"{path}  ->  {folder}" for path, folder in plan.create))
    _print_section(f"{mark}Label grey", map(str, plan.relabel))
    _print_section("Needs a decision, nothing changed", plan.review)
    if plan.is_clean:
        print("Every alias between the two trees is present and correct.")


def main(argv: list[str] | None = None) -> int:
    """Check both trees and repair the aliases between them.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv[1:]``.

    Returns:
        0 on success, 1 when this is not macOS, a tree is missing or a change failed.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", maxsplit=1)[0])
    parser.add_argument("--videos_path", type=Path, required=True, help="the videos tree")
    parser.add_argument("--people_path", type=Path, required=True, help="the people tree")
    parser.add_argument("--pairs_file", type=Path, help="JSON file of confirmed same_person and different_people pairs")
    parser.add_argument("--dry-run", action="store_true", help="report the changes without making them")
    args = parser.parse_args(argv)
    if not aliases_supported():
        print(MACOS_ONLY_MESSAGE, file=sys.stderr)
        return 1

    # An unmounted volume would make every alias into it look broken.
    for root in (args.videos_path, args.people_path):
        if not root.is_dir() or not _subfolders(root):
            print(f"Error: {root} is missing or empty; is the volume mounted?", file=sys.stderr)
            return 1

    pairs = load_pairs(args.pairs_file) if args.pairs_file else ConfirmedPairs()
    plan = build_plan(args.videos_path, args.people_path, pairs)
    print_plan(plan, dry_run=args.dry_run)
    if args.dry_run:
        return 0
    failures = apply_plan(plan)
    _print_section("FAILED", failures)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
