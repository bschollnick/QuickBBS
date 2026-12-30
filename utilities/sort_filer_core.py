"""Shared machinery for the sort filers: index, placement, and report.

A sort filer reads each entry in a sort folder, resolves the name to a
directory already present in a lettered tree (``<root>/<letter>/<name>``),
and moves the entry inside it. This module holds everything that does not
depend on how a name is read: building the tree index, resolving Finder
aliases, moving and copying with metadata, digest-based collision
handling, the run loop, the progress lines, and the report.

``people_sort_filer.py`` and ``anime_sort_filer.py`` supply the part that
reads a name.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import os
import re
import shutil
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple, Self

try:
    import xattr
except ImportError:  # pragma: no cover - xattr is not available on Windows
    xattr = None

# Raised from 0.86 after index_key() was changed to drop underscores: that
# change promoted the real word-boundary matches to exact, leaving the 0.86-0.90
# band majority false ("Cosplay" against "ko_cosplay", "Jennifer Love" against
# "Jennifer_Lopez"). Every match at 0.90 and above was verified correct.
FUZZY_THRESHOLD = 0.90
NEAR_MISS_FLOOR = 0.70
SAMPLE_LIMIT = 50
# Read size when digesting a file. The media here is large and the volume is
# mechanical, so a small chunk costs one system call per 8 KB for no benefit.
HASH_CHUNK = 256 * 1024

LEADING_ID = re.compile(r"^\d{5,}[_ ]+")
CJK = re.compile(r"[　-鿿゠-ヿ぀-ゟ]")


class AliasesNotSupportedError(RuntimeError):
    """Raised when a tree holds a Finder alias and this system cannot follow it."""


class MetadataError(OSError):
    """A copy completed but macOS metadata could not be carried with it."""


class Destination(NamedTuple):
    """A resolved directory at depth 2 of a lettered tree.

    Attributes:
        partition: The partition letter directory holding it.
        name: The directory's own name.
        conforming: True when the name is usable as a destination.
        ratio: Similarity score for a fuzzy match, 1.0 otherwise.
        root: The tree's root directory.
    """

    partition: str
    name: str
    conforming: bool
    ratio: float
    root: Path

    @property
    def relative(self) -> str:
        """Return the destination as ``<partition>/<name>``."""
        return f"{self.partition}/{self.name}"

    @property
    def path(self) -> Path:
        """Return the destination's absolute path."""
        return self.root / self.partition / self.name


def conforming_name(name: str) -> bool:
    """Return True when a directory name is usable as a destination.

    A conforming name has no spaces, no ``-`` metadata tail, and does not
    open with a bracket, parenthesis, or numeric identifier.

    Args:
        name: The directory's name.

    Returns:
        True when the name conforms to ``<firstname>_<lastname>``.
    """
    if " " in name or " - " in name or " – " in name:
        return False
    if name.startswith(("[", "(")):
        return False
    return not LEADING_ID.match(name)


def index_key(value: str) -> str:
    """Return the lookup key for a name.

    Every separator is dropped — spaces, underscores, hyphens, punctuation —
    and the result is casefolded, so only the letter sequence remains. This
    makes ``Baka_Fuwa`` and ``Bakafuwa`` the same key, ``Mik Allen`` and
    ``Mik_Allen`` the same key, and ``WaifuInvoker`` and ``waifu_invoker``
    the same key.

    Args:
        value: A name or extracted candidate.

    Returns:
        The normalized lookup key.
    """
    return re.sub(r"[\W_]", "", value.strip().casefold())


def resolve_macos_alias(alias_path: Path) -> str | None:
    """Resolve a macOS alias file to its target path.

    Uses the same Foundation call sequence as
    ``quickbbs/fileindex.py:1303`` ``_resolve_alias_uncached()``.

    Args:
        alias_path: Path to the ``.alias`` file.

    Returns:
        The resolved target path, or None when the bookmark is dangling.

    Raises:
        AliasesNotSupportedError: This system has no Foundation framework.
            Filing without the alternate names could sort an entry wrongly.
    """
    # Deferred: the Foundation framework is macOS-only and must not be imported
    # at module load time; no-name-in-module is a pyobjc stub limitation.
    try:
        from Foundation import (  # pylint: disable=no-name-in-module,import-outside-toplevel
            NSURL,
            NSURLBookmarkResolutionWithoutMounting,
            NSURLBookmarkResolutionWithoutUI,
        )
    except ImportError as error:
        raise AliasesNotSupportedError(f"Error: {alias_path} is a Finder alias, which needs macOS. Nothing was changed.") from error

    options = NSURLBookmarkResolutionWithoutUI | NSURLBookmarkResolutionWithoutMounting
    alias_url = NSURL.fileURLWithPath_(str(alias_path))
    bookmark, error = NSURL.bookmarkDataWithContentsOfURL_error_(alias_url, None)
    if error:
        return None
    resolved, _, error = NSURL.URLByResolvingBookmarkData_options_relativeToURL_bookmarkDataIsStale_error_(bookmark, options, None, None, None)
    if error:
        return None
    return str(resolved.path()).strip()


class TreeIndex:
    """Lookup index over the depth-2 directories of a lettered tree.

    Holds an exact key per directory, plus the synonyms read from the
    partition-level alias files. A subclass adds further keys by extending
    ``_add``.

    Attributes:
        root: The tree's root directory.
        exact: Directories by ``index_key()`` of their name.
        aliases: Alias destinations by ``index_key()`` of the alternate name.
        broken_aliases: Alias file names whose bookmark did not resolve.
        outside_aliases: Alias file names paired with a target outside the
            tree, or deeper than depth 2; these are not used.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.exact: dict[str, list[Destination]] = {}
        self.aliases: dict[str, Destination] = {}
        self.broken_aliases: list[str] = []
        self.outside_aliases: list[tuple[str, str]] = []

    @classmethod
    def build(cls, root: Path, ignored: Iterable[str] = (), source_root: Path | None = None) -> Self:
        """Scan ``<root>/<letter>/<name>`` and return a populated index.

        Content below depth 2 is free-form and is not examined.

        Args:
            root: The tree's root directory.
            ignored: Partition directories to skip.
            source_root: The sort folder, skipped when it is inside the tree
                so that its entries are never destinations.

        Returns:
            The populated index.
        """
        index = cls(root)
        skip = frozenset(ignored)
        alias_files: list[Path] = []
        for partition in sorted(os.listdir(root)):
            partition_path = root / partition
            if partition.startswith(".") or partition in skip or not partition_path.is_dir():
                continue
            if source_root is not None and partition_path.samefile(source_root):
                continue
            for entry in sorted(os.listdir(partition_path)):
                if entry.startswith("."):
                    continue
                entry_path = partition_path / entry
                if entry_path.is_dir():
                    if source_root is not None and entry_path.samefile(source_root):
                        continue
                    index._add(partition, entry)
                elif entry.endswith(".alias") or entry.endswith(" alias"):
                    alias_files.append(entry_path)
        index._load_aliases(alias_files)
        return index

    def destination(self, partition: str, name: str, ratio: float = 1.0) -> Destination:
        """Return a Destination for a directory in this tree."""
        return Destination(partition, name, conforming_name(name), ratio, self.root)

    def _add(self, partition: str, name: str) -> None:
        """Register one directory under its exact key."""
        self.exact.setdefault(index_key(name), []).append(self.destination(partition, name))

    def _load_aliases(self, alias_files: list[Path]) -> None:
        """Resolve partition-level aliases into synonyms.

        An alias is filed under the alternate name's letter and points at
        the canonical directory, which may sit under a different letter.
        """
        for alias_path in alias_files:
            target = resolve_macos_alias(alias_path)
            if target is None:
                self.broken_aliases.append(alias_path.name)
                continue
            try:
                relative = Path(target).relative_to(self.root)
            except ValueError:
                self.outside_aliases.append((alias_path.name, target))
                continue
            if len(relative.parts) != 2:
                self.outside_aliases.append((alias_path.name, target))
                continue
            target_partition, target_name = relative.parts
            # "Name (see canonical)" and "Name (aka canonical)" both name the
            # alternate on the left; the bookmark supplies the canonical side.
            raw = alias_path.name[:-6]
            raw = re.sub(r"\s*[\(\[]?\s*(see|aka)[\s_].*$", "", raw, flags=re.IGNORECASE)
            raw = raw.strip(" _-()")
            if raw:
                self.aliases[index_key(raw)] = self.destination(target_partition, target_name)

    def __len__(self) -> int:
        return sum(len(v) for v in self.exact.values())


def best(matches: list[Destination]) -> Destination:
    """Return the conforming match when one exists, else the first."""
    for match in matches:
        if match.conforming:
            return match
    return matches[0]


def exact_match(key: str, index: TreeIndex) -> Destination | None:
    """Return the alias, else the directory, whose key is exactly ``key``."""
    if key in index.aliases:
        return index.aliases[key]
    if key in index.exact:
        return best(index.exact[key])
    return None


def closest(key: str, pool: list[str], index: TreeIndex, floor: float) -> Destination | None:
    """Return the directory whose key in ``pool`` best resembles ``key``.

    Only a resemblance at or above ``floor`` counts. The returned
    destination carries the similarity score as its ``ratio``.
    """
    close = difflib.get_close_matches(key, pool, n=1, cutoff=floor)
    if not close:
        return None
    ratio = difflib.SequenceMatcher(None, key, close[0]).ratio()
    return best(index.exact[close[0]])._replace(ratio=ratio)


def fuzzy_match(key: str, index: TreeIndex) -> Destination | None:
    """Return the alias, else the directory, resembling ``key`` at ``FUZZY_THRESHOLD``."""
    # An alias records a spelling the tree does not otherwise hold, so a
    # misspelling of the alias has nothing else to match against:
    # "Anya Ichios" against the alias "Anya_IChois" transposes one pair of
    # letters and scores 0.90.
    close = difflib.get_close_matches(key, list(index.aliases), n=1, cutoff=FUZZY_THRESHOLD)
    if close:
        return index.aliases[close[0]]
    return closest(key, list(index.exact), index, FUZZY_THRESHOLD)


class Resolution(NamedTuple):
    """The outcome of resolving one source entry.

    Attributes:
        outcome: The bucket name reported in the run's counts. A bucket
            starting with ``COPY`` is placed; every other bucket is left in
            place.
        candidates: The names that were extracted.
        method: The extraction method that produced them.
        destinations: Conforming destinations to place into, empty unless
            the outcome is a COPY bucket.
        near_miss: A destination that matched but was not usable, carried
            into the report so the near miss is visible.
        missing: Names found in the entry that have no directory, although
            another person it names does.
    """

    outcome: str
    candidates: list[str]
    method: str
    destinations: list[Destination]
    near_miss: Destination | None
    missing: tuple[str, ...] = ()


def classify(found: list[Destination], candidates: list[str], method: str) -> Resolution:
    """Return the resolution for candidates that all matched a directory.

    If any match is non-conforming, nothing is placed and the first such
    match is carried as the near miss.

    Args:
        found: One match per candidate, at least one.
        candidates: The extracted names.
        method: The extraction method that produced them.

    Returns:
        A BLOCKED, COPY-MULTI, COPY fuzzy, or COPY resolution.
    """
    blocked = [m for m in found if not m.conforming]
    if blocked:
        return Resolution("BLOCKED non-conforming", candidates, method, [], blocked[0])
    if len(found) > 1:
        return Resolution("COPY-MULTI", candidates, method, found, None)
    if found[0].ratio < 1.0:
        return Resolution("COPY fuzzy", candidates, method, found, None)
    return Resolution("COPY", candidates, method, found, None)


# --- Digests, copies, and placement -------------------------------------


def file_digest(path: Path) -> str:
    """Return the SHA-256 of one file, read in ``HASH_CHUNK`` pieces."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def folder_digest(directory: Path) -> str:
    """Return a SHA-256 digest over a directory's contents.

    Each contained file is hashed and the results are combined over the
    relative-path-sorted file list, so the digest covers both content and
    layout and does not depend on directory-walk order.

    Args:
        directory: The directory to digest.

    Returns:
        Lowercase hex string of the combined digest.
    """
    combined = hashlib.sha256()
    entries = []
    for current, _dirs, files in os.walk(directory):
        for name in files:
            full = Path(current) / name
            entries.append((str(full.relative_to(directory)), full))
    for relative, full in sorted(entries):
        combined.update(relative.encode("utf-8"))
        try:
            combined.update(bytes.fromhex(file_digest(full)))
        except OSError:
            # An unreadable file must not make two directories look alike.
            combined.update(hashlib.sha256(b"<unreadable>").digest())
    return combined.hexdigest()


def entry_digest(path: Path) -> str:
    """Return ``folder_digest`` for a directory, ``file_digest`` for a file."""
    return folder_digest(path) if path.is_dir() else file_digest(path)


def _copy_attributes(source: Path, destination: Path, failures: list[str]) -> None:
    """Replay every extended attribute of source onto destination."""
    try:
        source_attrs = xattr.xattr(str(source))
        dest_attrs = xattr.xattr(str(destination))
        for attribute in source_attrs.list():
            dest_attrs.set(attribute, source_attrs.get(attribute))
    except OSError as error:
        failures.append(f"{source}: {error}")


def copy_directory(source: Path, destination: Path) -> None:
    """Copy a directory, preserving macOS metadata.

    ``shutil.copy2()`` carries timestamps and permissions but not extended
    attributes, so every attribute is replayed afterwards onto each file and
    each directory, at every depth. That covers the Finder label and colour
    (``com.apple.FinderInfo``), Finder tags and comments
    (``com.apple.metadata:*``), and the bookmark data inside a Finder alias.

    Args:
        source: The directory to copy.
        destination: The path to create.

    Raises:
        MetadataError: If an attribute could not be replayed, since a copy
            that silently drops a label is worse than a failed one.
    """
    shutil.copytree(source, destination, copy_function=shutil.copy2)
    if xattr is None:
        return
    failures: list[str] = []
    for current, _dirs, files in os.walk(source):
        relative = Path(current).relative_to(source)
        # The "" entry is the directory itself: a label lives on it, not on
        # its contents, and os.walk visits an empty directory too.
        for name in [*files, ""]:
            src = Path(current) / name if name else Path(current)
            dst = destination / relative / name if name else destination / relative
            _copy_attributes(src, dst, failures)
    if failures:
        raise MetadataError(f"{len(failures)} attribute(s) could not be copied to {destination}: " + "; ".join(failures[:3]))


def copy_file(source: Path, destination: Path) -> None:
    """Copy one file with its timestamps and extended attributes.

    Raises:
        MetadataError: If an attribute could not be replayed.
    """
    shutil.copy2(source, destination)
    if xattr is None:
        return
    failures: list[str] = []
    _copy_attributes(source, destination, failures)
    if failures:
        raise MetadataError(f"attributes could not be copied to {destination}: {failures[0]}")


def transfer(source: Path, target: Path, *, last: bool) -> str:
    """Put the source entry at target, moving it when that is possible.

    A rename relocates an entry of any size in constant time and keeps its
    extended attributes. It only works within one filesystem, and only for
    the final destination — an earlier destination still needs the source
    to copy to the next one.

    Args:
        source: The sort folder's directory or file.
        target: The full path it should occupy, which must not exist.
        last: True when no further destination needs the source.

    Returns:
        "moved" or "copied", naming what actually happened.
    """
    holder = target.parent
    if last and holder.is_dir() and os.stat(source).st_dev == os.stat(holder).st_dev:
        os.rename(source, target)
        return "moved"
    if source.is_dir():
        copy_directory(source, target)
    else:
        copy_file(source, target)
    return "copied"


def numbered(target: Path, counter: int, *, is_file: bool) -> Path:
    """Return target with ``-<counter>`` added.

    A directory takes the counter at the end of its name, since a dot in a
    directory name is not an extension. A file takes it before the
    extension, so ``lum.zip`` becomes ``lum-1.zip``.
    """
    if is_file and target.suffix and target.stem:
        return target.with_name(f"{target.stem}-{counter}{target.suffix}")
    return target.with_name(f"{target.name}-{counter}")


def placement(source: Path, holder: Path) -> tuple[str, Path]:
    """Decide where a source entry goes inside a holder directory.

    A digest is computed only when an entry of the source's name is already
    inside the holder. Equal digests mean a literal duplicate. Differing
    digests take the first free ``-1``, ``-2`` … name.

    Args:
        source: The sort folder's directory or file.
        holder: The resolved directory that receives it.

    Returns:
        A tuple of the action — "free", "identical" or "numbered" — and the
        path the source would occupy, or the path it duplicates.
    """
    target = holder / source.name
    if not target.exists():
        return "free", target
    if source.is_dir() == target.is_dir() and entry_digest(source) == entry_digest(target):
        return "identical", target
    is_file = source.is_file()
    counter = 1
    while numbered(target, counter, is_file=is_file).exists():
        counter += 1
    return "numbered", numbered(target, counter, is_file=is_file)


def place(source: Path, destination: Destination, *, last: bool = True) -> tuple[bool, str]:
    """Place one source entry inside one destination directory.

    The source keeps its own name and lands at
    ``<root>/<letter>/<name>/<source name>``. The destination directory is
    the container, never the thing being overwritten.

    Args:
        source: The sort folder's directory or file.
        destination: The resolved directory that receives it.
        last: True when no further destination needs the source.

    Returns:
        A tuple of whether the destination counts as placed, and a short
        description of what happened.
    """
    action, target = placement(source, destination.path)
    if action == "identical":
        return True, f"identical to {destination.relative}/{target.name}, not copied"
    verb = transfer(source, target, last=last)
    return True, f"{verb} to {destination.relative}/{target.name}"


def file_one(source: Path, destinations: list[Destination], *, dry_run: bool) -> tuple[bool, list[str]]:
    """Place one source entry in every destination, then delete the source.

    The source is deleted once, after every destination has been handled,
    and only when at least one of them was placed — whether by copying or
    by matching an identical entry already there.

    Args:
        source: The sort folder's directory or file.
        destinations: The resolved destination directories.
        dry_run: When True, resolve without copying or deleting.

    Returns:
        A tuple of whether the source counts as placed, and what happened
        at each destination, for the progress line.
    """
    if dry_run:
        details = []
        for destination in destinations:
            action, target = placement(source, destination.path)
            if action == "identical":
                details.append(f"would delete as duplicate of {destination.relative}/{target.name}")
            else:
                details.append(f"would copy to {destination.relative}/{target.name}")
        details.append("would delete source")
        return True, details

    details = []
    placed = False
    for position, destination in enumerate(destinations):
        # Only the final destination may move the source; an earlier one
        # still needs it in place to copy to the next.
        success, detail = place(source, destination, last=position == len(destinations) - 1)
        placed = placed or success
        details.append(detail)
    if placed and source.exists():
        # Still present, so it was copied rather than moved away.
        if source.is_dir():
            shutil.rmtree(source)
        else:
            source.unlink()
        details.append("source deleted")
    return placed, details


# --- The run and its report ---------------------------------------------


class RunStats:
    """Everything one run accumulated, for the report to print.

    Attributes:
        counts: Entry count per outcome bucket.
        by_outcome: Source names per outcome bucket that was not placed.
        unresolved: Candidate, the name looked for, and a near miss if any.
        blocked: Candidate and the non-conforming directory that matched it.
        applied_fuzzy: Fuzzy matches that were applied.
        missing_people: Placed entry and a person it names who has no directory.
        examined: How many source entries were examined.
        total: How many source entries exist.
        copied: How many source entries were placed.
        stopped_at: The ``--max_count`` limit when the run stopped early.
    """

    def __init__(self, total: int) -> None:
        self.counts: dict[str, int] = {}
        self.by_outcome: dict[str, list[str]] = {}
        self.unresolved: list[tuple[str, str, Destination | None]] = []
        self.blocked: list[tuple[str, Destination]] = []
        self.applied_fuzzy: list[tuple[str, Destination]] = []
        self.missing_people: list[tuple[str, str]] = []
        self.examined = 0
        self.total = total
        self.copied = 0
        self.stopped_at: int | None = None


def write_report(stats: RunStats, source_label: str = "people_sort directories") -> None:
    """Print the run's outcome counts and a sample of what did not resolve.

    Args:
        stats: The run's accumulated counts and unresolved candidates.
        source_label: What the source entries are called in the heading.
    """
    print(f"\n{source_label + ':':<24} {stats.total}")
    print(f"examined this run:       {stats.examined}\n")
    for bucket in sorted(stats.counts):
        print(f"  {bucket:<28} {stats.counts[bucket]:6d}")
    print(f"  {'TOTAL EXAMINED':<28} {stats.examined:6d}")
    copied = sum(count for bucket, count in stats.counts.items() if bucket.startswith("COPY"))
    print(f"\n  COPIED={copied}   NOT COPIED={stats.examined - copied}")
    if stats.stopped_at is not None:
        # --max_count bounds how much is written, so a run examines more
        # entries than it copies: the ones it skips cost nothing.
        print(
            f"\n  STOPPED after copying {copied} (--max_count={stats.stopped_at}); "
            f"examined {stats.examined} to find them, "
            f"{stats.total - stats.examined} not examined"
        )

    if stats.applied_fuzzy:
        print(f"\nApplied fuzzy matches ({len(stats.applied_fuzzy)}):")
        for candidate, destination in sorted(set(stats.applied_fuzzy)):
            print(f"  {candidate:<30} -> {destination.relative:<34} ratio {destination.ratio:.3f}")

    if stats.missing_people:
        print(f"\nWARNING: filed, but these people have no directory ({len(stats.missing_people)}):")
        for name, person in stats.missing_people:
            print(f"  {person:<30} in {name}")

    if stats.blocked:
        print(f"\nFound, but the destination name is unusable ({len(stats.blocked)}):")
        for candidate, destination in sorted(set(stats.blocked), key=lambda row: row[0].casefold()):
            print(f"  {candidate[:30]:<30} -> {destination.relative}")

    unresolved = stats.unresolved
    if not unresolved:
        return
    # One line per distinct candidate: a name appearing in many entries
    # would otherwise fill the sample and hide every other name.
    seen: dict[str, tuple[str, Destination | None]] = {}
    for candidate, looked_for, near in unresolved:
        seen.setdefault(candidate, (looked_for, near))
    ordered = sorted(seen.items(), key=lambda item: item[0].casefold())
    shown = ordered[:SAMPLE_LIMIT]
    print(f"\nUnresolved ({len(seen)} distinct, showing {len(shown)}):")
    for candidate, (looked_for, near) in shown:
        line = f'  {candidate[:30]:<30} -> unable to locate "{looked_for}"'
        if near is not None:
            line = f"{line:<74} near miss: {near.relative} ({near.ratio:.2f})"
        print(line)


def _progress(stats: RunStats, name: str, outcome: str, *, dry_run: bool) -> None:
    """Print one complete line for a source entry that needs no copying."""
    prefix = "[dry-run] " if dry_run else ""
    print(f"[{stats.examined:5d}/{stats.total}] {prefix}{name[:46]:<46} {outcome}")


def _begin(stats: RunStats, name: str, candidate: str, *, dry_run: bool) -> None:
    """Print the opening of a line, before a copy that may take minutes.

    The line is left unterminated and flushed so the source being worked on
    is visible while the copy runs. ``_finish`` closes it.
    """
    prefix = "[dry-run] " if dry_run else ""
    print(
        f"[{stats.examined:5d}/{stats.total}] {prefix}{name[:46]:<46} {candidate} -> Processing",
        end="",
        flush=True,
    )


def _finish(outcome: str) -> None:
    """Close the line opened by ``_begin`` once the copy has returned."""
    print(f" --> Finished -> {outcome}", flush=True)


def list_entries(source_root: Path) -> tuple[list[str], set[str]]:
    """List the top level of a sort folder, without hidden entries.

    Args:
        source_root: The sort folder.

    Returns:
        A tuple of every entry name in order, and the names that are loose
        files. A file inside a folder is not listed.
    """
    sources = [name for name in sorted(os.listdir(source_root)) if not name.startswith(".")]
    return sources, {name for name in sources if (source_root / name).is_file()}


def run(
    source_root: Path,
    sources: list[str],
    resolver: Callable[[str], Resolution],
    *,
    max_count: int | None,
    dry_run: bool,
) -> RunStats:
    """Resolve and file every source entry, printing one line per entry.

    Args:
        source_root: The sort folder.
        sources: Entry names inside it, in the order to process them.
        resolver: Resolves one entry name.
        max_count: Stop once this many entries have been placed.
        dry_run: When True, resolve and report without writing.

    Returns:
        The run's accumulated statistics, for the report.
    """
    stats = RunStats(len(sources))
    for name in sources:
        if max_count is not None and stats.copied >= max_count:
            stats.stopped_at = max_count
            break
        stats.examined += 1
        result = resolver(name)
        stats.counts[result.outcome] = stats.counts.get(result.outcome, 0) + 1
        candidate = result.candidates[0] if result.candidates else name

        if not result.outcome.startswith("COPY"):
            stats.by_outcome.setdefault(result.outcome, []).append(name)
            # Only a candidate that could name something belongs in the
            # "unable to locate" list; an unidentifiable one gives the reader
            # nothing to look for.
            if result.outcome.startswith("BLOCKED") and result.near_miss is not None:
                # The target was found. What failed is its name, so this is
                # a renaming job, not a missing target.
                # With several candidates, any one may be the blocked one.
                stats.blocked.append((", ".join(result.candidates) or name, result.near_miss))
            elif result.outcome.startswith(("NO-TARGET", "BLOCKED")):
                stats.unresolved.append((candidate, candidate.replace(" ", "_"), result.near_miss))
            note = f" near miss: {result.near_miss.relative}" if result.near_miss else ""
            _progress(stats, name, f"{result.outcome}{note}", dry_run=dry_run)
            continue

        if result.outcome == "COPY fuzzy":
            stats.applied_fuzzy.append((result.candidates[0], result.destinations[0]))

        # Printed before the copy starts: a large source takes minutes, and
        # an unterminated line shows which one is being worked on meanwhile.
        _begin(stats, name, ", ".join(result.candidates) or name, dry_run=dry_run)
        placed, details = file_one(source_root / name, result.destinations, dry_run=dry_run)
        if placed:
            stats.copied += 1
        ratio = result.destinations[0].ratio
        score = f" (fuzzy {ratio:.2f})" if ratio < 1.0 else ""
        _finish(f"{'; '.join(details)}{score}")
        for person in result.missing:
            stats.missing_people.append((name, person))
            print(f'  WARNING: unable to locate "{person}", also named in this entry')
    return stats


def parse_paths(argv: list[str] | None, *, description: str, epilog: str, target_help: str, unit: str) -> argparse.Namespace | None:
    """Parse the command line shared by every sort filer.

    Both paths are required and neither has a default: a filer moves and
    deletes, so it must never act on a tree nobody named.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv[1:]``.
        description: The tool's one-line description.
        epilog: An example invocation.
        target_help: Help text for ``--target_path``.
        unit: What ``--max_count`` counts, e.g. "directories".

    Returns:
        The parsed arguments with both paths resolved, or None after
        printing help when either path is missing.
    """
    parser = argparse.ArgumentParser(description=description, epilog=epilog)
    parser.add_argument("--source_path", type=Path, help="directory holding the unsorted entries to file")
    parser.add_argument("--target_path", type=Path, help=target_help)
    parser.add_argument("--max_count", type=int, default=None, help=f"stop after this many {unit} have been copied")
    parser.add_argument("--dry-run", action="store_true", help="resolve and report without copying or deleting anything")
    args = parser.parse_args(argv)
    if args.source_path is None or args.target_path is None:
        parser.print_help()
        return None
    for label, path in (("--source_path", args.source_path), ("--target_path", args.target_path)):
        if not path.is_dir():
            parser.error(f"{label}: not a directory: {path}")
    if args.source_path.resolve() == args.target_path.resolve():
        parser.error("--source_path and --target_path must differ")
    args.source_path = args.source_path.resolve()
    args.target_path = args.target_path.resolve()
    return args
