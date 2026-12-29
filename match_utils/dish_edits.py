"""
Dish types changed on the website (1.3.3). Under a shown recipe's title
the page lists its dish types; either account can tick them off, pick
another type, or add one that isn't in word_lists/universal/
dish_types.json yet.

The changes are kept in DISH_EDITS_PATH, beside the recipe index and
outside the repository, since the site's machine doesn't commit:

    {"recipes": [{"title", "book", "types", "by", "when"}],
     "types": {"pierogi": {"by", "when"}}}

A recipe listed here has its types set the way dish_label_overrides.json
sets them (match_utils/dish_labels.py load_overrides), winning over that
file, so a change survives every rebuild. It's also written into the
recipe index at once (set_types), so the next question uses it with no
rebuild and no model call.

A type added here (a "site type") is known to the search
(dish_labels.load_types), but the labeling model is never shown it: it
has no "about" saying what it covers. It's on only the recipes it was
picked for, until it's moved into dish_types.json with an "about".

tools/dish_edits.py lists the changes and moves them into the
repository's dish_label_overrides.json, where a test covers every entry.
"""

import json
import os
import re
import threading
from datetime import datetime

from common.config import DISH_EDITS_PATH, RECIPE_INDEX_PATH
from query_utils.title_lookup import title_tokens, word_forms

# A new type's name: lowercase letters, spaces, hyphens and apostrophes.
MAX_TYPE_CHARS = 30
_NAME_RE = re.compile(r"[a-z](?:[a-z' -]{0,28}[a-z])?")
# Types one recipe can be given by hand. The model gives at most 3; a
# few more covers a recipe that's truly several things.
MAX_TYPES = 8

# One change at a time: the site answers requests on several threads,
# and two saves at once could each drop the other's change.
_lock = threading.Lock()


class EditError(ValueError):
    """The change can't be made: the changes file can't be read."""


class NoRecipe(EditError):
    """The index has no recipe of that title in that book."""


def key(title, book):
    """How a recipe is matched: its title, case and spacing aside, and its book."""
    return (" ".join((title or "").lower().split()), book or "")


def empty():
    return {"recipes": [], "types": {}}


def load(path=None, strict=False):
    """The saved changes. A missing file is none yet. An unreadable one
    is none too, with a warning, so the search never fails over it;
    strict (when saving) raises EditError instead, so a save never
    writes over changes it couldn't read."""
    path = path or DISH_EDITS_PATH
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return empty()
    except (OSError, ValueError) as error:
        if strict:
            raise EditError(f"couldn't read {path}: {error}") from error
        print(f"Warning: couldn't read {path} ({error}), so the website's dish type changes are left out.")
        return empty()
    if not isinstance(data, dict):
        if strict:
            raise EditError(f"{path} isn't a dish type changes file")
        return empty()
    data.setdefault("recipes", [])
    data.setdefault("types", {})
    return data


def save(data, path=None):
    """Writes the changes, through a temporary file so a crash never
    leaves half a file."""
    path = path or DISH_EDITS_PATH
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def overrides(path=None, data=None):
    """{(title, book): [types]} for every recipe changed on the site."""
    data = load(path) if data is None else data
    return {key(r["title"], r["book"]): list(r["types"]) for r in data["recipes"]}


def site_types(path=None, data=None):
    """{type: {"site": True}} for the types added on the site."""
    data = load(path) if data is None else data
    return {name: {"site": True} for name in data["types"]}


def type_name(text, types):
    """The type text names: an existing one when it's that type's name or
    one of its title words, plural or singular ("Cookies" is "cookie",
    "snickerdoodle" too), else the text itself, lowercased, as a new
    type's name. None when it can't be a name (digits, marks, too long)."""
    cleaned = " ".join((text or "").lower().split())
    if not _NAME_RE.fullmatch(cleaned) or len(cleaned) > MAX_TYPE_CHARS:
        return None
    if cleaned in types:
        return cleaned
    words = title_tokens(cleaned)
    if not words:
        return None
    for name, info in types.items():
        for alias in [name] + info.get("title_words", []):
            parts = title_tokens(alias)
            if len(parts) == len(words) and all(word_forms(a) & word_forms(b) for a, b in zip(words, parts)):
                return name
    return cleaned


def set_types(title, book, types, by, path=None, index_path=None, now=None):
    """Sets a recipe's dish types: saves the change, adds any type that's
    new as a site type, and writes the types (plus what they imply) into
    the recipe index. Returns the types now on the recipe. Raises
    NoRecipe when the index has no recipe of that title in that book,
    and EditError when the saved changes can't be read; either way it
    changes nothing.

    The change is saved before the index is written: if writing the
    index failed, the next rebuild would still apply it."""
    from match_utils import dish_labels  # imported late: it imports this module
    from match_utils.recipe_index import load_index, update_index  # imported late: same
    path = path or DISH_EDITS_PATH
    index_path = index_path or RECIPE_INDEX_PATH
    when = (now or datetime.now()).isoformat(timespec="seconds")
    recipe_key = key(title, book)
    chosen = sorted(set(types))

    def is_it(entry):
        return key(entry.get("title"), entry.get("book")) == recipe_key

    with _lock:
        if not any(is_it(e) for e in load_index(index_path) or []):
            raise NoRecipe(f"no recipe {title!r} in {book!r}")
        data = load(path, strict=True)
        repo = dish_labels.load_types(site=False)
        added = {t: {"by": by, "when": when} for t in chosen if t not in repo and t not in data["types"]}
        data["types"].update(added)
        data["recipes"] = [r for r in data["recipes"] if key(r["title"], r["book"]) != recipe_key]
        data["recipes"].append({"title": title, "book": book, "types": chosen, "by": by, "when": when})
        save(data, path)
        dishes = dish_labels.with_implied(set(chosen), {**site_types(data=data), **repo})

        def change(entries):
            for e in entries:
                if is_it(e):
                    e["dishes"] = dishes

        update_index(change, index_path)
    return dishes
