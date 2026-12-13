"""Opt-in proof that search selection uses the manager's readable tag badges."""
from __future__ import annotations

import os
import unittest

from byazi import backend
from test_clipboard_ui import NativeUIHarness
from test_preview_ui import screen_cells


@unittest.skipUnless(os.environ.get("BYAZI_CLIPBOARD_TESTS") == "1",
                     "isolated native search-appearance tests are opt-in")
class SearchAppearanceUITests(NativeUIHarness, unittest.TestCase):
    startup_text = "Target"
    config_text = '[tags]\nlist = "no_bg"\nsearch = "no_bg"\n'
    reversed_selection = False
    colors = {"b": (34, 102, 170), "m": (116, 206, 163)}

    def seed_library(self):
        super().seed_library()
        request = lambda action, **fields: backend.dispatch(
            dict(action=action, **fields), self.root, self.view)
        folder = request("create", title="private-root/")["focus"]
        other = request("create", title="Zulu reference", parent=folder)["focus"]
        for name, key, color in (("Blue", "b", "#2266AA"), ("Mint", "m", "#74CEA3")):
            state = request("tag-add", name=name, key=key, color=color)
            tag = next(item for item in state["tags"] if item["key"] == key)
            request("tag-assign", ids=[self.identifier, other], tag=tag["id"])
        request("opened", id=other)
        request("opened", id=self.identifier)
        request("opened", id=self.identifier)
        (self.base / "theme.toml").write_text(
            '[indicator]\ncurrent = {fg = "#dce4ee", bg = "#53515a", reversed = '
            + str(self.reversed_selection).lower() + '}\n', encoding="utf-8")

    def setUp(self):
        super().setUp()
        self.keys("G")
        self.wait_text("Original")

    def rendered_row(self, title, manager=False):
        for row in screen_cells(self.remote("get-text", "--ansi")):
            text = "".join(cell[0] for cell in row)
            if manager:
                row = row[:text.index("│")] if "│" in text else row
                text = "".join(cell[0] for cell in row)
            if title in text:
                return row
        return []

    def badges(self, title, manager=False):
        row = self.rendered_row(title, manager)
        return {key: next((cell[1:] for cell in row if cell[0] == key), None) for key in self.colors}

    def inactive(self, title):
        return all(style is not None and style[0] == self.colors[key] and style[1] != self.colors[key]
                   for key, style in self.badges(title).items())

    def test_active_badges_follow_selection_in_search_expanded_search_and_jump(self):
        metadata = (self.root / "library.json").read_bytes()
        history = (self.root / ".history/state.json").read_bytes()
        activity = (self.root / ".recent.json").read_bytes()
        manager = self.badges("Target", manager=True)
        for key, style in manager.items():
            self.assertIsNotNone(style)
            self.assertEqual(style[1], self.colors[key], "manager badge uses its tag background")
            self.assertIn(style[0], ((0, 0, 0), (255, 255, 255)), "tag letter has contrasting ink")
        row = self.rendered_row("Target", manager=True)
        title_cell = next(cell for cell in row if cell[0] == "T")
        expected = ((83, 81, 90), (220, 228, 238)) if self.reversed_selection else ((220, 228, 238), (83, 81, 90))
        self.assertEqual(title_cell[1:], expected, "exercise the intended row-selection style")

        for shortcut, title in (("s", "Search bookmarks"), ("S", "Search descriptions and attachments"),
                                ("z", "Jump to bookmark")):
            with self.subTest(shortcut=shortcut):
                self.keys(shortcut)
                self.wait_text(title)
                self.until(lambda: self.badges("Target") == manager and self.inactive("Zulu reference"),
                           "active search badges match the manager; inactive tags remain colored text")
                self.assertNotIn("private-root", "".join(cell[0] for cell in self.rendered_row("Zulu reference")))
                self.key("down")
                self.until(lambda: self.badges("Zulu reference") == manager and self.inactive("Target"),
                           "tag backgrounds follow selection down")
                self.key("up")
                self.until(lambda: self.badges("Target") == manager and self.inactive("Zulu reference"),
                           "tag backgrounds follow selection up")
                if shortcut != "z":
                    self.key("up")
                    self.until(lambda: self.badges("Mint")["m"] == manager["m"] and self.inactive("Target"),
                               "active suggested tag also gets its own background")
                self.key("escape")
                self.until(lambda: title not in self.screen(), "picker cancelled")
        self.assertEqual((self.root / "library.json").read_bytes(), metadata)
        self.assertEqual((self.root / ".history/state.json").read_bytes(), history)
        self.assertEqual((self.root / ".recent.json").read_bytes(), activity)


class ReversedSearchAppearanceUITests(SearchAppearanceUITests):
    reversed_selection = True


if __name__ == "__main__":
    unittest.main()
