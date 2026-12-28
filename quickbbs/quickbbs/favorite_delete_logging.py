"""
Diagnostic logging for Favorite deletions made through the ORM.

Favorite.user uses models.DB_CASCADE (a DB-level ON DELETE CASCADE), so
deleting a user removes that user's Favorite rows inside Postgres, without
Django's pre_delete signal and without a log entry here. Deleting a
FileIndex/DirectoryIndex row does not remove Favorite rows.

Connected once from QuickbbsConfig.ready() (quickbbs/apps.py). Logs to the
"quickbbs.favorite_deletes" logger (routed to logs/quickbbs.log per
settings.LOGGING): the deleted row and the Python call stack that deleted it.
"""

from __future__ import annotations

import logging
import traceback
from typing import TYPE_CHECKING, Any

from django.db.models.signals import pre_delete

if TYPE_CHECKING:
    from quickbbs.favorite import Favorite

logger = logging.getLogger("quickbbs.favorite_deletes")


def _log_favorite_delete(instance: Favorite, **kwargs: Any) -> None:
    """Log a direct (Django ORM-level) delete of a Favorite row.

    Args:
        instance: The Favorite instance about to be deleted.
        **kwargs: Unused signal kwargs (signal, sender, using).
    """
    target = f"file_unique_sha256={instance.file_unique_sha256}" if instance.file_unique_sha256 else f"dir_fqpn_sha256={instance.dir_fqpn_sha256}"
    logger.info(
        "Favorite delete: pk=%s user_id=%s %s\n%s",
        instance.pk,
        instance.user_id,
        target,
        "".join(traceback.format_stack()[:-1]),
    )


def connect() -> None:
    """Connect the pre_delete receiver. Call once from AppConfig.ready().

    Deferred import of the model: apps.py's ready() runs before the app
    registry is guaranteed fully populated for cross-app model imports.
    """
    from quickbbs.favorite import Favorite  # pylint: disable=import-outside-toplevel

    pre_delete.connect(_log_favorite_delete, sender=Favorite, dispatch_uid="quickbbs.log_favorite_delete")
