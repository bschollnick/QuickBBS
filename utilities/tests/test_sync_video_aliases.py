"""Tests for the videos and people alias sync.

Every tree is built under ``tmp_path`` and holds real Finder aliases.
"""

from __future__ import annotations

import json
import os
import shutil
import sys

import pytest
from utilities import create_aliases
from utilities import sync_video_aliases as sync
from utilities.create_aliases import aliases_supported, finder_label, make_finder_alias
from utilities.sort_filer_core import resolve_macos_alias

needs_macos = pytest.mark.skipif(not aliases_supported(), reason="Finder aliases need macOS")


@pytest.fixture(name="trees")
def fixture_trees(tmp_path):
    """Build a videos tree and a people tree that share some people."""
    videos, people = tmp_path / "videos", tmp_path / "people"
    for folder in ("S/satin_stars", "M/Mik_Allen", "B/some_show", "Lone_Folder"):
        (videos / folder).mkdir(parents=True)
    for folder in ("s/Satin_Stars", "m/Mik_Allen", "l/lone_folder", "u/ulichan"):
        (people / folder).mkdir(parents=True)
    return videos, people


def run(trees, *extra):
    """Run the tool on both trees and return its exit status."""
    return sync.main(["--videos_path", str(trees[0]), "--people_path", str(trees[1]), *extra])


def opens(alias, folder):
    """Return True when an alias file opens the folder."""
    target = resolve_macos_alias(alias)
    return target is not None and os.path.samefile(target, folder)


def aliases_in(root):
    """Return every alias path below a root, relative to it."""
    return sorted(str(path.relative_to(root)) for path in root.rglob("*alias"))


@pytest.mark.parametrize("tool", [sync, create_aliases])
def test_without_macos_the_tool_stops_with_a_message(tool, trees, monkeypatch, capsys):
    """Both alias tools return 1 and change nothing."""
    monkeypatch.setattr(create_aliases, "NSURL", None)
    monkeypatch.setattr(sys, "argv", ["create_aliases", str(trees[0]), str(trees[1])])
    assert (run(trees) if tool is sync else tool.main()) == 1
    assert "needs macOS" in capsys.readouterr().err
    assert not aliases_in(trees[0]) + aliases_in(trees[1])


@needs_macos
class TestCreate:
    """Missing aliases."""

    def test_both_sides_are_linked_with_a_grey_label(self, trees):
        """Each folder gets a grey alias, inside it, that opens the other."""
        videos, people = trees
        assert run(trees) == 0
        video, person = videos / "S/satin_stars", people / "s/Satin_Stars"
        assert opens(video / "satin_stars-people.alias", person)
        assert opens(person / "Satin_Stars-videos.alias", video)
        assert finder_label(video / "satin_stars-people.alias") == sync.GREY
        assert finder_label(person / "Satin_Stars-videos.alias") == sync.GREY

    def test_top_level_folder_is_matched_and_others_are_untouched(self, trees):
        """A person outside the letter folders is linked; unmatched folders get nothing."""
        videos, people = trees
        run(trees)
        assert opens(videos / "Lone_Folder/Lone_Folder-people.alias", people / "l/lone_folder")
        assert not list((videos / "B/some_show").iterdir())
        assert not list((people / "u/ulichan").iterdir())

    def test_dry_run_writes_nothing(self, trees, capsys):
        """The changes are printed and not made."""
        assert run(trees, "--dry-run") == 0
        assert "[dry-run] Create" in capsys.readouterr().out
        assert not aliases_in(trees[0]) + aliases_in(trees[1])

    def test_second_run_has_nothing_to_do(self, trees, capsys):
        """A run leaves both trees in the state the next run expects."""
        run(trees)
        before = aliases_in(trees[0]) + aliases_in(trees[1])
        capsys.readouterr()
        assert run(trees) == 0
        assert "present and correct" in capsys.readouterr().out
        assert aliases_in(trees[0]) + aliases_in(trees[1]) == before


@needs_macos
class TestRepair:
    """Existing aliases."""

    def test_correct_alias_with_another_name_is_kept_and_labelled(self, trees):
        """A working alias is not duplicated; a missing label is added."""
        videos, people = trees
        existing = people / "s/Satin_Stars/Satin_Stars videos.alias"
        make_finder_alias(videos / "S/satin_stars", existing)
        run(trees)
        assert aliases_in(people / "s") == ["Satin_Stars/Satin_Stars videos.alias"]
        assert finder_label(existing) == sync.GREY

    def test_broken_alias_is_replaced(self, trees, tmp_path):
        """An alias to a deleted folder is removed and recreated."""
        videos, people = trees
        (tmp_path / "gone").mkdir()
        alias = videos / "S/satin_stars/satin_stars-people.alias"
        make_finder_alias(tmp_path / "gone", alias)
        shutil.rmtree(tmp_path / "gone")
        assert run(trees) == 0
        assert opens(alias, people / "s/Satin_Stars")

    def test_alias_to_the_wrong_folder_is_replaced(self, trees):
        """An alias that opens another person is removed and recreated."""
        videos, people = trees
        alias = people / "s/Satin_Stars/old-videos.alias"
        make_finder_alias(videos / "M/Mik_Allen", alias)
        run(trees)
        assert not alias.exists()
        assert opens(people / "s/Satin_Stars/Satin_Stars-videos.alias", videos / "S/satin_stars")

    def test_alias_to_its_own_folder_in_different_case_is_replaced(self, trees, capsys):
        """The new alias may take the removed alias's name, in any case."""
        videos, people = trees
        person = people / "s/Satin_Stars"
        make_finder_alias(person, person / "satin_stars-videos.alias")
        assert run(trees) == 0
        assert "cannot create" not in capsys.readouterr().out
        assert [path.name for path in person.iterdir()] == ["Satin_Stars-videos.alias"]
        assert opens(person / "Satin_Stars-videos.alias", videos / "S/satin_stars")

    def test_unrelated_alias_is_left_alone(self, trees):
        """An alias not named as a link between the trees is never removed."""
        _, people = trees
        alias = people / "s/Satin_Stars/friend.alias"
        make_finder_alias(people / "u/ulichan", alias)
        run(trees)
        assert opens(alias, people / "u/ulichan")

    def test_broken_alias_without_a_match_is_reported(self, trees, tmp_path, capsys):
        """A broken link that cannot be recreated is reported and kept."""
        (tmp_path / "gone").mkdir()
        alias = trees[1] / "u/ulichan/ulichan-videos.alias"
        make_finder_alias(tmp_path / "gone", alias)
        shutil.rmtree(tmp_path / "gone")
        run(trees)
        assert alias.exists()
        assert "no matching folder" in capsys.readouterr().out


@needs_macos
class TestUncertainNames:
    """Names that are similar, or match more than one folder."""

    @pytest.fixture(name="similar")
    def fixture_similar(self, trees):
        """Add one person whose name is spelled differently in each tree."""
        video, person = trees[0] / "J/jennifer_lopes", trees[1] / "j/Jennifer_Lopez"
        video.mkdir(parents=True)
        person.mkdir(parents=True)
        return video, person

    def test_similar_name_is_reported(self, trees, similar, capsys):
        """A similar name is a question and creates no alias."""
        run(trees)
        assert "same person?" in capsys.readouterr().out
        assert not list(similar[0].iterdir()) + list(similar[1].iterdir())

    def test_existing_link_confirms_the_other_side(self, trees, similar):
        """An alias on one side is enough to create the other."""
        video, person = similar
        make_finder_alias(video, person / "Jennifer_Lopez-videos.alias")
        run(trees)
        assert opens(video / "jennifer_lopes-people.alias", person)

    @pytest.mark.parametrize(("decision", "linked"), [("same_person", True), ("different_people", False)])
    def test_pairs_file_settles_the_question(self, trees, similar, capsys, decision, linked):
        """A confirmed pair is linked, a rejected one is no longer reported."""
        pairs = trees[0].parent / "pairs.json"
        pairs.write_text(json.dumps({decision: [["jennifer_lopes", "Jennifer_Lopez"]]}), encoding="utf-8")
        run(trees, "--pairs_file", str(pairs))
        assert "same person?" not in capsys.readouterr().out
        assert bool(list(similar[0].iterdir())) is linked

    def test_two_videos_folders_for_one_person_are_reported(self, trees, capsys):
        """Neither of two folders for one person is linked."""
        (trees[0] / "S/Satin-Stars").mkdir()
        run(trees)
        assert "several videos folders match" in capsys.readouterr().out
        assert not aliases_in(trees[0] / "S")


@needs_macos
def test_missing_tree_stops_before_any_change(trees, tmp_path, capsys):
    """An unmounted volume must not make every alias look broken."""
    assert run((tmp_path / "unmounted", trees[1])) == 1
    assert "mounted" in capsys.readouterr().err
    assert not aliases_in(trees[1])
