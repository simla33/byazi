"""Bounded Netscape bookmark interchange, without fetching or executing HTML.

Interoperability/accounting follows the design of https://github.com/bopeng95/bm
(internal/netscape/{parse,render,report}.go), extended for this library's metadata.
DT is deliberately not a nesting signal: only DL establishes hierarchy.
"""
from __future__ import annotations

import codecs
from html import escape
from html.parser import HTMLParser
import math
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

MAX_IMPORT_BYTES = 32 << 20
MAX_TOKEN_BYTES = 1 << 20
MAX_DEPTH = 100
MAX_ENTRIES = 20_000
_CHUNK = 64 << 10
_DOCTYPE = re.compile(r"\A\s*<!doctype[ \t\r\n]+netscape-bookmark-file-1[ \t\r\n]*>", re.I)
_STRUCTURAL = frozenset({"dl", "dt", "dd", "h3", "a"})
_HEADER = ('<!DOCTYPE NETSCAPE-Bookmark-file-1>\n'
           '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">\n'
           '<TITLE>Bookmarks</TITLE>\n<H1>Bookmarks</H1>\n')


class TransferError(ValueError):
    """A readable I/O, encoding, format, or structural-limit failure."""


def _report():
    return dict(bookmarks=0, folders=0, skipped=[], renamed=0, merged=0,
                warnings=[], attachments=0, omitted_tag_names=0, rounded_timestamps=0)


def _safe(value):
    # Do not truncate: callers need complete counts and complete, safe details.
    return "".join(char for char in str(value)
                   if not unicodedata.category(char).startswith("C"))


def _skip(report, kind, title, link, reason):
    report["skipped"].append(dict(kind=kind, title=_safe(title), link=_safe(link),
                                  reason=_safe(reason)))


def _warning(report, message):
    report["warnings"].append(_safe(message))


def _text(value, report, field):
    cleaned = "".join(char for char in value
                      if char in "\n\r\t" or not unicodedata.category(char).startswith("C"))
    if cleaned != value:
        _warning(report, f"Removed control/format characters from {field}")
    return cleaned


def _folder_name(value, report):
    name = _safe(value).replace("/", "_").replace("\\", "_").strip()
    if name in {"", ".", ".."}:
        name = "untitled"
    if name != value:
        report["renamed"] += 1
    return name


def _url_reason(value):
    if not value:
        return "Bookmark has no URL"
    if any(char.isspace() or unicodedata.category(char).startswith("C") for char in value):
        return "URL contains whitespace or control/format characters"
    if "\\" in value:
        return "URL contains a backslash"
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"}:
            return "Only HTTP and HTTPS URLs are supported"
        if not parsed.netloc or not parsed.hostname:
            return "HTTP(S) URL has no host"
        parsed.port  # Validate malformed/out-of-range port numbers as well.
    except ValueError:
        return "Malformed HTTP(S) URL"
    return None


def _timestamp(value, report, field):
    if value is None:
        return None
    try:
        result = float(value)
        if not value.strip() or not math.isfinite(result):
            raise ValueError
    except (ValueError, OverflowError):
        _warning(report, f"Invalid {field} timestamp: {value}")
        return None
    return result


def _decode(data, report):
    encoding, payload = "utf-8", data
    for bom, name in ((codecs.BOM_UTF32_LE, "utf-32-le"),
                      (codecs.BOM_UTF32_BE, "utf-32-be"),
                      (codecs.BOM_UTF8, "utf-8"),
                      (codecs.BOM_UTF16_LE, "utf-16-le"),
                      (codecs.BOM_UTF16_BE, "utf-16-be")):
        if data.startswith(bom):
            encoding, payload = name, data[len(bom):]
            break
    else:
        # Browser exports place charset in META; never guess from arbitrary text.
        for meta in re.findall(br"<meta\b[^>]*>", data[:_CHUNK], re.I):
            match = re.search(br"\bcharset\s*=\s*[\"']?\s*([a-zA-Z0-9_.:-]+)", meta, re.I)
            if match:
                encoding = match.group(1).decode("ascii")
                break
    try:
        canonical = codecs.lookup(encoding).name
        if canonical in {"iso8859-1", "ascii"}:
            # HTML's legacy Latin-1/ASCII labels mean Windows-1252.
            encoding = "cp1252"
        return payload.decode(encoding, errors="strict")
    except (LookupError, UnicodeError, ValueError) as error:
        raise TransferError(f"Cannot decode bookmarks HTML as {_safe(encoding)}: {_safe(error)}") from error


class _Parser(HTMLParser):
    def __init__(self, report):
        super().__init__(convert_charrefs=True)
        self.report = report
        self.nodes = []
        self.stack = [None]
        self.pending = None
        self.last = None
        self.collecting = None
        self.attributes = {}
        self.parts = []
        self.part_bytes = 0
        self.text_bytes = 0
        self.entries = 0
        self.folders = {}
        self.ignored = None
        self.description_target = None
        self.description_fallbacks = {}

    def _token(self, text):
        self.text_bytes = 0
        if len(text.encode("utf-8")) > MAX_TOKEN_BYTES:
            raise TransferError(f"HTML token exceeds {MAX_TOKEN_BYTES} bytes")

    def parse_html_declaration(self, index):
        # Marked sections are not Netscape HTML. Python releases differ in
        # treating them as assertions, bogus comments, or CDATA; be consistent.
        if self.rawdata.startswith("<![", index):
            raise TransferError("Unsupported marked declaration in bookmarks HTML")
        return super().parse_html_declaration(index)

    def parse_starttag(self, index):
        end = super().parse_starttag(index)
        if end >= 0:
            self._token(self.rawdata[index:end])
        return end

    def parse_endtag(self, index):
        end = super().parse_endtag(index)
        if end >= 0:
            self._token(self.rawdata[index:end])
        return end

    def _append(self, text):
        self.part_bytes += len(text.encode("utf-8"))
        if self.part_bytes > MAX_TOKEN_BYTES:
            raise TransferError(f"Bookmark title or description exceeds {MAX_TOKEN_BYTES} bytes")
        self.parts.append(text)

    def _finish(self, *, description_closed=False):
        mode = self.collecting
        if mode is None:
            return
        value = "".join(self.parts)
        self.collecting, self.parts, self.part_bytes = None, [], 0
        if mode == "dd":
            value = _text(value, self.report, "description")
            target = self.description_target
            if target is not None:
                # DD is conventionally terminated by the next structural tag;
                # discard the exporter indentation following its actual text.
                if not description_closed:
                    value = value.rstrip("\n\r\t ")
                if target["description"] and value:
                    target["description"] += "\n" + value
                else:
                    target["description"] += value
                if len(target["description"].encode("utf-8")) > MAX_TOKEN_BYTES:
                    raise TransferError("Combined folder description exceeds text limit")
            elif value.strip():
                _warning(self.report, "Description without an imported entry was omitted")
            self.description_target = None
            return
        kind = "folder" if mode == "h3" else "bookmark"
        link = self.attributes.get("href", "").strip(" ") if mode == "a" else ""
        if len(self.stack) == 1:
            _skip(self.report, kind, value, link, "Entry is outside any folder list")
            self.last = None
            return
        if kind == "bookmark":
            reason = _url_reason(link)
            if reason:
                _skip(self.report, kind, value, link, reason)
                self.last = None
                return
            title = _text(value, self.report, "bookmark title")
        else:
            title = _folder_name(value, self.report)
            # The outer DL is not a folder level. Stray DLs are still bounded.
            if len(self.stack) - 1 > MAX_DEPTH:
                raise TransferError(f"Folders exceed {MAX_DEPTH} levels")
        node = dict(id=f"html-{self.entries}", parent=self.stack[-1], kind=kind,
                    title=title, link=link, description="", tag_names=[],
                    created=_timestamp(self.attributes.get("add_date"), self.report, "ADD_DATE"),
                    modified=_timestamp(self.attributes.get("last_modified"), self.report, "LAST_MODIFIED"))
        if kind == "folder":
            node["inherit_tags"] = {"true": "direct", "nested": "nested"}.get(
                self.attributes.get("byazi_inherit_tags"), "off")
        if kind == "bookmark" and self.attributes.get("description"):
            self.description_fallbacks[node["id"]] = self.attributes["description"]
        for name in self.attributes.get("tags", "").split(","):
            cleaned = _safe(name).strip()
            if _safe(name) != name:
                _warning(self.report, "Removed control/format characters from tag name")
            name = cleaned
            if name and name not in node["tag_names"]:
                node["tag_names"].append(name)
        if kind == "folder" and (node["parent"], title) in self.folders:
            existing = self.folders[node["parent"], title]
            self.report["merged"] += 1
            existing["inherit_tags"] = max(existing["inherit_tags"], node["inherit_tags"],
                                           key=("off", "direct", "nested").index)
            for name in node["tag_names"]:
                if name not in existing["tag_names"]:
                    existing["tag_names"].append(name)
            for field, choose in (("created", min), ("modified", max)):
                values = [item for item in (existing[field], node[field]) if item is not None]
                existing[field] = choose(values) if values else None
            node = existing
        else:
            self.nodes.append(node)
            self.report["folders" if kind == "folder" else "bookmarks"] += 1
            if kind == "folder":
                self.folders[node["parent"], title] = node
        self.last = node
        if kind == "folder":
            self.pending = node["id"]

    def handle_starttag(self, tag, attrs):
        self._token(self.get_starttag_text())
        if self.ignored:
            return
        if tag in {"script", "style"}:
            self.ignored = tag
            return
        if tag in _STRUCTURAL:
            self._finish()
        if tag == "dl":
            self.stack.append(self.pending if self.pending is not None else self.stack[-1])
            self.pending, self.last = None, None
            if len(self.stack) > MAX_DEPTH + 2:
                raise TransferError(f"Folder lists exceed {MAX_DEPTH} nesting levels")
        elif tag in {"a", "h3"}:
            self.entries += 1
            if self.entries > MAX_ENTRIES:
                raise TransferError(f"HTML contains more than {MAX_ENTRIES} entries")
            self.pending = None
            self.collecting = tag
            self.attributes = dict(attrs)
            # Attributes without values are empty, not None.
            self.attributes = {key: value or "" for key, value in self.attributes.items()}
        elif tag == "dd":
            self.collecting, self.description_target = "dd", self.last
        elif tag == "br" and self.collecting:
            self._append("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        self.text_bytes = 0
        if self.ignored:
            if tag == self.ignored:
                self.ignored = None
            return
        if tag == self.collecting or tag in _STRUCTURAL:
            self._finish(description_closed=tag == "dd")
        if tag == "dl" and len(self.stack) > 1:
            self.stack.pop()
            self.pending, self.last = None, None

    def handle_data(self, data):
        self.text_bytes += len(data.encode("utf-8"))
        if self.text_bytes > MAX_TOKEN_BYTES:
            raise TransferError(f"HTML text token exceeds {MAX_TOKEN_BYTES} bytes")
        if self.collecting and not self.ignored:
            self._append(data)

    def handle_comment(self, data):
        self._token(data)

    def handle_decl(self, decl):
        self._token(decl)

    def handle_pi(self, data):
        self._token(data)

    def unknown_decl(self, data):
        self._token(data)


def parse_html(source: str | Path) -> dict:
    """Read a browser export from a path; skipped URLs remain fully accounted for."""
    report = _report()
    try:
        with Path(source).open("rb") as stream:
            data = stream.read(MAX_IMPORT_BYTES + 1)
    except (OSError, ValueError, TypeError) as error:
        raise TransferError(f"Cannot read bookmarks HTML: {_safe(error)}") from error
    if len(data) > MAX_IMPORT_BYTES:
        raise TransferError(f"Bookmarks HTML exceeds {MAX_IMPORT_BYTES} bytes")
    text = _decode(data, report)
    if not _DOCTYPE.match(text):
        raise TransferError("Not a Netscape bookmarks file: expected <!DOCTYPE NETSCAPE-Bookmark-file-1>")
    parser = _Parser(report)
    try:
        for offset in range(0, len(text), _CHUNK):
            parser.feed(text[offset:offset + _CHUNK])
            if len(parser.rawdata.encode("utf-8")) > MAX_TOKEN_BYTES:
                raise TransferError(f"Incomplete HTML token exceeds {MAX_TOKEN_BYTES} bytes")
        parser.close()
        parser._finish()
        # Vivaldi exports descriptions as A attributes; conventional DD wins.
        for node in parser.nodes:
            if not node["description"] and node["id"] in parser.description_fallbacks:
                node["description"] = _text(parser.description_fallbacks[node["id"]],
                                            report, "description")
    except (AssertionError, RecursionError, UnicodeError) as error:
        raise TransferError(f"Cannot parse bookmarks HTML: {_safe(error)}") from error
    return dict(nodes=parser.nodes, report=report)


def _metadata(record, tag_lookup, report):
    attributes = []
    if record["kind"] == "folder":
        mode = record.get("inherit_tags", "off")
        if not isinstance(mode, str) or mode not in ("off", "direct", "nested"):
            raise TransferError("Invalid folder tag inheritance mode")
        if mode == "direct":
            attributes.append('BYAZI_INHERIT_TAGS="true"')
        elif mode == "nested":
            attributes.append('BYAZI_INHERIT_TAGS="nested"')
    elif "inherit_tags" in record:
        raise TransferError("Only folders can have a tag inheritance mode")
    for key, field in (("ADD_DATE", "created"), ("LAST_MODIFIED", "modified")):
        value = record.get(field)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
                raise TransferError(f"Invalid {field} timestamp")
            seconds = int(value)
            report["rounded_timestamps"] += seconds != value
            attributes.append(f'{key}="{seconds}"')
    names = []
    for identifier in record.get("tags", []):
        if identifier not in tag_lookup:
            raise TransferError("Unknown tag in bookmark metadata")
        name = tag_lookup[identifier]
        if "," in name or name != name.strip() or _safe(name) != name or not name:
            report["omitted_tag_names"] += 1
            _warning(report, f"Tag name cannot be represented by comma-separated TAGS and was omitted: {name}")
        else:
            names.append(name)
    if names:
        attributes.append(f'TAGS="{escape(",".join(names), quote=True)}"')
    return " " + " ".join(attributes) if attributes else ""


def render_html(library: dict) -> dict:
    """Produce browser-importable bytes without attachments or toolbar guesses."""
    report = _report()
    records = library.get("bookmarks", [])
    if len(records) > MAX_ENTRIES:
        raise TransferError(f"Library contains more than {MAX_ENTRIES} entries")
    tag_lookup = {tag["id"]: tag["name"] for tag in library.get("tags", [])}
    if tag_lookup:
        _warning(report, "HTML does not preserve tag shortcut keys or colors")
    report["attachments"] = sum(len(record.get("attachments", [])) for record in records)
    if report["attachments"]:
        _warning(report, f'HTML omits {report["attachments"]} attachments; use an archive to preserve them')
    children = {}
    lookup = {}
    for record in records:
        if record["id"] in lookup:
            raise TransferError("Duplicate record ID")
        lookup[record["id"]] = record
        children.setdefault(record["parent"], []).append(record)
    for record in records:
        parent = record["parent"]
        if parent is not None and (parent not in lookup or lookup[parent]["kind"] != "folder"):
            raise TransferError("Bookmark parent is not an existing folder")
    data = bytearray()

    def emit(value, *, token=False):
        try:
            encoded = value.encode("utf-8")
        except UnicodeError as error:
            raise TransferError("Metadata is not valid Unicode") from error
        if token and len(encoded) > MAX_TOKEN_BYTES:
            raise TransferError(f"Exported HTML token exceeds {MAX_TOKEN_BYTES} bytes")
        if len(data) + len(encoded) > MAX_IMPORT_BYTES:
            raise TransferError(f"Exported HTML exceeds {MAX_IMPORT_BYTES} bytes")
        data.extend(encoded)

    def description(record, pad):
        value = _text(record["description"], report, "description")
        if len(value.encode("utf-8")) > MAX_TOKEN_BYTES:
            raise TransferError("Exported description exceeds text limit")
        if value:
            # Explicit closing DD keeps whitespace and trailing newlines intact.
            emit(pad + "<DD>")
            for index, line in enumerate(value.split("\n")):
                if index:
                    emit("<BR>")
                emit(escape(line, quote=True), token=True)
            emit("</DD>\n")

    emit(_HEADER + "<DL><p>\n")
    # Iterative traversal also handles validated libraries with very deep trees.
    tasks = [("enter", None, 0)]
    visited = set()
    while tasks:
        action, record, depth = tasks.pop()
        if action == "close":
            emit("    " * depth + "</DL><p>\n")
            continue
        if record is not None:
            if record["id"] in visited:
                raise TransferError("Cyclic folder hierarchy")
            visited.add(record["id"])
            pad = "    " * depth
            if record["kind"] == "folder":
                if depth > MAX_DEPTH:
                    raise TransferError(f"Exported folders exceed {MAX_DEPTH} levels")
                title = _folder_name(record["title"], report)
                emit(pad + f'<DT><H3{_metadata(record, tag_lookup, report)}>', token=True)
                emit(escape(title, quote=True), token=True)
                emit("</H3>\n")
                description(record, pad)
                emit(pad + "<DL><p>\n")
                report["folders"] += 1
                tasks.append(("close", record, depth))
            elif record["kind"] == "bookmark":
                link = record["link"].strip(" ")
                reason = _url_reason(link)
                if reason:
                    _skip(report, "bookmark", record["title"], link, reason)
                    continue
                title = _text(record["title"], report, "bookmark title")
                emit(pad + f'<DT><A HREF="{escape(link, quote=True)}"{_metadata(record, tag_lookup, report)}>', token=True)
                emit(escape(title, quote=True), token=True)
                emit("</A>\n")
                description(record, pad)
                report["bookmarks"] += 1
                continue
            else:
                raise TransferError("Unknown record kind")
        ordered = children.get(None if record is None else record["id"], [])
        # Stable within each kind; folders precede bookmarks at every level.
        ordered = [item for item in ordered if item["kind"] == "folder"] + [
            item for item in ordered if item["kind"] != "folder"]
        tasks.extend(("enter", item, depth + 1) for item in reversed(ordered))
    if len(visited) != len(records):
        raise TransferError("Unreachable or cyclic folder hierarchy")
    emit("</DL><p>\n")
    if report["rounded_timestamps"]:
        _warning(report, "Browser HTML stores timestamps as whole seconds; archive metadata retains full precision")
    return dict(data=bytes(data), report=report)
