--- @since 26.9.1
local M = {}
local visuals = require("bookmark-ui")
local menus = require("bookmark-menu")
local search = require("bookmark-search")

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
        ids = ids, hovered = bookmark,
        tags = state.tags or {}, bookmarks = state.bookmarks or {},
        clipboard = state.clipboard, cwd = tostring(tab.current.cwd),
        parent = folder and folder.id,
        selected = #tab.selected, visual = not tab.mode.is_normal,
        filtered = tab.current.files.filter ~= nil, view_filter = state.view_filter or "",
        attachment_operation = state.attachment_operation,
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

local set_clipboard = ya.sync(function(state, clipboard)
    state.clipboard = clipboard
    ui.render()
end)

local attachment_operation_lock = ya.sync(function(state, acquire)
    if acquire and state.attachment_operation then return false end
    state.attachment_operation = acquire
    return true
end)

local current_filter = ya.sync(function(state) return state.view_filter or "" end)
local set_filter = ya.sync(function(state, value) state.view_filter = value; ui.render() end)
local current_parent = ya.sync(function(state)
    local folder = state.by_path[tostring(cx.active.current.cwd)]
    return folder and folder.kind == "folder" and folder.id or nil
end)
local start_creation = ya.sync(function(_, tags, parent)
    require("bookmark-create"):open(tags, parent)
end)

local open_search = ya.sync(function(_, tags, mode)
    search:open(tags, mode)
end)
local search_request = ya.sync(function(_, revision)
    return search:request(revision)
end)
local search_response = ya.sync(function(_, revision, response)
    search:update(revision, response)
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

local function interacted(ids)
    if #ids > 0 then request { action = "interacted", ids = ids } end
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
    local bookmark = find_record(response, focus or response.focus or (previous and previous.id))
    local visible = response.visible == nil
    for _, id in ipairs(response.visible or {}) do if bookmark and id == bookmark.id then visible = true end end
    if bookmark and visible then ya.emit("reveal", { bookmark.view_path })
    elseif Url(before.cwd) ~= Url(collection_path(response)) then ya.emit("cd", { collection_path(response) }) end
    ya.emit("peek", { force = true })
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

local open_tag_picker = ya.sync(function(_, tags, action, ids)
    if #tags == 0 then return end
    table.sort(tags, function(a, b) return a.name:lower() < b.name:lower() end)
    local options = { title = "Choose tag" }
    for _, tag in ipairs(tags) do
        options[#options + 1] = { tag.key, tag.name, tag = tag,
            run = { "plugin", "bookmarks", "tag-chosen " .. action .. " " .. tag.id .. " " .. table.concat(ids, " ") } }
    end
    menus:open("tag-choice", options)
end)

local function require_bookmark(ctx, allow_folder)
    if not ctx.hovered then notify("No entry selected. Use a to add a bookmark or folder."); return end
    if ctx.hovered.kind == "folder" and not allow_folder then
        notify("This action needs a bookmark. Use l or Enter to browse this folder.", "warn")
        return
    end
    return ctx.hovered
end

local function browse_attachments(bookmark)
    if not attachment_operation_lock(true) then
        notify("An attachment operation is already running.", "warn")
        return
    end
    local session = os.getenv("BOOKMARKS_SESSION")
    local response = request { action = "attachments-begin", id = bookmark.id, session = session }
    if not response then attachment_operation_lock(false); return end
    local permit = ui.hide()
    local ok, status, err = pcall(function()
        return Command(os.getenv("BOOKMARKS_PYTHON"))
            :arg { "-m", os.getenv("BOOKMARKS_FINDER"), "browse", bookmark.attachment_dir, bookmark.title }
            :stdin(Command.INHERIT):stdout(Command.INHERIT):stderr(Command.INHERIT):status()
    end)
    permit:drop()
    response = request { action = "attachments-end", id = bookmark.id, session = session }
    attachment_operation_lock(false)
    if response then update(response); ya.emit("peek", { force = true }) end
    if not ok then notify(status, "error")
    elseif not status or not status.success then
        notify(err or ("Attachment Yazi exited with status " .. tostring(status and status.code)), "error")
    end
    if ok and status and status.success then request { action = "opened", id = bookmark.id } end
end

local function paste_attachments(bookmark)
    if not attachment_operation_lock(true) then
        notify("An attachment operation is already running.", "warn")
        return
    end
    local session = os.getenv("BOOKMARKS_SESSION")
    local response = request { action = "attachments-begin", id = bookmark.id, session = session }
    if not response then attachment_operation_lock(false); return end
    local ok, outcome = pcall(function()
        return require("ucp"):entry { args = { "paste", "notify", destination = bookmark.attachment_dir } }
    end)
    -- Commit completed items even if a later item failed or a prompt was cancelled.
    response = request { action = "attachments-end", id = bookmark.id, session = session }
    attachment_operation_lock(false)
    if response then
        update(response)
        ya.emit("peek", { force = true })
    end
    if not ok then notify(outcome, "error")
    elseif response and outcome and outcome.pasted > 0 then interacted { bookmark.id } end
end

local function copy_attachment_files(bookmark, attachments)
    local paths = {}
    for _, attachment in ipairs(attachments) do
        local cha, err = fs.cha(Url(attachment.path), false)
        if not cha then notify(err, "error"); return end
        paths[#paths + 1] = attachment.path
    end
    if require("ucp"):entry { args = { "copy", "notify", paths = paths } } then
        interacted { bookmark.id }
    end
end

local function find_attachment(ctx, identifier, number)
    local bookmark = find_record(ctx, identifier)
    if not bookmark then notify("This bookmark is no longer available.", "warn"); return end
    for _, attachment in ipairs(bookmark.attachments) do
        if attachment.number == number then return bookmark, attachment end
    end
    notify("No attachment has that number.", "warn")
end

local function copy_attachment(ctx, identifier, number)
    local bookmark, attachment = find_attachment(ctx, identifier, number)
    if attachment then copy_attachment_files(bookmark, { attachment }) end
end

local function open_attachment(ctx, identifier, number)
    local bookmark, attachment = find_attachment(ctx, identifier, number)
    if not attachment then return end
    local cha, err = fs.cha(Url(attachment.path), false)
    if not cha then notify(err, "error"); return end
    ya.emit("open", { Url(attachment.path), cwd = Url(bookmark.attachment_dir) })
    request { action = "opened", id = bookmark.id }
end

local function copy_attachments(ctx)
    local bookmark = require_bookmark(ctx)
    if not bookmark then return end
    if #bookmark.attachments == 0 then notify("This bookmark has no attachments."); return end
    copy_attachment_files(bookmark, bookmark.attachments)
end

local function remove_attachments(ctx, identifier, numbers)
    local bookmark = find_record(ctx, identifier)
    if not bookmark or bookmark.kind == "folder" then
        notify("This bookmark is no longer available.", "warn")
        return
    end
    if apply(request { action = "attachments-remove", id = bookmark.id, numbers = numbers }) then
        interacted { bookmark.id }
        notify("Removed " .. #numbers .. " attachment(s). Press u to undo.")
    end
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
        if apply(request { action = "rename-many", names = names }) then interacted(ctx.ids) end
        return
    end
    local value
    if field == "description" then value = edit_text("description", bookmark.description)
    else value = input(empty and "Rename title" or "Edit " .. field, empty and "" or bookmark[field]) end
    if value ~= nil then
        local response = request { action = "set", ids = { bookmark.id }, field = field, value = value }
        if response then
            apply(response)
            if field == "description" then request { action = "opened", id = bookmark.id }
            else interacted { bookmark.id } end
        end
    end
end

local function field_action(action, ctx, field)
    local bookmark = require_bookmark(ctx, field == "title" or field == "location")
    if not bookmark then return end
    if field == "attachments" then
        if action == "paste" then
            paste_attachments(bookmark)
        end
        return
    end
    if action == "edit" then
        edit_field(field, ctx)
    elseif action == "copy" then
        local text = field == "location" and bookmark.view_path or bookmark[field]
        ya.clipboard(text)
        notify("Copied " .. field)
        interacted { bookmark.id }
    elseif action == "paste" or action == "append" then
        local value = ya.clipboard()
        if value == nil then notify("No text is available on the clipboard.", "warn"); return end
        if apply(request { action = action == "append" and "append-description" or "set",
            ids = ctx.ids, field = field, value = value }) then interacted(ctx.ids) end
    end
end

local function tag_action(action, ctx, chosen)
    if action == "add" then
        local key = input("Tag shortcut — lowercase letters/digits; empty = auto")
        if key == nil then return end
        local name = input("Tag name")
        if name and name ~= "" and apply(request { action = "tag-add", key = key, name = name, color = "random" }) then
            notify("Created tag: " .. ui.printable(name) .. ".")
        end
        return
    end
    local available = ctx.tags
    if action == "assign" or action == "remove" or action == "clear" then
        if not require_bookmark(ctx, true) then return end
        local by_id, assigned = {}, {}
        for _, bookmark in ipairs(ctx.bookmarks) do by_id[bookmark.id] = bookmark end
        for _, id in ipairs(ctx.ids) do
            for _, tag in ipairs(by_id[id].tags) do
                if tag.manual then assigned[tag.id] = (assigned[tag.id] or 0) + 1 end
            end
        end
        if action == "clear" then
            if not next(assigned) then notify("Selected bookmarks have no manual tags. Inherited tags remain."); return end
            if apply(request { action = "tag-clear", ids = ctx.ids }) then
                notify("Cleared manual tags. Inherited tags remain where supplied.")
                interacted(ctx.ids)
            end
            return
        end
        available = {}
        for _, tag in ipairs(ctx.tags) do
            if action == "remove" and assigned[tag.id] or action == "assign" and assigned[tag.id] ~= #ctx.ids then
                available[#available + 1] = tag
            end
        end
        if #available == 0 then notify(action == "remove" and "Selected bookmarks have no manual tags. Inherited tags remain." or "All tags are already manually assigned."); return end
    end
    local tag
    if chosen then
        for _, candidate in ipairs(available) do
            if candidate.id == chosen then tag = candidate; break end
        end
        if not tag then return end
    elseif action == "remove" and #available == 1 then
        tag = available[1]
    elseif #available == 0 then
        notify("No tags. Use ta to add one.")
        return
    else
        open_tag_picker(available, action, ctx.ids)
        return
    end
    if action == "delete" then
        if confirm("Delete tag?", "Delete “" .. tag.name .. "” and remove it from every bookmark? Undo restores it.") then
            apply(request { action = "tag-delete", id = tag.id })
        end
    elseif action == "edit" then
        local color = input("Tag color — #RRGGBB or random", tag.color)
        if color == nil then return end
        local name = input("Tag name", tag.name)
        if name == nil or name == "" then return end
        local key = input("Tag shortcut — lowercase letters/digits; empty = auto", tag.key)
        if key ~= nil then apply(request { action = "tag-edit", id = tag.id, name = name, key = key, color = color }) end
    else
        if apply(request { action = action == "assign" and "tag-assign" or "tag-remove",
            ids = ctx.ids, tag = tag.id }) then
            notify(action == "assign" and "Assigned manual tag: " .. tag.name .. "."
                or "Removed manual tag: " .. tag.name .. ". Inherited tags remain where supplied.")
            interacted(ctx.ids)
        end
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

function M:entry(job)
    local action = job.args[1] or "refresh"
    local ctx = context()
    if ctx.attachment_operation then
        notify("An attachment operation is still running. Finish it or wait.", "warn")
        return
    end
    if action == "exit" then
        ya.emit("quit", {})
        return
    elseif action == "escape" then
        if ctx.visual or ctx.selected > 0 or ctx.filtered then ya.emit("escape", {})
        elseif ctx.view_filter ~= "" then
            set_filter("")
            apply(request { action = "state", view_filter = "" })
        else ya.emit("escape", {}) end
        return
    elseif action == "back" then
        if ctx.parent then
            if ctx.view_filter ~= "" then
                set_filter("")
                apply(request { action = "state", view_filter = "" })
            end
            ya.emit("leave", {})
        end
        return
    elseif action == "undo" or action == "redo" then
        apply(request { action = action }); return
    elseif action == "filter" then
        filter_titles()
        return
    end
    if action == "search-update" then
        local revision = tonumber(job.args[2])
        local payload = search_request(revision)
        if payload then search_response(revision, request(payload)) end
        return
    end
    if action == "refresh" then apply(request { action = "state" })
    elseif action == "import" then import_bookmarks(ctx)
    elseif action == "export" then export_bookmarks(job.args[2])
    elseif action == "new" then
        start_creation(ctx.tags, ctx.parent)
    elseif action == "new-submit" then
        local draft = ya.json_decode(job.args[2])
        draft.action = "create"
        apply(request(draft))
    elseif action == "capture" then
        local clipboard = ya.clipboard() or ""
        local link = input("Bookmark URL", clipboard:match("^https?://%S+$") and clipboard or "")
        if link == nil or link:match("^%s*$") then return end
        notify("Fetching page title and preview…")
        local response = request {
            action = "capture", link = link, parent = ctx.parent,
            fetch_description = os.getenv("BOOKMARKS_CAPTURE_DESCRIPTION") ~= "false",
            fetch_thumbnail = os.getenv("BOOKMARKS_CAPTURE_THUMBNAIL") ~= "false",
        }
        if response then
            apply(response)
            if response.warnings and #response.warnings > 0 then
                notify(table.concat(response.warnings, "\n"), "warn", 7)
            end
        end
    elseif action == "rename" then edit_field("title", ctx, true)
    elseif action == "rename-full" then edit_field("title", ctx)
    elseif action == "description" then edit_field("description", ctx)
    elseif action == "edit" then field_action("edit", ctx, job.args[2])
    elseif action == "field-paste" then field_action("paste", ctx, job.args[2])
    elseif action == "description-append" then field_action("append", ctx, "description")
    elseif action == "field-copy" then field_action("copy", ctx, job.args[2])
    elseif action == "copy-attachment" then copy_attachment(ctx, job.args[2], tonumber(job.args[3]))
    elseif action == "open-attachment" then open_attachment(ctx, job.args[2], tonumber(job.args[3]))
    elseif action == "copy-attachments" then copy_attachments(ctx)
    elseif action == "remove-attachments" then
        local numbers = {}
        for index = 3, #job.args do numbers[#numbers + 1] = tonumber(job.args[index]) end
        remove_attachments(ctx, job.args[2], numbers)
    elseif action == "folder-inherit-tags" then
        local bookmark = require_bookmark(ctx, true)
        if not bookmark then return end
        if bookmark.kind ~= "folder" then notify("Tag inheritance applies only to folders.", "warn"); return end
        local mode = job.args[2] or "direct"
        local response = apply(request { action = action, id = bookmark.id,
            mode = bookmark.inherit_tags == mode and "off" or mode })
        local folder = response and find_record(response, bookmark.id)
        if folder then
            local manual = false
            for _, tag in ipairs(folder.tags) do
                if tag.manual then manual = true; break end
            end
            if folder.inherit_tags ~= "off" and not manual then
                notify("No manual folder tags assigned.\nInheritance mode: " .. folder.inherit_tags
                    .. ". Assign manual folder tags with tg to pass them on.", "warn", 8)
            else
                notify("Folder tag inheritance: " .. folder.inherit_tags .. ".")
            end
            interacted { folder.id }
        end
    elseif action == "tag-chosen" then
        ctx.ids = {}
        for index = 4, #job.args do ctx.ids[#ctx.ids + 1] = job.args[index] end
        tag_action(job.args[2], ctx, job.args[3])
    elseif action:sub(1, 4) == "tag-" then tag_action(action:sub(5), ctx)
    elseif action == "attachments" then
        local bookmark = require_bookmark(ctx)
        if bookmark then browse_attachments(bookmark) end
    elseif action == "delete" then
        if #ctx.ids > 0 and confirm("Delete selected entries?", "Delete " .. #ctx.ids .. " entry/entries, including all folder contents and attachments? Undo restores everything.") then
            apply(request { action = "delete", ids = ctx.ids })
        end
    elseif action == "copy" then
        if #ctx.ids > 0 then
            set_clipboard { ids = ctx.ids, cut = false }
            ya.emit("yank", {})
            notify("Copied " .. #ctx.ids .. " entry/entries. Use pp to paste.")
            interacted(ctx.ids)
        end
    elseif action == "cut" then
        if #ctx.ids > 0 then
            set_clipboard { ids = ctx.ids, cut = true }
            ya.emit("yank", { cut = true })
            notify("Cut " .. #ctx.ids .. " entry/entries. Enter a destination folder and use pp to paste.")
            interacted(ctx.ids)
        end
    elseif action == "paste" then
        if ctx.clipboard and #ctx.clipboard.ids > 0 then
            local response = request { action = ctx.clipboard.cut and "move" or "duplicate", ids = ctx.clipboard.ids, parent = ctx.parent }
            if response then
                apply(response)
                if ctx.clipboard.cut then set_clipboard(nil); ya.emit("unyank", {}) end
            end
        else notify("Copy entries with yy first. Use p to paste clipboard fields.") end
    elseif action == "duplicate" then
        if #ctx.ids > 0 then apply(request { action = "duplicate", ids = ctx.ids, parent = ctx.parent }) end
    elseif action == "open" or action == "enter" then
        local bookmark = require_bookmark(ctx, true)
        if not bookmark then return end
        if bookmark.kind == "folder" then
            ya.emit("cd", { bookmark.view_path })
            request { action = "opened", id = bookmark.id }
        elseif bookmark.link:match("^%s*$") then
            notify("This bookmark has no link. Use od to open its description or el to add a link.", "warn")
        else
            local output, err = Command(os.getenv("BOOKMARKS_PYTHON")):arg { "-m", os.getenv("BOOKMARKS_FINDER"), "open", bookmark.view_path }:output()
            if not output or not output.status.success then notify(output and output.stderr or err, "error") end
        end
    elseif action == "search" or action == "search-all" or action == "jump" then
        open_search(ctx.tags, action)
    elseif action == "search-select" then
        set_filter("")
        ya.emit("escape", { all = true })
        local response = apply(request { action = "state" }, job.args[2])
        local found = response and find_record(response, job.args[2])
        if found then
            if found.kind == "folder" then ya.emit("cd", { found.view_path }) end
            request { action = "opened", id = found.id }
        end
    end
end

function M:setup()
    local state = self
    menus:setup()
    require("bookmark-create"):setup()
    search:setup()
    local file = assert(io.open(os.getenv("BOOKMARKS_INITIAL_STATE"), "r"))
    local initial = ya.json_decode(file:read("*a"))
    file:close()
    state.render_index, state.rendered, state.view_root = initial.render_index, {}, initial.view_dir
    state.tags, state.bookmarks, state.by_path, state.by_id = initial.tags, initial.bookmarks, {}, {}
    for _, bookmark in ipairs(initial.bookmarks) do
        state.by_path[bookmark.view_path], state.by_id[bookmark.id] = bookmark, bookmark
    end
    local function record(file)
        if not file then return end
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
        return visuals.icon_line(bookmark, self:style(), self._file.is_hovered)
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
        local tags = visuals.list_tag_objects(bookmark.tags)
        if bookmark.kind == "folder" then tags = visuals.folder_badges(bookmark, tags) end
        if #tags == 0 and bookmark.kind ~= "folder" then return ui.Line { self:padding() } end
        local badges = visuals.list_tags(tags, Entity:new(self._file):style(), self._file.is_hovered)
        if bookmark.kind == "folder" then
            return ui.Line { badges, ui.Span(tostring(bookmark.child_count)):fg(th.mgr.cwd:fg()) }
        end
        return badges
    end
    function Current:empty()
        local message = state.view_filter and state.view_filter ~= "" and "No matching titles\n\nEsc  Clear filter"
            or "This folder is empty\n\na   Add bookmark or folder/\ns   Search all bookmarks\nta  Add tag"
        return { ui.Text(message):area(self._area):align(ui.Align.CENTER):wrap(ui.Wrap.YES) }
    end
    function Header:cwd()
        local folder = state.by_path[tostring(self._current.cwd)]
        local target = record(self._current.hovered) or folder
        local inherited = {}
        for _, tag in ipairs(visuals.header_tag_objects(target)) do inherited[tag.id] = true end
        local parts, fixed_width = {}, 0
        while folder do
            local tags = {}
            if target and folder.id ~= target.id
                and (folder.inherit_tags == "nested"
                    or folder.inherit_tags == "direct" and folder.id == target.parent) then
                for _, tag in ipairs(folder.tags) do
                    if tag.manual and inherited[tag.id] then tags[#tags + 1] = tag end
                end
            end
            local badges
            if #tags > 0 then
                badges = ui.Line { " ", visuals.list_tags(tags, th.mgr.cwd, false, "path") }
                fixed_width = fixed_width + badges:width()
            end
            local title = ui.printable(folder.title)
            local name_width = ui.Line(title):width()
            table.insert(parts, 1, { title = title, width = name_width, badges = badges })
            folder = state.by_id[folder.parent]
        end
        local filter = state.view_filter and state.view_filter ~= "" and " (filter: " .. ui.printable(state.view_filter) .. ")" or ""
        local suffix = ui.Line { filter, self:flags() }
        local width = math.max(0, self._area.w - self._right_width)
        local name_budget = math.max(0, width - fixed_width - suffix:width() - math.max(0, #parts - 1) * 3)
        local share = math.max(1, math.floor(name_budget / math.max(1, #parts)))
        local used = 0
        for _, part in ipairs(parts) do
            part.limit = math.min(part.width, share)
            used = used + part.limit
        end
        local extra = math.max(0, name_budget - used)
        local spans = {}
        for index, part in ipairs(parts) do
            if index > 1 then spans[#spans + 1] = " / " end
            -- Keep short supplier names intact; long names share the remaining width.
            local growth = math.min(extra, part.width - part.limit)
            extra = extra - growth
            spans[#spans + 1] = ui.truncate(part.title, { max = part.limit + growth, rtl = true })
            if part.badges then spans[#spans + 1] = part.badges end
        end
        if #parts == 0 then spans[#spans + 1] = "/" end
        spans[#spans + 1] = suffix
        return ui.Line(spans):style(th.mgr.cwd):truncate { max = width }
    end
    function Status:name()
        if self._area.w < 95 then return "" end
        local bookmark = record(self._current.hovered)
        return bookmark and " " .. ui.printable(bookmark.title) or " a  Add bookmark"
    end
    function Status:length()
        return ui.Span(" " .. #self._current.files .. " entries "):style(self:style().alt)
    end
    function Status:perm()
        if self._area.w < 95 then return " s Search · z Jump · g Actions " end
        return " s Search · z Jump · ga Attachments · ~ Help "
    end
    ps.sub("cd", function()
        local path, root = cx.active.current.cwd, Url(os.getenv("BOOKMARKS_VIEW_DIR"))
        if not path:starts_with(root) then
            ya.emit("cd", { tostring(root) })
        elseif state.view_filter and state.view_filter ~= "" then
            state.view_filter = ""
            ya.emit("plugin", { "bookmarks", "refresh" })
        end
    end)
end

return M
