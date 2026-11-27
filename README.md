# byazi

A terminal bookmark manager powered by Yazi.

![Byazi demo: browsing bookmarks, searching tags, and viewing attachments](docs/assets/demo.gif)

Byazi is a standalone app using **stock Yazi**, not a fork. It opens in your
terminal and does not overwrite your normal Yazi configuration.

- Organize bookmarks with folders, tags, descriptions, and numbered attachments.
- Search bookmarks live by tags; browse attachments with your normal Yazi setup.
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
| `s` | Search bookmarks; start with a tag letter to filter by tags |
| `ta` | Create a new tag |
| `tg` | Assign a tag |
| `ed`, `et`, `el` | Edit description / title / link |
| `yy`, `ya`, `yd`, `yt`, `yl` | Copy bookmark / attachment / description / title / link |
| `pp`, `pa`, `pd`, `pt`, `pl` | Paste bookmark / attachment / description / title / link |
| `ga` | Open attachments view |

`ya` copies a single attachment immediately. With multiple attachments, type its
displayed number, for example `ya2`.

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
