"""
The real recipe index and database, with no model: searches, listings
and scaling that run on code alone. Also checks the index matches the
PDFs, so a stale index (a parser change without a rebuild) shows up.

Run from app/:
    python3 -m unittest discover -s testing/local -t .
"""

import unittest
from collections import Counter

from actions import ask, match, scale
from chat import turn
from chat.state import ChatState
from match_utils.recipe_index import load_index
from testing.local.needs import needs_database, needs_index, needs_search
from testing.local.test_pdfs import RECIPES


def titles(results):
    return [r["entry"]["title"] for r in results]


@needs_index
class IndexTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = load_index()

    def test_same_recipe_counts_as_the_pdfs(self):
        # Fails after a parser change until the index is rebuilt
        # (tools/build_recipe_index.py, or a re-ingest).
        counts = Counter(e["book"] for e in self.index)
        self.assertEqual(dict(counts), {book: n for book, (n, _) in RECIPES.items()})

    def test_listing(self):
        # 1.3.4: plus recipes with a variation of that name (The Book On
        # Pie's Pumpkin Sugar Pie and Pumpkin Cheesecake Pie, Chocolate Chip
        # Press-In Cookie Crust; BraveTart's Caramel Whipped Cream).
        for what, expected in (("pumpkin pie", 9), ("chocolate chip cookie", 19), ("whipped cream", 12)):
            with self.subTest(what=what):
                self.assertEqual(len(ask.list_recipes(what, f"show me my {what} recipes").choices), expected)

    def test_what_can_i_make(self):
        result = match.run("cinnamon, heavy cream")
        self.assertEqual(result.kind, "matches")
        self.assertEqual(len(result.missing_some), 34)
        self.assertIn("Apple Galette", titles(result.missing_some))

    def test_typo_is_corrected(self):
        result = match.run("cinammon, heavy cream")
        self.assertTrue(result.corrections)
        self.assertEqual(len(result.missing_some), 34)


@needs_database
class ScaleRealRecipeTest(unittest.TestCase):
    def test_double_by_name(self):
        result = scale.run("double the classic whipped cream")
        self.assertEqual((result.kind, result.title, result.book, result.factor),
                         ("scaled", "Classic Whipped Cream", "The Book On Pie", 2.0))

    def test_replay_of_a_real_chat(self):
        # Chat 2026-11-12-2136-xwhp, which needs no model.
        state = ChatState.new()
        listing = turn.respond(state, "show me my chocolate chip cookie recipes")
        self.assertEqual(len(listing.result.choices), 19)  # 18 before 1.3.4's variations
        shown = turn.respond(state, "12")
        self.assertEqual(shown.result.recipe.title, "Favorite Thin and Crispy")
        self.assertEqual(turn.respond(state, "triple it").result.factor, 3.0)
        self.assertEqual(turn.respond(state, "cut in in half").result.factor, 1.5)


@needs_database
@needs_search
class FindTheRightRecipeTest(unittest.TestCase):
    """1.1.3, from real chats (2026-11-06 and 2026-11-07); no model."""

    def test_butter_cream_from_a_book(self):
        result = ask.run("show me my butter cream recipe from dessert person")
        self.assertEqual((result.kind, result.recipe.title), ("recipe", "Silkiest Chocolate Buttercream"))

    def test_found_through_a_variation_says_so(self):
        result = ask.run("show me my brown butter cream cheese frosting")
        self.assertEqual((result.kind, result.recipe.title), ("recipe", "Classic Cream Cheese Frosting"))
        self.assertTrue(ask.variation_note(result).startswith("Brown Butter Cream Cheese Frosting is a variation"))

    def test_the_extra_thick_one(self):
        state = ChatState.new()
        turn.respond(state, "show me classic whipped cream")
        shown = turn.respond(state, "what about the extra-thick one")
        self.assertEqual(shown.result.recipe.title, "Extra-Thick and Creamy Whipped Cream")
        self.assertEqual(state.focus.recipe.title, "Extra-Thick and Creamy Whipped Cream")

    def test_the_one_from_another_book(self):
        state = ChatState.new()
        turn.respond(state, "show me the chocolate chip cookies from ratio")
        shown = turn.respond(state, "show me the one from dessert person")
        self.assertEqual((shown.result.recipe.title, shown.result.recipe.book),
                         ("Chocolate Chip Cookies", "Dessert Person"))


@needs_index
class MoreAndOrderTest(unittest.TestCase):
    def test_rarer_ingredients_break_a_tie(self):
        # A whipped cream once came first for these; the user moved the
        # fix into 1.1.3.
        result = match.run("pumpkin, cream cheese, heavy cream")
        self.assertIn("Pumpkin", titles(result.missing_some)[0])

    def test_more_shows_the_rest(self):
        state = ChatState.new()
        turn.respond(state, "cinnamon, heavy cream")
        self.assertEqual(len(state.focus.numbered.items), 15)
        more = turn.respond(state, "more")
        self.assertIn("  16. ", more.text)
        self.assertEqual(len(state.focus.numbered.items), 30)


@needs_index
class DishAndFilterTest(unittest.TestCase):
    """1.2.0: dish labels, filtering by an ingredient, narrowing."""

    @classmethod
    def setUpClass(cls):
        cls.index = load_index()

    def test_nearly_every_recipe_has_a_dish_type(self):
        # Fails on an index built before 1.2.0, or with the model down
        # for most of the build (tools/build_recipe_index.py).
        labeled = sum(1 for e in self.index if e.get("dishes"))
        self.assertGreater(labeled, 0.95 * len(self.index))

    def test_titles_that_name_a_type_have_it(self):
        by_title = {e["title"]: e for e in self.index}
        for title, dish in (("Brown Butter Chocolate Chip Cookies", "cookie"), ("Pumpkin Pie", "pie"),
                            ("Classic Guacamole", "dip")):
            with self.subTest(title=title):
                self.assertIn(dish, by_title[title]["dishes"])

    def test_cake_parts_arent_cakes(self):
        # Flag pfguy: set in dish_label_overrides.json. Their titles still
        # list them under "cake" (see BOOK_FORMATS.md Follow-ups).
        by_title = {(e["book"], e["title"]): e for e in self.index}
        for title, dish in (("Birthday Cake Crumb", "crust"), ("Birthday Cake Soak", "dessert sauce"),
                            ("Carrot Cake Truffles", "candy")):
            with self.subTest(title=title):
                self.assertEqual(by_title[("Momofuku Milk Bar", title)]["dishes"], [dish])

    def test_whole_dishes_arent_their_parts(self):
        # Flags gs3zu and a7mhc (1.3.0): the title rule (drop_parts) and
        # the overrides keep whole dishes out of the frosting, filling and
        # dessert sauce lists.
        by_title = {(e["book"], e["title"]): e for e in self.index}
        parts = {"frosting", "filling", "dessert sauce"}
        for book, title in (("What's For Dessert", "Coffee Stracciatella Semifreddo"),
                            ("The Book On Pie", "Caramelized Pie Crust"),
                            ("Dessert Person", "Blackberry Caramel Tart"), ("Dessert Person", "Meyer Lemon Tart"),
                            ("Genius Desserts", "Tiramisu"), ("Momofuku Milk Bar", "Birthday Layer Cake"),
                            ("The Complete Cooking For Two Cookbook", "Classic Filled Omelet"),
                            ("Savory Baking", "Brown Butter")):
            with self.subTest(title=title):
                self.assertFalse(parts & set(by_title[(book, title)]["dishes"]))
        # A sauce named as one keeps its type.
        self.assertIn("dessert sauce", by_title[("Ratio", "Basic Caramel Sauce")]["dishes"])

    def test_narrow_counts_are_what_picking_gives(self):
        # Flag exxq9 (1.3.0): "cake (22)" listed 30.
        state = ChatState.new()
        asked = turn.respond(state, "show me recipes that use buttermilk")
        offered = state.focus.pending.options[:2]
        for pick in offered:
            with self.subTest(pick=pick):
                fresh = ChatState.new()
                turn.respond(fresh, "show me recipes that use buttermilk")
                picked = turn.respond(fresh, pick)
                shown = len(picked.result.choices) + len(picked.result.rest)
                self.assertIn(f"{pick} ({shown})", asked.text)

    def test_a_books_recipes(self):
        # Flag 8b2ld (1.3.0).
        for message in ("show me the recipes from milk bar", "milk bar recipes"):
            with self.subTest(message=message):
                reply = turn.respond(ChatState.new(), message)
                self.assertEqual(reply.route.mode, "book")
                self.assertEqual({c.book for c in reply.route.choices}, {"Momofuku Milk Bar"})
                self.assertIn("recipes from Momofuku Milk Bar", reply.text)

    def test_just_filling_recipes(self):
        # Flag uqmhf (1.3.0): "filling recipes" got an excerpt answer.
        reply = turn.respond(ChatState.new(), "filling recipes")
        self.assertEqual((reply.route.how, reply.route.mode), ("rule", "list"))
        self.assertGreater(len(reply.result.choices) + len(reply.result.rest), 10)

    # Flag 3szr4 (1.3.1), fixed in 1.3.2.
    def test_narrowing_to_a_book_with_request_words(self):
        state = ChatState.new()
        turn.respond(state, "show me cookie recipes")
        reply = turn.respond(state, "show me just the ones from milk bar")
        self.assertEqual({c.book for c in reply.result.choices + reply.result.rest}, {"Momofuku Milk Bar"})

    # Flag ftxiu (1.3.1), fixed in 1.3.2.
    def test_narrowing_with_request_words(self):
        state = ChatState.new()
        turn.respond(state, "show me recipes that use buttermilk")
        reply = turn.respond(state, "just show me cakes")
        self.assertEqual(reply.route.mode, "choose")

    # Flag dk5u2 (1.3.1), fixed in 1.3.2.
    def test_let_me_see_my_recipes(self):
        reply = turn.respond(ChatState.new(), "let me see my filling recipes")
        self.assertEqual((reply.route.how, reply.route.mode), ("rule", "list"))

    # Flag d0c6s (1.3.1), fixed in 1.3.2.
    def test_a_list_cut_to_one_book(self):
        state = ChatState.new()
        turn.respond(state, "show me filling recipes")
        reply = turn.respond(state, "show me just the ones from milk bar")
        self.assertEqual(reply.result.kind, "choices")
        self.assertEqual({c.book for c in reply.result.choices + reply.result.rest}, {"Momofuku Milk Bar"})

    def test_back_to_an_earlier_menu(self):
        # Flag j6la5: "nevermind, show me the chicken ones" after picking cake.
        state = ChatState.new()
        turn.respond(state, "show recipes that use buttermilk")
        turn.respond(state, "cake")
        reply = turn.respond(state, "nevermind, show me the chicken ones")
        self.assertEqual(reply.route.how, "rule")
        self.assertTrue(reply.result.choices)
        self.assertTrue(all("chicken" in c.title.lower() or "chicken" in c.payload.get("dishes", [])
                            for c in reply.result.choices + reply.result.rest))

    def test_a_list_item_after_opening_another(self):
        # Flag 3w6b3.
        state = ChatState.new()
        turn.respond(state, "show me filling recipes")
        turn.respond(state, "show me the chocolate hazelnut ganache")
        reply = turn.respond(state, "mint cheesecake")
        self.assertEqual(reply.result.recipe.title, "Mint Cheesecake Filling")

    def test_text_the_pdfs_got_wrong(self):
        # Flag d7r4d, and Milk Bar's recipes running on into the next chapter.
        whipped = turn.respond(ChatState.new(), "show me the classic whipped cream recipe").text
        self.assertIn("Make Ahead and Storage", whipped)
        self.assertNotIn("Mak", whipped)
        skin = turn.respond(ChatState.new(), "show me cream cheese skin").text
        self.assertNotIn("OceanofPDF", skin)
        self.assertNotIn("brittle", skin)

    # Flag 89c7o, found testing 1.3.2, fixed in it.
    def test_just_the_ones_that_use(self):
        state = ChatState.new()
        turn.respond(state, "show me filling recipes")
        reply = turn.respond(state, "show me just the ones that use buttermilk")
        self.assertNotIn("just recipes", reply.text)
        self.assertEqual(reply.route.detail.split(" ")[:2], ["filter", "list"])

    # Flag 0y6i6, found testing 1.3.2, fixed in it.
    def test_go_back_and_then(self):
        state = ChatState.new()
        for message in ("show me recipes that use buttermilk", "show me the chicken ones"):
            turn.respond(state, message)
        reply = turn.respond(state, "nevermind, go back and show me the pies")
        self.assertIn("pie", reply.text.splitlines()[0])
        self.assertNotIn("Want to narrow it down?", reply.text)

    def test_pumpkin_pies_and_half_and_half(self):
        state = ChatState.new()
        turn.respond(state, "what pumpkin pie recipes do i have")
        uses = turn.respond(state, "do any of these use half and half")
        self.assertEqual(len(uses.result.choices), 2)
        without = turn.respond(ChatState.new(), "a pumpkin pie without half and half")
        # 7 since 1.3.4: two pies found by a pumpkin variation, filtered by
        # their own recipe's ingredients (BOOK_FORMATS.md Follow-ups).
        self.assertEqual(len(without.result.choices), 7)

    def test_a_dish_type_finds_untitled_recipes(self):
        found = {c.title for c in ask.list_recipes("cookie", "what cookie recipes do i have").choices}
        self.assertIn("Snickerdoodles", found)
        self.assertGreater(len(found), 150)

    def test_long_lists_ask_to_narrow(self):
        state = ChatState.new()
        reply = turn.respond(state, "show me a cookie recipe")
        self.assertIn("Want to narrow it down?", reply.text)
        narrowed = turn.respond(state, "a chocolate chip one")
        self.assertLessEqual(len(narrowed.result.choices) + len(narrowed.result.rest), 30)
        self.assertIn("Chocolate Chip Cookies", {c.title for c in narrowed.result.choices + narrowed.result.rest})


@needs_database
class LayoutTest(unittest.TestCase):
    """The website's recipe layout (chat/layout.py) over every recipe.
    PLAIN is how many recipes of each book are shown as the book's plain
    lines as of 1.3.0: Flour Water Salt Yeast's tables, and recipes with
    no ingredient list of their own. A parser change that makes more fall
    back fails here; tools/diagnostics/layout_report.py says which."""

    PLAIN = {"Flour Water Salt Yeast": 23, "How to Cook Everything Vegetarian": 1, "Momofuku Milk Bar": 7,
             "Savory Baking": 19}

    def test_no_more_recipes_fall_back_to_plain_text(self):
        from chat import layout
        from query_utils.retrieval import recipe_text_by_id

        plain = Counter(e["book"] for e in load_index()
                        if layout.recipe(recipe_text_by_id(e["recipe_id"]), e["book"]) is None)
        for book, n in plain.items():
            with self.subTest(book=book):
                self.assertLessEqual(n, self.PLAIN.get(book, 0))


if __name__ == "__main__":
    unittest.main()
