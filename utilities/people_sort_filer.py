"""File folders and loose files from people_sort into the people tree.

Reads each directory name under ``people_sort``, extracts the person it
names, resolves that person against the existing ``people`` tree, and
copies the directory to ``people/<letter>/<person>/`` when a conforming
destination already exists.

A loose file is a file at the top level of the source folder. It is filed
only when its name is ``Title - Person - <video id>`` or
``fake-first_last-<number>``. A file inside a folder is never examined: it
moves with its folder.

The tool creates no person directories and renames nothing. Anything it
cannot resolve stays where it is.

Run with ``--dry-run`` to resolve and report without writing.
"""

from __future__ import annotations

import difflib
import re
import sys
from collections.abc import Callable
from pathlib import Path

if __package__ in (None, ""):
    # Run as a file, Python puts utilities/ on the import path rather than
    # the repository root, so the package imports below would not resolve.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
# The path line above must run first. Removable if these tools are only run with python -m.
from utilities import sort_filer_core as core
from utilities.sort_filer_core import (
    CJK,
    LEADING_ID,
    NEAR_MISS_FLOOR,
    Destination,
    Resolution,
    TreeIndex,
    best,
    classify,
    closest,
    exact_match,
    fuzzy_match,
    index_key,
)

# pylint: enable=wrong-import-position

# A neighbour under a different first letter is reported only well above the
# ordinary floor: the partition letter is part of a person identity, so
# crossing it needs a much stronger resemblance to be worth naming.
CROSS_LETTER_FLOOR = 0.75
# A candidate must be at least this long before a unique-prefix match is
# accepted: a short fragment extends too many names to identify anyone.
MIN_PREFIX_KEY = 8
# Non-letter partitions carry no person directories and are skipped.
IGNORED_PARTITIONS = frozenset({"Mind_and_Body", "Multi_Celebrity", "untranslated"})

TRAILING_ID = re.compile(r"\s*-\s*\d{4,}\s*$")
LEADING_BRACKET = re.compile(r"^\[([^\]]+)\]")
AI_PREFIX = re.compile(r"^AI[\s_]+", re.IGNORECASE)
# & and the word "and" separate people; | and " x " separate a person from a
# character, so only the left side of those is kept.
PERSON_SPLIT = re.compile(r"\s*(?:&|,|\s+and\s+)\s*")
# "|", " x " and " as " all introduce the character rather than another
# person: "Anya iChios as Rayne", "Sara Underwood as Bustice".
CHARACTER_SPLIT = re.compile(r"\s*(?:\||\s+x\s+|\s+as\s+|\s+dressed\s+as\s+)\s*", re.IGNORECASE)
# A role word may lead the name rather than stand alone: "Artist ViiperArt",
# "Coser Hoshilily". It labels what follows, so it is not part of the name.
LEADING_ROLE = re.compile(r"^(?:artist|cosplayer|coser|cosplay|model|photographer)s?\b[\s:_-]*", re.IGNORECASE)
# "X by Y" credits Y, so the person is on the right rather than the left.
BY_CREDIT = re.compile(r"\s+by\s+", re.IGNORECASE)
# Trailing junk removed from the extracted candidate, never from a destination.
CANDIDATE_JUNK = re.compile(
    r"[-_ ]+(cfakes|fakes|viper[_ ]?to|videos|instagram|onlyfans|patreon"
    r"|part\s*\d+|set\s*\d+|collection|image\s*set|photo\s*shoots?|photobook"
    r"|gravure|gallery|pack)[-_ ]*$",
    re.IGNORECASE,
)
# A bracketed or parenthesised tag at the end of a candidate is an aside —
# "(Queenie)", "[AI Generated]" — not part of the person's name. A mismatched
# closer appears in the data ("[AI Generated}"), so any closer is accepted.
# The leading (?=.) requires something before the tag: a candidate that is
# *entirely* parenthesised is the name itself, as in "(Tracy Scops)".
CANDIDATE_TAIL_TAG = re.compile(r"(?<=.)\s*[\[(][^\])}]*[\])}]\s*$")
# Two or more separators in a row, left behind when the text between them
# was removed. A single space or underscore inside a name is kept.
SEPARATOR_RUN = re.compile(r"[\s_]*[_\s]{2,}[\s_]*")
NAME_SUFFIX = re.compile(r"(chan|cosplay|cos|official|videos)$", re.IGNORECASE)
# A leading convention tag names a doujin event or a category, never a person:
# "(C85)", "(FF31)", "(Cosplay)", "(Cosplay Photo Collection)".
LEADING_TAG = re.compile(r"^\s*\((?:C\d+|FF\d+|COMIC\d*|Cosplay(?:\s[\w\s]+)?)\)\s*", re.IGNORECASE)
# A candidate that is only a category word names no one. Without this,
# "Cosplay" fuzzy-matches person directories that merely end in "_cosplay".
GENERIC_WORDS = frozenset(
    {
        "cosplay",
        "cosplayer",
        "misc",
        "artist",
        "manga",
        "doujinshi",
        "western",
        "teaser",
        "celebrity",
        "celebrities",
        "aigenerated",
        "textless",
        "unknown",
        "collection",
        "collections",
        "galleries",
        "favs",
        "favorites",
        "pinups",
        # Platform labels: "[Twitter] ZinieQ (@ZinieQ)" names where the
        # material came from, not who is in it.
        "twitter",
        "instagram",
        "patreon",
        "deviantart",
        "pixiv",
        "fanbox",
        "onlyfans",
        "tumblr",
        "facebook",
        "fantia",
        "weibo",
        "bcy",
    }
)


# "www.site.com - " names where the entry came from.
SITE_PREFIX = re.compile(r"^www\.\S+\s+-\s+", re.IGNORECASE)
# "Site.24.01.31.First.Last.Title" and "Site.2025.First.Last.Title". The
# opening word may be the person instead: "Handle.24.01.31.Title".
DOTTED_RELEASE = re.compile(r"^(?P<opening>[^.\s]+)\.(?:\d{2}\.\d{2}\.\d{2}|(?:19|20)\d{2})\.(?P<rest>\S+)$")
# "First Last 24 01 31 Title" and "Site 24 01 31 First Last Title".
DATED_RELEASE = re.compile(r"^(?P<opening>.+?)\s+\d{2}\s\d{2}\s\d{2}\s+(?P<rest>.+)$")
BRACKET_TAG = re.compile(r"\[[^\]]*\]")
# "Title_-_First_Last_[Site]", optionally opening with another "[Site]_".
CREDITED_TITLE = re.compile(r"^(?:\[(?P<site>[^\]]+)\]_)?(?P<title>.+)_-_(?P<people>[^\[\]]+)_\[[^\]]+\]$")
MIXED_CASE = re.compile(r"[a-z][A-Z]")
# Formats whose names are matched on exact keys only.
RELEASE_METHODS = frozenset({"M9 dotted release", "M10 dated release", "M11 credited title"})

# Directories in the tree named for a character or a site. The fallback
# formats read parts of a name that often hold these, so they skip them.
NOT_PEOPLE = frozenset({"sailormoon", "kimpossible", "tatsumaki", "nekochan", "vermeil", "saber", "cosplaydeviants"})
# A shorter key matches too many ordinary words to identify anyone.
MIN_FALLBACK_KEY = 4
CATEGORY_TAIL = re.compile(r"[\s_]+-[\s_]+(?:Cosplay|Misc|Western|Doujinshi|Image Set|Manga|Artist CG)\b.*$")
STATUS_TAIL = re.compile(r"\s+-\s+(?:ongoing|english|complete).*$")
AI_TAIL = re.compile(r"\s*[\[(<]?\s*AI[\s_]generated\s*[\])}>]?.*$", re.IGNORECASE)
LEADING_LABELS = re.compile(
    r"^(?:[\[【★](?:cosplay|misc|artist|blogspot|hentai-foundry|twitter|twittrt|patreon|pixiv)[\]】★]\s*)+",
    re.IGNORECASE,
)
# "First-Last.com_19.04.12.Title" and "Site.com_13.03.18.First.Last.Title".
SITE_DATED = re.compile(r"^(?P<opening>[\w-]+)\.com_\d{2}\.\d{2}\.\d{2}\.(?P<rest>.+)$")
# "Site 2025 First Last Title".
SITE_YEAR = re.compile(r"^\w+ (?:19|20)\d{2} (?P<rest>.+)$")
# "[Studio: Model] Title", with either width of colon.
STUDIO_BRACKET = re.compile(r"^[\[【](?P<studio>[^\]】:：]+)[:：][^\]】]*[\]】]")
# "Handle-Title", "Handle's Title", "Handle--Title".
GLUED_NAME = re.compile(r"^([^\-'’]+?)(?:['’]s\b|-+)(?=.)")
CREDIT_SPLIT = re.compile(r"\s*(?:&|,|\s+x\s+|\s+and\s+)\s*", re.IGNORECASE)
# "Title - Person - <11-character or long numeric video id>". The person may
# be labelled "fake", as in "Title - fake First Last - <video id>".
VIDEO_FILE = re.compile(r"^.+ - (?:[Ff]ake\s+)?(?P<people>.+?)\s+- (?:[\w-]{11}|\d{12,})(?: - .*)?$")
# "fake-first_last-031-tag".
FAKE_FILE = re.compile(r"^fake-(?P<people>[a-z_]+)-\d+")

HEX_BLOB = re.compile(r"^[0-9a-f]{8,}$", re.IGNORECASE)
# A date stands in for a name when the source was named after a capture
# session: "2023-03-14", "2023-10-17 02 52".
DATE_LIKE = re.compile(r"^\d{4}[-_ ]\d{1,2}[-_ ]\d{1,2}([-_ ]\d{1,2})*$")


def names_a_person(candidate: str) -> bool:
    """Return False when a candidate cannot be anyone's name.

    Four things reach this point that are not names: a bare category word
    ("Celebrity", "Artist"), a machine identifier left behind when the
    surrounding text was stripped ("c92d6975c0"), a capture date
    ("2023-03-14"), and a bare run of digits. Reporting these as an absent
    person is misleading — there is no person to be absent.

    A digits-and-underscores handle is a name, not an identifier: the tree
    files "0assult0" under "A", and would file "11_22" the same way.

    Args:
        candidate: The extracted person name.

    Returns:
        True when the candidate could name someone.
    """
    stripped = candidate.strip()
    if not stripped:
        return False
    if index_key(stripped) in GENERIC_WORDS:
        return False
    if HEX_BLOB.match(stripped) or DATE_LIKE.match(stripped):
        return False
    # A digits-and-underscores handle is a real name in this tree, which
    # files "0assult0" and would file "11_22" the same way. Only a bare run
    # of digits with no separator is rejected as an identifier.
    return any(character.isalpha() for character in stripped) or bool(re.search(r"\d[_-]\d", stripped))


def suffix_stripped_key(value: str) -> str:
    """Return the lookup key with a trailing role suffix removed.

    Resolves ``Oichi`` to ``oichi_chan`` and ``Adella`` to
    ``adella_cosplay``.

    Args:
        value: A person name or extracted candidate.

    Returns:
        The lookup key with ``_chan``, ``_cos``, ``_cosplay``,
        ``_official`` or ``_videos`` removed from the end.
    """
    return NAME_SUFFIX.sub("", index_key(value))


class PeopleIndex(TreeIndex):
    """Lookup index over the person directories in the people tree.

    Adds a suffix-stripped key per person directory to the exact key and
    aliases every tree index holds.
    """

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.stripped: dict[str, list[Destination]] = {}

    def _add(self, partition: str, name: str) -> None:
        """Register one person directory under both of its keys."""
        super()._add(partition, name)
        destination = self.destination(partition, name)
        self.stripped.setdefault(suffix_stripped_key(name), []).append(destination)


def clean_candidate(value: str) -> str:
    """Strip trailing junk from an extracted candidate.

    Removes source-site tails (``-cfakes``, ``-Viper_to``), platform tails
    (``-instagram``, ``-videos``), and sequence markers (``part 2``).
    Applied to the candidate only, never to a destination name.

    Args:
        value: The extracted candidate.

    Returns:
        The candidate with any trailing junk removed.
    """
    previous = None
    while previous != value:
        previous = value
        value = CANDIDATE_TAIL_TAG.sub("", value)
        value = CANDIDATE_JUNK.sub("", value).strip(" ,;&|_-–—")
    # A run of separators is left behind when text between two of them is
    # removed — "Tsurara Shirayuki __ 白雪" strips to "Tsurara Shirayuki __".
    # index_key() already ignores separators when matching, so this is for
    # the report, which prints the candidate as written.
    value = SEPARATOR_RUN.sub(" ", value)
    return value.strip(" ,;&|_-–—")


def strip_cjk(value: str) -> str:
    """Return the candidate with CJK characters removed.

    A handle is often written with its Latin and CJK forms run together —
    ``#雨波_HaneAme``, ``Byoru合集``, ``水淼Aqua`` — while the person
    directory carries only the Latin form. Removing the CJK characters
    leaves the name the tree is filed under.

    Args:
        value: The extracted candidate.

    Returns:
        The candidate with CJK removed and separators tidied, which is the
        empty string when nothing else remains.
    """
    remainder = re.sub(r"\s+", " ", CJK.sub(" ", value))
    return remainder.strip(" ,;&|_-–—()[]#:")


def extract(raw_name: str, index: PeopleIndex) -> tuple[list[str], str]:
    """Extract the person or people a source directory name refers to.

    Applies M1 through M7 in order; the first that matches wins. The index
    is consulted for the longest-known-prefix method, which is the only one
    that handles a name run into a title with no delimiter.

    Args:
        raw_name: The ``people_sort`` directory name.
        index: The people index, used for prefix arbitration.

    Returns:
        A tuple of the person candidates and the method name that produced
        them.
    """
    # M1: strip the trailing identifier, take segment 0.
    stem = TRAILING_ID.sub("", raw_name)
    segment = stem.split(" - ")[0].strip()
    # M7: a leading identifier precedes the person.
    segment = LEADING_ID.sub("", segment)
    # A leading event or category tag is never the person, and several may
    # stack: "(C85) (Cosplay Photo Collection) [Shooting Star's] ...".
    previous = None
    while previous != segment:
        previous = segment
        segment = LEADING_TAG.sub("", segment)

    # M2: a leading bracket holds the person. Its own contents are the name,
    # so a parenthesised aside inside it is kept — "[小丁(Fantasy Factory)]"
    # resolves through the second form, not by discarding it.
    bracket = LEADING_BRACKET.match(segment)
    if bracket and not names_a_person(bracket.group(1).strip()):
        # "[2023-03-14] Mojito" dates the capture and "[Cosplay] Luxlo"
        # labels it; either way the person follows. Skipped only when
        # something does follow — a name that is nothing but a bracket is
        # left alone rather than reduced to the empty string.
        remainder = segment[bracket.end() :].strip()
        if remainder:
            segment = remainder
            bracket = None
    if bracket:
        inner = bracket.group(1).strip()
        cleaned = clean_candidate(inner)
        # A bracket may hold several people: "[Alcoholy & Mik Allen]". The
        # same rule as M5 applies: one part must resolve, so a name merely
        # containing "&" or "and" is not split apart.
        shared = [clean_candidate(p.strip()) for p in PERSON_SPLIT.split(cleaned)]
        shared = [p for p in shared if p]
        if len(shared) > 1 and any(_resolves(p, index) for p in shared):
            return shared, "M2 bracket multi"
        if cleaned != inner and lookup(cleaned, index) is None and lookup(inner, index):
            # Stripping the aside lost the only name that resolves, so the
            # bracket's full contents are the person.
            return [inner], "M2 bracket"
        return [cleaned], "M2 bracket"

    # M3: an "AI " prefix precedes a celebrity name, cut at the hashtag tail.
    if AI_PREFIX.match(segment):
        body = AI_PREFIX.sub("", segment).split("#")[0]
        # A mismatched closer appears in the data ("[AI Generated}"), so accept
        # either bracket or brace as the end of the tag.
        body = re.sub(r"\[[^\]}]*[\]}]", "", body)
        body = re.sub(r"\s*\(.*?\)\s*", " ", body).strip(" -–—")
        body = clean_candidate(body)
        known = longest_known_prefix(body, index)
        if known:
            return [known], "M3 AI-prefix"
        return [" ".join(body.split()[:2])], "M3 AI-prefix"

    # "Artist - AlienAlly" and "Cosplayer - Baden" label the role in segment
    # 0 and name the person in segment 1, so step over the label.
    if index_key(segment) in GENERIC_WORDS:
        following = stem.split(" - ")[1:]
        if following:
            segment = LEADING_TAG.sub("", following[0].strip())
    elif LEADING_ROLE.match(segment):
        # "Artist ViiperArt" labels the name that follows it. Keep the
        # remainder only when something is left to be a name.
        remainder = LEADING_ROLE.sub("", segment).strip()
        if remainder and names_a_person(clean_candidate(remainder)):
            segment = remainder

    # "Darth Talon by Jannet Incosplay" credits the person on the RIGHT, the
    # opposite of every other separator here, so it is tried before the
    # character split consumes the line.
    if BY_CREDIT.search(segment):
        credited = clean_candidate(BY_CREDIT.split(segment)[-1].strip())
        if credited and lookup(credited, index) is not None:
            return [credited], "M8 by-credit"

    # A person|character or person x character pair keeps only the left side.
    segment = CHARACTER_SPLIT.split(segment)[0].strip()

    candidate = clean_candidate(segment)

    # M5: & and "and" separate people; a comma only sometimes does. The split is
    # taken only when some part resolves, so "Ongaku Cosplay, yuliyamori" and
    # "Caterpillarcos Asuka and Rei Plugsuits" are left whole for M6.
    parts = [clean_candidate(p.strip()) for p in PERSON_SPLIT.split(segment)]
    parts = [p for p in parts if p]
    if len(parts) > 1 and any(_resolves(p, index) for p in parts):
        return parts, "M5 multi"

    # M6: a known handle may be a prefix of a longer title with no delimiter.
    if not _resolves(candidate, index):
        known = longest_known_prefix(candidate, index)
        if known:
            return [known], "M6 known-prefix"
    return [candidate], "M1/M4 segment0"


def _strip_punctuation(value: str) -> str:
    """Return the value without leading or trailing punctuation."""
    return value.strip(" ,;&|_-–—")


def _resolves(candidate: str, index: PeopleIndex) -> bool:
    """Return True when a candidate matches the index without the fuzzy tier."""
    return exact_lookup(candidate, index) is not None


def longest_known_prefix(value: str, index: PeopleIndex, max_words: int = 5) -> str | None:
    """Return the longest leading word run that the index recognises.

    Resolves ``Caterpillarcos Asuka and Rei Plugsuits`` to
    ``Caterpillarcos`` and ``WaifuInvoker Raven | Teen Titans`` to
    ``WaifuInvoker``.

    Args:
        value: The candidate to test.
        index: The people index.
        max_words: The longest prefix to try, in words.

    Returns:
        The matching prefix, or None when no leading run is recognised.
    """
    # Underscores are word boundaries too: a name written entirely with them
    # ("Ai_Emilia_Clarke_Photoshoot") has no spaces to split on.
    words = [word for word in re.split(r"[\s_]+", value) if word]
    for length in range(min(len(words), max_words), 0, -1):
        prefix = _strip_punctuation(" ".join(words[:length]))
        if prefix and _resolves(prefix, index):
            return prefix
    return None


def _likely_name(words: list[str]) -> str:
    """Return the leading words that look like a name the tree does not hold.

    A handle in mixed case ("MollyRedWolf") stands alone. Any other name is
    taken as two words, stopping before "and".
    """
    if len(words) == 1 or words[1].casefold() == "and" or MIXED_CASE.search(words[0]):
        return words[0]
    return " ".join(words[:2])


def _leading_people(text: str, index: PeopleIndex) -> list[str]:
    """Return the people a release title opens with, joined by "And"."""
    remaining = [word for word in re.split(r"[\s._]+", BRACKET_TAG.sub(" ", text)) if _strip_punctuation(word)]
    people: list[str] = []
    while remaining:
        person = longest_known_prefix(" ".join(remaining), index) or _likely_name(remaining)
        people.append(person)
        remaining = remaining[len(person.split()) :]
        if len(remaining) < 2 or remaining[0].casefold() != "and":
            break
        remaining = remaining[1:]
    return people


def _split_people(text: str) -> list[str]:
    """Return the cleaned names in a field that holds only people."""
    parts = [clean_candidate(part) for part in PERSON_SPLIT.split(text.replace("_", " "))]
    return [part for part in parts if part]


def extract_release(raw_name: str, index: PeopleIndex) -> tuple[list[str], str] | None:
    """Extract the people from a name written in a release format.

    Recognises ``Site.24.01.31.First.Last.Title`` (or a bare year),
    ``First Last 24 01 31 Title``, and ``Title_-_First_Last_[Site]``. In the
    first two, the words before the date are the person when the tree holds
    them; otherwise a single word there is a site and the person follows
    the date.

    Args:
        raw_name: The source directory name, without a ``www.`` site prefix.
        index: The people index, which decides where a name ends.

    Returns:
        The person candidates and the method name, or None when the name is
        in no release format or its opening words already name a person.
    """
    dotted = DOTTED_RELEASE.match(raw_name)
    dated = dotted or DATED_RELEASE.match(raw_name)
    if dated:
        people = _split_people(dated.group("opening"))
        if " " not in dated.group("opening") and not any(_resolves(person, index) for person in people):
            people = _leading_people(dated.group("rest"), index)
        method = "M9 dotted release" if dotted else "M10 dated release"
        return (people, method) if people else None
    credited = CREDITED_TITLE.match(raw_name)
    if credited is None:
        return None
    site, title = credited.group("site") or "", credited.group("title")
    people = _split_people(credited.group("people"))
    if _resolves(site, index) or _resolves(title, index):
        return None
    if not any(_resolves(person, index) for person in people) and (site or longest_known_prefix(title, index)):
        return None
    return people, "M11 credited title"


def exact_lookup(candidate: str, index: PeopleIndex) -> Destination | None:
    """Return the match on the alias, exact, or suffix-stripped key, or None."""
    key = index_key(candidate)
    if not key or key in GENERIC_WORDS:
        return None
    match = exact_match(key, index)
    if match is not None:
        return match
    stripped = suffix_stripped_key(candidate)
    return best(index.stripped[stripped]) if stripped in index.stripped else None


def lookup(candidate: str, index: PeopleIndex) -> Destination | None:
    """Resolve one candidate to a person directory.

    Tries the alias dictionary, the exact key, the suffix-stripped key, and
    finally the fuzzy tier at or above ``FUZZY_THRESHOLD``.

    Args:
        candidate: The extracted person name.
        index: The people index.

    Returns:
        The matching destination, or None when nothing reaches the
        threshold. A non-conforming match is returned with
        ``conforming=False`` so the caller can report it as blocked.
    """
    key = index_key(candidate)
    if not key or key in GENERIC_WORDS:
        return None
    match = exact_lookup(candidate, index)
    if match is not None:
        return match
    match = fuzzy_match(key, index)
    if match is not None:
        return match

    # The tree may file a person under a longer name than the source uses —
    # "Shooting Star's" against "Shooting_Stars_Saku". Accepted only when
    # exactly one index key extends the candidate, so this never guesses
    # between two people who share an opening.
    if len(key) >= MIN_PREFIX_KEY:
        extends = [entries for stored, entries in index.exact.items() if stored.startswith(key)]
        if len(extends) == 1:
            return best(extends[0])

    # Last resort: a handle written with its Latin and CJK forms run
    # together is filed under the Latin form alone. Tried only after the
    # candidate as written has failed, so a name the tree really does hold
    # in CJK is never bypassed.
    without_cjk = strip_cjk(candidate)
    if without_cjk and without_cjk != candidate:
        return lookup(without_cjk, index)
    return None


def nearest(candidate: str, index: PeopleIndex) -> Destination | None:
    """Return the closest index entry above the near-miss floor.

    Used only for the report, to name a neighbour that did not qualify as a
    match. This is how a real match that scores below the threshold gets
    noticed.

    Args:
        candidate: The extracted person name.
        index: The people index.

    Returns:
        The nearest destination scoring at or above ``NEAR_MISS_FLOOR``, or
        None.
    """
    key = index_key(candidate)
    if not key:
        return None

    # A person is filed under their first letter, so a neighbour sharing it
    # is the one worth naming. difflib scores on character overlap with no
    # regard for position, and across letters that surfaces pairs with
    # nothing in common: "ABBIE_HUANG" against "Jamie_Chung" at 0.70.
    same_letter = [stored for stored in index.exact if stored[:1] == key[:1]]
    match = closest(key, same_letter, index, NEAR_MISS_FLOOR)
    if match is not None:
        return match

    # A different first letter is worth reporting only on a much stronger
    # resemblance, which is where a genuine variant such as "Anya Ichios"
    # against "i/i_Chios" still shows up. Compare on suffix-stripped keys so
    # a shared role word cannot manufacture the resemblance: "Aino Minako
    # Cosplay" against "samko_cosplay" scores 0.76 with "cosplay" on both
    # sides and 0.53 without it.
    bare = suffix_stripped_key(candidate)
    stripped_index = {suffix_stripped_key(stored): stored for stored in index.exact}
    close = difflib.get_close_matches(bare, list(stripped_index), n=1, cutoff=CROSS_LETTER_FLOOR)
    if not close:
        return None
    stored = stripped_index[close[0]]
    ratio = difflib.SequenceMatcher(None, bare, close[0]).ratio()
    return best(index.exact[stored])._replace(ratio=ratio)


def _known(text: str, index: PeopleIndex) -> str | None:
    """Return the text when it exactly names a person a fallback may use."""
    name = _strip_punctuation(text)
    if len(index_key(name)) < MIN_FALLBACK_KEY:
        return None
    match = exact_lookup(name, index)
    if match is None or not match.conforming or index_key(match.name) in NOT_PEOPLE:
        return None
    return name


def _known_opening(text: str, index: PeopleIndex, min_words: int = 1) -> str | None:
    """Return the longest run of up to four leading words that is a known person."""
    words = [word for word in re.split(r"[\s_.]+", text) if word]
    for length in range(min(len(words), 4), min_words - 1, -1):
        known = _known(" ".join(words[:length]), index)
        if known:
            return known
    return None


def _credits(text: str, index: PeopleIndex) -> list[str]:
    """Return every name in a list of people, known ones cut to their name.

    A first name alone does not identify a longer name, so a cut keeps at
    least two words.
    """
    parts = [part for part in CREDIT_SPLIT.split(text) if part.strip()]
    return [_known(part, index) or _known_opening(part, index, min_words=2) or clean_candidate(part) for part in parts]


def _from_site_release(name: str, index: PeopleIndex) -> list[str | None]:
    """Read ``Site.com_13.03.18.First.Last.Title`` and ``Site 2025 First Last Title``."""
    dated = SITE_DATED.match(name)
    if dated:
        return [_known(dated.group("opening"), index) or _known_opening(dated.group("rest"), index)]
    year = SITE_YEAR.match(name)
    return [_known_opening(year.group("rest"), index)] if year else []


def _from_label(name: str, index: PeopleIndex) -> list[str | None]:
    """Read the name after leading labels: ``[Cosplay][Misc] First Last``."""
    rest = LEADING_LABELS.sub("", name)
    if rest == name:
        return []
    bracket = re.match(r"^[\[(](.+?)[\])]", rest)
    return [_known(bracket.group(1) if bracket else re.split(r" - | \(|\[", rest)[0], index)]


def _from_studio_bracket(name: str, index: PeopleIndex) -> list[str | None]:
    """Read the studio from ``[Studio: Model] Title``."""
    bracket = STUDIO_BRACKET.match(name)
    return [_known(bracket.group("studio"), index) or _known(strip_cjk(bracket.group("studio")), index)] if bracket else []


def _from_by_credit(name: str, index: PeopleIndex) -> list[str | None]:
    """Read ``Title by First Last``, which may credit several people."""
    title = AI_TAIL.sub("", CATEGORY_TAIL.sub("", TRAILING_ID.sub("", name)))
    credit = re.search(r"\sby\s+(.+)$", title, re.IGNORECASE)
    return [*_credits(credit.group(1), index)] if credit else []


def _from_later_bracket(name: str, index: PeopleIndex) -> list[str | None]:
    """Read ``Title [Creator]``."""
    return [_known(text, index) for text in re.findall(r"(?<=.)\[([^\]]+)\]", CATEGORY_TAIL.sub("", name))]


def _from_parentheses(name: str, index: PeopleIndex) -> list[str | None]:
    """Read ``Character (Person)``."""
    return [_known(text, index) for text in re.findall(r"(?<=.)\(([^)]+)\)", CATEGORY_TAIL.sub("", name))]


def _from_last_part(name: str, index: PeopleIndex) -> list[str | None]:
    """Read ``Character - Person``.

    A name with a category is ``Person - Character - Cosplay``, so its last
    part is not a person.
    """
    if CATEGORY_TAIL.search(name):
        return []
    parts = re.split(r"\s+[-–]\s+", STATUS_TAIL.sub("", TRAILING_ID.sub("", name)))
    return [_known(parts[-1], index)] if len(parts) > 1 else []


def _from_before_ai_tag(name: str, index: PeopleIndex) -> list[str | None]:
    """Read ``Character Person [AI Generated]``; a leading bracket is the creator."""
    words = AI_TAIL.sub("", name).split()
    if name.startswith(("[", "【", "(")) or not AI_TAIL.search(name) or len(words) < 2:
        return []
    return [_known(" ".join(words[-2:]), index) or _known(words[-1], index)]


def _from_glued_opening(name: str, index: PeopleIndex) -> list[str | None]:
    """Read ``Person-Title`` and ``Person's Title``."""
    opening = GLUED_NAME.match(name)
    return [_known(opening.group(1), index) or _known(strip_cjk(opening.group(1)), index)] if opening else []


# Tried in order on a folder that names nobody in its usual place.
FALLBACK_FORMATS: tuple[tuple[str, Callable[[str, PeopleIndex], list[str | None]]], ...] = (
    ("F1 site release", _from_site_release),
    ("F2 label", _from_label),
    ("F3 studio bracket", _from_studio_bracket),
    ("F4 by-credit", _from_by_credit),
    ("F5 later bracket", _from_later_bracket),
    ("F6 parentheses", _from_parentheses),
    ("F7 last part", _from_last_part),
    ("F8 before AI tag", _from_before_ai_tag),
    ("F9 glued opening", _from_glued_opening),
)


def extract_fallback(name: str, index: PeopleIndex) -> tuple[list[str], str] | None:
    """Extract a known person from the less usual places in a folder name.

    Args:
        name: The source folder name.
        index: The people index; only an exact match in it counts.

    Returns:
        The person candidates and the method name, or None when no format
        reaches a known person.
    """
    for method, read in FALLBACK_FORMATS:
        people = list(dict.fromkeys(person for person in read(name, index) if person))
        if any(_known(person, index) for person in people):
            return people, method
    return None


def _match_people(
    candidates: list[str],
    method: str,
    index: PeopleIndex,
    find: Callable[[str, PeopleIndex], Destination | None],
) -> Resolution | None:
    """Return the resolution for the candidates ``find`` matches, or None."""
    matches = [find(candidate, index) for candidate in candidates]
    found = [match for match in matches if match is not None]
    if not found:
        return None
    result = classify(found, candidates, method)
    missing = tuple(candidate for candidate, match in zip(candidates, matches) if match is None)
    if missing and result.outcome.startswith("COPY"):
        result = result._replace(outcome="COPY partial", missing=missing)
    return result


def resolve_file(raw_name: str, index: PeopleIndex) -> Resolution:
    """Resolve one loose file, a file at the top level of the source folder.

    Only ``Title - Person - <video id>`` and ``fake-first_last-<number>``
    are read, and only an exact match is filed.

    Args:
        raw_name: The file name, with its extension.
        index: The people index.

    Returns:
        The resolution. A file in neither format is IGNORED.
    """
    stem = Path(raw_name).stem
    video = VIDEO_FILE.match(stem)
    named = video or FAKE_FILE.match(stem)
    people = [person for person in _credits(named.group("people"), index) if names_a_person(person)] if named else []
    if not people:
        return Resolution("IGNORED file, no person", [], "no file format", [], None)
    method = "L1 video file" if video else "L2 fake file"
    return _match_people(people, method, index, exact_lookup) or Resolution("NO-TARGET absent", people, method, [], nearest(people[0], index))


def _unresolved(usable: list[str], candidates: list[str], method: str, index: PeopleIndex) -> Resolution:
    """Return the resolution for a folder whose candidates all matched nobody."""
    primary = usable[0]
    near = nearest(primary, index)
    if len(usable) > 1:
        return Resolution("BLOCKED person absent", candidates, method, [], near)
    if not names_a_person(primary):
        return Resolution("UNIDENTIFIABLE", candidates, method, [], None)
    if CJK.search(primary):
        return Resolution("NO-TARGET CJK", candidates, method, [], near)
    outcome = "UNIDENTIFIABLE" if len(primary.split()) >= 5 else "NO-TARGET absent"
    return Resolution(outcome, candidates, method, [], near)


def resolve(raw_name: str, index: PeopleIndex) -> Resolution:
    """Resolve one source directory to its destinations.

    The directory goes to every person it names who has a directory, and the
    others are returned as ``missing``. Nothing is copied when nobody named
    has one, or when a matched directory's name is non-conforming. When the
    usual formats reach nobody, ``FALLBACK_FORMATS`` are tried.

    Args:
        raw_name: The ``people_sort`` directory name.
        index: The people index.

    Returns:
        The resolution, naming the outcome bucket and any destinations.
    """
    name = SITE_PREFIX.sub("", raw_name)
    candidates, method = extract_release(name, index) or extract(name, index)
    usable = [c for c in candidates if len(c.strip()) >= 2]
    find = exact_lookup if method in RELEASE_METHODS else lookup
    result = _match_people(usable, method, index, find)
    if result is not None:
        return result
    fallback = extract_fallback(name, index)
    if fallback is not None:
        result = _match_people(*fallback, index, exact_lookup)
        if result is not None:
            return result
    if not usable:
        return Resolution("UNIDENTIFIABLE", candidates, method, [], None)
    return _unresolved(usable, candidates, method, index)


def main(argv: list[str] | None = None) -> int:
    """Resolve and file every folder and loose file in people_sort.

    Only the top level of the source folder is listed, so a file inside a
    folder is filed as part of that folder.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv[1:]``.

    Returns:
        Process exit status.
    """
    args = core.parse_paths(
        argv,
        description=__doc__.splitlines()[0],
        epilog=("example: python -m utilities.people_sort_filer --source_path /volume/people_sort " "--target_path /volume/people --dry-run"),
        target_help="the people tree, holding <partition letter>/<person> directories",
        unit="entries",
    )
    if args is None:
        return 1

    try:
        index = PeopleIndex.build(args.target_path, IGNORED_PARTITIONS, source_root=args.source_path)
    except core.AliasesNotSupportedError as error:
        print(error, file=sys.stderr)
        return 1
    source_root = args.source_path
    sources, files = core.list_entries(source_root)
    stats = core.run(
        source_root,
        sources,
        lambda name: resolve_file(name, index) if name in files else resolve(name, index),
        max_count=args.max_count,
        dry_run=args.dry_run,
    )
    core.write_report(stats, source_label="people_sort entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
