# Utilities

**Date Created:** 2026-09-23  
**Last Updated:** 2026-12-29  
**Last Reviewed:** 2026-09-23  

Standalone maintenance scripts. Nothing here imports Django, touches the
database, or runs inside the QuickBBS application — each one is run by hand
from the command line against the filesystem.

That is the boundary: a script belongs here when it does not need
`DJANGO_SETTINGS_MODULE` to run. Code that uses models, views, or the ORM
belongs in `quickbbs/` with the application, and a recurring check that
answers a question about project files belongs in `claude_docs/tools/`.

| Script | What it does |
|---|---|
| `create_aliases.py` | Create a pair of bidirectional macOS Finder aliases between two directories. |
| `create_links.py` | Create a pair of bidirectional Windows shortcuts between two directories. Needs Windows and `pywin32`. |
| `sync_video_aliases.py` | Create, check and repair the two-way Finder aliases between the videos tree and the people tree. |
| `find_empty_dirs.py` | Report empty directories under a tree. |
| `instagram_downloader.py` | Download Instagram posts with offset and limit support. |
| `people_sort_filer.py` | File folders and loose files from `people_sort` into the `people` tree by resolved person. |
| `anime_sort_filer.py` | File directories and loose files from `Anime_Sort` into the `anime` tree by resolved show. |
| `sort_filer_core.py` | Shared by both filers: the tree index, moves and copies with metadata, collision handling, and the report. Not run directly. |

## Running

Each script is run directly and takes `--help`:

```bash
poetry run python utilities/people_sort_filer.py \
    --source_path /Volumes/example/people_sort \
    --target_path /Volumes/example/people \
    --dry-run

poetry run python utilities/anime_sort_filer.py \
    --source_path /Volumes/example/Anime_Sort \
    --target_path /Volumes/example/anime \
    --dry-run
```

The sort filers also run as modules from the repository root
(`poetry run python -m utilities.anime_sort_filer`). Both take the same
arguments. Each moves and deletes, so it
takes both trees as arguments and has no default for either: run with no
arguments and it prints its help and stops. Run it with `--dry-run` first — that prints
exactly what a real run would do, marked `[dry-run]`, and writes nothing.
`--max_count <N>` bounds how many entries a real run will copy, which is
how a first run is staged.

`people_sort_filer.py` also reads release-style names, matching the person
exactly: `Site.24.01.31.First.Last.Title`, `Site.2025.First.Last.Title`,
`Site 24 01 31 First Last Title`, `First Last 24 01 31 Title`,
`First-Last.24.01.31.Title`, and `Title_-_First_Last_[Site]`. A leading
`www.site.com - ` is ignored. An entry naming several people goes to each
one who has a directory, and a `WARNING` line names the others. The source
folder may sit inside the target tree.

When a folder names nobody in the usual place, the tool looks for an exact
match in these: `Site.com_13.03.18.First.Last.Title`,
`Site 2025 First Last Title`, `[Label] Person`, `[Studio: Model] Title`
(filed under the studio), `Title by Person`,
`Title [Person]`, `Title (Person)`, `Title - Person`,
`Title Person [AI Generated]`, and `Person-Title`. Directories named for a
character or a site (`NOT_PEOPLE` in the source) are skipped there.

A **loose file** is a file at the top level of the source folder. A file
inside a folder is not a loose file: it is never examined, and it moves
with its folder. `people_sort_filer.py` files a loose file only when its
name is `Title - Person - <video id>` (a `fake` before the person is ignored) or `fake-first_last-<number>`, and
leaves every other loose file in place.

`anime_sort_filer.py` also files loose files when a show can be read from
the name, and leaves any other file alone. A directory whose whole name is
a show title is listed in the report and left in place.

`sync_video_aliases.py` puts an alias inside each folder of a person who is in
both trees. It removes and recreates an alias that is broken or opens the
wrong folder, and never changes a folder. Similar names are reported and not
linked; `--pairs_file` names a JSON file of `same_person` and
`different_people` pairs that settles them.

```bash
poetry run python utilities/sync_video_aliases.py \
    --videos_path /Volumes/example/videos \
    --people_path /Volumes/example/people \
    --dry-run
```

## Tests

`utilities/tests/` holds the test suite, collected by pytest through the
`testpaths` entry in `pytest.ini`. The tests use temporary directories and
fixture data; none of them read the real media volumes, so they run on a
machine with nothing mounted.

```bash
poetry run pytest utilities/
```
