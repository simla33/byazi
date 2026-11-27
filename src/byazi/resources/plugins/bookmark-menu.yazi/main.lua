--- @sync entry
--- @since 26.9.1
-- Prefix transitions are synchronous: a queued `gpt` cannot outrun its menu.
-- Only a completed action is handed to the async bookmark/clipboard worker.
local M = {}
local visuals = require("bookmark-ui")
local groups = {
    g = { title = "Actions",
        { "p", "Paste", group = "paste" }, { "y", "Copy", group = "copy" },
        { "d", "Clear", group = "clear" }, { "e", "Edit", group = "edit" },
        { "a", "Attachments", run = { "plugin", "bookmarks", "attachments" } },
        { "i", "Capture bookmark from URL", run = { "plugin", "bookmarks", "capture" } },
        { "Y", "Duplicate", run = { "plugin", "bookmarks", "duplicate" } },
        { "I", "Import HTML / archive", run = { "plugin", "bookmarks", "import" } },
        { "E", "Export", group = "export" },
        { "g", "Go to top", run = { "arrow", "top" } },
    },
    open = { title = "Open",
        { "a", "Attachments", run = { "plugin", "bookmarks", "attachments" } },
        { "d", "Description", run = { "plugin", "bookmarks", "description" } },
        { "l", "Link", run = { "plugin", "bookmarks", "open" } },
    },
    tags = { title = "Tags",
        { "a", "Add tag", run = { "plugin", "bookmarks", "tag-add" } },
        { "d", "Delete tag", run = { "plugin", "bookmarks", "tag-delete" } },
        { "e", "Edit tag", run = { "plugin", "bookmarks", "tag-edit" } },
        { "g", "Assign tag", run = { "plugin", "bookmarks", "tag-assign" } },
        { "r", "Remove tag", run = { "plugin", "bookmarks", "tag-remove" } },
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
    clear = { title = "Clear",
        { "a", "Attachments", run = { "plugin", "bookmarks", "field-clear attachments" } },
        { "d", "Description", run = { "plugin", "bookmarks", "field-clear description" } },
        { "t", "Title", run = { "plugin", "bookmarks", "field-clear title" } },
        { "l", "Link", run = { "plugin", "bookmarks", "field-clear link" } },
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
    if self.options.numbered then
        for number = 0, 9 do add(tostring(number)) end
    else
        for _, option in ipairs(self.options) do add(option[1]) end
    end
end


local function numbered_entry(self, key)
    local prefix = self.number_prefix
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
    local options, exact = { title = "Copy attachment", numbered = true }, nil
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
            options.title = options.title .. " · " .. prefix .. (exact and " (Enter to copy)" or "…")
        end
        self.options, self.number_prefix = options, prefix
    end
    if not self.group then register_keys(self) end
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
    if name == "open" then
        local hovered = cx.active.current.hovered
        local bookmark = hovered and require("bookmarks").by_path[tostring(hovered.url)]
        if not bookmark then return end
        if bookmark.kind == "folder" then ya.emit("plugin", { "bookmarks", "enter" }); return end
    end
    if name == "attachment-copy" then
        local hovered = cx.active.current.hovered
        local bookmark = hovered and require("bookmarks").by_path[tostring(hovered.url)]
        if not bookmark or bookmark.kind == "folder" then
            ya.notify { title = "byazi", content = "Select a bookmark to copy an attachment.", level = "warn", timeout = 4 }
            return
        end
        options = { title = "Copy attachment", numbered = true }
        for _, attachment in ipairs(bookmark.attachments) do
            options[#options + 1] = { tostring(attachment.number), attachment.name,
                run = { "plugin", "bookmarks", "copy-attachment " .. bookmark.id .. " " .. attachment.number } }
        end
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
        self.attachment_options, self.number_prefix = options, ""
    end
    self.options = options
    self.group = name
    self.origin = tostring(cx.active.current.cwd)
    self.cursor = cx.active.current.cursor
    self.selected = #cx.active.selected
    register_keys(self)
    ui.render()
end

function M:entry(job)
    local key = job.args[1]
    if self.group then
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
    if tostring(tab.current.cwd) ~= self.origin or tab.current.cursor ~= self.cursor or #tab.selected ~= self.selected then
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
