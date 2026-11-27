# byazi reference

[Back to the homepage](../README.md). Setup, configuration, controls, and maintenance details.

Bookmarks, tags, descriptions, and numbered attachments in a dedicated Yazi
interface. **Stock Yazi is a dependency, not a fork.** The `byazi` command opens
the app in your current terminal; quitting leaves normal Yazi configuration
unchanged. There is no server, account, background page fetching, or telemetry.

## Install

Install **Yazi and its matching `ya` CLI >=26.9.1** and `file` using your
platform's package manager. Python >=3.11 is required. Use an authenticated
checkout of this private repository, then install it with one of:

```sh
uv tool install /path/to/byazi
# or, using an existing Python >=3.11:
pipx install /path/to/byazi
```

These install the `byazi` command and its Python dependencies in an isolated
environment. With uv, run `uv tool update-shell` if its executable directory is
not already on PATH; with pipx, use `pipx ensurepath`. Open a new terminal after
changing PATH. No manual virtualenv activation or dotfiles checkout is needed.

```sh
byazi doctor
byazi
```

For an existing portable library:

```sh
byazi --data-dir /path/to/library
```

Installation does not move libraries, modify your normal Yazi configuration,
install a terminal, or change desktop shortcuts.
Source: [`simla33/byazi`](https://github.com/simla33/byazi).
The package is not published to PyPI; install from a checkout or a built wheel
with uv/pipx.

### Optional URL capture dependency

`gi` requires the optional **capture** extra; the base app does not require its
HTML parser, **Beautiful Soup (`beautifulsoup4>=4.12`)**:

```sh
uv tool install --force '/path/to/byazi[capture]'
# Or: pipx install --force '/path/to/byazi[capture]'
```

Pillow is already installed for images and resizes the captured thumbnail.
No headless browser, Chromium, Playwright, API key, or hosted service is required.
Without the extra, title-only creation, local search, attachments, and transfers
still work; `gi` reports how to install the missing extra.

### System dependencies

| Platform | Clipboard integration | Browser / editor |
|---|---|---|
| Linux Wayland | `wl-clipboard` | Desktop browser opener; `$VISUAL` / `$EDITOR` |
| Linux X11 | `xclip` | Desktop browser opener; `$VISUAL` / `$EDITOR` |
| macOS | Built-in `osascript` / `pbpaste` | System browser; `$VISUAL` / `$EDITOR` |
| Windows | Windows PowerShell | System browser; `$VISUAL` / `$EDITOR` |

Yazi's Windows setup also needs `file.exe`, usually from Git for Windows; follow
[Yazi's installation guide](https://yazi-rs.github.io/docs/installation/).
Attachment filesystem operations use the installed Python runtime on Unix and
native Windows APIs; no external Unix coreutils are required by byazi.
Image previews require a terminal/image protocol supported by Yazi. A Nerd Font
is recommended for icons. No Kitty, Hyprland, zsh, or Bash launcher is required.
Set `$VISUAL` or `$EDITOR` to an installed editor; `$VISUAL` takes precedence.
When neither is set, the default is `nvim` on Unix and `notepad.exe` on Windows.
`od`, `ed`, and `ged` open the editor even for an empty description.
Linux link opening requires `xdg-open`.

Native macOS/Windows UI and clipboard execution cannot be verified on the Linux
development host. Cross-platform implementations and a three-OS CI matrix are
included; do not confuse simulated OS-boundary tests with native execution.

## Configuration and appearance

`byazi --help` lists all options. Optional `config.toml` lives in byazi's platform
user-config directory (Linux: `$XDG_CONFIG_HOME/byazi` or `~/.config/byazi`).
An explicit `--config /path/to/config.toml` also works.

```toml
[library]
path = "/path/to/portable-library"

[yazi]
inherit = true
# config_dir = "/path/to/normal/yazi/config"

[tags]
preview = "with_bg"
list = "with_bg"
search = "no_bg"

[capture]
description = true
thumbnail = true
```

Paths in this TOML may be relative to the TOML file's directory. Library selection
is `--data-dir`, then `BYAZI_DATA_DIR`, then `[library].path`, then the platform
user-data directory:

- Linux: `$XDG_DATA_HOME/byazi` or `~/.local/share/byazi`.
- macOS: `~/Library/Application Support/byazi`.
- Windows: `%LOCALAPPDATA%\byazi`.

Normal Yazi's configuration is located through `--yazi-config`, `[yazi].config_dir`,
`YAZI_CONFIG_HOME`, or Yazi's standard platform path.

Bookmark view copies selected appearance, sorting, scrolling, preview, task, and
dialog preferences into a private profile. Normal Yazi's keymap, `init.lua`, and
plugins do not run against bookmark projection files. Byazi supplies its own
storage-aware controls and previewers; its bookmark keymap can be customized
explicitly with the local file below. Fonts remain your terminal's setting.

### Byazi-only theme and keymap

Put optional **`theme.toml`** and **`keymap.toml`** beside Byazi's `config.toml`,
normally `~/.config/byazi/` on Linux. With `--config /somewhere/config.toml`, the
files are read from `/somewhere/` instead. This is the resolved configuration
file's directory, not the Git checkout, library directory, or normal Yazi folder.
Restart Byazi after changing them.

**Theme precedence:** stock defaults → inherited Yazi theme → Byazi-local
`theme.toml`. Local fields override matching inherited fields; missing fields
stay inherited, and arrays are replaced. Referenced flavors are loaded from
Byazi's `flavors/<name>.yazi` first, then the selected normal Yazi configuration.
For example:

```toml
# ~/.config/byazi/theme.toml
[mgr]
border_style = { fg = "cyan" }
```

**Keymap precedence:** Byazi's bookmark bindings form the base, not normal Yazi's
file-manager bindings. Use native Yazi scopes and `prepend_keymap`, `keymap`, and
`append_keymap`. Prepended rules win matching shortcuts; an explicit `keymap`
replaces that scope's base rules; appended rules fill remaining shortcuts.
For example, add a prefix-aware `b` shortcut for title-only creation:

```toml
# ~/.config/byazi/keymap.toml
[[mgr.prepend_keymap]]
on = "b"
run = "plugin bookmark-menu 'b plugin bookmarks new'"
desc = "Add a bookmark"
```

These are trusted overrides and can replace Byazi's controls. Use bookmark-aware
actions for bookmark data: native file rename/delete commands operate on
disposable projection files, not the canonical bookmark library.

The files are merged into a temporary **bookmark-view** profile. Neither your
normal Yazi files nor the Byazi-local source files are overwritten.
`--no-inherit` / `[yazi].inherit = false` disables normal Yazi inheritance but
still loads these explicit Byazi-local overrides.

### Attachment configuration

`ga` runs a separate Yazi session in the real attachment directory. It copies
your normal configuration into a temporary profile and runs the original
`init.lua`, preserving keymap scopes, opener rules, tabs, themes, and plugins.
The original configuration is not modified. Byazi-local theme/keymap overrides
above do not replace this native attachment setup. `--yazi-config` or
`[yazi].config_dir` selects its normal configuration source; it does not change
the Byazi-local override directory.

Attachment mode hides the parent pane and labels the header
**`<bookmark>'s attachments`**. Nested directories add only their relative path.
Parent navigation stops at the attachment root. Plugin jumps, interactive cd,
history, and new tabs cannot leave that bookmark's attachment view; outside jumps
return to the last in-scope folder.

Quit the native session using its configured quit command (normally `q`) to
return to the same bookmark view. Native `q`, `u`, `r`, `z`, and other file controls
remain inherited; only navigation is bounded. Attachment changes form one undo
transaction on return; `u`/`U` in **bookmark view** undo/redo it. Finish editing
before quitting the attachment session.

This is a browsing boundary, not an OS sandbox: trusted shell commands and
openers retain normal filesystem access. Changes outside the attachment
directory are not covered by Byazi undo.

`--no-inherit` or `[yazi].inherit = false` uses stock Yazi keys and openers with
the same attachment boundary/header, plus the self-contained bookmark profile.
Normal Yazi state/cache locations are restored; Byazi's process identity and
private bookmark environment are not passed to the child.

Descriptions show at most ten wrapped lines, with an ellipsis when truncated,
leaving room for attachments. The saved text is unchanged; `od` opens the full
description in your editor.

### Tag appearance

Each `[tags]` setting independently accepts `with_bg` (filled shortcut backgrounds)
or `no_bg` (only the shortcut letters are colored). Tag names remain normal
text. The configuration example above shows the defaults.

Tags are ordered alphabetically by name, ignoring case, in bookmark lists,
previews, tag menus, and bookmark search. Renaming a tag updates its position.
Tag-choice tooltips (`tg`, `td`, `te`, and multi-tag `tr`) show each shortcut in
its actual tag color beside the tag name, rather than displaying a hex code.

List shortcuts keep two-cell-wide backgrounds centered around their letters.
Unicode half-block edges split the shared separator cell between neighboring
colors, so fills touch without gaps. The strip has a half-cell margin at each
outer edge, including the right edge. Both styles and hover states keep the
same letter positions. Hover fills the backgrounds; `with_bg` also fills
non-hovered rows. Vertical glyph spacing comes from the terminal font.
Preview and search styles are unaffected.

`search` controls tag badges in the native bookmark picker, including suggested
tags and badges before result titles. Recognized query shortcuts use their tag
colors in the input itself. Restart byazi after changing these settings.

### Title-only creation and URL capture

`a` asks only for the title. Existing tag prefixes and trailing `/` folder
creation still work; there is no second link prompt. Add a link later with `el`.

`gi` asks only for an HTTP(S) URL, prefilled from the clipboard when it contains
one. It fetches the page title and creates the bookmark in the current folder.
`[capture].description` saves the page's metadata description when available;
`[capture].thumbnail` downloads its Open Graph/Twitter preview image and attaches
a resized PNG. Both default to `true`, and each can be disabled independently.

Capture requests the page and, if enabled, its preview image (possibly from
another host). It does not use browser cookies, execute page JavaScript, or take
screenshots. Pages without a usable preview image are saved without one, with a
warning. A failed page/title fetch creates no bookmark. Successful metadata and
attachment creation undo/redo together as one operation.

Only `gi` performs capture requests. Title-only creation, bookmark search,
ordinary import/export, and application startup do not fetch saved pages.

### Bookmark and attachment search

`s` opens the native live bookmark picker. Type leading tag shortcuts such as
`l` or `p s` to filter immediately; there is no separate tag-category confirmation.
Multiple shortcuts require every tag. Suggested tags come only from the current
matching entries, so unrelated and already-applied tags disappear.

Tags remain first and alphabetical. Entries beneath them are ordered by the
latest explicit open, with never-opened entries alphabetical afterward. Search
selection, link opening, folder entry, opening the description editor, and a
successful attachment session count as opens; hovering does not. Direct/tag
matches keep recent-first order; fuzzy-match score remains primary.

Recent activity is stored locally, separately from bookmark metadata and undo
history. It survives restart and undo/redo, and is not included in HTML/ZIP
interchange or copied to duplicates. Tracking starts with this version; browser
visit history is not imported.

Result rows start with their colored tag shortcuts, followed by the title.
Parent-folder paths are omitted. Text after the tag shortcuts searches titles,
links, and descriptions; direct matches take precedence over fuzzy matches.
Ordinary words such as `linux` remain text rather than committing their first
letter as a tag.

Recognized input shortcuts are colored. Space commits a shortcut as a token;
Backspace on an empty text field removes the last token. Up/Down or Tab/Shift+Tab
changes the selection. Enter opens the selected result; the first matching
bookmark is selected automatically. Choosing a suggested tag adds it to the
query. Escape cancels without changing the library.

`S` extends the same picker with attachment names, including paths inside attached
folders. Full descriptions remain searchable even when the preview is truncated.
Attachment contents are not read.

Inside `ga`, use the search/navigation commands configured in normal Yazi.
Byazi has no separate attachment finder selection and does not require fzf or
Television. Your normal plugins may have their own dependencies.

## Controls

| Keys | Action |
|---|---|
| `a` | Add by title only; tag keys + spaces; trailing `/` creates a folder, including nested paths |
| `gi` | Capture a URL's title, optional metadata description, and preview-image attachment |
| `r` | Rename with an empty title; selected entries use bulk rename |
| `i`, `et`, `get` | Edit the current title without clearing it |
| `el`, `gel` | Edit link |
| `ed`, `ged`, `od` | Edit description |
| `O`, Enter, `l` | Open bookmark link or enter a folder; blank link warns |
| `o`, then `a` / `d` / `l` | Open attachments / description / link; folders open directly |
| `h`, Left | Parent folder; `H` / `L` traverse folder history |
| `s` | Tag-first finder: `p w words` requires both tags |
| `S` | Search full descriptions and attachment names/nested paths; tag filters still apply |
| `f`, `/` | Title filter / native find |
| `,` | Sort menu |
| Space, `v`, `V` | Selection / visual selection / deselection |
| `yy` / `gyy`, `x`, `pp` / `gpp` | Copy, cut, paste entries, recursively including attachments |
| `d` | Confirmed deletion |
| `u`, `U`, Ctrl+R | Undo / redo; history persists across restarts |
| `yc`, `gyc` | Copy the absolute on-disk projection path |
| `yl`, `yd`, `yt` (also `gyl`, `gyd`, `gyt`) | Copy link, description, title |
| `ya`, `gya` | Copy the sole attachment immediately; with multiple attachments, show numbered filename hints at the bottom |
| `ya<number>`, `gya<number>` | Copy the attachment with that displayed number when there are multiple attachments |
| `yA`, `gyA` | Copy all attachments of the current bookmark to the system clipboard |
| `pa`, `pd`, `pt`, `pl` (also `gpa`, `gpd`, `gpt`, `gpl`) | Paste attachments directly / replace description / title / link |
| `pD`, `gpD` | Append clipboard text to the description on a new line |
| `gd` then `a/d/t/l` | Confirm clearing a field |
| `ga` | Browse attachments with inherited Yazi controls, bounded to this bookmark |
| `Y`, `gY` | Duplicate selected entries immediately |
| `ta`, `td`, `te`, `tg`, `tr` | Add/delete/edit tag, assign/remove tag |
| Ctrl+O, `gI` | Import browser HTML or lossless ZIP |
| Ctrl+S, `gE` | Export HTML or ZIP |
| `J`, `K` | Scroll preview |
| `q` | Quit Byazi from bookmark view |
| `~`, F1 | Keybinding help |

In bookmark view, `y`, `p`, and `e` are root menus, identical to `gy`, `gp`, and `ge`.
Copy commands use `y`, not `c`; `yy` copies entries and `pp` pastes them.
Pressing `p` alone only opens the menu; Escape cancels without pasting.
The `g` menu does not repeat root add/rename/delete/undo/redo/sort/quit commands.

With a single attachment, `ya` or `gya` copies it immediately, regardless of its
stable number. With multiple attachments, `ya` opens a bottom picker with each
attachment's stable number and filename. Type the number to copy immediately:
`ya1` copies attachment 1 without an input prompt. Multi-digit numbers work too
(`ya10`). If a number is also the prefix of
another attachment number (1 and 10), press Enter to copy the shorter number
(`ya1` then Enter), or keep typing. Backspace edits the number; Escape cancels
without changing the clipboard. `gya` opens the same picker.
Attachment copies export directly to the clipboard, without opening attachment
mode or changing the current folder, selection, or undo history.

Attachment mode preserves your own copy/paste, rename, restore, opener, search,
and tab bindings. Navigation is bounded to this bookmark's attachments.
With `--no-inherit`, file controls use stock Yazi keys, not bookmark menus.

`pa`/`gpa` do not open or navigate into attachments. Filename and conflict prompts
still appear when needed; `ga` explicitly opens the folder. Each direct paste is
an undo transaction, as is an attachment-editing session. Attachment numbers
remain stable across renames. Clipboard field replacement and appending are
undoable. `pD`/`gpD` reuse an existing final newline, add none before an empty
description, and leave the description unchanged when clipboard text is empty.
`gyA` includes hidden files and attached folders, without opening attachment
mode or asking for numbers. An empty bookmark leaves the clipboard unchanged.

When adding an entry, existing tag shortcuts followed by spaces become colored
tokens in the name input: `p w Guide` creates **Guide** with both tags.
Repeated shortcuts apply a tag only once; tokens display alphabetically by tag
name. Backspace with an empty title removes the last tag entered.
Unknown shortcuts, letters without a following space, and letters after the
title has started remain literal title text. `p Projects/Reference/` tags the
new **Reference** folder, not its parents. Creation and its tags undo together;
cancelling the title prompt saves nothing. Renaming and creating
ordinary attachment files retain their normal behavior.

Projection files are disposable UI material, **not the canonical library**.
Paths copied by `yc`/`gyc` are absolute and readable during the session, but change
on rename/move and disappear on quit. Do not use them as backups or permanent links.

## Import, export, and backups

```sh
byazi --import browser-bookmarks.html
byazi --export bookmarks.html
byazi --export bookmarks.zip --with-attachments
```

`--data-dir` works with every transfer. Existing exports are not overwritten
unless `--force` is given. Transfers do not require an interactive terminal or
Yazi. HTML is the standard Netscape bookmark format understood by browsers;
it cannot carry attachment bytes. ZIP is byazi's lossless interchange format,
including canonical metadata, folder hierarchy, tags, stable attachment numbers,
and file bytes. Import is undoable and never fetches bookmark links.

### Import compatibility

Use **Export Bookmarks as HTML** in Chrome, Edge, Brave, Opera, Vivaldi, or
Firefox. Byazi reads the shared Netscape bookmark format, including nested
folders, descriptions, and tags when the export contains them. Bookmark services
such as [Raindrop](https://help.raindrop.io/export) also offer this HTML format;
choose it rather than CSV or TXT.

This does **not** mean every browser backup is supported. Firefox JSON/JSONLZ4
backups, native browser JSON/plist databases, CSV/TXT lists, and third-party ZIP
backups are not Byazi imports. Only Byazi's own ZIP interchange schema is accepted.
For Safari's [full browsing-data ZIP](https://support.apple.com/guide/safari/export-browsing-data-ibrwebf10132/mac),
extract its bookmarks HTML and import that file instead of the ZIP itself.

Only HTTP(S) bookmarks are imported. Other URL schemes are skipped with a report,
not converted to web links. HTML import requires the Netscape doctype and is
bounded to 32 MiB, 20,000 entries, 100 folder levels, and 1 MiB per token or text
field. Inputs exceeding these bounds are rejected before publication.

The library has 36 global tag-shortcut slots. Imports requiring more free slots
fail atomically; tags are not silently discarded. Favicons, toolbar/speed-dial
semantics, and service-specific highlights or uploaded files are not preserved
by HTML import.

### Backups

Back up the **entire library directory while byazi is closed** to preserve undo
history as well as bookmarks and attachments. ZIP export is for transferring the
current library, not restoring historical undo states. Keep the library separate
from the installed package: updating or uninstalling the program must not delete
data. Do not edit or synchronize a live library with a second writer/file-sync
client; close byazi first or exchange archives.

Existing dotfiles byazi libraries use the same canonical `library.json` contract.
Test upgrades on a copied library and keep a backup; never point two program
versions at the same live library.

## Storage scaling and portability limits

Canonical metadata remains portable JSON; installation does not force a database
migration. Undo snapshots share immutable attachment bytes through a SHA-256
object pool. Live editable attachments are always independent copies, never
hardlinks into history. Metadata-only transactions leave live attachment bytes
in place. Filesystems without hardlink support fall back to independent copies.
Legacy snapshots remain readable. There is no automatic history pruning.

A synthetic 32 MiB attachment with three metadata edits produced:

| Attachment data | Original | Standalone |
|---|---:|---:|
| Bytes copied during metadata edits | 288 MiB | 0 MiB |
| Distinct historical payload retained | 224 MiB | 32 MiB |

This is a disk/write reduction, **not a latency claim**: integrity hashing made
the warm-cache sample slower. Metadata and search still process the whole JSON
collection; this is not a claim of constant-time operations or an indexed SQLite
backend.

Lossless ZIP exchange rejects filenames that cannot safely round-trip across
supported platforms, including Windows device names, invalid/trailing characters,
and case/Unicode-normalization collisions. It reports an error rather than
silently renaming or losing payload. Symlinks, Windows reparse points, special
files, archive traversal, and malformed metadata are rejected.

Atomic replacement uses native filesystem primitives. Crash/power-loss
durability depends on the OS/filesystem; portable code cannot promise POSIX
directory-fsync semantics on Windows or transactional file-sync/network drives.
Keep closed-library backups independently of undo history.

## Launch from normal Yazi (optional)

The `byazi.yazi/` subdirectory is a small launch bridge, not another implementation.
Copy it into your normal Yazi plugins directory and add:

```toml
[[mgr.prepend_keymap]]
on = ["g", "b"]
run = "plugin byazi"
desc = "Open byazi bookmarks"
```

See [the bridge README](../byazi.yazi/README.md) for options and package-manager
access. `ya pkg` manages the bridge; uv/pipx installs the actual application and
`byazi` executable. Running `byazi` directly needs no bridge.

## Updating bundled ucp

ucp is pinned to a full upstream commit from
[`simla33/ucp.yazi`](https://github.com/simla33/ucp.yazi). The pin, source hashes,
and reversible byazi portability changes live in `vendor/ucp/upstream.json`.
There is no network fetch or plugin replacement when byazi starts.
The local adaptations provide explicit clipboard-paste destinations and copy
file lists. `pa`, `ya`, and `yA` preserve the current view without using native
yanks to transfer attachment paths.

The **Review ucp upstream update** GitHub workflow runs weekly and can be started
manually. It proposes a review PR only
after preserving the adaptations, running Python tests, and parsing the Lua
without executing downloaded plugin code. Enable Actions and **Allow GitHub
Actions to create and approve pull requests** in repository settings.
The workflow does not auto-merge. PRs created with `GITHUB_TOKEN` do not normally
trigger another workflow; run the three-platform CI manually before release.
Installed copies receive the reviewed plugin through a normal byazi upgrade.

Maintainer commands from a checkout (Python 3.11+, no Git executable needed):

```sh
python scripts/update_ucp.py --check                  # offline integrity check
python scripts/update_ucp.py --check --latest         # check upstream, no changes
python scripts/update_ucp.py --update --latest        # prepare changes for review
# Use --revision FULL_40_CHARACTER_SHA instead of --latest to select a commit.
```

Check exits are `0` for unchanged, `2` for a compatible update, and `1` for a
blocked update. Rollbacks, diverged history, overlapping changes, changed file
sets/licenses, or unrecorded local edits stop without replacing the snapshot.
Ordinary publication failures roll back; hard termination/power loss is not a
portable multi-file transaction. Inspect retained `.ucp-update-*` recovery data
and `.ucp-update.lock` before retrying after an interrupted update.
Conflicts require a maintainer to resolve and regenerate the reviewed adaptation
metadata; do not bypass checks by deleting patches or pinning arbitrary hashes.

## Development

```sh
uv venv
uv pip install --python .venv/bin/python -e ".[capture]" build
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m build
```

On Windows, use `.venv\Scripts\python.exe` in place of `.venv/bin/python`.
The CI workflow installs the capture extra, tests Python 3.11/3.13 on Linux,
macOS, and Windows, and builds the wheel and sdist. This exercises metadata/image
capture as well as the missing-extra error path. External-terminal/clipboard
behavior additionally needs native platform smoke testing; CI unit results alone
are not proof of it.

For native preview, tag-order, and editor regressions, run inside Kitty with
remote control enabled and a terminal at least 100 columns by 40 rows.
The editor regression uses Neovim with a clean configuration when installed:

```sh
BYAZI_UI_TESTS=1 .venv/bin/python -m unittest discover -s tests -p 'test_preview_ui.py' -v
```

These opt-in tests use temporary libraries and separate tabs, never your bookmarks.

For isolated Linux clipboard and native attachment inheritance regressions,
install Xvfb, Kitty, xclip, and Pillow, then run:

```sh
BYAZI_CLIPBOARD_TESTS=1 .venv/bin/python -m unittest discover -s tests -p 'test_clipboard_ui.py' -v
BYAZI_CLIPBOARD_TESTS=1 .venv/bin/python -m unittest discover -s tests -p 'test_attachment_ui.py' -v
BYAZI_CLIPBOARD_TESTS=1 .venv/bin/python -m unittest discover -s tests -p 'test_open_ui.py' -v
BYAZI_CLIPBOARD_TESTS=1 .venv/bin/python -m unittest discover -s tests -p 'test_tags_ui.py' -v
BYAZI_CLIPBOARD_TESTS=1 .venv/bin/python -m unittest discover -s tests -p 'test_capture_ui.py' -v
```

These tests use an authenticated private X display and temporary library; they
never read or replace the desktop clipboard.
Install the optional `capture` extra in the development environment to exercise
URL metadata/image cases; those cases skip when its parser is absent.

Code is in `src/byazi/`; packaged Yazi resources are under `resources/`. Python
helpers use the application's own interpreter, not a guessed `python3` on PATH.
Bookmark and attachment profiles are temporary copies; attachment setup executes
the original normal `init.lua`. App data and cache are outside installed code.

## License and credits

Byazi is [MIT-licensed](../LICENSE). Yazi is an independently installed dependency and keeps
its own license. The vendored ucp plugin retains its MIT license and attribution
in `src/byazi/resources/plugins/ucp.yazi/`. Its reviewed upstream pin and byazi
portability adaptations are tracked separately; contributor credits and
integration notes remain in that plugin's README. No private bookmarks, attachments, secrets, generated
colors, terminal config, or source dotfiles directory are included.

Browser HTML interoperability and import accounting follow the design of
[`bopeng95/bm`](https://github.com/bopeng95/bm), implemented here in Python with
byazi's additional metadata and attachment archive format.
