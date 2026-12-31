# interactive_fiction — Implementation Guide

**Version:** 2.0
**Author:** Benjamin Schollnick

**Date Created:** 2026-09-09  
**Last Updated:** 2026-12-30  
**Last Reviewed:** 2026-09-20

**Companion to:** [`interactive_fiction_and_quickbbs.md`](interactive_fiction_and_quickbbs.md)
— read that first for the guiding principles and architecture; this document is the
how-to and build-order companion, covering integration steps, per-model detail, and
what remains to be built.

---

## 1. What this document is

A practical guide to two audiences: a **story author** who wants to get an Ink game
playable inside QuickBBS, and a **developer** picking up the remaining build work.
Where the main design document states *why* the app is shaped the way it is, this
document states *how* to actually do the integration — the concrete steps, the model
fields involved, and the order remaining work needs to happen in.

Status markers used throughout:

- ✅ **Built** — implemented and tested against real data.
- 🚧 **Designed, not built** — the design below is the intended one; no code exists
  yet, or only scaffolding exists.

---

## 2. Getting a story into QuickBBS — author's guide

### 2.1 Write and compile the story (offline)

1. Write the story in [Inky](https://github.com/inkle/inky), inkle's free Ink
   editor, or in a plain `.ink` text file.
2. Compile it to JSON:
   - In Inky: **File → Export → Export to JSON**.
   - From the command line: `inklecate story.ink` (produces `story.ink.json`).

   Either way, this step happens on the author's own machine. QuickBBS never
   compiles `.ink` source itself — the server only ever reads already-compiled JSON
   (main design document Section 1.2, Section 5).
3. Rename the compiled file's extension from `.json` to `.inkj`
   (`story.ink.json` → `story.inkj`). Plain `.json` is not a registered gallery
   extension. For a bundle, `MAIN_STORY_FILE` must name this file exactly.
4. Sanity-check the compiled JSON has the structure the interpreter expects: a top-level
   object with `inkVersion`, `root`, and `listDefs` keys, and an `inkVersion` within
   `SUPPORTED_INK_VERSIONS` (`quickbbs_settings.py`; currently `(21,)`). Inky/`inklecate`
   output already has this structure; this matters mainly if the JSON was produced or
   edited by hand.

### 2.2 Choose an ingestion path — ✅ Built

Both paths run the validation in Section 2.4.

- **Upload form:** one compiled story file. An uploaded story has no images, video,
  cover or manifest.
- **Game bundle:** one `.zip` holding the compiled story, its `manifest.yaml`, its media
  and any Python the game ships. One bundle produces one `Story` row.

A game that has pictures must be a bundle. Build one from a game folder with the
`ink-bundle` command from `ink_engine`:

```bash
ink-bundle build <game_folder>
ink-bundle verify <game>.zip
```

The manifest declares:

```yaml
MANIFEST_VERSION: 1
GAME_TITLE: The Lighthouse
GAME_AUTHOR: A. Marlow
GAME_VERSION: "1.2"
MAIN_STORY_FILE: lighthouse.inkj
REQUIRED_PLUGINS: [scheduling, character_occupancy]
COVER_IMAGE: images/cover.png
MEDIA_DIRECTORIES: [images]
```

`ink_engine`'s `docs/game_manifest_guide.md` describes every field, and its
`docs/building_a_game_bundle.md` describes the build. The manifest is YAML, so reading it
runs none of the game's code.

**Path A — Upload form.** ✅ Built. `story_views.upload()`, gated to
`quickbbs.common.can_upload_story()` (staff/superuser by default). The author uploads
the compiled `.inkj`; QuickBBS validates it (Section 2.4) and creates a `Story` row with
`owner` set to the uploading user, `is_public=False` by default.

**Path B — Scanner ingestion, from a bundle under `Albums/`.** ✅ Built. Put the `.zip` in
`Albums/interactive_fiction/`, or one level down in the game's own folder
(`<game>/<game>.zip`), then run `manage.py scan_if_stories`. The command runs, in order:

1. `ingestion.verify_stories()`, which marks a story unavailable when its source file is
   gone.
2. `ingestion.ingest_stories()`, which checks every bundle and creates or refreshes its
   `Story`. The compiled story is read and stored again only when the bundle changed or its
   story is unavailable.
3. `models.sync_engine_apis()`, which registers any new plugin as an `EngineAPI` row,
   disabled by default.

A game folder with no bundle is not ingested, and browsing a directory in the gallery
ingests nothing. The command also reports how many games declare plugins and still wait for
an administrator's approval to run them.

The resulting `Story` is owned by the account named in
`IF_SCAN_DEFAULT_OWNER` (`quickbbs_settings.py`; currently `if_librarian`), not by
whoever ran the scan. When ingestion fails, the reason is stored in
`Story.game_ingestion_error`, which Django admin shows as a filterable column. The next
scan tries the bundle again and reuses the same row.

### 2.3 Publish it

Whichever path created the `Story` row, it starts private (`is_public=False`
for uploads; scanner-ingested games likewise start private unless the manifest or a
subsequent admin edit changes that). To share it:

- Flip `is_public` to make it visible to every authenticated user (and, per the
  library view's anonymous branch, to anonymous visitors too).
- Or grant specific users access individually via `StoryAccess` — managed through
  Django admin only, no self-service form.

A game ingested via the scanner is also visible in ordinary gallery listings as a
directory/file like any other gallery content, but the gallery item's "Play" link
still enforces the same `user_can_access()` check as everything else in this app
(Section 6.3). Being visible in a listing is not the same as being playable.

### 2.4 What validation actually checks — ✅ Built

Both ingestion paths run the same checks before a `Story` row is created or updated:

- The upload parses as JSON.
- It has the expected top-level Ink structure (`inkVersion`, `root`, `listDefs`).
  A non-empty `listDefs` is fine — LISTs are supported.
- `inkVersion` falls within `SUPPORTED_INK_VERSIONS`; a story compiled against an
  unvalidated Ink version is rejected rather than silently misinterpreted.
- For the upload form: every `EXTERNAL` function the story declares has a
  same-named in-story fallback function, or the upload is rejected, naming the
  missing functions (`story_creation.validate_story_upload()`). A game bundle skips
  this check, since its plugins bind its `EXTERNAL` functions
  (`ingestion._ingest_one_bundle()`).
- For a bundle: its contents match the hashes recorded inside it, and the file
  `MAIN_STORY_FILE` names is in the bundle.
- For a bundle that was ingested before: if its contents changed, `GAME_VERSION` changed
  too. A bundle with new contents and the old version is refused as modified
  (`ingestion.check_bundle_integrity()`), so raise `GAME_VERSION` for every release.
  An administrator can accept the new contents with the story list's admin action
  "Approve the new contents of the selected bundles"
  (`ingestion.approve_changed_bundle()`).

A bundle whose contents are new, whether by a new `GAME_VERSION` or by that action, loses
`is_engine_trusted`: an administrator gives permission to run code again after reviewing
the new contents. A scan leaves a story alone that an administrator made unavailable.

A file that fails validation is never stored as a `Story` — for scanner ingestion,
the failure is recorded on the row via `Story.game_ingestion_error` and surfaced in
admin, not silently retried forever.

---

## 3. Ink authoring gotchas and application bindings

Verified while converting a large, pre-existing choice-based game into Ink — three
real Ink authoring mistakes surfaced during that conversion, each initially suspected
to be a QuickBBS interpreter bug. All three were checked against the official
`inkjs` reference runtime before touching `engine.py`, and all three turned out to be
correct, documented Ink behavior, reproduced identically by both `inkjs` and
QuickBBS's own interpreter. Nothing in `engine.py` needed to change. These are noted
here as authoring guidance so the next game doesn't lose time on the same three
things.

**Tunnel calls are `-> knot ->`, never `->-> knot`.** `->->` on its own is the *tunnel
return* statement (`POP_TUNNEL` — "pop back to wherever the tunnel was called from"),
not a way to spell "call this knot as a tunnel." Writing `->-> knot` compiles without
a compile error, but produces garbage bytecode — a string-literal push followed by an
unconditional tunnel-pop with no tunnel ever having been pushed — and the official
`inkjs` runtime throws a runtime error on it ("Found tunnel onwards statement, when
expected end of flow"). The correct call site is:

```ink
=== hub ===
-> stats_header ->
Rest of the hub content.

=== stats_header ===
Money: {money}
->->
```

**A `*` choice nested inside a bare `{condition: ...}` text block does not register
as a real choice.** This is a well-known Ink gotcha, not a QuickBBS-specific issue:

```ink
* [Always shown] -> a
{ hasFlag:
* [Only if hasFlag] -> b
}
```

`b`'s choice silently never appears, flag true or not — confirmed against `inkjs`
directly. The correct, documented pattern for a conditionally-visible choice is an
inline condition on the choice itself:

```ink
* [Always shown] -> a
* {hasFlag} [Only if hasFlag] -> b
```

**Use `+` (sticky), not `*` (once-only), for hub/menu choices that lead to
repeatable content.** A `*` choice's once-only pruning is keyed off its *target
container's* visit count, not the hub's — so `* [Talk to a character] -> that_scene`
permanently disappears the moment `that_scene` has been visited once, even if the
player returns to the hub many times over the course of the story. This is correct
Ink semantics (confirmed identical in both `inkjs` and `engine.py`'s
`_process_choice_point`/`_visit_count`), not a bug — `*` truly means "offer this once,
ever." Any menu/hub knot meant to be revisited across turns (a location, a status
screen, a shop) should use `+` for its navigation choices; reserve `*` for choices
that are narratively meant to happen at most once in the whole story.

For standard-Ink authoring rules more generally — choice syntax, structure,
`INCLUDE` scoping, LIST semantics, tunnels and the rest — see
[`Docs/ink_language_guide.md`](../ink_language_guide.md), and inkle's own
reference vendored at `quickbbs/interactive_fiction/ink_reference/`
(`ink_JSON_runtime_format.md` there is the spec `engine.py` implements). The
rest of this section covers what is specific to *this application*: how a story
reaches Python.

### 3.1 EXTERNAL bindings — the failure modes that are silent

`EXTERNAL` is how Ink calls out to the application. Three rules learned the hard way:

**Every `EXTERNAL` needs a fallback stub**, or the story cannot compile
standalone. The stub is also the hazard: if the binding is not actually
wired at runtime, the stub answers instead — `""` for a string, `false` for a
boolean — and **nothing raises**. Presence tests then answer "nobody is
anywhere" and the affected content simply never appears. A binding that is
declared, stubbed, and unwired looks exactly like a binding that works and
reports no.

**Bindings are gated by configuration.** A story receives an API's bindings
only if its manifest names that plugin *and* the `EngineAPI` row is
enabled (Section 6.6, Section 6.7). Both gates are silent when unset. A test harness that
assembles its own module list will therefore produce a *different* binding set
than the running game — always resolve through `engine_services.bindings_for()`,
the real production path.

**An EXTERNAL cannot hold state across calls** in the narrow case where the
the application has no place to put it — one-shot facts are better as plain Ink VARs.
This does *not* mean bindings can't take flags as ordinary arguments; passing
state in is fine and normal.

Prefer a **stateful binding over a shadow VAR**: `set_location(...)` /
`where_is(...)` reading the engine's own store beats a VAR that has to be
kept in sync by hand (Section 2.4).

**The worst outcome this project had: every binding silently falling through
to its stub, for months.** Two independent enablement gates were unset — the
API's own `is_enabled` flag, and the per-story opt-in table (which returns an
empty binding map when it has *no rows at all*). Every `.py` file, every
`EXTERNAL` declaration, and every descriptor was individually correct.
**Neither gate produces an error when unset.**

The consequence is worth stating plainly: every behaviour previously
"verified against the real engine" had been exercising the dead stub. Check
the wiring, not just the code:

```python
>>> bindings_for(story, {})
{}                        # <- the failure. Should be a dict of callables.
```

**Detect it with an impossible sentinel.** Make the Ink fallback stub return
a value the real binding can never produce (`-1`), then assert the observed
value is not it. That distinguishes "the binding ran" from "the stub ran",
which no ordinary assertion can.

**Watch for binding-name collisions.** If a generic plugin and a
game-specific module bind the same Ink function name, whichever is merged
second silently wins — order-dependent and never intended. Never opt a story
into both.

**An `EXTERNAL` parameter may not share a name with a global VAR:**
`argument 'zali_met': name has already been used for a var`. Grep for
`^VAR <name>` across *all* `.ink` files and recompile the whole corpus before
changing a signature — a single-file compile will not show it.

**An `EXTERNAL` argument may be an arbitrary expression**, which is usually
the fix when no plain boolean VAR exists:

```ink
~ temp p = ash_place_now(n_time, ash_charmed_level == 0)
```

**An `EXTERNAL` cannot supply a non-zero initial value** the way
`VAR x = "Davy"` can — it always starts at the engine's generic default. Seed
it at the character's real first-encounter scene, so nothing can read a wrong
value beforehand. Six wrong-default bugs came from missing this.

### 3.2 Testing that a binding is really wired

A declared-but-unwired `EXTERNAL` falls through to its Ink stub and answers
`""`/`false` forever, so "the tests pass" proves very little on its own. Two
checks that do prove something:

- **Assert each plugin's exact binding list.** Every new binding must be added
  to that assertion, so an accidental removal fails loudly.
- **Give the stub an impossible sentinel.** Have the Ink fallback return a
  value the real binding can never produce (`-1`), then assert the observed
  value is not it. That is what distinguishes "the binding ran" from "the stub
  ran" — no ordinary assertion can. Test the untrusted path too, confirming it
  really does fall through.

### 3.3 Runtime notes — for anyone working on `engine.py`

- **Truncate the output buffer per turn.** Ink's stream is append-only and
  each turn slices from its own start index; serializing the whole history
  grew saved state without bound (34KB → 114KB by turn 600, ~111 bytes/turn,
  69% of it output tokens).
- **Glue lookups are O(n) over the buffer**, so a runaway turn degrades
  quadratically rather than spinning at constant speed — a useful tell when
  diagnosing a hang.
- **Serialize the transient mid-dispatch flags.** Omitting `_eval_run_depth`
  (and `_pending_thread`, `_in_tag`, `_tag_buffer`, `_string_capture_stack`)
  made a snapshot taken mid-function-call resume with the counter reset,
  silently routing the "out" marker through a no-op branch and producing no
  output instead of the interpolated return value.
- **Reset per-turn tags.** Append-only tags leave every `image:` tag ever seen
  "active" for the rest of the story.
- **Port the RNG faithfully.** Shuffle uses a character-sum path hash plus the
  story seed — deliberately simple, matching the C# source.
- String operations are only `+`, `==`, `!=`. `?`/`!?` are LIST-only, which is
  why `not <string>` raises.

---

## 4. Story images and video — ✅ Built

Authors tag a knot, stitch, or line with an image or video reference using a plain
Ink tag:

```ink
=== forest_clearing ===
# image: forest_clearing.jpg
You step into a clearing. Sunlight filters through the leaves.
* [Look up]     -> look_up
* [Keep walking] -> deeper_woods
```

A video tag (`# video: clip.mp4`) works the same way. The tag names a file inside the
game's bundle, by its path from the game's root: `# image: church/front.jpg` is the file
`church/front.jpg`. Upper and lower case must match. The files need no gallery entry and
no separate linking step; a file is available once it is in an ingested bundle.

`bundle_media.resolve_tag_in_bundle()` finds the file. It tries, in order:

1. The game's own `resolve_tag()` function, when the bundle ships an `image_resolver.py`
   and `Story.is_engine_trusted` is set. A game uses this when its tags are not file paths.
2. The tag as a path.
3. For a tag with no extension, the tag with each of `.png`, `.jpg`, `.jpeg`, `.webp`,
   `.gif`, `.mp4`, `.webm` and `.mov` added.

A tag that matches nothing draws no picture, and the turn's text still appears. A story
with no bundle resolves no tags.

An untrusted game's `image_resolver.py` is never imported, so its tags are looked up as
paths only. A game whose tags are not file paths shows no pictures until an administrator
marks its story trusted.

**How a picture reaches the player.** `images.DjangoMediaResolver` turns each resolved
tag into a URL, and these views in `story_views.py` answer it:

| URL under `/if/` | View | Response |
|---|---|---|
| `<slug>/image/<tag>/` | `story_image()` | The file, streamed from the bundle in 256 KB pieces under ASGI and WSGI |
| `<slug>/video/<tag>/` | `story_video()` | The same, with Range requests so a player can seek; a range after the end gets a 416 |
| `<slug>/cover/` | `story_cover()` | The stored cover thumbnail, as JPEG |

Each view makes the same access check as playing the story (Section 6.3), so an image URL
does not expose a private story's art, and each requires sign-in when
`QUICKBBS_REQUIRE_LOGIN` is on. The image and video addresses serve only the picture and
video types in `bundle_media._CONTENT_TYPES`; SVG is not one. Any other file in the bundle,
such as the compiled story or the game's Python, answers 404. No setting limits the size of
a story image.

Each response carries an `ETag` and `Cache-Control: no-cache`: the browser keeps its copy
and asks before each use whether it is current. An unchanged file answers 304 without its
contents, and an updated bundle's files show at once. Only the visitor's own browser may keep a copy when the story is private or
sign-in is required.

Up to 8 bundles stay open per server process (`bundle_media.MAX_OPEN_BUNDLES`). A bundle
replaced on disk is reopened at its next use. If its `image_resolver.py` changed, restart
the server: the imported copy stays in memory.

**The cover.** `COVER_IMAGE` in the manifest names it. Without that field, the cover is
the first `cover.png`, `.jpg`, `.jpeg`, `.webp` or `.gif` in the game's root, then in
`images/`, then in `Images/`. Ingestion thumbnails it once at the gallery's `IMAGE_SIZE`
sizes and stores the result in `Story.cover_thumbnail`, so the library page never opens a
bundle to draw a cover.

### 4.1 Two authoring rules that bite

**Tags are per-turn, and the application must reset them.** Ink's tag list is
append-only within a turn; if the application does not clear `current_tags` at the
start of each `continue_story()`, every `image:` tag ever encountered stays
"active" for the rest of the story and the page accumulates stale art.
`engine.py` clears it — this is noted so a reimplementation does not omit it.

**A media tag interpolates, which is what makes one tag serve many variants:**

```ink
# image: {model}/{outfit}/greeting.jpg
```

That is the intended pattern for per-character art. But **a variant VAR chosen
at random must be chosen once and remembered** — `RANDOM()` re-rolls on every
knot visit (see the Ink guide's Randomness section), so re-rolling inside the
tag makes a character change appearance mid-scene. Roll once into a VAR, then
read the VAR from the tag.

`scan_if_stories` does not check tags. To check one, open `/if/<slug>/image/<tag>/`: a 404
means no file in the bundle matches it.

### 4.2 Pictures in the text, and tables

A turn is drawn in the order the story writes it: a picture tagged on its own
line comes before the next line's text, and a picture tagged at a line's end
comes after that line's text (`if_session/turn_sections.py`). An `# image:` or
`# video:` tag is a media cell; the text between two media tags is a text cell. A media cell is drawn as a
video when the file its tag resolves to is a video (`.mp4`, `.webm`, `.mov`), whatever the tag's prefix
(`ink_engine.media_resolver.media_kind()`).
A turn is drawn stacked, one cell per row, until a layout tag says otherwise.
Three optional tags lay a turn out, each taking effect where it is written:

| Tag | Effect |
|---|---|
| `# layout: columns` | Starts a table of two cells per row. `columns 3` gives three; `columns 20% 80%` gives one column per width. |
| `# layout: stacked` | Ends a table. The end of the turn ends one too. |
| `# row` | Ends the current row; the next cell starts a new one. |
| `# cell` | Ends the current text cell, so two text cells can sit side by side. `# cell: span 2` also makes the next cell span two columns. |

A row ends once its cells fill the table's columns. Columns hold whatever their
cells hold: a picture is first in its row when the story writes it before its
text. In a table, a tag the game does not resolve still makes its cell, empty,
so the cells after it keep their places. Below 768 px wide a table is drawn one
cell per row. An unknown layout is drawn stacked and logged as a warning.

```ink
=== high_street ===
A quiet street of large houses.
# layout: columns 20% 80%
{ knows_number_10:
    # image: house10.jpg
    Number 10, a gothic old house.
}
{ knows_number_12:
    # image: house12.jpg
    Number 12, a luxurious one.
}
# layout: stacked
-> DONE
```

Three more tags mark the line whose end they are written at, and end no cell.
`# class: sophie` draws the line as `<p class="line-sophie">`, styled by the
game's own stylesheet (`interactive_fiction/views.py` `_prose_styles_url()`).
`# portrait: <image tag>` draws that picture first inside the line, as
`<img class="turn-portrait">`, resolved like an `# image:` tag; this
application's stylesheet gives it a default size, which the game's stylesheet
can change (`resources/css/interactive-fiction.css`). Either value can be
computed while the game runs, and an empty value marks nothing.
`# option: <variable> <value>` draws the line as a radio button of the
choices form (`<input form="if-choices-form">`), named after the variable;
the lines naming one variable are one question, and `checked` marks the
answer chosen to begin with. `play_submit` sets each variable to the answer
sent before it takes the choice (`if_session.turn_form`).

"Story so far" keeps each turn's tags and their places, and draws each earlier
turn as it was shown, its options as plain text.

---

## 5. Playing a story — request flow — ✅ Built

1. **GET `/if/`** — the library view (`views.library`). Lists every `Story` the
   current user can access: owned, public, or explicitly granted, via
   `user_can_access()`. Anonymous visitors see public stories only.
2. **GET `/if/<slug>/`** — the play view (`views.play`), full page. Loads (or
   creates) the player's `CurrentGame` row for this story and renders the current
   turn's text and choices. If the story defines `NEW_GAME_FIELDS`, a player with no
   `CurrentGame` yet is routed through character creation first
   (`/if/<slug>/new-game/`) before a game state is created.
3. **POST `/if/<slug>/play/`** (`views.play_submit`) — submitting a choice. An HTMX
   partial swap: the story-text-and-choices region re-renders, not the page
   chrome. For a layout that draws a game panel (`models.LAYOUTS_WITH_PANEL`), every
   turn's response also carries the panel, swapped out of band, so it always shows
   this turn's data; undo, restart and loading a save do the same. The turn runs
   through `views._play_turn()`, which a panel command
   (`panel_views.play_panel_command`), taking an exit from the panel's compass
   (`panel_views.play_take_exit`, POST `/if/<slug>/take-exit/`) and running a
   story action from a panel action section (`panel_views.play_take_action`,
   POST `/if/<slug>/take-action/`) also use, in one transaction:
   - Locks the player's `CurrentGame` row (`select_for_update`) and compares the
     submitted `turn_count` and `turn_token` with the row's own. The token
     (`views.turn_token()`) tells apart two turns that share a count, which happens
     after an undo. A stale submission (a
     second browser tab that fell behind) is refused with a "story has moved on —
     refresh to continue" response before anything is rebuilt (Section 6.5).
   - Rehydrates an `InkRuntimeState` from `CurrentGame.state`, resolving this
     story's real `EXTERNAL` bindings via `engine_services.bindings_for()`
     (trust-gated per main design document Section 1.8 — re-derived fresh on every load,
     never itself part of the saved state).
   - Calls the interpreter to follow the chosen option and advance to the next
     stopping point (`choose()` then `continue_story()`).
   - Serializes the new state back into `CurrentGame.state`, keeping the state it
     replaced as the undo target. A save holds the transcript once: an undo step
     records only how it differs (`session_state.undo_target()` puts it back).
   A panel draws the active tab's sections, then the sections a game returns in
   `panel_slots`, whichever tab is showing (`play_panel.jinja`, each section drawn
   by `play_panel_section.jinja`). GET `/if/<slug>/panel/<tab>/`
   (`panel_views.play_panel_tab`) redraws the panel on another tab. A tab the reader
   opened stays open on later turns until the game selects a different one or the page
   is reloaded (`views._reader_tab()`). An action section (`layout: "actions"`) names a
   menu knot; `views.filled_game_panel()` lists its choices with
   `ink_engine.game_panel.fill_action_sections()`, one row per `# group:` tag with
   the group's `# image:` picture (`play_panel_actions.jinja`). Picking an action
   posts its group and label; the view looks it up again in a freshly listed panel
   and runs it with `InkRuntimeState.start_interlude()`, so the scene's choices
   return when the action's knot ends with `->->`.
   A panel command (`play_panel_command`) asks the game with
   `engine_services.game_panel_command_result()`. A message-only answer leaves
   the story where it is and shows in the panel's detail area. An answer naming a
   knot is played as the command's reaction with
   `ink_engine.game_panel.play_reaction()`: a real turn, recorded in the
   transcript under the answer's label. Choices are not refreshed after a
   command; a reaction that should leave the player in place ends by showing the
   location again.
   A turn the story stops with an Ink runtime error, a stale tab and an unreadable save
   each replace the story with their own message. Any other failed request leaves the
   page as it is and shows its reason in a notice over the story (`play_base.jinja`).
4. **POST `/if/<slug>/undo/`** restores that undo target, one turn at a time.
   **POST `/if/<slug>/restart/`** starts the story over. For a story with
   `NEW_GAME_FIELDS` it deletes the `CurrentGame` row and shows the
   character-creation form again, pre-filled with the answers this browser session
   last submitted for the story; the player submits it themselves.
5. **Save/load** (`/if/<slug>/saves/`, `save_views.py`) — copies `CurrentGame.state`
   into (or out of) a named `SaveState` slot, plus JSON export/import of a single
   slot. Loading a slot never mutates the slot itself.

Every step in this loop is stateless between requests — no process is held open for
a player between their turns (main design document Section 1.1).

---

## 6. Models

### 6.1 `Story` ✅ Built

The compiled story plus ownership/visibility/trust/game-manifest metadata.

| Field | Type | Notes |
|---|---|---|
| `owner` | FK → user | `DB_CASCADE` |
| `title` | `CharField` | |
| `slug` | `SlugField`, unique | |
| `compiled_json` | `JSONField` | The compiled `.ink.json` content |
| `ink_version` | `CharField` | From the compiled JSON, for compatibility checks |
| `is_public` | `BooleanField`, default `False` | Owner-only by default |
| `is_engine_trusted` | `BooleanField`, default `False` | Admin-only decision gating real EXTERNAL/plugin dispatch (Section 1.8 of the main design document) — never exposed on any user-facing form. Cleared when a bundle's contents are new (Section 2.4) |
| `source_fqfn` | `CharField`, blank default | Path of the bundle; `""` for upload-form stories |
| `source_sha256` | `CharField`, blank default | `""` for a bundle, which is checked by the three hashes below |
| `is_available` | `BooleanField`, default `True` | `False` when the source file has vanished (tombstoned, content cleared), when ingestion refused the bundle, or when an administrator cleared it; a scan does not undo the last |
| `game_author` | `CharField`, blank default | From the manifest |
| `game_required_plugins` | `JSONField`, default `list` | Plugin names the manifest declares — a declaration, not a grant of trust |
| `game_new_game_fields` | `JSONField`, default `list` | Character-creation form field definitions from the manifest |
| `game_ingestion_error` | `TextField`, blank default | Why ingestion refused the game; filterable in admin |
| `game_version` | `CharField`, blank default | The manifest's `GAME_VERSION` |
| `bundle_manifest_sha256`, `bundle_directory_sha256`, `bundle_story_sha256` | `CharField`, blank default | The bundle's hashes at its last ingestion (Section 2.4) |
| `main_story_member` | `CharField`, blank default | The file in the bundle that `compiled_json` was read from |
| `cover_thumbnail` | FK → `ThumbnailFiles`, null | `DB_SET_NULL`; the cover, thumbnailed at ingestion |
| `created_at` / `updated_at` | `DateTimeField` | |

`bundle_path` is a property: the path of the story's `.zip`, or `None` for a story with no
bundle.

Every other query on `Story` besides the actual play/step path (library listing, slot
manager, edit-page metadata, ingestion existence checks) should `.defer("compiled_json")`
or use an explicit `.only()` field list. Postgres TOASTs a value this large
out-of-line, so listing many stories should not force detoasting all of their JSON
just to render a title and cover thumbnail.

### 6.2 `StoryAccess` ✅ Built

Grants one specific user access to a non-public story. The owner always has implicit
access — no row is created for the owner.

| Field | Type | Notes |
|---|---|---|
| `story` | FK → `Story` | `DB_CASCADE` |
| `user` | FK → user | `DB_CASCADE` |
| `granted_at` | `DateTimeField`, auto-add | |

Unique together on `(story, user)`. Managed through Django admin only — no
self-service "add a user by name" form.

### 6.3 `user_can_access()` ✅ Built

A plain function, not a permissions framework:

```python
def user_can_access(story, user) -> bool:
    if not user.is_authenticated:
        return story.is_public
    if story.owner_id == user.id or user.is_superuser:
        return True
    if story.is_public:
        return True
    return story.grants.filter(user=user).exists()
```

The anonymous branch is not optional — the library view's combined query
(`Q(owner=request.user) | Q(is_public=True) | Q(grants__user=request.user)`) raises
if handed an `AnonymousUser`, since FK filters can't accept one. Any view that might
serve an anonymous request must branch before reaching that query, not rely on this
function alone to short-circuit safely.

### 6.4 Story images have no model ✅ Built

No table records which file a tag names. Each tag is resolved against the bundle when a
turn is drawn (Section 4). The one stored image is the cover, in `Story.cover_thumbnail`.

A `ThumbnailFiles` row is keyed by the SHA-256 of the image's bytes, so a cover has a row
there without a `FileIndex` row.

### 6.5 `CurrentGame` / `SaveState` ✅ Built

```python
class CurrentGame(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.DB_CASCADE, related_name="if_current_games")
    story = models.ForeignKey(Story, on_delete=models.DB_CASCADE, related_name="current_games")
    state = models.JSONField()  # InkRuntimeState.to_dict()
    turn_count = models.IntegerField(default=-1)  # denormalized copy of state["turn_count"]
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "story"], name="unique_user_story_current")]

class SaveState(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.DB_CASCADE, related_name="if_saves")
    story = models.ForeignKey(Story, on_delete=models.DB_CASCADE, related_name="saves")
    slot = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=100, blank=True)
    state = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "story", "slot"], name="unique_user_story_slot"),
            models.CheckConstraint(condition=models.Q(slot__lt=32), name="savestate_slot_ceiling"),
        ]
```

`slot` is capped by `MAX_SAVE_SLOTS_PER_STORY` (`quickbbs_settings.py`, default 5),
enforced in the view layer; the `CheckConstraint` at 32 is a hard database ceiling
well above any sane configured value, so a view-layer bug can't write slot 99 — it
does not track the actual configured cap.

**Concurrent-tab guard.** Two browser tabs playing the same story share one
`CurrentGame` row. `CurrentGame.turn_count` is a denormalized copy of
`state["turn_count"]`. The play `POST` includes the `turn_count` the submitting tab
last rendered; `views._play_turn()` locks the row (`select_for_update`) and compares
the two before rebuilding anything, rejecting a mismatch with a "story has moved on —
refresh to continue" response instead of a silent last-writer-wins overwrite.

Both tables serialize `InkRuntimeState.to_dict()` directly — no custom JSON encoder,
since the state is plain dicts/lists/primitives by construction.

### 6.6 `EngineAPI` ✅ Built

One row per plugin `discover_api_descriptors()` finds on disk — the registry an
administrator uses to globally enable or disable a plugin, independent of whether any
individual story is trusted.

| Field | Type | Notes |
|---|---|---|
| `name` | `SlugField`, unique | Matches a `Plugin.name` |
| `display_name` | `CharField` | |
| `is_enabled` | `BooleanField`, default `False` | Safe-by-default; only `is_enabled` is editable in admin, everything else is scanner-managed |
| `discovered_at` | `DateTimeField`, auto-add | |
| `last_seen_at` | `DateTimeField`, auto | |

`sync_engine_apis()` upserts rows from `discover_api_descriptors()` on every scanner
run; it never deletes a row for a plugin that's temporarily missing from disk, so a
plugin's enabled/disabled decision survives a transient scan gap.

### 6.7 How a story opts into a plugin

A story activates a plugin by naming it in the game's own manifest, under
`REQUIRED_PLUGINS`. Ingestion copies that list onto
`Story.game_required_plugins` (a `JSONField`), and
`Story.opted_in_plugin_names()` returns it de-duplicated with order
preserved. The manifest is the single declaration of what a game needs;
a story never receives a flat merge of every globally-enabled plugin.

An earlier design gave each story a `StorySystemConfig` side-table row
per plugin. That model was removed in migration
`interactive_fiction.0016`; plugin configuration now lives with the
plugin itself — see "Config versus session state" in the `ink_engine`
repository's own bindings guide.

---

## 7. The plugin/discovery system

### 7.1 `engine_api.py` — the plugin contract ✅ Built

The contract is `ink_engine`'s own `Plugin` (a frozen dataclass): `name`,
`display_name`, `bindings` (a dict of EXTERNAL-callable functions), an optional
`validate_config` and `default_config`, `queries`, and — for a plugin that needs
per-session state — a `state_key`, `init_state`, and `bind`. A module is
discoverable by defining a module-level `PLUGIN`, in the generic
`engine_plugins/` directory or inside a trusted game's bundle.

`discover_api_descriptors()` is this application's wrapper around the engine's
`discover_plugins()`. It passes the generic plugin package plus every game
that has a `Story` row with both `is_engine_trusted` and `is_available` set, so a refused
bundle's code does not run. It caches the result with the list of those games, and one
query per call checks that the list is still the same: a change made by a scan or by
another server process takes effect without a restart. None of a game's `.py` files are imported until that trust check passes;
`image_resolver.py` has the same check where a tag is resolved (Section 4). Two sources
declaring the same plugin name raise `ValueError` rather than one silently winning.

### 7.2 `engine_services.py` — resolving one story's real bindings ✅ Built

`bindings_for(story, engine_state=None)` is the single function that branches on
`Story.is_engine_trusted`; every other module treats trust as already resolved.
Untrusted stories get `{}` — every `EXTERNAL` call falls back to the story's own Ink
fallback. The plugin names in a trusted story's own manifest
(`Story.opted_in_plugin_names()`, Section 6.7) determine which plugins actually
contribute bindings — a plugin discovered on disk and globally enabled in
`EngineAPI` still contributes nothing to a story that hasn't opted into it.
For a stateful plugin, `bindings_for()` initializes that plugin's state inside the
caller's own `engine_state` dict on first use (`setdefault`), then asks the plugin to
bind its closures against that specific state — so two different players' sessions
for the same trusted story never share plugin state.

### 7.3 Validating plugin config, without eval

A plugin validates its own config through the `validate_config` callable on its
`Plugin` — a hand-written function, never a JSON-Schema library, and never `eval`
or object construction from the config. There is no central dispatch-by-name
table, since dispatch already happens through `discover_api_descriptors()`.

### 7.4 `engine_plugins/` — the generic base plugins ✅ Built

Per the main design document's Section 1.8, each plugin is a plain, stateless-by-convention
module of dataclasses and functions, with no import of any sibling plugin:

- **`character_occupancy.py`** — evaluates a first-match-wins schedule (flags,
  time-of-day ranges, arbitrary story-defined rules) to determine which opaque
  location-id string a character currently occupies. Stateful: exposes
  `set_location`/`where_is`/`who_is_at` as real `EXTERNAL` bindings once a
  trusted story's session state is bound.

  **Pass the declared map on every write.** `place()` takes a
  `known_locations` argument that defaults to `None`, meaning "do not check" —
  that default exists so a story tracking its map some other way still works.
  The `set_location` binding passes it; a game's own Python scheduler calling
  `place()` directly is a second write path and must pass it too. Omit it and
  an undeclared or misspelled id is stored silently, and the character sitting
  at it is invisible to every later presence query.
- **`location_graph.py`** — a plain reachability graph over opaque location IDs (which
  locations are known, which edges connect them). No concept of a character; no
  `EXTERNAL` bindings of its own — config-schema-only registration.
- **`scheduling.py`** — a minute-based clock (1440 minutes/day) and timed-event
  bookkeeping: `schedule_effect()`/`advance()`/`jump_clock()`, plus day-phase helpers
  (`is_morning`/`is_evening`/etc). Stateless bindings — no per-session state of its
  own.
- **`schedule_rules.py`** — a character's schedule as ordered data: a tuple of
  `ScheduleRule`s evaluated first-match-wins by `resolve_schedule()`, each gated on a
  `Condition` built from a closed vocabulary (flag, time-of-day range, story-registered
  rule or value, another plugin's state, a plugin query, and AND/OR/NOT). No `EXTERNAL`
  bindings of its own — a schedule is data the game declares in Python, not something
  Ink calls. `resolve_schedule`'s `clock` argument is the engine clock in minutes,
  the same unit the scheduling plugin keeps; a game with its own tick converts before
  calling.
- **`skills.py`** — a percentile roll-under skill-check mechanic, normalizing any
  0–max_level scale to 0–100, with its own independent RNG seed (deliberately
  separate from the interpreter's own story-level seeded RNG). Provides the mechanic
  as plain functions; unlike the other three plugins it does not register its own
  `Plugin` — a game wanting skill checks writes its own game-specific
  wrapper (Section 7.5) that does the registering.

### 7.5 A game's own extension module ✅ Built (mechanism); per-game modules are content, not app code

A base plugin supplies the mechanic; a specific game's own module inside its own game
folder is what actually registers the `EXTERNAL` bindings that game's Ink content
calls — wrapping or extending a base plugin's behavior with whatever is specific to
that game (main design document Section 1.8). That module is discovered exactly the same way
as any other trusted game-folder Python file (Section 7.1) — there is no separate mechanism
for "the game's own API" versus "a generic plugin"; the distinction is only which
folder the module lives in and how general its `Plugin` is.

### 7.6 Where each half's code and tests go — the checkable rule

Main design document Section 1.9 states the principle; this is the operational form of it,
restated here because it is the part most often forgotten when adding a capability.

**Every reusable capability is built as a pair:**

| | Engine half | Game half |
|---|---|---|
| Module | `ink_engine`'s `engine_plugins/<name>.py` | `Albums/interactive_fiction/<game>/<name>.py` |
| Knows | opaque `character_id` / `item_id` / `location_id` strings, numbers, generic data structures | that game's real names, numbers, prose, rules |
| Owns | the mechanic | the catalog, the bindings, the `Plugin` |
| **Tests** | **`interactive_fiction/tests/`** | **`Albums/interactive_fiction/<game>/tests/`** |

**Why the test split matters as much as the code split.** A test asserting "the mayor
is at city hall on weekday mornings" is a statement about that specific game's
content, not about the scheduling plugin. Filed in `interactive_fiction/tests/`, it
makes the engine's suite fail whenever a game's *story* changes — exactly the
coupling the plugin architecture exists to prevent. An engine test that needs a story
to exercise uses a fixture, never a real game's content.

**Two greps decide whether a capability is really split:**

```bash
# 1. Is any game's test filed with the engine's? (should be empty)
ls quickbbs/interactive_fiction/tests/ | grep -i "<game>"

# 2. Does the engine half name a game's facts anywhere -- executable code,
#    comments, or docstrings? No exclusions: a game's name has no
#    legitimate reason to appear in engine code at all, not even as a
#    path example -- write path examples with a placeholder like <game>.
python3 - <<'EOF'
import pathlib, re
GAME_NAME = "<game>"  # substitute the game folder's real name
PLUGINS = pathlib.Path('../interactive_fiction/ink_engine/engine_plugins')
for f in sorted(PLUGINS.glob('*.py')):
    src = f.read_text()
    for i, line in enumerate(src.splitlines(), 1):
        if re.search(re.escape(GAME_NAME), line, re.I):
            print(f'{f.name}:{i}: {line.strip()}')
EOF
```

Both should come back empty: no game-named test filed with the engine's, and no
game-name reference anywhere in an engine plugin's source — not in executable code,
not in a comment, not in a docstring's path example. If either check finds
something, either relocate the test to the game's own `tests/` directory, or
replace the game-specific mention with a generic placeholder.

---

## 8. Settings and infrastructure this app uses

All of the following are live in `quickbbs_settings.py` today:

```python
# Interactive Fiction
MAX_SAVE_SLOTS_PER_STORY = 5          # per-user cap on named save slots per story
MAX_SAVE_FILE_UPLOAD_BYTES = 2_000_000     # cap on an imported save-file upload
MAX_STORY_UPLOAD_BYTES = 20_000_000         # cap on an uploaded compiled story
SUPPORTED_INK_VERSIONS = (21,)               # inkVersion values the interpreter accepts
MAX_TRANSCRIPT_TURNS = 200                       # rolling scrollback cap in CurrentGame.state
IF_SCAN_DEFAULT_OWNER = "if_librarian"            # scanner-ingested stories' owner account
IF_LIBRARY_ITEMS_PER_PAGE = 30                     # library pagination
```

`interactive_fiction` is registered in `INSTALLED_APPS`.

**Existing QuickBBS infrastructure this app reuses:**

- `ThumbnailFiles` and `create_thumbnails_from_bytes()` (`thumbnails/engine/engine.py`) —
  for cover thumbnails, made in memory from the bundle's bytes.
- `ThreadSafeLRUCache` (`quickbbs/MonitoredCache.py`) — holds the open bundles.
- `DirectoryIndex.search_for_directory()` / `files_in_dir()` — through
  `images.find_file_by_path()`, for the play page's link back to the story's file in the
  gallery.
- `quickbbs.common.can_upload_story()` — the single shared predicate gating the
  upload form, so loosening it later (a per-user flag, a dedicated permission) is a
  one-line change rather than a hunt through view logic.
- Already installed, no work needed: **allauth** covers login/redirect behind every
  `login_required` gate this app uses; **grappelli** styles the admin registrations
  that already exist; **dbbackup** automatically covers these tables, no separate
  backup wiring required.

---

## 9. What's left

Work remaining:

**Save-compatibility repair.** A saved game can outlive the story it was saved
against. Today a stale path degrades per the interpreter's general
unresolvable-content handling (main design document Section 1.3) rather than being
actively detected and recovered — the intended behavior (fall back to the nearest
still-valid ancestor container, or to the story's start if nothing matches, always
surfaced to the player) is designed but not implemented.

Player conveniences already built (undo, restart, transcript, character creation) and
the core play/save/upload/ingestion loop are complete; the item above is the
remaining known gap, not a longer backlog.

---

## 10. Explicitly out of scope

| Item | Why |
|---|---|
| Server-side `.ink` → `.ink.json` compilation | Avoids a native compiler/runtime dependency on the server — see main design document Section 1.2 |
| Per-story analytics (choice popularity, completion rate) | Not requested |
| Group-based sharing | Considered and declined; `StoryAccess` grants individuals only |
| Multiple rendered sizes for inline story images | Inline images render at one size; only the cover image gets a generated thumbnail variant |
| Story favorites (library star toggle) | Left for later; would be a new model, not a reuse of the gallery's own `Favorite`, which targets only files and directories |
| Transcript file download/export | The in-page scrollback is in scope; exporting it to a file is a later addition |
| Self-service sharing UI (add-user-by-username, grant list/revoke) | Admin-only grants |
| In-app story deletion | No delete route by design — unpublish or remove-from-disk are the lifecycle paths; hard deletion is a Django-admin-only action |
| Open (non-staff) story uploads | Upload is gated to a single `can_upload_story()` check, deliberately kept as one seam so it can be widened later without touching view logic |

---

## 11. Testing checklist

- [x] Interpreter validated against real compiled example stories, compared
      turn-by-turn against real Ink play-mode output
- [x] State serialization round-trips `InkRuntimeState` through
      `to_dict()`/`from_dict()` unchanged, including a LIST-valued variable
- [x] `CurrentGame` auto-updates every turn; saving copies it into a slot; loading a
      slot copies into `CurrentGame` without mutating the slot during subsequent play
- [x] Two browser tabs on the same story: a stale-tab submission is rejected with a
      "story has moved on" response, not silently applied
- [x] Library view under `AnonymousUser` returns public stories only and does not
      raise; play/save routes redirect an anonymous request to login
- [x] A corrupt or modified bundle fails ingestion with `game_ingestion_error` set and
      the story unavailable, and does not stop the scan
- [x] `Story.is_engine_trusted` actually gates real Python dispatch: an untrusted
      story's `EXTERNAL` calls always run the in-story Ink fallback even when a
      matching plugin exists and is globally enabled
- [x] Engine/game split holds (Section 7.6): no `engine_plugins/` module names a specific
      game's facts, and no game-named test file sits in `interactive_fiction/tests/`
      — both checkable with one `grep` each, and clean as of 2026-08-27
- [x] A game's Python, both its plugin modules and its `image_resolver.py`, is imported
      only once its story has been marked trusted
- [ ] Save-compatibility repair: loading a slot against a story that was re-uploaded
      with a removed knot falls back to the nearest valid ancestor and tells the
      player, rather than silently degrading (Section 9, item 1 — not yet built)
- [x] Scanner ingestion: a bundle under `Albums/interactive_fiction/`
      becomes a `Story` owned by `IF_SCAN_DEFAULT_OWNER`; removing its source file
      tombstones the story without cascading away existing saves
- [x] Undo restores the previous turn exactly (state and transcript entry both). A
      second undo with no intervening choice restores the turn before that, down to
      5 turns back (`session_state.MAX_UNDO_TURNS`)
