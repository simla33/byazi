--- @since 26.9.1
-- Native text and a single image surface: labels occupy a separate gutter so
-- Kitty's Unicode image placeholders never overwrite Yazi's text widgets.
-- Renderer contract is documented in byazi.render.
local M = {}
local MAX_PROJECTION = 16 * 1024 * 1024

local function absolute_path(path)
	if type(path) ~= "string" or path:find("%z") then return false end
	local ok, url = pcall(Url, path)
	return ok and url.spec.is_regular and url.is_absolute
end

local function clean(value)
	if type(value) ~= "string" then
		return "[invalid text]"
	end
	return value:gsub("\r\n", "\n"):gsub("\r", "\n"):gsub("[%z\1-\8\11\12\14-\31\127]", "?")
end

local function wrapped(value, width, style)
	local lines = ui.lines(clean(value), { ansi = false, tab_size = 4, wrap = ui.Wrap.YES, width = width })
	if #lines == 0 then
		lines[1] = ui.Line("")
	end
	if style then
		for i, line in ipairs(lines) do
			lines[i] = line:style(style)
		end
	end
	return lines
end

local function read_record(url)
	-- 26.9.1 has no fs.read(): its native replacement is fs.access + Fd:read.
	local fd, err = fs.access():read(true):open(url)
	if not fd then
		return nil, "Cannot read bookmark: " .. tostring(err)
	end
	local chunks, size = {}, 0
	while true do
		local chunk, read_error = fd:read(65536)
		if not chunk then
			ya.drop(fd)
			return nil, "Cannot read bookmark: " .. tostring(read_error)
		end
		if #chunk == 0 then
			break
		end
		size = size + #chunk
		if size > MAX_PROJECTION then
			ya.drop(fd)
			return nil, "Bookmark projection exceeds 16 MiB"
		end
		chunks[#chunks + 1] = chunk
	end
	ya.drop(fd)
	local record, decode_error = ya.json_decode(table.concat(chunks))
	if type(record) ~= "table" or type(record.title) ~= "string" then
		return nil, "Invalid bookmark projection: " .. tostring(decode_error or "missing title or object")
	end
	return record
end

local function layout(record, area)
	local style = require("bookmark-ui")
	local doc = { lines = {}, images = {}, height = 0 }
	local normal = ui.Style()
	local muted = style.muted()
	local error_style = ui.Style():fg("red")
	local inset = area.w >= 24 and 1 or 0
	local width = math.max(1, area.w - inset * 2)
	local function put(line, row, x, columns)
		doc.lines[#doc.lines + 1] = {
			row = row, line = line, x = inset + (x or 0),
			width = math.min(columns or width, math.max(1, line:width())),
		}
	end
	local function add(value, text_style, columns, x)
		for _, line in ipairs(wrapped(value, columns or width, text_style)) do
			put(line, doc.height, x, columns)
			doc.height = doc.height + 1
		end
	end
	local function caption(name, count, gap)
		doc.height = doc.height + (gap or 1)
		add(name .. (count and "  " .. count or ""), style.label())
	end
	local function field(name, value, text_style, empty)
		caption(name)
		add(value == "" and empty or value, value == "" and muted or text_style)
	end
	local function attachment_lines(attachment, columns)
		local icon = style.attachment_icon(attachment)
		local prefix = ui.Line { string.format("%d. ", attachment.number), ui.Span(icon.text):fg(icon.color), " " }
		local prefix_width = prefix:width()
		local suffix = attachment.kind == "directory" and "/" or ""
		if columns < prefix_width + 2 then
			return wrapped(string.format("%d. %s%s", attachment.number, clean(attachment.name), suffix), columns, normal)
		end
		local lines = wrapped(clean(attachment.name) .. suffix, columns - prefix_width, normal)
		for index, line in ipairs(lines) do
			lines[index] = ui.Line { index == 1 and prefix or string.rep(" ", prefix_width), line }
		end
		return lines
	end

	-- The title leads; tags belong to it rather than becoming a second section.
	local icon = style.icon(record)
	local mark = ui.Line(ui.Span(icon.text):fg(icon.color))
	local title_x = width >= 8 and mark:width() + 1 or 0
	if title_x > 0 then put(mark, doc.height, 0, title_x) end
	add(record.title == "" and "(untitled)" or record.title, ui.Style():bold(), width - title_x, title_x)
	if type(record.tags) ~= "table" then
		add("[invalid tags]", error_style)
	elseif #record.tags == 0 then
		add("No tags", muted)
	else
		local used = 0
		local function flush()
			if used > 0 then doc.height, used = doc.height + 1, 0 end
		end
		for _, tag in ipairs(record.tags) do
			if type(tag) ~= "table" or type(tag.key) ~= "string" or type(tag.name) ~= "string"
				or type(tag.color) ~= "string" or not tag.color:match("^#%x%x%x%x%x%x$")
			then
				flush()
				add("[invalid tag]", error_style)
			else
				local safe_tag = { key = clean(tag.key), name = clean(tag.name), color = tag.color }
				local badge = ui.Line(style.badge(safe_tag, true))
				local cells = badge:width()
				if cells <= width then
					local gap = used > 0 and 2 or 0
					if used + gap + cells > width then flush(); gap = 0 end
					put(badge, doc.height, used + gap, cells)
					used = used + gap + cells
				else
					flush()
					local key = ui.Line(style.badge(safe_tag, false))
					local key_width = key:width()
					if width >= key_width + 3 then
						put(key, doc.height, 0, key_width)
						add(safe_tag.name, normal, width - key_width - 1, key_width + 1)
					else
						put(key, doc.height)
						doc.height = doc.height + 1
						add(safe_tag.name, normal)
					end
				end
			end
		end
		flush()
	end
	field("Link", record.link, style.accent():underline(), "No link")
	caption("Description")
	local description = wrapped(record.description == "" and "No description" or record.description,
		width, record.description == "" and muted or normal)
	for index = 1, math.min(10, #description) do
		local line = description[index]
		if index == 10 and #description > 10 then
			line:truncate { max = width - 1 }
			line = ui.Line { line, ui.Span("…"):style(muted) }
		end
		put(line, doc.height)
		doc.height = doc.height + 1
	end

	local images, files, numbers, problems = {}, {}, {}, {}
	if type(record.attachments) ~= "table" then
		problems[1] = "Invalid attachment list"
	else
		for index, attachment in ipairs(record.attachments) do
			if type(attachment) ~= "table" then
				problems[#problems + 1] = "Invalid attachment at position " .. index
			else
				local number = attachment.number
				if type(number) ~= "number" or number % 1 ~= 0 or number < 1 or number > 9007199254740991 or numbers[number] then
					problems[#problems + 1] = "Invalid or duplicate stable number: " .. clean(attachment.name)
				else
					numbers[number] = true
					local target = attachment.kind == "image" and images or files
					target[#target + 1] = attachment
				end
			end
		end
	end
	local function ascending(a, b) return a.number < b.number end
	table.sort(images, ascending)
	table.sort(files, ascending)
	caption("Images", #images, 2)
	if #images == 0 then add("No images", muted) end
	for _, problem in ipairs(problems) do add(problem, error_style) end
	local cw, ch = rt.term.cell_size()
	doc.cell_width, doc.cell_height = cw or 8, ch or 16
	local gutter = math.min(26, math.max(8, math.floor(width * 0.4)))
	local max_columns = math.floor(rt.preview.max_width / doc.cell_width)
	doc.image_x = inset + gutter + 1
	doc.image_width = math.min(width - gutter - 1, max_columns)
	local graphics = width >= 18 and doc.image_width > 0
	for index, attachment in ipairs(images) do
		if index > 1 then doc.height = doc.height + 1 end
		local caption_lines = attachment_lines(attachment, graphics and gutter or width)
		local top = doc.height
		local rows = graphics and math.max(#caption_lines + 2, math.min(12, math.max(4, math.floor(area.h * 0.4))))
			or #caption_lines
		for i, line in ipairs(caption_lines) do
			put(line, top + i - 1, 0, graphics and gutter or width)
		end
		if graphics then
			doc.images[#doc.images + 1] = {
				number = attachment.number, path = attachment.path, top = top, rows = rows,
				caption_rows = #caption_lines, gutter = gutter, x = inset,
			}
		end
		doc.height = top + rows
	end
	if #images > 0 and not graphics then
		add("Widen the preview to display images.", muted)
	end
	caption("Files", #files)
	if #files == 0 then add("No files", muted) end
	for _, attachment in ipairs(files) do
		local valid_path = absolute_path(attachment.path)
		local info, stat_error
		if valid_path then
			info, stat_error = fs.cha(Url(attachment.path), false)
		end
		for _, line in ipairs(attachment_lines(attachment, width)) do
			put(line, doc.height)
			doc.height = doc.height + 1
		end
		if attachment.kind ~= "file" and attachment.kind ~= "directory" then
			add("[invalid attachment kind]", error_style)
		end
		if not info then
			add("Unavailable: " .. (valid_path and tostring(stat_error) or "invalid attachment path"), error_style)
		end
	end
	return doc
end

local function render_images(job, doc, skip, widgets)
	if #doc.images == 0 then return end
	local first, last = job.area.h, 0
	local visible, blocks, errors = {}, {}, {}
	for _, image in ipairs(doc.images) do
		local top = image.top - skip
		local bottom = top + image.rows
		if top < job.area.h and bottom > 0 then
			visible[#visible + 1] = image
			first, last = math.min(first, math.max(0, top)), math.max(last, math.min(job.area.h, bottom))
		end
	end
	if #visible == 0 then return end
	local function message(image, text, failed)
		local row = math.max(0, image.top + image.caption_rows - skip)
		local bottom = math.min(job.area.h, image.top + image.rows - skip)
		local prefix = string.format("%d. ", image.number) .. (failed and "Error: " or "")
		local lines = wrapped(prefix .. text, image.gutter,
			failed and ui.Style():fg("red") or require("bookmark-ui").muted())
		for i = 1, math.min(#lines, bottom - row) do
			widgets[#widgets + 1] = lines[i]:area(ui.Rect {
				x = job.area.x + image.x, y = job.area.y + row + i - 1, w = image.gutter, h = 1,
			})
		end
	end
	for _, image in ipairs(visible) do
		if not absolute_path(image.path) then
			errors[image.number] = "Invalid image path"
		else
			blocks[#blocks + 1] = { number = image.number, path = image.path, top = image.top - skip - first, rows = image.rows }
		end
		if image.top + image.caption_rows <= skip then
			message(image, "(continued)", false)
		end
	end
	local helper = os.getenv("BOOKMARKS_RENDERER")
	local failure, response
	if not helper or helper == "" then
		failure = "BOOKMARKS_RENDERER is not set"
	elseif #blocks > 0 then
		local request = ya.json_encode {
			width = doc.image_width, height = last - first,
			cell_width = doc.cell_width, cell_height = doc.cell_height,
			max_width = rt.preview.max_width, max_height = rt.preview.max_height, images = blocks,
		}
		local output, command_error = Command(os.getenv("BOOKMARKS_PYTHON")):arg({ "-m", helper, "render", request }):output()
		if not output then
			failure = tostring(command_error)
		else
			local decoded, decode_error = ya.json_decode(output.stdout)
			if type(decoded) ~= "table" then
				failure = "Renderer returned invalid JSON: " .. tostring(decode_error)
			elseif not output.status.success or decoded.error then
				failure = decoded.error or clean(output.stderr)
			else
				response = decoded
			end
		end
	end
	if response then
		for _, item in ipairs(response.errors or {}) do errors[item.number] = item.error end
		if type(response.path) == "string" then
			local _, image_error = ya.image_show(Url(response.path), ui.Rect {
				x = job.area.x + doc.image_x, y = job.area.y + first, w = doc.image_width, h = last - first,
			})
			if image_error then failure = "Image display unavailable: " .. tostring(image_error) end
		end
	end
	for _, image in ipairs(visible) do
		if errors[image.number] or failure then
			message(image, clean(errors[image.number] or failure), true)
		end
	end
end

function M:peek(job)
	if job.area.w < 1 or job.area.h < 1 then return end
	local record, err = read_record(job.file.url)
	local doc
	if record then
		doc = layout(record, job.area)
	else
		doc = { lines = {}, images = {}, height = 0 }
		for _, line in ipairs(wrapped(err, job.area.w, ui.Style():fg("red"))) do
			doc.lines[#doc.lines + 1] = { row = doc.height, line = line, x = 0, width = job.area.w }
			doc.height = doc.height + 1
		end
	end
	local bound = math.max(0, doc.height - job.area.h)
	if job.skip > bound then
		ya.emit("peek", { bound, only_if = job.file.url, upper_bound = true })
		return
	end
	local widgets = {}
	for _, item in ipairs(doc.lines) do
		local y = item.row - job.skip
		if y >= 0 and y < job.area.h then
			widgets[#widgets + 1] = item.line:area(ui.Rect {
				x = job.area.x + item.x, y = job.area.y + y, w = item.width, h = 1,
			})
		end
	end
	render_images(job, doc, job.skip, widgets)
	ya.preview_widget(job, widgets)
end

function M:seek(job)
	-- Match the pinned 26.9.1 code previewer; skip measures whole-document rows.
	require("code"):seek(job)
end

return M
