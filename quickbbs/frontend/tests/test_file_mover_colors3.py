"""Tests for which files file_mover_colors3 copies, skips and re-copies."""

from __future__ import annotations

import argparse
import os
import platform

import pytest

if platform.system() != "Darwin":
    pytest.skip("The file mover needs macOS", allow_module_level=True)

import xattr

from frontend import file_mover_colors3 as mover

pytestmark = pytest.mark.api

# FinderInfo is 32 bytes; bits 1-3 of byte 9 hold the label color (1 is grey).
GREY_FINDER_INFO = bytes(9) + bytes([1 << 1]) + bytes(22)


@pytest.fixture(name="trees")
def fixture_trees(tmp_path):
    """Create an empty source and target directory."""
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    return source, target


def write_labelled(path, content: bytes, modified: float) -> None:
    """Write a grey-labelled file with a modification time."""
    path.write_bytes(content)
    xattr.setxattr(str(path), "com.apple.FinderInfo", GREY_FINDER_INFO)
    os.utime(path, (modified, modified))


def run(trees, operation: str = "copy", *, mirror: bool = False, exclude: str = "") -> None:
    """Run the mover from the source to the target."""
    mover.main(argparse.Namespace(source=str(trees[0]), target=str(trees[1]), operation=operation, max_count=None, mirror=mirror, exclude=exclude))


def test_newer_source_of_the_same_size_is_copied_again(trees):
    """A replaced file reaches the target, with its date and label."""
    source, target = trees[0] / "friend.alias", trees[1] / "friend.alias"
    write_labelled(source, b"wrong", 1_000_000)
    run(trees)
    write_labelled(source, b"right", 1_000_060)
    run(trees)
    assert target.read_bytes() == b"right"
    assert target.stat().st_mtime == 1_000_060
    assert mover.get_color(target) == 1


@pytest.mark.parametrize("source_date", [1_000_000, 1_000_002, 999_000])
def test_source_that_is_not_newer_is_skipped(trees, source_date):
    """A same-size target is kept when equal, within the tolerance, or later."""
    write_labelled(trees[0] / "photo.jpg", b"source", source_date)
    write_labelled(trees[1] / "photo.jpg", b"target", 1_000_000)
    run(trees)
    assert (trees[1] / "photo.jpg").read_bytes() == b"target"


def test_size_difference_is_copied_again(trees):
    """A partial copy is replaced, whatever its date."""
    write_labelled(trees[0] / "photo.jpg", b"complete", 1_000_000)
    write_labelled(trees[1] / "photo.jpg", b"part", 2_000_000)
    run(trees)
    assert (trees[1] / "photo.jpg").read_bytes() == b"complete"


def test_move_copies_a_newer_source_before_removing_it(trees):
    """Move mode never discards a newer source in favour of an older target."""
    write_labelled(trees[0] / "photo.jpg", b"newer", 1_000_060)
    write_labelled(trees[1] / "photo.jpg", b"older", 1_000_000)
    run(trees, operation="move")
    assert (trees[1] / "photo.jpg").read_bytes() == b"newer"
    assert not (trees[0] / "photo.jpg").exists()


@pytest.fixture(name="mirrored")
def fixture_mirrored(trees):
    """Mirror two labelled files in separate folders, then add an orphan to the target."""
    for name in ("first", "second"):
        (trees[0] / name).mkdir()
        write_labelled(trees[0] / name / "photo.jpg", b"photo", 1_000_000)
    run(trees, mirror=True)
    (trees[1] / "First" / "orphan.jpg").write_bytes(b"orphan")
    return trees


def target_files(trees) -> set[str]:
    """Return every file in the target, relative to it."""
    return {str(path.relative_to(trees[1])) for path in trees[1].rglob("*") if path.is_file()}


def test_mirror_removes_a_file_whose_source_is_gone_or_unlabelled(mirrored):
    """A complete scan removes orphans and files that lost their label."""
    xattr.removexattr(str(mirrored[0] / "second" / "photo.jpg"), "com.apple.FinderInfo")
    run(mirrored, mirror=True)
    assert target_files(mirrored) == {"First/photo.jpg"}


@pytest.mark.parametrize("unreadable", ["second", "second/photo.jpg"])
def test_mirror_removes_nothing_when_part_of_the_source_is_unreadable(mirrored, capsys, unreadable):
    """An unreadable folder or label cancels the cleanup and is named in the output."""
    path = mirrored[0] / unreadable
    mode = path.stat().st_mode
    path.chmod(0)
    try:
        run(mirrored, mirror=True)
    finally:
        path.chmod(mode)
    assert target_files(mirrored) == {"First/photo.jpg", "First/orphan.jpg", "Second/photo.jpg"}
    output = capsys.readouterr().out
    assert str(path) in output
    assert "Mirror cleanup skipped" in output


def test_an_excluded_unreadable_folder_does_not_cancel_the_cleanup(mirrored):
    """A folder the run never reads cannot make its scan incomplete."""
    path = mirrored[0] / "second"
    path.chmod(0)
    try:
        run(mirrored, mirror=True, exclude="second")
    finally:
        path.chmod(0o755)
    assert target_files(mirrored) == {"First/photo.jpg", "Second/photo.jpg"}


@pytest.mark.parametrize("target_spelling", ["source", "SOURCE", "link", "target/../source"])
@pytest.mark.parametrize(("operation", "mirror"), [("copy", False), ("copy", True), ("move", False), ("move", True)])
def test_the_same_source_and_target_folder_is_refused(trees, capsys, target_spelling, operation, mirror):
    """The run stops with every file in place, however the folder is written."""
    source = trees[0]
    write_labelled(source / "labelled photo.jpg", b"labelled", 1_000_000)
    (source / "unlabelled.jpg").write_bytes(b"unlabelled")
    (source.parent / "link").symlink_to(source)
    target = source.parent / target_spelling
    if not target.exists():
        pytest.skip("this file system is case-sensitive")
    with pytest.raises(SystemExit) as stopped:
        run((source, target), operation, mirror=mirror)
    assert stopped.value.code == 1
    assert "are the same folder" in capsys.readouterr().out
    assert {path.name for path in source.iterdir()} == {"labelled photo.jpg", "unlabelled.jpg"}


def test_a_target_that_does_not_exist_yet_is_created(trees):
    """A first run into a new folder is allowed."""
    write_labelled(trees[0] / "photo.jpg", b"photo", 1_000_000)
    new_target = trees[1] / "new"
    run((trees[0], new_target))
    assert (new_target / "photo.jpg").read_bytes() == b"photo"
