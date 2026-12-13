--- @sync entry
--- @since 26.9.1
-- Prefix transitions are synchronous: a queued `pt` cannot outrun its menu.
-- Only a completed action is handed to the async bookmark/clipboard worker.
local M = {}
local visuals = require("bookmark-ui")
local groups = {
    g = { title = "Actions",
        { "d", "Remove attachment", group = "attachment-remove" },
        { "a", "Attachments", run = { "plugin", "bookmarks", "attachments" } },
        { "i", "Capture bookmark from URL", run = { "plugin", "bookmarks", "capture" } },
        { "Y", "Duplicate", run = { "plugin", "bookmarks", "duplicate" } },
        { "I", "Import HTML / archive", run = { "plugin", "bookmarks", "import" } },
        { "E", "Export", group = "export" },
        { "g", "Go to top", run = { "arrow", "top" } },
    },
    open = { title = "Open",
        { "a", "Attachment", group = "attachment-open" },
        { "d", "Description", run = { "plugin", "bookmarks", "description" } },
        { "l", "Link", run = { "plugin", "bookmarks", "open" } },
    },
    tags = { title = "Tags",
        { "a", "Add tag", run = { "plugin", "bookmarks", "tag-add" } },
        { "d", "Delete tag", run = { "plugin", "bookmarks", "tag-delete" } },
        { "e", "Edit tag", run = { "plugin", "bookmarks", "tag-edit" } },
        { "g", "Assign tag", run = { "plugin", "bookmarks", "tag-assign" } },
        { "r", "Remove manual tag", run = { "plugin", "bookmarks", "tag-remove" } },
        { "R", "Remove all manual tags", run = { "plugin", "bookmarks", "tag-clear" } },
    },
    paste = { title = "Paste",
        { "p", "Entries", run = { "plugin", "bookmarks", "paste" } },
        { "a", "Attachments", run = { "plugin", "bookmarks", "field-paste attachments" } },
        { "d", "Description", run = { "plugin", "bookmarks", "field-paste description" } },
        { "D", "Append description", run = { "plugin", "bookmarks", "description-append" } },
        { "t", "Title", run = { "plugin", "bookmarks", "field-paste title" } },
        { "l", "Link", run = { "plugin", "bookmarks", "field-paste link" } },
    },
    copy = { title = "Copy",
        { "y", "Entries", run = { "plugin", "bookmarks", "copy" } },
        { "c", "Location", run = { "plugin", "bookmarks", "field-copy location" } },
        { "a", "Attachment", group = "attachment-copy" },
        { "A", "All attachments", run = { "plugin", "bookmarks", "copy-attachments" } },
        { "d", "Description", run = { "plugin", "bookmarks", "field-copy description" } },
        { "t", "Title", run = { "plugin", "bookmarks", "field-copy title" } },
        { "l", "Link", run = { "plugin", "bookmarks", "field-copy link" } },
    },
    edit = { title = "Edit",
        { "d", "Description", run = { "plugin", "bookmarks", "edit description" } },
        { "t", "Title", run = { "plugin", "bookmarks", "edit title" } },
        { "l", "Link", run = { "plugin", "bookmarks", "edit link" } },
    },
    export = { title = "Export whole library",
        { "h", "Browser HTML (no attachments)", run = { "plugin", "bookmarks", "export html" } },
        { "z", "ZIP archive with attachments", run = { "plugin", "bookmarks", "export archive" } },
    },
    sort = { title = "Sort",
        { "a", "Alphabetical", run = { "sort", "alphabetical", reverse = false } },
        { "A", "Alphabetical, reversed", run = { "sort", "alphabetical", reverse = true } },
        { "n", "Natural title order", run = { "sort", "natural", reverse = false } },
        { "N", "Natural, reversed", run = { "sort", "natural", reverse = true } },
        { "m", "Modified time", run = { "sort", "mtime", reverse = false } },
        { "M", "Modified, reversed", run = { "sort", "mtime", reverse = true } },
        { "r", "Reverse current order", run = { "reverse-sort" } },
    },
}

local function emit(command)
    if command[1] == "reverse-sort" then
        ya.emit("sort", { reverse = not cx.active.pref.sort_reverse })
    elseif command[1] == "toggle-next" then
        ya.emit("toggle", {})
        ya.emit("arrow", { 1 })
    else
        local args = {}
        for key, value in pairs(command) do
            if type(key) == "number" then
                if key > 1 then args[key - 1] = value end
            else
                args[key] = value
            end
        end
        ya.emit(command[1], args)
    end
end

local function register_keys(self)
    for _, rule in pairs(km.mgr.rules:match()) do km.mgr.rules:remove { id = rule.id } end
    if not self.group then
        for _, rule in ipairs(self.bookmark_keys) do km.mgr.rules:insert(#km.mgr.rules + 1, rule) end
        return
    end
    -- While a prefix is open, continuations belong to that menu, not root overrides.
    local seen = {}
    local function add(key)
        if seen[key] then return end
        seen[key] = true
        km.mgr.rules:insert(#km.mgr.rules + 1, {
            on = key, run = "plugin bookmark-menu " .. ya.quote(key),
        })
    end
    for _, rule in ipairs(self.bookmark_keys) do
        add(type(rule.on) == "table" and rule.on[1] or rule.on)
    end
    for _, key in ipairs({ "<Esc>", "<C-[>", "<Enter>", "<Backspace>" }) do add(key) end
    if self.group == "tag-choice" then
        for key in ("abcdefghijklmnopqrstuvwxyz0123456789"):gmatch(".") do add(key) end
        return
    end
    if self.options.numbered then
        for number = 0, 9 do add(tostring(number)) end
        for _, option in ipairs(self.attachment_options) do
            if not option[1]:match("^%d+$") then add(option[1]) end
        end
    else
        for _, option in ipairs(self.options) do add(option[1]) end
    end
end

function M:close()
    self.group = nil
    register_keys(self)
    ui.render()
end


local function numbered_entry(self, key)
    local prefix = self.number_prefix
    if not key:match("^%d$") and key ~= "<Enter>" and key ~= "<Backspace>" then
        for _, option in ipairs(self.attachment_options) do
            if option[1] == key then
                self:close()
                emit(option.run)
                return
            end
        end
    end
    if key == "<Backspace>" then
        prefix = prefix:sub(1, -2)
    elseif key:match("^%d$") then
        prefix = prefix .. key
    elseif key ~= "<Enter>" then
        self.group = nil
        register_keys(self)
        ui.render()
        return
    end
    local options, exact = { title = self.attachment_options.title, numbered = true }, nil
    for _, option in ipairs(self.attachment_options) do
        if option[1]:sub(1, #prefix) == prefix then
            options[#options + 1] = option
            if option[1] == prefix then exact = option end
        end
    end
    if exact and (key == "<Enter>" or #options == 1) then
        self.group = nil
        register_keys(self)
        ui.render()
        emit(exact.run)
        return
    end
    if #options == 0 then
        self.group = nil
    else
        if prefix ~= "" then
            options.title = options.title .. " · " .. prefix ..
                (exact and " (Enter to " .. self.attachment_options.verb .. ")" or "…")
        end
        self.options, self.number_prefix = options, prefix
    end
    if not self.group then register_keys(self) end
    ui.render()
end

local function tag_entry(self, key)
    local prefix = self.tag_prefix
    if key == "<Backspace>" then
        prefix = prefix:sub(1, -2)
    elseif key ~= "<Enter>" then
        if not key:match("^[a-z0-9]$") then self:close(); return end
        prefix = prefix .. key
    end
    local options, exact = { title = "Choose tag" }, nil
    for _, option in ipairs(self.tag_options) do
        if option[1]:sub(1, #prefix) == prefix then
            options[#options + 1] = option
            if option[1] == prefix then exact = option end
        end
    end
    if exact and (key == "<Enter>" or #options == 1) then
        self:close()
        emit(exact.run)
        return
    elseif #options == 0 or key == "<Enter>" then
        self:close()
        return
    end
    if prefix ~= "" then
        options.title = options.title .. " · " .. prefix .. (exact and " (Enter to select)" or "…")
    end
    self.options, self.tag_prefix = options, prefix
    ui.render()
end

function M:setup()
    self.group = nil
    local file = assert(io.open(tostring(Url(os.getenv("YAZI_CONFIG_HOME")):join("bookmark-keymap.json")), "r"))
    self.bookmark_keys = ya.json_decode(file:read("*a"))
    file:close()
    register_keys(self)
    local state = self
    local overlay = { _id = "bookmark-prefix" }
    function overlay:new(area) return setmetatable({ _area = area }, { __index = self }) end
    function overlay:reflow() return {} end
    function overlay:redraw() return state:redraw(self._area) end
    -- Modal children render after preview text/images, unlike Root children.
    Modal:children_add(overlay, 2000)
end


function M:open(name, options)
    options = options or groups[name]
    if name == "g" then
        local hovered = cx.active.current.hovered
        local bookmark = hovered and require("bookmarks").by_path[tostring(hovered.url)]
        if bookmark and bookmark.kind == "folder" then
            options = { title = groups.g.title }
            for _, option in ipairs(groups.g) do options[#options + 1] = option end
            options[#options + 1] = {
                "t", (bookmark.inherit_tags == "direct" and "Disable" or "Enable") .. " tag inheritance",
                run = { "plugin", "bookmarks", "folder-inherit-tags direct" },
            }
            options[#options + 1] = {
                "T", (bookmark.inherit_tags == "nested" and "Disable" or "Enable") .. " nested tag inheritance",
                run = { "plugin", "bookmarks", "folder-inherit-tags nested" },
            }
        end
    end
    if name == "open" then
        local hovered = cx.active.current.hovered
        local bookmark = hovered and require("bookmarks").by_path[tostring(hovered.url)]
        if not bookmark then return end
        if bookmark.kind == "folder" then ya.emit("plugin", { "bookmarks", "enter" }); return end
    end
    if name == "attachment-copy" or name == "attachment-open" or name == "attachment-remove" then
        local hovered = cx.active.current.hovered
        local bookmark = hovered and require("bookmarks").by_path[tostring(hovered.url)]
        if not bookmark or bookmark.kind == "folder" then
            ya.notify { title = "byazi", content = "Select a bookmark to access an attachment.", level = "warn", timeout = 4 }
            return
        end
        local removing = name == "attachment-remove"
        local verb = removing and "remove" or name == "attachment-open" and "open" or "copy"
        local command = removing and "remove-attachments" or verb .. "-attachment"
        local numbers = removing and {} or nil
        options = { title = verb:sub(1, 1):upper() .. verb:sub(2) .. " attachment", numbered = true, verb = verb }
        for _, attachment in ipairs(bookmark.attachments) do
            options[#options + 1] = { tostring(attachment.display_number), attachment.name,
                run = { "plugin", "bookmarks", command .. " " .. bookmark.id .. " " .. attachment.number } }
            if numbers then numbers[#numbers + 1] = tostring(attachment.number) end
        end
        -- gd is immediate for a sole attachment; an optional A suffix must not
        -- fall through to root A and change the bookmark selection.
        if removing and #options <= 1 then self.single_removal = tostring(hovered.url) end
        if #options == 0 then
            ya.notify { title = "byazi", content = "This bookmark has no attachments.", level = "info", timeout = 4 }
            return
        end
        if #options == 1 then
            self.group = nil
            ui.render()
            register_keys(self)
            emit(options[1].run)
            return
        end
        if removing then
            options[#options + 1] = { "A", "All attachments",
                run = { "plugin", "bookmarks", command .. " " .. bookmark.id .. " " .. table.concat(numbers, " ") } }
        end
        self.attachment_options, self.number_prefix = options, ""
    end
    if name == "tag-choice" then self.tag_options, self.tag_prefix = options, "" end
    self.options = options
    self.group = name
    self.origin = tostring(cx.active.current.cwd)
    self.hovered = tostring(cx.active.current.hovered and cx.active.current.hovered.url)
    self.selected = #cx.active.selected
    register_keys(self)
    ui.render()
end

function M:entry(job)
    local key = job.args[1]
    local single_removal = self.single_removal
    self.single_removal = nil
    local hovered = cx.active.current.hovered
    if single_removal and key == "A" and hovered and tostring(hovered.url) == single_removal then return end
    if self.group then
        if self.group == "tag-choice" then tag_entry(self, key); return end
        if self.options.numbered then numbered_entry(self, key); return end
        local group = self.options
        self.group = nil
        register_keys(self)
        for _, option in ipairs(group) do
            if option[1] == key then
                if option.group then self:open(option.group) else ui.render(); emit(option.run) end
                return
            end
        end
        ui.render() -- Escape or an unmatched key cancels without running a command.
    elseif key == "y" or key == "p" or key == "e" or key == "o" then
        self:open(key == "y" and "copy" or key == "p" and "paste" or key == "o" and "open" or "edit")
    elseif key == "g" or key == "t" or key == "," or key == "<C-s>" then
        self:open(key == "t" and "tags" or key == "," and "sort" or key == "<C-s>" and "export" or "g")
    elseif job.args[2] then
        local command = {}
        for name, value in pairs(job.args) do
            if type(name) == "number" then
                if name > 1 then command[name - 1] = value end
            else
                command[name] = value
            end
        end
        emit(command)
    end
end

function M:redraw(area)
    if not self.group then return {} end
    local tab = cx.active
    -- Projection refreshes can reorder the same entry without changing the target.
    if tostring(tab.current.cwd) ~= self.origin
        or tostring(tab.current.hovered and tab.current.hovered.url) ~= self.hovered
        or #tab.selected ~= self.selected then
        self.group = nil
        register_keys(self)
        return {}
    end
    if area.w < 8 or area.h < 5 then return {} end
    local group = self.options
    local cols = group.numbered and 1 or math.max(1, math.min(3, math.floor((area.w - 4) / 30)))
    local rows = math.ceil(#group / cols)
    local height = math.min(rows + 2, area.h - 2)
    local outer = ui.Rect { x = area.x + 1, y = area.bottom - height - 2, w = area.w - 2, h = height }
    local inside = outer:pad(ui.Pad.xy(1, 1))
    local column_width = math.floor(inside.w / cols)
    local widgets = {
        ui.Clear(outer),
        ui.Border(ui.Edge.ALL):area(outer):type(ui.Border.ROUNDED):style(th.mgr.border_style),
        ui.Line(" " .. group.title .. " "):style(th.which.desc)
            :area(ui.Rect { x = outer.x + 2, y = outer.y, w = math.max(0, outer.w - 4), h = 1 }),
    }
    for index, option in ipairs(group) do
        local row, column = math.floor((index - 1) / cols), (index - 1) % cols
        if row >= inside.h then break end
        local line = option.tag and visuals.badge(option.tag, true) or ui.Line {
            ui.Span(" " .. option[1] .. " "):style(th.which.cand),
            ui.Span(th.which.separator):style(th.which.separator_style),
            ui.Span(ui.printable(option[2]) .. (option.group and "…" or "")):style(th.which.desc),
        }
        line:truncate { max = column_width }
        widgets[#widgets + 1] = line:area(ui.Rect {
            x = inside.x + column * column_width, y = inside.y + row, w = column_width, h = 1,
        })
    end
    return widgets
end

return M
