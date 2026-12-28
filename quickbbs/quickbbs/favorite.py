"""
Favorite Model - Per-user favorites for gallery files and directories

Requires Django 6.1+: the `user` foreign key uses `models.DB_CASCADE`, a
DB-enforced `ON DELETE` constraint added in Django 6.1. It does not exist on
Django 6.0 or earlier. Downgrading would mean switching it back to the
classic `models.CASCADE` (app-level, not DB-enforced) and regenerating
migrations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db import models
from django.db.models import BooleanField, Exists, OuterRef, Q, Subquery, Value

from quickbbs.common import normalize_sha_input

if TYPE_CHECKING:
    from django.contrib.auth.models import _AnyUser
    from django.db.models.query import QuerySet

    from .directoryindex import DirectoryIndex
    from .fileindex import FileIndex


class Favorite(models.Model):
    """
    A user's favorited file or directory.

    Exactly one of `file_unique_sha256`/`dir_fqpn_sha256` is set (enforced by
    the `favorite_exactly_one_target` CheckConstraint). Favoriting a directory
    does not favorite the files inside it.

    The target is stored as its SHA256, with no foreign key, so a favorite
    survives its FileIndex/DirectoryIndex row being deleted and re-indexed.
    While no row has that SHA256 the favorite is not listed. Both SHA256
    values include the path, so a moved or renamed target is no longer
    favorited. An edited file stays favorited: move_files() stores its new
    SHA256.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DB_CASCADE,
        related_name="favorites",
    )
    file_unique_sha256 = models.CharField(max_length=64, null=True, blank=True, default=None)  # FileIndex.unique_sha256
    dir_fqpn_sha256 = models.CharField(max_length=64, null=True, blank=True, default=None)  # DirectoryIndex.dir_fqpn_sha256
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        """Model metadata: exactly-one-target and per-user-uniqueness constraints."""

        verbose_name = "Favorite"
        verbose_name_plural = "Favorites"
        constraints = [
            models.CheckConstraint(
                condition=Q(file_unique_sha256__isnull=False) ^ Q(dir_fqpn_sha256__isnull=False),
                name="favorite_exactly_one_target",
            ),
            models.UniqueConstraint(
                fields=["user", "file_unique_sha256"],
                name="unique_user_file_favorite",
                condition=Q(file_unique_sha256__isnull=False),
            ),
            models.UniqueConstraint(
                fields=["user", "dir_fqpn_sha256"],
                name="unique_user_directory_favorite",
                condition=Q(dir_fqpn_sha256__isnull=False),
            ),
        ]
        indexes = [models.Index(fields=["user", "-created"])]

    def __str__(self) -> str:
        """Return a short human-readable label for admin/debugging use.

        Returns:
            "<username> -> file <sha256>" or "<username> -> directory <sha256>"
        """
        if self.file_unique_sha256:
            return f"{self.user} -> file {self.file_unique_sha256}"
        return f"{self.user} -> directory {self.dir_fqpn_sha256}"

    @classmethod
    def toggle(
        cls,
        user: _AnyUser,
        *,
        file_sha256: str | None = None,
        dir_sha256: str | None = None,
    ) -> bool:
        """
        Toggle a favorite for the given user and target.

        Exactly one of `file_sha256`/`dir_sha256` must be provided.

        Args:
            user: The user toggling the favorite.
            file_sha256: unique_sha256 of the FileIndex to toggle.
            dir_sha256: dir_fqpn_sha256 of the DirectoryIndex to toggle.

        Returns:
            True if the item is now favorited, False if it was unfavorited.

        Raises:
            ValueError: If neither or both of file_sha256/dir_sha256 are given,
                or no indexed file/directory has the given SHA256.
        """
        if (file_sha256 is None) == (dir_sha256 is None):
            raise ValueError("Exactly one of file_sha256 or dir_sha256 is required.")

        lookup = cls._resolve_target(file_sha256=file_sha256, dir_sha256=dir_sha256)

        deleted, _ = cls.objects.filter(user=user, **lookup).delete()
        if deleted:
            new_state = False
        else:
            cls.objects.create(user=user, **lookup)
            new_state = True

        cls._invalidate_layout_cache_for_target(lookup)
        return new_state

    @classmethod
    def move_files(cls, new_shas: dict[str, str]) -> None:
        """
        Store the new SHA256 of files whose content changed, for every user.

        A user who already has a favorite with the new SHA256 keeps that one.
        The caller provides the transaction.

        Args:
            new_shas: Maps the old unique_sha256 of each file to its new one.
        """
        favorited = cls.objects.filter(file_unique_sha256__in=new_shas).values_list("file_unique_sha256", flat=True)
        for old_sha in set(favorited):
            old_favorites = cls.objects.filter(file_unique_sha256=old_sha)
            old_favorites.filter(user__in=cls.objects.filter(file_unique_sha256=new_shas[old_sha]).values("user")).delete()
            old_favorites.update(file_unique_sha256=new_shas[old_sha])

    @staticmethod
    def _invalidate_layout_cache_for_target(lookup: dict[str, str]) -> None:
        """
        Invalidate gallery listing caches for the directory a toggle affects.

        A file favorite changes that file's home_directory's listing order
        (favorite-first sort). A directory favorite changes the *parent*
        directory's listing (the badge shown while browsing the parent) —
        the favorited directory's own listing is unaffected, since favoriting
        a directory does not cascade to the files inside it.

        Args:
            lookup: The single-key dict from _resolve_target().
        """
        # Deferred: avoids a module-load-time cycle — .directoryindex/.fileindex
        # import back into this chain via quickbbs.models.
        # pylint: disable-next=import-outside-toplevel
        from quickbbs.cache_registry import clear_layout_cache_for_directories

        if "file_unique_sha256" in lookup:
            # pylint: disable-next=import-outside-toplevel
            from .fileindex import FileIndex

            home_directory_id = (
                FileIndex.objects.filter(unique_sha256=lookup["file_unique_sha256"]).values_list("home_directory_id", flat=True).first()
            )
            clear_layout_cache_for_directories({home_directory_id})
        else:
            # pylint: disable-next=import-outside-toplevel
            from .directoryindex import DirectoryIndex

            parent_directory_id = (
                DirectoryIndex.objects.filter(dir_fqpn_sha256=lookup["dir_fqpn_sha256"]).values_list("parent_directory_id", flat=True).first()
            )
            clear_layout_cache_for_directories({parent_directory_id})

    @classmethod
    def is_favorited(
        cls,
        user: _AnyUser | None,
        *,
        file_sha256: str | None = None,
        dir_sha256: str | None = None,
    ) -> bool:
        """
        Return whether the given user has favorited the given target.

        Exactly one of `file_sha256`/`dir_sha256` must be provided. Always
        False for an anonymous/None user — no query issued.

        Args:
            user: The user to check.
            file_sha256: unique_sha256 of the FileIndex to check.
            dir_sha256: dir_fqpn_sha256 of the DirectoryIndex to check.

        Returns:
            True if a matching Favorite row exists.

        Raises:
            ValueError: If neither or both of file_sha256/dir_sha256 are given.
        """
        if (file_sha256 is None) == (dir_sha256 is None):
            raise ValueError("Exactly one of file_sha256 or dir_sha256 is required.")
        if user is None or not user.is_authenticated:
            return False

        if file_sha256 is not None:
            lookup = {"file_unique_sha256": normalize_sha_input(file_sha256)}
        else:
            # The check above guarantees dir_sha256 is set when file_sha256 is None.
            assert dir_sha256 is not None
            lookup = {"dir_fqpn_sha256": normalize_sha_input(dir_sha256)}
        return cls.objects.filter(user=user, **lookup).exists()

    @classmethod
    def for_user(cls, user: _AnyUser | None) -> tuple[QuerySet[DirectoryIndex], QuerySet[FileIndex]]:
        """
        Return the directories and files favorited by the given user.

        Both querysets exclude delete_pending items and are ordered newest
        favorite first. Empty querysets for an anonymous/None user.

        Args:
            user: The user whose favorites to fetch.

        Returns:
            Tuple of (favorited directories, favorited files).
        """
        # Deferred: avoids a module-load-time cycle with .directoryindex/.fileindex,
        # which both import back into this chain via quickbbs.models.
        # pylint: disable-next=import-outside-toplevel
        from .directoryindex import DirectoryIndex

        # pylint: disable-next=import-outside-toplevel
        from .fileindex import FileIndex

        if user is None or not user.is_authenticated:
            return DirectoryIndex.objects.none(), FileIndex.objects.none()

        favorites = Favorite.objects.filter(user=user)
        directories = (
            DirectoryIndex.objects.filter(
                dir_fqpn_sha256__in=favorites.filter(dir_fqpn_sha256__isnull=False).values("dir_fqpn_sha256"),
                delete_pending=False,
            )
            .alias(favorited_at=Subquery(favorites.filter(dir_fqpn_sha256=OuterRef("dir_fqpn_sha256")).values("created")))
            .order_by("-favorited_at")
        )
        files = (
            FileIndex.objects.filter(
                unique_sha256__in=favorites.filter(file_unique_sha256__isnull=False).values("file_unique_sha256"),
                delete_pending=False,
            )
            .alias(favorited_at=Subquery(favorites.filter(file_unique_sha256=OuterRef("unique_sha256")).values("created")))
            .order_by("-favorited_at")
        )
        return directories, files

    @staticmethod
    def annotate_is_favorited(
        queryset: QuerySet[DirectoryIndex] | QuerySet[FileIndex],
        user: _AnyUser | None,
        *,
        target_field: str,
    ) -> QuerySet[Any]:
        """
        Annotate a DirectoryIndex/FileIndex queryset with `is_favorited`.

        This is the single implementation of the favorite-first leading
        sort key used by SORT_MATRIX/DIR_SORT_MATRIX (quickbbs/common.py):
        every caller that orders by those matrices annotates `is_favorited`
        onto its queryset via this method first, so `-is_favorited` in the
        matrix resolves to a real column rather than an unrecognized field.

        For an authenticated user, `is_favorited` is a correlated
        `Exists` subquery matching the target's SHA256 — one index probe per
        row against Favorite's UniqueConstraint-backed (user, SHA256) indexes,
        not a join or a separate round trip.

        For an anonymous/None user, `is_favorited` is a constant
        `Value(False, ...)` column instead — no Favorite table access at
        all, and the resulting query (modulo one constant SELECT column) is
        the same one that ran before this feature existed.

        Args:
            queryset: A DirectoryIndex or FileIndex queryset to annotate.
            user: The requesting user, or None/AnonymousUser.
            target_field: "directory" for a DirectoryIndex queryset, "file"
                for a FileIndex queryset.

        Returns:
            The same queryset with an `is_favorited` annotation added.
        """
        if user is not None and user.is_authenticated:
            if target_field == "file":
                favorites = Favorite.objects.filter(user=user, file_unique_sha256=OuterRef("unique_sha256"))
            else:
                favorites = Favorite.objects.filter(user=user, dir_fqpn_sha256=OuterRef("dir_fqpn_sha256"))
            return queryset.annotate(is_favorited=Exists(favorites))
        return queryset.annotate(is_favorited=Value(False, output_field=BooleanField()))

    @staticmethod
    def _resolve_target(*, file_sha256: str | None, dir_sha256: str | None) -> dict[str, str]:
        """
        Resolve a SHA256 string into a Favorite lookup kwarg.

        Args:
            file_sha256: unique_sha256 of a FileIndex, or None.
            dir_sha256: dir_fqpn_sha256 of a DirectoryIndex, or None.

        Returns:
            A single-key dict suitable for Favorite.objects.filter(**lookup)
            / Favorite.objects.create(**lookup): {"file_unique_sha256": ...} or
            {"dir_fqpn_sha256": ...}.

        Raises:
            ValueError: If the referenced FileIndex/DirectoryIndex doesn't exist.
        """
        # Deferred: same cyclic-import rationale as for_user() above.
        # pylint: disable-next=import-outside-toplevel
        from .directoryindex import DirectoryIndex

        # pylint: disable-next=import-outside-toplevel
        from .fileindex import FILEINDEX_SR_FILETYPE, FileIndex

        if file_sha256 is not None:
            file_sha256 = normalize_sha_input(file_sha256)
            if FileIndex.get_by_sha256(file_sha256, unique=True, select_related=FILEINDEX_SR_FILETYPE) is None:
                raise ValueError(f"No FileIndex found for unique_sha256={file_sha256!r}")
            return {"file_unique_sha256": file_sha256}

        # dir_sha256 is guaranteed non-None here: callers enforce exactly one
        # of file_sha256/dir_sha256 is set before calling this method.
        assert dir_sha256 is not None
        dir_sha256 = normalize_sha_input(dir_sha256)
        found, _ = DirectoryIndex.search_for_directory_by_sha(dir_sha256)
        if not found:
            raise ValueError(f"No DirectoryIndex found for dir_fqpn_sha256={dir_sha256!r}")
        return {"dir_fqpn_sha256": dir_sha256}
