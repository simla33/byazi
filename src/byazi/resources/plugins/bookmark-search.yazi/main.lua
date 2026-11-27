--- @sync entry
--- @since 26.9.1
-- Native input owns editing and the cursor; storage owns matching and facets.
local M = {}
local visuals = require("bookmark-ui")

local function editor(value)
    return ui.Input { value = value, realtime = true, obscure = false }:focus(true)
end

function M:open(tags, include_attachments)
    self.tags, self.by_key, self.selected, self.assigned = tags, {}, {}, {}
    for _, tag in ipairs(tags) do self.by_key[tag.key] = tag end
    self.include_attachments = include_attachments
    self.rows, self.cursor, self.top, self.move_pending = {}, 0, 1, 0
    self.query, self.value, self.error, self.submit_pending = nil, "", nil, false
    self.input = editor("")
    self:changed("")
end

function M:consume(value)
    local original = value
    while true do
        local key, rest = value:match("^([a-z0-9]) +(.*)$")
        local tag = key and self.by_key[key]
        if not tag then break end
        if not self.assigned[tag.id] then
            self.selected[#self.selected + 1] = tag
            self.assigned[tag.id] = true
        end
        value = rest
    end
    if value ~= original then self.input = editor(value) end
    return value
end

function M:changed(value)
    self.value = self:consume(value)
    local keys = {}
    for _, tag in ipairs(self.selected) do keys[#keys + 1] = tag.key end
    local query = (#keys > 0 and table.concat(keys, " ") .. " " or "") .. self.value
    if query ~= self.query then
        self.query, self.pending, self.error, self.submit_pending = query, true, nil, false
        self.revision = (self.revision or 0) + 1
        ya.emit("plugin", { "bookmarks", "search-update " .. self.revision })
    end
    ui.render()
end

function M:request(revision)
    if self.input and revision == self.revision then
        return { action = "search", query = self.query, include_attachments = self.include_attachments }
    end
end

function M:update(revision, response)
    if not self.input or revision ~= self.revision then return end
    self.pending, self.rows = false, {}
    if not response then
        self.error, self.submit_pending = "Search failed. Edit the query to try again.", false
        ui.render()
        return
    end
    for _, tag in ipairs(response.tags) do
        self.rows[#self.rows + 1] = { kind = "tag", tag = tag }
    end
    self.cursor = #response.results > 0 and #self.rows + 1 or (#self.rows > 0 and 1 or 0)
    for _, record in ipairs(response.results) do
        self.rows[#self.rows + 1] = { kind = "bookmark", record = record }
    end
    self.count, self.top = #response.results, 1
    if #self.rows > 0 then
        self.cursor = (self.cursor - 1 + self.move_pending) % #self.rows + 1
    end
    self.move_pending = 0
    if self.submit_pending then
        self.submit_pending = false
        self:choose()
    end
    ui.render()
end

function M:close()
    self.input, self.submit_pending = nil, false
    self.revision = (self.revision or 0) + 1
    ui.render()
end

function M:choose()
    if self.pending then
        self.submit_pending = true
        self.input = editor(self.value)
        ui.render()
        return
    end
    local row = self.rows[self.cursor]
    if not row then
        self.input = editor(self.value)
        ui.render()
    elseif row.kind == "tag" then
        if not self.assigned[row.tag.id] then
            self.selected[#self.selected + 1] = row.tag
            self.assigned[row.tag.id] = true
        end
        self.input = editor(self.value)
        self:changed(self.value)
    else
        self:close()
        ya.emit("plugin", { "bookmarks", "search-select " .. row.record.id })
    end
end

function M:entry(job)
    local action = job.args[1]
    if not self.input then
        if action == "cancel" then
            ya.emit("input:escape", {})
        elseif action == "backspace" then
            require("bookmark-create"):entry(job)
        elseif job.args[2] == "history" then
            ya.emit("input:recall", { action == "prev" and -1 or 1 })
        end
        return
    end
    if action == "cancel" then
        self:close()
        ya.emit("input:close", {})
    elseif action == "backspace" then
        if cx.input.alt and cx.input.alt.value == "" and #self.selected > 0 then
            self.assigned[table.remove(self.selected).id] = nil
            self:changed("")
        else
            ya.emit("input:backspace", {})
        end
    elseif action == "prev" or action == "next" then
        local delta = action == "prev" and -1 or 1
        if self.pending then
            self.move_pending = self.move_pending + delta
        elseif #self.rows > 0 then
            self.cursor = (self.cursor - 1 + delta) % #self.rows + 1
        end
        ui.render()
    end
end

function M:setup()
    local state = self
    local overlay = { _id = "bookmark-search" }
    function overlay:new(area) return setmetatable({ _area = area }, { __index = self }) end
    function overlay:reflow() return {} end
    function overlay:redraw() return state:redraw(self._area) end
    Modal:children_add(overlay, 2200)
    local progress_redraw = Progress.redraw
    function Progress:redraw()
        local widgets = progress_redraw(self)
        if state.input then
            widgets[#widgets + 1] = state.input
            local tag = state.by_key[state.value]
            if tag and state.input_area then
                widgets[#widgets + 1] = ui.Line { ui.Span(tag.key):fg(tag.color):bold() }
                    :area(ui.Rect { x = state.input_area.x, y = state.input_area.y, w = 1, h = 1 })
            end
        end
        return widgets
    end
    ps.sub("input", function(event)
        if not state.input then return end
        if event.type == "type" then
            state:changed(cx.input.alt and cx.input.alt.value or event.value)
        elseif event.type == "submit" then
            state:changed(event.value)
            state:choose()
        elseif event.type == "cancel" then
            state:close()
        end
    end)
end

function M:redraw(area)
    if not self.input or area.w < 16 or area.h < 8 then return {} end
    local outer = ui.Rect { x = area.x + 1, y = area.y + 1, w = area.w - 2, h = area.h - 2 }
    local inside = outer:pad(ui.Pad.xy(1, 1))
    local title = self.include_attachments and "Search descriptions and attachments" or "Search bookmarks"
    local count = self.pending and "Searching…" or tostring(self.count or 0) .. (self.count == 1 and " result" or " results")
    local widgets = {
        ui.Clear(outer),
        ui.Border(ui.Edge.ALL):area(outer):type(ui.Border.ROUNDED):style(th.input.border),
        ui.Line(" " .. title .. " · " .. count .. " "):style(th.input.title)
            :area(ui.Rect { x = outer.x + 1, y = outer.y, w = inside.w, h = 1 }),
        ui.Line("Search > "):style(th.input.title)
            :area(ui.Rect { x = inside.x, y = inside.y, w = math.min(9, inside.w), h = 1 }),
        ui.Line(" ↑↓/Tab choose · Enter open · Esc cancel "):style(th.which.desc)
            :area(ui.Rect { x = outer.x + 1, y = outer.bottom - 1, w = inside.w, h = 1 }),
    }
    local chips = {}
    for _, tag in ipairs(self.selected) do
        chips[#chips + 1] = ui.Span(tag.key):fg(tag.color):bold()
        chips[#chips + 1] = " "
    end
    local prefix_width = math.min(#self.selected * 2, math.max(0, inside.w - 17))
    widgets[#widgets + 1] = ui.Line(chips):truncate { max = prefix_width }
        :area(ui.Rect { x = inside.x + 9, y = inside.y, w = prefix_width, h = 1 })
    local input_area = ui.Rect {
        x = inside.x + 9 + prefix_width, y = inside.y,
        w = math.max(1, inside.w - 9 - prefix_width), h = 1,
    }
    self.input_area = input_area
    widgets[#widgets + 1] = self.input:area(input_area)
    -- A final standalone shortcut is live, but stays editable: typing 'linux'
    -- must turn the provisional 'l' back into ordinary search text.
    local provisional = self.by_key[self.value]
    if provisional then
        widgets[#widgets + 1] = ui.Line { ui.Span(provisional.key):fg(provisional.color):bold() }
            :area(ui.Rect { x = input_area.x, y = input_area.y, w = 1, h = 1 })
    end
    local height = inside.h - 3
    self.top = math.max(1, math.min(self.top, #self.rows - height + 1))
    if self.cursor > 0 then
        if self.cursor < self.top then self.top = self.cursor end
        if self.cursor >= self.top + height then self.top = self.cursor - height + 1 end
    end
    if #self.rows == 0 then
        widgets[#widgets + 1] = ui.Line(self.error or (self.pending and "Searching…" or "No matches"))
            :style(visuals.muted()):area(ui.Rect { x = inside.x, y = inside.y + 2, w = inside.w, h = 1 })
    end
    for index = self.top, math.min(#self.rows, self.top + height - 1) do
        local row = self.rows[index]
        local style = index == self.cursor and th.indicator.current or ui.Style()
        local tags = row.kind == "tag" and { row.tag } or row.record.tags
        local label = row.kind == "tag" and row.tag.name or row.record.title
        local spans = {}
        if #tags > 0 then
            spans[#spans + 1] = visuals.list_tags(tags, style, false, "search")
            spans[#spans + 1] = " "
        end
        spans[#spans + 1] = ui.printable(label ~= "" and label or "(untitled)")
        widgets[#widgets + 1] = ui.Line(spans):style(style):truncate { max = inside.w }
            :area(ui.Rect { x = inside.x, y = inside.y + 2 + index - self.top, w = inside.w, h = 1 })
    end
    return widgets
end

return M
