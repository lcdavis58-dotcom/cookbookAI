"""
Tests for books/engine.py: where recipes start in a book's layout, and
the extra titles a recipe can be found by. Layouts here are made up,
not book text.

Run from app/:
    python3 -m unittest discover -s testing/unit -t .
"""

import re
import types
import unittest

from books.engine import Profile, find_recipe_starts_by_size
from books.line_styles import metric_slash


def line(text, size=15.0, bold=False, page=1):
    return {"text": text, "size": size, "bold": bold, "italic": False, "page": page, "gap": None}


def settings(**extra):
    base = {"TITLE_MIN_SIZE": 27, "YIELD_RE": re.compile(r"^Makes\b"), "parse_ingredient_line": metric_slash}
    return types.SimpleNamespace(**{**base, **extra})


def starts(layout, **extra):
    found, _, _ = find_recipe_starts_by_size([r["text"] for r in layout], layout, settings(**extra))
    return [layout[i]["text"] for i in found]


BOOK = [
    line("Brown Butter Blondies", 30), line("Makes 16 blondies"), line("113 g / ½ cup butter", 11.2),
    line("Salted Caramel Sauce", 30), line("298 g / 1½ cups granulated sugar", 11.2),
    line("A Few Words on Caramel", 30), line("Caramel is sugar cooked until it browns."),
    line("CONTENTS", 30), line("1 COOKIES & BARS"),
]


class RecipeStartsTest(unittest.TestCase):
    def test_a_title_needs_a_yield_line(self):
        self.assertEqual(starts(BOOK), ["Brown Butter Blondies"])

    def test_title_then_ingredients(self):
        # The Fearless Baker's sauces have no yield line.
        self.assertEqual(starts(BOOK, TITLE_THEN_INGREDIENTS=True), ["Brown Butter Blondies", "Salted Caramel Sauce"])

    def test_title_then_ingredients_for_a_module_passed_as_is(self):
        # Cooking For Two passes its module, which names a style but has
        # no parse_ingredient_line (this crashed the 1.1.1 re-ingest).
        layout = BOOK[:5]
        found, _, _ = find_recipe_starts_by_size(
            [r["text"] for r in layout], layout,
            types.SimpleNamespace(TITLE_MIN_SIZE=27, YIELD_RE=re.compile(r"^Makes\b"),
                                  INGREDIENT_STYLE="metric_slash", TITLE_THEN_INGREDIENTS=True))
        self.assertEqual(len(found), 2)

    def test_component_title_inside_a_recipe(self):
        layout = [line("Caesar Salad", 30), line("Makes 4 servings"), line("1 head romaine", 11.3),
                  line("Caesar Salad Dressing", 15.0, bold=True), line("Makes about 1½ cups", 11.3, bold=True),
                  line("Garlic Croutons", 11.3, bold=True), line("These keep for a week.", 11.3),
                  # The end of a bold sentence isn't a title.
                  line("out so nicely?", 11.3, bold=True), line("Makes 8 servings", 11.3)]
        self.assertEqual(starts(layout), ["Caesar Salad"])
        self.assertEqual(starts(layout, COMPONENT_TITLE_MIN_SIZE=11.3), ["Caesar Salad", "Caesar Salad Dressing"])


class TitleAliasesTest(unittest.TestCase):
    def profile(self, aliases=None):
        module = types.ModuleType("test_book")
        module.INGREDIENT_STYLE = "metric_slash"
        if aliases:
            module.TITLE_ALIASES = aliases
        return Profile(module)

    def test_listed_aliases(self):
        self.assertEqual(self.profile({"Brioche Rolls": ["Brioche Dough"]}).title_aliases("BRIOCHE  ROLLS"),
                         ["Brioche Dough"])

    def test_ways_tail(self):
        # "1 recipe Béchamel" is HTCEV's "Béchamel Sauce, 11 Ways".
        self.assertEqual(self.profile().title_aliases("Béchamel Sauce, 11 Ways"), ["Béchamel Sauce"])
        self.assertEqual(self.profile().title_aliases("Braised Tempeh, Three Ways"), ["Braised Tempeh"])
        self.assertEqual(self.profile().title_aliases("Ways to Use Leftovers"), [])


class VariationNamesTest(unittest.TestCase):
    """Variation names after a VARIATIONS heading (made-up recipes)."""

    def names(self, text, **settings):
        module = types.ModuleType("test_book")
        module.INGREDIENT_STYLE = "metric_slash"
        for name, value in settings.items():
            setattr(module, name, value)
        return Profile(module).variation_names(text)

    def test_name_colon(self):
        text = ("Plum Jam\nMakes 2 cups\n1 pound plums\nCook it down.\nVARIATIONS\n"
                "Spiced Plum Jam: Add a cinnamon stick with the\nplums. Remove it before jarring.\n"
                "Mint: Stir in mint at the end.\n"
                "Mix the jam by hand: Use a wooden spoon.\n"
                "Ginger-Plum Jam: Add ginger.\n")
        # "Mint" is only a change, "Mix the jam by hand" an instruction.
        self.assertEqual(self.names(text), ["Spiced Plum Jam", "Ginger-Plum Jam"])

    def test_a_wrapped_line_isnt_a_name(self):
        text = ("Toast\nVariations\nGarlic Toast: Rub with garlic, then\nButtered Crumbs. Done.\n")
        self.assertEqual(self.names(text), ["Garlic Toast"])

    def test_no_heading_no_names(self):
        self.assertEqual(self.names("Toast\nGarlic Toast: Rub with garlic.\n"), [])
        self.assertEqual(self.names("Toast\nVariations\nGarlic Toast: Rub.\n", VARIATIONS_HEADING_RE=None), [])

    def test_book_patterns(self):
        # Name and a period (HTCEV); a name on its own line (Cooking For
        # Two), skipping how-to sidebars; capitals then the method
        # (Savory Baking); a bullet naming the dish (Salt Fat Acid Heat).
        from books import cooking_for_two, htcev, salt_fat_acid_heat, savory_baking
        self.assertEqual(self.names("Bean Salad\nVariations\nWhite Bean Salad. Use white beans.\n",
                                    VARIATION_NAME_RE=htcev.VARIATION_NAME_RE), ["White Bean Salad"])
        self.assertEqual(self.names("Lentil Stew\nVARIATIONS\nSmoky Lentil Stew\nAdd paprika.\n"
                                    "Preparing Lentils\nRinse them.\nSTORING LENTILS\nKeep them dry.\n",
                                    VARIATION_NAME_RE=cooking_for_two.VARIATION_NAME_RE),
                         ["Smoky Lentil Stew"])
        self.assertEqual(self.names("Corn Muffins\nVariations\nHONEY CORN MUFFINS Add honey.\n",
                                    VARIATION_NAME_RE=savory_baking.VARIATION_NAME_RE), ["HONEY CORN MUFFINS"])
        self.assertEqual(self.names("Herb Salsa\nVariations\n• To make Mint Salsa , use mint.\n",
                                    VARIATION_NAME_RE=salt_fat_acid_heat.VARIATION_NAME_RE), ["Mint Salsa"])


if __name__ == "__main__":
    unittest.main()


class StoredTextTest(unittest.TestCase):
    """1.3.2: what the PDFs got wrong in the stored text, fixed when it's
    read and at ingest (flag d7r4d; Milk Bar's run-on chapters)."""

    def test_book_on_pie_make_ahead_heading(self):
        from books import PROFILES
        text = "steps.\nM k Ah \ue0c4\n\ue0c4\ue0a5\nMak\ue0c7 Ahea\ue0c4 an\ue0c4 \ue0a5to\ue1feag\ue0c7\nKeeps 3 days."
        self.assertEqual(PROFILES["book_on_pie"].clean_text(text), "steps.\nMake Ahead and Storage\nKeeps 3 days.")

    def test_a_recipe_ends_where_the_chapter_does(self):
        from books import PROFILES
        text = "cream cheese skin\n3. Pour it out.\nOceanofPDF.com\nYou'd think because I'm from the South..."
        self.assertEqual(PROFILES["milk_bar"].split_recipe_end(text),
                         ("cream cheese skin\n3. Pour it out.", "You'd think because I'm from the South..."))
        self.assertEqual(PROFILES["milk_bar"].stored_recipe(text), "cream cheese skin\n3. Pour it out.")

    def test_elsewhere_only_the_watermark_goes(self):
        # The Fearless Baker's is a page break inside a recipe.
        from books import PROFILES
        text = "Apricot Cream Cake\nfirst page\nOceanofPDF.com\nsecond page"
        self.assertEqual(PROFILES["fearless_baker"].stored_recipe(text), "Apricot Cream Cake\nfirst page\nsecond page")

    def test_stored_text_by_book(self):
        from books import stored_text
        text = "x\nOceanofPDF.com\nnext chapter"
        self.assertEqual(stored_text(text, "Momofuku Milk Bar"), "x")
        self.assertEqual(stored_text(text, "Momofuku Milk Bar", recipe=False), "x\nnext chapter")
        self.assertEqual(stored_text(text, "The Fearless Baker"), "x\nnext chapter")

    def test_ingest_keeps_what_ran_on_as_its_own_chunk(self):
        from books import PROFILES
        from ingest_utils.chunking import chunk_recipe_aware
        milk_bar = PROFILES["milk_bar"]
        profile = types.SimpleNamespace(
            find_recipe_starts=lambda lines, layout=None: ([0], set()),
            find_section_starts=lambda lines, layout, consumed: [],
            split_recipe_end=milk_bar.split_recipe_end, clean_text=milk_bar.clean_text)
        lines = ["cream cheese skin", "3. Pour it out.", "OceanofPDF.com", "You'd think because..."]
        records = chunk_recipe_aware(lines, [(0, 1, True)], "Momofuku Milk Bar", profile)
        self.assertEqual([(r[0], r[1]) for r in records],
                         [("cream cheese skin\n3. Pour it out.", "recipe"), ("You'd think because...", "other")])
