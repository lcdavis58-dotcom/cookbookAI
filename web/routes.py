"""
The website's chat URLs, all requiring a sign-in. Each account's chats
are in its own folder, so one account has no way to name another's.

Sending a message takes two parts: the POST saves it and hands it to the
background worker (web/answers.py), then the page asks /status every two
seconds until the reply is saved. The #status element at the end of the
conversation is what those requests replace.

Only the worker saves a chat while it's answering, so viewing never
saves, and a new message, a rename or a delete is refused until the
reply is done. Flagging a reply as wrong doesn't touch the chat's file
(chat/flags.py keeps flags apart), so it works at any time.

A shown recipe lists its dish types under its title, and either account
can change them (1.3.3, match_utils/dish_edits.py). The types are looked
up in the index each time the page is drawn, not kept in the chat, so a
change shows everywhere that recipe is.

A recipe reply can be printed or saved as a PDF (1.3.5): its own page,
laid out from what the chat saved, scaled if the reply was.
"""

import os
import re

from flask import (Blueprint, abort, current_app, make_response, redirect, render_template, request,
                   url_for)
from flask_login import current_user, login_required

from chat import flags, layout, store
from chat.router import forget_candidates, load_candidates
from chat.state import ChatState, refresh
from match_utils import dish_edits
from match_utils.dish_labels import load_types
from query_utils.retrieval import candidate_text

# The shape of chat.state.new_id, e.g. 2026-11-06-1932-k4f2.
CHAT_ID = r"\d{4}-\d{2}-\d{2}-\d{4}-[a-z0-9]{4}"
MAX_MESSAGE_CHARS = 4000
MAX_TITLE_CHARS = 100
# A recipe's title or book sent back by the dish types form; the longest
# titles in the books are well under this.
MAX_RECIPE_CHARS = 300
SLOW_AFTER_SECONDS = 30

bp = Blueprint("chats", __name__)


@bp.before_request
@login_required
def require_login():
    """Every URL here needs a signed-in user."""


@bp.context_processor
def limits():
    return {"max_message_chars": MAX_MESSAGE_CHARS, "max_title_chars": MAX_TITLE_CHARS,
            "max_note_chars": flags.MAX_NOTE_CHARS, "max_type_chars": dish_edits.MAX_TYPE_CHARS}


_dishes_by_recipe = {"candidates": None, "dishes": {}}


def recipe_dishes(block):
    """A title block's recipe's dish types, as the index has them now, or
    None to show no line: they're turned off, the block is from before
    1.3.3 (no "recipe" or "book"), or the recipe isn't in the index."""
    if not current_app.config["SHOW_DISH_TYPES"] or not block.get("recipe") or not block.get("book"):
        return None
    candidates = load_candidates()
    if _dishes_by_recipe["candidates"] is not candidates:
        _dishes_by_recipe["dishes"] = {dish_edits.key(c.title, c.book): (c.payload or {}).get("dishes", [])
                                       for c in candidates}
        _dishes_by_recipe["candidates"] = candidates
    return _dishes_by_recipe["dishes"].get(dish_edits.key(block["recipe"], block["book"]))


@bp.context_processor
def dish_type_helpers():
    return {"recipe_dishes": recipe_dishes, "all_dish_types": all_dish_types,
            "printable": lambda shown: layout.title_block(shown) is not None}


def all_dish_types():
    """Every type's name, for the suggestions in the dish types box."""
    return sorted(load_types(edits_path=current_app.config["DISH_EDITS_PATH"]))


def chats_dir():
    """The signed-in user's folder, checked to be directly inside users/."""
    users = os.path.abspath(os.path.join(current_app.config["CHATS_DIR"], "users"))
    folder = os.path.abspath(os.path.join(users, current_user.name))
    if os.path.dirname(folder) != users:
        abort(404)
    return folder


def flags_dir():
    return current_app.config["FLAGS_DIR"]


def answers():
    return current_app.extensions["answers"]


def chat_list():
    """(chats that can be opened, how many saved chats can't be read). A
    file with any other kind of name has no URL, so it isn't listed."""
    summaries = store.list_chats(chats_dir())
    readable = [c for c in summaries if c.error is None and re.fullmatch(CHAT_ID, c.id)]
    return readable, sum(1 for c in summaries if c.error)


def load_chat(chat_id):
    try:
        return store.load(chat_id, chats_dir())
    except store.ChatFileError:
        abort(404)


def message_text():
    """The message in the form, or "add ..." from the ingredient box. The
    page's own limits already refuse bad ones, so this only stops
    hand-made requests."""
    add = request.form.get("add", "").strip()
    text = f"add {add}" if add else request.form.get("message", "").strip()
    if not text or len(text) > MAX_MESSAGE_CHARS:
        abort(400)
    return text


# What the "Back to the list" button sends (chat/router.py BACK_RE).
BACK_MESSAGE = "back to the list"


def quick_replies(chat):
    """What can be tapped under the latest reply, each sending the message
    she could have typed:
        numbers     (n, recipe) for a "which one?" list or match results
        batches     the batch sizes it's asking her to pick from
        narrow      ways to narrow a long list down (chat/narrow.py)
        have        the ingredients just searched, to remove or add to
        back        a recipe was opened from a list: the message that
                    shows the list again (1.3.2)"""
    if not chat.messages or chat.messages[-1].role != "assistant":
        return {}
    focus, action = chat.focus, chat.messages[-1].action
    if focus.pending and focus.pending.kind == "pick_batch":
        return {"batches": focus.pending.options}
    if focus.pending and focus.pending.kind == "narrow":
        return {"narrow": focus.pending.options}
    numbered = list(enumerate(focus.numbered.items, 1)) if focus.numbered else []
    if focus.pending and focus.pending.kind == "pick_recipe":
        return {"numbers": numbered}
    if action == "match" and not focus.pending and focus.have:
        return {"numbers": numbered if focus.numbered.source == "match" else [], "have": focus.have}
    if (action in ("ask", "scale") and not focus.pending and focus.recipe and focus.numbered
            and focus.numbered.source != "match"):
        return {"back": BACK_MESSAGE}
    return {}


def status_of(chat_id):
    """What #status should say: (the chat, template values). Checks the
    worker before reading the file, so a reply finishing in between is
    found on the next check instead of looking unanswered."""
    seconds = answers().seconds_working(chats_dir(), chat_id)
    chat = load_chat(chat_id)
    return chat, {"working": seconds is not None,
                  "slow": seconds is not None and seconds > SLOW_AFTER_SECONDS,
                  "unanswered": chat.unanswered() is not None,
                  "failure": answers().failure(chats_dir(), chat_id),
                  "quick": {} if seconds is not None else quick_replies(chat)}


def reveal_pace(message):
    """How fast the page shows a new reply word by word (web/static/app.js):
    "model" at reading pace for an answer the model wrote, "fast" for one
    the code put together (a recipe, a list), so it doesn't all appear at
    once but she isn't kept waiting either."""
    written = any(call.get("job", "").startswith("answer") for call in message.model_calls)
    return "model" if written else "fast"


def status_response(chat_id, deliver_reply=False):
    """The new #status. deliver_reply: the page is waiting on a reply, so
    if it's done, include it, to be revealed word by word, and scroll to
    its start."""
    chat, status = status_of(chat_id)
    finished = deliver_reply and not status["working"] and not status["unanswered"] and chat.messages
    reply = chat.messages[-1] if finished else None
    response = make_response(render_template(
        "_status.html", chat=chat, status=status, oob=True,
        reply=reply, reveal=reveal_pace(reply) if reply else None, number=len(chat.messages)))
    if finished:
        response.headers["HX-Reswap"] = f"outerHTML show:#m{len(chat.messages)}:top"
    return response


@bp.get("/")
def index():
    chats, broken = chat_list()
    if chats:
        return redirect(url_for("chats.show", chat_id=chats[0].id))
    return render_template("chat.html", chats=chats, broken=broken, chat=None, gone=[], status=None)


@bp.get("/chats/new")
def new():
    chats, broken = chat_list()
    return render_template("chat.html", chats=chats, broken=broken, chat=None, gone=[], status=None)


@bp.post("/chats")
def create():
    """Start a chat with its first message, then open it."""
    chat = ChatState.new()
    chat.add_user(message_text())
    answers().submit(chats_dir(), chat.id, before=lambda: store.save(chat, chats_dir()))
    return go_to(url_for("chats.show", chat_id=chat.id))


@bp.get("/chats/<chat_id:chat_id>")
def show(chat_id):
    chat, status = status_of(chat_id)
    candidates = load_candidates()
    # An empty index means it's missing, not that every recipe is gone.
    gone = refresh(chat, candidates) if candidates else []
    chats, broken = chat_list()
    flagged = flags.for_chat(current_user.name, chat_id, flags_dir())
    return render_template("chat.html", chats=chats, broken=broken, chat=chat, gone=gone, status=status,
                           flagged=flagged)


@bp.post("/chats/<chat_id:chat_id>/messages")
def send(chat_id):
    """Save her message and start on the reply. Returns her message, for
    the conversation, followed by the "thinking" status."""
    text = message_text()
    folder = chats_dir()

    def save():
        chat = load_chat(chat_id)
        chat.add_user(text)
        store.save(chat, folder)

    if not answers().submit(folder, chat_id, before=save):
        return status_response(chat_id)     # a reply is in progress; her text stays in the box
    chat, status = status_of(chat_id)
    # Only the message form empties the message box: tapping a button
    # mustn't lose something she was in the middle of typing.
    return render_template("_sent.html", chat=chat, status=status, oob=True, message=chat.messages[-1],
                           number=len(chat.messages), clear_box=request.headers.get("HX-Trigger") == "composer")


def go_to(url):
    """Tell HTMX to load a whole new page."""
    response = make_response("", 204)
    response.headers["HX-Redirect"] = url
    return response


def change_chat(chat_id, change):
    """Rename or delete, refused (409) while a reply is being worked on."""
    if not answers().while_idle(chats_dir(), chat_id, change):
        abort(409)


@bp.post("/chats/<chat_id:chat_id>/rename")
def rename(chat_id):
    title = request.form.get("title", "").strip()
    if not title or len(title) > MAX_TITLE_CHARS:
        abort(400)

    def save():
        chat = load_chat(chat_id)
        chat.title = title
        store.save(chat, chats_dir())

    change_chat(chat_id, save)
    return go_to(url_for("chats.show", chat_id=chat_id))


@bp.post("/chats/<chat_id:chat_id>/delete")
def delete(chat_id):
    """The chat being read has to be left; any other just leaves the list
    (the empty response replaces its row)."""
    load_chat(chat_id)                      # 404 if it isn't this account's
    change_chat(chat_id, lambda: store.delete(chat_id, chats_dir()))
    return go_to(url_for("chats.index")) if request.form.get("open") else ""


@bp.post("/chats/<chat_id:chat_id>/answer")
def answer(chat_id):
    """The "Answer it now" button. If the reply turns out to exist
    already, it's returned instead of being answered twice."""
    if load_chat(chat_id).unanswered() is not None:
        answers().submit(chats_dir(), chat_id)
    return status_response(chat_id, deliver_reply=True)


def reply_number(chat, number):
    """404 unless message number (counting from 1) is one of the chat's replies."""
    if not 1 <= number <= len(chat.messages) or chat.messages[number - 1].role != "assistant":
        abort(404)


def flagged_message(chat, number):
    """The reply, drawn again with its flag as it is now."""
    return render_template("_message.html", chat=chat, message=chat.messages[number - 1], number=number,
                           flag=flags.find(current_user.name, chat.id, number, flags_dir()))


@bp.post("/chats/<chat_id:chat_id>/messages/<int:number>/flag")
def flag(chat_id, number):
    """Flag a reply as wrong, with an optional note on what was wrong."""
    note = request.form.get("note", "").strip()
    if len(note) > flags.MAX_NOTE_CHARS:
        abort(400)
    chat = load_chat(chat_id)
    reply_number(chat, number)
    flags.flag(chat, number, current_user.name, note, flags_dir())
    return flagged_message(chat, number)


@bp.post("/chats/<chat_id:chat_id>/messages/<int:number>/unflag")
def unflag(chat_id, number):
    """Take a flag back. A handled one stays: the page has no button for
    it, so only a hand-made request gets here."""
    chat = load_chat(chat_id)
    reply_number(chat, number)
    try:
        flags.unflag(current_user.name, chat_id, number, flags_dir())
    except flags.FlagError:
        abort(400)
    return flagged_message(chat, number)


def recipe_blocks(title):
    """The recipe a scaled reply's title block names, laid out as it's
    shown (chat/layout.recipe), for its steps; None when it can't be found
    (a reply from before 1.3.3 names none) or read."""
    if not title.get("recipe") or not title.get("book"):
        return None
    wanted = dish_edits.key(title["recipe"], title["book"])
    found = next((c for c in load_candidates() if dish_edits.key(c.title, c.book) == wanted), None)
    if found is None:
        return None
    return layout.recipe(candidate_text(found), found.book)


@bp.get("/chats/<chat_id:chat_id>/messages/<int:number>/print")
def print_reply(chat_id, number):
    """A recipe reply on a page of its own, to print or save as a PDF
    (1.3.5): laid out as in the chat, without the chat around it, and
    scaled if the reply was. The browser's print dialog opens with it
    (app.js); its title is the name the PDF is offered under."""
    chat = load_chat(chat_id)
    reply_number(chat, number)
    shown = chat.layouts.get(str(number))
    title = layout.title_block(shown)
    if title is None:
        abort(404)
    steps = recipe_blocks(title) if layout.is_scaled(shown) else None
    return render_template("print.html", chat=chat, number=number, title=layout.print_title(shown),
                           shown={"blocks": layout.print_blocks(shown, steps)})


def dish_types_line(title, book, dishes, ticked=None, ask_new=None, problem=None):
    return render_template("_dish_types.html", recipe=title, book=book, dishes=dishes,
                           ticked=dishes if ticked is None else ticked, ask_new=ask_new, problem=problem)


@bp.post("/recipes/dish-types")
def dish_types():
    """Save the types ticked in a recipe's dish types box, plus the one
    typed into it, if any. A typed name that isn't a type yet is asked
    about first ("Add it as a new dish type?"); the box's own suggestions
    refuse nothing else. Returns the recipe's line, drawn again."""
    title, book = request.form.get("title", ""), request.form.get("book", "")
    if not title or not book or len(title) > MAX_RECIPE_CHARS or len(book) > MAX_RECIPE_CHARS:
        abort(400)
    edits_path = current_app.config["DISH_EDITS_PATH"]
    types = load_types(edits_path=edits_path)
    ticked = request.form.getlist("type")
    if any(t not in types for t in ticked):
        abort(400)
    chosen = list(dict.fromkeys(ticked))
    typed = request.form.get("new", "").strip()
    current = request.form.getlist("shown")
    if typed:
        name = dish_edits.type_name(typed, types)
        if name is None:
            return dish_types_line(title, book, current, ticked, problem=(
                f"A dish type is letters only, at most {dish_edits.MAX_TYPE_CHARS} of them."))
        if name not in types and not request.form.get("confirm"):
            return dish_types_line(title, book, current, ticked, ask_new=name)
        if name not in chosen:
            chosen.append(name)
    if len(chosen) > dish_edits.MAX_TYPES:
        return dish_types_line(title, book, current, ticked, problem=(
            f"A recipe can have at most {dish_edits.MAX_TYPES} dish types."))
    try:
        dishes = dish_edits.set_types(title, book, chosen, current_user.name, edits_path,
                                      current_app.config["RECIPE_INDEX_PATH"])
    except dish_edits.NoRecipe:
        abort(404)
    except dish_edits.EditError:
        return dish_types_line(title, book, current, ticked, problem=(
            "That couldn't be saved: the saved dish type changes can't be read."))
    forget_candidates()
    return dish_types_line(title, book, dishes)


@bp.get("/chats/<chat_id:chat_id>/status")
def status(chat_id):
    return status_response(chat_id, deliver_reply=True)
