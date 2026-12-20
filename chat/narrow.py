"""
Narrowing a long list (1.2.0): past NARROW_OVER recipes ("show me a
cookie recipe" finds 184), the chat asks her to narrow it down instead of
paging through them, and suggests how from the recipes themselves: the
title words they share most ("chocolate chip (15)") and the books that
have the most. Counted in code, so the numbers are exact.

She doesn't have to pick a suggestion. Her answer is read inside the
same recipes (the focus keeps them as a "narrow" list, chat/state.py):
    title words      "a chocolate chip one", "something with ginger"
    an ingredient    "with peanut butter", "without nuts", "no eggs"
    a book           "from dessert person"
    everything       "show them all", "all of them"
Still over NARROW_OVER, it asks again, keeping both answers ("cookie",
then "chocolate", then "no nuts"). Nothing left: it says so and keeps
waiting. A message that's plainly something else ("double the pie
crust") goes on to the usual rules instead.
"""

import re
from collections import Counter

from query_utils.title_lookup import (ASKING_WORDS, FILLER_WORDS, SOFT_WORDS, find_books, list_titles,
                                      title_tokens, word_forms)

# Past this many recipes, ask her to narrow it down.
NARROW_OVER = 30
# Title words offered, and books.
MOST_WORDS = 5
MOST_BOOKS = 3
# Offers counted the way her answer is read, the most common first (see
# suggest).
RECOUNTED = 4 * MOST_WORDS
# A suggestion has to cover at least this many recipes, and leave some out.
MIN_SHARED = 2
# How often two words have to come together to be offered as one phrase.
TOGETHER = 0.7

SHOW_ALL_RE = re.compile(r"^\s*(?:(?:ok(?:ay)?|just|fine|no)[,\s]+)*(?:show|list|give)?\s*(?:me\s+)?"
                         r"(?:them\s+)?(?:all|every\s*(?:one|thing)|the\s+whole\s+list|everything)"
                         r"(?:\s+of\s+them)?(?:\s+(?:of\s+)?them)?(?:\s+please)?\s*[.!]*\s*$", re.I)
# Asking words at the start of a reply, taken off before it's read
# (1.3.2, flags ftxiu, dk5u2): "just show me cakes", "let me see my
# filling recipes", "can you show me the ones from milk bar".
_LEAD_RE = re.compile(
    r"^\s*(?:(?:no|nope)\s*[,.!]|(?:ok(?:ay)?|never\s*mind|nvm|actually|hmm+|well|so|and|but|oh|please|just|only|maybe)\b[,.!]?"
    r"|(?:(?:can|could|would|will)\s+(?:you|i|we)\s+(?:please\s+)?|please\s+)?"
    r"(?:show(?:\s+me)?|let\s+me\s+(?:see|look\s+at|have)|give\s+me|list|pull\s+up|get\s+me|see|find(?:\s+me)?|"
    r"look\s+at|go\s+with|go\s+to)\b"
    r"|i(?:'?d|\s+would)?\s+(?:want|like|wanna|need)(?:\s+to\s+(?:see|look\s+at|have))?\b"
    r"|i'?ll\s+(?:take|have)\b)\s*", re.I)
# Courtesy at the end of a reply, taken off by _without_tail. Not a
# regex: one ending in "\s*...\s*$" backtracks from every position on a
# long run of spaces (CodeQL, 1.3.2).
_TAIL_WORDS = ("please", "instead", "then", "thanks", "thank you")
_TAIL_MARKS = " \t\r\n,.!?"


def _without_tail(text):
    """text without trailing punctuation and courtesy words: "the chicken
    ones, please!" -> "the chicken ones"."""
    while True:
        shorter = text.rstrip(_TAIL_MARKS)
        lower = shorter.lower()
        for word in _TAIL_WORDS:
            if lower.endswith(word) and (len(lower) == len(word) or not lower[-len(word) - 1].isalnum()):
                shorter = shorter[:-len(word)]
                break
        if shorter == text:
            return text
        text = shorter


def without_request(message):
    """message without the asking words at its start and the courtesy at
    its end: "nevermind, just show me the chicken ones please" -> "the
    chicken ones"."""
    text = message
    while True:
        shorter = _LEAD_RE.sub("", text, count=1)
        if shorter == text:
            break
        text = shorter
    return _without_tail(text).strip() or message.strip()


# A reply pointing into a list on screen: "the chicken ones", "just
# those from milk bar", "only the chocolate ones". Not "the one from
# dessert person", which picks one (router.from_book_rule, pick_from).
POINTING_RE = re.compile(r"\b(?:ones|those|these|them)\b|^\s*(?:(?:the|any|all)\s+)?(?:from|in|by)\s+", re.I)
JUST_RE = re.compile(r"^\s*(?:(?:ok(?:ay)?|no|never\s*mind|actually)[,\s]+)*(?:just|only)\b", re.I)


def points_into_list(message):
    """Whether a reply narrows the list on screen rather than asking for
    something new: "the chicken ones", "just the cakes", "from milk bar"."""
    return bool(POINTING_RE.search(without_request(message)) or JUST_RE.match(message))


# Words in an answer that only point ("a chocolate chip one").
POINTING_WORDS = frozenset("""a an the one ones kind kinds type sort something some that those with any
    like maybe how about what i want id i'd please recipe recipes from in by book cookbook which of them are
    is there their whichever""".split())


def _skip(word, dish_forms):
    return (word in FILLER_WORDS or word in SOFT_WORDS or word.isdigit() or len(word) < 3
            or word_forms(word) & dish_forms or word_forms(word) & ASKING_WORDS)


def suggest(recipes, what):
    """[(phrase, count)] the titles share most, two-word phrases first
    when they're as common ("chocolate chip"), leaving out the dish's own
    words (what), then [(book, count)] for the books with the most."""
    dish_forms = set()
    for w in title_tokens(what):
        dish_forms |= word_forms(w)
    singles, pairs = Counter(), Counter()
    for c in recipes:
        # The title's core: no aside in parentheses, no "with ..." tail.
        words = list(c.variants[0][0]) if c.variants else title_tokens(c.title)
        kept = [w for w in words if not _skip(w, dish_forms)]
        singles.update(set(kept))
        pairs.update({f"{a} {b}" for a, b in zip(words, words[1:])
                      if not _skip(a, dish_forms) and not _skip(b, dish_forms)})
    total = len(recipes)
    chosen, covered = [], set()
    # A phrase when its words nearly always come together: "chip" is
    # almost always "chocolate chip". A word that's mostly in the phrase
    # isn't offered again on its own; "chocolate" still can be.
    for phrase, n in pairs.most_common():
        a, b = phrase.split()
        if MIN_SHARED <= n < total and n >= TOGETHER * min(singles[a], singles[b]):
            chosen.append((phrase, n))
            covered |= {w for w in (a, b) if singles[w] <= n / TOGETHER}
    chosen += [(w, n) for w, n in singles.items() if w not in covered and MIN_SHARED <= n < total]
    # The number shown is how many she gets by picking it: counted the
    # way her answer is read (by_title_or_book: the whole title and the
    # dish labels), not the title cores the offers were chosen from, or
    # "cake (22)" lists 30 (flag exxq9, 1.3.0). Only the likeliest are
    # recounted: a listing per word of a long list is slow.
    chosen.sort(key=lambda pn: (-pn[1], -len(pn[0].split()), pn[0]))
    # An offer picking the same recipes as one before it isn't offered
    # again ("cake" and "cakes" both pick every cake).
    recounted, seen = [], set()
    for phrase, _ in chosen[:RECOUNTED]:
        found = frozenset(c.key for c in by_title_or_book(phrase, recipes) or [])
        if MIN_SHARED <= len(found) < total and found not in seen:
            seen.add(found)
            recounted.append((phrase, len(found)))
    chosen = recounted
    # Most common first; a tie goes to the phrase, then alphabetical.
    chosen.sort(key=lambda pn: (-pn[1], -len(pn[0].split()), pn[0]))
    books = Counter(c.book for c in recipes).most_common(MOST_BOOKS)
    return chosen[:MOST_WORDS], (books if len({c.book for c in recipes}) > 1 else [])


def describe(words, what, books):
    """What a cut-down list is: "chicken" in "recipes with buttermilk"
    from no book -> "chicken recipes with buttermilk". A plural she typed
    stands in for "recipes": "cakes with buttermilk", not "cakes recipes"."""
    if words and what.startswith("recipes") and re.search(r"[^s]s$", words):
        text = words + what[len("recipes"):]
    else:
        text = " ".join(filter(None, [words, what]))
    return text + (f" from {' or '.join(books)}" if books else "")


def recount(offered, recipes):
    """(words, books) as suggest() gives them, for offers made before
    (options()): going back to a narrowing menu shows the same ones."""
    words, books = [], []
    for option in offered:
        if option == "show them all":
            continue
        if option.startswith("from "):
            book = option[len("from "):]
            books.append((book, sum(1 for c in recipes if c.book == book)))
        else:
            words.append((option, len(by_title_or_book(option, recipes) or [])))
    return [w for w in words if w[1]], [b for b in books if b[1]]


def question(count, what, words, books):
    """The reply asking her to narrow it down."""
    lines = [f"You have {count} {what}. Want to narrow it down?"]
    if words:
        lines.append(", ".join(f"{w} ({n})" for w, n in words) + ",")
    if books:
        lines.append("or from a book: " + ", ".join(f"{b} ({n})" for b, n in books) + ".")
    lines.append('Or say what you\'re after ("with peanut butter", "no nuts"), or "show them all".')
    return "\n".join(lines)


def options(words, books):
    """What the website offers to tap: each sends the message she could
    have typed."""
    return [w for w, _ in words] + [f"from {b}" for b, _ in books] + ["show them all"]


def title_words(message):
    """The words of an answer that could be in a title: "just a
    chocolate chip one" -> "chocolate chip"."""
    return " ".join(w for w in title_tokens(without_request(message)) if w not in POINTING_WORDS)


def by_title_or_book(message, recipes, books=None):
    """The recipes an answer names by title words or book; None when it
    names neither (so it may be an ingredient, or something else). books:
    every book she could name (default: the recipes' own), so a book with
    none of them gives [] rather than None."""
    books, rest = find_books(message, books or {c.book for c in recipes})
    words = title_words(rest)
    if words:
        found = list_titles(words, message, recipes)
        return found
    if books:
        return [c for c in recipes if c.book in books]
    return None


def books_named(message, books):
    """The books a reply names (find_books, cue word needed for part of
    a name: "from milk bar")."""
    return find_books(message, books)[0]


def none_from(books, what):
    """The reply when a book she named has none of a list's recipes
    (flag 3szr4): "Momofuku Milk Bar has none of these cookie recipes"."""
    return f"{' or '.join(books)} {'has' if len(books) == 1 else 'have'} none of these {what}."
