--- @sync entry
--- @since 26.9.1
-- Prefix transitions are synchronous: a queued `gpt` cannot outrun its menu.
-- Only a completed action is handed to the async bookmark/clipboard worker.
local M = {}
local groups = {
    g = { title = "Actions",
        { "p", "Paste", group = "paste" }, { "c", "Copy", group = "copy" },
        { "d", "Clear", group = "clear" }, { "e", "Edit", group = "edit" },
        { "a", "Attachments", run = { "plugin", "bookmarks", "attachments" } },
        { "Y", "Duplicate", run = { "plugin", "bookmarks", "duplicate" } },
        { "I", "Import HTML / archive", run = { "plugin", "bookmarks", "import" } },
        { "E", "Export", group = "export" },
        { "g", "Go to top", run = { "arrow", "top" } },
    },
    tags = { title = "Tags",
        { "a", "Add tag", run = { "plugin", "bookmarks", "tag-add" } },
        { "d", "Delete tag", run = { "plugin", "bookmarks", "tag-delete" } },
        { "e", "Edit tag", run = { "plugin", "bookmarks", "tag-edit" } },
        { "g", "Assign tag", run = { "plugin", "bookmarks", "tag-assign" } },
        { "r", "Remove tag", run = { "plugin", "bookmarks", "tag-remove" } },
    },
    paste = { title = "Paste",
        { "a", "Attachments", run = { "plugin", "bookmarks", "field-paste attachments" } },
        { "d", "Description", run = { "plugin", "bookmarks", "field-paste description" } },
        { "t", "Title", run = { "plugin", "bookmarks", "field-paste title" } },
        { "l", "Link", run = { "plugin", "bookmarks", "field-paste link" } },
    },
    copy = { title = "Copy",
        { "c", "Location", run = { "plugin", "bookmarks", "field-copy location" } },
        { "a", "Attachment by number", run = { "plugin", "bookmarks", "field-copy attachments" } },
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

function M:setup()
    self.group = nil
    local state = self
    local overlay = { _id = "bookmark-prefix" }
    function overlay:new(area) return setmetatable({ _area = area }, { __index = self }) end
    function overlay:reflow() return {} end
    function overlay:redraw() return state:redraw(self._area) end
    -- Modal children render after preview text/images, unlike Root children.
    Modal:children_add(overlay, 2000)
end

function M:open(name)
    self.group = name
    self.origin = tostring(cx.active.current.cwd)
    self.cursor = cx.active.current.cursor
    self.selected = #cx.active.selected
    ui.render()
end

function M:entry(job)
    local key = job.args[1]
    if self.group then
        local group = groups[self.group]
        self.group = nil
        for _, option in ipairs(group) do
            if option[1] == key then
                if option.group then self:open(option.group) else ui.render(); emit(option.run) end
                return
            end
        end
        ui.render() -- Escape or an unmatched key cancels without running a command.
    elseif key == "c" or key == "e" then
        self:open(key == "c" and "copy" or "edit")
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
        return {}
    end
    if area.w < 8 or area.h < 5 then return {} end
    local group = groups[self.group]
    local cols = math.max(1, math.min(3, math.floor((area.w - 4) / 30)))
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
        local line = ui.Line {
            ui.Span(" " .. option[1] .. " "):style(th.which.cand),
            ui.Span(th.which.separator):style(th.which.separator_style),
            ui.Span(option[2] .. (option.group and "…" or "")):style(th.which.desc),
        }
        line:truncate { max = column_width }
        widgets[#widgets + 1] = line:area(ui.Rect {
            x = inside.x + column * column_width, y = inside.y + row, w = column_width, h = 1,
        })
    end
    return widgets
end

return M
