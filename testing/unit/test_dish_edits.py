"""
Tests for dish types changed on the website (match_utils/dish_edits.py,
1.3.3): saving a change, writing it into the index, merging it with the
repository's overrides and types, and tools/dish_edits.py moving it into
the repository. Temporary files only; no model.

Run from app/:
    python3 -m unittest discover -s testing/unit -t .
"""

import json
import os
import tempfile
import unittest
from datetime import datetime
from unittest import mock

import testing.unit.test_chat_router  # noqa: F401 (stubs chromadb/ollama)

from chat import router  # noqa: E402
from match_utils import dish_edits, dish_labels  # noqa: E402
from match_utils.recipe_index import load_index, load_ingredient_words, save_index  # noqa: E402
from tools import dish_edits as tool  # noqa: E402

NOW = datetime(2026, 12, 20, 9, 30)


def entry(recipe_id, title, book="Test Book", dishes=()):
    return {"recipe_id": recipe_id, "title": title, "match_title": title, "book": book,
            "ingredients": [{"name": "flour", "options": ["flour"]}], "optional": [], "dishes": list(dishes)}


class TempFiles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.edits = os.path.join(self.dir.name, "dish_type_edits.json")
        self.index = os.path.join(self.dir.name, "recipe_index.json")
        # Every default read of the website's changes goes to this test's file.
        patcher = mock.patch.object(dish_edits, "DISH_EDITS_PATH", self.edits)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_edits(self, data):
        with open(self.edits, "w", encoding="utf-8") as f:
            json.dump(data, f)


class TypeNameTest(unittest.TestCase):
    TYPES = {"cookie": {"title_words": ["cookie", "snickerdoodle"]}, "ice cream": {"title_words": ["gelato"]},
             "pie": {}}

    def name(self, text):
        return dish_edits.type_name(text, self.TYPES)

    def test_an_existing_type(self):
        self.assertEqual(self.name("cookie"), "cookie")
        self.assertEqual(self.name("  Cookies "), "cookie")
        self.assertEqual(self.name("ice  creams"), "ice cream")

    def test_a_title_word_is_its_type(self):
        self.assertEqual(self.name("Snickerdoodles"), "cookie")
        self.assertEqual(self.name("gelato"), "ice cream")

    def test_a_new_name_is_cleaned(self):
        self.assertEqual(self.name("  Pierogi "), "pierogi")
        self.assertEqual(self.name("Hand  Pie-Crust"), "hand pie-crust")
        self.assertEqual(self.name("shepherd's pie"), "shepherd's pie")

    def test_not_a_name(self):
        for text in ["", "   ", "3 cakes", "cake!", "<b>", "x" * (dish_edits.MAX_TYPE_CHARS + 1), "-cake"]:
            with self.subTest(text=text):
                self.assertIsNone(self.name(text))


class LoadTest(TempFiles):
    def test_missing_is_none_yet(self):
        self.assertEqual(dish_edits.load(), {"recipes": [], "types": {}})

    def test_unreadable_is_none_unless_strict(self):
        with open(self.edits, "w", encoding="utf-8") as f:
            f.write("{not json")
        with mock.patch("builtins.print"):
            self.assertEqual(dish_edits.load(), {"recipes": [], "types": {}})
        with self.assertRaises(dish_edits.EditError):
            dish_edits.load(strict=True)


class SetTypesTest(TempFiles):
    def setUp(self):
        super().setUp()
        self.entries = [entry("a", "Chicken  Pot Pie", dishes=["pie"]), entry("b", "Apple Pie", dishes=["pie"]),
                        entry("c", "Chicken Pot Pie", book="Other Book", dishes=["pie"])]
        save_index(self.entries, self.index)
        self.repo = {"pie": {}, "chicken": {"implies": ["meat"]}, "meat": {}, "cookie": {}}
        patcher = mock.patch.object(dish_labels, "load_universal",
                                    side_effect=lambda name, default: {"types": self.repo}
                                    if name == "dish_types.json" else default)
        patcher.start()
        self.addCleanup(patcher.stop)

    def set(self, title, types, book="Test Book", by="levi"):
        return dish_edits.set_types(title, book, types, by, self.edits, self.index, now=NOW)

    def dishes(self):
        return {(e["title"], e["book"]): e["dishes"] for e in load_index(self.index)}

    def test_saved_and_written_into_the_index(self):
        self.assertEqual(self.set("chicken pot pie", ["pie", "chicken"]), ["chicken", "meat", "pie"])
        self.assertEqual(self.dishes(), {("Chicken  Pot Pie", "Test Book"): ["chicken", "meat", "pie"],
                                         ("Apple Pie", "Test Book"): ["pie"],
                                         ("Chicken Pot Pie", "Other Book"): ["pie"]})
        self.assertEqual(dish_edits.load()["recipes"], [
            {"title": "chicken pot pie", "book": "Test Book", "types": ["chicken", "pie"], "by": "levi",
             "when": "2026-12-20T09:30:00"}])

    def test_the_rest_of_the_index_is_kept(self):
        words = load_ingredient_words(self.index)
        self.set("Apple Pie", ["cookie"])
        self.assertEqual(load_ingredient_words(self.index), words)
        self.assertEqual([e["recipe_id"] for e in load_index(self.index)], ["a", "b", "c"])

    def test_a_second_change_replaces_the_first(self):
        self.set("Apple Pie", ["cookie"])
        self.set("Apple Pie", ["pie"], by="her")
        recipes = dish_edits.load()["recipes"]
        self.assertEqual([(r["types"], r["by"]) for r in recipes], [(["pie"], "her")])

    def test_no_types_at_all(self):
        self.assertEqual(self.set("Apple Pie", []), [])
        self.assertEqual(self.dishes()[("Apple Pie", "Test Book")], [])

    def test_a_new_type_is_added_as_a_site_type(self):
        self.assertEqual(self.set("Apple Pie", ["pie", "hand pie"]), ["hand pie", "pie"])
        self.assertEqual(dish_edits.load()["types"], {"hand pie": {"by": "levi", "when": "2026-12-20T09:30:00"}})
        self.assertEqual(dish_labels.load_types()["hand pie"], {"site": True})
        self.assertNotIn("hand pie", dish_labels.load_types(site=False))

    def test_no_such_recipe_changes_nothing(self):
        with self.assertRaises(dish_edits.NoRecipe):
            self.set("Pear Pie", ["pie", "hand pie"])
        with self.assertRaises(dish_edits.NoRecipe):
            self.set("Apple Pie", ["cookie"], book="Other Book")
        self.assertFalse(os.path.exists(self.edits))
        self.assertEqual(self.dishes()[("Apple Pie", "Test Book")], ["pie"])

    def test_an_unreadable_changes_file_is_never_written_over(self):
        with open(self.edits, "w", encoding="utf-8") as f:
            f.write("{not json")
        with self.assertRaises(dish_edits.EditError):
            self.set("Apple Pie", ["cookie"])
        with open(self.edits, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{not json")
        self.assertEqual(self.dishes()[("Apple Pie", "Test Book")], ["pie"])


class MergeTest(TempFiles):
    """The website's changes in load_overrides, load_types and label_dishes."""

    def setUp(self):
        super().setUp()
        self.write_edits({"recipes": [{"title": "Apple Pie", "book": "Test Book", "types": ["hand pie"]},
                                      {"title": "Tiramisu", "book": "Genius Desserts", "types": ["cake"]}],
                          "types": {"hand pie": {}}})

    def test_overrides_win_over_the_repository(self):
        repo = dish_labels.load_overrides(site=False)
        self.assertEqual(repo[("tiramisu", "Genius Desserts")], ["pudding"])
        merged = dish_labels.load_overrides()
        self.assertEqual(merged[("tiramisu", "Genius Desserts")], ["cake"])
        self.assertEqual(merged[("apple pie", "Test Book")], ["hand pie"])
        self.assertEqual(len(merged), len(repo) + 1)

    def test_a_given_file_is_only_that_file(self):
        path = os.path.join(self.dir.name, "overrides.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"recipes": []}, f)
        self.assertEqual(dish_labels.load_overrides(path), {})

    def test_site_types_are_searchable(self):
        types = dish_labels.load_types()
        self.assertEqual(types["hand pie"], {"site": True})
        self.assertEqual(types["cake"], dish_labels.load_types(site=False)["cake"])

    def test_the_model_is_never_shown_a_site_type(self):
        shown = []

        def ask(batch, types):
            shown.append(set(types))
            return {e["recipe_id"]: [] for e in batch}

        entries = [entry("a", "Apple Pie"), entry("b", "Hand Pie")]
        dish_labels.label_dishes(entries, path=os.path.join(self.dir.name, "labels.json"), ask=ask,
                                 log=lambda *_: None)
        self.assertTrue(shown)
        self.assertTrue(all("hand pie" not in types and "pie" in types for types in shown))
        # Set by hand on Apple Pie; never by the title rule on Hand Pie.
        self.assertEqual(entries[0]["dishes"], ["hand pie"])
        self.assertEqual(entries[1]["dishes"], ["pie"])


class EveryOverrideAppliesTest(TempFiles):
    """Every recipe in the repository's dish_label_overrides.json gets
    exactly its types (plus what they imply) from label_dishes: the
    regression test for each one added from a flag or moved there from
    the website by tools/dish_edits.py."""

    def test_every_override(self):
        types = dish_labels.load_types(site=False)
        overrides = dish_labels.load_overrides(site=False)
        entries = [entry(f"r{i}", title.title(), book) for i, (title, book) in enumerate(overrides)]
        dish_labels.label_dishes(entries, path=os.path.join(self.dir.name, "labels.json"),
                                 ask=lambda batch, _types: {e["recipe_id"]: ["cookie"] for e in batch},
                                 log=lambda *_: None)
        for e, fixed in zip(entries, overrides.values()):
            with self.subTest(title=e["title"], book=e["book"]):
                self.assertEqual(e["dishes"], dish_labels.with_implied(set(fixed), types))


class ForgetCandidatesTest(unittest.TestCase):
    def test_the_next_load_reads_the_index_again(self):
        with mock.patch.object(router, "load_index", return_value=[]) as load, \
                mock.patch("os.path.getmtime", return_value=1.0):
            router._cache.update(key=None)
            router.load_candidates()
            router.load_candidates()
            self.assertEqual(load.call_count, 1)
            router.forget_candidates()
            router.load_candidates()
            self.assertEqual(load.call_count, 2)
        router._cache.update(key=None, candidates=[])


class ToolTest(TempFiles):
    def setUp(self):
        super().setUp()
        self.overrides = os.path.join(self.dir.name, "overrides.json")
        with open(self.overrides, "w", encoding="utf-8") as f:
            json.dump({"_comment": "hand-set types", "recipes": [
                {"title": "Tiramisu", "book": "Genius Desserts", "types": ["pudding"], "flag": "a7mhc"}]}, f)
        self.write_edits({"recipes": [
            {"title": "Tiramisu", "book": "Genius Desserts", "types": ["cake", "pudding"], "by": "her",
             "when": "2026-12-20T09:30:00"},
            {"title": "Apple Pie", "book": "Test Book", "types": ["pie"], "by": "levi", "when": "2026-12-21T10:00:00"},
            {"title": "Pierogi", "book": "Test Book", "types": ["pierogi"], "by": "her", "when": "2026-12-21T11:00:00"}],
            "types": {"pierogi": {"by": "her", "when": "2026-12-21T11:00:00"}}})

    def run_tool(self, *argv):
        lines = []
        with mock.patch("builtins.print", side_effect=lambda *a: lines.append(" ".join(map(str, a)))):
            code = tool.main(list(argv), edits_path=self.edits, overrides_path=self.overrides)
        self.assertEqual(code, 0)
        return "\n".join(lines)

    def test_lists_the_changes(self):
        text = self.run_tool()
        self.assertIn("Tiramisu (Genius Desserts): cake, pudding  - her, 2026-12-20T09:30:00"
                      "  (was pudding in the overrides)", text)
        self.assertIn("Pierogi (Test Book): pierogi", text)
        self.assertIn("waiting on pierogi in dish_types.json", text)
        self.assertIn("New type 'pierogi': added by her", text)

    def test_nothing_changed(self):
        os.remove(self.edits)
        self.assertEqual(self.run_tool(), "No dish types have been changed on the website.")

    def test_move(self):
        text = self.run_tool("move")
        self.assertIn("Moved 2 into", text)
        self.assertIn("Kept Pierogi (Test Book): add pierogi to dish_types.json first", text)
        data = tool.read_overrides(self.overrides)
        self.assertEqual(data["_comment"], "hand-set types")
        self.assertEqual(data["recipes"], [
            {"title": "Tiramisu", "book": "Genius Desserts", "types": ["cake", "pudding"], "edit": "her 2026-12-20"},
            {"title": "Apple Pie", "book": "Test Book", "types": ["pie"], "edit": "levi 2026-12-21"}])
        left = dish_edits.load()
        self.assertEqual([r["title"] for r in left["recipes"]], ["Pierogi"])
        self.assertEqual(list(left["types"]), ["pierogi"])

    def test_a_type_moved_by_hand_lets_its_recipes_move(self):
        repo = dict(dish_labels.load_types(site=False), pierogi={"about": "pierogi"})
        with mock.patch.object(tool, "load_types", return_value=repo):
            self.assertIn("Moved 3 into", self.run_tool("move"))
        self.assertEqual(dish_edits.load(), {"recipes": [], "types": {}})

    def test_moving_to_a_file_on_another_drive(self):
        # GitHub's Windows runner keeps the repository on D: and the
        # temporary folder on C:, where relpath raises ValueError.
        with mock.patch.object(tool.os.path, "relpath", side_effect=ValueError("path is on mount 'C:'")):
            self.assertIn(f"Moved 2 into {self.overrides}", self.run_tool("move"))

    def test_the_overrides_file_keeps_its_layout(self):
        with open(tool.OVERRIDES_PATH, encoding="utf-8") as f:
            original = f.read()
        tool.write_overrides(tool.read_overrides(), self.overrides)
        with open(self.overrides, encoding="utf-8") as f:
            self.assertEqual(f.read(), original)


if __name__ == "__main__":
    unittest.main()
