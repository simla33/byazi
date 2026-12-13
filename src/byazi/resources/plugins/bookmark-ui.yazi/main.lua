--- @since 26.9.1
-- Shared native UI conventions for the collection and its detail preview.
local M = {}
local tag_styles = {
    preview = os.getenv("BOOKMARKS_TAG_STYLE_PREVIEW") or "with_bg",
    list = os.getenv("BOOKMARKS_TAG_STYLE_LIST") or "with_bg",
    search = os.getenv("BOOKMARKS_TAG_STYLE_SEARCH") or "no_bg",
}
local inherited_placement = os.getenv("BOOKMARKS_INHERITED_TAGS") or "both"

-- Select presentation objects only; projected assignments remain untouched.
function M.list_tag_objects(tags)
    if inherited_placement ~= "path" then return tags end
    local visible = {}
    for _, tag in ipairs(tags) do
        if tag.inherited ~= true then visible[#visible + 1] = tag end
    end
    return visible
end

function M.header_tag_objects(record)
    local inherited = {}
    if inherited_placement == "list" or not record then return inherited end
    for _, tag in ipairs(record.tags) do
        if tag.inherited == true then inherited[#inherited + 1] = tag end
    end
    return inherited
end

local sites = {
    ["github.com"] = "\u{f09b}", ["gitlab.com"] = "\u{f296}",
    ["codeberg.org"] = "\u{f1d3}", ["bitbucket.org"] = "\u{f171}",
    ["youtube.com"] = "\u{f16a}", ["youtu.be"] = "\u{f16a}",
    ["vimeo.com"] = "\u{f27d}", ["twitch.tv"] = "\u{f1e8}",
    ["reddit.com"] = "\u{f281}", ["stackoverflow.com"] = "\u{f16c}",
    ["stackexchange.com"] = "\u{f16c}", ["wikipedia.org"] = "\u{f266}",
    ["google.com"] = "\u{f1a0}", ["duckduckgo.com"] = "\u{f002}",
    ["bing.com"] = "\u{f002}", ["archive.org"] = "\u{f19c}",
    ["python.org"] = "\u{e73c}", ["rust-lang.org"] = "\u{e7a8}",
    ["go.dev"] = "\u{e724}", ["golang.org"] = "\u{e724}",
    ["npmjs.com"] = "\u{e71e}", ["pypi.org"] = "\u{e73c}",
    ["archlinux.org"] = "\u{f303}", ["kernel.org"] = "\u{f17c}",
    ["debian.org"] = "\u{f306}", ["ubuntu.com"] = "\u{f31b}",
    ["developer.mozilla.org"] = "\u{f269}", ["mozilla.org"] = "\u{f269}",
    ["w3.org"] = "\u{f13b}", ["w3schools.com"] = "\u{f13b}",
    ["docker.com"] = "\u{f308}", ["kubernetes.io"] = "\u{f10fe}",
    ["news.ycombinator.com"] = "\u{f1d4}", ["medium.com"] = "\u{f23a}",
    ["dev.to"] = "\u{e64e}", ["notion.so"] = "\u{e7cb}",
    ["notion.com"] = "\u{e7cb}", ["figma.com"] = "\u{e6b7}",
    ["discord.com"] = "\u{f1ff}", ["discord.gg"] = "\u{f1ff}",
    ["telegram.org"] = "\u{f2c6}", ["t.me"] = "\u{f2c6}",
    ["linkedin.com"] = "\u{f0e1}", ["mastodon.social"] = "\u{f0ac}",
    ["bsky.app"] = "\u{f0ac}", ["x.com"] = "\u{f099}",
    ["twitter.com"] = "\u{f099}", ["spotify.com"] = "\u{f1bc}",
    ["soundcloud.com"] = "\u{f1be}", ["bandcamp.com"] = "\u{f2d5}",
    ["amazon.com"] = "\u{f270}", ["store.steampowered.com"] = "\u{f1b6}",
    ["itch.io"] = "\u{f11b}", ["openai.com"] = "\u{f0e6}",
}

-- Bright Nerd Font type cues, matching the native file manager's categories.
local kinds = {
    folder = { text = "\u{e5ff}", color = "#89B4FA" },
    inheriting_folder = { text = "\u{e5ff}", color = "#A6E3A1" },
    nested_folder = { text = "\u{e5ff}", color = "#CBA6F7" },
    note = { text = "\u{f15c}", color = "#F9E2AF" },
    link = { text = "\u{f0c1}", color = "#89DCEB" },
    code = { text = "\u{f121}", color = "#A6E3A1" },
    video = { text = "\u{f03d}", color = "#FAB387" },
    audio = { text = "\u{f001}", color = "#CBA6F7" },
    image = { text = "\u{f03e}", color = "#94E2D5" },
    pdf = { text = "\u{f1c1}", color = "#F38BA8" },
    archive = { text = "\u{f410}", color = "#F5C2E7" },
    document = { text = "\u{f15c}", color = "#F9E2AF" },
    file = { text = "\u{f15b}", color = "#CDD6F4" },
    social = { text = "\u{f0c0}", color = "#B4BEFE" },
}
local extensions, site_kinds = {}, {}
for kind, names in pairs {
    image = "png jpg jpeg gif webp avif heic bmp tif tiff svg ico",
    video = "mp4 mkv webm mov avi m4v",
    audio = "mp3 flac wav ogg opus m4a aac",
    pdf = "pdf",
    archive = "zip tar gz bz2 xz zst 7z rar",
    document = "txt md markdown rst rtf doc docx odt epub csv xls xlsx ods ppt pptx",
    code = "py lua sh bash zsh js jsx ts tsx rs go c h cpp hpp java rb php html css scss json yaml yml toml xml",
} do
    for extension in names:gmatch("%S+") do extensions[extension] = kind end
end
for kind, hosts in pairs {
    code = "github.com gitlab.com codeberg.org bitbucket.org stackoverflow.com stackexchange.com python.org rust-lang.org go.dev golang.org npmjs.com pypi.org archlinux.org kernel.org debian.org ubuntu.com developer.mozilla.org mozilla.org w3.org w3schools.com docker.com kubernetes.io dev.to",
    video = "youtube.com youtu.be vimeo.com twitch.tv",
    audio = "spotify.com soundcloud.com bandcamp.com",
    document = "wikipedia.org archive.org medium.com notion.so notion.com",
    social = "reddit.com news.ycombinator.com discord.com discord.gg telegram.org t.me linkedin.com mastodon.social bsky.app x.com twitter.com",
} do
    for host in hosts:gmatch("%S+") do site_kinds[host] = kind end
end

local function extension_kind(name)
    return extensions[name:lower():match("%.([%w]+)$")]
end

local function theme_color(style, fallback)
    return style and style:fg() or fallback
end

function M.muted()
    return ui.Style():fg(theme_color(th.status.perm_sep, "gray"))
end

function M.accent()
    return ui.Style():fg(theme_color(th.mgr.find_keyword, "cyan"))
end

function M.label()
    return ui.Style():fg(theme_color(th.mgr.cwd, "white")):bold()
end

local function contrast(hex)
    local function channel(offset)
        local value = tonumber(hex:sub(offset, offset + 1), 16) / 255
        return value <= 0.04045 and value / 12.92 or ((value + 0.055) / 1.055) ^ 2.4
    end
    local luminance = 0.2126 * channel(2) + 0.7152 * channel(4) + 0.0722 * channel(6)
    return (luminance + 0.05) / 0.05 >= 1.05 / (luminance + 0.05) and "#000000" or "#ffffff"
end

local function tag_style(color, filled, row_reversed)
    if filled then
        return ui.Style():fg(contrast(color)):bg(color):bold():reverse(true)
    elseif row_reversed then
        -- Under reverse video, the stored background is the visible foreground.
        return ui.Style():bg(color):reverse()
    end
    return ui.Style():fg(color):reverse(true)
end

function M.badge(tag, full)
    local filled = tag_styles.preview == "with_bg"
    local key = filled and (" " .. tag.key .. " ") or tag.key
    local spans = { ui.Span(key):style(tag_style(tag.color, filled)) }
    if full then
        spans[#spans + 1] = ui.Span(" " .. ui.printable(tag.name))
            :style(ui.Style():fg("reset"):bg("reset"):reverse(true))
    end
    return ui.Line(spans)
end

function M.list_tags(tags, row_style, hovered, surface)
    local compact = surface == "path"
    local filled = tag_styles[compact and "list" or surface or "list"] == "with_bg" or hovered
    local reversed = row_style:raw().reversed
    local spans = {}
    for index, tag in ipairs(tags) do
        if index == 1 and not compact then
            spans[#spans + 1] = filled
                and ui.Span("▐"):style(tag_style(tag.color, false, reversed)) or " "
        end
        spans[#spans + 1] = ui.Span(tag.key):style(tag_style(tag.color, filled, reversed))
        local following = tags[index + 1]
        if not filled then
            if following or not compact then spans[#spans + 1] = " " end
        elseif following then
            -- A shared cell gives each neighbor half a cell of padding, without a gap.
            spans[#spans + 1] = ui.Span("▌"):fg(tag.color):bg(following.color):reverse(true)
        elseif not compact then
            spans[#spans + 1] = ui.Span("▌"):style(tag_style(tag.color, false, reversed))
        end
    end
    return ui.Line(spans)
end

function M.icon(record)
    if record.kind == "folder" then
        if record.inherit_tags == "nested" then return kinds.nested_folder end
        return record.inherit_tags == "direct" and kinds.inheriting_folder or kinds.folder
    end
    if not (record.link or ""):find("%S") then return kinds.note end
    local authority = (record.link or ""):match("^%a[%w+.-]*://([^/%?#]+)") or ""
    local host = (authority:match("@([^@]+)$") or authority):lower():gsub(":%d+$", ""):gsub("^www%.", "")
    while host ~= "" do
        if sites[host] then
            return { text = sites[host], color = kinds[site_kinds[host] or "link"].color }
        end
        host = host:match("^[^.]+%.(.+)$") or ""
    end
    local path = (record.link or ""):match("^%a[%w+.-]*://[^/]+(/[^?#]*)") or ""
    return kinds[extension_kind(path) or "link"]
end

function M.icon_line(record, row_style, hovered)
    local icon = M.icon(record)
    if hovered then return ui.Line(icon.text .. " ") end
    local style = row_style:raw().reversed and ui.Style():bg(icon.color) or ui.Style():fg(icon.color)
    return ui.Line { ui.Span(icon.text):style(style), " " }
end

function M.inheritance_badge(record)
    local marker = record.inherit_tags == "nested" and "++" or record.inherit_tags == "direct" and "+"
    if not marker then return end
    return {
        key = marker,
        color = record.inherit_tags == "nested" and kinds.nested_folder.color or kinds.inheriting_folder.color,
    }
end

function M.folder_badges(record, tags)
    local marker = M.inheritance_badge(record)
    if not marker then return tags end
    local badges = { marker }
    for _, tag in ipairs(tags) do badges[#badges + 1] = tag end
    return badges
end

function M.attachment_icon(attachment)
    if attachment.kind == "directory" then return kinds.folder end
    if attachment.kind == "image" then return kinds.image end
    return kinds[extension_kind(attachment.name or "") or "file"]
end

return M
