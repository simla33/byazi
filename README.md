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
| `a` | Add by title only; tag keys + spaces; trailing `/` creates a folder |
| `gi` | Add from URL; fetch title and optionally description / preview-image attachment |
| Enter / `l`, `h` | Open link or enter folder; go to parent folder |
| `o`, then `a` / `d` / `l` | Open attachments / description / link |
| `O` | Open the bookmark link directly |
| `s` | Search tags, then recently opened entries |
| `S` | Search full descriptions and attachment names, with tag filters |
| `i`, `el`, `ed` | Edit title, link, or description |
| `ta`, `tg` | Create a tag; assign a tag |
| `ga` | Browse this bookmark's attachments with your Yazi hotkeys, plugins, and openers |
| `y`, `yy`, `Y` | Copy menu; copy entries; duplicate entries |
| `p`, `pp` | Paste menu; paste copied/cut entries |
| `pa`, `pD` | Paste attachments directly; append to description |
| `u`, `U` | Undo / redo |
| Ctrl+O, Ctrl+S | Import / export |
| `~` / F1, `q` | Keybinding help; quit |

[All controls](docs/reference.md#controls), including selection, clipboard
actions, and attachment management.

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
