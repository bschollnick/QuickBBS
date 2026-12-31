## Links & Aliases

**Date Created:** 2026-07-09  
**Last Updated:** 2026-12-30  
**Last Reviewed:** 2026-09-20

QuickBBS can display "shortcut" entries in a gallery that point at another directory in the gallery tree.  Three file types are supported:

* **`.link` files** — A simple QuickBBS-native shortcut file, for every operating system.  See [Making a `.link` File](#making-a-link-file).
* **`.lnk` files** — Standard Windows shortcuts (followed only when QuickBBS runs on Windows).  Create one in Explorer (right-click → Create shortcut) and put it in a gallery directory.
* **`.alias` files** — Standard macOS Finder aliases (macOS only).  Create one in the Finder (File → Make Alias, or ⌘L) and drop it into a gallery directory.  
    * While aliases normally do not need a file extension, to be recognized by QuickBBS, the alias file **MUST** have an .alias file extension.  e.g. `Link_to_other_directory.alias`.

When a link or alias resolves successfully, it appears in the gallery as a virtual directory: it gets a thumbnail, and clicking it navigates to the target directory.

On a system that cannot read an `.alias` or `.lnk` file, the rest of the directory is scanned as usual.  The file is recorded without a target, or keeps the target it already has, and the log says so once each time QuickBBS starts.

To make a pair of shortcuts, one in each of two directories, run `utilities/create_aliases.py` on macOS or `utilities/create_links.py` on Windows.

---

## Making a `.link` File

A `.link` file can be empty: its **name** says what to show and where it goes.  Copy or create any file, and rename it:

`<name>=<folder>__<folder>.link`

For example, `Paris Trip=2024__paris.link` opens the directory whose path ends with `2024/paris`.

* Two underscores (`__`) separate folder names.  A folder whose own name contains `__` cannot be a target.
* Give at least the **last two** folder names.  When more than one directory matches, the link opens none of them and the log lists them; add another folder name in front.
* The link still works after a folder higher up is renamed or moved.
* The whole path also works, from `albums` (`Paris Trip=albums__2024__paris.link`) or from the top of the disk.
* Capital letters make no difference.

The older form, `Paris Trip*albums__2024__paris.link`, still works.  It needs the whole path, ignores apostrophes, and cannot be used on Windows, which does not allow `*` in a file name.

---

## How Alias Resolution Works (v4.00+)

Alias resolution was re-engineered in v4.00 to be more robust, particularly for aliases whose targets live on a *different* volume than the gallery (for example, a "masters" drive whose content was copied into the albums tree).

When QuickBBS encounters an `.alias` file, resolution happens in two stages:

### Stage 1: Resolve the alias itself

The macOS Foundation framework resolves the alias bookmark to its raw target path.

**Important:** Resolution deliberately **never mounts a volume**.  If the alias points at a volume that is not currently mounted, the alias cannot be resolved — this is by design, to prevent gallery browsing from triggering network mounts or disk spin-ups.  Mount the volume yourself if you need those aliases to work.

On Windows, a `.lnk` shortcut is read by Windows itself, through `pywin32`.  When Windows cannot find the target, the path written in the shortcut is used.

### Stage 2: Translate the target to a gallery directory

The resolved target path is matched to a directory in the gallery database, in this order:

1. **Direct match** — If the target is already inside the albums tree, it is looked up directly.
2. **`ALIAS_MAPPING` override** — An explicit translation table in `secrets.py` (see below).  The longest matching path prefix wins.  If a mapping matches but the translated directory does not exist in the gallery, the link is reported as a *missing gallery copy* — it will not fall through to guessing.
3. **Suffix matching** — The target's trailing path components are matched against existing gallery directories.  At least **two** trailing components must match; a bare directory-name match is never trusted, because a single name can easily match the wrong directory.

At each step, a second candidate with spaces replaced by underscores is also tried (e.g. `game 1.0` also matches a gallery copy named `game_1.0`), to accommodate copy tools that rename directories.

If no match is found, the link is treated as broken and logged.

---

## The `ALIAS_MAPPING` Setting

If your aliases point at an external/masters volume whose content is mirrored inside the albums tree, add an explicit translation in `secrets.py` — its entries are machine-specific paths, and `secrets.py` is never committed:

```python
ALIAS_MAPPING = {
    # "alias target prefix"        :  "equivalent gallery path"
    r"/volumes/masters/masters":      r"/volumes/.../albums/collection_name",
}
```

* Keys and values are path *prefixes*; anything after the matched prefix is carried over to the gallery path.
* Prefixes only match at path-component boundaries (`/volumes/x/videos_old` will not match a `/volumes/x/videos` key).
* When multiple keys match, the longest one wins, so overlapping entries are safe.

Use `ALIAS_MAPPING` whenever suffix matching alone is ambiguous or the directory layout differs between the source volume and the gallery.

---

## Repairing Link Targets

If aliases were indexed before an `ALIAS_MAPPING` entry existed, or the gallery tree has been reorganized, stored link targets can go stale.  Every `scan` of directories or files re-resolves the link files in the database before its first operation and after its last one, and repairs those whose target can be found.

The `repair_link_targets` management command does the same check on its own, after re-reading the folders that hold the links:

```bash
cd quickbbs

# Preview: report what would change without saving anything
python manage.py repair_link_targets --dry-run

# Repair: re-point mismatched targets
python manage.py repair_link_targets
```

The command:

* Clears the alias-resolution cache, so mapping changes take effect immediately.
* Re-points any link whose stored target no longer matches the current resolution.
* Uses the path stored in an alias when macOS can no longer find the original folder.
* Leaves a link alone when it no longer resolves but its gallery directory still exists, and lists it.
* Reports links whose targets **cannot** be resolved (broken links), so you can fix or remove them.  A broken link is shown in the gallery without a destination until it is repaired.
* Reports any directory records that fall outside the albums tree.

Run it with `--dry-run` first after changing `ALIAS_MAPPING` or moving directories around, then run it for real once the report looks correct.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Alias shows no thumbnail / doesn't navigate | Target volume not mounted | Mount the volume (QuickBBS will never mount it for you) |
| Alias resolves to the wrong directory | Ambiguous suffix match | Add an explicit `ALIAS_MAPPING` entry, then run `repair_link_targets` |
| Aliases stopped working after reorganizing directories | Stale stored targets | `python manage.py repair_link_targets` |
| A `.link` file opens nothing | One folder name, no match, or several matches | Read the log, then rename the file with more folder names |
| Alias target reported as "missing gallery copy" | Mapping matched, but the directory isn't in the gallery | Copy the content into the albums tree, or correct the mapping |
