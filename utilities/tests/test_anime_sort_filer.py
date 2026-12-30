"""Tests for the Anime_Sort filer.

Nothing here reads the real media volumes: the show index is built from a
fixture tree under ``tmp_path``.
"""

from __future__ import annotations

import pytest
from utilities import anime_sort_filer as filer
from utilities import sort_filer_core as core


@pytest.fixture(name="anime_tree")
def fixture_anime_tree(tmp_path):
    """Build a small anime tree and return its root."""
    root = tmp_path / "anime"
    for partition, name in [
        ("A", "Azur_Lane"),
        ("A", "attack_on_titan"),
        ("C", "code_geass"),
        ("C", "cowboy_bebop"),
        ("D", "Dead or Alive"),  # non-conforming: spaces
        ("F", "Fate"),
        ("F", "fire_emblem"),
        ("G", "Gundam"),
        ("H", "High_school_of_the_dead"),
        ("M", "maid"),
        ("R", "Ranma"),
        ("R", "RWBY"),
        ("D", "dolls_frontline"),
        ("A", "Ai_Yori_Aoshi"),
        ("D", "Disney"),
        ("Unsorted", "Hidden_Show"),
    ]:
        (root / partition / name).mkdir(parents=True)
    return root


@pytest.fixture(name="index")
def fixture_index(anime_tree):
    """Return a show index over the fixture tree, with one alias."""
    index = core.TreeIndex.build(anime_tree, filer.IGNORED_PARTITIONS)
    index.aliases[core.index_key("girls frontline")] = index.destination("D", "dolls_frontline")
    return index


def shows(result):
    """Return the destinations of a resolution as ``<letter>/<show>``."""
    return [destination.relative for destination in result.destinations]


class TestWholeShow:
    """A directory named by a show title and nothing else is left in place."""

    def test_exact_title_is_reported_not_filed(self, index):
        """The key ignores case and separators, so "azur lane" is the title."""
        for name in ("Azur_Lane", "azur lane", "AzurLane"):
            result = filer.resolve(name, index)
            assert result.outcome == "WHOLE-SHOW", name
            assert result.destinations == []

    def test_alias_title_is_a_whole_title(self, index):
        """An alias names the show as surely as its directory does."""
        assert filer.resolve("girls frontline", index).outcome == "WHOLE-SHOW"

    def test_a_fuzzy_resemblance_is_not_a_whole_title(self, index):
        """Only an exact title counts; a variant spelling is filed."""
        result = filer.resolve("Gundamm", index)
        assert result.outcome == "COPY fuzzy"
        assert shows(result) == ["G/Gundam"]

    def test_a_name_holding_the_title_among_other_words_is_filed(self, index):
        """The show named inside a longer name is not a whole title."""
        result = filer.resolve("[Mosin] Busujima Saeko (Highschool of The Dead) [AI Generated]", index)
        assert result.outcome == "COPY"
        assert shows(result) == ["H/High_school_of_the_dead"]

    def test_a_file_is_never_a_whole_show(self, index):
        """The rule is about directories; a file named for a show is filed."""
        assert filer.resolve("Gundam.zip", index, is_file=True).outcome == "COPY"


class TestExtraction:
    """S1 to S4, each on the name form it exists for."""

    def test_tagged_series_field(self, index):
        """S1: the series field of the gallery-site tail names the show."""
        result = filer.resolve("[kaistar] Weiss Schnee 3 [AI Generated] - Misc - weiss schnee - rwby - 3914572", index)
        assert shows(result) == ["R/RWBY"]
        assert result.method == "S1 tagged series"

    def test_tagged_series_field_may_extend_the_show_name(self, index):
        """S1: "ranma 12" is filed under "Ranma"."""
        result = filer.resolve("[jerry1805] Tendou Akane [AI Generated] - Misc - akane tendo - ranma 12 - 4000001", index)
        assert shows(result) == ["R/Ranma"]

    def test_several_series_file_into_every_existing_show(self, index):
        """S1: each listed series with a directory receives a copy, once."""
        name = "(Uncensored) Waifu Cucker [AI Generated] - Misc - celica, faye valentine - " "cowboy bebop, fire emblem, fire emblem gaiden - 3955705"
        result = filer.resolve(name, index)
        assert result.outcome == "COPY-MULTI"
        assert shows(result) == ["C/cowboy_bebop", "F/fire_emblem"]

    def test_tagged_name_does_not_fall_back_to_its_opening_word(self, index):
        """ "Maid Helen Parr" is a theme and a character, not the show "maid"."""
        name = "[Dreamland AI] Maid Helen Parr (The Incredibles) [AI Generated] - Misc - helen parr - the incredibles - 3971390"
        result = filer.resolve(name, index)
        assert result.outcome == "NO-TARGET absent"
        assert result.candidates == ["the incredibles"]

    def test_parenthetical_with_a_translated_title(self, index):
        """S2: "(Code Geass_反叛的鲁路修)" pairs the show with its translation."""
        result = filer.resolve("[Conterfeit]星之迟迟 - C.C（Code Geass_反叛的鲁路修）", index)
        assert shows(result) == ["C/code_geass"]
        assert result.method == "S2 parenthetical"

    def test_parenthetical_may_extend_the_show_name(self, index):
        """S2: "(Fate Grand Order)" is filed under "Fate"."""
        assert shows(filer.resolve("[醉宮 Yomiya] スカサハ (Fate Grand Order)", index)) == ["F/Fate"]

    def test_leading_show_name(self, index):
        """S3: a show opening an untagged name, here a loose file."""
        result = filer.resolve("Gundam - Next 03 - Gundam Wing.zip", index, is_file=True)
        assert shows(result) == ["G/Gundam"]
        assert result.method == "S3 known-prefix"

    def test_segment_names_the_show(self, index):
        """S4: a " - " segment after the character is the show."""
        result = filer.resolve("[Lightning] 【Premium】 Mikasa Ackerman - Attack on Titan (Patreon) [AI Generated]", index)
        assert shows(result) == ["A/attack_on_titan"]


class TestOutcomes:
    """What is placed, blocked, reported, and ignored."""

    def test_non_conforming_show_is_blocked(self, index):
        """A show directory with spaces is reported and never written to."""
        result = filer.resolve("Kasumi - Cosplay - kasumi - dead or alive - 4000002", index)
        assert result.outcome == "BLOCKED non-conforming"
        assert result.near_miss.relative == "D/Dead or Alive"
        assert result.destinations == []

    def test_file_naming_no_show_is_ignored(self, index):
        """A file that identifies no show is not an unresolved show."""
        assert filer.resolve("wakeup.jpg", index, is_file=True).outcome == "IGNORED file, no show"

    def test_directory_naming_no_show_is_unresolved(self, index):
        """A directory whose show is absent is reported with its candidate."""
        result = filer.resolve("[vilacrym] Rinko [AI Generated] - Misc - rinko - taimanin yukikaze - 3841893", index)
        assert result.outcome == "NO-TARGET absent"
        assert result.candidates == ["taimanin yukikaze"]

    def test_unsorted_partition_is_not_indexed(self, index):
        """Unsorted holds loose images, not shows."""
        assert filer.lookup("Hidden_Show", index) is None

    def test_generic_series_names_no_show(self, index):
        """A series field of "none" or "original" names nothing."""
        result = filer.resolve("[Tousyoku] Manga 1-7 [English] - Doujinshi -  - original - 3945494", index)
        assert result.outcome in {"NO-TARGET absent", "UNIDENTIFIABLE"}
        assert result.candidates != ["original"]


class TestRun:
    """The tool end to end, in dry-run mode, over a fixture sort folder."""

    def test_dry_run_files_directories_and_files_and_writes_nothing(self, anime_tree, tmp_path, capsys):
        """Every entry is examined; nothing moves; the report has its sections."""
        source = tmp_path / "Anime_Sort"
        (source / "Azur_Lane").mkdir(parents=True)
        (source / "[maldo] Ruby Rose [AI Generated] - Misc - ruby rose - rwby - 3901775").mkdir()
        (source / "Gundam - next - 08.zip").write_bytes(b"zip")
        (source / "wakeup.jpg").write_bytes(b"jpg")

        assert filer.main(["--source_path", str(source), "--target_path", str(anime_tree), "--dry-run"]) == 0

        out = capsys.readouterr().out
        assert "would copy to R/RWBY/[maldo] Ruby Rose" in out
        assert "would copy to G/Gundam/Gundam - next - 08.zip" in out
        assert "Whole-show directories, left in place (1):\n  Azur_Lane" in out
        assert "wakeup" not in out.split("TOTAL EXAMINED")[1]
        assert len(list(source.iterdir())) == 4
        assert not (anime_tree / "R" / "RWBY" / "[maldo] Ruby Rose [AI Generated] - Misc - ruby rose - rwby - 3901775").exists()

    def test_real_run_moves_a_file_into_its_show(self, anime_tree, tmp_path):
        """A loose file leaves the sort folder and lands in the show."""
        source = tmp_path / "Anime_Sort"
        source.mkdir()
        (source / "Gundam - next - 08.zip").write_bytes(b"zip")

        assert filer.main(["--source_path", str(source), "--target_path", str(anime_tree)]) == 0

        assert (anime_tree / "G" / "Gundam" / "Gundam - next - 08.zip").read_bytes() == b"zip"
        assert not (source / "Gundam - next - 08.zip").exists()

    def test_whole_show_directory_stays_on_a_real_run(self, anime_tree, tmp_path):
        """Decision: a whole-show directory is reported and not moved."""
        source = tmp_path / "Anime_Sort"
        (source / "Azur_Lane" / "inner").mkdir(parents=True)

        filer.main(["--source_path", str(source), "--target_path", str(anime_tree)])

        assert (source / "Azur_Lane" / "inner").is_dir()
        assert not (anime_tree / "A" / "Azur_Lane" / "Azur_Lane").exists()

    def test_report_lists_an_alias_pointing_outside_the_tree(self, index, capsys):
        """An alias into another tree is not a synonym and is named."""
        index.outside_aliases.append(("caterpillarcos (see Aleksandra_bodler).alias", "/people/A/Aleksandra_Bodler"))
        filer.write_anime_report(core.RunStats(0), index)
        out = capsys.readouterr().out
        assert "caterpillarcos (see Aleksandra_bodler).alias points outside the anime tree" in out

    def test_no_arguments_shows_help_and_fails(self, capsys):
        """A tool that moves and deletes must not run on an assumed tree."""
        assert filer.main([]) == 1
        assert "usage:" in capsys.readouterr().out


def test_a_show_matched_twice_keeps_its_first_position(index):
    """The last destination is the one the source is moved to, so order matters."""
    name = "Crossover [AI Generated] - Misc - a, b - rwby, cowboy bebop, rwby - 4000003"
    assert shows(filer.resolve(name, index)) == ["R/RWBY", "C/cowboy_bebop"]


def test_blocked_line_names_every_series_in_the_entry(anime_tree, tmp_path, capsys):
    """The first series is not necessarily the one that hit the blocked show."""
    source = tmp_path / "Anime_Sort"
    (source / "Crossover - Western - a, b - kim possible, dead or alive - 4038079").mkdir(parents=True)
    filer.main(["--source_path", str(source), "--target_path", str(anime_tree), "--dry-run"])
    assert "kim possible, dead or alive" in capsys.readouterr().out.split("unusable")[1]


def test_ai_prefix_is_stripped(index):
    """ "AI Disney Princesses" is filed under the show that follows the prefix."""
    result = filer.resolve("2680175 AI Disney Princesses (Textless) [AI Generated]", index)
    assert shows(result) == ["D/Disney"]
    assert filer.resolve("AI wifus [AI Generated] - Misc - 2913342", index).candidates == ["wifus - Misc"]


def test_ai_prefix_is_kept_when_a_show_begins_with_it(index):
    """ "Ai Yori Aoshi" is a show, not a prefix."""
    result = filer.resolve("Ai Yori Aoshi Kaoru Sakuraba Swimsuit", index)
    assert shows(result) == ["A/Ai_Yori_Aoshi"]
    assert result.method == "S3 known-prefix"
