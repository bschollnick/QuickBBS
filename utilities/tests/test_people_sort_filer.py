"""Tests for the people_sort filer.

Every test in the first class pins a defect that was actually found in this
tool, named by the string that exposed it. All six were caught by reading
output rather than by a test, which is why they are written down here.

Nothing here reads the real media volumes: the index is built from a
fixture tree under ``tmp_path``, so the suite runs with nothing mounted.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from utilities import people_sort_filer as filer
from utilities import sort_filer_core as core


@pytest.fixture(name="people_tree")
def fixture_people_tree(tmp_path):
    """Build a small people tree and return its root."""
    root = tmp_path / "people"
    for partition, name in [
        ("A", "Aery_Tiefling"),
        ("A", "adella_cosplay"),
        ("B", "Baka_Fuwa"),
        ("c", "caticorn_play"),
        ("e", "Emilia_Clarke"),
        ("j", "Jennifer_Lawrence"),
        ("j", "Jennifer_Lopez"),
        ("k", "Kaho_Shibuya"),
        ("k", "ko_cosplay"),
        ("m", "Mik_Allen"),
        ("o", "oichi_chan"),
        ("s", "Satin_Stars"),
        ("u", "ulichan"),
        ("w", "waifu_invoker"),
        ("z", "Zefirka Natsuki"),  # non-conforming: a space
        ("h", "HaneAme"),
        ("f", "fantasy_factory"),
        ("p", "Pol_Manning"),
        ("s", "samko_cosplay"),
        ("i", "i_Chios"),
        ("j", "Jannet-incosplay"),
        ("h", "hoshilily"),
        ("m", "Mojito"),
        ("L", "luxlo"),
        ("z", "ZinieQ"),
        ("h", "hendo_art"),
        ("s", "Shooting_Stars_Saku"),
        ("v", "Vinnegal"),
        ("y", "yoko宅夏"),  # the tree really does hold this CJK name
    ]:
        (root / partition / name).mkdir(parents=True)
    return root


@pytest.fixture(name="index_with_alias")
def fixture_index_with_alias(people_tree):
    """Return an index carrying one person-to-person alias synonym."""
    index = filer.PeopleIndex.build(people_tree)
    index.aliases[filer.index_key("Anya_IChois")] = index.destination("i", "i_Chios")
    return index


@pytest.fixture(name="index")
def fixture_index(people_tree):
    """Return an index built over the fixture tree."""
    return filer.PeopleIndex.build(people_tree)


def extracted(name: str, index: filer.PeopleIndex) -> list[str]:
    """Return just the candidates the extractor produced for a name."""
    return filer.extract(name, index)[0]


class TestFoundDefects:
    """One test per defect this tool actually had."""

    def test_index_key_ignores_word_boundaries(self):
        """Defect 4: the key kept underscores, so no word-boundary match."""
        assert filer.index_key("WaifuInvoker") == filer.index_key("waifu_invoker")
        assert filer.index_key("Bakafuwa") == filer.index_key("Baka_Fuwa")
        assert filer.index_key("Mik Allen") == filer.index_key("Mik_Allen")
        assert filer.index_key("Zefirka_Natsuki") == filer.index_key("Zefirka Natsuki")

    def test_leading_numeric_identifier_is_stripped(self, index):
        """Defect 1: a leading identifier hid the person behind it."""
        assert extracted("1912605 Kaho Shibuya - Hestia", index) == ["Kaho Shibuya"]

    def test_ai_prefix_without_hashtag_stops_at_the_name(self, index):
        """Defect 2: with no '#' the rule ran on into the title."""
        assert extracted("AI Emilia Clarke Photoshoot [AI Generated]", index) == ["Emilia Clarke"]

    def test_source_site_tail_is_stripped(self, index):
        """Defect 3: '-cfakes' pushed an exact match into the fuzzy tier."""
        assert extracted("Jennifer_Lawrence-cfakes", index) == ["Jennifer_Lawrence"]
        assert filer.lookup("Jennifer_Lawrence", index).relative == "j/Jennifer_Lawrence"

    def test_a_non_person_is_unidentifiable_not_a_missing_person(self, index):
        """ "Celebrity" and a hex blob name nobody, so nobody is absent."""
        assert filer.resolve("AI Celebrity (Textless) [AI Generated} - 1", index).outcome == ("UNIDENTIFIABLE")
        assert filer.resolve("2147408_c92d6975c0", index).outcome == "UNIDENTIFIABLE"

    def test_blocked_is_not_listed_as_unable_to_locate(self, capsys):
        """A blocked person was found; only the destination name failed."""
        stats = core.RunStats(1)
        stats.examined = 1
        stats.counts["BLOCKED non-conforming"] = 1
        stats.blocked.append(("Belle Delphine", core.Destination("B", "belle delphine", False, 1.0, Path("/people"))))
        core.write_report(stats)
        out = capsys.readouterr().out
        assert "belle delphine" in out
        assert "unable to locate" not in out

    def test_unidentifiable_is_not_listed_as_unable_to_locate(self, capsys):
        """A non-name has nobody to look for, so it is counted, not listed."""
        stats = core.RunStats(1)
        stats.examined = 1
        stats.counts["UNIDENTIFIABLE"] = 1
        core.write_report(stats)
        out = capsys.readouterr().out
        assert "UNIDENTIFIABLE" in out
        assert "unable to locate" not in out

    def test_names_a_person_rejects_non_names(self):
        """The three shapes that reach resolve() without naming anyone."""
        assert not filer.names_a_person("Celebrity")
        assert not filer.names_a_person("c92d6975c0")
        assert not filer.names_a_person("2023-03-14")
        assert not filer.names_a_person("   ")
        assert filer.names_a_person("Mik Allen")
        # A digits-and-underscores handle is a name: the tree files
        # "0assult0" under "A" and would file "11_22" the same way.
        assert filer.names_a_person("11_22")
        assert filer.names_a_person("0assult0")

    def test_generic_label_steps_over_to_the_person(self, index):
        """ "Artist - PolManning" labels the role and then names the person."""
        assert extracted("Artist - PolManning - 2747703", index) == ["PolManning"]
        assert filer.resolve("Artist - PolManning - 2747703", index).outcome == "COPY"

    def test_bare_generic_word_is_not_a_person(self, index):
        """ "Celebrity" names no one, so it must not reach a lookup."""
        assert filer.lookup("Celebrity", index) is None
        assert extracted("AI Celebrity (Textless) [AI Generated} - 2671601", index) == ["Celebrity"]

    def test_mismatched_bracket_closer_is_still_stripped(self, index):
        """The data contains "[AI Generated}" with a brace for a bracket."""
        assert "[" not in extracted("AI Emma Watson [AI Generated} - 123456", index)[0]

    def test_trailing_aside_is_stripped_from_a_candidate(self, index):
        """A parenthesised aside is not part of the person's name."""
        assert extracted("Mik Allen(miakanayuri) - Blazer - Cosplay - 38002", index) == ["Mik Allen"]

    def test_a_fully_parenthesised_name_is_kept(self, index):
        """The tag rule must not consume a name that is entirely a tag."""
        assert filer.clean_candidate("(Tracy Scops)") == "(Tracy Scops)"
        assert extracted("(Tracy Scops) - Starcrossed Score - 2101914", index) == ["(Tracy Scops)"]

    def test_no_source_produces_an_empty_candidate(self, index):
        """An empty candidate names nobody and cannot be reported usefully."""
        for name in [
            "(Tracy Scops) - Starcrossed Score - 2101914",
            "(Unemployed) I turned my teacher - Misc - 4022997",
            "[AI Generated]",
            "(Textless)",
        ]:
            assert extracted(name, index)[0].strip(), name

    def test_bracket_contents_survive_when_the_aside_carries_the_name(self, index):
        """Stripping an aside must not discard the only name that resolves."""
        # The bracket holds a CJK handle plus the Latin name the tree uses.
        assert filer.lookup(extracted("[小丁(Fantasy Factory)] Atago", index)[0], index) is not None

    def test_separator_run_left_by_a_removal_is_collapsed(self):
        """Removing text between two separators leaves them adjacent."""
        assert filer.clean_candidate("Tsurara Shirayuki __ Other") == "Tsurara Shirayuki Other"
        assert filer.clean_candidate("Lady Oichichan  2 tifi cat") == "Lady Oichichan 2 tifi cat"

    def test_a_single_separator_inside_a_name_is_kept(self):
        """Underscores are how this tree writes a name; only runs collapse."""
        assert filer.clean_candidate("Mik_Allen") == "Mik_Allen"
        assert filer.clean_candidate("Baka_Fuwa") == "Baka_Fuwa"
        assert filer.clean_candidate("Mik Allen") == "Mik Allen"

    def test_trailing_content_word_is_stripped(self, index):
        """ "Photoshoot", "Pack", "Gallery" name the content, not the person."""
        assert extracted("2836188 AI Emilia Clarke Photoshoot [AI Generated]", index) == ["Emilia Clarke"]

    def test_underscores_are_word_boundaries_for_prefix_matching(self, index):
        """A name written entirely with underscores has no spaces to split."""
        assert extracted("2836188_Ai_Emilia_Clarke_Photoshoot_[Ai_Generated]", index) == ["Emilia Clarke"]

    def test_multi_person_split_requires_a_part_to_resolve(self, index):
        """Defect 6: splitting before the prefix match destroyed the name."""
        # Only "Caterpillarcos" would resolve, and it is not in this fixture,
        # so the name must be left whole rather than split into two misses.
        assert extracted("Ongaku Cosplay, yuliyamori", index) == ["Ongaku Cosplay, yuliyamori"]
        # Both parts resolve, so this one does split.
        assert extracted("Mik Allen & Ulichan", index) == ["Mik Allen", "Ulichan"]

    def test_cjk_is_stripped_to_reach_the_latin_handle(self, index):
        """A handle written in both scripts is filed under the Latin form."""
        assert filer.lookup("#雨波_HaneAme", index).relative == "h/HaneAme"
        assert filer.lookup("HaneAme雨波", index).relative == "h/HaneAme"

    def test_cjk_stripping_is_only_a_fallback(self, index):
        """A name the tree holds in CJK is matched as written, not stripped."""
        assert filer.lookup("yoko宅夏", index).relative == "y/yoko宅夏"

    def test_cjk_only_name_resolves_to_nothing(self, index):
        """Stripping that leaves nothing must not match some other person."""
        assert filer.lookup("林檎蜜紀", index) is None

    def test_leading_event_tag_is_not_the_person(self, index):
        """A "(C85)" or "(Cosplay)" tag names an event, never a person."""
        assert extracted("(Cosplay) VINNEGAL K0M1", index) == ["VINNEGAL"]
        assert filer.lookup("VINNEGAL", index).relative == "v/Vinnegal"

    def test_stacked_event_tags_are_all_removed(self, index):
        """Several tags may stack before the person's name."""
        name = "(C85) (Cosplay Photo Collection) [Shooting Star's] Ultimate Madoka"
        assert extracted(name, index) == ["Shooting Star's"]

    def test_unique_prefix_reaches_a_longer_directory_name(self, index):
        """The tree may file a person under a longer name than the source."""
        assert filer.lookup("Shooting Star's", index).relative == "s/Shooting_Stars_Saku"

    def test_prefix_match_refuses_when_several_names_extend_it(self, index):
        """Two people sharing an opening must not be guessed between."""
        assert filer.lookup("Jennifer", index) is None

    def test_generic_word_never_matches_a_person(self, index):
        """Defect 5's guard: a category word scores high but names no one."""
        assert filer.lookup("Cosplay", index) is None
        assert filer.lookup("Misc", index) is None


class TestResolution:
    """The lookup tiers and the gates that refuse a match."""

    def test_exact_match_wins(self, index):
        """An exact key match resolves directly."""
        assert filer.lookup("Satin Stars", index).relative == "s/Satin_Stars"

    def test_suffix_stripped_match(self, index):
        """A trailing role suffix does not block a match."""
        assert filer.lookup("Oichi", index).relative == "o/oichi_chan"
        assert filer.lookup("Adella", index).relative == "A/adella_cosplay"

    def test_fuzzy_accepts_a_real_variant(self, index):
        """A spelling variant above the threshold resolves."""
        match = filer.lookup("Caticornplay", index)
        assert match.relative == "c/caticorn_play"
        assert match.ratio >= core.FUZZY_THRESHOLD

    def test_fuzzy_rejects_two_different_people(self, index):
        """'Jennifer Love' scored 0.880 against Jennifer_Lopez at 0.86."""
        match = filer.lookup("Jennifer Love", index)
        assert match is None or match.relative != "j/Jennifer_Lopez"

    def test_near_miss_prefers_the_same_partition_letter(self, index):
        """A person is filed under their first letter, so look there first."""
        near = filer.nearest("Jennifer Lawrance", index)
        assert near is not None
        assert near.partition == "j"

    def test_alias_is_reached_through_the_fuzzy_tier(self, index_with_alias):
        """An alias records a spelling nothing else in the tree holds."""
        # "Anya Ichios" transposes two letters of the alias "Anya_IChois".
        match = filer.lookup("Anya Ichios", index_with_alias)
        assert match is not None
        assert match.relative == "i/i_Chios"

    def test_bracket_may_hold_several_people(self, index):
        """ "[Mik Allen & Ulichan]" credits two people, not one long name."""
        candidates, method = filer.extract("[Mik Allen & Ulichan] Magik - Cosplay - 1", index)
        assert candidates == ["Mik Allen", "Ulichan"]
        assert method == "M2 bracket multi"
        result = filer.resolve("[Mik Allen & Ulichan] Magik - Cosplay - 1", index)
        assert result.outcome == "COPY-MULTI"
        assert [d.relative for d in result.destinations] == ["m/Mik_Allen", "u/ulichan"]

    @pytest.mark.parametrize("name", ["[Mik Allen & Nobody Here] Magik", "Nobody Here & Mik Allen - Cosplay - 1"])
    def test_known_person_is_filed_and_unknown_person_is_missing(self, index, name):
        """One known person is enough to file; the other is reported."""
        result = filer.resolve(name, index)
        assert result.outcome == "COPY partial"
        assert [d.relative for d in result.destinations] == ["m/Mik_Allen"]
        assert result.missing == ("Nobody Here",)

    def test_bracket_is_not_split_when_no_part_is_known(self, index):
        """A name that merely contains "&" is left whole."""
        assert extracted("[Salt & Pepper] Magik", index) == ["Salt & Pepper"]

    def test_platform_label_in_a_bracket_is_not_the_person(self, index):
        """ "[Twitter] ZinieQ" names where it came from, not who is in it."""
        assert extracted("[Twitter] ZinieQ (@ZinieQ) - 2449622", index) == ["ZinieQ"]
        assert extracted("[Twitter] HendoArt (@HendoArt)", index) == ["HendoArt"]

    def test_leading_bracket_holding_a_date_is_not_the_person(self, index):
        """ "[2023-03-14] Mojito" dates the capture; the person follows."""
        assert extracted("[2023-03-14] Mojito - Makima", index) == ["Mojito"]

    def test_leading_bracket_holding_a_generic_word_is_not_the_person(self, index):
        """ "[Cosplay] Luxlo" labels the content, not the person."""
        assert extracted("[Cosplay] Luxlo - Cheerleader Sabrina", index) == ["Luxlo"]

    def test_leading_bracket_holding_a_name_is_still_the_person(self, index):
        """The guard must not break the ordinary "[Handle] Title" form."""
        assert extracted("[Mik Allen] Disco Psylocke - Cosplay - 1234567", index) == ["Mik Allen"]

    def test_leading_role_word_labels_the_name_after_it(self, index):
        """ "Artist ViiperArt" and "Coser Hoshilily" label what follows."""
        assert extracted("Artist ViiperArt (Patreon DA)", index) == ["ViiperArt"]
        assert extracted("Coser Hoshilily [BCY@19413] - Cosplay - 1054659", index) == ["Hoshilily"]

    def test_leading_role_word_is_kept_when_nothing_follows_it(self, index):
        """Stripping the label must not leave a title standing as a name."""
        # "Cosplay Collection" is a title: "Collection" names nobody.
        assert filer.resolve("Cosplay Collection - Cosplay - 549452", index).outcome == ("UNIDENTIFIABLE")

    def test_by_credits_the_person_on_the_right(self, index):
        """ "Darth Talon by Jannet Incosplay" names the character first."""
        assert extracted("Darth Talon by Jannet Incosplay (Star Wars)", index) == ["Jannet Incosplay"]
        assert filer.resolve("Darth Talon by Jannet Incosplay (Star Wars)", index).destinations[0].relative == "j/Jannet-incosplay"

    def test_by_is_ignored_when_the_credited_name_is_unknown(self, index):
        """The credited side is taken only when it resolves, never on faith."""
        assert extracted("Ciri by Kira", index) != ["Kira"]

    def test_as_introduces_the_character_not_a_person(self, index):
        """ "<person> as <character>" keeps only the left side."""
        assert extracted("Satin Stars as Tifa", index) == ["Satin Stars"]
        assert extracted("Satin Stars Dressed as Lilu from the 5th", index) == ["Satin Stars"]

    def test_near_miss_ignores_a_shared_role_suffix(self, index):
        """A shared "cosplay" must not manufacture a cross-letter match."""
        # "ainominakocosplay" against "samkocosplay" scores 0.76 with the
        # suffix on both sides and 0.53 without it.
        assert filer.nearest("Aino MInako Cosplay", index) is None

    def test_near_miss_ignores_a_weak_cross_letter_neighbour(self, index):
        """difflib scores character overlap, which across letters is noise."""
        # "ABBIE_HUANG" scored 0.70 against "Jamie_Chung" in the real tree.
        assert filer.nearest("ABBIE HUANG", index) is None

    def test_non_conforming_destination_is_blocked_not_copied(self, index):
        """A space-named destination is reported, never written to."""
        result = filer.resolve("zefirka_natsuki - Cosplay - 123456", index)
        assert result.outcome == "BLOCKED non-conforming"
        assert result.destinations == []

    def test_pipe_separates_person_from_character(self, index):
        """'|' marks a character, so only the left side is the person."""
        assert extracted("Satin Stars | Tifa - Cosplay - 123456", index) == ["Satin Stars"]

    def test_x_separates_two_characters(self, index):
        """' x ' pairs two characters and never splits people."""
        assert extracted("Satin Stars x Tifa", index) == ["Satin Stars"]

    def test_unresolvable_name_is_left_in_place(self, index):
        """A name matching nobody produces no destination."""
        result = filer.resolve("Nobody In This Fixture - Cosplay - 123456", index)
        assert not result.outcome.startswith("COPY")
        assert result.destinations == []


class TestReleaseFormats:
    """Names that carry a site, a date, or a trailing credit."""

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("SomeSite.24.09.15.Mik.Allen.REMASTERED.480p.MP4-X[XC]", "m/Mik_Allen"),
            ("SomeSite.2025.Emilia.Clarke.Some.Title.1080p[XC]", "e/Emilia_Clarke"),
            ("www.example.me - Mojito 17 03 30 Some Title 1080p", "m/Mojito"),
            ("Mojito.17.03.30.some.title", "m/Mojito"),
            ("Satin-Stars.26.10.27.Some.And.Other.Title.480p[XC]", "s/Satin_Stars"),
            ("SomeSite 23 01 19 Mojito Some Title 480p", "m/Mojito"),
            ("Site30 23 01 19 Mik Allen Some Title 480p", "m/Mik_Allen"),
            ("site30.17.09.26.satin.stars[tk][480p]", "s/Satin_Stars"),
            ("Some_Title_-_Satin_Stars_[Some_Site]", "s/Satin_Stars"),
            ("[Some_Site]_Some_Title_-_Satin_Stars_[Some_Show]", "s/Satin_Stars"),
            ("Mik_Allen_-_Emilia_Clarke_[Some_Show]", "m/Mik_Allen"),
        ],
    )
    def test_person_is_found(self, index, name, expected):
        """Each format reaches the person; a leading person wins a credit."""
        result = filer.resolve(name, index)
        assert [d.relative for d in result.destinations] == [expected]
        assert result.missing == ()

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("SomeSite.2023.NoSuchHandle.Some.Title.1080p", "NoSuchHandle"),
            ("SomeSite.24.05.04.Nobody.Here.Some.Title.1080p", "Nobody Here"),
            ("SomeSite 24 05 04 Nobody Here Some Title", "Nobody Here"),
            ("Nobody Here 24 05 04 Mojito Some Title", "Nobody Here"),
            ("Some_Title_-_Nobody_Here_[Some_Site]", "Nobody Here"),
        ],
    )
    def test_unknown_person_is_reported_by_name(self, index, name, expected):
        """The report names the person rather than the whole title."""
        result = filer.resolve(name, index)
        assert result.outcome == "NO-TARGET absent"
        assert result.candidates == [expected]

    def test_near_spelling_is_not_filed(self, index):
        """A release format takes an exact match only."""
        assert filer.lookup("Jennifer Lawrance", index) is not None
        assert not filer.resolve("SomeSite.2024.Jennifer.Lawrance.Title", index).destinations

    @pytest.mark.parametrize("people", ["Mik.Allen.And.Nobody.Here", "Nobody.Here.And.Mik.Allen"])
    def test_partial_match_is_filed_with_a_warning(self, people_tree, tmp_path, capsys, people):
        """The entry reaches the known person and the run names the other."""
        name = f"SomeSite.2025.{people}.Title.1080p"
        (tmp_path / "sort" / name).mkdir(parents=True)
        assert filer.main(["--source_path", str(tmp_path / "sort"), "--target_path", str(people_tree)]) == 0
        assert (people_tree / "m" / "Mik_Allen" / name).is_dir()
        out = capsys.readouterr().out
        assert 'WARNING: unable to locate "Nobody Here"' in out
        assert "WARNING: filed, but these people have no directory (1)" in out


class TestFallbackFormats:
    """Folder names that hold the person outside the usual place."""

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Mik-Allen.com_19.04.12.Some.Title[XC]", ["m/Mik_Allen"]),
            ("Some-Site.com_13.03.18.Emilia.Clarke.Some.Title", ["e/Emilia_Clarke"]),
            ("SomeSite 2025 Emilia Clarke Some Title 720p", ["e/Emilia_Clarke"]),
            ("[Cosplay][Misc] Kaho Shibuya - Cosplay - 542307", ["k/Kaho_Shibuya"]),
            ("[Vinnegal: 安然anran] Some Role - Cosplay - 3036574", ["v/Vinnegal"]),
            ("[Vinnegal秀人网： 金允希Yuki] Some Role - Misc -  -  - 3974970", ["v/Vinnegal"]),
            ("[Vinnegal: Luxlo] Some Role - Cosplay - 3036575", ["v/Vinnegal"]),
            ("Some Role - (Some Comic) by Satin Stars", ["s/Satin_Stars"]),
            ("Some Role x Other Role by Vinnegal X Luxlo", ["v/Vinnegal", "L/luxlo"]),
            ("Some Role - Some Show [Baka Fuwa] [AI Generated] - Misc - some role - 40", ["B/Baka_Fuwa"]),
            ("Some Role (BakaFuwa) - Cosplay - 3173069", ["B/Baka_Fuwa"]),
            ("Some Role - Veiled - Satin Stars", ["s/Satin_Stars"]),
            ("Some Role vinnegal ai generated - Misc - some role - 3405751", ["v/Vinnegal"]),
            ("Vinnegal-Some_Site - 1949373", ["v/Vinnegal"]),
            ("Adella's Some Role Set - Cosplay - some role - 4188815", ["A/adella_cosplay"]),
        ],
    )
    def test_person_is_found(self, index, name, expected):
        """Each fallback format reaches the person."""
        assert [d.relative for d in filer.resolve(name, index).destinations] == expected

    def test_studio_without_a_directory_is_left_in_place(self, index):
        """A studio bracket files nothing when the tree does not hold the studio."""
        assert not filer.resolve("[Nobody Here: 安然anran] Some Role - Cosplay - 3036574", index).destinations

    def test_by_credit_reports_the_unknown_people(self, index):
        """One known credit files the folder and the others are missing."""
        result = filer.resolve("Some Role by Vinnegal, nobody_here - Cosplay - some role", index)
        assert [d.relative for d in result.destinations] == ["v/Vinnegal"]
        assert result.missing == ("nobody_here",)

    @pytest.mark.parametrize("name", ["[Nobody] Some Role (Sailor Moon) [AI Generated]", "Nobody - Some Role [Cosplay Deviants]"])
    def test_character_and_site_directories_are_skipped(self, people_tree, name):
        """A directory named for a character or a site is not a person."""
        for partition, directory in (("s", "sailor_moon"), ("c", "Cosplay_Deviants")):
            (people_tree / partition / directory).mkdir()
        assert not filer.resolve(name, filer.PeopleIndex.build(people_tree)).destinations

    def test_second_part_before_a_category_is_a_character(self, index):
        """ "Person - Character - Cosplay" never files under the character."""
        assert not filer.resolve("Nobody Here - Mojito - Cosplay - mojito - 41", index).destinations


class TestLooseFiles:
    """Files at the top level of the source folder."""

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Some title #tag - Satin Stars - UU102XRN0sY.mp4", "s/Satin_Stars"),
            ("Some title #tag - Satin Stars - UU102XRN0sY.srt", "s/Satin_Stars"),
            ("Some title - Luxlo - 680647678258080.mp4", "L/luxlo"),
            ("fake-jennifer_lopez-060-tag.jpg", "j/Jennifer_Lopez"),
        ],
    )
    def test_file_formats(self, index, name, expected):
        """Both file formats reach the person."""
        assert [d.relative for d in filer.resolve_file(name, index).destinations] == [expected]

    @pytest.mark.parametrize("name", ["Satin Stars 1.jpg", "Some Role - Satin Stars.jpg", "Satin Stars - Set - 123456.zip"])
    def test_folder_formats_do_not_apply(self, index, name):
        """A name that would file a folder leaves a loose file in place."""
        assert filer.resolve(Path(name).stem, index).destinations
        assert filer.resolve_file(name, index).outcome == "IGNORED file, no person"

    @pytest.mark.parametrize("name", ["fake-mojito_some_name-006-tag.jpg", "Some title - Mojito Some Name - UU102XRN0sY.mp4"])
    def test_first_name_alone_is_not_a_match(self, index, name):
        """A longer name is not filed under someone sharing its first word."""
        assert filer.resolve_file(name, index).outcome == "NO-TARGET absent"

    @pytest.mark.parametrize("label", ["fake ", "Fake "])
    @pytest.mark.parametrize("extension", [".mp4", ".srt"])
    def test_fake_label_before_the_person_is_dropped(self, index, label, extension):
        """A video credited to "fake First Last" is filed under First Last."""
        result = filer.resolve_file(f"\U0001f48b some title - {label}Satin Stars - UU102XRN0sY{extension}", index)
        assert [destination.name for destination in result.destinations] == ["Satin_Stars"]

    def test_only_the_top_level_is_examined(self, people_tree, tmp_path):
        """A file inside a folder moves with it, whoever the file names."""
        source = tmp_path / "sort"
        inside = "Some title - Luxlo - UU102XRN0sY.mp4"
        for folder in ("Satin Stars - Set", "Nobody Here"):
            (source / folder).mkdir(parents=True)
            (source / folder / inside).write_bytes(b"x")
        (source / "Other title - Luxlo - UU102XRN0sZ.mp4").write_bytes(b"y")
        assert filer.main(["--source_path", str(source), "--target_path", str(people_tree)]) == 0
        assert (people_tree / "s" / "Satin_Stars" / "Satin Stars - Set" / inside).is_file()
        assert (source / "Nobody Here" / inside).is_file()
        assert [entry.name for entry in (people_tree / "L" / "luxlo").iterdir()] == ["Other title - Luxlo - UU102XRN0sZ.mp4"]


class TestCommandLine:
    """Both paths are required, and neither is guessed."""

    def test_no_arguments_shows_help_and_fails(self, capsys):
        """A tool that moves and deletes must not run on an assumed tree."""
        assert filer.main([]) == 1
        out = capsys.readouterr().out
        assert "usage:" in out
        assert "--source_path" in out
        assert "--target_path" in out

    def test_source_without_target_shows_help(self, capsys, tmp_path):
        """One path alone is not enough to know what to act on."""
        assert filer.main(["--source_path", str(tmp_path)]) == 1
        assert "usage:" in capsys.readouterr().out

    def test_a_path_that_is_not_a_directory_is_refused(self, tmp_path):
        """Naming a missing tree fails loudly rather than creating one."""
        with pytest.raises(SystemExit):
            filer.main(["--source_path", str(tmp_path / "missing"), "--target_path", str(tmp_path)])

    def test_identical_paths_are_refused(self, tmp_path):
        """Filing a tree into itself would move directories onto themselves."""
        with pytest.raises(SystemExit):
            filer.main(["--source_path", str(tmp_path), "--target_path", str(tmp_path)])

    def test_dry_run_resolves_against_the_named_target(self, tmp_path, capsys):
        """The target path, not any module state, locates the destinations."""
        source = tmp_path / "sort"
        target = tmp_path / "people"
        (source / "Satin Stars - Tifa - Cosplay - 123456").mkdir(parents=True)
        (target / "s" / "Satin_Stars").mkdir(parents=True)

        assert filer.main(["--source_path", str(source), "--target_path", str(target), "--dry-run"]) == 0

        assert "would copy to s/Satin_Stars/Satin Stars - Tifa" in capsys.readouterr().out


def test_without_macos_an_alias_in_the_tree_stops_the_tool(tmp_path, monkeypatch, capsys):
    """Nothing is filed, because the alternate names are unknown."""
    source, target = tmp_path / "sort", tmp_path / "people"
    (source / "Ann_Example").mkdir(parents=True)
    (target / "a" / "Ann_Example").mkdir(parents=True)
    (target / "a" / "Annie.alias").write_bytes(b"book")
    monkeypatch.setitem(sys.modules, "Foundation", None)
    assert filer.main(["--source_path", str(source), "--target_path", str(target)]) == 1
    assert "needs macOS" in capsys.readouterr().err
    assert (source / "Ann_Example").is_dir()
