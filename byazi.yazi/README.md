# byazi Yazi bridge

This optional plugin launches the separately installed `byazi` application in
its own isolated Yazi profile. Quitting byazi returns to the caller's folder.
It does not install Python dependencies or the shell command.

Install the application first (`uv tool install /path/to/byazi` from a checkout).
Copy this `byazi.yazi` directory into your normal Yazi `plugins/` directory.
The package-manager identifier is `ya pkg add simla33/byazi:byazi`. While the
repository is private, use an authenticated checkout and copy the directory as
above; anonymous package-manager installation requires a public repository.

Add to your normal `keymap.toml`:

```toml
[[mgr.prepend_keymap]]
on = ["g", "b"]
run = "plugin byazi"
desc = "Open byazi bookmarks"
```

Optional normal Yazi `init.lua`:

```lua
require("byazi"):setup {
    command = "byazi", -- an absolute executable path also works
    data_dir = "/path/to/your/library",
}
```

No setup call is required for the default library. Nothing from this plugin
replaces the parent Yazi's layout, theme, navigation, or keymap.
