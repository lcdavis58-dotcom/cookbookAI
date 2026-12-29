"""
Going back to a list and reading replies to one (1.3.2): the lists kept
in focus.earlier, "back", cutting a list down by book or title words,
picking from it by name, asking words taken off a reply, and the model
reading a reply the rules couldn't (chat/list_reader.py), checked.
"""

import json
import unittest
from unittest import mock

from chat import narrow, turn
from chat.state import EARLIER_KEPT, ChatState, Focus, Numbered, RecipeRef
from query_utils.title_lookup import candidates_from_index
from chat.router import Router
from testing.unit.test_chat_narrow import CANDIDATES, ENTRIES, asked, entry, respond

PEANUT = "what peanut butter cookie recipes do i have"


def model_says(meaning, value=""):
    """A stand-in for the model reading a list reply."""
    content = json.dumps({"meaning": meaning, "value": value})
    return mock.patch("common.models.chat", return_value=({"message": {"content": content}}, 0.1))


class WithoutRequestTest(unittest.TestCase):
    def test_asking_words_come_off(self):
        for message, plain in (("just show me cakes", "cakes"),
                               ("let me see my filling recipes", "my filling recipes"),
                               ("show me just the ones from milk bar", "the ones from milk bar"),
                               ("nevermind, show me the chicken ones", "the chicken ones"),
                               ("can you show me the chocolate ones please", "the chocolate ones"),
                               ("no, the oatmeal ones", "the oatmeal ones"),
                               ("i'd like to see the cookies", "the cookies")):
            with self.subTest(message):
                self.assertEqual(narrow.without_request(message), plain)

    def test_meaning_is_kept(self):
        for message in ("no nuts", "showstopper cake", "seeded rye", "listen", "double it"):
            with self.subTest(message):
                self.assertEqual(narrow.without_request(message), message)

    def test_pointing_into_a_list(self):
        for message in ("the chicken ones", "just the cakes", "only those from milk bar", "from dessert person"):
            with self.subTest(message):
                self.assertTrue(narrow.points_into_list(message))
        for message in ("the one from dessert person", "chocolate chip", "show me a cookie recipe"):
            with self.subTest(message):
                self.assertFalse(narrow.points_into_list(message))

    def test_describe(self):
        self.assertEqual(narrow.describe("chicken", "recipes with buttermilk", []), "chicken recipes with buttermilk")
        self.assertEqual(narrow.describe("cakes", "recipes with buttermilk", []), "cakes with buttermilk")
        self.assertEqual(narrow.describe("", "cookie recipes", ["Pie Book"]), "cookie recipes from Pie Book")


class EarlierTest(unittest.TestCase):
    def numbered(self, title, source="ask"):
        return Numbered(source, [RecipeRef("r1", "Book", title)], what=title)

    def test_kept_newest_first_up_to_three(self):
        focus = Focus()
        for title in ("A", "B", "C", "D", "E"):
            focus.keep_earlier()
            focus.numbered = self.numbered(title)
        self.assertEqual([e.numbered.what for e in focus.earlier], ["D", "C", "B"][:EARLIER_KEPT])

    def test_match_results_arent_kept(self):
        focus = Focus(numbered=self.numbered("A", source="match"))
        focus.keep_earlier()
        self.assertEqual(focus.earlier, [])

    def test_saved_and_opened(self):
        state = asked()
        respond(state, "chocolate chip")
        opened = ChatState.from_dict(state.to_dict())
        self.assertEqual(len(opened.focus.earlier), 1)
        self.assertEqual(opened.focus.earlier[0].pending.kind, "narrow")
        self.assertEqual(opened.focus.numbered.what, "chocolate chip cookie recipes")

    def test_a_chat_from_before_still_opens(self):
        data = asked().to_dict()
        del data["focus"]["earlier"]
        del data["focus"]["numbered"]["what"]
        opened = ChatState.from_dict(data)
        self.assertEqual((opened.focus.earlier, opened.focus.numbered.what), ([], ""))


class BackTest(unittest.TestCase):
    def test_back_to_the_list_a_recipe_came_from(self):
        # Flag 3w6b3's "backwards in focus".
        state = ChatState.new()
        respond(state, PEANUT)
        respond(state, "3")
        result = respond(state, "back to the list")
        self.assertTrue(result.text.startswith("Back to the 8 peanut butter cookie recipes:"))
        self.assertEqual(state.focus.pending.kind, "pick_recipe")

    def test_back_to_a_narrowing_menu(self):
        state = asked()
        offered = list(state.focus.pending.options)
        respond(state, "chocolate chip")
        result = respond(state, "go back")
        self.assertIn("You have 34 cookie recipes. Want to narrow it down?", result.text)
        self.assertEqual((state.focus.pending.kind, state.focus.pending.options), ("narrow", offered))

    def test_back_twice(self):
        state = asked()
        respond(state, "chocolate chip")
        respond(state, "2")
        self.assertIn("Back to the 12 chocolate chip cookie recipes", respond(state, "back").text)
        self.assertIn("Want to narrow it down?", respond(state, "back").text)
        self.assertEqual(respond(state, "back").text, turn.NOTHING_TO_GO_BACK_TO)

    def test_back_isnt_title_words(self):
        state = asked()
        self.assertEqual(respond(state, "back").route.label, "rule: ask back")

    def test_back_and_then(self):
        # Flag 0y6i6: only went back.
        state = asked()
        respond(state, "chocolate chip")
        result = respond(state, "nevermind, go back and show me the oatmeal ones")
        self.assertIn("8 oatmeal cookie recipes", result.text)

    def test_titles_starting_with_back(self):
        for message in ("back to basics cake", "back and forth cookies", "backyard burgers"):
            with self.subTest(message):
                self.assertIsNone(Router(asked(), CANDIDATES).back_rule(message))


class CutTest(unittest.TestCase):
    def test_an_earlier_list(self):
        # Flag j6la5: "nevermind, show me the chicken ones" after picking
        # from the menu that offered them.
        state = asked()
        respond(state, "chocolate chip")
        result = respond(state, "nevermind, show me the oatmeal ones")
        self.assertIn("8 oatmeal cookie recipes. Which one?", result.text)
        self.assertIn("list -1", result.route.label)
        # It's on screen now, and the chocolate chip list is the earlier one.
        self.assertEqual([e.numbered.what for e in state.focus.earlier][:1], ["chocolate chip cookie recipes"])

    def test_the_list_on_screen_by_book(self):
        # Flag d0c6s: picked by a word instead.
        state = asked()
        respond(state, "show them all")
        result = respond(state, "show me just the ones from pie book")
        self.assertIn("14 cookie recipes from Pie Book. Which one?", result.text)

    def test_a_book_with_none(self):
        state = ChatState.new()
        respond(state, PEANUT)
        result = respond(state, "just the ones from the cookie book")
        self.assertEqual(result.text, "Cookie Book has none of these peanut butter cookie recipes.")

    def test_a_narrowing_answer_with_asking_words(self):
        # Flags ftxiu and 3szr4.
        state = asked()
        self.assertIn("8 oatmeal cookie recipes", respond(state, "just show me the oatmeal ones please").text)

    def test_a_book_not_in_the_list(self):
        shelf = candidates_from_index(ENTRIES + [entry("cake", "Vanilla Cake", book="Cake Book", dishes=("cake",))])
        state = ChatState.new()
        with mock.patch.object(turn.Router, "__init__", wraps_router(shelf)), \
                mock.patch("actions.ask.load_candidates", return_value=(shelf, "index")), \
                mock.patch("common.models.chat", return_value=({"message": {}}, 0.1)):
            turn.respond(state, "what cookie recipes do i have", shelf)
            result = turn.respond(state, "show me just the ones from cake book", shelf)
        self.assertEqual(result.text, "Cake Book has none of these cookie recipes.")
        self.assertEqual(state.focus.pending.kind, "narrow")

    def test_a_word_from_the_menu_before(self):
        # Flag igfni: "bread" off Dessert Person's menu, then "Dough",
        # also on that menu, opened "Brioche Dough" from the bread list.
        shelf = candidates_from_index(ENTRIES + [entry("cco", "Chewy Chocolate Chip Oatmeal Cookies")])
        state = ChatState.new()
        with mock.patch.object(turn.Router, "__init__", wraps_router(shelf)), \
                mock.patch("actions.ask.load_candidates", return_value=(shelf, "index")), \
                mock.patch("actions.ask.candidate_text", side_effect=lambda c: f"{c.title}\ntext"), \
                mock.patch("common.models.chat", return_value=({"message": {}}, 0.1)):
            turn.respond(state, "what cookie recipes do i have", shelf)
            self.assertIn("oatmeal", state.focus.pending.options)
            turn.respond(state, "chocolate chip", shelf)
            result = turn.respond(state, "Oatmeal", shelf)
            self.assertIn("9 oatmeal cookie recipes. Which one?", result.text)
            # More than the menu's word picks from the list on screen.
            state = ChatState.new()
            turn.respond(state, "what cookie recipes do i have", shelf)
            turn.respond(state, "chocolate chip", shelf)
            result = turn.respond(state, "chocolate chip oatmeal", shelf)
        self.assertEqual(result.route.detail, "by name")


def wraps_router(candidates):
    """Router.__init__ given these candidates whatever it's passed."""
    original = turn.Router.__init__

    def init(self, state, _candidates=None):
        original(self, state, candidates)
    return init


class PickByNameTest(unittest.TestCase):
    def test_after_opening_one(self):
        # Flag 3w6b3: "mint cheesecake" after opening a ganache from the list.
        state = ChatState.new()
        respond(state, PEANUT)
        respond(state, "1")
        # Only part of a title: on the list, one fits; in every book, three.
        result = respond(state, "cookies 5")
        self.assertEqual(result.route.label, "rule: ask list item by name")
        self.assertEqual(result.result.recipe.title, "Peanut Butter Cookies 5")

    def test_not_a_question(self):
        state = ChatState.new()
        respond(state, PEANUT)
        respond(state, "1")
        rules = Router(state, CANDIDATES)
        self.assertIsNone(rules.list_pick_rule("how long do cookies 5 keep?", None))
        self.assertIsNone(rules.list_pick_rule("double cookies 5", None))


class FilterWithAskingWordsTest(unittest.TestCase):
    def test_just_the_ones_that_use(self):
        # Flag 89c7o: "None of your just recipes use buttermilk."
        state = ChatState.new()
        respond(state, PEANUT)
        result = respond(state, "show me just the ones that use egg")
        self.assertEqual(result.route.label, "rule: ask filter list with egg")
        self.assertNotIn("just", result.text)


class ListRequestTest(unittest.TestCase):
    def test_let_me_see(self):
        # Flag dk5u2.
        result = respond(ChatState.new(), "let me see my peanut butter cookie recipes")
        self.assertEqual(result.route.label, "rule: ask list")
        self.assertIn("You have 8 peanut butter cookie recipes:", result.text)


class ModelReadsTheReplyTest(unittest.TestCase):
    def read(self, reply, meaning, value=""):
        state = asked()
        with model_says(meaning, value), mock.patch("actions.ask.retrieve", return_value=[]), \
                mock.patch("actions.ask.load_candidates", return_value=(CANDIDATES, "index")):
            return state, turn.respond(state, reply, CANDIDATES)

    def test_title_words(self):
        state, result = self.read("something oaty", "words", "oatmeal")
        self.assertIn("8 oatmeal cookie recipes", result.text)
        self.assertTrue(result.route.label.startswith("model: ask cut"))

    def test_a_book(self):
        _, result = self.read("the pie book ones I guess", "book", "Pie Book")
        self.assertIn("14 cookie recipes from Pie Book", result.text)

    def test_an_ingredient(self):
        _, result = self.read("anything without those peanuts", "without", "peanuts")
        self.assertIn("26 of these don't use peanuts", result.text)

    def test_everything(self):
        _, result = self.read("eh let me see everything", "all")
        self.assertIn("All 34 cookie recipes:", result.text)

    def test_answers_that_dont_check_out(self):
        for meaning, value in (("book", "Some Other Book"), ("words", "zucchini"), ("with", "unobtainium"),
                               ("pick", "Lasagna"), ("dance", "x"), ("other", "")):
            with self.subTest(meaning=meaning):
                state, result = self.read("hmm what about zucchini", meaning, value)
                self.assertTrue(result.text.startswith("None of your cookie recipes are"))
                self.assertEqual(state.focus.pending.kind, "narrow")

    def test_unreadable_or_unreachable(self):
        state = asked()
        with mock.patch("common.models.chat", side_effect=ConnectionError("down")):
            result = respond(state, "hmm what about zucchini")
        self.assertTrue(result.text.startswith("None of your cookie recipes are"))


class QuickBackTest(unittest.TestCase):
    def test_back_button_after_a_recipe_from_a_list(self):
        from web.routes import BACK_MESSAGE, quick_replies
        state = ChatState.new()
        respond(state, PEANUT)
        result = respond(state, "3")
        state.add_user("3")
        state.add_reply(result.text, "ask")
        self.assertEqual(quick_replies(state), {"back": BACK_MESSAGE})
        self.assertTrue(narrow.without_request(BACK_MESSAGE))


if __name__ == "__main__":
    unittest.main()


class HostileMessageTest(unittest.TestCase):
    """CodeQL (1.3.2): patterns that backtracked badly on long runs of
    spaces or repeated filler words. Every message is routed in well
    under a second at the website's 4,000-character limit."""
    LIMIT = 4000
    MESSAGES = (" " * LIMIT + "x", "hmm " * (LIMIT // 4) + "!", "ok" + " " * LIMIT + "!x",
                "go back" + " " * LIMIT + "x", "nevermind, " * (LIMIT // 11) + "back", ", " * (LIMIT // 2) + "?x",
                "a " * (LIMIT // 2) + "recipes x!", "\n" * LIMIT + "x", "just " * (LIMIT // 5) + "please")

    def test_patterns_are_fast(self):
        import time
        from chat import router
        patterns = [router.BACK_RE, router.BACK_THEN_RE, router.BARE_LIST_RE, router.DISH_FILTER_RE]
        for message in self.MESSAGES:
            with self.subTest(message=message[:20]):
                tidy = turn.tidy_spaces(message)
                start = time.perf_counter()
                for pattern in patterns:
                    pattern.match(tidy)
                narrow.without_request(message)
                self.assertLess(time.perf_counter() - start, 1.0)

    def test_tidy_spaces(self):
        self.assertEqual(turn.tidy_spaces("  just   show me \t cakes  "), "just show me cakes")
        self.assertEqual(turn.tidy_spaces("eggs\n\n  flour \nsugar"), "eggs\nflour\nsugar")
