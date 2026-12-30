"""File entries from Anime_Sort into the anime tree by resolved show.

Reads each directory and file name under ``Anime_Sort``, extracts the show
it names, resolves that show against the existing ``anime`` tree, and moves
the entry to ``anime/<letter>/<show>/`` when a conforming show directory
already exists.

A directory whose whole name is a show title is reported and left in
place. A file whose name identifies no show is left in place and not
reported. The tool creates no show directories and renames nothing.

Run with ``--dry-run`` to resolve and report without writing.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    # Run as a file, Python puts utilities/ on the import path rather than
    # the repository root, so the package imports below would not resolve.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
# The path line above must run first. Removable if these tools are only run with python -m.
from utilities import sort_filer_core as core
from utilities.sort_filer_core import (
    NEAR_MISS_FLOOR,
    Destination,
    Resolution,
    TreeIndex,
    classify,
    closest,
    exact_match,
    fuzzy_match,
    index_key,
)

# pylint: enable=wrong-import-position

# A neighbour under a different first letter is reported only well above the
# ordinary floor, since difflib scores character overlap regardless of order.
CROSS_LETTER_FLOOR = 0.75
# Loose images, not show directories.
IGNORED_PARTITIONS = frozenset({"Unsorted"})

TRAILING_ID = re.compile(r"\s*-\s*\d{4,}\s*$")
LEADING_ID = re.compile(r"^\d{5,}[_ ]+")
# "AI Disney Princesses": the prefix says how the set was made, not what it is.
AI_PREFIX = re.compile(r"^AI[\s_]+", re.IGNORECASE)
# A leading "[artist]", "【artist】" or "(event)" credits who made it.
LEADING_CREDIT = re.compile(r"^\s*(?:\[[^\]]*\]|【[^】]*】|\([^)]*\))\s*")
PARENTHETICAL = re.compile(r"[(（]([^()（）]+)[)）]")
BRACKETED = re.compile(r"\[[^\]]*\]|【[^】]*】")
# Inside a parenthetical, a show may be paired with its translated title:
# "(Code Geass_反叛的鲁路修)", "(Sailor Saturn／Tomoe Hotaru)".
TITLE_SPLIT = re.compile(r"\s*[_／/|]\s*")
# The gallery-site tail: "<title> - <category> - <characters> - <series> - <id>".
TAGGED_CATEGORIES = frozenset(
    {
        "misc",
        "western",
        "cosplay",
        "doujinshi",
        "nonh",
        "imageset",
        "artistcg",
        "gamecg",
        "manga",
        "asianporn",
    }
)
# A candidate that is only one of these names no show.
GENERIC_WORDS = frozenset(
    {
        "none",
        "original",
        "misc",
        "various",
        "cosplay",
        "aigenerated",
        "textless",
        "english",
        "digital",
        "uncensored",
        "highquality",
        "patreon",
        "pixiv",
        "fanbox",
        "twitter",
        "booth",
        "ongoing",
        "mtl",
    }
)


def _usable(candidate: str) -> bool:
    """Return True when a candidate could name a show."""
    key = index_key(candidate)
    return len(key) >= 2 and key not in GENERIC_WORDS and not key.isdigit()


def tagged_series(name: str) -> list[str] | None:
    """Return the series field of a gallery-site tagged name.

    ``… - Misc - kallen stadtfeld - code geass - 3981946`` yields
    ``["code geass"]``; a comma-separated field yields one entry per series.

    Returns:
        The series names, or None when the name is not in the tagged form.
    """
    parts = name.split(" - ")
    if len(parts) < 5 or not parts[-1].strip().isdigit():
        return None
    if index_key(parts[-4]) not in TAGGED_CATEGORIES:
        return None
    return [series.strip() for series in parts[-2].split(",") if _usable(series)]


def remainder(name: str) -> str:
    """Return the name with ids, the leading credit and bracketed tags removed."""
    value = TRAILING_ID.sub("", name)
    value = LEADING_ID.sub("", value)
    previous = None
    while previous != value:
        previous = value
        value = LEADING_CREDIT.sub("", value)
    value = BRACKETED.sub(" ", value)
    return re.sub(r"\s+", " ", value).strip(" -_–—")


def extract(name: str, index: TreeIndex) -> tuple[list[str], str]:
    """Extract the show or shows an entry name refers to.

    Applies S1 through S4 in order; the first that yields a candidate
    resolving against the index wins. When none resolves, the first
    candidate any method proposed is returned so the report can name it.

    Args:
        name: The entry name, without the extension for a file.
        index: The show index.

    Returns:
        A tuple of the show candidates and the method that produced them.
    """
    fallback: tuple[list[str], str] | None = None

    # S1: the series field of the gallery-site tail.
    series = tagged_series(name)
    if series is not None:
        # A field may extend a show's name: "ranma 12" is filed under "Ranma".
        shows = [lookup(s, index) and s or longest_known_prefix(s, index) or s for s in series]
        if any(lookup(s, index) for s in shows):
            return shows, "S1 tagged series"
        if series:
            fallback = (series, "S1 tagged series")

    # S2: a parenthetical names the show, "[Mosin] Saeko (Highschool of The Dead)".
    stem = TRAILING_ID.sub("", name)
    for inner in reversed(PARENTHETICAL.findall(stem)):
        for part in [inner, *TITLE_SPLIT.split(inner)]:
            if _usable(part) and lookup(part, index):
                return [part.strip()], "S2 parenthetical"
            known = longest_known_prefix(part, index)
            if known:
                return [known], "S2 parenthetical"
        if fallback is None and _usable(inner):
            fallback = ([inner.strip()], "S2 parenthetical")

    rest = remainder(name)
    # Kept when a show begins with it: "Ai Yori Aoshi".
    if AI_PREFIX.match(rest) and not longest_known_prefix(rest, index):
        rest = AI_PREFIX.sub("", rest)
    without_asides = PARENTHETICAL.sub(" ", rest).strip(" -_")

    # S3: a known show leads the name, "Gundam - Next 03", "AzurLane - Atago".
    # Skipped for a tagged name, whose title opens with a character or a
    # theme: "Maid Helen Parr" is not the show "maid".
    known = None if series is not None else longest_known_prefix(without_asides, index)
    if known:
        return [known], "S3 known-prefix"

    # S4: a " - " segment of what remains is the show.
    for segment in without_asides.split(" - "):
        if _usable(segment) and lookup(segment, index):
            return [segment.strip()], "S4 segment"

    if fallback is not None:
        return fallback
    return [without_asides or rest], "S4 segment"


def _resolves(candidate: str, index: TreeIndex) -> bool:
    """Return True when a candidate matches the index without the fuzzy tier."""
    key = index_key(candidate)
    return key in index.aliases or key in index.exact


def longest_known_prefix(value: str, index: TreeIndex, max_words: int = 6) -> str | None:
    """Return the longest leading word run that names a known show."""
    words = [word for word in re.split(r"[\s_]+", value) if word]
    for length in range(min(len(words), max_words), 0, -1):
        prefix = " ".join(words[:length]).strip(" ,;&|-–—:")
        if _usable(prefix) and _resolves(prefix, index):
            return prefix
    return None


def lookup(candidate: str, index: TreeIndex) -> Destination | None:
    """Resolve one candidate to a show directory.

    Tries the alias dictionary, the exact key, and the fuzzy tier at or
    above ``FUZZY_THRESHOLD`` against aliases and then show names.

    Returns:
        The matching destination, or None. A non-conforming match is
        returned with ``conforming=False`` so the caller can report it.
    """
    if not _usable(candidate):
        return None
    key = index_key(candidate)
    return exact_match(key, index) or fuzzy_match(key, index)


def nearest(candidate: str, index: TreeIndex) -> Destination | None:
    """Return the closest show above the near-miss floor, for the report."""
    key = index_key(candidate)
    if not key:
        return None
    same_letter = [stored for stored in index.exact if stored[:1] == key[:1]]
    return closest(key, same_letter, index, NEAR_MISS_FLOOR) or closest(key, list(index.exact), index, CROSS_LETTER_FLOOR)


def whole_title(name: str, index: TreeIndex) -> Destination | None:
    """Return the show a directory name is, when it is that title and nothing else.

    The comparison is exact on ``index_key()`` against show names and alias
    names; a fuzzy resemblance does not make a name a whole title.
    """
    return exact_match(index_key(name), index)


def resolve(name: str, index: TreeIndex, *, is_file: bool = False) -> Resolution:
    """Resolve one source entry to its destinations.

    Every series that resolves must reach a conforming show directory; if
    one is blocked, nothing is placed. A series in a list that matches no
    show directory is skipped.

    Args:
        name: The entry's name.
        index: The show index.
        is_file: True for a loose file, whose extension is ignored and
            which is ignored entirely when no show is found.

    Returns:
        The resolution, naming the outcome bucket and any destinations.
    """
    title = Path(name).stem if is_file else name
    if not is_file:
        whole = whole_title(title, index)
        if whole is not None:
            return Resolution("WHOLE-SHOW", [whole.relative], "whole title", [], None)

    candidates, method = extract(title, index)
    matches = [lookup(c, index) for c in candidates]
    # One show matched twice ("macross, macross 7") is one destination; the
    # first match, and its position, are kept.
    found: list[Destination] = []
    for match in matches:
        if match is not None and match.relative not in {f.relative for f in found}:
            found.append(match)

    if not found:
        if is_file:
            return Resolution("IGNORED file, no show", candidates, method, [], None)
        primary = candidates[0] if candidates else ""
        if not _usable(primary):
            return Resolution("UNIDENTIFIABLE", candidates, method, [], None)
        return Resolution("NO-TARGET absent", candidates, method, [], nearest(primary, index))

    return classify(found, candidates, method)


def write_anime_report(stats: core.RunStats, index: TreeIndex) -> None:
    """Print the sections this tool adds after the shared report."""
    whole = stats.by_outcome.get("WHOLE-SHOW", [])
    if whole:
        print(f"\nWhole-show directories, left in place ({len(whole)}):")
        for name in sorted(whole, key=str.casefold):
            print(f"  {name}")
    problems = [(name, "does not resolve") for name in index.broken_aliases]
    problems += [(name, f"points outside the anime tree: {target}") for name, target in index.outside_aliases]
    if problems:
        print(f"\nAliases not used ({len(problems)}):")
        for name, reason in sorted(problems):
            print(f"  {name} {reason}")


def main(argv: list[str] | None = None) -> int:
    """Resolve and file every entry under Anime_Sort.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv[1:]``.

    Returns:
        Process exit status.
    """
    args = core.parse_paths(
        argv,
        description=__doc__.splitlines()[0],
        epilog=("example: python -m utilities.anime_sort_filer --source_path /volume/Anime_Sort " "--target_path /volume/anime --dry-run"),
        target_help="the anime tree, holding <partition letter>/<show> directories",
        unit="entries",
    )
    if args is None:
        return 1

    try:
        index = TreeIndex.build(args.target_path, IGNORED_PARTITIONS, source_root=args.source_path)
    except core.AliasesNotSupportedError as error:
        print(error, file=sys.stderr)
        return 1
    source_root = args.source_path
    sources, files = core.list_entries(source_root)
    stats = core.run(
        source_root,
        sources,
        lambda name: resolve(name, index, is_file=name in files),
        max_count=args.max_count,
        dry_run=args.dry_run,
    )
    core.write_report(stats, source_label="Anime_Sort entries")
    write_anime_report(stats, index)
    return 0


if __name__ == "__main__":
    sys.exit(main())
