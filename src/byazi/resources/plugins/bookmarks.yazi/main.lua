--- @since 26.9.1
local M = {}
local visuals = require("bookmark-ui")
local menus = require("bookmark-menu")

local context = ya.sync(function(state)
    local tab, ids = cx.active, {}
    local by_path = state.by_path or {}
    for _, file in pairs(tab.selected) do
        local bookmark = by_path[tostring(file.url)]
        if bookmark then ids[#ids + 1] = bookmark.id end
    end
    local hovered = tab.current.hovered
    local bookmark = hovered and by_path[tostring(hovered.url)] or nil
    if #ids == 0 and bookmark then ids[1] = bookmark.id end
    local folder = by_path[tostring(tab.current.cwd)]
    return {
        ids = ids, hovered = bookmark, modal = state.modal,
        tags = state.tags or {}, bookmarks = state.bookmarks or {},
        clipboard = state.clipboard, cwd = tostring(tab.current.cwd),
        parent = state.modal and state.modal.parent or folder and folder.id,
        selected = #tab.selected, visual = not tab.mode.is_normal,
        filtered = tab.current.files.filter ~= nil, view_filter = state.view_filter or "",
        sort_by = tab.pref.sort_by, sort_reverse = tab.pref.sort_reverse,
        linemode = tab.pref.linemode,
        -- The current async plugin itself accounts for one scheduler task.
        busy = cx.tasks.summary.total > cx.tasks.summary.success + cx.tasks.summary.failed + 1,
    }
end)

local update = ya.sync(function(state, response)
    -- Yazi's watcher may still hold old rows after the metadata response arrives.
    -- Retain descriptors for those exact native entries until its next update.
    local retained = {}
    local function retain(files)
        for _, file in ipairs(files) do
            local path = tostring(file.url)
            retained[path] = state.by_path[path] or (state.rendered or {})[path]
        end
    end
    retain(cx.active.current.files)
    local preview = cx.active.preview.folder
    if preview then retain(preview.files) end
    state.rendered, state.render_index = retained, response.render_index
    state.tags, state.bookmarks = response.tags or {}, response.bookmarks or {}
    state.view_filter = response.view_filter or ""
    state.by_path, state.by_id = {}, {}
    for _, bookmark in ipairs(state.bookmarks) do
        state.by_path[bookmark.view_path] = bookmark
        state.by_id[bookmark.id] = bookmark
    end
    state.can_undo, state.can_redo = response.can_undo, response.can_redo
    ui.render()
end)

local set_modal = ya.sync(function(state, modal)
    state.modal = modal
    ui.render()
end)

local set_clipboard = ya.sync(function(state, clipboard)
    state.clipboard = clipboard
    ui.render()
end)

local current_filter = ya.sync(function(state) return state.view_filter or "" end)
local set_filter = ya.sync(function(state, value) state.view_filter = value; ui.render() end)
local current_parent = ya.sync(function(state)
    if state.modal then return state.modal.parent end
    local folder = state.by_path[tostring(cx.active.current.cwd)]
    return folder and folder.kind == "folder" and folder.id or nil
end)

local function notify(message, level, timeout)
    ya.notify { title = "byazi", content = tostring(message), level = level or "info", timeout = timeout or 4 }
end

local function request(payload)
    if payload.view_filter == nil then payload.view_filter = current_filter() end
    if payload.view_parent == nil then payload.view_parent = current_parent() end
    local output, err = Command(os.getenv("BOOKMARKS_PYTHON"))
        :arg { "-m", os.getenv("BOOKMARKS_BACKEND"), "request", ya.json_encode(payload) }:output()
    if not output then notify(err or "Could not start bookmark storage", "error"); return end
    local ok, response = pcall(ya.json_decode, output.stdout)
    if not ok or type(response) ~= "table" then
        notify(output.stderr ~= "" and output.stderr or "Storage returned invalid JSON", "error")
    elseif not output.status.success or response.error then
        notify(response.error or output.stderr, "error")
    else
        return response
    end
end

local function find_record(response, id)
    for _, bookmark in ipairs(response.bookmarks or {}) do
        if bookmark.id == id then return bookmark end
    end
end

local function collection_path(response)
    local folder = find_record(response, response.view_parent)
    return folder and folder.view_path or response.view_dir
end

local function apply(response, focus)
    if not response then return end
    local before = context()
    local previous = before.hovered
    update(response)
    if not context().modal then
        local bookmark = find_record(response, focus or response.focus or (previous and previous.id))
        local visible = response.visible == nil
        for _, id in ipairs(response.visible or {}) do if bookmark and id == bookmark.id then visible = true end end
        if bookmark and visible then ya.emit("reveal", { bookmark.view_path })
        elseif Url(before.cwd) ~= Url(collection_path(response)) then ya.emit("cd", { collection_path(response) }) end
        ya.emit("peek", { force = true })
    end
    if response.message then
        local lines, warnings = { response.message }, response.report and response.report.warnings or {}
        for index = 1, math.min(#warnings, 5) do lines[#lines + 1] = warnings[index] end
        if #warnings > 5 then lines[#lines + 1] = "… and " .. (#warnings - 5) .. " more warnings; CLI transfers show the full report." end
        local skipped = response.report and response.report.skipped or {}
        for index = 1, math.min(#skipped, 5) do
            local item = skipped[index]
            lines[#lines + 1] = "Skipped " .. (item.title or "") .. ": " .. item.reason
        end
        if #skipped > 5 then lines[#lines + 1] = "… and " .. (#skipped - 5) .. " more skipped entries." end
        notify(table.concat(lines, "\n"), (#warnings > 0 or #skipped > 0) and "warn" or "info", 8)
    end
    return response
end

local function filter_titles()
    local previous = current_filter()
    local receiver = ya.input {
        title = "Filter bookmark titles", value = previous,
        pos = { "top-center", w = 60 }, realtime = true, debounce = 0.12,
    }
    while true do
        local value, event = receiver:recv()
        if event == 1 or event == 3 then
            set_filter(value)
            apply(request { action = "state", view_filter = value })
            if event == 1 then return end
        else
            set_filter(previous)
            apply(request { action = "state", view_filter = previous })
            return
        end
    end
end

local function input(title, value)
    local text, event = ya.input { title = title, value = value or "", pos = { "center", w = 72 } }
    if event == 1 then return text end
end

local function confirm(title, body)
    return ya.confirm { title = title, body = body, pos = { "center", w = 66, h = 9 } }
end

local function choose(options)
    local cands = {}
    for _, option in ipairs(options) do cands[#cands + 1] = { on = option[1], desc = option[2] } end
    local index = ya.which { cands = cands }
    return index and options[index][1]
end

local function choose_tag(tags)
    if #tags == 0 then notify("No tags. Use ta to add one."); return end
    table.sort(tags, function(a, b) return a.key < b.key end)
    local options = {}
    for _, tag in ipairs(tags) do options[#options + 1] = { tag.key, tag.name .. "  " .. tag.color } end
    local key = choose(options)
    for _, tag in ipairs(tags) do if tag.key == key then return tag end end
end

local function require_bookmark(ctx, allow_folder)
    if not ctx.hovered then notify("No entry selected. Use a to add a bookmark or folder."); return end
    if ctx.hovered.kind == "folder" and not allow_folder then
        notify("This action needs a bookmark. Use l or Enter to browse this folder.", "warn")
        return
    end
    return ctx.hovered
end

local function begin_attachments(bookmark, pending, selected)
    local ctx = context()
    local response = request { action = "attachments-begin", id = bookmark.id, session = os.getenv("BOOKMARKS_SESSION") }
    if not response then return end
    update(response)
    bookmark = find_record(response, bookmark.id)
    if not bookmark then return end
    set_modal {
        id = bookmark.id, title = bookmark.title, dir = bookmark.attachment_dir,
        pending = pending, selected = selected, sort_by = ctx.sort_by,
        sort_reverse = ctx.sort_reverse, linemode = ctx.linemode,
        parent = ctx.parent,
    }
    ya.emit("escape", { all = true })
    ya.emit("unyank", {})
    ya.emit("linemode", { "size" })
    ya.emit("sort", { "natural", reverse = false, dir_first = true })
    if selected then ya.emit("reveal", { selected }) else ya.emit("cd", { bookmark.attachment_dir }) end
end

local function end_attachments()
    local ctx = context()
    if not ctx.modal then return true end
    if ctx.busy then notify("Attachment operations are still running. Wait, or inspect them with w.", "warn"); return false end
    local modal = ctx.modal
    local response = request { action = "attachments-end", id = modal.id, session = os.getenv("BOOKMARKS_SESSION") }
    if not response then return false end
    set_modal(nil)
    ya.emit("escape", { all = true })
    ya.emit("unyank", {})
    ya.emit("sort", { modal.sort_by, reverse = modal.sort_reverse, dir_first = true })
    ya.emit("linemode", { modal.linemode })
    apply(response, modal.id)
    return true
end

local function attachment_number(bookmark)
    if #bookmark.attachments == 0 then notify("This bookmark has no attachments."); return end
    local labels = {}
    for _, attachment in ipairs(bookmark.attachments) do
        labels[#labels + 1] = string.format("%d: %s", attachment.number, attachment.name)
    end
    local value = input("Attachment number — " .. table.concat(labels, "; "))
    if not value then return end
    local number = tonumber(value)
    for _, attachment in ipairs(bookmark.attachments) do
        if attachment.number == number then return attachment end
    end
    notify("No attachment has that number.", "warn")
end

local function read_text(url)
    local fd, err = fs.access():read(true):open(url)
    if not fd then return nil, err end
    local chunks, size = {}, 0
    while true do
        local chunk, read_error = fd:read(65536)
        if not chunk then ya.drop(fd); return nil, read_error end
        if #chunk == 0 then break end
        size = size + #chunk
        if size > 16 * 1024 * 1024 then ya.drop(fd); return nil, "Edited text exceeds 16 MiB" end
        chunks[#chunks + 1] = chunk
    end
    ya.drop(fd)
    return table.concat(chunks)
end

local function edit_text(name, text)
    local path = tostring(Url(os.getenv("BOOKMARKS_SESSION")):join(name .. "-edit.txt"))
    local ok, err = fs.write(Url(path), text)
    if not ok then notify(err, "error"); return end
    local permit = ui.hide()
    local status, error = Command(os.getenv("BOOKMARKS_PYTHON")):arg { "-m", os.getenv("BOOKMARKS_FINDER"), "edit", path }
        :stdin(Command.INHERIT):stdout(Command.INHERIT):stderr(Command.INHERIT):status()
    permit:drop()
    if not status or not status.success then
        if error then notify(error, "error") end
        fs.remove("file", Url(path))
        return
    end
    local text, read_error = read_text(Url(path))
    fs.remove("file", Url(path))
    if not text then
        notify(read_error, "error")
        return
    end
    return text:gsub("\r\n", "\n"):gsub("\n$", "")
end

local function edit_field(field, ctx, empty)
    local bookmark = require_bookmark(ctx, field == "title")
    if not bookmark then return end
    if field == "title" and #ctx.ids > 1 then
        local by_id, titles = {}, {}
        for _, item in ipairs(ctx.bookmarks) do by_id[item.id] = item end
        for _, id in ipairs(ctx.ids) do titles[#titles + 1] = by_id[id].title:gsub("[\r\n]", " ") end
        local text = edit_text("titles", table.concat(titles, "\n"))
        if text == nil then return end
        local names = {}
        for title in (text .. "\n"):gmatch("(.-)\n") do
            names[#names + 1] = { id = ctx.ids[#names + 1], title = title }
        end
        if #names ~= #ctx.ids then notify("Keep exactly one title per selected bookmark; nothing was renamed.", "warn"); return end
        apply(request { action = "rename-many", names = names })
        return
    end
    local value
    if field == "description" then value = edit_text("description", bookmark.description)
    else value = input(empty and "Rename title" or "Edit " .. field, empty and "" or bookmark[field]) end
    if value ~= nil then apply(request { action = "set", ids = { bookmark.id }, field = field, value = value }) end
end

local function field_action(action, ctx, field)
    local bookmark = require_bookmark(ctx, field == "title" or field == "location")
    if not bookmark then return end
    if field == "attachments" then
        if action == "paste" then
            begin_attachments(bookmark, "paste")
        elseif action == "copy" then
            local attachment = attachment_number(bookmark)
            if attachment then begin_attachments(bookmark, "copy", attachment.path) end
        elseif action == "clear" and confirm("Clear attachments?", "Remove every attachment from this bookmark? Undo restores the files.") then
            apply(request { action = "attachments-clear", ids = ctx.ids })
        end
        return
    end
    if action == "edit" then
        edit_field(field, ctx)
    elseif action == "copy" then
        local text = field == "location" and bookmark.view_path or bookmark[field]
        ya.clipboard(text)
        notify("Copied " .. field)
    elseif action == "paste" then
        local value = ya.clipboard()
        if value == nil then notify("No text is available on the clipboard.", "warn"); return end
        apply(request { action = "set", ids = ctx.ids, field = field, value = value })
    elseif confirm("Clear " .. field .. "?", "Clear " .. field .. " on " .. #ctx.ids .. " bookmark(s)? Undo restores it.") then
        apply(request { action = "set", ids = ctx.ids, field = field, value = "" })
    end
end

local function tag_action(action, ctx)
    if action == "add" then
        local key = input("Tag shortcut — one letter; leave empty to use its initial")
        if key == nil then return end
        local name = input("Tag name")
        if name and name ~= "" then apply(request { action = "tag-add", key = key, name = name, color = "random" }) end
        return
    end
    local available = ctx.tags
    if action == "assign" or action == "remove" then
        if not require_bookmark(ctx, true) then return end
        local by_id, assigned = {}, {}
        for _, bookmark in ipairs(ctx.bookmarks) do by_id[bookmark.id] = bookmark end
        for _, id in ipairs(ctx.ids) do
            for _, tag in ipairs(by_id[id].tags) do assigned[tag.id] = (assigned[tag.id] or 0) + 1 end
        end
        available = {}
        for _, tag in ipairs(ctx.tags) do
            if action == "remove" and assigned[tag.id] or action == "assign" and assigned[tag.id] ~= #ctx.ids then
                available[#available + 1] = tag
            end
        end
        if #available == 0 then notify(action == "remove" and "Selected bookmarks have no tags." or "All tags are already assigned."); return end
    end
    local tag = action == "remove" and #available == 1 and available[1] or choose_tag(available)
    if not tag then return end
    if action == "delete" then
        if confirm("Delete tag?", "Delete “" .. tag.name .. "” and remove it from every bookmark? Undo restores it.") then
            apply(request { action = "tag-delete", id = tag.id })
        end
    elseif action == "edit" then
        local color = input("Tag color — #RRGGBB or random", tag.color)
        if color == nil then return end
        local name = input("Tag name", tag.name)
        if name and name ~= "" then apply(request { action = "tag-edit", id = tag.id, name = name, color = color }) end
    else
        apply(request { action = action == "assign" and "tag-assign" or "tag-remove", ids = ctx.ids, tag = tag.id })
    end
end


local function undo(ctx, redo)
    if ctx.modal then
        if ctx.busy then notify("Wait for attachment operations to finish.", "warn"); return end
        local response = request { action = "attachments-end", id = ctx.modal.id, session = os.getenv("BOOKMARKS_SESSION") }
        if not response then return end
        update(response)
        response = request { action = redo and "redo" or "undo" }
        if response then update(response) end
        if response and not find_record(response, ctx.modal.id) then
            set_modal(nil)
            ya.emit("sort", { ctx.modal.sort_by, reverse = ctx.modal.sort_reverse, dir_first = true })
            ya.emit("linemode", { ctx.modal.linemode })
            apply(response)
            return
        end
        local renewed = request { action = "attachments-begin", id = ctx.modal.id, session = os.getenv("BOOKMARKS_SESSION") }
        if renewed then
            update(renewed)
            ya.emit("cd", { ctx.modal.dir })
            ya.emit("peek", { force = true })
        else
            set_modal(nil)
            ya.emit("sort", { ctx.modal.sort_by, reverse = ctx.modal.sort_reverse, dir_first = true })
            ya.emit("linemode", { ctx.modal.linemode })
            apply(request { action = "state", view_parent = ctx.modal.parent })
        end
    else
        apply(request { action = redo and "redo" or "undo" })
    end
end

local function import_bookmarks(ctx)
    local path = input("Import browser bookmarks HTML or bookmark ZIP — file path")
    if not path or path == "" then return end
    local response = request { action = "import", path = path, parent = ctx.parent, view_filter = "" }
    if response then
        set_filter("")
        ya.emit("escape", { all = true })
        apply(response)
    end
end

local function export_bookmarks(format)
    local archive = format == "archive"
    local name = "bookmarks." .. (archive and "zip" or "html")
    local path = input(archive and "Export whole library + attachments as ZIP" or "Export whole library as browser HTML",
        tostring(Url(os.getenv("BOOKMARKS_DOWNLOADS")):join(name)))
    if not path or path == "" then return end
    local target = request { action = "export-check", path = path }
    if not target then return end
    if target.exists and not confirm("Replace export file?", "Replace " .. target.path .. "?\nThe previous export is not part of bookmark undo history.") then return end
    apply(request { action = "export", path = target.path, format = format, overwrite = target.exists })
end

local function run_finder(arguments)
    local permit = ui.hide()
    local output, err = Command(os.getenv("BOOKMARKS_PYTHON"))
        :arg { "-m", os.getenv("BOOKMARKS_FINDER") }:arg(arguments)
        :stdin(Command.INHERIT):stderr(Command.INHERIT):output()
    permit:drop()
    if not output then notify(err, "error"); return end
    local ok, result = pcall(ya.json_decode, output.stdout)
    if not output.status.success then
        notify(ok and type(result) == "table" and result.error or "Finder failed; check the terminal error.", "error")
    elseif not ok then
        notify("Finder returned invalid JSON.", "error")
    elseif type(result) == "table" then
        return result
    end
end

local function find_attachment(ctx)
    local current, root = Url(ctx.cwd), Url(ctx.modal.dir)
    if not current.spec.is_regular or not current.is_absolute
        or not root.spec.is_regular or not root.is_absolute or not current:starts_with(root) then
        notify("Attachment search requires a local folder inside this bookmark's attachments.", "error")
        return
    end
    local result = run_finder { "files", ctx.cwd, ctx.modal.dir }
    if not result or type(result.path) ~= "string" then return end
    local ok, selected = pcall(Url, result.path)
    if not ok or not selected.spec.is_regular or not selected.is_absolute or not selected:starts_with(root) then
        notify("Finder returned a path outside this bookmark's attachments.", "error")
        return
    end
    ya.emit("reveal", { selected })
end


function M:entry(job)
    local action = job.args[1] or "refresh"
    local ctx = context()
    if action == "modal-ready" then
        if ctx.modal and ctx.modal.pending == "paste" and Url(ctx.cwd) == Url(ctx.modal.dir) then
            ctx.modal.pending = nil
            set_modal(ctx.modal)
            require("ucp"):entry { args = { "paste", "notify" } }
        end
        return
    elseif action == "modal-copy" then
        if ctx.modal and ctx.modal.pending == "copy" then
            ctx.modal.pending = nil
            set_modal(ctx.modal)
            require("ucp"):entry { args = { "copy", "notify" } }
            end_attachments()
        end
        return
    end
    if action == "exit" then
        if ctx.modal then end_attachments() else ya.emit("quit", {}) end
        return
    elseif action == "escape" then
        if ctx.visual or ctx.selected > 0 or ctx.filtered then ya.emit("escape", {})
        elseif ctx.modal then end_attachments()
        elseif ctx.view_filter ~= "" then
            set_filter("")
            apply(request { action = "state", view_filter = "" })
        else ya.emit("escape", {}) end
        return
    elseif action == "back" then
        if ctx.modal then
            if Url(ctx.cwd) == Url(ctx.modal.dir) then end_attachments() else ya.emit("leave", {}) end
        elseif ctx.parent then
            if ctx.view_filter ~= "" then
                set_filter("")
                apply(request { action = "state", view_filter = "" })
            end
            ya.emit("leave", {})
        end
        return
    elseif action == "undo" or action == "redo" then
        undo(ctx, action == "redo"); return
    elseif action == "filter" then
        if ctx.modal then ya.emit("filter", { smart = true }) else filter_titles() end
        return
    end
    if ctx.modal then
        if action == "paste" or action == "field-paste" and job.args[2] == "attachments" then
            require("ucp"):entry { args = { "paste", "notify" } }
        elseif action == "copy" then require("ucp"):entry { args = { "copy", "notify" } }
        elseif action == "cut" then ya.emit("yank", { cut = true })
        elseif action == "rename" then ya.emit("rename", { empty = "stem", cursor = "start" })
        elseif action == "rename-full" then ya.emit("rename", { cursor = "before_ext" })
        elseif action == "delete" then ya.emit("remove", { permanently = true })
        elseif action == "new" then ya.emit("create", {})
        elseif action == "open" then
            ya.emit("open", {})
        elseif action == "enter" then ya.emit("enter", {})
        elseif action == "search" then find_attachment(ctx)
        elseif action == "attachments" then end_attachments()
        else notify("Close the attachment folder to edit bookmark fields or tags.") end
        return
    end
    if action == "refresh" then apply(request { action = "state" })
    elseif action == "import" then import_bookmarks(ctx)
    elseif action == "export" then export_bookmarks(job.args[2])
    elseif action == "new" then
        local title = input("Name — end with / to create a folder")
        if title == nil then return end
        if title:sub(-1) == "/" then
            apply(request { action = "create", title = title, parent = ctx.parent })
        else
            local clipboard = ya.clipboard() or ""
            local link = input("Bookmark link", clipboard:match("^https?://%S+$") and clipboard or "")
            if link ~= nil then apply(request { action = "create", title = title, link = link, description = "", parent = ctx.parent }) end
        end
    elseif action == "rename" then edit_field("title", ctx, true)
    elseif action == "rename-full" then edit_field("title", ctx)
    elseif action == "description" then edit_field("description", ctx)
    elseif action == "edit" then field_action("edit", ctx, job.args[2])
    elseif action == "field-paste" then field_action("paste", ctx, job.args[2])
    elseif action == "field-copy" then field_action("copy", ctx, job.args[2])
    elseif action == "field-clear" then field_action("clear", ctx, job.args[2])
    elseif action:sub(1, 4) == "tag-" then tag_action(action:sub(5), ctx)
    elseif action == "attachments" then
        local bookmark = require_bookmark(ctx)
        if bookmark then begin_attachments(bookmark) end
    elseif action == "delete" then
        if #ctx.ids > 0 and confirm("Delete selected entries?", "Delete " .. #ctx.ids .. " entry/entries, including all folder contents and attachments? Undo restores everything.") then
            apply(request { action = "delete", ids = ctx.ids })
        end
    elseif action == "copy" then
        if #ctx.ids > 0 then
            set_clipboard { ids = ctx.ids, cut = false }
            ya.emit("yank", {})
            notify("Copied " .. #ctx.ids .. " entry/entries. Use p to paste.")
        end
    elseif action == "cut" then
        if #ctx.ids > 0 then
            set_clipboard { ids = ctx.ids, cut = true }
            ya.emit("yank", { cut = true })
            notify("Cut " .. #ctx.ids .. " entry/entries. Enter a destination folder and paste.")
        end
    elseif action == "paste" then
        if ctx.clipboard and #ctx.clipboard.ids > 0 then
            local response = request { action = ctx.clipboard.cut and "move" or "duplicate", ids = ctx.clipboard.ids, parent = ctx.parent }
            if response then
                apply(response)
                if ctx.clipboard.cut then set_clipboard(nil); ya.emit("unyank", {}) end
            end
        else notify("Copy entries with y first. Use gp to paste clipboard fields.") end
    elseif action == "duplicate" then
        if #ctx.ids > 0 then apply(request { action = "duplicate", ids = ctx.ids, parent = ctx.parent }) end
    elseif action == "open" or action == "enter" then
        local bookmark = require_bookmark(ctx, true)
        if not bookmark then return end
        if bookmark.kind == "folder" then
            ya.emit("cd", { bookmark.view_path })
        elseif bookmark.link:match("^%s*$") then
            notify("This bookmark has no link. Use O to open its description or gel to add a link.", "warn")
        else
            local output, err = Command(os.getenv("BOOKMARKS_PYTHON")):arg { "-m", os.getenv("BOOKMARKS_FINDER"), "open", bookmark.view_path }:output()
            if not output or not output.status.success then notify(output and output.stderr or err, "error") end
        end
    elseif action == "search" then
        local result = run_finder { "find" }
        while result and type(result.edit_query) == "string" do
            local query = input("Tag query — Enter searches · p w text = both tags", result.edit_query)
            if query == nil then return end
            result = run_finder { "find", query }
        end
        if result and result.id then
            set_filter("")
            ya.emit("escape", { all = true })
            local response = apply(request { action = "state" }, result.id)
            local found = response and find_record(response, result.id)
            if found and found.kind == "folder" then ya.emit("cd", { found.view_path }) end
        end
    end
end

function M:setup()
    local state = self
    menus:setup()
    local file = assert(io.open(os.getenv("BOOKMARKS_INITIAL_STATE"), "r"))
    local initial = ya.json_decode(file:read("*a"))
    file:close()
    state.render_index, state.rendered, state.view_root = initial.render_index, {}, initial.view_dir
    state.tags, state.bookmarks, state.by_path, state.by_id = initial.tags, initial.bookmarks, {}, {}
    for _, bookmark in ipairs(initial.bookmarks) do
        state.by_path[bookmark.view_path], state.by_id[bookmark.id] = bookmark, bookmark
    end
    local function record(file)
        if state.modal or not file then return end
        local path = tostring(file.url)
        local root = Url(state.view_root)
        if file.url == root or not file.url:starts_with(root) then return end
        local bookmark = state.by_path[path] or state.rendered[path]
        if bookmark then return bookmark end
        -- Projection events can arrive before the async request returns. Its
        -- atomically published index is ready before any new pathname is visible.
        local input = assert(io.open(state.render_index, "r"))
        local records = ya.json_decode(input:read("*a"))
        input:close()
        for url, descriptor in pairs(records) do state.rendered[url] = descriptor end
        return state.rendered[path]
    end
    local entity_icon, entity_name, entity_prefix = Entity.icon, Entity.highlights, Entity.prefix
    local entity_ellipsis = Entity.ellipsis
    function Entity:icon()
        local bookmark = record(self._file)
        if not bookmark then return entity_icon(self) end
        local icon = visuals.icon(bookmark)
        if self._file.is_hovered then return icon.text .. " " end
        return ui.Line { ui.Span(icon.text):fg(icon.color), " " }
    end
    function Entity:highlights()
        local bookmark = record(self._file)
        if not bookmark then return entity_name(self) end
        return ui.printable(bookmark.title ~= "" and bookmark.title or "(untitled)")
    end
    function Entity:prefix()
        return record(self._file) and "" or entity_prefix(self)
    end
    function Entity:ellipsis(max)
        return record(self._file) and "…" or entity_ellipsis(self, max)
    end
    local redraw_linemode = Linemode.redraw
    function Linemode:redraw()
        local bookmark = record(self._file)
        if not bookmark then return redraw_linemode(self) end
        local spans = {}
        if bookmark.kind == "folder" then
            spans[#spans + 1] = ui.Span(tostring(bookmark.child_count)):fg(th.mgr.cwd:fg())
        end
        if #bookmark.tags > 0 then
            spans[#spans + 1] = visuals.list_tags(bookmark.tags, Entity:new(self._file):style(), self._file.is_hovered)
        else
            spans[#spans + 1] = self:padding()
        end
        return ui.Line(spans)
    end
    local empty = Current.empty
    function Current:empty()
        if state.modal then return empty(self) end
        local message = state.view_filter and state.view_filter ~= "" and "No matching titles\n\nEsc  Clear filter"
            or "This folder is empty\n\na   Add bookmark or folder/\ns   Search all bookmarks\nta  Add tag"
        return { ui.Text(message):area(self._area):align(ui.Align.CENTER):wrap(ui.Wrap.YES) }
    end
    function Header:cwd()
        if state.modal then
            local relative = self._current.cwd:strip_prefix(Url(state.modal.dir))
            local suffix = relative and tostring(relative) or ""
            if suffix ~= "" then suffix = " / " .. suffix end
            return ui.Span(ui.truncate("Attachments · " .. ui.printable(state.modal.title) .. suffix,
                { max = math.max(0, self._area.w - self._right_width) })):style(th.mgr.cwd)
        end
        local folder = state.by_path[tostring(self._current.cwd)]
        local parts = {}
        while folder do
            table.insert(parts, 1, ui.printable(folder.title))
            folder = state.by_id[folder.parent]
        end
        local path = #parts > 0 and " / " .. table.concat(parts, " / ") or ""
        local filter = state.view_filter and state.view_filter ~= "" and " (filter: " .. ui.printable(state.view_filter) .. ")" or ""
        return ui.Span(ui.truncate("byazi" .. path .. filter .. self:flags(),
            { max = math.max(0, self._area.w - self._right_width), rtl = true })):style(th.mgr.cwd)
    end
    local status_name, status_length = Status.name, Status.length
    function Status:name()
        if self._area.w < 95 then return "" end
        if state.modal then return status_name(self) end
        local bookmark = record(self._current.hovered)
        return bookmark and " " .. ui.printable(bookmark.title) or " a  Add bookmark"
    end
    function Status:length()
        if state.modal then return status_length(self) end
        return ui.Span(" " .. #self._current.files .. " entries "):style(self:style().alt)
    end
    function Status:perm()
        if self._area.w < 95 then
            return state.modal and " q Back · u/U Undo/redo " or " s Search · g Actions "
        end
        return state.modal and " Esc Back · y Copy · p Paste · u Undo " or " s Search · ga Attachments · ~ Help "
    end
    local root_layout = Root.layout
    function Root:layout()
        if state.modal and self._area.w >= 32 and self._area.h >= 12 then
            local outer = ui.Rect { x = self._area.x + 3, y = self._area.y + 2, w = self._area.w - 6, h = self._area.h - 4 }
            self._base = { ui.Border(ui.Edge.ALL):area(outer):type(ui.Border.ROUNDED):style(th.mgr.border_style) }
            self._area = outer:pad(ui.Pad.xy(1, 1))
        end
        root_layout(self)
    end
    ps.sub("cd", function()
        if not state.modal then
            local path, root = cx.active.current.cwd, Url(os.getenv("BOOKMARKS_VIEW_DIR"))
            if not path:starts_with(root) then
                ya.emit("cd", { tostring(root) })
            elseif state.view_filter and state.view_filter ~= "" then
                state.view_filter = ""
                ya.emit("plugin", { "bookmarks", "refresh" })
            end
            return
        end
        local path, root = cx.active.current.cwd, Url(state.modal.dir)
        if not path:starts_with(root) then
            ya.emit("cd", { state.modal.dir })
        elseif state.modal.pending == "paste" and path == root then
            ya.emit("plugin", { "bookmarks", "modal-ready" })
        end
    end)
    ps.sub("hover", function()
        local modal, hovered = state.modal, cx.active.current.hovered
        if modal and modal.pending == "copy" and hovered and hovered.url == Url(modal.selected) then
            ya.emit("plugin", { "bookmarks", "modal-copy" })
        end
    end)
end

return M
