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

    local function is_lock(file)
        if file.cha.is_dir then return false end
        local name = (file.url.name or ""):lower()
        return name:sub(-5) == ".lock" or name:sub(-4) == ".lck"
            or name:sub(1, 2) == ".#"
            or (name:sub(1, 7) == ".~lock." and name:sub(-1) == "#")
    end
    local function folder_for(tab, url)
        if tab.current.cwd == url then return tab.current end
        if tab.parent and tab.parent.cwd == url then return tab.parent end
        return tab:history(url)
    end
    local function tab_for(id)
        for _, tab in ipairs(cx.tabs) do
            if tostring(tab.id.value) == id then return tab end
        end
    end
    local function has_lock(folder)
        for _, file in ipairs(folder.files) do
            if is_lock(file) then return true end
        end
        return false
    end
    local function snapshot(folder)
        local files = {}
        for _, file in ipairs(folder.files) do
            files[#files + 1] = tostring(file.url) .. "\0" .. file.cha:hash(true)
        end
        return table.concat(files, "\0")
    end

    -- Entries.hidden is deliberately not exposed by Yazi. Read real directory
    -- entries so a replacement keeps ordinary dotfiles and filtered-out files,
    -- letting the native hidden/filter/sort preferences partition them again.
    -- Search URLs are virtual recursive result sets, not directory listings:
    -- replacing them would discard results that the plugin cannot observe.
    local pending = {}
    local sanitize
    local apply = ya.sync(function(_, id, path, token, before, after, files, directory)
        local key = id .. "\0" .. path
        local request = pending[key]
        if not request or request.token ~= token then return end
        pending[key] = nil
        local tab = tab_for(id)
        local folder = tab and folder_for(tab, Url(path))
        if not folder then return end
        local loaded, err = folder.stage()
        if not loaded or err then return end
        if before ~= after or snapshot(folder) ~= request.snapshot then
            sanitize(tab, folder)
            return
        end
        if not files or not directory or not has_lock(folder) then return end

        local kept = {}
        for _, file in ipairs(files) do
            if not is_lock(file) then kept[#kept + 1] = file end
        end
        local ticket = ya.id("ft").value
        -- Build all owned operations before emitting any: fs.op consumes its
        -- URL/File arguments, so each operation gets a distinct URL value.
        local start = fs.op("part", { url = Url(path), files = {}, id = ticket })
        local part = #kept > 0 and fs.op("part", { url = Url(path), files = kept, id = ticket })
        local done = fs.op("done", { file = directory, id = ticket })
        -- Part is non-authoritative for selected/yanked files. Native folder
        -- tracing, sorting and filtering remain in charge of cursor and order.
        ya.emit("update_files", { op = start, tab = tab.id })
        if part then ya.emit("update_files", { op = part, tab = tab.id }) end
        ya.emit("update_files", { op = done, tab = tab.id })
    end)
    sanitize = function(tab, folder)
        if not folder or folder.cwd.spec.is_search or not inside(folder.cwd) then return end
        local loaded, err = folder.stage()
        if not loaded or err or not has_lock(folder) then return end
        local id, path = tostring(tab.id.value), tostring(folder.cwd)
        local key = id .. "\0" .. path
        if pending[key] then return end
        local token = tostring(ya.id("ft").value)
        pending[key] = { token = token, snapshot = snapshot(folder) }
        ya.async(function()
            local url = Url(path)
            local before = fs.cha(url, true)
            local files = fs.read_dir(url, { resolve = true })
            local directory = fs.file(url)
            local after = directory and directory.cha
            apply(id, path, token, before and before:hash(true), after and after:hash(true), files, directory)
        end)
    end
    ps.sub("load", function(body)
        local id, path = tostring(body.tab), tostring(body.url)
        pending[id .. "\0" .. path] = nil
        local tab = tab_for(id)
        if tab then sanitize(tab, folder_for(tab, body.url)) end
    end)

    local function panes(tab, visit)
        visit(tab, tab.current)
        visit(tab, tab.parent)
        local hovered = tab.current.hovered
        if hovered and hovered.cha.is_dir then visit(tab, tab:history(hovered.url)) end
    end
    self.sanitize = function() panes(cx.active, sanitize) end
    local function schedule(tab, folder)
        if not folder or folder.cwd.spec.is_search or not inside(folder.cwd) then return end
        local loaded, err = folder.stage()
        if loaded and not err and has_lock(folder)
            and not pending[tostring(tab.id.value) .. "\0" .. tostring(folder.cwd)] then
            ya.emit("plugin", { "byazi-attachments", "sanitize", tab = tab.id })
        end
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
        if inside(self._tab.current.cwd) then
            panes(self._tab, schedule)
            build(self)
        else
            self._children = {}
        end
    end
    local status_name = Status.name
    function Status:name()
        return inside(self._current.cwd) and status_name(self) or ""
    end
end

function M:entry(job)
    if job.args[1] == "sanitize" then return self.sanitize() end
    if job.args[1] == "leave" and cx.active.current.cwd ~= self.root then
        ya.emit("leave", {})
    end
end

return M
