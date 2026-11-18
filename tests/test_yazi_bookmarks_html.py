"""Observable browser interchange, metadata accounting, and hostile input cases."""
from __future__ import annotations

import codecs
import copy
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from byazi import html as transfer

DOCTYPE = "<!DOCTYPE NETSCAPE-Bookmark-file-1>\n"


def record(identifier, *, kind="bookmark", parent=None, title="Example", **fields):
    value = dict(id=identifier, kind=kind, parent=parent, title=title,
                 link="https://example.com/" if kind == "bookmark" else "",
                 description="", tags=[], attachments=[], next_attachment=1,
                 created=1700000000.25, modified=1700000100.75)
    value.update(fields)
    return value


def library(*records, tags=()):
    return dict(version=1, bookmarks=list(records), tags=list(tags))


class HtmlTransferTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name) / "bookmarks.html"

    def parse(self, body, *, preamble=DOCTYPE):
        text = preamble + body
        self.source.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return transfer.parse_html(self.source)

    def roundtrip(self, value):
        rendered = transfer.render_html(value)
        self.source.write_bytes(rendered["data"])
        return transfer.parse_html(self.source), rendered

    def test_chrome_export_shape(self):
        result = self.parse('''<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE><H1>Bookmarks</H1>
<DL><p>
 <DT><H3 ADD_DATE="1700000000" LAST_MODIFIED="1700000100" PERSONAL_TOOLBAR_FOLDER="true">Bookmarks bar</H3>
 <DL><p>
  <DT><A HREF="https://example.com/?a=1&amp;b=2" ADD_DATE="1700000001" ICON="data:image/png;base64,AA==">One &amp; two</A>
 </DL><p>
 <DT><A HREF="https://other.example/">Other</A>
</DL><p>''')
        folder, bookmark, other = result["nodes"]
        self.assertEqual(folder["title"], "Bookmarks bar")
        self.assertEqual(folder["created"], 1700000000.0)
        self.assertEqual(bookmark["parent"], folder["id"])
        self.assertEqual(bookmark["title"], "One & two")
        self.assertEqual(bookmark["link"], "https://example.com/?a=1&b=2")
        self.assertIsNone(other["parent"])
        self.assertEqual(result["report"]["bookmarks"], 2)

    def test_firefox_descriptions_and_tags(self):
        result = self.parse('''<DL><p>
<DT><H3 ADD_DATE="10" LAST_MODIFIED="20">Bookmarks Menu</H3>
<DD>A folder &amp; description<BR>second line
<DL><p>
<DT><A HREF="https://mozilla.org/" TAGS="work,référence,work" ADD_DATE="30" LAST_MODIFIED="40">Mozilla</A>
<DD>Docs <b>and</b> more<BR>Another line
<DT><A HREF="place:folder=BOOKMARKS_MENU">Recent</A>
</DL><p></DL><p>''')
        folder, bookmark = result["nodes"]
        self.assertEqual(folder["description"], "A folder & description\nsecond line")
        self.assertEqual(bookmark["description"], "Docs and more\nAnother line")
        self.assertEqual(bookmark["tag_names"], ["work", "référence"])
        self.assertEqual(bookmark["modified"], 40)
        self.assertEqual(len(result["report"]["skipped"]), 1)

    def test_safari_closed_dt_shape(self):
        result = self.parse('''<HTML><HEAD><META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE></HEAD><BODY><H1>Bookmarks</H1>
<DL><p><DT><H3 FOLDED>Favorites</H3></DT><DL><p>
<DT><A HREF="https://apple.com/">Apple</A></DT>
<DT><H3>Reading</H3></DT><DL><p><A HREF="https://example.org/">Read</A></DL><p>
</DL><p></DL><p></BODY></HTML>''')
        favorites, apple, reading, read = result["nodes"]
        self.assertEqual(apple["parent"], favorites["id"])
        self.assertEqual(reading["parent"], favorites["id"])
        self.assertEqual(read["parent"], reading["id"])

    def test_dt_variations_have_identical_hierarchy(self):
        variants = [
            '<DL><DT><H3>Folder</H3><DL><DT><A HREF="https://example.com">Name</A></DL></DL>',
            '<DL><DT><H3>Folder</H3></DT><DL><DT><A HREF="https://example.com">Name</A></DT></DL></DL>',
            '<DL><H3>Folder</H3><DL><A HREF="https://example.com">Name</A></DL></DL>',
            '<DL><DT><H3>Folder<DL><DT><A HREF="https://example.com">Name</DL></DL>',
        ]
        expected = self.parse(variants[0])["nodes"]
        for body in variants[1:]:
            with self.subTest(body=body):
                self.assertEqual(self.parse(body)["nodes"], expected)

    def test_inline_markup_entities_and_empty_bookmark_titles(self):
        result = self.parse('<DL><A HREF="https://example.com/?q=&quot;x&quot;&amp;n=1">  A <b>bold</b> café &#x1F4DA; &lt;title&gt;  </A><A HREF="https://empty.example"></A></DL>')
        self.assertEqual(result["nodes"][0]["title"], '  A bold café 📚 <title>  ')
        self.assertEqual(result["nodes"][0]["link"], 'https://example.com/?q="x"&n=1')
        self.assertEqual(result["nodes"][1]["title"], "")

    def test_duplicate_folders_merge_descendants_and_metadata(self):
        result = self.parse('''<DL><H3 ADD_DATE="20" LAST_MODIFIED="30" TAGS="one">Same</H3><DD>First
<DL><A HREF="https://one.example">One</A></DL>
<H3 ADD_DATE="10" LAST_MODIFIED="40" TAGS="two">Same</H3><DD>Second
<DL><A HREF="https://two.example">Two</A></DL></DL>''')
        folder, first, second = result["nodes"]
        self.assertEqual(first["parent"], second["parent"])
        self.assertEqual(folder["description"], "First\nSecond")
        self.assertEqual(folder["tag_names"], ["one", "two"])
        self.assertEqual((folder["created"], folder["modified"]), (10, 40))
        self.assertEqual(result["report"]["merged"], 1)
        self.assertEqual(result["report"]["folders"], 1)

    def test_invalid_folder_names_normalized_with_accounting(self):
        result = self.parse('<DL><H3></H3><DL></DL><H3>.</H3><DL></DL><H3>..</H3><DL></DL><H3>A/B\\C\u200d</H3><DL></DL></DL>')
        self.assertEqual([item["title"] for item in result["nodes"]], ["untitled", "A_B_C"])
        self.assertEqual(result["report"]["renamed"], 4)
        self.assertEqual(result["report"]["merged"], 2)

    def test_unclosed_entries_stop_at_next_structural_tag(self):
        result = self.parse('<DL><A HREF="https://one.example">First<DT><A HREF="https://two.example">Second<DD>Details<DT><A HREF="https://three.example">Third')
        self.assertEqual([item["title"] for item in result["nodes"]], ["First", "Second", "Third"])
        self.assertEqual(result["nodes"][1]["description"], "Details")

    def test_outside_entries_and_stray_lists_are_accounted(self):
        result = self.parse('<A HREF="https://outside.example">Outside</A><H3>Outside folder</H3><DL><DL><A HREF="https://inside.example">Inside</A></DL></DL></DL>')
        self.assertEqual(result["report"]["bookmarks"], 1)
        self.assertEqual(len(result["report"]["skipped"]), 2)
        self.assertIsNone(result["nodes"][0]["parent"])

    def test_orphan_description_does_not_leak_to_previous_bookmark(self):
        result = self.parse('<DL><A HREF="https://safe.example">Safe</A><A HREF="javascript:alert(1)">Unsafe</A><DD>Not safe metadata</DL>')
        self.assertEqual(result["nodes"][0]["description"], "")
        self.assertTrue(result["report"]["warnings"])

    def test_pending_folder_cannot_capture_unrelated_later_list(self):
        result = self.parse('<DL><H3>Empty</H3><A HREF="https://one.example">One</A><DL><A HREF="https://two.example">Two</A></DL></DL>')
        self.assertTrue(all(item["parent"] is None for item in result["nodes"]))

    def test_invalid_timestamps_warn_without_losing_bookmark(self):
        for value in ("", "bad", "nan", "inf", "1e9999"):
            with self.subTest(value=value):
                result = self.parse(f'<DL><A HREF="https://example.com" ADD_DATE="{value}" LAST_MODIFIED="-12.5">One</A></DL>')
                self.assertIsNone(result["nodes"][0]["created"])
                self.assertEqual(result["nodes"][0]["modified"], -12.5)
                self.assertEqual(len(result["report"]["warnings"]), 1)

    def test_unsafe_urls_skipped_on_import_and_export(self):
        urls = ["", "javascript:alert(1)", "data:text/html,x", "file:///etc/passwd",
                "chrome://settings", "place:folder=1", "//example.com", "https:///path",
                "https://", "http://[broken", "http://example.com:bad", "https://example.com:99999",
                "https://exam\nple.com", "https://example.com/\x1b[31m", "https://example.com\\evil"]
        records = [record(f"b{index}", link=url) for index, url in enumerate(urls)]
        rendered = transfer.render_html(library(*records))
        self.assertEqual(rendered["report"]["bookmarks"], 0)
        self.assertEqual(len(rendered["report"]["skipped"]), len(urls))
        body = "<DL>" + "".join(f'<A HREF="{url}">Bad</A>' for url in urls) + "</DL>"
        parsed = self.parse(body)
        self.assertEqual(parsed["nodes"], [])
        self.assertEqual(len(parsed["report"]["skipped"]), len(urls))
        self.assertNotIn("\x1b", str(parsed["report"]))

    def test_http_and_https_case_ipv6_and_ports(self):
        urls = ["HTTPS://example.com/path", "http://[::1]:8080/x", "https://example.com:443/#x"]
        parsed, rendered = self.roundtrip(library(*(record(f"b{i}", link=url) for i, url in enumerate(urls))))
        self.assertEqual([item["link"] for item in parsed["nodes"]], urls)
        self.assertEqual(rendered["report"]["skipped"], [])

    def test_scripts_and_styles_never_become_metadata_or_entries(self):
        result = self.parse('<DL><A HREF="https://example.com">Good<script>alert("bad")</script><style>bad{}</style> title</A><script><A HREF="https://hidden.example">Hidden</A></script></DL>')
        self.assertEqual(len(result["nodes"]), 1)
        self.assertEqual(result["nodes"][0]["title"], "Good title")

    def test_utf8_bom_and_legacy_browser_charset(self):
        self.source.write_bytes(codecs.BOM_UTF8 + (DOCTYPE + '<DL><A HREF="https://example.com">日本語</A></DL>').encode())
        self.assertEqual(transfer.parse_html(self.source)["nodes"][0]["title"], "日本語")
        self.source.write_bytes((DOCTYPE + '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=windows-1252"><DL><A HREF="https://example.com">Café “quoted”</A></DL>').encode("cp1252"))
        self.assertEqual(transfer.parse_html(self.source)["nodes"][0]["title"], 'Café “quoted”')

    def test_utf16_bom_is_decoded(self):
        self.source.write_bytes((DOCTYPE + '<DL><A HREF="https://example.com">Café</A></DL>').encode("utf-16"))
        self.assertEqual(transfer.parse_html(self.source)["nodes"][0]["title"], "Café")

    def test_undecodable_or_unknown_charset_is_not_mojibake(self):
        for data in ((DOCTYPE + '<DL>').encode() + b'\xff',
                     (DOCTYPE + '<META CHARSET="not-an-encoding"><DL></DL>').encode()):
            self.source.write_bytes(data)
            with self.assertRaises(transfer.TransferError):
                transfer.parse_html(self.source)

    def test_netscape_doctype_gate(self):
        for preamble in ("", "<!DOCTYPE html>", "<!-- hidden -->" + DOCTYPE, "junk" + DOCTYPE):
            with self.subTest(preamble=preamble), self.assertRaises(transfer.TransferError):
                self.parse('<DL><A HREF="https://example.com">One</A></DL>', preamble=preamble)
        self.assertEqual(self.parse("<DL></DL>", preamble=" \n<!doctype netscape-bookmark-file-1>\n")["nodes"], [])

    def test_missing_file_has_readable_transfer_error(self):
        with self.assertRaisesRegex(transfer.TransferError, "Cannot read"):
            transfer.parse_html(self.source)

    def test_roundtrip_metadata_escaping_and_no_input_mutation(self):
        tag = dict(id="tag", name='Research & "notes"', key="r", color="#abcdef")
        value = library(record("b", parent="folder", title='  Café <&> "title"  ',
                               link='https://example.com/?a="x"&b=2', description='  First <script> & "quotes"\nSecond\n ', tags=["tag"]),
                        record("folder", kind="folder", title='Folder & "x"', description="Folder\ndetails\n", tags=["tag"]), tags=[tag])
        before = copy.deepcopy(value)
        parsed, rendered = self.roundtrip(value)
        self.assertEqual(value, before)
        folder, bookmark = parsed["nodes"]
        self.assertEqual(bookmark["parent"], folder["id"])
        for source, destination in ((value["bookmarks"][0], bookmark), (value["bookmarks"][1], folder)):
            for field in ("title", "link", "description"):
                self.assertEqual(source[field], destination[field], field)
            self.assertEqual(destination["tag_names"], [tag["name"]])
            self.assertEqual(destination["created"], 1700000000)
            self.assertEqual(destination["modified"], 1700000100)
        self.assertEqual(rendered["report"]["rounded_timestamps"], 4)
        self.assertIn(b"&lt;script&gt;", rendered["data"])
        self.assertIn(b"&quot;", rendered["data"])
        self.assertNotIn(b"PERSONAL_TOOLBAR_FOLDER", rendered["data"])

    def test_export_folders_before_bookmarks_stable_within_kind(self):
        value = library(record("b1", title="First"), record("f1", kind="folder", title="Folder one"),
                        record("b2", title="Second"), record("f2", kind="folder", title="Folder two"))
        parsed, _ = self.roundtrip(value)
        self.assertEqual([item["title"] for item in parsed["nodes"]], ["Folder one", "Folder two", "First", "Second"])

    def test_export_metadata_loss_counts_are_explicit(self):
        tags = [dict(id="comma", name="one,two", key="a", color="#123456"),
                dict(id="okay", name="normal", key="b", color="#654321")]
        value = library(record("b", tags=["comma", "okay"], attachments=[dict(number=1, name="photo.png", kind="image")]), tags=tags)
        parsed, rendered = self.roundtrip(value)
        self.assertEqual(parsed["nodes"][0]["tag_names"], ["normal"])
        self.assertEqual(rendered["report"]["omitted_tag_names"], 1)
        self.assertEqual(rendered["report"]["attachments"], 1)

    def test_all_skipped_entries_remain_in_report(self):
        result = self.parse("<DL>" + '<A HREF="javascript:alert(1)">Bad</A>' * 30 + "</DL>")
        self.assertEqual(len(result["report"]["skipped"]), 30)

    def test_import_and_export_byte_limit(self):
        with mock.patch.object(transfer, "MAX_IMPORT_BYTES", 128):
            with self.assertRaisesRegex(transfer.TransferError, "bytes"):
                self.parse("<DL>" + "x" * 128 + "</DL>")
            with self.assertRaisesRegex(transfer.TransferError, "bytes"):
                transfer.render_html(library(record("b")))

    def test_entry_limit_counts_merged_and_skipped_entries(self):
        with mock.patch.object(transfer, "MAX_ENTRIES", 2):
            for body in ('<DL>' + '<H3>Same</H3><DL></DL>' * 3 + '</DL>',
                         '<DL>' + '<A HREF="javascript:x">Bad</A>' * 3 + '</DL>'):
                with self.subTest(body=body), self.assertRaisesRegex(transfer.TransferError, "entries"):
                    self.parse(body)
            with self.assertRaisesRegex(transfer.TransferError, "entries"):
                transfer.render_html(library(*(record(f"b{i}") for i in range(3))))

    def test_text_tag_comment_and_incomplete_token_limits(self):
        with mock.patch.object(transfer, "MAX_TOKEN_BYTES", 128):
            cases = ["<DL><A HREF=\"https://example.com\">" + "x" * 129 + "</A></DL>",
                     '<DL><A HREF="https://example.com" ICON="' + "x" * 129 + '">X</A></DL>',
                     "<!--" + "x" * 129 + "--><DL></DL>",
                     '<DL><A HREF="' + "x" * 129,
                     "<DL><H3>" + "<b>x</b>" * 129 + "</H3></DL>"]
            for body in cases:
                with self.subTest(body=body), self.assertRaises(transfer.TransferError):
                    self.parse(body)
            with self.assertRaises(transfer.TransferError):
                transfer.render_html(library(record("b", title="x" * 129)))

    def test_folder_depth_boundary_and_stray_dl_limit(self):
        with mock.patch.object(transfer, "MAX_DEPTH", 2):
            value = library(record("f1", kind="folder", title="One"), record("f2", kind="folder", parent="f1", title="Two"), record("b", parent="f2"))
            parsed, _ = self.roundtrip(value)
            self.assertEqual(len(parsed["nodes"]), 3)
            value["bookmarks"].append(record("f3", kind="folder", parent="f2", title="Three"))
            with self.assertRaisesRegex(transfer.TransferError, "levels"):
                transfer.render_html(value)
            with self.assertRaisesRegex(transfer.TransferError, "levels"):
                self.parse("<DL>" * 4 + "</DL>" * 4)
            with self.assertRaisesRegex(transfer.TransferError, "levels"):
                self.parse('<DL><H3>One</H3><DL><H3>Two</H3><DL><H3>Three</H3></DL></DL></DL>')

    def test_malformed_marked_declaration_uses_public_error_type(self):
        with self.assertRaises(transfer.TransferError):
            self.parse("<DL><![broken[content]]></DL>")

    def test_tag_sanitization_reports_metadata_loss(self):
        parsed = self.parse('<DL><A HREF="https://example.com" TAGS="ta\u200dg">One</A></DL>')
        self.assertEqual(parsed["nodes"][0]["tag_names"], ["tag"])
        self.assertTrue(parsed["report"]["warnings"])

    def test_export_rejects_unreachable_cycle_instead_of_silent_loss(self):
        value = library(record("one", kind="folder", parent="two"), record("two", kind="folder", parent="one", title="Other"))
        with self.assertRaisesRegex(transfer.TransferError, "cyclic"):
            transfer.render_html(value)


if __name__ == "__main__":
    unittest.main()
