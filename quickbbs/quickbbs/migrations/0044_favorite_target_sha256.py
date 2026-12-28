"""Store each Favorite's target as its SHA256 instead of a foreign key."""

from django.db import migrations, models
from django.db.models import OuterRef, Q, Subquery


def _require_no_missing_target(favorites, description):
    """Raise RuntimeError, rolling the migration back, if any favorite has no target."""
    missing = list(favorites.values_list("pk", flat=True))
    if missing:
        raise RuntimeError(f"{len(missing)} Favorite row(s) have no {description}; nothing was changed. Favorite ids: {missing[:20]}")


def copy_ids_to_sha256(apps, schema_editor):
    """Fill the SHA256 columns from the rows the foreign keys point at."""
    favorites = apps.get_model("quickbbs", "Favorite").objects.using(schema_editor.connection.alias)
    file_index = apps.get_model("quickbbs", "FileIndex").objects.using(schema_editor.connection.alias)
    directory_index = apps.get_model("quickbbs", "DirectoryIndex").objects.using(schema_editor.connection.alias)
    favorites.filter(file__isnull=False).update(
        file_unique_sha256=Subquery(file_index.filter(pk=OuterRef("file_id")).values("unique_sha256")),
    )
    favorites.filter(directory__isnull=False).update(
        dir_fqpn_sha256=Subquery(directory_index.filter(pk=OuterRef("directory_id")).values("dir_fqpn_sha256")),
    )
    _require_no_missing_target(favorites.filter(file_unique_sha256__isnull=True, dir_fqpn_sha256__isnull=True), "target SHA256")


def copy_sha256_to_ids(apps, schema_editor):
    """Fill the foreign keys from the rows that have the stored SHA256."""
    favorites = apps.get_model("quickbbs", "Favorite").objects.using(schema_editor.connection.alias)
    file_index = apps.get_model("quickbbs", "FileIndex").objects.using(schema_editor.connection.alias)
    directory_index = apps.get_model("quickbbs", "DirectoryIndex").objects.using(schema_editor.connection.alias)
    favorites.filter(file_unique_sha256__isnull=False).update(
        file_id=Subquery(file_index.filter(unique_sha256=OuterRef("file_unique_sha256")).values("pk")),
    )
    favorites.filter(dir_fqpn_sha256__isnull=False).update(
        directory_id=Subquery(directory_index.filter(dir_fqpn_sha256=OuterRef("dir_fqpn_sha256")).values("pk")),
    )
    _require_no_missing_target(favorites.filter(file__isnull=True, directory__isnull=True), "indexed target")
    # PostgreSQL refuses ALTER TABLE while deferred foreign key checks are pending.
    schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):

    dependencies = [
        ("quickbbs", "0043_favorite_model"),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="favorite", name="favorite_exactly_one_target"),
        migrations.RemoveConstraint(model_name="favorite", name="unique_user_file_favorite"),
        migrations.RemoveConstraint(model_name="favorite", name="unique_user_directory_favorite"),
        migrations.AddField(
            model_name="favorite",
            name="file_unique_sha256",
            field=models.CharField(blank=True, default=None, max_length=64, null=True),
        ),
        migrations.AddField(
            model_name="favorite",
            name="dir_fqpn_sha256",
            field=models.CharField(blank=True, default=None, max_length=64, null=True),
        ),
        migrations.RunPython(copy_ids_to_sha256, copy_sha256_to_ids),
        migrations.RemoveField(model_name="favorite", name="file"),
        migrations.RemoveField(model_name="favorite", name="directory"),
        migrations.AddConstraint(
            model_name="favorite",
            constraint=models.CheckConstraint(
                condition=Q(("file_unique_sha256__isnull", False), ("dir_fqpn_sha256__isnull", False), _connector="XOR"),
                name="favorite_exactly_one_target",
            ),
        ),
        migrations.AddConstraint(
            model_name="favorite",
            constraint=models.UniqueConstraint(
                condition=Q(("file_unique_sha256__isnull", False)), fields=("user", "file_unique_sha256"), name="unique_user_file_favorite"
            ),
        ),
        migrations.AddConstraint(
            model_name="favorite",
            constraint=models.UniqueConstraint(
                condition=Q(("dir_fqpn_sha256__isnull", False)), fields=("user", "dir_fqpn_sha256"), name="unique_user_directory_favorite"
            ),
        ),
    ]
