--- @sync entry
--- @since 26.9.1
-- Native input owns text editing/cursor/scrolling; recognized prefixes become
-- colored tokens beside it. No terminal escapes or second input implementation.
local M = {}

local function editor(value)
    return ui.Input { value = value, realtime = true, obscure = false }:focus(true)
end

function M:open(tags, parent)
    self.tags, self.by_key, self.selected, self.assigned = tags, {}, {}, {}
    for _, tag in ipairs(tags) do self.by_key[tag.key] = tag end
    self.parent, self.input = parent, editor("")
    ui.render()
end

function M:consume(value)
    local original = value
    while true do
        local key, rest = value:match("^([a-z0-9]+)%s+(.*)$")
        local tag = key and self.by_key[key]
        if not tag then break end
        if not self.assigned[tag.id] then
            self.selected[#self.selected + 1] = tag.id
            self.assigned[tag.id] = true
        end
        value = rest
    end
    if value ~= original then self.input = editor(value) end
    return value
end

function M:setup()
    local state = self
    local overlay = { _id = "bookmark-create" }
    function overlay:new(area) return setmetatable({ _area = area }, { __index = self }) end
    function overlay:reflow() return {} end
    function overlay:redraw() return state:redraw(self._area) end
    Modal:children_add(overlay, 2100)
    local progress_redraw = Progress.redraw
    function Progress:redraw()
        local widgets = progress_redraw(self)
        -- Yazi clears alternate-input focus on every component render, including
        -- notification/task partial redraws. Keep this same native input focused.
        if state.input then widgets[#widgets + 1] = state.input end
        return widgets
    end
    ps.sub("input", function(event)
        if not state.input then return end
        if event.type == "type" then
            -- Read the latest input, not an older queued keystroke snapshot.
            state:consume(cx.input.alt and cx.input.alt.value or event.value)
        elseif event.type == "submit" then
            local title = state:consume(event.value)
            local draft = { title = title, parent = state.parent }
            if #state.selected > 0 then draft.tags = state.selected end
            state.input = nil
            ya.emit("plugin", { "bookmarks", "new-submit " .. ya.quote(ya.json_encode(draft)) })
        elseif event.type == "cancel" then
            state.input = nil
        end
        ui.render()
    end)
end

function M:entry(job)
    if job.args[1] ~= "backspace" then return end
    if self.input and cx.input.alt and cx.input.alt.value == "" and #self.selected > 0 then
        self.assigned[table.remove(self.selected)] = nil
        ui.render()
    else
        ya.emit("input:backspace", {})
    end
end

function M:redraw(area)
    if not self.input or area.w < 4 or area.h < 3 then return {} end
    local width = math.min(76, area.w)
    local outer = ui.Rect {
        x = area.x + math.floor((area.w - width) / 2),
        y = area.y + math.floor((area.h - 3) / 2), w = width, h = 3,
    }
    local inside = outer:pad(ui.Pad.xy(1, 1))
    local spans = {}
    -- Definitions arrive alphabetically sorted, as on every other tag surface.
    for _, tag in ipairs(self.tags) do
        if self.assigned[tag.id] then
            spans[#spans + 1] = ui.Span(tag.key):fg(tag.color):bold()
            spans[#spans + 1] = " "
        end
    end
    local prefix = ui.Line(spans)
    local prefix_width = math.min(prefix:width(), math.max(0, inside.w - 8))
    prefix:truncate { max = prefix_width }
    local widgets = {
        ui.Clear(outer),
        ui.Border(ui.Edge.ALL):area(outer):type(ui.Border.ROUNDED):style(th.input.border),
        ui.Line(" Name — tag key + space; folder/ "):style(th.input.title)
            :area(ui.Rect { x = outer.x + 1, y = outer.y, w = inside.w, h = 1 }),
        prefix:area(ui.Rect { x = inside.x, y = inside.y, w = prefix_width, h = 1 }),
        self.input:area(ui.Rect {
            x = inside.x + prefix_width, y = inside.y, w = inside.w - prefix_width, h = 1,
        }),
    }
    if #self.selected > 0 then
        widgets[#widgets + 1] = ui.Line(" Backspace on empty title removes a tag "):style(th.input.title)
            :area(ui.Rect { x = outer.x + 1, y = outer.bottom - 1, w = inside.w, h = 1 })
    end
    return widgets
end

return M
