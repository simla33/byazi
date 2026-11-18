--- @since 26.9.1
-- Optional bridge: the installed application owns its private Yazi profile.
local M = {}
local options = ya.sync(function(state)
    return state.command or "byazi", state.data_dir
end)

function M:setup(opts)
    self.command = opts and opts.command
    self.data_dir = opts and opts.data_dir
end

function M:entry()
    if os.getenv("BOOKMARKS_SESSION") then
        ya.notify { title = "byazi", content = "Already inside byazi.", level = "warn", timeout = 4 }
        return
    end
    local executable, directory = options()
    local command = Command(executable)
    if directory then command:arg { "--data-dir", directory } end
    local permit = ui.hide()
    local status, err = command:stdin(Command.INHERIT):stdout(Command.INHERIT):stderr(Command.INHERIT):status()
    permit:drop()
    if not status or not status.success then
        ya.notify {
            title = "byazi", level = "error", timeout = 8,
            content = err and (tostring(err) .. " — install the byazi application and put it on PATH.")
                or "byazi exited with an error. Run byazi doctor in your terminal.",
        }
    end
end

return M
