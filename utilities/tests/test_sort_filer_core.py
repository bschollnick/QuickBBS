"""Tests for the shared sort filer machinery: digests, copies, placement.

Nothing here reads the real media volumes; every tree is built under
``tmp_path``.
"""

from __future__ import annotations

import os

import pytest
from utilities import people_sort_filer
from utilities import sort_filer_core as core


@pytest.fixture(name="tree")
def fixture_tree(tmp_path):
    """Build a lettered tree holding two destination directories."""
    root = tmp_path / "tree"
    for partition, name in [("s", "Satin_Stars"), ("m", "Mik_Allen"), ("u", "ulichan")]:
        (root / partition / name).mkdir(parents=True)
    return root


def destination(root, partition, name):
    """Return a conforming Destination inside the fixture tree."""
    return core.Destination(partition, name, True, 1.0, root)


class TestDigest:
    """The folder digest, which decides whether a source is a duplicate."""

    def test_identical_trees_share_a_digest(self, tmp_path):
        """Same names and same bytes give the same digest."""
        for name in ("one", "two"):
            (tmp_path / name / "sub").mkdir(parents=True)
            (tmp_path / name / "a.txt").write_bytes(b"hello")
            (tmp_path / name / "sub" / "b.txt").write_bytes(b"world")
        assert core.folder_digest(tmp_path / "one") == core.folder_digest(tmp_path / "two")

    def test_differing_content_differs(self, tmp_path):
        """Different bytes give a different digest."""
        for name, payload in (("one", b"hello"), ("two", b"HELLO")):
            (tmp_path / name).mkdir()
            (tmp_path / name / "a.txt").write_bytes(payload)
        assert core.folder_digest(tmp_path / "one") != core.folder_digest(tmp_path / "two")

    def test_trailing_newline_is_a_difference(self, tmp_path):
        """A fixture written with `echo` differs from one written without."""
        for name, payload in (("one", b"hello"), ("two", b"hello\n")):
            (tmp_path / name).mkdir()
            (tmp_path / name / "a.txt").write_bytes(payload)
        assert core.folder_digest(tmp_path / "one") != core.folder_digest(tmp_path / "two")

    def test_filename_is_part_of_the_digest(self, tmp_path):
        """Same bytes under a different name is not the same directory."""
        for name, filename in (("one", "a.txt"), ("two", "b.txt")):
            (tmp_path / name).mkdir()
            (tmp_path / name / filename).write_bytes(b"hello")
        assert core.folder_digest(tmp_path / "one") != core.folder_digest(tmp_path / "two")


class TestMetadata:
    """macOS labels, tags and comments must survive a cross-device copy."""

    LABEL_RED = b"\x00" * 9 + b"\x0c" + b"\x00" * 22
    TAG = "com.apple.metadata:_kMDItemUserTags"
    COMMENT = "com.apple.metadata:kMDItemFinderComment"

    @staticmethod
    def _xattr():
        """Return the xattr module, skipping the test when unavailable."""
        if core.xattr is None:
            pytest.skip("xattr is macOS-only")
        return core.xattr

    def test_copy_carries_label_tag_and_comment(self, tmp_path):
        """A label lives on the directory, a comment on the file."""
        api = self._xattr()
        source = tmp_path / "src"
        (source / "sub").mkdir(parents=True)
        (source / "sub" / "deep.txt").write_bytes(b"deep")
        api.xattr(str(source)).set("com.apple.FinderInfo", self.LABEL_RED)
        api.xattr(str(source / "sub")).set(self.TAG, b"subdir-tag")
        api.xattr(str(source / "sub" / "deep.txt")).set(self.COMMENT, b"a comment")

        core.copy_directory(source, tmp_path / "dst")

        copied = tmp_path / "dst"
        assert api.xattr(str(copied)).get("com.apple.FinderInfo") == self.LABEL_RED
        assert api.xattr(str(copied / "sub")).get(self.TAG) == b"subdir-tag"
        assert api.xattr(str(copied / "sub" / "deep.txt")).get(self.COMMENT) == b"a comment"

    def test_copy_carries_metadata_on_an_empty_directory(self, tmp_path):
        """An empty directory carries its own tag and must not be skipped."""
        api = self._xattr()
        source = tmp_path / "src"
        (source / "empty").mkdir(parents=True)
        api.xattr(str(source / "empty")).set(self.TAG, b"kept")

        core.copy_directory(source, tmp_path / "dst")

        assert api.xattr(str(tmp_path / "dst" / "empty")).get(self.TAG) == b"kept"

    def test_timestamps_are_preserved(self, tmp_path):
        """shutil.copy2 carries the times; the xattr pass must not reset them."""
        source = tmp_path / "src"
        source.mkdir()
        (source / "f.txt").write_bytes(b"x")
        os.utime(source / "f.txt", (100000, 100000))

        core.copy_directory(source, tmp_path / "dst")

        assert int(os.stat(tmp_path / "dst" / "f.txt").st_mtime) == 100000


class TestCollisions:
    """Copying, the counter suffix, and deleting the source."""

    @staticmethod
    def _tree(path, payload=b"hello"):
        path.mkdir(parents=True)
        (path / "a.txt").write_bytes(payload)
        return path

    def test_source_is_copied_inside_the_person_directory(self, tree, tmp_path):
        """The source keeps its name and lands inside the destination directory."""
        source = self._tree(tmp_path / "Satin Stars - Tifa - Cosplay - 123456")
        placed, detail = core.place(source, destination(tree, "s", "Satin_Stars"))
        assert placed
        landed = tree / "s" / "Satin_Stars" / "Satin Stars - Tifa - Cosplay - 123456"
        assert landed.is_dir()
        assert (landed / "a.txt").read_bytes() == b"hello"
        assert detail.startswith("moved to s/Satin_Stars/")

    def test_person_directory_is_never_overwritten(self, tree, tmp_path):
        """An existing destination directory is a container, not a target."""
        (tree / "s" / "Satin_Stars" / "already_here.txt").write_bytes(b"keep me")
        source = self._tree(tmp_path / "Satin Stars - Rias - Cosplay - 999")
        core.place(source, destination(tree, "s", "Satin_Stars"))
        assert (tree / "s" / "Satin_Stars" / "already_here.txt").exists()

    def test_no_digest_when_the_name_is_free_inside_the_person_directory(self, tree, tmp_path, monkeypatch):
        """A digest is computed only when that name is already filed."""
        calls = []
        real = core.folder_digest
        monkeypatch.setattr(core, "folder_digest", lambda path: calls.append(path) or real(path))
        core.place(
            self._tree(tmp_path / "Brand New Set - 123"),
            destination(tree, "s", "Satin_Stars"),
        )
        assert not calls

    def test_identical_inner_directory_is_not_copied(self, tree, tmp_path):
        """Same name and same bytes already filed is a literal duplicate."""
        name = "Satin Stars - Tifa - Cosplay - 123456"
        self._tree(tree / "s" / "Satin_Stars" / name)
        source = self._tree(tmp_path / name)
        placed, detail = core.place(source, destination(tree, "s", "Satin_Stars"))
        assert placed
        assert "identical" in detail
        assert not (tree / "s" / "Satin_Stars" / f"{name}-1").exists()

    def test_differing_inner_directory_gets_a_counter(self, tree, tmp_path):
        """Same name, different bytes, so the incoming copy takes -1."""
        name = "Satin Stars - Tifa - Cosplay - 123456"
        self._tree(tree / "s" / "Satin_Stars" / name, b"original")
        source = self._tree(tmp_path / name, b"different")
        placed, detail = core.place(source, destination(tree, "s", "Satin_Stars"))
        assert placed
        assert detail.endswith(f"{name}-1")
        holder = tree / "s" / "Satin_Stars"
        assert (holder / name / "a.txt").read_bytes() == b"original"
        assert (holder / f"{name}-1" / "a.txt").read_bytes() == b"different"

    def test_counter_increments_past_an_existing_suffix(self, tree, tmp_path):
        """The counter tests each candidate and increments until free."""
        name = "Satin Stars - Tifa - Cosplay - 123456"
        holder = tree / "s" / "Satin_Stars"
        self._tree(holder / name, b"original")
        self._tree(holder / f"{name}-1", b"first clash")
        source = self._tree(tmp_path / name, b"second clash")
        _placed, detail = core.place(source, destination(tree, "s", "Satin_Stars"))
        assert detail.endswith(f"{name}-2")

    def test_multi_person_copies_into_every_person_directory(self, tree, tmp_path):
        """Both people receive the directory, and the source is deleted once."""
        source = self._tree(tmp_path / "Mik Allen & Ulichan - Cosplay - 77")
        placed, details = core.file_one(
            source,
            [
                destination(tree, "m", "Mik_Allen"),
                destination(tree, "u", "ulichan"),
            ],
            dry_run=False,
        )
        assert placed
        name = "Mik Allen & Ulichan - Cosplay - 77"
        assert (tree / "m" / "Mik_Allen" / name / "a.txt").read_bytes() == b"hello"
        assert (tree / "u" / "ulichan" / name / "a.txt").read_bytes() == b"hello"
        # The final destination moves the source, so there is nothing left
        # to delete and no "source deleted" step.
        assert details[0].startswith("copied to")
        assert details[-1].startswith("moved to")
        assert not source.exists()

    def test_source_leaves_the_sort_folder_once_placed(self, tree, tmp_path):
        """A placed source directory is removed."""
        source = self._tree(tmp_path / "src")
        placed, details = core.file_one(source, [destination(tree, "s", "Satin_Stars")], dry_run=False)
        assert placed
        assert details[0].startswith("moved to")
        assert not source.exists()

    def test_source_is_deleted_when_identical(self, tree, tmp_path):
        """A literal duplicate is removed rather than copied or retained."""
        self._tree(tree / "s" / "Satin_Stars" / "src")
        source = self._tree(tmp_path / "src")
        placed, details = core.file_one(source, [destination(tree, "s", "Satin_Stars")], dry_run=False)
        assert placed
        assert "source deleted" in details
        assert not source.exists()

    def test_dry_run_writes_nothing(self, tree, tmp_path):
        """A dry run leaves both the source and the tree untouched."""
        source = self._tree(tmp_path / "src")
        placed, _details = core.file_one(source, [destination(tree, "s", "Untouched")], dry_run=True)
        assert placed
        assert source.exists()
        assert not (tree / "s" / "Untouched").exists()

    def test_no_digest_is_computed_when_the_destination_is_free(self, tree, tmp_path, monkeypatch):
        """The digest answers a name collision, never whether to copy.

        Hashing every source would read all 832 copyable directories off
        disk for nothing, so a free destination path must not touch it.
        """
        calls = []
        real = core.folder_digest
        monkeypatch.setattr(core, "folder_digest", lambda path: calls.append(path) or real(path))
        core.place(self._tree(tmp_path / "src"), destination(tree, "s", "Fresh"))
        assert not calls


class TestLooseFiles:
    """A loose file is placed by the same rules as a directory."""

    @staticmethod
    def _file(path, payload=b"archive"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    def test_free_name_moves_the_file(self, tree, tmp_path):
        """The file keeps its name and lands inside the destination."""
        source = self._file(tmp_path / "sort" / "lum.zip")
        placed, detail = core.place(source, destination(tree, "s", "Satin_Stars"))
        assert placed
        assert detail == "moved to s/Satin_Stars/lum.zip"
        assert (tree / "s" / "Satin_Stars" / "lum.zip").read_bytes() == b"archive"
        assert not source.exists()

    def test_identical_file_is_not_copied_and_source_is_deleted(self, tree, tmp_path):
        """Same name and same bytes is a literal duplicate."""
        self._file(tree / "s" / "Satin_Stars" / "lum.zip")
        source = self._file(tmp_path / "sort" / "lum.zip")
        placed, details = core.file_one(source, [destination(tree, "s", "Satin_Stars")], dry_run=False)
        assert placed
        assert details[0].startswith("identical to")
        assert details[-1] == "source deleted"
        assert not source.exists()
        assert not (tree / "s" / "Satin_Stars" / "lum-1.zip").exists()

    def test_differing_file_takes_the_counter_before_the_extension(self, tree, tmp_path):
        """lum.zip becomes lum-1.zip, so the extension still identifies it."""
        holder = tree / "s" / "Satin_Stars"
        self._file(holder / "lum.zip", b"original")
        source = self._file(tmp_path / "sort" / "lum.zip", b"different")
        _placed, detail = core.place(source, destination(tree, "s", "Satin_Stars"))
        assert detail.endswith("lum-1.zip")
        assert (holder / "lum.zip").read_bytes() == b"original"
        assert (holder / "lum-1.zip").read_bytes() == b"different"

    def test_counter_increments_past_an_existing_numbered_file(self, tree, tmp_path):
        """Each numbered name is tested until one is free."""
        holder = tree / "s" / "Satin_Stars"
        self._file(holder / "lum.zip", b"original")
        self._file(holder / "lum-1.zip", b"first clash")
        source = self._file(tmp_path / "sort" / "lum.zip", b"second clash")
        _placed, detail = core.place(source, destination(tree, "s", "Satin_Stars"))
        assert detail.endswith("lum-2.zip")

    def test_file_without_extension_takes_the_counter_at_the_end(self, tree, tmp_path):
        """A name with no extension has nothing to keep the counter before."""
        self._file(tree / "s" / "Satin_Stars" / "README", b"original")
        source = self._file(tmp_path / "sort" / "README", b"different")
        _placed, detail = core.place(source, destination(tree, "s", "Satin_Stars"))
        assert detail.endswith("README-1")

    def test_a_dot_in_a_directory_name_is_not_an_extension(self, tree, tmp_path):
        """A directory named "v01.5" takes the counter at the end."""
        holder = tree / "s" / "Satin_Stars"
        (holder / "Vol v01.5").mkdir()
        (holder / "Vol v01.5" / "a.txt").write_bytes(b"original")
        source = tmp_path / "sort" / "Vol v01.5"
        source.mkdir(parents=True)
        (source / "a.txt").write_bytes(b"different")
        _placed, detail = core.place(source, destination(tree, "s", "Satin_Stars"))
        assert detail.endswith("Vol v01.5-1")

    def test_dry_run_leaves_the_file(self, tree, tmp_path):
        """A dry run names the destination and writes nothing."""
        source = self._file(tmp_path / "sort" / "lum.zip")
        _placed, details = core.file_one(source, [destination(tree, "s", "Satin_Stars")], dry_run=True)
        assert details[0] == "would copy to s/Satin_Stars/lum.zip"
        assert source.exists()
        assert not (tree / "s" / "Satin_Stars" / "lum.zip").exists()

    def test_copy_carries_the_file_label(self, tmp_path):
        """A cross-volume copy of a file keeps its Finder label."""
        if core.xattr is None:
            pytest.skip("xattr is macOS-only")
        label = b"\x00" * 9 + b"\x0c" + b"\x00" * 22
        source = self._file(tmp_path / "lum.zip")
        core.xattr.xattr(str(source)).set("com.apple.FinderInfo", label)
        core.copy_file(source, tmp_path / "copy.zip")
        assert core.xattr.xattr(str(tmp_path / "copy.zip")).get("com.apple.FinderInfo") == label


class TestSourceInsideTree:
    """A sort folder that sits inside the tree it files into."""

    @pytest.mark.parametrize("location", ["to_sort", "t/to_sort"])
    def test_source_folder_is_not_a_destination(self, tree, location):
        """Neither the sort folder nor its entries are indexed."""
        source_root = tree / location
        (source_root / "New_Entry").mkdir(parents=True)
        index = core.TreeIndex.build(tree, source_root=source_root)
        assert set(index.exact) == {"satinstars", "mikallen", "ulichan"}

    def test_entry_is_filed_from_a_source_inside_the_tree(self, tree):
        """A known person's entry moves to them and an unknown one stays."""
        source_root = tree / "to_sort"
        for name in ("Mik Allen - Set", "Nobody_Known_[Site]"):
            (source_root / name).mkdir(parents=True)
        assert people_sort_filer.main(["--source_path", str(source_root), "--target_path", str(tree)]) == 0
        assert (tree / "m" / "Mik_Allen" / "Mik Allen - Set").is_dir()
        assert [entry.name for entry in source_root.iterdir()] == ["Nobody_Known_[Site]"]
