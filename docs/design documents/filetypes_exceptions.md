# filetypes — Exception Taxonomy

**Date Created:** 2026-08-10  
**Last Updated:** 2026-12-29  
**Last Reviewed:** 2026-12-28

**Companion to:** [`filetypes_design.md`](filetypes_design.md)
**Author:** Benjamin Schollnick

---

## What this is

`filetypes` defines no exception classes. This document lists the standard exceptions
that leave the app or are caught in it: those raised while the in-memory registry is
loaded, those raised by a lookup, and those handled by the `refresh_filetypes` command.

---

## Reload failures propagate

[`load_filetypes()`](filetypes_design.md#load_filetypesforcefalse) (`models.py`) lets
every exception through. On a failure it first sets the in-memory copy to `None`, so the
next lookup queries the database again and no lookup uses outdated data.

| Caller | Effect of a failed load |
|---|---|
| `FiletypeLoaderMiddleware`, on the first request | The request fails with a server error. The next request tries again |
| The `post_save`/`post_delete` signal handler (`apps.py`) | The exception reaches the code that saved or deleted the row, such as an admin edit |
| `refresh_filetypes` | The command ends with status 1 on a `DatabaseError` |

### `DatabaseError`

Raised when the table cannot be read, for example when it does not exist or the database
is unreachable.

### `SynchronousOnlyOperation`

Raised by Django when `load_filetypes()` or a first lookup runs inside an event loop.
Async callers wrap the call in `sync_to_async()`, as
`FiletypeLoaderMiddleware.__acall__` does. Once the registry is loaded, a lookup is a
dict read and cannot raise it.

---

## `KeyError` from a lookup

[`return_filetype(fileext)`](filetypes_design.md#return_filetypefileext) raises `KeyError`
when the extension has no row. Its callers do not catch it:

- `DirectoryIndex.add_directory()` asks for `.dir`, and `send_thumbnail()` for `.none`.
  Both rows are written by `refresh_filetypes`, so a `KeyError` here means the command has
  not been run on this database.
- `FileIndex.from_filesystem()` first checks the extension with
  [`filetype_exists_by_ext()`](filetypes_design.md#filetype_exists_by_extfileext), and
  skips a file whose extension is not registered.

---

## `refresh_filetypes`

`Command.handle()` catches `DatabaseError` and `OperationalError`, writes the error to
standard error and exits with status 1. The rows are written in one transaction, so a
failed write changes none of them.

`refresh_filetypes()` raises `CommandError` when `FILETYPE_COLORS` or
`FILETYPE_COLOR_OVERRIDES` is wrong (see
[`filetypes_design.md` Section 4.6](filetypes_design.md#46-managementcommandsrefresh_filetypespy)).
Django prints its message and exits with status 1.

A missing icon file raises `FileNotFoundError`, which is not caught. The icons are read
before the first write, so no row has changed. The same applies to the color settings.
