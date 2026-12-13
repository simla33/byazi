"""Opt-in search interactions in the same isolated native terminal as clipboard tests."""
from __future__ import annotations

import os
from pathlib import Path
import re
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native UI tests are opt-in")
class SearchUITests(NativeUIHarness, unittest.TestCase):
    startup_text = "Target"

    def seed_library(self):
        super().seed_library()

        def request(action, **fields):
            return backend.dispatch(dict(action=action, **fields), self.root, self.view)

        def tag(name, key, color):
            state = request("tag-add", name=name, key=key, color=color)
            return next(item for item in state["tags"] if item["name"] == name)["id"]

        live = tag("Live", "l", "#8560E6")
        work = tag("Work", "w", "#22AA66")
        ai = tag("AI", "a", "#E6835C")
        tag("Unused", "u", "#2266AA")
        parent = request("create", title="private-root/")["focus"]
        self.alpha = request("create", title="Alpha live", description="LIVE_MARKER", parent=parent,
                             tags=[live, work])["focus"]
        request("create", title="Bravo live", parent=parent, tags=[live])
        request("create", title="Charlie AI", parent=parent, tags=[ai])
        request("create", title="linux manual", parent=parent, tags=[ai])
        state = request("attachments-begin", id=self.alpha, session="search-seed")
        record = next(item for item in state["bookmarks"] if item["id"] == self.alpha)
        (Path(record["attachment_dir"]) / "spectrum.csv").write_text("sample")
        request("attachments-end", id=self.alpha, session="search-seed")

    def query_has_color(self, key, color):
        ansi = self.remote("get-text", "--ansi")
        line = next(line for line in ansi.splitlines() if "Search >" in line)
        current = None
        for codes, text in re.findall(r"\x1b\[([0-9:;]*)m([^\x1b]*)", line):
            values = [int(value) for value in re.split("[;:]", codes) if value]
            if not values or 0 in values or 39 in values:
                current = None
            for index in range(len(values) - 4):
                if values[index:index + 2] == [38, 2]:
                    current = tuple(values[index + 2:index + 5])
            if key in text and current == color:
                return True
        return False

    def test_live_tag_facets_prefix_rows_and_colored_query(self):
        metadata = (self.root / "library.json").read_bytes()
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("l")
        self.wait_text("2 results")
        screen = self.screen()
        self.assertIn("Alpha live", screen)
        self.assertIn("Bravo live", screen)
        self.assertIn("Work", screen)
        self.assertNotIn("Charlie AI", screen)
        self.assertNotIn("Unused", screen)
        self.assertNotIn("private-root/", screen)
        alpha = next(line for line in screen.splitlines() if "Alpha live" in line)
        prefix = alpha[:alpha.index("Alpha live")]
        self.assertIn("l", prefix)
        self.assertIn("w", prefix)
        self.assertLess(prefix.index("l"), prefix.index("w"))
        self.assertTrue(self.query_has_color("l", (133, 96, 230)))

        self.keys(" w")
        self.wait_text("1 result")
        self.assertIn("Alpha live", self.screen())
        self.assertNotIn("Bravo live", self.screen())
        self.assertTrue(self.query_has_color("l", (133, 96, 230)))
        self.assertTrue(self.query_has_color("w", (34, 170, 102)))
        self.key("backspace")
        self.wait_text("2 results")
        self.key("backspace")
        self.wait_text("Charlie AI")
        self.key("escape")
        self.until(lambda: "Search bookmarks" not in self.screen(), "search cancellation")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)

    def test_words_remain_text_and_fast_submit_uses_latest_tag_query(self):
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("linux")
        self.wait_text("1 result")
        self.assertIn("linux manual", self.screen())
        self.assertNotIn("Bravo live", self.screen())
        self.assertFalse(self.query_has_color("l", (133, 96, 230)))
        self.key("escape")
        self.until(lambda: "Search bookmarks" not in self.screen(), "word search cancellation")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("l w")
        self.key("enter")
        self.until(lambda: "Search bookmarks" not in self.screen() and "LIVE_MARKER" in self.screen(),
                   "latest tag intersection selection")

    def test_empty_and_attachment_name_queries(self):
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.keys("l spectrum.csv")
        self.wait_text("No matches")
        self.key("enter")
        self.assertIn("Search bookmarks", self.screen())
        self.key("escape")
        self.until(lambda: "Search bookmarks" not in self.screen(), "empty search cancellation")
        self.keys("S")
        self.wait_text("Search descriptions and attachments")
        self.keys("l spectrum.csv")
        self.wait_text("1 result")
        self.assertIn("Alpha live", self.screen())
        self.assertNotIn("Bravo live", self.screen())
        self.key("enter")
        self.until(lambda: "Search descriptions and attachments" not in self.screen()
                   and "LIVE_MARKER" in self.screen(), "attachment name search selection")

    def test_search_entries_follow_recent_opens_below_tags(self):
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        for title in ("Charlie AI", "Bravo live"):
            self.keys("s")
            self.wait_text("Search bookmarks")
            self.keys(title)
            self.wait_text("1 result")
            self.key("enter")
            self.until(lambda: "Search bookmarks" not in self.screen(), "opened search result")
        self.keys("s")
        self.wait_text("Search bookmarks")
        self.until(lambda: all(title in self.screen() for title in ("Bravo live", "Charlie AI", "Alpha live", "Unused")),
                   "recent entries and tag suggestions")
        rows = self.screen().split("Search bookmarks", 1)[1].splitlines()
        position = lambda name: next(index for index, row in enumerate(rows) if name in row)
        self.assertLess(position("Bravo live"), position("Charlie AI"))
        self.assertLess(position("Charlie AI"), position("Alpha live"))
        self.assertLess(position("Unused"), position("Bravo live"))
        self.key("escape")
        self.until(lambda: "Search bookmarks" not in self.screen(), "closed recent search")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)


if __name__ == "__main__":
    unittest.main()
