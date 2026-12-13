"""Opt-in exact multi-character tag tokens in isolated native Yazi inputs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native multi-key input tests are opt-in")
class MultiLetterInputUITests(NativeUIHarness, unittest.TestCase):
    startup_text = "Target"
    config_text = '[tags]\nsearch = "no_bg"\n'
    long_key = "scroll" + "0123456789" * 14 + "tail7"
    colors = {"a": (230, 131, 92), "ai": (34, 102, 170), "web2": (116, 206, 163),
              "7": (133, 96, 230), long_key: (204, 102, 170)}

    def seed_library(self):
        super().seed_library()
        request = lambda action, **fields: backend.dispatch(
            dict(action=action, **fields), self.root, self.view)
        self.tag_ids = {}
        for name, key in (("Alpha", "a"), ("Neural", "ai"), ("Web", "web2"),
                          ("Digit", "7"), ("Long", self.long_key)):
            color = "#" + "".join(f"{part:02X}" for part in self.colors[key])
            state = request("tag-add", name=name, key=key, color=color)
            self.tag_ids[key] = next(tag["id"] for tag in state["tags"] if tag["key"] == key)
        parent = request("create", title="private-root/")["focus"]
        self.records = {}
        for title, keys, description in (
            ("Alpha shelf", ["a"], "ALPHA_MARKER"),
            ("Neural note", ["ai"], "NEURAL_MARKER"),
            ("Neural joint", ["ai", "web2"], "JOINT_MARKER"),
            ("artist handbook", [], "ARTIST_MARKER"),
            ("ai literal manual", [], "LITERAL_MARKER"),
            ("Long needle", [self.long_key], "LONG_MARKER"),
        ):
            self.records[title] = request("create", title=title, parent=parent,
                                          tags=[self.tag_ids[key] for key in keys],
                                          description=description)["focus"]
        identifier = self.records["Neural note"]
        state = request("attachments-begin", id=identifier, session="multi-key-seed")
        record = next(item for item in state["bookmarks"] if item["id"] == identifier)
        (Path(record["attachment_dir"]) / "appendix.csv").write_text("sample")
        request("attachments-end", id=identifier, session="multi-key-seed")
        request("opened", id=self.records["ai literal manual"])

    def query_cells(self):
        for row in screen_cells(self.remote("get-text", "--ansi")):
            text = "".join(cell[0] for cell in row)
            if "Search > " in text:
                return row[text.index("Search > ") + len("Search > "):text.rfind("│")]
        return []

    def creation_cells(self):
        rows = screen_cells(self.remote("get-text", "--ansi"))
        for index, row in enumerate(rows[:-1]):
            if "Name —" in "".join(cell[0] for cell in row):
                row = rows[index + 1]
                text = "".join(cell[0] for cell in row)
                return row[text.index("│") + 1:text.rfind("│")]
        return []

    def colored_token(self, cells, token, color):
        text = "".join(cell[0] for cell in cells)
        start = text.find(token)
        return start >= 0 and all(cell[1] == color for cell in cells[start:start + len(token)])

    def wait_query_token(self, key):
        self.until(lambda: self.colored_token(self.query_cells(), key, self.colors[key]),
                   f"all characters of {key!r} have their tag color")

    def close_search(self, title):
        self.key("escape")
        self.until(lambda: title not in self.screen(), "search closed")

    def created(self, title):
        return next((record for record in json.loads((self.root / "library.json").read_bytes())["bookmarks"]
                     if record["title"] == title), None)

    def test_exact_live_tokens_remain_editable_and_color_every_character(self):
        metadata = (self.root / "library.json").read_bytes()
        for shortcut, title in (("s", "Search bookmarks"), ("S", "Search descriptions and attachments")):
            with self.subTest(shortcut=shortcut):
                self.keys(shortcut)
                self.wait_text(title)
                self.keys("a")
                self.wait_text("1 result")
                self.assertIn("Alpha shelf", self.screen())
                self.keys("i")
                self.wait_text("2 results")
                self.wait_query_token("ai")
                self.assertIn("Neural note", self.screen())
                self.assertIn("Neural joint", self.screen())
                self.assertNotIn("Alpha shelf", self.screen())
                self.assertNotIn("ai literal manual", self.screen())
                # Native cursor motion edits the live text, not a committed chip.
                self.key("left")
                self.key("backspace")
                self.keys("a")
                self.wait_text("2 results")
                self.wait_query_token("ai")
                self.key("end")
                self.key("backspace")
                self.wait_text("1 result")
                self.assertIn("Alpha shelf", self.screen())
                self.keys("rtist")
                self.wait_text("artist handbook")
                self.assertNotIn("Alpha shelf", self.screen())
                self.assertFalse(any(cell[1] in self.colors.values() for cell in self.query_cells()))
                self.close_search(title)
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)

    def test_live_library_shortcut_changes_commit_with_a_physical_space(self):
        color = (230, 96, 159)
        state = backend.dispatch({"action": "tag-add", "name": "Ivan", "key": "iv", "color": "#E6609F"},
                                 self.root, self.view)
        tag = next(tag for tag in state["tags"] if tag["key"] == "iv")
        backend.dispatch({"action": "tag-assign", "ids": [self.records["Neural note"]], "tag": tag["id"]},
                         self.root, self.view)
        for key in ("iv", "iv2"):
            if key != tag["key"]:
                backend.dispatch({"action": "tag-edit", "id": tag["id"], "key": key}, self.root, self.view)
            for shortcut, title in (("s", "Search bookmarks"), ("S", "Search descriptions and attachments")):
                with self.subTest(key=key, shortcut=shortcut):
                    self.keys(shortcut)
                    self.wait_text(title)
                    self.keys(key)
                    self.key("space")
                    self.until(lambda: "1 result" in self.screen()
                               and "Neural note" in self.screen()
                               and self.colored_token(self.query_cells(), key, color),
                               "new or renamed shortcut filters and becomes a colored chip")
                    self.assertTrue("".join(cell[0] for cell in self.query_cells()).startswith(key + " "))
                    self.assertNotIn("Neural joint", self.screen())
                    self.key("backspace")
                    self.wait_text("Alpha shelf")
                    self.assertFalse(self.colored_token(self.query_cells(), key, color),
                                     "Backspace removes the whole tag, not a literal character")
                    self.close_search(title)

    def test_committed_chip_width_backspace_badges_and_folder_toggle(self):
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("ai ")
        self.wait_text("2 results")
        self.wait_query_token("ai")
        self.keys("web2 ")
        self.wait_text("1 result")
        self.wait_query_token("web2")
        self.assertTrue("".join(cell[0] for cell in self.query_cells()).startswith("ai web2 "))
        self.assertIn("Neural joint", self.screen())
        self.assertNotIn("Neural note", self.screen())
        rows = screen_cells(self.remote("get-text", "--ansi"))
        selected = next(row for row in rows if "Neural joint" in "".join(cell[0] for cell in row))
        text = "".join(cell[0] for cell in selected)
        for key in ("ai", "web2"):
            start = text.index(key)
            self.assertTrue(all(cell[2] == self.colors[key] for cell in selected[start:start + len(key)]))
        self.key("tab")
        self.wait_text("/private-root")
        self.key("tab")
        self.until(lambda: "/private-root" not in self.screen(), "folder hints hidden")
        self.key("backspace")
        self.wait_text("2 results")
        self.assertIn("Neural note", self.screen())
        self.assertFalse(self.colored_token(self.query_cells(), "web2", self.colors["web2"]))
        self.wait_query_token("ai")
        rows = screen_cells(self.remote("get-text", "--ansi"))
        results = [row for row in rows if any(title in "".join(cell[0] for cell in row)
                                             for title in ("Neural joint", "Neural note"))]
        self.assertEqual(len(results), 2)
        self.assertTrue(any(self.colored_token(row, "ai", self.colors["ai"]) for row in results),
                        "the unselected result keeps every badge character in colored ink")
        self.key("backspace")
        self.wait_text("Alpha shelf")
        self.assertFalse(any(cell[1] in self.colors.values() for cell in self.query_cells()))
        self.close_search("Search bookmarks")

    def test_expanded_search_and_jump_keep_distinct_token_semantics(self):
        self.keys("S")
        self.wait_text("Search descriptions and attachments")
        self.keys("ai appendix.csv")
        self.wait_text("1 result")
        self.assertIn("Neural note", self.screen())
        self.assertNotIn("Neural joint", self.screen())
        self.wait_query_token("ai")
        self.key("enter")
        self.until(lambda: "Search descriptions and attachments" not in self.screen()
                   and "NEURAL_MARKER" in self.screen(), "exact multi-key attachment match opened")
        self.keys("z")
        self.wait_text("Jump to bookmark")
        self.keys("ai")
        self.until(lambda: "ai literal manual" in self.screen().split("Jump to bookmark", 1)[1]
                   and "Searching…" not in self.screen(), "literal jump match includes an untagged bookmark")
        self.assertFalse(any(cell[1] in self.colors.values() for cell in self.query_cells()))
        self.key("enter")
        self.until(lambda: "Jump to bookmark" not in self.screen()
                   and "LITERAL_MARKER" in self.screen(), "literal jump opens the untagged exact match")

    def test_creation_consumes_whole_keys_and_preserves_prefix_words(self):
        self.keys("a")
        self.wait_text("Name —")
        self.keys("ai web2 ")
        self.until(lambda: self.colored_token(self.creation_cells(), "web2", self.colors["web2"]),
                   "complete creation chips")
        self.assertTrue("".join(cell[0] for cell in self.creation_cells()).startswith("ai web2 "))
        self.key("backspace")
        self.until(lambda: not self.colored_token(self.creation_cells(), "web2", self.colors["web2"]),
                   "last multi-key creation chip removed")
        self.assertTrue(self.colored_token(self.creation_cells(), "ai", self.colors["ai"]))
        self.keys("artist handbook copy")
        self.key("enter")
        self.until(lambda: self.created("artist handbook copy"), "literal prefix title created")
        self.assertEqual(self.created("artist handbook copy")["tags"], [self.tag_ids["ai"]])
        self.assertEqual(self.created("artist handbook copy")["link"], "")
        for value, title, keys in (("artist untagged", "artist untagged", []),
                                   ("a ai 7 Nested/", "Nested", ["a", "ai", "7"])):
            self.keys("a")
            self.wait_text("Name —")
            self.keys(value)
            self.key("enter")
            self.until(lambda: self.created(title), f"created {title}")
            self.assertEqual(set(self.created(title)["tags"]), {self.tag_ids[key] for key in keys})
        self.assertEqual(self.created("Nested")["kind"], "folder")

    def test_narrow_native_viewport_preserves_scrolled_text_and_long_chips(self):
        self.remote("resize-os-window", "--width", "42", "--height", "26", "--unit", "cells")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys(self.long_key)
        self.wait_text("1 result")
        self.until(lambda: self.colored_token(self.query_cells(), "tail7", self.colors[self.long_key]),
                   "native scrolled token suffix keeps its full color")
        self.assertNotIn("scroll", "".join(cell[0] for cell in self.query_cells()))
        self.key("home")
        self.until(lambda: self.colored_token(self.query_cells(), "scroll", self.colors[self.long_key]),
                   "native home reveals original token prefix, not a repainted suffix")
        self.assertNotIn("tail7", "".join(cell[0] for cell in self.query_cells()))
        self.key("end")
        self.until(lambda: self.colored_token(self.query_cells(), "tail7", self.colors[self.long_key]),
                   "native end returns to original token suffix")
        self.keys(" artist")
        self.wait_text("No matches")
        self.until(lambda: "artist" in "".join(cell[0] for cell in self.query_cells()),
                   "long committed chip leaves native text visible")
        cells = self.query_cells()
        text = "".join(cell[0] for cell in cells)
        start = text.index("artist")
        self.assertTrue(all(cell[1] != self.colors[self.long_key] for cell in cells[start:start + 6]))
        for _ in "artist":
            self.key("backspace")
        self.wait_text("1 result")
        self.key("enter")
        identifier = self.records["Long needle"]
        self.until(lambda: "Search bookmarks" not in self.screen()
                   and identifier in (self.root / ".recent.json").read_text(),
                   "long-key query selected its exact canonical bookmark")
        self.keys("a")
        self.wait_text("Name —")
        self.keys(self.long_key + " Narrow note")
        self.until(lambda: "note" in "".join(cell[0] for cell in self.creation_cells()),
                   "narrow creation keeps native title tail visible after long chip")
        self.key("enter")
        self.until(lambda: self.created("Narrow note"), "long-key narrow creation saved full native title")
        self.assertEqual(self.created("Narrow note")["tags"], [self.tag_ids[self.long_key]])


if __name__ == "__main__":
    unittest.main()
