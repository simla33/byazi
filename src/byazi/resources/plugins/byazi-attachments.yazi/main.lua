--- @sync entry
--- @since 26.9.1
local M = {}

function M:setup()
    local root = Url(os.getenv("BYAZI_ATTACHMENT_ROOT"))
    local title = ui.printable(os.getenv("BYAZI_ATTACHMENT_TITLE")) .. "'s attachments"
    local previous = {}
    self.root = root

    local function local_url(url)
        return url.spec.is_search and Url(url.path) or url
    end
    local function inside(url) return local_url(url):starts_with(root) end
    local function relative(url)
        local path = local_url(url):strip_prefix(root)
        return path and ui.printable(tostring(path)) or ""
    end
    local function confine()
        local tab = cx.active
        local id = tostring(tab.id)
        local cwd = tab.current.cwd
        if not inside(cwd) then
            ya.emit("cd", { tostring(previous[id] or root) })
            ya.notify { title = "Attachments", content = "Stay inside this bookmark's attachments.",
                level = "warn", timeout = 3 }
            return
        end
        previous[id] = cwd
    end
    ps.sub("cd", confine)
    ps.sub("tab", confine)

    -- Stop ordinary parent navigation before it leaves the root. The cd guard
    -- also covers plugin jumps, history, interactive cd, and new tabs.
    for _, rule in pairs(km.mgr.rules:match()) do
        local commands, changed = {}, false
        for _, action in ipairs(rule.run) do
            if action.cmd.name == "leave" then
                commands[#commands + 1] = "plugin byazi-attachments leave"
                changed = true
            else
                commands[#commands + 1] = action
            end
        end
        if changed then km.mgr.rules:update({ id = rule.id }, { run = commands }) end
    end

    function Header:cwd()
        local path = inside(self._current.cwd) and relative(self._current.cwd) or ""
        local label = title .. (path ~= "" and " / " .. path or "") .. self:flags()
        return ui.Span(ui.truncate(label, { max = math.max(0, self._area.w - self._right_width) }))
            :style(th.mgr.cwd)
    end

    function Tabs:redraw()
        if self.height() < 1 then return {} end
        local style = self:style()
        local lines = { ui.Line(th.tabs.sep_outer.open):fg(style.inactive:bg()) }
        local position = lines[1]:width()
        local width = math.floor(self:inner_width() / #cx.tabs)
        for index = 1, #cx.tabs do
            local tab = cx.tabs[index]
            local cwd = tab.current.cwd
            local path = inside(cwd) and relative(cwd) or ""
            local name = tab.name ~= cwd.name and ui.printable(tab.name)
                or (path ~= "" and path or "Attachments")
            local label = ui.truncate(string.format(" %d %s ", index, name), { max = width })
            if index == cx.tabs.idx then
                lines[#lines + 1] = ui.Line {
                    ui.Span(th.tabs.sep_inner.open):fg(style.active:bg()):bg(style.inactive:bg()),
                    ui.Span(label):style(style.active),
                    ui.Span(th.tabs.sep_inner.close):fg(style.active:bg()):bg(style.inactive:bg()),
                }
            else
                lines[#lines + 1] = ui.Line(label):style(style.inactive)
            end
            self._offsets[index], position = position, position + lines[#lines]:width()
        end
        lines[#lines + 1] = ui.Line(th.tabs.sep_outer.close):fg(style.inactive:bg())
        return ui.Line(lines):area(self._area)
    end

    -- A redirected jump must not expose the outside folder while its queued
    -- correction is processed, even if a redraw occurs between those events.
    local build = Tab.build
    function Tab:build()
        if inside(self._tab.current.cwd) then build(self) else self._children = {} end
    end
    local status_name = Status.name
    function Status:name()
        return inside(self._current.cwd) and status_name(self) or ""
    end
end

function M:entry(job)
    if job.args[1] == "leave" and cx.active.current.cwd ~= self.root then
        ya.emit("leave", {})
    end
end

return M
