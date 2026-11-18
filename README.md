# byazi

A terminal bookmark manager powered by Yazi.

![Byazi demo: browsing bookmarks, searching tags, and viewing attachments](docs/assets/demo.gif)

Byazi is a standalone app using **stock Yazi**, not a fork. It opens in your
terminal and does not overwrite your normal Yazi configuration.

- Organize bookmarks with folders, tags, descriptions, and numbered attachments.
- Search with fzf or Television; copy, move, and undo changes.
- Keep your library locally and move it between machines. No server, account,
  link fetching, or telemetry.

## Install

You need **Python >=3.11**, **Yazi and its matching `ya` CLI >=26.9.1**,
**`file`**, and either **fzf** or **[Television (`tv`)](https://github.com/alexpasmantier/television)**.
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

Clipboard tools, browser/editor setup, and platform notes are in the
[installation reference](docs/reference.md#system-dependencies).
Launching from normal Yazi is optional: see the [bridge](byazi.yazi/README.md).

## Essential controls

| Keys | Action |
|---|---|
| `a` | Add a bookmark; a trailing `/` creates a folder |
| Enter / `l`, `h` | Open link or enter folder; go to parent folder |
| `s` | Search bookmarks and tags |
| `i`, `el`, `O` | Edit title, link, or description |
| `ta`, `tg` | Create a tag; assign a tag |
| `ga` | Open attachments |
| `u`, `U` | Undo / redo |
| Ctrl+O, Ctrl+S | Import / export |
| `~` / F1, `q` | Keybinding help; quit |

[All controls](docs/reference.md#controls), including selection, clipboard
actions, and attachment management.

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
