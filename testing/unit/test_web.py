"""
Tests for the website (web/), using Flask's test client on temporary
folders. Nothing here needs the database or a model.

Run from app/:
    python3 -m unittest discover -s testing/unit -t .
"""

import html
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from testing.unit.test_chat_router import CANDIDATES  # (also stubs chromadb/ollama)

from chat import flags, store  # noqa: E402
from chat.state import ChatState, Numbered, Pending, RecipeRef  # noqa: E402
from common import accounts, models  # noqa: E402
from common.config import MODEL_TIMEOUT  # noqa: E402
from match_utils import dish_labels  # noqa: E402
from match_utils.matching import parse_have  # noqa: E402
from match_utils.recipe_index import load_index, save_index  # noqa: E402
from query_utils.title_lookup import candidates_from_index  # noqa: E402
from web import create_app  # noqa: E402
from web.auth import FAILURE_LIMIT, WAIT_SECONDS, Throttle  # noqa: E402
from web.routes import MAX_MESSAGE_CHARS, MAX_TITLE_CHARS  # noqa: E402

PASSWORD = "correct horse"


class WebCase(unittest.TestCase):
    https = False
    config = {"WTF_CSRF_ENABLED": False}

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.chats = os.path.join(self.root, "chats")
        self.users = os.path.join(self.root, "users.json")
        self.flags = os.path.join(self.root, "flags")
        patcher = mock.patch("web.routes.load_candidates", return_value=CANDIDATES)
        patcher.start()
        self.addCleanup(patcher.stop)
        accounts.set_password("levi", PASSWORD, self.users)
        self.app = create_app(self.chats, self.users, os.path.join(self.root, "secret.key"),
                              https=self.https, config=self.config, flags_dir=self.flags)
        self.client = self.app.test_client()

    def sign_in(self, client=None, name="levi", password=PASSWORD):
        return (client or self.client).post("/login", data={"username": name, "password": password})

    def user_dir(self, name="levi"):
        return os.path.join(self.chats, "users", name)

    def saved_chat(self, text="double the whipped cream", reply="Scaling it.", chat_id=None, user="levi"):
        chat = ChatState.new()
        if chat_id:
            chat.id = chat_id
        chat.add_user(text)
        if reply:
            chat.add_reply(reply)
        store.save(chat, self.user_dir(user))
        return chat

    def page(self, url):
        return self.client.get(url).get_data(as_text=True)


class ViewingTest(WebCase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.dir = self.user_dir()

    def test_no_chats_yet(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("No saved chats yet", response.get_data(as_text=True))

    def test_home_opens_the_latest_chat(self):
        older = self.saved_chat(chat_id="2026-11-01-0900-aaaa")
        newer = self.saved_chat(chat_id="2026-11-02-0900-bbbb")
        older.updated, newer.updated = "2026-11-01T09:00:00", "2026-11-02T09:00:00"
        store.save(older, self.dir)
        store.save(newer, self.dir)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith(f"/chats/{newer.id}"))

    def test_shows_the_conversation_and_the_list(self):
        chat = self.saved_chat()
        page = self.page(f"/chats/{chat.id}")
        self.assertIn("Scaling it.", page)
        self.assertIn(f'href="/chats/{chat.id}"', page)

    def test_message_text_is_escaped(self):
        chat = self.saved_chat(text="<script>alert(1)</script>", reply="<b>hi</b>")
        page = self.page(f"/chats/{chat.id}")
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("<b>hi", page)
        self.assertIn("&lt;script&gt;", page)

    def laid_out_chat(self, blocks):
        chat = self.saved_chat(reply=None)
        chat.add_reply("Hazelnut Thins, from BraveTart (p.12): ...", "ask", layout={"blocks": blocks})
        store.save(chat, self.dir)
        return chat

    def test_a_laid_out_reply_is_shown_as_its_layout(self):
        chat = self.laid_out_chat([
            {"kind": "title", "text": "Hazelnut Thins", "source": "BraveTart, p.12"},
            {"kind": "yield", "text": "Makes 20"},
            {"kind": "heading", "text": "Cake", "section": "ingredients"},
            {"kind": "ingredients", "section": "ingredients",
             "items": [{"text": "1 cup flour"}, {"text": "sugar", "original": "1 cup", "scaled": "2 cups",
                                                 "notes": ["rounded"]}]},
            {"kind": "choices", "items": [{"number": 3, "text": "Thins", "book": "BraveTart"}]},
            {"kind": "paragraph", "text": "Bake it.", "section": "steps"}])
        page = self.page(f"/chats/{chat.id}")
        self.assertRegex(page, r'<details class="section section-ingredients" open>\s*<summary>Ingredients</summary>')
        self.assertIn('<details class="section section-steps" open>', page)
        self.assertEqual(page.count("<details class=\"section"), 2)
        for html_part in ('<h3 class="recipe-title">Hazelnut Thins</h3>', '<p class="yield">Makes 20</p>',
                          "<h4>Cake</h4>", "<li>1 cup flour</li>", '<span class="amount">2 cups</span> sugar',
                          '<span class="was">(was 1 cup)</span>', '<li value="3">Thins', "<p>Bake it.</p>"):
            self.assertIn(html_part, page)
        self.assertNotIn("<pre>Hazelnut Thins, from", page)
        self.assertIn("<pre>double the whipped cream</pre>", page)       # her message is still plain text

    def focused_chat(self, factor=None):
        from chat.state import ScaleUsed
        chat = self.saved_chat()
        chat.focus.recipe = RecipeRef("pie-r1", "The Book On Pie", "Classic Whipped Cream")
        chat.focus.scale = ScaleUsed(factor) if factor else None
        store.save(chat, self.dir)
        return chat

    def test_the_top_bar_names_the_recipe_the_chat_is_on(self):
        page = self.page(f"/chats/{self.focused_chat(2.0).id}")
        self.assertRegex(page, r'<p id="focus-recipe" class="focus-recipe">Classic Whipped Cream '
                               r'<span class="book">· The Book On Pie</span> <span class="scale">· 2×</span></p>')

    def test_as_written_has_no_scale(self):
        page = self.page(f"/chats/{self.focused_chat(1.0).id}")
        self.assertIn("Classic Whipped Cream", page)
        self.assertNotIn('class="scale"', page)

    def test_no_recipe_leaves_it_empty(self):
        self.assertIn('<p id="focus-recipe" class="focus-recipe"></p>', self.page(f"/chats/{self.saved_chat().id}"))

    def test_a_delivered_reply_updates_it(self):
        body = self.client.get(f"/chats/{self.focused_chat().id}/status").get_data(as_text=True)
        self.assertIn('<p id="focus-recipe" class="focus-recipe" hx-swap-oob="true">Classic Whipped Cream', body)

    def test_a_layout_is_escaped(self):
        chat = self.laid_out_chat([{"kind": "paragraph", "text": "<script>alert(1)</script>"},
                                   {"kind": "ingredients", "items": [{"text": "<b>flour</b>"}]}])
        page = self.page(f"/chats/{chat.id}")
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("<b>flour", page)
        self.assertIn("&lt;b&gt;flour", page)

    def test_badly_formed_ids_never_reach_the_files(self):
        with mock.patch("web.routes.store.load") as load:
            for chat_id in ("nope", "..%5C..%5Csecret", "..%2F..%2Fsecret", "2026-11-01-0900-AAAA",
                            "2026-11-01-0900-aaaa.json", "2026-11-01-0900-aaaa%5C"):
                with self.subTest(chat_id):
                    self.assertEqual(self.client.get(f"/chats/{chat_id}").status_code, 404)
            load.assert_not_called()

    def test_stylesheet_and_scripts_are_linked_and_served(self):
        page = self.page("/")
        for link, url in (("href", "/static/style.css"), ("src", "/static/htmx.min.js"), ("src", "/static/app.js")):
            with self.subTest(url):
                self.assertIn(f'{link}="{url}"', page)
                with self.client.get(url) as response:
                    self.assertEqual(response.status_code, 200)

    def test_page_has_what_the_message_box_script_needs(self):
        page = self.page("/")
        for element in ('id="message"', 'id="send"', 'id="composer"', 'id="send-error"'):
            self.assertIn(element, page)

    def test_missing_chat_is_not_found(self):
        self.assertEqual(self.client.get("/chats/2026-11-01-0900-aaaa").status_code, 404)

    def test_unreadable_chat_is_counted_not_linked(self):
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "2026-11-01-0900-aaaa.json"), "w", encoding="utf-8") as f:
            f.write("not json")
        self.assertEqual(self.client.get("/chats/2026-11-01-0900-aaaa").status_code, 404)
        page = self.page("/")
        self.assertIn("1 saved chat couldn't be read", page)
        self.assertNotIn('href="/chats/2026-11-01-0900-aaaa"', page)

    def test_file_with_another_name_is_not_listed(self):
        chat = self.saved_chat(chat_id="handmade")
        self.assertNotIn(chat.title, self.page("/"))

    def test_unanswered_message_is_noted(self):
        chat = self.saved_chat(reply=None)
        self.assertIn("didn't get an answer", html.unescape(self.page(f"/chats/{chat.id}")))

    def test_viewing_does_not_save(self):
        chat = self.saved_chat()
        chat.focus.recipe = RecipeRef("gone-1", "Book A", "No Longer In The Book")
        store.save(chat, self.dir)
        path = os.path.join(self.dir, f"{chat.id}.json")
        with open(path, encoding="utf-8") as f:
            before = json.load(f)
        page = self.page(f"/chats/{chat.id}")
        self.assertIn("No Longer In The Book", page)
        self.assertIn("Not in the books anymore", page)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), before)


class SendingTest(WebCase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.dir = self.user_dir()
        self.answers = self.app.extensions["answers"]
        self.release = threading.Event()
        self.release.set()
        self.failure = None
        self.answers.work = self.fake_work

    def fake_work(self, directory, chat_id):
        self.release.wait(5)
        if self.failure:
            raise self.failure
        chat = store.load(chat_id, directory)
        chat.add_reply(f"Reply to: {chat.unanswered()}")
        store.save(chat, directory)

    def hold(self):
        """Keep the next reply in progress until the test is done with it."""
        self.release.clear()
        self.addCleanup(self.answers.join)
        self.addCleanup(self.release.set)

    def send(self, chat, text="how long does it chill?"):
        return self.client.post(f"/chats/{chat.id}/messages", data={"message": text},
                                headers={"HX-Trigger": "composer"})

    def after_match(self, have=("pecan", "half and half")):
        chat = self.saved_chat(reply=None)
        chat.add_reply("You have: ...", action="match")
        chat.focus.have = list(have)
        chat.focus.numbered = Numbered("match", [RecipeRef("a-1", "Book A", "Pie <One>"),
                                                 RecipeRef("a-2", "Book A", "It's Pie Two")])
        store.save(chat, self.dir)
        return chat

    def test_match_results_get_numbers_and_ingredient_tags(self):
        page = self.page(f"/chats/{self.after_match().id}")
        self.assertRegex(page, r"""hx-vals='\{"message": "1"\}'""")
        self.assertRegex(page, r"""hx-vals='\{"message": "2"\}'""")
        self.assertIn("remove half and half", page)
        self.assertIn('aria-label="Remove pecan"', page)
        self.assertIn('name="add"', page)
        self.assertIn("Pie &lt;One&gt;", page)

    def test_tapped_text_cannot_break_out_of_its_attribute(self):
        chat = self.after_match(have=["it's <b>"])
        page = self.page(f"/chats/{chat.id}")
        self.assertNotIn("<b> ✕", page)
        tapped = json.loads(re.search(r"hx-vals='(\{[^']*remove[^']*\})'", page).group(1))
        self.assertEqual(tapped["message"], "remove it's <b>")

    def test_which_one_list_gets_numbers_only(self):
        chat = self.after_match()
        chat.focus.pending = Pending("pick_recipe", "scale", "double the pie")
        store.save(chat, self.dir)
        page = self.page(f"/chats/{chat.id}")
        self.assertRegex(page, r"""hx-vals='\{"message": "1"\}'""")
        self.assertNotIn("remove", page)

    def test_batch_question_gets_batch_buttons(self):
        chat = self.saved_chat()
        chat.focus.pending = Pending("pick_batch", "scale", "double it", ["Full Batch", "Half Batch"])
        store.save(chat, self.dir)
        page = self.page(f"/chats/{chat.id}")
        self.assertRegex(page, r"""hx-vals='\{"message": "Half Batch"\}'""")

    def test_narrowing_question_gets_its_suggestions(self):
        chat = self.saved_chat()
        chat.focus.pending = Pending("narrow", "ask", "show me a cookie recipe",
                                     ["chocolate chip", "from The Cookie Book", "show them all"], "cookie recipes")
        store.save(chat, self.dir)
        page = self.page(f"/chats/{chat.id}")
        self.assertIn("Narrow it down", page)
        for option in ("chocolate chip", "from The Cookie Book", "show them all"):
            self.assertRegex(page, rf"""hx-vals='\{{"message": "{option}"\}}'""")

    def test_old_results_are_not_tappable_after_moving_on(self):
        chat = self.after_match()
        chat.add_user("how long does it chill?")
        chat.add_reply("About an hour.", action="ask")
        store.save(chat, self.dir)
        self.assertNotIn('hx-vals=\'{"message"', self.page(f"/chats/{chat.id}"))

    def test_nothing_tappable_while_working(self):
        chat = self.after_match()
        self.hold()
        self.send(chat)
        self.assertNotIn("hx-vals", self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True))

    def test_finished_reply_includes_its_buttons(self):
        chat = self.after_match()
        self.answers.work = lambda directory, chat_id: self._reply_match(directory, chat_id)
        self.send(chat, "add butter")
        self.answers.join()
        self.assertIn("remove pecan", self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True))

    def _reply_match(self, directory, chat_id):
        chat = store.load(chat_id, directory)
        chat.add_reply("You have: ...", action="match")
        store.save(chat, directory)

    def test_tap_sends_the_message_and_leaves_the_box_alone(self):
        chat = self.after_match()
        self.hold()
        body = self.client.post(f"/chats/{chat.id}/messages", data={"message": "1"}).get_data(as_text=True)
        self.assertEqual(self.saved(chat).unanswered(), "1")
        self.assertNotIn("<textarea", body)

    def test_add_box_sends_add(self):
        chat = self.after_match()
        self.hold()
        self.client.post(f"/chats/{chat.id}/messages", data={"add": " butter "},
                         headers={"HX-Trigger": "add-ingredient"})
        self.assertEqual(self.saved(chat).unanswered(), "add butter")

    def saved(self, chat):
        return store.load(chat.id, self.dir)

    def test_first_message_makes_a_chat_and_opens_it(self):
        response = self.client.post("/chats", data={"message": "double the cream"})
        self.answers.join()
        chats = store.list_chats(self.dir)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.headers["HX-Redirect"], f"/chats/{chats[0].id}")
        self.assertEqual(chats[0].title, "double the cream")
        self.assertEqual(chats[0].message_count, 2)

    def test_send_returns_her_message_and_thinking(self):
        chat = self.saved_chat()
        self.hold()
        body = self.send(chat, "<i>how long</i>").get_data(as_text=True)
        self.assertIn("&lt;i&gt;how long", body)
        self.assertIn('hx-trigger="every 2s"', body)
        self.assertIn('id="m3"', body)
        self.assertIn("Thinking", body)
        self.assertRegex(body, r'<textarea[^>]*hx-swap-oob')
        self.assertRegex(body, r'<button id="send"[^>]*hx-swap-oob="true"\s+disabled')

    def test_her_message_is_saved_before_the_reply(self):
        chat = self.saved_chat()
        self.hold()
        self.send(chat, "still here?")
        self.assertEqual(self.saved(chat).unanswered(), "still here?")

    def test_status_while_working_has_no_reply_and_keeps_checking(self):
        chat = self.saved_chat()
        self.hold()
        self.send(chat)
        body = self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True)
        self.assertIn("Thinking", body)
        self.assertNotIn("<article", body)

    def test_status_says_when_it_is_slow(self):
        chat = self.saved_chat()
        self.hold()
        self.send(chat)
        with mock.patch("web.routes.SLOW_AFTER_SECONDS", -1):
            self.assertIn("Still working", self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True))

    def test_finished_status_delivers_the_reply_once_and_stops_checking(self):
        chat = self.saved_chat()
        self.send(chat)
        self.answers.join()
        response = self.client.get(f"/chats/{chat.id}/status")
        body = response.get_data(as_text=True)
        self.assertIn("Reply to: how long does it chill?", body)
        self.assertNotIn("every 2s", body)
        self.assertEqual(response.headers["HX-Reswap"], "outerHTML show:#m4:top")
        self.assertRegex(body, r'<button id="send"[^>]*hx-swap-oob="true"\s*>')

    def test_a_delivered_reply_is_revealed_and_the_page_is_not(self):
        chat = self.saved_chat()
        self.send(chat)
        self.answers.join()
        self.assertIn('data-reveal="fast"', self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True))
        self.assertNotIn("data-reveal", self.page(f"/chats/{chat.id}"))

    def test_a_model_answer_is_revealed_at_reading_pace(self):
        chat = self.saved_chat(reply=None)
        chat.add_reply("Chill it for an hour.", "ask", model_calls=[{"job": "route", "model": "m", "seconds": 1},
                                                                    {"job": "answer", "model": "m", "seconds": 2}])
        store.save(chat, self.user_dir())
        self.assertIn('data-reveal="model"', self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True))

    def test_a_model_routed_reply_the_code_wrote_is_fast(self):
        chat = self.saved_chat(reply=None)
        chat.add_reply("Here it is.", "ask", model_calls=[{"job": "route", "model": "m", "seconds": 1}])
        store.save(chat, self.user_dir())
        self.assertIn('data-reveal="fast"', self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True))

    def test_a_second_message_waits_for_the_reply(self):
        chat = self.saved_chat()
        self.hold()
        self.send(chat, "first")
        body = self.send(chat, "second").get_data(as_text=True)
        self.assertNotIn("second", body)
        self.assertNotRegex(body, r"<textarea")     # what she typed stays in the box
        self.assertEqual(self.saved(chat).unanswered(), "first")

    def test_reloading_while_working_keeps_checking(self):
        chat = self.saved_chat()
        self.hold()
        self.send(chat)
        page = self.page(f"/chats/{chat.id}")
        self.assertIn("every 2s", page)
        self.assertNotIn("Answer it now", page)
        self.assertRegex(page, r'<button id="send"[^>]*\s+disabled')

    def test_page_offers_to_answer_after_a_restart(self):
        chat = self.saved_chat(reply=None)
        page = self.page(f"/chats/{chat.id}")
        self.assertIn("Answer it now", page)
        self.assertNotIn("every 2s", page)

    def test_answer_button_answers(self):
        chat = self.saved_chat(reply=None)
        self.hold()
        body = self.client.post(f"/chats/{chat.id}/answer").get_data(as_text=True)
        self.assertIn("every 2s", body)
        self.release.set()
        self.answers.join()
        self.assertIsNone(self.saved(chat).unanswered())
        self.assertEqual(len(self.saved(chat).messages), 2)

    def test_answer_button_on_an_answered_chat_shows_the_reply(self):
        chat = self.saved_chat()
        with mock.patch.object(self.answers, "submit") as submit:
            body = self.client.post(f"/chats/{chat.id}/answer").get_data(as_text=True)
        submit.assert_not_called()
        self.assertIn("Scaling it.", body)

    def test_failures_keep_the_message_and_offer_to_retry(self):
        for error, text in ((ConnectionError("down"), "couldn't reach the model"),
                            (TimeoutError("slow"), "took too long"),
                            (ValueError("secret detail"), "Something went wrong")):
            with self.subTest(text):
                self.failure = error
                chat = self.saved_chat(reply=None, chat_id=f"2026-11-01-0900-{len(text) % 10}abc")
                # The failure is logged with its traceback, for the server's log.
                with self.assertLogs("web.answers", "ERROR") as logged:
                    self.client.post(f"/chats/{chat.id}/answer")
                    self.answers.join()
                self.assertIn(f"Couldn't answer chat {chat.id}", logged.output[0])
                body = self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True)
                self.assertIn(text, html.unescape(body))
                self.assertIn("Answer it now", body)
                self.assertNotIn("secret detail", body)
                self.assertIsNotNone(self.saved(chat).unanswered())

    def test_retry_clears_the_failure(self):
        chat = self.saved_chat(reply=None)
        self.failure = ConnectionError("down")
        with self.assertLogs("web.answers", "ERROR"):
            self.client.post(f"/chats/{chat.id}/answer")
            self.answers.join()
        self.failure = None
        self.client.post(f"/chats/{chat.id}/answer")
        self.answers.join()
        self.assertIn("Reply to", self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True))

    def test_blank_or_huge_messages_are_refused(self):
        chat = self.saved_chat()
        for text in ("", "   \n ", "x" * (MAX_MESSAGE_CHARS + 1)):
            with self.subTest(len(text)):
                self.assertEqual(self.send(chat, text).status_code, 400)
        self.assertEqual(len(self.saved(chat).messages), 2)

    def test_another_accounts_chat_cannot_be_used(self):
        accounts.set_password("tester", PASSWORD, self.users)
        hers = self.saved_chat(text="private")
        other = self.app.test_client()
        self.sign_in(other, "tester")
        for response in (other.post(f"/chats/{hers.id}/messages", data={"message": "hi"}),
                         other.post(f"/chats/{hers.id}/answer"),
                         other.get(f"/chats/{hers.id}/status")):
            self.assertEqual(response.status_code, 404)
        self.assertEqual(len(self.saved(hers).messages), 2)

    def test_signed_out_htmx_request_goes_to_the_sign_in_page(self):
        chat = self.saved_chat()
        self.client.post("/logout")
        response = self.client.get(f"/chats/{chat.id}/status", headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.headers["HX-Redirect"], "/login")


class ManagingChatsTest(WebCase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.dir = self.user_dir()
        self.answers = self.app.extensions["answers"]
        self.release = threading.Event()
        self.answers.work = lambda *_: self.release.wait(5)

    def rename(self, chat, title="Sunday pies"):
        return self.client.post(f"/chats/{chat.id}/rename", data={"title": title})

    def working_on(self, chat):
        self.addCleanup(self.answers.join)
        self.addCleanup(self.release.set)
        self.client.post(f"/chats/{chat.id}/answer")

    def test_pencil_is_in_the_top_bar_and_x_in_the_list(self):
        chat = self.saved_chat()
        page = self.page(f"/chats/{chat.id}")
        header = page[page.index('class="chat-header"'):page.index("</header>")]
        side = page[page.index('id="chat-list"'):page.index("</nav>")]
        self.assertIn(f'hx-post="/chats/{chat.id}/rename"', header)
        self.assertNotIn("/delete", header)
        self.assertIn(f'hx-post="/chats/{chat.id}/delete"', side)
        self.assertIn("hx-confirm=", side)

    def test_only_the_open_chat_is_marked_open(self):
        first, second = self.saved_chat(chat_id="2026-11-01-0900-aaaa"), self.saved_chat(chat_id="2026-11-02-0900-bbbb")
        page = self.page(f"/chats/{first.id}")
        self.assertEqual(page.count('hx-vals=\'{"open": "1"}\''), 1)
        self.assertIn(f'href="/chats/{second.id}"', page)

    def test_new_chat_page_has_no_pencil(self):
        self.assertNotIn("/rename", self.page("/chats/new"))

    def test_confirm_text_names_the_chat_safely(self):
        chat = self.saved_chat(text='a "quoted" <b> name')
        page = self.page(f"/chats/{chat.id}")
        self.assertNotIn('a "quoted" <b>', page)
        self.assertIn("hx-confirm=\"Delete “a &#34;quoted&#34; &lt;b&gt; name”", page)

    def test_rename(self):
        chat = self.saved_chat()
        response = self.rename(chat, "  Sunday pies ")
        self.assertEqual(response.headers["HX-Redirect"], f"/chats/{chat.id}")
        saved = store.load(chat.id, self.dir)
        self.assertEqual(saved.title, "Sunday pies")
        self.assertEqual(saved.updated, chat.updated)   # doesn't move up the list
        self.assertEqual(len(saved.messages), 2)

    def test_a_renamed_chat_keeps_its_name_after_more_messages(self):
        chat = self.saved_chat()
        self.rename(chat)
        saved = store.load(chat.id, self.dir)
        saved.add_user("another message")
        self.assertEqual(saved.title, "Sunday pies")

    def test_rename_is_escaped(self):
        chat = self.saved_chat()
        self.rename(chat, '"><script>alert(1)</script>')
        self.assertNotIn("<script>alert", self.page(f"/chats/{chat.id}"))

    def test_bad_names_are_refused(self):
        chat = self.saved_chat()
        for title in ("", "   ", "x" * (MAX_TITLE_CHARS + 1)):
            with self.subTest(len(title)):
                self.assertEqual(self.rename(chat, title).status_code, 400)

    def test_deleting_the_open_chat_leaves_it(self):
        chat = self.saved_chat()
        response = self.client.post(f"/chats/{chat.id}/delete", data={"open": "1"})
        self.assertEqual(response.headers["HX-Redirect"], "/")
        self.assertEqual(store.list_chats(self.dir), [])
        self.assertEqual(self.client.get(f"/chats/{chat.id}").status_code, 404)

    def test_deleting_another_chat_only_removes_its_row(self):
        chat = self.saved_chat()
        response = self.client.post(f"/chats/{chat.id}/delete")
        self.assertEqual((response.status_code, response.get_data()), (200, b""))
        self.assertNotIn("HX-Redirect", response.headers)
        self.assertEqual(store.list_chats(self.dir), [])

    def test_both_wait_for_a_reply_in_progress(self):
        chat = self.saved_chat(reply=None)
        self.working_on(chat)
        self.assertEqual(self.rename(chat).status_code, 409)
        self.assertEqual(self.client.post(f"/chats/{chat.id}/delete").status_code, 409)
        self.assertEqual(store.load(chat.id, self.dir).title, chat.title)

    def test_another_accounts_chat_is_untouchable(self):
        accounts.set_password("tester", PASSWORD, self.users)
        hers = self.saved_chat()
        other = self.app.test_client()
        self.sign_in(other, "tester")
        self.assertEqual(other.post(f"/chats/{hers.id}/rename", data={"title": "x"}).status_code, 404)
        self.assertEqual(other.post(f"/chats/{hers.id}/delete").status_code, 404)
        self.assertEqual(store.load(hers.id, self.dir).title, hers.title)

    def test_changes_need_post(self):
        chat = self.saved_chat()
        self.assertEqual(self.client.get(f"/chats/{chat.id}/delete").status_code, 405)


class FlaggingTest(WebCase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.dir = self.user_dir()
        self.answers = self.app.extensions["answers"]
        self.release = threading.Event()
        self.answers.work = lambda *_: self.release.wait(5)

    def flag(self, chat, number=2, note="", client=None):
        return (client or self.client).post(f"/chats/{chat.id}/messages/{number}/flag", data={"note": note})

    def unflag(self, chat, number=2, client=None):
        return (client or self.client).post(f"/chats/{chat.id}/messages/{number}/unflag")

    def article(self, page, number):
        return re.search(rf'<article id="m{number}".*?</article>', page, re.S).group(0)

    def test_every_reply_has_a_grey_flag_and_her_messages_none(self):
        chat = self.saved_chat()
        page = self.page(f"/chats/{chat.id}")
        reply = self.article(page, 2)
        self.assertIn('<details class="flag">', reply)
        self.assertIn(f'hx-post="/chats/{chat.id}/messages/2/flag"', reply)
        self.assertIn(f'maxlength="{flags.MAX_NOTE_CHARS}"', reply)
        self.assertNotIn('class="flag', self.article(page, 1))

    def test_flag_with_a_note_turns_it_red(self):
        chat = self.saved_chat()
        response = self.flag(chat, note="  it tripled it  ")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertTrue(body.startswith('<article id="m2"'))
        self.assertIn('class="flag flagged"', body)
        self.assertIn(f'hx-post="/chats/{chat.id}/messages/2/unflag"', body)
        self.assertIn('hx-confirm="Remove this flag?"', body)
        self.assertIn("it tripled it", body)
        [f] = flags.all_flags(self.flags)[0]
        self.assertEqual((f.account, f.chat_id, f.message, f.note), ("levi", chat.id, 2, "it tripled it"))
        self.assertIn('class="flag flagged"', self.article(self.page(f"/chats/{chat.id}"), 2))

    def test_the_note_is_escaped(self):
        chat = self.saved_chat()
        body = self.flag(chat, note='"><script>alert(1)</script>').get_data(as_text=True)
        self.assertNotIn("<script>alert", body)

    def test_flagging_does_not_change_the_chat_file(self):
        chat = self.saved_chat()
        path = os.path.join(self.dir, f"{chat.id}.json")
        with open(path, encoding="utf-8") as f:
            before = f.read()
        self.flag(chat)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)

    def test_unflag_turns_it_grey_again(self):
        chat = self.saved_chat()
        self.flag(chat)
        body = self.unflag(chat).get_data(as_text=True)
        self.assertIn('<details class="flag">', body)
        self.assertEqual(flags.all_flags(self.flags), ([], []))

    def test_a_handled_flag_is_green_and_cannot_be_tapped(self):
        chat = self.saved_chat()
        self.flag(chat)
        [f] = flags.all_flags(self.flags)[0]
        flags.mark_handled(f.id, "1.1.2", self.flags)
        reply = self.article(self.page(f"/chats/{chat.id}"), 2)
        self.assertIn('<span class="flag handled" role="img" aria-label="Fixed"', reply)
        self.assertNotIn("hx-post", reply)
        self.assertNotIn("1.1.2", reply)
        self.assertEqual(self.unflag(chat).status_code, 400)
        self.assertEqual(flags.load(f.id, self.flags).status, flags.HANDLED)

    def test_only_replies_that_exist_can_be_flagged(self):
        chat = self.saved_chat()
        for number in (0, 1, 3):
            self.assertEqual(self.flag(chat, number).status_code, 404)
            self.assertEqual(self.unflag(chat, number).status_code, 404)
        self.assertEqual(flags.all_flags(self.flags), ([], []))

    def test_a_note_too_long_is_refused(self):
        chat = self.saved_chat()
        self.assertEqual(self.flag(chat, note="x" * (flags.MAX_NOTE_CHARS + 1)).status_code, 400)
        self.assertEqual(self.flag(chat, note="x" * flags.MAX_NOTE_CHARS).status_code, 200)

    def test_flagging_works_while_a_reply_is_worked_on(self):
        chat = self.saved_chat()
        chat.add_user("and now?")
        store.save(chat, self.dir)
        self.addCleanup(self.answers.join)
        self.addCleanup(self.release.set)
        self.client.post(f"/chats/{chat.id}/answer")
        self.assertEqual(self.flag(chat).status_code, 200)

    def test_another_account_cannot_flag_or_unflag(self):
        accounts.set_password("tester", PASSWORD, self.users)
        hers = self.saved_chat()
        self.flag(hers)
        other = self.app.test_client()
        self.sign_in(other, "tester")
        self.assertEqual(self.flag(hers, client=other).status_code, 404)
        self.assertEqual(self.unflag(hers, client=other).status_code, 404)
        self.assertEqual(len(flags.all_flags(self.flags)[0]), 1)

    def test_a_delivered_reply_has_a_flag(self):
        chat = self.saved_chat()
        body = self.client.get(f"/chats/{chat.id}/status").get_data(as_text=True)
        self.assertIn('<details class="flag">', body)

    def test_flags_need_post(self):
        chat = self.saved_chat()
        self.assertEqual(self.client.get(f"/chats/{chat.id}/messages/2/flag").status_code, 405)


class DishTypesTest(WebCase):
    """A shown recipe's dish types, and changing them (1.3.3)."""

    def setUp(self):
        super().setUp()
        self.index = os.path.join(self.root, "recipe_index.json")
        self.edits = os.path.join(self.root, "dish_type_edits.json")
        self.app.config.update(RECIPE_INDEX_PATH=self.index, DISH_EDITS_PATH=self.edits)
        save_index([{"recipe_id": "r1", "book": "BraveTart", "title": "Hazelnut Thins", "ingredients": [],
                     "optional": [], "dishes": ["cookie"]},
                    {"recipe_id": "r2", "book": "BraveTart", "title": "Lemon <Bars>", "ingredients": [],
                     "optional": [], "dishes": []}], self.index)
        # The page reads the index as it is, so a change shows on the next page.
        patcher = mock.patch("web.routes.load_candidates",
                             side_effect=lambda: candidates_from_index(load_index(self.index)))
        patcher.start()
        self.addCleanup(patcher.stop)
        repo = {"cookie": {"title_words": ["snickerdoodle"]}, "bar": {}, "chicken": {"implies": ["meat"]},
                "meat": {}}
        patcher = mock.patch.object(dish_labels, "load_universal",
                                    side_effect=lambda name, default: {"types": repo}
                                    if name == "dish_types.json" else default)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sign_in()
        self.dir = self.user_dir()

    def recipe_chat(self, title="Hazelnut Thins", book="BraveTart"):
        chat = self.saved_chat(reply=None)
        chat.add_reply(f"{title}, from {book} (p.12): ...", "ask", layout={"blocks": [
            {"kind": "title", "text": title, "source": f"{book}, p.12", "recipe": title, "book": book},
            {"kind": "paragraph", "text": "Bake it.", "section": "steps"}]})
        store.save(chat, self.dir)
        return chat

    def change(self, types=(), new="", confirm=False, title="Hazelnut Thins", book="BraveTart", shown=("cookie",),
               client=None):
        data = {"title": title, "book": book, "type": list(types), "shown": list(shown), "new": new}
        if confirm:
            data["confirm"] = "1"
        return (client or self.client).post("/recipes/dish-types", data=data)

    def saved(self):
        return {e["title"]: e["dishes"] for e in load_index(self.index)}

    def test_a_shown_recipe_lists_its_types(self):
        page = self.page(f"/chats/{self.recipe_chat().id}")
        self.assertRegex(page, r"Dish type: cookie\s*<span class=\"dish-change\">Change</span>")
        self.assertIn('<input type="checkbox" name="type" value="cookie" checked>', page)
        self.assertIn('<input type="hidden" name="title" value="Hazelnut Thins">', page)
        self.assertIn('hx-post="/recipes/dish-types"', page)
        self.assertRegex(page, r'<datalist id="dish-type-names">\s*<option value="bar"><option value="chicken">')

    def test_no_types_says_none_and_the_title_is_escaped(self):
        page = self.page(f"/chats/{self.recipe_chat('Lemon <Bars>').id}")
        self.assertIn("Dish types: none", page)
        self.assertIn('value="Lemon &lt;Bars&gt;"', page)
        self.assertNotIn("<Bars>", page)

    def test_no_line_for_an_old_reply_or_a_recipe_gone_from_the_index(self):
        chat = self.saved_chat(reply=None)
        chat.add_reply("Hazelnut Thins ...", "ask", layout={"blocks": [
            {"kind": "title", "text": "Hazelnut Thins", "source": "BraveTart, p.12"}]})
        store.save(chat, self.dir)
        self.assertNotIn("dish-types", self.page(f"/chats/{chat.id}"))
        self.assertNotIn('class="dish-types"', self.page(f"/chats/{self.recipe_chat('Pear Tart').id}"))

    def test_config_can_set_the_paths(self):
        app = create_app(self.chats, self.users, os.path.join(self.root, "secret.key"),
                         config={"RECIPE_INDEX_PATH": "i.json", "SHOW_DISH_TYPES": False})
        self.assertEqual((app.config["RECIPE_INDEX_PATH"], app.config["SHOW_DISH_TYPES"]), ("i.json", False))

    def test_turned_off(self):
        self.app.config["SHOW_DISH_TYPES"] = False
        page = self.page(f"/chats/{self.recipe_chat().id}")
        self.assertNotIn("dish-types", page)
        self.assertNotIn("dish-type-names", page)

    def test_untick_and_pick_another(self):
        response = self.change(types=[], new="Bars")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Dish type: bar", response.get_data(as_text=True))
        self.assertEqual(self.saved()["Hazelnut Thins"], ["bar"])
        self.assertIn("Dish type: bar", self.page(f"/chats/{self.recipe_chat().id}"))

    def test_implied_types_are_added(self):
        self.change(types=["cookie", "chicken"])
        self.assertEqual(self.saved()["Hazelnut Thins"], ["chicken", "cookie", "meat"])

    def test_a_new_type_is_asked_about_first(self):
        body = self.change(types=[], new="Pierogi").get_data(as_text=True)
        self.assertIn("“pierogi” isn't a dish type yet.", body)
        self.assertIn('name="confirm" value="1"', body)
        self.assertIn('<input type="checkbox" name="type" value="cookie">', body)   # still unticked
        self.assertIn("<details class=\"dish-edit\" open>", body)
        self.assertEqual(self.saved()["Hazelnut Thins"], ["cookie"])                # nothing saved yet
        body = self.change(types=["cookie"], new="Pierogi", confirm=True).get_data(as_text=True)
        self.assertIn("Dish types: cookie, pierogi", body)
        self.assertEqual(self.saved()["Hazelnut Thins"], ["cookie", "pierogi"])
        self.assertIn('<option value="pierogi">', self.page(f"/chats/{self.recipe_chat().id}"))

    def test_both_accounts_can_change_them(self):
        accounts.set_password("her", PASSWORD, self.users)
        other = self.app.test_client()
        self.sign_in(other, "her")
        self.assertEqual(self.change(types=["bar"], client=other).status_code, 200)
        with open(self.edits, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["recipes"][0]["by"], "her")

    def test_a_bad_name_says_why(self):
        body = self.change(types=["cookie"], new="2 cookies!").get_data(as_text=True)
        self.assertIn("A dish type is letters only", body)
        self.assertEqual(self.saved()["Hazelnut Thins"], ["cookie"])

    def test_refused(self):
        for data, status in [({"types": ["not a type"]}, 400), ({"title": ""}, 400), ({"book": "x" * 301}, 400),
                             ({"title": "Pear Tart"}, 404)]:
            with self.subTest(data=data):
                self.assertEqual(self.change(**data).status_code, status)
        self.assertEqual(self.saved()["Hazelnut Thins"], ["cookie"])

    def test_needs_a_sign_in(self):
        self.client.post("/logout")
        response = self.change(types=["bar"])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.saved()["Hazelnut Thins"], ["cookie"])


class PrintTest(WebCase):
    """Printing a recipe reply, or saving it as a PDF (1.3.5, flag ys90v)."""

    RECIPE = {"blocks": [
        {"kind": "note", "text": "Brown Butter Cream Cheese Frosting is a variation of it."},
        {"kind": "title", "text": "Lemon <Bars>", "source": "BraveTart, p.12", "recipe": "Lemon <Bars>",
         "book": "BraveTart"},
        {"kind": "yield", "text": "Makes 16", "section": "intro"},
        {"kind": "ingredients", "items": [{"text": "1 cup sugar"}], "section": "ingredients"},
        {"kind": "paragraph", "text": "Bake it.", "section": "steps"}]}
    SCALED = {"blocks": [
        {"kind": "title", "text": "Classic Whipped Cream", "source": "The Book On Pie, scaled",
         "recipe": "Classic Whipped Cream", "book": "The Book On Pie"},
        {"kind": "paragraph", "text": "Doubled."},
        {"kind": "ingredients", "section": "ingredients",
         "items": [{"text": "heavy cream", "original": "1 cup", "scaled": "2 cups", "notes": []}]}]}
    BOOK_TEXT = [{"kind": "yield", "text": "Makes 2 cups", "section": "intro"},
                 {"kind": "ingredients", "items": [{"text": "1 cup heavy cream"}], "section": "ingredients"},
                 {"kind": "paragraph", "text": "Whip to soft peaks.", "section": "steps"},
                 {"kind": "paragraph", "text": "Keeps a day.", "section": "notes"}]

    def setUp(self):
        super().setUp()
        self.sign_in()

    def chat_with(self, layout, action="ask"):
        chat = self.saved_chat(reply=None)
        chat.add_reply("the reply's text", action, layout=layout)
        store.save(chat, self.user_dir())
        return chat

    def test_a_recipe_reply_has_a_print_link(self):
        chat = self.chat_with(self.RECIPE)
        page = self.page(f"/chats/{chat.id}")
        self.assertIn(f'href="/chats/{chat.id}/messages/2/print"', page)
        self.assertIn('target="_blank" rel="noopener"', page)

    def test_a_list_or_plain_reply_has_none(self):
        listing = self.chat_with({"blocks": [{"kind": "paragraph", "text": "Which one?"},
                                             {"kind": "choices", "items": [{"number": 1, "text": "Pie"}]}]})
        plain = self.saved_chat()
        for chat in (listing, plain):
            with self.subTest(chat.id):
                self.assertNotIn("print-link", self.page(f"/chats/{chat.id}"))
                self.assertEqual(self.client.get(f"/chats/{chat.id}/messages/2/print").status_code, 404)

    def test_the_print_page(self):
        chat = self.chat_with(self.RECIPE)
        page = self.page(f"/chats/{chat.id}/messages/2/print")
        # Its title is the PDF's name; the title is escaped everywhere.
        self.assertIn("<title>Lemon &lt;Bars&gt;</title>", page)
        self.assertNotIn("<Bars>", page)
        self.assertIn('data-print="auto"', page)
        self.assertIn(f'href="/chats/{chat.id}#m2"', page)
        for section in ("Intro", "Ingredients", "Steps"):
            self.assertIn(f'<h2 class="section-name">{section}</h2>', page)
        self.assertIn("<li>1 cup sugar</li>", page)
        self.assertIn("Bake it.", page)
        self.assertIn("is a variation of it.", page)
        # Nothing to tap on paper: no boxes to open, no dish types to change.
        self.assertNotIn("<details", page)
        self.assertNotIn("dish-types", page)
        self.assertNotIn('id="message"', page)

    def test_a_scaled_reply_gets_the_recipes_steps(self):
        chat = self.chat_with(self.SCALED, "scale")
        with mock.patch("web.routes.candidate_text", return_value="the book's text") as text, \
                mock.patch("chat.layout.recipe", return_value=self.BOOK_TEXT) as laid_out:
            page = self.page(f"/chats/{chat.id}/messages/2/print")
        self.assertEqual(text.call_args.args[0].title, "Classic Whipped Cream")
        laid_out.assert_called_once_with("the book's text", "The Book On Pie")
        self.assertIn("<title>Classic Whipped Cream (scaled)</title>", page)
        self.assertRegex(page, r'<span class="amount">2 cups</span> heavy cream\s*<span class="was">\(was 1 cup\)')
        self.assertIn("Doubled.", page)
        self.assertIn("The steps are the book&#39;s, not scaled", page)
        self.assertIn("Whip to soft peaks.", page)
        self.assertIn("Keeps a day.", page)
        # The book's own yield and unscaled ingredients aren't printed.
        self.assertNotIn("Makes 2 cups", page)
        self.assertNotIn("1 cup heavy cream", page)

    def test_a_scaled_reply_whose_recipe_cant_be_found(self):
        scaled = json.loads(json.dumps(self.SCALED))
        scaled["blocks"][0]["recipe"] = "Gone Cream"
        chat = self.chat_with(scaled, "scale")
        page = self.page(f"/chats/{chat.id}/messages/2/print")
        self.assertIn("The recipe&#39;s steps couldn&#39;t be added", page)
        self.assertIn("2 cups", page)

    def test_refused(self):
        chat = self.chat_with(self.RECIPE)
        self.assertEqual(self.client.get(f"/chats/{chat.id}/messages/1/print").status_code, 404)  # hers
        self.assertEqual(self.client.get(f"/chats/{chat.id}/messages/9/print").status_code, 404)
        self.assertEqual(self.client.get("/chats/2026-01-01-0000-zzzz/messages/2/print").status_code, 404)
        # Another account's chat isn't there for this one.
        accounts.set_password("her", PASSWORD, self.users)
        other = self.app.test_client()
        self.sign_in(other, "her")
        self.assertEqual(other.get(f"/chats/{chat.id}/messages/2/print").status_code, 404)
        self.client.post("/logout")
        self.assertEqual(self.client.get(f"/chats/{chat.id}/messages/2/print").status_code, 302)


class HalfAndHalfTest(unittest.TestCase):
    def test_it_is_one_ingredient(self):
        for text in ("half and half", "Half And Half", "half-and-half"):
            with self.subTest(text):
                self.assertEqual(parse_have(f"pumpkin, {text}"), ["pumpkin", "half-and-half"])

    def test_other_ands_still_split(self):
        self.assertEqual(parse_have("pecans and lemons"), ["pecan", "lemon"])


class ModelTimeoutTest(unittest.TestCase):
    def test_kinds_of_failure(self):
        timeout = type("ReadTimeout", (Exception,), {})()
        connect = type("ConnectError", (Exception,), {})()
        self.assertTrue(models.is_timeout(timeout))
        self.assertFalse(models.is_connection_error(timeout))
        self.assertTrue(models.is_connection_error(connect))
        self.assertFalse(models.is_timeout(connect))

    def test_calls_have_a_time_limit(self):
        with mock.patch("common.models._client", None), mock.patch("common.models.ollama") as ollama:
            models.chat("test", [])
        ollama.Client.assert_called_once_with(timeout=MODEL_TIMEOUT)


class SecurityHtmxTest(WebCase):
    config = {}

    def test_chat_page_gives_htmx_the_token_and_it_is_accepted(self):
        token = re.search(r'name="csrf_token" value="([^"]+)"', self.page("/login")).group(1)
        self.client.post("/login", data={"username": "levi", "password": PASSWORD, "csrf_token": token})
        chat = self.saved_chat()
        self.app.extensions["answers"].work = lambda *_: None
        self.assertEqual(self.client.post(f"/chats/{chat.id}/messages", data={"message": "hi"}).status_code, 400)
        header = re.search(r"""hx-headers='\{"X-CSRFToken": "([^"]+)"\}'""", self.page(f"/chats/{chat.id}")).group(1)
        response = self.client.post(f"/chats/{chat.id}/messages", data={"message": "hi"},
                                    headers={"X-CSRFToken": header})
        self.assertEqual(response.status_code, 200)
        self.app.extensions["answers"].join()


class SignInTest(WebCase):
    def test_pages_need_a_sign_in(self):
        for url in ("/", "/chats/2026-11-01-0900-aaaa"):
            with self.subTest(url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response.location.endswith("/login"))

    def test_right_password_signs_in_and_out(self):
        self.assertEqual(self.sign_in().status_code, 302)
        self.assertIn("Signed in as levi", self.page("/"))
        self.client.post("/logout")
        self.assertTrue(self.client.get("/").location.endswith("/login"))

    def test_user_name_ignores_case(self):
        self.assertEqual(self.sign_in(name=" LEVI ").status_code, 302)

    def test_wrong_password_and_unknown_name_look_the_same(self):
        def without_token(response):    # the form token has the time in it
            return re.sub(r'value="[^"]+"', "", response.get_data(as_text=True))

        wrong = self.sign_in(password="nope nope")
        unknown = self.sign_in(name="nobody")
        self.assertEqual((wrong.status_code, without_token(wrong)), (401, without_token(unknown)))
        self.assertEqual(unknown.status_code, 401)

    def test_repeated_failures_wait_even_with_the_right_password(self):
        for _ in range(FAILURE_LIMIT):
            self.sign_in(password="nope nope")
        self.assertEqual(self.sign_in().status_code, 401)

    def test_changing_a_password_signs_out_other_devices(self):
        self.sign_in()
        accounts.set_password("levi", "a new password", self.users)
        self.assertTrue(self.client.get("/").location.endswith("/login"))

    def test_removed_account_is_signed_out(self):
        self.sign_in()
        accounts.remove("levi", self.users)
        self.assertTrue(self.client.get("/").location.endswith("/login"))

    def test_accounts_see_only_their_own_chats(self):
        accounts.set_password("tester", PASSWORD, self.users)
        hers = self.saved_chat(text="her private chat")
        self.sign_in(name="tester")
        self.assertEqual(self.client.get(f"/chats/{hers.id}").status_code, 404)
        self.assertNotIn("her private chat", self.page("/"))

    def test_terminal_chats_are_not_on_the_website(self):
        chat = ChatState.new()
        chat.add_user("a terminal chat")
        store.save(chat, self.chats)
        self.sign_in()
        self.assertNotIn("a terminal chat", self.page("/"))
        self.assertEqual([c.title for c in store.list_chats(self.chats)], ["a terminal chat"])


class SecurityTest(WebCase):
    config = {}                     # the real forgery protection

    def token(self, url="/login"):
        return re.search(r'name="csrf_token" value="([^"]+)"', self.page(url)).group(1)

    def test_post_without_a_token_is_refused(self):
        self.assertEqual(self.sign_in().status_code, 400)

    def test_post_with_a_token_works(self):
        response = self.client.post("/login", data={"username": "levi", "password": PASSWORD,
                                                    "csrf_token": self.token()})
        self.assertEqual(response.status_code, 302)

    def test_sign_out_needs_a_token(self):
        self.client.post("/login", data={"username": "levi", "password": PASSWORD, "csrf_token": self.token()})
        self.assertEqual(self.client.post("/logout").status_code, 400)
        self.assertIn("Signed in as levi", self.page("/"))

    def test_sign_out_by_get_is_refused(self):
        self.assertEqual(self.client.get("/logout").status_code, 405)

    def test_headers(self):
        headers = self.client.get("/login").headers
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["Cache-Control"], "no-store")

    def test_cookie_settings(self):
        cookie = self.client.get("/login").headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn("Secure", cookie)

    def test_oversized_request_is_refused(self):
        response = self.client.post("/login", data={"username": "x" * 70000})
        self.assertEqual(response.status_code, 413)

    def test_secret_key_survives_a_restart(self):
        path = os.path.join(self.root, "secret.key")
        self.assertEqual(create_app(self.chats, self.users, path).secret_key, self.app.secret_key)


class HttpsTest(WebCase):
    https = True

    def test_cookie_is_https_only(self):
        self.assertIn("Secure", self.sign_in().headers["Set-Cookie"])


class ThrottleTest(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.throttle = Throttle(clock=lambda: self.now)

    def fail_login(self, times=FAILURE_LIMIT, name="levi"):
        for _ in range(times):
            self.throttle.failed(name)

    def test_waits_only_after_the_limit(self):
        self.fail_login(FAILURE_LIMIT - 1)
        self.assertFalse(self.throttle.blocked("levi"))
        self.fail_login(1)
        self.assertTrue(self.throttle.blocked("levi"))

    def test_the_wait_ends(self):
        self.fail_login()
        self.now += WAIT_SECONDS + 1
        self.assertFalse(self.throttle.blocked("levi"))

    def test_one_name_does_not_affect_another(self):
        self.fail_login()
        self.assertFalse(self.throttle.blocked("tester"))


class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.path = os.path.join(self.root, "users.json")

    def test_password_is_not_stored(self):
        accounts.set_password("levi", PASSWORD, self.path)
        with open(self.path, encoding="utf-8") as f:
            self.assertNotIn(PASSWORD, f.read())

    def test_check(self):
        accounts.set_password("Levi", PASSWORD, self.path)
        self.assertTrue(accounts.check("levi", PASSWORD, self.path))
        self.assertFalse(accounts.check("levi", "wrong password", self.path))
        self.assertFalse(accounts.check("nobody", PASSWORD, self.path))

    def test_refuses_unsafe_names_and_short_passwords(self):
        for name in ("..", "a/b", "a\\b", "", "-x", "x" * 33):
            with self.subTest(name), self.assertRaises(accounts.AccountError):
                accounts.set_password(name, PASSWORD, self.path)
        with self.assertRaises(accounts.AccountError):
            accounts.set_password("levi", "short", self.path)

    def test_unsafe_name_in_the_file_is_ignored(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"format": accounts.FORMAT, "users": {"../evil": {"password": "x"}}}, f)
        self.assertEqual(accounts.load(self.path), {})

    def test_remove(self):
        accounts.set_password("levi", PASSWORD, self.path)
        self.assertTrue(accounts.remove("levi", self.path))
        self.assertFalse(accounts.remove("levi", self.path))
        self.assertEqual(accounts.load(self.path), {})

    def test_names(self):
        self.assertEqual(accounts.names(self.path), [])
        accounts.set_password("tester", PASSWORD, self.path)
        accounts.set_password("Levi", PASSWORD, self.path)
        self.assertEqual(accounts.names(self.path), ["levi", "tester"])


if __name__ == "__main__":
    unittest.main()
