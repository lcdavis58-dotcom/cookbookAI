"""
Reading a reply to a list with the model (1.3.2), only when the rules
(chat/router.py, chat/narrow.py) couldn't: "something chocolatey but
not too sweet", "the ones my mom would like from the pie book". The
model picks one meaning from a fixed set and the words that go with it;
the router checks the answer against the list before using it
(Router.list_reply_route), so the model can't invent a recipe, book or
ingredient. Anything it can't place is "other", and the message goes on
to the usual router model as before.

    pick      one recipe on the list: its number or title
    words     title words to cut the list down by ("chocolate chip")
    book      a book's name
    with      recipes that use an ingredient
    without   recipes that don't
    all       show the whole list
    back      the list before this one
    other     none of these
"""

import json

from common import models

MEANINGS = ("pick", "words", "book", "with", "without", "all", "back", "other")
# Titles shown to the model, so a "pick" can name one.
TITLES_SHOWN = 20

PROMPT = """A person is choosing from a list of recipes in a chat. Read her
reply and say what she wants, as JSON: {"meaning": ..., "value": ...}.

meaning is one of:
  "pick"     she wants one recipe on the list; value: its number or title
  "words"    she wants the recipes whose titles have certain words; value:
             those words, as they'd appear in a title ("chocolate chip")
  "book"     she wants the recipes from one cookbook; value: the book's
             name, exactly as listed below
  "with"     she wants the recipes that use an ingredient; value: it
  "without"  she wants the recipes that don't use an ingredient; value: it
  "all"      she wants to see the whole list; value: ""
  "back"     she wants the list she saw before this one; value: ""
  "other"    she's asking something else, or you can't tell; value: ""

Use only words she wrote, or a book from the list of books. If you're not
sure, answer "other"."""


def read(message, what, titles, options, books):
    """{"meaning", "value"} for her reply, or None when the model gave
    something unusable (or can't be reached). what: what the list is
    ("cookie recipes"); titles: the first ones, numbered from 1;
    options: the suggestions offered; books: every book's name."""
    shown = "\n".join(f"{n}. {t}" for n, t in enumerate(titles[:TITLES_SHOWN], 1))
    context = (f"The list: {what}.\n{shown}\n"
               + (f"Offered to narrow it: {', '.join(options)}.\n" if options else "")
               + f"Books: {'; '.join(sorted(books))}.\n\nHer reply: {message}")
    try:
        response, _ = models.chat("list reply", messages=[{"role": "system", "content": PROMPT},
                                                          {"role": "user", "content": context}],
                                  format="json", options={"temperature": 0})
        answer = json.loads((response.get("message") or {}).get("content") or "")
    except Exception:  # noqa: BLE001 - unreachable or unreadable: the usual router takes it
        return None
    if not isinstance(answer, dict) or answer.get("meaning") not in MEANINGS:
        return None
    value = answer.get("value")
    return {"meaning": answer["meaning"], "value": str(value).strip() if value is not None else ""}
