# byazi

> **Disclaimer:** Byazi is a mostly vibe-coded, opinionated bookmark manager built
> on stock Yazi, using its UI and controls. It was created primarily for my personal use.

<img src="docs/assets/byazi.png" alt="A bookworm duck reading a book" width="180">

Licensed under the [MIT License](LICENSE).

![Byazi demo: navigating folders, searching with one-letter tags, and adding bookmarks](docs/assets/demo.gif)

Byazi is a standalone app using **stock Yazi**, not a fork. It opens in your
terminal and does not overwrite your normal Yazi configuration.

- Organize bookmarks with folders, tags, descriptions, and numbered attachments.
- Search bookmarks live by tags; browse attachments with your normal Yazi setup.
- Jump to frequently used bookmarks and folders with `z`, using history isolated from system zoxide.
- Keep your library locally and move it between machines. No server, account,
  background page fetching, or telemetry.

## Install

You need **Python >=3.11**, **Yazi and its matching `ya` CLI >=26.9.1**,
and **`file`**.
Install these with your platform's package manager.

This repository is private: clone it using a GitHub account with access.
Install from that checkout with **uv** or **pipx**, not from PyPI:

```sh
git clone https://github.com/simla33/byazi.git
cd byazi
uv tool install .
# Or, with Python >=3.11 available:
# pipx install .

byazi doctor
byazi
```

If `byazi` is not on PATH, run `uv tool update-shell` or `pipx ensurepath`,
then open a new terminal.

**Optional URL capture (`gi`):** install the `capture` extra for page-title and
metadata parsing:

```sh
uv tool install --force '.[capture]'
# Or: pipx install --force '.[capture]'
```

This adds Beautiful Soup (`beautifulsoup4`); image resizing uses the already
installed Pillow. No Chromium, Playwright, or cloud service is needed. The base
installation still supports title-only bookmarks, attachments, and search.

Clipboard tools, browser/editor setup, and platform notes are in the
[installation reference](docs/reference.md#system-dependencies).
Launching from normal Yazi is optional: see the [bridge](byazi.yazi/README.md).

## Essential controls

| Keys | Action |
|---|---|
| `hjkl` or arrows | Navigation |
| `a` | Add a bookmark; a trailing `/` creates a folder |
| `gi` | Insert from a link: automatic title, thumbnail, and description |
| `d` | Delete a bookmark |
| `s` | Search bookmarks; start with a tag shortcut to filter by tags |
| `z` | Fuzzy-jump among used bookmarks and folders, ranked by frequency and recency |
| Tab (in search) | Show/hide `/parent-name` labels without moving selection |
| `ta` | Create a new tag |
| `tg` | Assign a manual tag |
| `tr`, `tR` | Remove one / all manual tags; inherited tags remain; undo with `u` |
| `gt` (folder only) | Toggle direct tag inheritance |
| `gT` (folder only) | Toggle nested tag inheritance |
| `ed`, `et`, `el` | Edit description / title / link |
| `yy`, `ya`, `yd`, `yt`, `yl` | Copy bookmark / attachment / description / title / link |
| `pp`, `pa`, `pd`, `pt`, `pl` | Paste bookmark / attachment / description / title / link |
| `oa` | Open an attachment |
| `gd`, `gdA` | Remove one attachment / all listed attachments; undo with `u` |
| `ga` | Open attachments view |

`oa` opens and `ya` copies a single attachment immediately. With multiple
attachments, type its displayed number, for example `oa2` or `ya2`. Numbers run
consecutively: images first, then files. Editor lock files are hidden.

Tag shortcuts accept lowercase letters and digits, including `ai`, `sd`, or `web`.
Use `ta` to create a tag or `te` to edit its color, name, and shortcut.
In tag menus, type the whole shortcut; when it also starts a longer shortcut
(`a` and `ai`, for example), press Enter to choose the shorter one.
Search and creation consume whole tag tokens, so `ai ` selects that tag while
`artist` remains ordinary text.

Select a folder, assign its default tags with `tg`, then use `gt` for direct
inheritance or `gT` for nested inheritance. Press the same shortcut again to
disable that mode; the other shortcut switches modes directly. Direct mode gives
tags to immediate children; nested mode reaches every descendant.
Manager folder rows join the green `+` or purple `++` marker and tags directly to the
direct-entry count, which keeps its original theme foreground color.
Search views (`s`, `S`, `z`) omit folder counts and inheritance markers. Selected
icons keep normal selection colors. Paths are relative to the library (`/` at
its root), without a `byazi /`
prefix. Compact colored inherited tags follow their supplying folder, without
`+`/`++` or extra padding. They follow hovered bookmarks and folders, or the current
folder when empty; entry counts never appear in the path.

Inheritance is dynamic: enabled folders supply tags to existing and new entries
without copying them into each bookmark. Source tag/mode changes and moves update
path badges and tag search immediately. `tr`/`tR` remove manual assignments only;
inherited tags remain while the entry is inside the supplying folder's scope.
Use `tg` to keep an inherited tag as an explicit manual assignment too.
Existing stored assignments are preserved as manual tags. The right preview marks
ancestor-supplied tags as `(inherited)`; header/list placement is configurable below.

[All controls](docs/reference.md#controls), including the open menu, undo/redo,
import/export, selection, and attachment management.

Attachment mode inherits your normal Yazi setup, including `init.lua`, while
keeping navigation inside that bookmark's attachments. The parent pane is hidden;
the header names the bookmark, not its filesystem path. Quit Yazi (normally `q`)
to return; Byazi `u`/`U` then undo/redo the session's attachment edits.

URL capture settings in `config.toml`:

```toml
[capture]
description = true
thumbnail = true
```

Each can be disabled independently. Thumbnails use the site's Open Graph/Twitter
preview image, not a screenshot; pages without one are saved without an image.
Only explicit `gi` capture makes metadata/image requests.

## Appearance and keymaps

Put optional `theme.toml` and `keymap.toml` beside Byazi's `config.toml`
(normally `~/.config/byazi/` on Linux). They override the private **bookmark**
profile, not your normal Yazi files. Attachment view keeps your native Yazi setup.
See [precedence and examples](docs/reference.md#byazi-only-theme-and-keymap).

To choose where inherited tag badges appear:

```toml
# config.toml
[tags]
inherited = "both" # "path", "list", or "both" (default)
```

`path` shows them beside the top breadcrumb for the hovered bookmark; `list`
shows them beside entries in the manager and searches. Non-inherited tags and
the complete right-hand preview remain visible. Restart Byazi after changing it.

## Your library and backups

Use the default local library or choose a portable directory:

```sh
byazi --data-dir /path/to/library
```

Keep it separate from the installed app. **Back up the whole library while
byazi is closed** to preserve bookmarks, attachments, and undo history.
Do not edit or sync a live library with another writer.

Browser HTML import/export carries bookmarks, **not attachment bytes**.
For lossless transfer of the current library, use ZIP with attachments;
ZIP does **not** preserve undo history.
See [transfer commands and backup details](docs/reference.md#import-export-and-backups).

## More

- [Configuration and appearance](docs/reference.md#configuration-and-appearance)
- [Portability limits](docs/reference.md#storage-scaling-and-portability-limits)
- [Development](docs/reference.md#development) · [Updating bundled ucp](docs/reference.md#updating-bundled-ucp)
- [MIT license](LICENSE) · [Credits](docs/reference.md#license-and-credits)
