Screenshots
===========

**Date Created:** 2026-08-11  
**Last Updated:** 2026-12-27  
**Last Reviewed:** 2026-09-20

A tour of QuickBBS's gallery UI, PDF handling, and video playback.

## Filetype color legend

Every gallery cell is tinted by its filetype, so you can tell at a glance what
you're looking at before the thumbnail even loads. The color comes from the
matching `filetypes` row: `color` in light mode and `dark_bg_color` in dark mode.
Each is applied as a CSS custom property per cell — `--item-bg-color` and
`--item-dark-bg-color` in `templates/macros/gallery.jinja`.

These colors are **not hardcoded** — they're just the defaults seeded by
`python manage.py refresh_filetypes` (see `filetypes/management/commands/refresh_filetypes.py`).
Every extension's colors are editable per-row in the Django admin (`filetypes`
app) or by adjusting the seed values and re-running `refresh_filetypes`, so
you can freely reassign or add colors to match your own taste or highlight
categories that matter to you. See [`QuickBBS.md`](QuickBBS.md#filetypes)
for full instructions on editing colors, adding new extensions, and where
the configuration lives.

| Color | Light mode | Dark mode | Applies to |
|---|---|---|---|
| ![#DAEFF5](https://placehold.co/60x20/DAEFF5/DAEFF5.png) | `#DAEFF5` | ![#003D4B](https://placehold.co/60x20/003D4B/003D4B.png) `#003D4B` | Directories |
| ![#FAEBF4](https://placehold.co/60x20/FAEBF4/FAEBF4.png) | `#FAEBF4` | ![#4A253E](https://placehold.co/60x20/4A253E/4A253E.png) `#4A253E` | Images / graphics, text files, markdown |
| ![#FDEDB1](https://placehold.co/60x20/FDEDB1/FDEDB1.png) | `#FDEDB1` | ![#544500](https://placehold.co/60x20/544500/544500.png) `#544500` | PDFs, links, EPUBs, Ink stories (`.ink`, `.inkj`) |
| ![#CCCCCC](https://placehold.co/60x20/CCCCCC/CCCCCC.png) | `#CCCCCC` | ![#2E2E2E](https://placehold.co/60x20/2E2E2E/2E2E2E.png) `#2E2E2E` | Movies, audio |
| ![#B2DECE](https://placehold.co/60x20/B2DECE/B2DECE.png) | `#B2DECE` | ![#004A38](https://placehold.co/60x20/004A38/004A38.png) `#004A38` | Archives |
| ![#FEF7DF](https://placehold.co/60x20/FEF7DF/FEF7DF.png) | `#FEF7DF` | ![#443600](https://placehold.co/60x20/443600/443600.png) `#443600` | HTML files |
| ![#FFFFFF](https://placehold.co/60x20/FFFFFF/E5E5E5.png) | `#FFFFFF` | ![#2E2E2E](https://placehold.co/60x20/2E2E2E/2E2E2E.png) `#2E2E2E` | Unknown/unrecognized files |

You can see this in action in the mixed-content screenshots below — blue
folders, pink images, yellow PDFs, and gray video thumbnails all sitting
side by side in the same directory listing.

## Directory browsing

### Mixed content directory

A directory containing a subfolder, videos, images, and a PDF all at once —
the background color of each cell makes the filetype obvious without reading
the filename or waiting for a thumbnail.

![Mixed directory of content](images/Viewing%20mixed%20directory%20of%20content.png)

Same idea, browsing up a level — folders (blue), a mixed subfolder, an image
gallery, a PDF collection, and a "motivators" folder, all color-coded
consistently:

![Mixed directory of content (parent view)](images/Viewing%20mixed%20directory2%20of%20content.png)

### Image gallery

A directory of images, each cell tinted pink/image-color, with file size and
modified date shown per thumbnail:

![Directory of graphics](images/Viewing%20directory%20of%20graphics.png)

### PDF directory

A directory of PDFs — note the yellow/gold tint shared with links and EPUBs:

![Directory of PDFs](images/Viewing%20directory%20of%20PDFs.png)

## Viewing individual items

### PDF viewer

Thumbnail view of a PDF before opening it:

![Thumbnail of a PDF](images/Viewing%20thumbnail%20of%20PDF.png)
![Thumbnail of a PDF (2)](images/Viewing%20thumbnail%20of%20PDF2.png)

Full-page PDF viewing at 100% zoom, with page navigation:

![PDF viewer at 100%](images/Viewing%20PDF%20%28at%20100%25%29%20in%20PDF%20viewer.png)
![PDF viewer at 100% (2)](images/Viewing%20PDF2%20%28at%20100%25%29%20in%20pdf%20viewer.png)

### Video playback

Thumbnail of a video before playback:

![Movie thumbnail](images/Viewing%20Movie%20thumbnail.png)

Inline video playback, small and large clip sizes:

![Playing a small movie](images/Viewing%20small%20movie%20%28while%20playing%29.png)
![Playing a larger movie](images/Viewing%20a%20larger%20movie%20%28while%20playing%29.png)
