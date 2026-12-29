"""
Tests for how the website lays replies out (chat/layout.py, 1.3.0):
recipes split into intro, yield, ingredients and steps with the PDF's
broken lines joined back up, scaled recipes, numbered lists grouped by
book, and the layout saved with the chat in a way 1.2.1 still opens.
The recipes here are made up in each book's style (the repository is
public). No model or database.

Run from the repo folder:
    python -m unittest discover -s testing/unit -t .
"""

import sys
import types
import unittest

for _name in ("chromadb", "ollama"):
    try:
        __import__(_name)
    except ImportError:
        sys.modules[_name] = types.ModuleType(_name)

from actions.ask import AskResult  # noqa: E402
from actions.scale import ScaleResult, Section  # noqa: E402
from books import profile_for  # noqa: E402
from chat import layout  # noqa: E402
from chat.state import ChatState, Turn  # noqa: E402
from query_utils.title_lookup import Candidate  # noqa: E402
from scale_utils.recipe_scaling import scale_ingredients  # noqa: E402

# BraveTart's shape: an ALL-CAPS title, intro, a YIELD line, amounts as
# "cups | ounces", steps under "Make the dough:", and named variations.
BRAVETART = """\
HAZELNUT THINS
These are the thin, crisp cookies I wanted every afternoon as a kid, the
kind that snap when you bend them and leave crumbs everywhere you go.
They keep for weeks in a tin, which is a good thing.
YIELD: about twenty 3-inch cookies | ACTIVE TIME: 20 minutes
1 cup | 4 ounces all-purpose flour
½ cup | 3½ ounces sugar
1 stick | 4 ounces unsalted butter, softened
¼ teaspoon baking soda
Make the dough:
Cream the butter and sugar in the bowl of a stand mixer until fluffy and
light, about 5 minutes. Add the flour and baking soda and mix on low
until smooth.
Wrap the dough in plastic and refrigerate until firm, at least 2 hours or
up to a week. Roll it out on a well-floured, cool work sur-
face as thin as you can.
Let’s get crazy!
LEMON: Add the grated zest of one lemon along with the sugar.
"""

# Dessert Person's shape: a "Season:" line, "Serves", equipment to
# skip (wrapped), and ALL-CAPS component labels.
DESSERT_PERSON = """\
Plum Snacking Cake
Season: Summer | Active Time: 30 minutes | Total Time: 1 hour
This is the cake to make when you have a few plums and no plans, the kind
of thing you can eat warm from the pan with your fingers.
Serves 8
Special Equipment: 8-inch square pan, stand mixer or a sturdy whisk and
a large bowl
CAKE
1 cup all-purpose flour (4.6 oz / 130g)
½ cup granulated sugar (3.5 oz / 100g)
2 large eggs (3.5 oz / 100g), at room temperature
TOPPING
2 tablespoons demerara sugar (0.9 oz / 25g)
Prepare the pan: Butter the pan and line it with a strip of parchment paper
so the cake lifts out.
Make the batter: Whisk the flour and sugar in a large bowl, then add the eggs.
"""


def blocks_of(kind, blocks):
    return [b for b in blocks if b["kind"] == kind]


class RecipeLayoutTest(unittest.TestCase):
    def setUp(self):
        self.blocks = layout.recipe(BRAVETART, "BraveTart")

    def test_the_title_is_left_to_the_reply(self):
        self.assertNotIn("HAZELNUT THINS", str(self.blocks))

    def test_the_intro_is_one_paragraph(self):
        first = self.blocks[0]
        self.assertEqual(first["kind"], "paragraph")
        self.assertTrue(first["text"].startswith("These are the thin, crisp cookies I wanted every afternoon as a kid, "
                                                 "the kind that snap"))
        self.assertTrue(first["text"].endswith("which is a good thing."))

    def test_the_yield_has_its_own_block(self):
        self.assertEqual(blocks_of("yield", self.blocks),
                         [{"kind": "yield", "text": "YIELD: about twenty 3-inch cookies | ACTIVE TIME: 20 minutes",
                           "section": "intro"}])

    def test_ingredients_are_a_list(self):
        [ingredients] = blocks_of("ingredients", self.blocks)
        self.assertEqual([i["text"] for i in ingredients["items"]],
                         ["1 cup | 4 ounces all-purpose flour", "½ cup | 3½ ounces sugar",
                          "1 stick | 4 ounces unsalted butter, softened", "¼ teaspoon baking soda"])

    def test_a_step_heading_ending_in_a_colon(self):
        self.assertIn({"kind": "heading", "text": "Make the dough", "section": "steps"}, self.blocks)

    def test_steps_are_joined_and_split_where_a_short_line_ends_a_sentence(self):
        texts = [b["text"] for b in blocks_of("paragraph", self.blocks)]
        self.assertIn("Cream the butter and sugar in the bowl of a stand mixer until fluffy and light, about 5 "
                      "minutes. Add the flour and baking soda and mix on low until smooth.", texts)
        self.assertTrue(any(t.startswith("Wrap the dough") for t in texts))

    def test_a_word_hyphenated_across_lines_is_joined(self):
        self.assertTrue(any("work sur-face as thin" in b["text"] for b in blocks_of("paragraph", self.blocks)))

    def test_a_list_after_the_steps_stays_a_list(self):
        """Ingredient lines the parser passed by, after the steps (How to
        Cook Everything Vegetarian's "Three Ways"), aren't run together."""
        text = BRAVETART + "CHOCOLATE: Make the dough as above, then work in:\n1 cup | 6 ounces chopped chocolate\n" \
                           "¼ cup | 1 ounce cocoa powder\nBake as directed.\n"
        blocks = layout.recipe(text, "BraveTart")
        self.assertEqual([i["text"] for i in blocks_of("ingredients", blocks)[-1]["items"]],
                         ["1 cup | 6 ounces chopped chocolate", "¼ cup | 1 ounce cocoa powder"])
        self.assertEqual(blocks_of("ingredients", blocks)[-1]["section"], "ingredients")
        self.assertEqual(blocks[-1], {"kind": "paragraph", "text": "Bake as directed.", "section": "steps"})

    def test_a_variation_starts_its_own_paragraph(self):
        texts = [b["text"] for b in blocks_of("paragraph", self.blocks)]
        self.assertIn("Let’s get crazy!", texts)
        self.assertIn("LEMON: Add the grated zest of one lemon along with the sugar.", texts)


class SectionsTest(unittest.TestCase):
    """Each block says which part of the recipe it's in, for the boxes."""

    def runs(self, text, book):
        return [name for name, _ in layout.sections(layout.recipe(text, book))]

    def test_intro_then_ingredients_then_steps(self):
        self.assertEqual(self.runs(BRAVETART, "BraveTart"), ["intro", "ingredients", "steps"])

    def test_components_and_equipment_are_in_the_ingredients(self):
        self.assertEqual(self.runs(DESSERT_PERSON, "Dessert Person"), ["intro", "ingredients", "steps"])

    def test_an_aside_starts_the_notes(self):
        text = BRAVETART + "DO AHEAD\nThe dough keeps for a week.\n"
        self.assertEqual(self.runs(text, "BraveTart")[-1], "notes")

    def test_a_variations_heading_in_mixed_case_starts_the_notes(self):
        text = DESSERT_PERSON + "Variations\nPlum and Almond: Add a handful of sliced almonds to the topping.\n"
        blocks = layout.recipe(text, "Dessert Person")
        self.assertEqual(blocks[-2], {"kind": "heading", "text": "Variations", "section": "notes"})
        self.assertEqual(blocks[-1]["section"], "notes")

    def test_runs_break_where_the_section_changes(self):
        blocks = [{"kind": "title", "text": "T"}, {"kind": "paragraph", "text": "a", "section": "intro"},
                  {"kind": "yield", "text": "b", "section": "intro"}, {"kind": "ingredients", "items": [],
                                                                       "section": "ingredients"}]
        self.assertEqual([(name, len(run)) for name, run in layout.sections(blocks)],
                         [(None, 1), ("intro", 2), ("ingredients", 1)])


class ComponentLayoutTest(unittest.TestCase):
    def setUp(self):
        self.blocks = layout.recipe(DESSERT_PERSON, "Dessert Person")

    def test_component_labels_are_headings_over_their_lists(self):
        kinds = [(b["kind"], b.get("text")) for b in self.blocks if b["kind"] in ("heading", "ingredients")]
        self.assertEqual(kinds, [("heading", "Cake"), ("ingredients", None), ("heading", "Topping"),
                                 ("ingredients", None)])

    def test_season_and_serves_lines_are_yields(self):
        self.assertEqual([b["text"] for b in blocks_of("yield", self.blocks)],
                         ["Season: Summer | Active Time: 30 minutes | Total Time: 1 hour", "Serves 8"])

    def test_a_wrapped_skipped_line_stays_one_paragraph(self):
        self.assertIn({"kind": "paragraph",
                       "text": "Special Equipment: 8-inch square pan, stand mixer or a sturdy whisk and a large bowl",
                       "section": "ingredients"}, self.blocks)

    def test_each_step_is_a_paragraph(self):
        texts = [b["text"] for b in blocks_of("paragraph", self.blocks)]
        self.assertIn("Prepare the pan: Butter the pan and line it with a strip of parchment paper so the cake "
                      "lifts out.", texts)
        self.assertIn("Make the batter: Whisk the flour and sugar in a large bowl, then add the eggs.", texts)


class PlainTextTest(unittest.TestCase):
    """When the layout would likely be wrong, the reply stays the book's lines."""

    def test_no_ingredients_found(self):
        self.assertIsNone(layout.recipe("HAZELNUT THINS\nJust a story about cookies, no list.\n", "BraveTart"))

    def test_a_book_without_a_module(self):
        self.assertIsNone(layout.recipe(BRAVETART, "Some Other Book"))

    def test_a_table(self):
        text = ("COUNTRY LOAF\nTHIS RECIPE MAKES 2 LOAVES.\nINGREDIENT\nQUANTITY\nWhite flour 900 g 7 cups\n"
                "Water 700 g 3 cups\n1. Mix the dough.\n")
        self.assertIsNone(layout.recipe(text, "Flour Water Salt Yeast"))


class ParagraphsTest(unittest.TestCase):
    def paragraphs(self, *lines):
        return layout.paragraphs([(line, False) for line in lines])

    def test_short_names_in_a_row_stay_apart(self):
        blocks = self.paragraphs("Recommended Crusts:", "Flaky Pie Dough", "Whole Wheat Pie Dough",
                                 "Graham Cracker Crust")
        self.assertEqual([b["text"] for b in blocks],
                         ["Recommended Crusts", "Flaky Pie Dough", "Whole Wheat Pie Dough", "Graham Cracker Crust"])

    def test_a_name_with_a_paragraph_under_it_is_a_heading(self):
        blocks = self.paragraphs("The dough keeps for a week in the refrigerator, well wrapped in plastic.",
                                 "Brown Butter Version",
                                 "Melt the butter and cook it until it smells nutty and the solids are brown, then")
        self.assertEqual(blocks[1], {"kind": "heading", "text": "Brown Butter Version"})

    def test_a_dash_at_the_end_runs_on(self):
        blocks = self.paragraphs("It will be a little messy and very hands-on—", "excellent for children.")
        self.assertEqual(blocks, [{"kind": "paragraph", "text": "It will be a little messy and very hands-on—excellent "
                                                                "for children."}])

    def test_a_blank_line_ends_a_paragraph(self):
        blocks = layout.paragraphs([("One thing", False), ("", True), ("another thing", False)])
        self.assertEqual(len(blocks), 2)


class ChoicesTest(unittest.TestCase):
    def test_a_list_by_book_gets_a_heading_per_book(self):
        blocks = layout.choices([(1, "Pumpkin Pie", "Book A"), (2, "Pumpkin Chiffon Pie", "Book A"),
                                 (3, "Pumpkin Pie", "Book B")])
        self.assertEqual(blocks, [{"kind": "heading", "text": "Book A"},
                                  {"kind": "choices", "items": [{"number": 1, "text": "Pumpkin Pie"},
                                                                {"number": 2, "text": "Pumpkin Chiffon Pie"}]},
                                  {"kind": "heading", "text": "Book B"},
                                  {"kind": "choices", "items": [{"number": 3, "text": "Pumpkin Pie"}]}])

    def test_a_list_in_another_order_names_each_book(self):
        blocks = layout.choices([(1, "A", "Book A"), (2, "B", "Book B"), (3, "C", "Book A")])
        self.assertEqual(blocks, [{"kind": "choices", "items": [{"number": 1, "text": "A", "book": "Book A"},
                                                                {"number": 2, "text": "B", "book": "Book B"},
                                                                {"number": 3, "text": "C", "book": "Book A"}]}])


def candidate(title="Hazelnut Thins", book="BraveTart"):
    return Candidate(title.lower(), book, title, [], {"page": "12", "page_confirmed": True})


class ReplyLayoutTest(unittest.TestCase):
    def test_a_recipe_reply_starts_with_its_title_and_book(self):
        result = AskResult("recipe", "hazelnut thins", recipe=candidate(), text=BRAVETART, note="The closest I found.")
        blocks = layout.of("ask", result)["blocks"]
        self.assertEqual(blocks[:2], [{"kind": "note", "text": "The closest I found."},
                                      {"kind": "title", "text": "Hazelnut Thins", "source": "BraveTart, p.12",
                                       "recipe": "Hazelnut Thins", "book": "BraveTart"}])

    def test_a_recipe_it_cannot_lay_out_has_none(self):
        result = AskResult("recipe", "x", recipe=candidate(), text="HAZELNUT THINS\nNo list here.\n")
        self.assertIsNone(layout.of("ask", result))

    def test_a_model_answer_has_none(self):
        self.assertIsNone(layout.of("ask", AskResult("answer", "why?", answer="Because.")))

    def test_match_results_have_none(self):
        self.assertIsNone(layout.of("match", object()))

    def test_a_list_keeps_its_numbers_and_the_hint(self):
        result = AskResult("choices", "thins", choices=[candidate("A"), candidate("B")], more=3)
        blocks = layout.of("ask", result)["blocks"]
        self.assertEqual(blocks[0], {"kind": "paragraph", "text": "I found 5 recipes for that. Which one?"})
        self.assertEqual([i["number"] for i in blocks[1]["items"]], [1, 2])
        self.assertIn("...and 3 more.", blocks[2]["text"])
        self.assertEqual(blocks[-1]["kind"], "note")

    def test_a_scaled_recipe(self):
        profile = profile_for("book_on_pie")
        ingredients = scale_ingredients([profile.parse_ingredient_line("200 g / 1 cup granulated sugar")], 2)
        result = ScaleResult("scaled", title="Hazelnut Thins", book="The Book On Pie", batch="", factor=2,
                             explanation="Doubled.", sections=[Section("Filling", False, ingredients)])
        blocks = layout.of("scale", result)["blocks"]
        self.assertEqual(blocks[0], {"kind": "title", "text": "Hazelnut Thins", "source": "The Book On Pie, scaled",
                                     "recipe": "Hazelnut Thins", "book": "The Book On Pie"})
        self.assertEqual(blocks[2], {"kind": "heading", "text": "Filling", "section": "ingredients"})
        self.assertEqual(blocks[3]["section"], "ingredients")
        self.assertNotIn("section", blocks[0])
        [item] = blocks[3]["items"]
        self.assertEqual(item["text"], "granulated sugar")
        self.assertIn("400 g", item["scaled"])
        self.assertIn("200 g", item["original"])

    def test_a_scaled_recipe_names_the_index_title_for_its_dish_types(self):
        """The scaled title is read from the recipe's text and can differ
        from the index's; the dish types are looked up by the index's."""
        profile = profile_for("book_on_pie")
        ingredients = scale_ingredients([profile.parse_ingredient_line("200 g / 1 cup granulated sugar")], 2)
        result = ScaleResult("scaled", recipe=candidate("Hazelnut Thins (Gluten-Free)", "The Book On Pie"),
                             title="HAZELNUT THINS", book="The Book On Pie", batch="Full Batch", factor=2,
                             explanation="Doubled.", sections=[Section(None, False, ingredients)])
        title = layout.of("scale", result)["blocks"][0]
        self.assertEqual((title["text"], title["recipe"]), ("HAZELNUT THINS (Full Batch)", "Hazelnut Thins (Gluten-Free)"))


class SavedLayoutTest(unittest.TestCase):
    def test_a_layout_is_saved_and_loaded_with_its_reply_number(self):
        chat = ChatState.new()
        chat.add_user("hazelnut thins")
        chat.add_reply("Hazelnut Thins...", "ask", layout={"blocks": [{"kind": "paragraph", "text": "Hi"}]})
        loaded = ChatState.from_dict(chat.to_dict())
        self.assertEqual(loaded.layouts, {"2": {"blocks": [{"kind": "paragraph", "text": "Hi"}]}})

    def test_a_reply_without_one_saves_nothing(self):
        chat = ChatState.new()
        chat.add_reply("Scaling it.")
        self.assertEqual(chat.layouts, {})

    def test_an_older_chat_opens(self):
        chat = ChatState.new()
        chat.add_reply("Scaling it.")
        data = chat.to_dict()
        del data["layouts"]
        self.assertEqual(ChatState.from_dict(data).layouts, {})

    def test_messages_keep_the_fields_1_2_1_reads(self):
        """1.2.1 builds each message with Turn(**fields), which refuses a
        field it doesn't know; the layout is kept beside the messages."""
        chat = ChatState.new()
        chat.add_reply("Hi", layout={"blocks": []})
        known = {"role", "text", "at", "action", "route", "model_calls"}
        self.assertEqual(set(chat.to_dict()["messages"][0]), known)
        self.assertEqual(set(Turn.__dataclass_fields__), known)


if __name__ == "__main__":
    unittest.main()
