"""
Which action a chat message is for, and what it's about. route() tries,
in order (cheapest and most certain first):

    pending   an answer to a question the chat asked: a number, a name
              or a book from the list it gave, a batch size, a recipe for
              a request that didn't have one
    rules     plain patterns, no model:
                a numbered reference ("the second one", "#3")
                going back to the recipe as written ("back to the original")
                another batch size of the current recipe ("the mile-high batch")
                scaling ("double it", "for 12 people", "I only have 1 egg")
                a flavor or an ingredient filter ("pineapple flavored",
                    "do any of these use half and half", "a pumpkin pie
                    without half and half")
                ingredients ("what can I make with ...", "add pecans",
                    "without the lemons", "pecans, cream cheese")
                showing a recipe ("show me ...", "recipe for ...", a title)
                a short question about the current recipe ("how long does it chill?")
    model     everything else: the model gets the message, a summary of
              the focus and the last few messages, and picks a tool; its
              answer is checked before anything runs (see _from_model)

Whatever can't be pinned down becomes a question back to her (a "reply"
route), never a guess.

Scaling builds on where the recipe is now: after "double it", "halve it"
is 1x. Words like "original" or "as written" (ORIGINAL_RE) go back to
the recipe as written.
"""

import json
import os
import re
from dataclasses import dataclass

from actions.ask import DETAIL_RE, QUESTION_RE
from actions.scale import find_batch, times, without_title_multipliers
from books import strategy_for
from chat import list_reader, narrow
from chat.state import Pending, resolve
from common import cli, models
from common.config import RECIPE_INDEX_PATH
from match_utils.matching import parse_have
from match_utils.recipe_index import load_index
from match_utils.uses import load_groups
from query_utils.retrieval import candidate_text
from query_utils.title_lookup import (ASKING_WORDS, MAX_LISTED, REQUEST_WORDS, candidates_from_index, find_books,
                                      list_titles, listed_books, lookup, title_tokens, word_forms)
from scale_utils.ingredients import extract_ingredient_groups
from scale_utils.pan_scaling import detect_pan_request
from scale_utils.recipe_scaling import detect_direct_multiplier

ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
            "eighth": 8, "ninth": 9, "tenth": 10, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5,
            "6th": 6, "7th": 7, "8th": 8, "9th": 9, "10th": 10, "last": -1}
_ORD = "|".join(ORDINALS)
ORDINAL_THE_RE = re.compile(rf"\bthe\s+({_ORD})\b", re.I)
ORDINAL_ALONE_RE = re.compile(rf"^\s*({_ORD})(?:\s+(?:one|recipe|option))?\s*[.!?]?\s*$", re.I)
NUMBER_RE = re.compile(r"(?:^|\s)(?:#\s*|no\.\s*|number\s+|option\s+|recipe\s+#?)(\d{1,2})\b", re.I)
BARE_NUMBER_RE = re.compile(r"^\s*#?(\d{1,2})\s*[.!)]?\s*$")

PRONOUN_RE = re.compile(r"\b(it|that|this|them|these|those|same|the recipe|that recipe|this recipe)\b", re.I)
# The next part of a long list: "more", "show me more", "the rest".
MORE_RE = re.compile(r"^\s*(?:(?:ok(?:ay)?|and|so)[,\s]+)?(?:(?:show|give|let)\s+(?:me\s+)?(?:see\s+)?)?"
                     r"(?:the\s+)?(?:more|rest|next(?:\s+(?:ones?|page|\d+))?)(?:\s+(?:of\s+(?:them|those|the\s+list)|"
                     r"ones|results|recipes|please))*\s*[.!?]?\s*$", re.I)
# Another recipe of the current dish, by a word of its name: "what about
# the extra-thick one", "the chocolate version".
OTHER_ONE_RE = re.compile(r"\b(?:the|that)\s+([\w'’\- ]+?)\s+(?:one|version|kind)\b", re.I)
# The current dish from another book: "show me the one from dessert person".
FROM_BOOK_RE = re.compile(r"\b(?:one|version|recipe|it|that|this|theirs|hers|his)\b", re.I)
# Words that, beside a book's name, don't name a dish ("no, show me the
# one from dessert person instead").
NOT_A_DISH = frozenset("""no not ok okay actually what about how version versions kind instead rather there
    their theirs hers his her him book cookbook""".split())
# Words standing where a dish would be that mean any recipe ("anything
# made with rhubarb"; 1.2.0 said "None of your anything recipes").
ANY_DISH = frozenset("anything something everything any some all recipe recipes dish dishes stuff things".split())
# Back to what the recipe calls for.
ORIGINAL_RE = re.compile(r"\b(original|as written|recipe'?s (?:own )?amounts|back to normal|normal amounts?|"
                         r"regular amounts?|unscaled|full recipe)\b", re.I)
SCALE_CUE_RE = re.compile(r"\b(scale|scaled|rescale|for \d+|feeds?|serves?|servings?|people|guests|"
                          r"enough for|crowd of \d+|for a crowd|"
                          r"only have|only got|have only|i just have|i have just|make (?:it|this|that) for)\b", re.I)
# Scaling said outright, which "show me ..." doesn't override ("show me
# it doubled"), unlike "double" alone, which can be part of a name
# ("show me the double chocolate cake").
EXPLICIT_SCALE_RE = re.compile(r"\b(scale|scaled|rescale|doubled|tripled|halved|quadrupled|\d+(?:\.\d+)?\s*x|"
                               r"times|for \d+|feeds?|serves?|servings?|people|guests|only have)\b", re.I)
# Anything a scaling request has to say: a number, or a word about size.
# The model's choice to scale is only trusted for a message with one.
SOUNDS_LIKE_SCALING_RE = re.compile(r"\d|%|\b(bigger|smaller|larger|more|less|fewer|half|halve|double|triple|"
                                    r"quadruple|twice|thrice|scale|size|batch|serv|people|guests|feed|crowd|pan|"
                                    r"amount|portion|original|written|enough|times|two|three|four|five|six|"
                                    r"seven|eight|nine|ten|twelve|dozen)", re.I)
ASK_RE = re.compile(r"^\s*(?:show\s+me|(?:a\s+|the\s+)?recipe\s+for|how\s+(?:do|would|should|can)\s+i\s+make|"
                    r"how\s+to\s+make|find(?:\s+me)?|give\s+me|pull\s+up|open|let\s+me\s+see|can\s+i\s+see|"
                    r"i\s+want\s+to\s+make|i'?d\s+like\s+to\s+make|look\s+up)\b", re.I)

MATCH_NEW_RE = re.compile(r"^\s*(?:what|anything|something)\b.*?\b(?:can|could)\s+(?:i|we)\s+(?:make|cook|bake)\b"
                          r".*?\b(?:with|using|from)\s+(.+)$", re.I)
I_HAVE_RE = re.compile(r"^\s*(?:i|we)\s+(?:have|'ve\s+got|have\s+got|got)\s+(.+)$", re.I)
MATCH_ADD_RE = re.compile(r"^\s*(?:add|also|plus|and\s+also|i\s+also\s+have|also\s+have)\s+(.+?)\s*[.!?]?\s*$", re.I)
WHAT_ABOUT_RE = re.compile(r"^\s*(?:and\s+)?(?:what|how)\s+about\s+(?:with\s+|adding\s+|if\s+i\s+(?:also\s+)?"
                           r"(?:add|have)\s+)?(.+?)\s*[.!?]?\s*$", re.I)
TOO_RE = re.compile(r"^(.+?)\s+(?:too|as\s+well|also)\s*[.!?]?\s*$", re.I)
MATCH_REMOVE_RE = re.compile(r"^\s*(?:(?:ok(?:ay)?|actually|oh|wait|and|so),?\s+)*(?:(?:what|how)\s+about\s+)?"
                             r"(?:without|remove|minus|take\s+out|drop|forget(?:\s+about)?|skip|leave\s+out|"
                             r"scratch|i\s+don'?t\s+have(?:\s+any)?|i'?m\s+out\s+of|no\s+more)\s+(.+?)"
                             r"\s*[.!?]?\s*$", re.I)
# Asking for every recipe of something: "what pumpkin pie recipes do i
# have". A plural is what makes "show me pumpkin pie recipes" a list and
# "show me a pumpkin pie recipe" a request for one.
LIST_RES = tuple(re.compile(p, re.I) for p in (
    r"^\s*(?:(?:tell|show)\s+me\s+|list\s+)?(?:what|which)\s+(?:kinds?\s+of\s+)?(.+?)\s+recipes?\s+"
    r"(?:do\s+|did\s+)?(?:i|we)\s+(?:have|got|own)\b",
    r"^\s*(?:do|did)\s+(?:i|we)\s+have\s+(?:any|some)\s+(.+?)\s+recipes\b",
    r"^\s*(?:show|list|give|find)(?:\s+me)?\s+(?:all|every)(?:\s+of)?(?:\s+(?:the|my))?\s+(.+?)\s+recipes?\b",
    r"^\s*(?:show(?:\s+me)?|list)\s+(?:(?:the|my)\s+)?(.+?)\s+recipes\b",
    r"^\s*all\s+(?:the\s+|my\s+)?(.+?)\s+recipes\s*[.!?]?\s*$",
    # A book and no dish: "recipes from milk bar" (listed_books).
    r"^\s*(?:(?:show|list|give)(?:\s+me)?\s+)?(?:all\s+)?(?:(?:the|my)\s+)?recipes()\s+(?:from|in|by)\s+\S.*$",
    # "what recipes are in dessert person", "which cake recipes are in
    # it" (flag y8g6m: went to the model, about the recipe shown). No dish
    # is group 1 None, read as "".
    r"^\s*(?:what|which)\s+(?:kinds?\s+of\s+)?(?:(\S.*?)\s+)?recipes\s+(?:are\s+(?:there\s+)?|do\s+(?:i|we)\s+have\s+)"
    r"(?:in|from)\s+\S.*$",
))
# Going back to a list (1.3.2, flags j6la5, 3w6b3): "back", "go back to
# the list", "show me the last list again", "previous list".
# Both are linear on any message: every separator is one character class
# matched once, never two optional runs of spaces side by side, which made
# "hmm hmm hmm ..." take exponential time (CodeQL, 1.3.2).
_BACK_LEAD = (r"^[\s,.!]*(?:(?:ok(?:ay)?|no|nope|never\s?mind|actually|oh|hmm+)[\s,.!]+)*"
              r"(?:please\s+)?")
_TO_THE_LIST = (r"\s+to\s+(?:the|that|my)\s+(?:(?:last|previous|other|whole)\s+)?"
                r"(?:list|menu|recipes|results|options)")
BACK_RE = re.compile(_BACK_LEAD + r"(?:(?:go|take\s+me|bring\s+me|get\s+me)\s+)?back(?:" + _TO_THE_LIST + r")?"
                     r"(?:\s+please)?[\s.!]*$"
                     r"|^\s*(?:(?:show|give)\s+me\s+)?(?:the\s+)?(?:last|previous|other)\s+(?:list|menu)"
                     r"(?:\s+again)?[\s.!]*$", re.I)
# Going back, then something to do there (flag 0y6i6, 1.3.2): "nevermind,
# go back and show me the pies", "back to the list, then the chocolate
# ones". rest is read against the list gone back to.
# "back" needs "go" before it, "to the list" after it, or a comma, so a
# title starting "Back to Basics" or "Back and Forth" isn't going back.
BACK_THEN_RE = re.compile(_BACK_LEAD + r"(?:(?:go|take\s+me|bring\s+me|get\s+me)\s+back(?:" + _TO_THE_LIST + r")?"
                          r"|back" + _TO_THE_LIST + r"|back(?=\s*[,;.]))"
                          r"[\s,;.]+(?:(?:and(?:\s+then)?|then|&)\s+)?(?P<rest>\S.*)$", re.I)
# Just "<dish> recipes", without "show me" (flag uqmhf, 1.3.0): "filling
# recipes", "my cookie recipes from the cookie book". Only a few words
# naming a dish (BARE_LIST_WORDS), so a sentence ending in "recipes" isn't
# read as one.
BARE_LIST_RE = re.compile(r"^\s*(?:all\s+)?(?:(?:the|my)\s+)?([^,.?!]+?)\s+recipes"
                          r"(?:\s+(?:from|in|by)\s+[^,.?!]+?)?\s*[.!?]*\s*$", re.I)
BARE_LIST_WORDS = 4
NOT_A_DISH_WORDS = frozenset("""what which how why where when who are is any good best favorite some easy quick
                                there have got""".split())
# Filtering by an ingredient (actions/filter.py). What a recipe does with
# it, and what it doesn't: "use", "have", "call for"; "don't use",
# "without", "with no".
_USE = (r"(?:use|uses|using|used|have|has|contain|contains|call\s+for|calls\s+for|need|needs|include|includes|"
        r"made\s+with|with)")
_NOT_USE = (r"(?:(?:don'?t|doesn'?t|do\s+not|does\s+not|didn'?t)\s+(?:use|have|contain|call\s+for|need|include)|"
            r"without|with\s+no|but\s+no|minus|free\s+of|no)")
_LEAD = r"^\s*(?:(?:ok(?:ay)?|so|and|but|hmm|well|actually|no|please)[,\s]+)*"
_INGREDIENT = r"(?:(?:any|a|an|the|some)\s+)?(?P<ing>[^,.?!]+?)(?:\s+in\s+(?:it|them|there))?\s*[.?!]*\s*$"
# The list on screen: "do any of these 4 recipes use half and half",
# "which ones don't have eggs", "the ones without nuts".
_THESE = (r"(?:(?:any|all|some|which|none|one)\s+(?:of\s+)?(?:these|those|them|the\s+ones|ones|the\s+recipes)"
          r"(?:\s+\d+)?(?:\s+recipes?)?|these(?:\s+\d+)?(?:\s+recipes?)?|those(?:\s+recipes?)?|they|the\s+ones|"
          r"ones|which\s+ones?|which|any)")
LIST_FILTER_RE = re.compile(
    _LEAD + r"(?:(?:do|does|did|are|is|can)\s+)?(?:(?:show|give|list|tell)\s+(?:me\s+)?|just\s+|only\s+)?"
    rf"{_THESE}\s+(?:that\s+|which\s+)?(?:(?:are|is)\s+)?(?:(?P<neg>{_NOT_USE})|(?P<pos>{_USE}))\s+" + _INGREDIENT,
    re.I)
# "without X" on its own, after a list.
BARE_WITHOUT_RE = re.compile(_LEAD + r"(?:(?:what|how)\s+about\s+|only\s+|just\s+|(?:any|ones?)\s+)?"
                             r"(?P<neg>without|with\s+no)\s+" + _INGREDIENT, re.I)
# A dish and an ingredient: "a pumpkin pie without half and half", "do i
# have a whipped cream recipe that uses chocolate".
DISH_FILTER_RE = re.compile(
    _LEAD + r"(?:(?:(?:do|did)\s+(?:i|we)\s+have|(?:is|are)\s+there|show\s+me|find(?:\s+me)?|give\s+me|"
    r"i\s+(?:want|need)|i'?d\s+like|(?:can|could)\s+you\s+(?:show|find)(?:\s+me)?|list|got|any|i'?m\s+looking\s+for|"
    r"looking\s+for)\s+)?(?:(?:a|an|any|some|my|all\s+(?:the|my)?)\s+)?"
    rf"(?P<dish>[^,.?!]+?)\s+(?:recipes?\s+|ones?\s+)?(?:that\s+|which\s+)?(?:(?P<neg>{_NOT_USE})|(?P<pos>{_USE}))\s+"
    + _INGREDIENT, re.I)
# Narrowing a long list by an ingredient (chat/narrow.py): "with peanut
# butter", "ones without nuts", "no eggs", "something with ginger".
NARROW_FILTER_RE = re.compile(
    _LEAD + r"(?:(?:a|an|the|some|ones?|any|something|anything|only|just)\s+)*(?:(?:that|which)\s+)?"
    rf"(?:(?P<neg>{_NOT_USE})|(?P<pos>{_USE}))\s+" + _INGREDIENT, re.I)
# A flavor: "something with a pineapple flavor", "pineapple-flavored".
FLAVOR_RE = re.compile(r"(?P<f>(?:[\w'’]+[\s-]+){0,2}[\w'’]+)[\s-]+(?:flavou?red|flavou?rs?|tasting)\b", re.I)
_FLAVOR_FILLER = frozenset("""with a an some something anything any the of that has like what i can make
                              recipe recipes dessert desserts""".split())

# Words no ingredient name has, so a comma message with one in any piece
# is a sentence ("i don't like this one, show me the one from dessert
# person"), not a list of what she has.
NOT_INGREDIENT_WORDS = frozenset("""i i'm im me my you your we us it it's its this that these those one ones
    show like want make need give find get see look don't dont do does did is are was were can could would should
    please recipe recipes from bigger smaller enough crowd instead other another""".split())
MAX_INGREDIENT_WORDS = 4
_LEADING_RE = re.compile(r"^\s*(?:with|the|my|some|any|a|an|also)\s+", re.I)
_TRAILING_RE = re.compile(r"\s+(?:too|as\s+well|also|instead)\s*$", re.I)
# A question after her ingredients: "i have shrimp and pasta, what can i
# make" (flag 1tj6n). "can" only with a person after it, so "pasta, can
# of tomatoes" keeps the can.
_ASKING_TAIL_RE = re.compile(r"\s*[,;.!]\s*(?:(?:so|and|now|ok(?:ay)?)\s+)?(?:(?:how|what|when|why|where|which|who)\b"
                             r"|(?:can|could|should|would|do|does|will)\s+(?:i|we|you)\b"
                             r"|(?:any\s+)?(?:ideas|suggestions)\b).*$", re.I)
# A filter of every recipe needs her to ask for recipes by what's in them
# ("show recipes that use buttermilk", "anything made with rhubarb"), not
# just name a food ("what goes well with pumpkin pie?" is a question).
_EVERY_CUE_RE = re.compile(r"\b(?:recipes?|dish(?:es)?|uses?|using|need(?:s)?|calls?\s+for|contains?|containing"
                           r"|made\s+with|has|have|got)\b", re.I)


@dataclass
class Route:
    """What to do with a message.
        action  "ask", "scale", "match", or "reply" (just say text, and
                wait on pending if given)
        mode    ask: "find" (look up find_text), "show" (recipe),
                "about" (a question about recipe), "list" (every recipe
                with find_text in its title), "choose" (offer choices,
                under text), "more" (the next part of a "which one?"
                list: choices, numbered from first), "filter" (choices
                that use ingredient, or don't if without; actions/filter.py)
                scale: "find" (look up find_text, then scale), "recipe"
                match: "run" (page: which part of the results, numbered
                from first)
    request is what the action is asked (the scaling request, the
    question, the ingredient list); remember_as is the request a result
    is remembered under when it finishes an earlier one."""
    action: str
    how: str                        # "pending", "rule" or "model"
    detail: str = ""
    mode: str = ""
    recipe: object = None           # title_lookup.Candidate
    find_text: str = ""
    request: str = ""
    remember_as: str = None
    base: float = 1.0
    batch: str = None
    factor: float = None
    explanation: str = None
    text: str = ""
    pending: Pending = None
    choices: list = None            # title_lookup.Candidate, for "choose", "more" and "filter"
    page: int = 0
    first: int = 1
    ingredient: str = ""            # for "filter": the ingredient, as she typed it
    without: bool = False           # for "filter": the recipes without it
    what: str = ""                  # for "filter": the dish named ("pumpkin pie"), "" for the last list
    every: bool = False             # for "filter": every recipe, with no dish named and no list on screen
    narrowing: str = ""             # what the recipes are, if there are too many ("cookie recipes")
    earlier: int = None             # the earlier list (focus.earlier index) the choices came from

    @property
    def label(self):
        return f"{self.how}: {self.action}" + (f" {self.detail}" if self.detail else "")


# ---- the recipe index -----------------------------------------------------

_cache = {"key": None, "candidates": []}


def load_candidates():
    """Every recipe in the index as a title_lookup.Candidate, reloaded
    only when the index file changes."""
    try:
        key = os.path.getmtime(RECIPE_INDEX_PATH)
    except OSError:
        key = None
    if key is None or key != _cache["key"]:
        _cache["candidates"] = candidates_from_index(load_index() or [])
        _cache["key"] = key
    return _cache["candidates"]


def forget_candidates():
    """Reload the index on the next load_candidates(), even if its file's
    time hasn't moved on (two saves within the clock's resolution)."""
    _cache["key"] = None


def recipe_batches(candidate):
    """The batch sizes a recipe comes in (Half, Full, Mile-High), if any."""
    text = candidate_text(candidate)
    if not text:
        return []
    return list(extract_ingredient_groups(text, strategy_for(candidate.book)).batches)


# ---- reading a message ----------------------------------------------------

def list_number(message):
    """The list item a message points at: 2 for "2", "#2", "the second
    one", "number 2"; -1 for "the last one"; else None."""
    for regex in (BARE_NUMBER_RE, NUMBER_RE):
        m = regex.search(message)
        if m:
            return int(m.group(1))
    m = ORDINAL_THE_RE.search(message) or ORDINAL_ALONE_RE.search(message)
    return ORDINALS[m.group(1).lower()] if m else None


def pick_from(message, candidates):
    """The one candidate a message names by its words ("the classic one")
    or its book ("the one from book on pie"), or None."""
    books, _ = find_books(message, {c.book for c in candidates})
    if books:
        in_books = [c for c in candidates if c.book in books]
        if len(in_books) == 1:
            return in_books[0]
        candidates = in_books or candidates
    said = set()
    for w in title_tokens(message):
        said |= word_forms(w)
    best, fits = 0, []
    for c in candidates:
        shared = sum(1 for w in set(title_tokens(c.title)) if word_forms(w) & said)
        if shared > best:
            best, fits = shared, [c]
        elif shared == best and shared:
            fits.append(c)
    # Shared by every candidate ("whipped cream" in a list of whipped
    # creams) tells them apart no better than nothing.
    if len(fits) == 1 and not (len(candidates) > 1 and all(
            sum(1 for w in set(title_tokens(c.title)) if word_forms(w) & said) == best for c in candidates)):
        return fits[0]
    return None


def clean_items(text):
    """Ingredient words from a follow-up, without "the", "too" and such."""
    text = _TRAILING_RE.sub("", _ASKING_TAIL_RE.sub("", text.strip()).strip(" .!?"))
    while _LEADING_RE.match(text):
        text = _LEADING_RE.sub("", text, count=1)
    return parse_have(re.sub(r"\b(?:the|my|some|any)\s+", "", text, flags=re.I))


def looks_like_ingredient(item):
    """Whether one piece of a comma message could be an ingredient she
    has: a few words, none of them NOT_INGREDIENT_WORDS."""
    words = re.findall(r"[\w']+", item.lower())
    return 0 < len(words) <= MAX_INGREDIENT_WORDS and not NOT_INGREDIENT_WORDS & set(words)


def mostly_title(message, candidate):
    """At least half the message's words (leaving out a book's name and
    request words like "make") are the title's: "classic whipped cream"
    or "lemon curd from dessert person" name a recipe, "something with
    chicken I can make tonight" only mentions one ("Chicken with
    Vinegar" is named by "chicken" alone)."""
    _, cleaned = find_books(message, {candidate.book})
    words = [w for w in title_tokens(cleaned) if w not in REQUEST_WORDS]
    title = set()
    for w in title_tokens(candidate.title):
        title |= word_forms(w)
    return bool(words) and 2 * sum(1 for w in words if word_forms(w) & title) >= len(words)


def dish_words(candidate):
    """The words naming a recipe's dish: its title without the "with ..."
    tail and words like "classic" ("whipped cream" for "Classic Whipped
    Cream")."""
    return list(candidate.variants[0][0]) if candidate.variants else title_tokens(candidate.title)


def is_question(message):
    return bool(QUESTION_RE.search(message))


def scale_cues(message):
    return (detect_direct_multiplier(message) is not None or detect_pan_request(message)
            or bool(SCALE_CUE_RE.search(message)))


def same_recipe(a, b):
    return a is not None and b is not None and (a.book, a.title) == (b.book, b.title)


_vocabulary = {"key": None, "words": frozenset()}


def ingredient_vocabulary(candidates):
    """Every form of every word in the recipes' ingredient names."""
    if _vocabulary["key"] is not candidates:
        words = set()
        for c in candidates:
            entry = c.payload or {}
            for requirement in entry.get("ingredients", []) + entry.get("optional", []):
                for option in requirement.get("options") or [requirement.get("name", "")]:
                    for w in title_tokens(option):
                        words |= word_forms(w)
        _vocabulary.update(key=candidates, words=frozenset(words))
    return _vocabulary["words"]


def known_ingredient(text, candidates):
    """The ingredient a filter names, tidied ("the half and half" -> "half
    and half"), or None if it doesn't look like one: too long, a word no
    ingredient has ("i", "recipe"), or a word no recipe's ingredients use
    ("an oven", "a lattice top")."""
    text = re.sub(r"^\s*(?:(?:any|a|an|the|some|my)\s+)+", "", text.strip(" .!?"), flags=re.I)
    words = re.findall(r"[\w'’\-]+", text.lower())
    if not 0 < len(words) <= MAX_INGREDIENT_WORDS or NOT_INGREDIENT_WORDS & set(words):
        return None
    names = parse_have(text)
    if names and names[0] in load_groups():
        return " ".join(text.split())      # "dairy", "nuts": a group (match_utils/uses.py)
    vocabulary = ingredient_vocabulary(candidates)
    tokens = title_tokens(text)
    if not tokens or not all(word_forms(w) & vocabulary for w in tokens):
        return None
    return " ".join(text.split())


# ---- routing --------------------------------------------------------------

class Router:
    def __init__(self, state, candidates=None):
        self.state = state
        self.focus = state.focus
        self.candidates = load_candidates() if candidates is None else candidates

    def resolve(self, ref):
        return None if ref is None else resolve(ref, self.candidates)

    def current(self):
        return self.resolve(self.focus.recipe)

    def base_for(self, candidate, message=""):
        """The factor a recipe is at: the last scale, if it was this
        recipe and the message doesn't go back to the original."""
        scale = self.focus.scale
        if scale and same_recipe(self.focus.recipe, candidate) and not ORIGINAL_RE.search(message):
            return scale.factor
        return 1.0

    def numbered_item(self, n, how):
        """The Candidate for item n of the last list, or a reply route
        saying why not."""
        numbered = self.focus.numbered
        if not numbered or not numbered.items:
            return None, Route("reply", how, "no list", text="There's no numbered list to pick from yet.")
        items = numbered.items
        if n == -1:
            n = len(items)
        if not 1 <= n <= len(items):
            return None, Route("reply", how, "out of range",
                               text=f"The last list only had {len(items)} recipe{'s' if len(items) != 1 else ''}.")
        ref = items[n - 1]
        found = None if ref.gone else self.resolve(ref)
        if found is None:
            return None, Route("reply", how, "gone",
                               text=f"{ref.title} isn't in the recipe index anymore (the books were re-ingested).")
        return found, None

    def scale_route(self, how, candidate, message, detail, remember_as=None):
        request = without_title_multipliers(message, candidate)
        if ORIGINAL_RE.search(message) and detect_direct_multiplier(request) is None and not scale_cues(request):
            return Route("scale", how, f"{detail}, as written", mode="recipe", recipe=candidate, request=request,
                         remember_as=remember_as, factor=1.0, explanation="The recipe as written (1x)",
                         batch=self.focus.scale.batch if self.focus.scale else None)
        return Route("scale", how, detail, mode="recipe", recipe=candidate, request=request,
                     remember_as=remember_as, base=self.base_for(candidate, message),
                     batch=self.focus.scale.batch if self.focus.scale and same_recipe(self.focus.recipe, candidate)
                     else None)

    def finish(self, action, candidate, request, how, detail):
        """Finish an earlier request (pending) with the recipe it's for."""
        if action == "scale":
            return self.scale_route(how, candidate, request, detail, remember_as=request)
        return Route("ask", how, detail, mode="show", recipe=candidate, request=request, remember_as=request)

    # -- pending --

    def from_pending(self, message):
        pending = self.focus.pending
        if pending is None:
            return None
        if pending.kind == "pick_batch":
            recipe = self.current()
            name = find_batch(message, pending.options)
            if recipe is None or name is None:
                return None
            route = self.scale_route("pending", recipe, pending.request, f"batch {name}", remember_as=pending.request)
            route.batch = name
            return route
        if pending.kind == "narrow":
            return self.narrow_answer(message, pending)
        if pending.kind in ("pick_recipe", "need_recipe"):
            n = list_number(message)
            if n is not None and self.focus.numbered:
                found, problem = self.numbered_item(n, "pending")
                return problem or self.finish(pending.action, found, pending.request, "pending", f"#{n}")
            # A new filter ("chicken recipes with rice") isn't picking
            # "Sweet-and-Sour Chicken" off the list by its name.
            # "just the ones from milk bar" cuts the list (cut_rule), not
            # picks "Sweet Corn Cereal Milk" by a word (flag d0c6s).
            if pending.kind == "pick_recipe" and narrow.points_into_list(message):
                return None
            if pending.kind == "pick_recipe":
                menu = self.menu_option(message)
                if menu is not None:
                    return menu
            # "show me sweet roll recipes" is a new list, not a pick of
            # Homemade Cinnamon Rolls off the cinnamon roll list (flag 01ttq).
            if pending.kind == "pick_recipe" and self.focus.numbered and not self.filter_rule(message) \
                    and not self.list_rule(message):
                choices = [c for c in (self.resolve(r) for r in self.focus.numbered.items if not r.gone) if c]
                found = pick_from(message, choices)
                if found is not None:
                    return self.finish(pending.action, found, pending.request, "pending", "by name")
            if pending.kind == "need_recipe":
                named = lookup(message, self.candidates)
                if named.kind == "match" and not scale_cues(without_title_multipliers(message, named.matches[0])):
                    if len(named.matches) == 1:
                        return self.finish(pending.action, named.matches[0], pending.request, "pending", "named")
                    return Route(pending.action, "pending", "named, several", mode="find", find_text=message,
                                 request=pending.request, remember_as=pending.request)
        return None

    # -- rules --

    def from_rules(self, message):
        focus = self.focus
        named = lookup(message, self.candidates)
        named_one = named.matches[0] if named.kind == "match" and len(named.matches) == 1 else None
        current = self.current()

        n = list_number(message)
        if n is not None and not named_one:
            found, problem = self.numbered_item(n, "rule")
            if problem:
                return problem
            if scale_cues(message):
                return self.scale_route("rule", found, message, f"#{n}")
            return Route("ask", "rule", f"show #{n}", mode="show", recipe=found, request=message)

        cut = self.cut_rule(message, "rule") or self.list_pick_rule(message, named_one)
        if cut:
            return cut

        filtered = self.filter_rule(message)
        if filtered:
            return filtered

        listed = self.list_rule(message)
        if listed:
            return listed

        more = self.more_rule(message)
        if more:
            return more

        if current and named.kind != "match" and not scale_cues(message):
            other = self.from_book_rule(message, current) or self.other_one_rule(message, current)
            if other:
                return other

        if current and focus.scale and ORIGINAL_RE.search(message) and not named_one \
                and detect_direct_multiplier(message) is None and not is_question(message):
            return self.scale_route("rule", current, message, "current")

        if current and re.search(r"\bbatch\b", message, re.I) and (not named_one or same_recipe(named_one, current)):
            batches = recipe_batches(current)
            name = find_batch(message, batches)
            if name:
                rest = message
                for w in title_tokens(name):
                    rest = re.sub(rf"\b{re.escape(w)}\b", " ", rest, flags=re.I)
                if detect_direct_multiplier(rest) is not None:
                    return Route("scale", "rule", f"current, {name}", mode="recipe", recipe=current,
                                 request=" ".join(rest.split()), batch=name)
                factor = focus.scale.factor if focus.scale and same_recipe(focus.recipe, current) else 1.0
                return Route("scale", "rule", f"current, {name}", mode="recipe", recipe=current, request=message,
                             batch=name, factor=factor,
                             explanation=f"{name} at {times(factor)}" + (" (as written)" if factor == 1 else ""))

        match = self.match_rule(message, named_one)
        if match:
            return match

        asking = bool(ASK_RE.search(message)) and not EXPLICIT_SCALE_RE.search(message)
        multiplier = detect_direct_multiplier(without_title_multipliers(message, named_one) if named_one else message)
        if not asking and (multiplier is not None or (scale_cues(message) and not is_question(message))):
            if named_one and not (current and PRONOUN_RE.search(message) and not same_recipe(named_one, current)):
                return Route("scale", "rule", "named", mode="find", find_text=message, request=message)
            if current and (named.kind == "none" or PRONOUN_RE.search(message)):
                return self.scale_route("rule", current, message, "current")
            if named.kind != "none":
                return Route("scale", "rule", "named", mode="find", find_text=message, request=message)
            text = ("Which recipe should I scale? Say a number from the last list or a recipe's name."
                    if focus.numbered else "Which recipe should I scale?")
            return Route("reply", "rule", "need recipe", text=text,
                         pending=Pending("need_recipe", "scale", message))

        if ASK_RE.search(message):
            if current and named.kind == "none" and PRONOUN_RE.search(message):
                return Route("ask", "rule", "show current", mode="show", recipe=current, request=message)
            return Route("ask", "rule", "find", mode="find", find_text=message, request=message)

        if named.kind == "match" and not is_question(message) and mostly_title(message, named.matches[0]):
            return Route("ask", "rule", "find", mode="find", find_text=message, request=message)

        # A question about recipes it names, not pointing at one ("how
        # long does whipped cream keep?"): answered from them (ask.run).
        if named.kind == "match" and is_question(message) and DETAIL_RE.search(message) \
                and not PRONOUN_RE.search(message):
            return Route("ask", "rule", "question about named", mode="find", find_text=message, request=message)

        # A question about the recipe at hand: "how long does it chill?",
        # "what temperature?". One that names another dish, even in part,
        # or doesn't sound like it's about a recipe ("what's for
        # dinner?") goes to the model.
        if current and is_question(message) and (
                (PRONOUN_RE.search(message) and named.kind != "match")
                or (named.kind == "none" and DETAIL_RE.search(message))):
            return Route("ask", "rule", "about current", mode="about", recipe=current, request=message)
        return None

    def list_rule(self, message):
        """Every recipe of a dish ("what pumpkin pie recipes do i have",
        "filling recipes"), or of a book ("show me the recipes from milk
        bar", "milk bar recipes"); None if it isn't a list request."""
        plain = narrow.without_request(message)
        found = next((m.group(1) or "" for text in (message, plain) for m in [p.match(text) for p in LIST_RES]
                      if m), None)
        if found is None:
            # "let me see my filling recipes" (flag dk5u2) is "my filling recipes".
            m = BARE_LIST_RE.match(plain)
            words = m.group(1).lower().split() if m else []
            if not m or len(words) > BARE_LIST_WORDS or set(words) & (NOT_A_DISH_WORDS | NOT_INGREDIENT_WORDS):
                return None
            found = m.group(1)
        books = listed_books(found, message, self.candidates)
        if books:
            recipes = sorted((c for c in self.candidates if c.book in books), key=lambda c: (c.book, c.title))
            return Route("ask", "rule", "list book", mode="book", choices=recipes, request=message,
                         narrowing=f"recipes from {' and '.join(books)}")
        return Route("ask", "rule", "list", mode="list", find_text=found, request=message)

    def more_rule(self, message):
        """"more": the next page of the last match results, or the next
        part of the last "which one?" list, numbered on from it."""
        numbered = self.focus.numbered
        if numbered is None or not (MORE_RE.match(message) or (numbered.rest and narrow.SHOW_ALL_RE.match(message))):
            return None
        first = len(numbered.items) + 1
        if numbered.source == "match":
            if not self.focus.have:
                return None
            return Route("match", "rule", f"more, page {numbered.pages + 1}", mode="run",
                         request=", ".join(self.focus.have), page=numbered.pages, first=first)
        rest = [c for c in (self.resolve(r) for r in numbered.rest if not r.gone) if c]
        if not rest:
            return Route("reply", "rule", "no more", text="That was the whole list.")
        return Route("ask", "rule", "more", mode="more", choices=rest, first=first)

    def show_or_choose(self, found, detail, message, heading):
        """Show the one recipe found, or offer several (at most MAX_LISTED)."""
        if len(found) == 1:
            return Route("ask", "rule", detail, mode="show", recipe=found[0], request=message)
        if 1 < len(found) <= MAX_LISTED:
            return Route("ask", "rule", f"{detail}, several", mode="choose", choices=found, request=message,
                         text=heading)
        return None

    def from_book_rule(self, message, current):
        """"show me the one from dessert person": the current dish's
        recipe in the book named. Leading words of the current title are
        dropped until the book has one ("Chewy Chocolate Chip Cookies" ->
        "Chocolate Chip Cookies"), keeping at least two."""
        books, rest = find_books(message, {c.book for c in self.candidates})
        # Only when the message names no dish of its own: "show me my
        # butter cream recipe from dessert person" is about buttercream.
        if not books or not FROM_BOOK_RE.search(message) or any(
                not word_forms(w) & (ASKING_WORDS | NOT_INGREDIENT_WORDS | NOT_A_DISH) for w in title_tokens(rest)):
            return None
        in_books = [c for c in self.candidates if c.book in books and not same_recipe(c, current)]
        words = dish_words(current)
        for start in range(len(words)):
            if start and len(words) - start < 2:
                break
            found = list_titles(" ".join(words[start:]), "", in_books)
            if found:
                where = " or ".join(books)
                return self.show_or_choose(found, "from book", message,
                                           f"{where} has {len(found)} recipes like that. Which one?")
        if current.book in books:
            return Route("reply", "rule", "from book, this one",
                         text=f"{current.title} is the one from {current.book}.")
        return Route("reply", "rule", "from book, none",
                     text=f"{' or '.join(books)} doesn't have a {' '.join(words) or current.title} recipe "
                          f"that I can find.")

    def other_one_rule(self, message, current):
        """"what about the extra-thick one": another recipe of the current
        dish with those words in its title ("Extra-Thick and Creamy
        Whipped Cream" after "Classic Whipped Cream"), or failing that,
        any recipe with those words."""
        m = OTHER_ONE_RE.search(message)
        if not m:
            return None
        words = [w for w in title_tokens(m.group(1)) if w not in REQUEST_WORDS and w not in NOT_INGREDIENT_WORDS]
        if not words:
            return None
        others = [c for c in self.candidates if not same_recipe(c, current)]
        found = list_titles(" ".join(words + dish_words(current)), message, others)
        if not found:
            found = list_titles(" ".join(words), message, others)
        return self.show_or_choose(found, "other one", message, "Which one do you mean?")

    def on_screen(self):
        """The recipes of the last numbered list, including the part not
        shown yet."""
        numbered = self.focus.numbered
        if not numbered:
            return []
        return [c for c in (self.resolve(r) for r in numbered.items + numbered.rest if not r.gone) if c]

    def all_books(self):
        return {c.book for c in self.candidates}

    def lists_to_cut(self):
        """(focus.earlier index or None, recipes, what they are) for the
        list on screen, then each earlier one, newest first."""
        focus = self.focus
        if focus.numbered and focus.numbered.source != "match":
            pending_what = focus.pending.what if focus.pending and focus.pending.kind == "narrow" else ""
            yield None, self.on_screen(), focus.numbered.what or pending_what or "recipes"
        for i, earlier in enumerate(focus.earlier):
            pool = [c for c in (self.resolve(r) for r in earlier.numbered.items + earlier.numbered.rest
                                if not r.gone) if c]
            yield i, pool, earlier.numbered.what or (earlier.pending.what if earlier.pending else "") or "recipes"

    def cut_rule(self, message, how):
        """A reply cutting a list down (1.3.2, flags d0c6s, j6la5): "just
        the ones from milk bar", "nevermind, show me the chicken ones".
        Read in the list on screen first, then the earlier ones; a book
        with none of the list's recipes says so (flag 3szr4)."""
        if not narrow.points_into_list(message):
            return None
        books = self.all_books()
        first = None
        for index, pool, what in self.lists_to_cut():
            if not pool:
                continue
            first = first or (pool, what)
            found = narrow.by_title_or_book(message, pool, books)
            if found:
                return self.cut_route(found, message, what, how, index)
        # Only when the list on screen truly has none from the book: words
        # that found nothing beside it are left to the model to read.
        named = narrow.books_named(message, books)
        if first and named and not [c for c in first[0] if c.book in named]:
            return Route("reply", how, "cut, none from book", text=narrow.none_from(named, first[1]))
        return None

    def menu_option(self, message):
        """One of the words offered on the narrowing menu this list was
        picked from, typed alone (flag igfni: "Dough" after "bread" from
        Dessert Person's menu meant its 8 dough recipes, not "Brioche
        Dough" on the bread list): that part of the menu's recipes. None
        otherwise; "brioche dough" still picks from the list."""
        if not self.focus.earlier:
            return None
        earlier = self.focus.earlier[0]
        if earlier.pending is None or earlier.pending.kind != "narrow":
            return None
        words = narrow.title_words(message)
        if not words or words.lower() not in {o.lower() for o in earlier.pending.options}:
            return None
        pool = [c for c in (self.resolve(r) for r in earlier.numbered.items + earlier.numbered.rest
                            if not r.gone) if c]
        found = narrow.by_title_or_book(words, pool, self.all_books())
        if not found:
            return None
        return self.cut_route(found, words, earlier.pending.what or "recipes", "pending", 0)

    def cut_route(self, found, message, what, how, index):
        if len(found) == 1:
            return Route("ask", how, "cut, one", mode="show", recipe=found[0], request=message)
        books, rest = find_books(message, self.all_books())
        words = narrow.title_words(rest)
        narrowing = narrow.describe(words, what, books)
        detail = f"cut {words or ' or '.join(books)}" + ("" if index is None else f", list -{index + 1}")
        return Route("ask", how, detail, mode="choose", choices=found, text=f"{len(found)} {narrowing}. Which one?",
                     request=message, narrowing=narrowing, earlier=index)

    def list_pick_rule(self, message, named_one):
        """A recipe on the list on screen, named after she's opened another
        from it (flag 3w6b3: "mint cheesecake" after opening a ganache from
        the filling list). Every word she typed must be in its title, and
        only one may fit; a recipe named in full anywhere wins."""
        focus = self.focus
        if (focus.pending is not None or not focus.numbered or focus.numbered.source == "match" or named_one
                or is_question(message) or scale_cues(message)):
            return None
        words = narrow.title_words(message)
        if not words:
            return None
        found = list_titles(words, message, self.on_screen())
        if len(found) == 1:
            return Route("ask", "rule", "list item by name", mode="show", recipe=found[0], request=message)
        return None

    def reading_a_list(self):
        """Whether her message answers a list on screen: it's waiting on a
        pick or a narrowing answer."""
        pending = self.focus.pending
        return (pending is not None and pending.kind in ("pick_recipe", "narrow") and self.focus.numbered
                and self.focus.numbered.source != "match")

    def list_reply_route(self, message):
        """Her reply to a list, read by the model when the rules couldn't
        (chat/list_reader.py), checked against the list: a pick on it, title
        words or a book that find some of it, a known ingredient. None when
        the model can't place it or its answer doesn't check out."""
        if not self.reading_a_list():
            return None
        pool = self.on_screen()
        if not pool:
            return None
        pending, numbered = self.focus.pending, self.focus.numbered
        what = numbered.what or pending.what or "recipes"
        shown = [c for c in (self.resolve(r) for r in numbered.items) if c] or pool
        answer = list_reader.read(message, what, [c.title for c in shown], pending.options, self.all_books())
        if answer is None:
            return None
        meaning, value = answer["meaning"], answer["value"]
        how = "model"
        if meaning == "pick" and value:
            n = list_number(value) if numbered.items else None
            found = (self.numbered_item(n, how)[0] if n is not None else None) or pick_from(value, shown)
            if found is not None:
                return Route("ask", how, "list reply, pick", mode="show", recipe=found, request=message)
        elif meaning in ("words", "book") and value:
            words = value if meaning == "words" else f"from {value}"
            found = narrow.by_title_or_book(words, pool, self.all_books())
            if found:
                return self.cut_route(found, words, what, how, None)
            if meaning == "book" and value in self.all_books():
                return Route("reply", how, "list reply, none from book", pending=pending,
                             text=narrow.none_from([value], what))
        elif meaning in ("with", "without") and value:
            ingredient = known_ingredient(value, self.candidates)
            if ingredient:
                without = meaning == "without"
                return Route("ask", how, f"list reply {meaning} {ingredient}", mode="filter", choices=pool,
                             ingredient=ingredient, without=without, request=message,
                             remember_as=pending.request, narrowing=f"{what} {meaning} {ingredient}")
        elif meaning == "all":
            # "narrow, all": not asked to narrow down again (turn.narrowing).
            return Route("ask", how, "narrow, all", mode="choose", choices=pool, text=f"All {len(pool)} {what}:",
                         request=pending.request, remember_as=pending.request)
        elif meaning == "back":
            return Route("ask", how, "list reply, back", mode="back", request=message)
        return None

    def filter_route(self, how, ingredient, without, dish, message, every=False):
        """A filter of the last list (dish empty) or of a dish's recipes,
        or None when the ingredient or dish isn't one. every: nothing
        named a dish or a list ("show recipes that use buttermilk"), so
        with no list on screen, "with" filters every recipe; otherwise it
        asks for a dish ("do any of these use butter" with no list, and
        "without", since nearly every recipe is without any one thing)."""
        ingredient = known_ingredient(ingredient, self.candidates)
        if ingredient is None:
            return None
        sense = "without" if without else "with"
        if dish and set(title_tokens(dish)) <= ANY_DISH:
            # "anything made with rhubarb": no dish, so every recipe.
            dish, every = "", True
        if dish:
            # "the one with pineapple" picks from a list; "one" isn't a dish.
            if not [w for w in title_tokens(dish) if not word_forms(w) & (NOT_INGREDIENT_WORDS | NOT_A_DISH)]:
                return None
            recipes = list_titles(dish, message, self.candidates)
            if not recipes:
                return None
            what = " ".join(title_tokens(find_books(dish, {c.book for c in self.candidates})[1])) or dish
            return Route("ask", how, f"filter {what} {sense} {ingredient}", mode="filter", choices=recipes,
                         ingredient=ingredient, without=without, what=what, request=message)
        recipes = self.on_screen()
        if not recipes and every and not without:
            # "show recipes that use buttermilk": every recipe with it
            # (flag 1ncny; 1.2.0 asked for a dish).
            if not _EVERY_CUE_RE.search(message):
                return None
            return Route("ask", how, f"filter all with {ingredient}", mode="filter", choices=self.candidates,
                         ingredient=ingredient, request=message, every=True)
        if not recipes:
            return Route("reply", how, "filter, no list",
                         text=f"Which recipes should I check for {ingredient}? Name a dish, like "
                              f'"a pumpkin pie without {ingredient}".')
        return Route("ask", how, f"filter list {sense} {ingredient}", mode="filter", choices=recipes,
                     ingredient=ingredient, without=without, request=message)

    def narrow_answer(self, message, pending):
        """Her answer to "want to narrow it down?", read inside the same
        recipes (chat/narrow.py); None when it's plainly something else."""
        pool = self.on_screen()
        what = pending.what or "recipes"
        if not pool:
            return None
        if narrow.SHOW_ALL_RE.match(message):
            return Route("ask", "pending", "narrow, all", mode="choose", choices=pool,
                         text=f"All {len(pool)} {what}:", request=pending.request, remember_as=pending.request)
        m = NARROW_FILTER_RE.match(message)
        if m:
            ingredient = known_ingredient(m.group("ing"), self.candidates)
            if ingredient:
                without = bool(m.group("neg"))
                route = Route("ask", "pending", f"narrow {'without' if without else 'with'} {ingredient}",
                              mode="filter", choices=pool, ingredient=ingredient, without=without,
                              request=message, remember_as=pending.request,
                              narrowing=f"{what} {'without' if without else 'with'} {ingredient}")
                return route
        found = narrow.by_title_or_book(message, pool, self.all_books())
        named = narrow.books_named(message, self.all_books())
        if found == [] and named and not [c for c in pool if c.book in named]:
            # A book with none of them (flag 3szr4): say so, keep waiting.
            return Route("reply", "pending", "narrow, none from book", pending=pending,
                         text=narrow.none_from(named, what))
        if found and len(found) == 1:
            return Route("ask", "pending", "narrow, one", mode="show", recipe=found[0], request=message)
        if found:
            books, rest = find_books(message, self.all_books())
            words = narrow.title_words(rest)
            narrowing = narrow.describe(words, what, books)
            return Route("ask", "pending", f"narrow {words or books}", mode="choose", choices=found,
                         text=f"{len(found)} {narrowing}. Which one?", request=message,
                         remember_as=pending.request, narrowing=narrowing)
        # Plainly something else ("double the pie crust"): the usual rules.
        if self.from_rules(message):
            return None
        read = self.list_reply_route(message)
        if read:
            return read
        said = narrow.title_words(message) or message.strip()
        return Route("reply", "pending", "narrow, none", pending=pending,
                     text=f"None of your {what} are {said}. Try another word, a book, or \"show them all\".")

    def filter_rule(self, message):
        """A flavor ("something pineapple flavored"), a filter of the list
        on screen ("do any of these use half and half", "without nuts"),
        or a dish and an ingredient ("a pumpkin pie without half and
        half"). Answered from the recipe index, no model call."""
        if scale_cues(message):
            return None
        m = FLAVOR_RE.search(message)
        if m:
            words = [w for w in title_tokens(m.group("f")) if w not in _FLAVOR_FILLER]
            if words:
                return Route("ask", "rule", "flavor", mode="list", find_text=" ".join(words), request=message)
        # "show me just the ones that use buttermilk" (flag 89c7o, 1.3.2)
        # is read without its asking words first: "just" isn't a dish.
        plain = narrow.without_request(message)
        for text in dict.fromkeys((plain, message)):
            route = self._filter_rule(text, message)
            if route:
                return route
        return None

    def _filter_rule(self, text, message):
        """filter_rule's list and dish filters, read in text (message, or
        it without its asking words)."""
        m = LIST_FILTER_RE.match(text)
        if m:
            route = self.filter_route("rule", m.group("ing"), bool(m.group("neg")), "", message)
            if route:
                return route
        m = BARE_WITHOUT_RE.match(text)
        if m and self.focus.numbered:
            drop = clean_items(m.group("ing"))
            # Taking one of her searched ingredients away is the match
            # rule's ("without the pecans", the ✕ on a tag sends "remove").
            if not (self.focus.have and drop and all(d in self.focus.have for d in drop)):
                route = self.filter_route("rule", m.group("ing"), True, "", message)
                if route:
                    return route
        m = DISH_FILTER_RE.match(text)
        if m and not MATCH_NEW_RE.match(message) and not I_HAVE_RE.match(message):
            named = lookup(message, self.candidates)
            # "the pumpkin pie with pecan crunch" is a title, not a filter.
            def plain(text):
                return " " + " ".join(re.findall(r"[a-z0-9]+", text.lower())) + " "
            said = plain(f"{m.group('pos') or m.group('neg')} {m.group('ing')}")
            if named.kind == "match" and any(said in plain(c.title) for c in named.matches):
                return None
            dish = m.group("dish")
            words = set(title_tokens(dish))
            if not words <= ANY_DISH and not words - (narrow.POINTING_WORDS | {"just", "only", "show"}):
                # Only pointing words ("just the ones"): the list on screen.
                dish = ""
            return self.filter_route("rule", m.group("ing"), bool(m.group("neg")), dish, message)
        return None

    def match_rule(self, message, named_one):
        have = self.focus.have
        last_was_match = self.focus.numbered is not None and self.focus.numbered.source == "match"

        def run(items, detail):
            return Route("match", "rule", detail, mode="run", request=", ".join(items))

        if have:
            m = MATCH_REMOVE_RE.match(message)
            if m:
                drop = clean_items(m.group(1))
                kept = [h for h in have if h not in drop]
                if len(kept) == len(have):
                    return Route("reply", "rule", "nothing to remove",
                                 text=f"{', '.join(drop) or 'That'} wasn't in your list. You have: {', '.join(have)}.")
                if not kept:
                    return Route("reply", "rule", "nothing left", text="That leaves no ingredients. What do you have?")
                return run(kept, f"remove {drop}")
            m = MATCH_ADD_RE.match(message) or (last_was_match and not named_one and (
                WHAT_ABOUT_RE.match(message) or TOO_RE.match(message)))
            if m:
                extra = [i for i in clean_items(m.group(1)) if i not in have]
                if extra:
                    return run(have + extra, f"add {extra}")
        m = MATCH_NEW_RE.match(message) or (I_HAVE_RE.match(message) if not is_question(message)
                                            and not PRONOUN_RE.search(message) else None)
        if m:
            items = clean_items(m.group(1))
            if items:
                return run(items, "new")
        if "," in message and not named_one and not scale_cues(message) and not ASK_RE.search(message) \
                and not is_question(message):
            items = clean_items(message)
            if len(items) > 1 and all(looks_like_ingredient(i) for i in items):
                return run(items, "list")
        return None

    # -- the model --

    def summary(self):
        """What the model is told about the conversation so far."""
        focus, lines = self.focus, []
        if focus.recipe:
            line = f"Current recipe: {focus.recipe.title} ({focus.recipe.book})"
            if focus.scale:
                line += f", now scaled to {times(focus.scale.factor)}" + (f", {focus.scale.batch}" if focus.scale.batch else "")
            lines.append(line)
        if focus.numbered and focus.numbered.items:
            shown = focus.numbered.items[:10]
            lines.append(f"Last numbered list (from {focus.numbered.source}): " + "  ".join(
                f"{i}. {r.title} ({r.book})" for i, r in enumerate(shown, 1))
                + (f"  ...{len(focus.numbered.items)} in all" if len(focus.numbered.items) > 10 else ""))
        if focus.have:
            lines.append(f"Last ingredients searched: {', '.join(focus.have)}")
        if focus.pending:
            lines.append(f'Waiting for her answer about: "{focus.pending.request}"')
        recent = []
        for turn in self.state.messages[-5:-1]:
            first = turn.text.strip().splitlines()[0] if turn.text.strip() else ""
            recent.append(f"{'She' if turn.role == 'user' else 'Assistant'}: {first[:150]}")
        if recent:
            lines += ["Recent messages:"] + recent
        return "\n".join(lines) or "Nothing yet: this is the first message."

    def from_model(self, message):
        response, _ = models.chat(
            "route",
            messages=[{"role": "system", "content": ROUTER_PROMPT},
                      {"role": "user", "content": f"{self.summary()}\n\nNew message: {message}"}],
            tools=ROUTER_TOOLS,
            options={"temperature": 0.1},
        )
        calls = response["message"].get("tool_calls") or []
        if not calls:
            return Route("reply", "model", "no tool", text=NOT_SURE)
        function = calls[0]["function"]
        args = function.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        if cli.DEBUG:
            print(f"[route] model chose {function.get('name')} {args}")
        return self._from_model(function.get("name"), args, message)

    def _from_model(self, name, args, message):
        """The model's tool call, checked: a real tool, a list number in
        range, "current" only when there's a current recipe."""
        detail = f"{name}"
        if name == "ask_user":
            question = str(args.get("question") or "").strip()
            return Route("reply", "model", "ask user", text=question or NOT_SURE)
        if name == "find_by_ingredients":
            items = args.get("ingredients") or []
            if isinstance(items, str):
                items = [items]
            items = clean_items(", ".join(str(i) for i in items))
            mode = args.get("mode") or "new"
            have = self.focus.have
            if mode == "add":
                items = have + [i for i in items if i not in have]
            elif mode == "remove":
                items = [h for h in have if h not in items]
            if not items:
                return Route("reply", "model", f"{detail} empty", text="Which ingredients do you have?")
            return Route("match", "model", f"{mode} {items}", mode="run", request=", ".join(items))
        if name == "filter_recipes":
            dish = str(args.get("dish") or "").strip()
            every = dish.lower() in ("", "none")
            if dish.lower() in ("none", "these", "the last list", "last list", "list"):
                dish = ""
            without = args.get("without")
            without = without if isinstance(without, bool) else str(without).lower() == "true"
            route = self.filter_route("model", str(args.get("ingredient") or ""), without, dish, message,
                                      every=every)
            # "what goes well with pumpkin pie?" once came back as a
            # filter with no ingredient in it: a question, so answer it.
            return route or Route("ask", "model", f"{detail}, not an ingredient or dish, so answered",
                                  mode="find", find_text=message, request=message)
        if name not in ("find_or_answer", "scale_recipe"):
            return Route("reply", "model", f"unknown tool {name!r}", text=NOT_SURE)

        action = "ask" if name == "find_or_answer" else "scale"
        text = str(args.get("question") or args.get("request") or "").strip() or message
        if action == "scale" and not SOUNDS_LIKE_SCALING_RE.search(message):
            # "what's for dinner" once came back as "scale the current
            # recipe"; a message with no amount or size in it isn't
            # scaled on the model's word alone.
            recipe = self.current()
            what = recipe.title if recipe else "a recipe"
            return Route("reply", "model", "scale, but no amount",
                         text=f'Do you want me to scale {what}? Tell me how much, e.g. "double it" or "for 8 people".')
        ref = str(args.get("recipe") or "none").strip().lower()
        if ref == "current":
            recipe = self.current()
            if recipe is None:
                return Route("reply", "model", f"{action} current, but none",
                             text="Which recipe do you mean?", pending=Pending("need_recipe", action, text))
            if action == "scale":
                if args.get("from_original"):
                    text = f"{text} (original)"
                return self.scale_route("model", recipe, text, "current")
            return Route("ask", "model", "about current", mode="about", recipe=recipe, request=text)
        if ref.lstrip("#").isdigit():
            found, problem = self.numbered_item(int(ref.lstrip("#")), "model")
            if problem:
                return problem
            if action == "scale":
                return self.scale_route("model", found, text, f"#{ref}")
            return Route("ask", "model", f"show #{ref}", mode="show", recipe=found, request=text)
        if action == "scale":
            return Route("scale", "model", "named", mode="find", find_text=text, request=text)
        return Route("ask", "model", "find", mode="find", find_text=text, request=text)

    def back_rule(self, message):
        """"back", "back to the list": first, so a list waiting on an
        answer doesn't read "back" as title words."""
        if BACK_RE.match(message):
            return Route("ask", "rule", "back", mode="back", request=message)
        m = BACK_THEN_RE.match(message)
        if m:
            # find_text: what to do once back (turn.respond reads it then).
            return Route("ask", "rule", "back, then", mode="back", request=message, find_text=m.group("rest"))
        return None

    def route(self, message):
        for step in (self.back_rule, self.from_pending, self.from_rules, self.list_reply_route, self.from_model):
            route = step(message)
            if route is not None:
                if cli.DEBUG:
                    print(f"[route] {route.label}")
                return route


def route(state, message, candidates=None):
    return Router(state, candidates).route(message)


NOT_SURE = "I'm not sure what you mean. Could you say it another way, or name the recipe?"

ROUTER_PROMPT = """You route messages in a chat with a cookbook assistant. The person
cooks from their own cookbooks. Call exactly one tool.

Use the conversation state to work out what "it", "that one" or "the
second one" refer to. A number refers to the last numbered list. Scaling
builds on the current scale unless she says "original" or "as written".
Never invent a recipe. If you can't tell what she means, call ask_user
with one short question instead of guessing."""

_RECIPE_ARG = {
    "type": "string",
    "description": ('Which recipe: "current" (the current recipe), a number (that item of the last '
                    'numbered list), "named" (a recipe named in the message), or "none".'),
}

ROUTER_TOOLS = [
    {"type": "function", "function": {
        "name": "find_or_answer",
        "description": "Show a recipe, or answer a question from the cookbooks.",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string",
                         "description": "Her request, reworded so it makes sense on its own."},
            "recipe": _RECIPE_ARG,
        }, "required": ["question", "recipe"]}}},
    {"type": "function", "function": {
        "name": "scale_recipe",
        "description": "Scale a recipe up or down: a multiplier, a number of servings, a pan size, "
                       "or the amount of one ingredient she has.",
        "parameters": {"type": "object", "properties": {
            "request": {"type": "string",
                        "description": 'The scaling request on its own, e.g. "halve it", "for 12 people".'},
            "recipe": _RECIPE_ARG,
            "from_original": {"type": "boolean",
                              "description": "True if she means the recipe as written, not its current scale."},
        }, "required": ["request", "recipe"]}}},
    {"type": "function", "function": {
        "name": "find_by_ingredients",
        "description": "Find recipes she can make from ingredients she has.",
        "parameters": {"type": "object", "properties": {
            "ingredients": {"type": "array", "items": {"type": "string"}},
            "mode": {"type": "string", "enum": ["new", "add", "remove"],
                     "description": "new: only these; add or remove: change the last ingredients searched."},
        }, "required": ["ingredients", "mode"]}}},
    {"type": "function", "function": {
        "name": "filter_recipes",
        "description": "Find recipes that use an ingredient, or that don't: from the last numbered list "
                       "(\"do any of these use butter\") or from every recipe of a dish (\"a pumpkin pie "
                       "without half and half\"). Only when she names an ingredient to have or leave out.",
        "parameters": {"type": "object", "properties": {
            "ingredient": {"type": "string"},
            "without": {"type": "boolean", "description": "True for the recipes that don't use it."},
            "dish": {"type": "string",
                     "description": 'The dish to look through ("pumpkin pie"), or "" for the last numbered list.'},
        }, "required": ["ingredient", "without", "dish"]}}},
    {"type": "function", "function": {
        "name": "ask_user",
        "description": "Ask her one short question when the message is unclear.",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string"},
        }, "required": ["question"]}}},
]
