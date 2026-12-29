"""
How the website lays a reply out (1.3.0), beside the plain text every
reply already has. A layout is a list of blocks, plain dicts so they
save in the chat file as they are:

    {"kind": "title", "text", "source"}     a recipe's name, and its book and page,
                                            plus "recipe" and "book" (1.3.3): the
                                            index's title and book, for its dish types
    {"kind": "heading", "text"}             a group of ingredients, "Make the dough:"
    {"kind": "paragraph", "text"}
    {"kind": "note", "text"}                something said about the reply, in small type
    {"kind": "yield", "text"}               "Makes 12", with the times printed beside it
    {"kind": "ingredients", "items"}        each {"text"}, or for a scaled one
                                            {"text", "original", "scaled", "notes"}
    {"kind": "choices", "items"}            a numbered list, each {"number", "text", "book"}
                                            ("book" left out when a heading names it)

A recipe's blocks, after its title, also carry the section of the recipe
they're in, "section": "intro", "ingredients", "steps" or "notes" (the
asides after the steps: do ahead, variations). The page draws a box
around each run of one section (sections()); a scaled recipe's
ingredients are in "ingredients" too. Blocks with no section (a title,
a list of recipes) are drawn as they are.

A recipe is laid out from the decisions the ingredient parser already
makes about each line (scale_utils/ingredients.py, its trace): which
lines are ingredients, which label a group, where the steps start. The
rest is prose whose lines the PDF broke, joined back into paragraphs.

of(action, result) is None for a reply with no layout, which the page
shows as its plain text: anything other than a recipe, a scaled recipe
or a list, and a recipe whose ingredients the parser found none of,
since a layout that's wrong is worse than the book's own lines.
"""

import re

from actions import ask
from actions.scale import scaled_ingredient_parts
from books import RECIPE_AWARE_BOOKS, profile_for
from books.engine import yield_block_length
from chat.reply import MORE_HINT, PICK_HINT
from common.text_parsing import heading_text
from scale_utils.ingredients import extract_ingredient_groups, label_title

# What ends a sentence, so the line can end a paragraph: ". ! ? :" maybe
# followed by a closing quote or parenthesis.
_SENTENCE_END_RE = re.compile(r"[.!?:][\"”’')\]]*$")
# Anything that ends a phrase: a short line ending in none of these, on
# its own between paragraphs, is a heading ("Second Levain Feeding").
_PHRASE_END_RE = re.compile(r"[.!?:;,][\"”’')\]]*$")
# A yield line of a book whose YIELD_RE is something else (Dessert
# Person's is its "Season:" line, with "Serves 8" further down).
_YIELD_WORDS_RE = re.compile(r"^(?:makes|serves|yields?)\b.{0,60}$", re.IGNORECASE)
# How a name starts: a capital, or a count before one ("11 Great
# Seasonings for Applesauce").
_NAME_START_RE = re.compile(r"^(?:\d+ )?[A-Z]")
# A heading that starts a recipe's notes, after its steps.
_NOTES_HEADING_RE = re.compile(r"^(?:variations?|notes?|tips?|do ahead|make ahead|storage|pro tips)\b", re.IGNORECASE)
# A heading that ends with a colon: "Make the dough:", "To Finish:".
_COLON_HEADING_RE = re.compile(r"^[A-Z][^.!?:]{0,40}:$")
# A paragraph line shorter than this share of the column's width ends the
# paragraph when it ends a sentence: the last line of a paragraph stops
# short, the lines inside it fill the column.
_SHORT_SHARE = 0.8
_HEADING_SHARE = 0.6
_HEADING_MOST_WORDS = 8


def of(action, result):
    """{"blocks": [...]} for the reply to an action's result, or None."""
    blocks = None
    if action == "ask":
        blocks = _ask(result)
    elif action == "scale":
        blocks = _scale(result)
    return {"blocks": blocks} if blocks else None


def _ask(result):
    notes = [{"kind": "note", "text": w} for w in result.warnings]
    if result.kind == "recipe":
        c = result.recipe
        body = recipe(result.text, c.book)
        if body is None:
            return None
        notes += [{"kind": "note", "text": line} for line in (result.note, ask.variation_note(result)) if line]
        return [*notes, {"kind": "title", "text": c.title, "source": f"{c.book}, {ask.page_note(c)}",
                          "recipe": c.title, "book": c.book}, *body]
    if result.kind == "choices":
        total = len(result.choices) + result.more
        heading = result.heading or f"I found {total} recipes for that. Which one?"
        if result.start > 1:
            heading = "More of them:"
        items = [(n, ask.choice_label(result, c), c.book) for n, c in enumerate(result.choices, result.start)]
        tail = [result.footer] if result.footer else []
        return [*notes, {"kind": "paragraph", "text": heading}, *choices(items),
                *_more_and_hint(result.more, tail)]
    return None


def _more_and_hint(more, tail=()):
    blocks = []
    if more:
        blocks.append({"kind": "note", "text": f"...and {more} more. {MORE_HINT} "
                                               "Or add more of the name to narrow it down."})
    blocks += [{"kind": "paragraph", "text": line.strip()} for line in tail if line.strip()]
    blocks.append({"kind": "note", "text": PICK_HINT})
    return blocks


def _scale(result):
    if result.kind == "choices":
        if result.partial:
            heading = "I couldn't find a recipe by exactly that name. Did you mean one of these?"
        else:
            heading = f"I found {len(result.choices) + result.more} recipes that could be. Which one?"
        items = [(n, c.title, c.book) for n, c in enumerate(result.choices, 1)]
        return [{"kind": "paragraph", "text": heading}, *choices(items), *_more_and_hint(result.more)]
    if result.kind != "scaled":
        return None
    batch = f" ({result.batch})" if result.batch else ""
    blocks = [{"kind": "title", "text": f"{result.title}{batch}", "source": f"{result.book}, scaled",
               "recipe": result.recipe.title if result.recipe else result.title, "book": result.book},
              {"kind": "paragraph", "text": result.explanation}]
    for section in result.sections:
        if section.heading is not None:
            blocks.append({"kind": "heading", "section": "ingredients",
                           "text": f"{section.heading}{' (optional)' if section.optional else ''}"})
        items = []
        for ing in section.ingredients:
            parts = scaled_ingredient_parts(ing)
            if parts["scaled"] is None:
                items.append({"text": parts["name"], "original": None, "scaled": "as needed, not scaled",
                              "notes": []})
            else:
                items.append({"text": parts["name"], "original": parts["original"], "scaled": parts["scaled"],
                              "notes": [note for _, note in parts["notes"]]})
        if items:
            blocks.append({"kind": "ingredients", "section": "ingredients", "items": items})
    return blocks


SECTION_NAMES = {"intro": "Intro", "ingredients": "Ingredients", "steps": "Steps", "notes": "Notes"}

# ---------------------------------------------------------------- printing (1.3.5)

STEPS_NOT_SCALED = ("The steps are the book's, not scaled: check any amounts, pan sizes and times in them "
                    "against the scaled ingredients.")
NO_STEPS = "The recipe's steps couldn't be added: ask for the recipe again to print them."


def title_block(shown):
    """A laid-out reply's recipe title block, or None for a reply that
    isn't a recipe (a list)."""
    return next((b for b in (shown or {}).get("blocks", []) if b["kind"] == "title"), None)


def is_scaled(shown):
    title = title_block(shown)
    return title is not None and title.get("source", "").endswith(", scaled")


def print_blocks(shown, recipe_blocks=None):
    """A recipe reply's blocks for its print page. A scaled reply lays out
    only its ingredients, so it gets the recipe's own steps and notes
    (recipe_blocks, the recipe as shown: recipe()) after them, under a
    note that they aren't scaled; without recipe_blocks, a note saying
    so. The recipe's intro is left out: its yield is the book's."""
    blocks = list(shown["blocks"])
    if not is_scaled(shown):
        return blocks
    rest = [b for b in recipe_blocks or [] if b.get("section") in ("steps", "notes")]
    if not rest:
        return [*blocks, {"kind": "note", "text": NO_STEPS}]
    return [*blocks, {"kind": "note", "text": STEPS_NOT_SCALED}, *rest]


def print_title(shown):
    """The print page's title, which the browser offers as the PDF's
    name: "Homemade Cinnamon Rolls (scaled)"."""
    title = title_block(shown)
    return f"{title['text']} (scaled)" if is_scaled(shown) else title["text"]


def sections(blocks):
    """The blocks in runs to draw: [(section or None, [blocks])], a new
    run wherever the section changes. A run of None is drawn without a
    box."""
    runs = []
    for block in blocks:
        name = block.get("section")
        if runs and runs[-1][0] == name:
            runs[-1][1].append(block)
        else:
            runs.append((name, [block]))
    return runs


def choices(items):
    """A numbered list, items (number, text, book). When each book's
    recipes come together (a list "by book"), each book gets a heading;
    otherwise each line names its book."""
    books = [book for _, _, book in items]
    runs = [b for i, b in enumerate(books) if i == 0 or books[i - 1] != b]
    if len(runs) > 1 and len(runs) == len(set(runs)):
        blocks = []
        for n, text, book in items:
            if not blocks or blocks[-2]["text"] != book:
                blocks += [{"kind": "heading", "text": book}, {"kind": "choices", "items": []}]
            blocks[-1]["items"].append({"number": n, "text": text})
        return blocks
    return [{"kind": "choices", "items": [{"number": n, "text": text, "book": book} for n, text, book in items]}]


# ---------------------------------------------------------------- recipes


def recipe(text, book):
    """A recipe's text, from a book with a module, as blocks: everything
    but its title (the reply gives the title, from the index). None when
    the parser finds no ingredients in it."""
    strategy = RECIPE_AWARE_BOOKS.get((book or "").lower().strip())
    if strategy is None or not text:
        return None
    profile = profile_for(strategy)
    events = []
    extract_ingredient_groups(text, strategy, trace=lambda kind, line: events.append((kind, line)))
    if not any(kind == "parsed" for kind, _ in events):
        return None
    # A table's column headers ("INGREDIENT", "QUANTITY", Flour Water Salt
    # Yeast): its cells come out as lines in the wrong order, which the
    # book's own lines show better than a list would.
    if any(kind == "skipped" and heading_text(line) for kind, line in events):
        return None

    lines = text.splitlines()
    start = profile.ingredient_start(lines)
    blocks = []
    prose = []                          # (line, starts a paragraph) waiting to be joined
    section = "intro"                   # the section the lines being read are in

    def end_prose():
        for block in _prose_blocks(prose, profile):
            # A list the parser passed by is ingredients wherever it is.
            block["section"] = "ingredients" if block["kind"] == "ingredients" else section
            blocks.append(block)
        prose.clear()

    def enter(new):
        """Lines from here on are in section new."""
        nonlocal section
        if new != section:
            end_prose()
            section = new

    def add(block):
        end_prose()
        block["section"] = section
        blocks.append(block)

    # The header: title, intro and yield, read here since the parser
    # only passes it by. Its lines are the first `start` events.
    title_lines = 2 if _has_subtitle(profile, lines) else 1
    i = 0
    seen = 0
    while i < min(start, len(lines)):
        line = lines[i].strip()
        if not line:
            prose.append(("", True))
            i += 1
            continue
        seen += 1
        if seen <= title_lines:
            i += 1
            continue
        if _is_yield(profile, line):
            end_prose()
            n = yield_block_length(lines, i, profile.HEADER_FIELD_RE)
            # A wrapped "20 minutes | Difficulty: 2 (Easy)" goes on with
            # the times, which the yield block stops short of.
            while i + n < start and " | " in lines[i + n]:
                n += 1
            add({"kind": "yield", "text": _join([ln.strip() for ln in lines[i:i + n]])})
            i += n
            continue
        prose.append((line, False))
        i += 1

    last = None
    for kind, line in events[start:]:
        if kind == "blank":
            prose.append(("", True))
        elif kind in ("parsed", "rejected"):
            enter("ingredients")
            end_prose()
            if not blocks or blocks[-1]["kind"] != "ingredients":
                add({"kind": "ingredients", "items": []})
            blocks[-1]["items"].append({"text": line})
        elif kind in ("group label", "aside (ends list)"):
            enter("ingredients" if kind == "group label" else "notes")
            add({"kind": "heading", "text": profile.section_label(line) or label_title(heading_text(line) or line)})
        elif kind == "batch description":
            enter("ingredients")
            add({"kind": "note", "text": line})
        elif kind == "skipped":                  # "Special Equipment: ...", and its wrapped lines
            enter("ingredients")
            prose.append((line, last != "skipped"))
        elif kind == "step (ends list)":
            enter("notes" if section == "notes" else "steps")
            prose.append((line, True))
        elif kind == "after aside":
            enter("notes")
            prose.append((line, False))
        elif kind in ("after list ended", "before start"):
            enter("notes" if section == "notes" else "steps")
            prose.append((line, False))
        # "joined to line above": already part of the ingredient it was joined to
        last = kind
    end_prose()
    return _notes_after_their_heading(blocks)


def _notes_after_their_heading(blocks):
    """A "Variations" or "Do Ahead" heading the parser didn't stop at
    (it's in mixed case, or comes after the steps) starts the notes: it
    and what follows it are moved out of the steps."""
    in_notes = False
    for block in blocks:
        if block["section"] == "steps" and block["kind"] == "heading" and _NOTES_HEADING_RE.match(block["text"]):
            in_notes = True
        elif block["section"] != "steps":
            in_notes = False
        if in_notes:
            block["section"] = "notes"
    return blocks


def _prose_blocks(prose, profile):
    """Paragraphs from prose lines, except that two or more lines in a
    row that the book's parser reads as ingredients stay a list: one the
    parser passed by, after the steps (How to Cook Everything
    Vegetarian's "Three Ways")."""
    def is_ingredient(line):
        return bool(line) and not profile.STEP_RE.match(line) and bool(profile.parse_ingredient_line(line))

    listed = [is_ingredient(line) for line, _ in prose]
    in_run = [listed[i] and ((i > 0 and listed[i - 1]) or (i + 1 < len(listed) and listed[i + 1]))
              for i in range(len(prose))]
    blocks, run = [], []
    for (line, starts), listed_here in zip(prose, in_run):
        if listed_here:
            if run and not isinstance(run[-1], dict):
                blocks.extend(paragraphs(run, is_ingredient))
                run = []
            if not run:
                run = [{"kind": "ingredients", "items": []}]
            run[0]["items"].append({"text": line})
            continue
        if run and isinstance(run[-1], dict):
            blocks.extend(run)
            run = []
        run.append((line, starts))
    if run and isinstance(run[-1], dict):
        blocks.extend(run)
    elif run:
        blocks.extend(paragraphs(run, is_ingredient))
    return blocks


def _has_subtitle(profile, lines):
    """Whether the title goes on onto a "with ..." second line."""
    first = next((line.strip() for line in lines if line.strip()), "")
    return profile.extract_title("\n".join(lines)) != first


def _is_yield(profile, line):
    return bool(profile.YIELD_RE.match(line) or _YIELD_WORDS_RE.match(line)
                or (profile.INGREDIENTS_AFTER_RE is not None and profile.INGREDIENTS_AFTER_RE.match(line)))


def paragraphs(prose, is_ingredient=lambda line: False):
    """Blocks from prose lines [(line, starts a paragraph)]: lines joined
    back into paragraphs, with headings on their own. "" is a blank line.
    A line is_ingredient reads, on its own among sentences (a variation's
    extra ingredient), is never run on into them."""
    lines = [line for line, _ in prose if line]
    width = _column_width(lines)
    blocks = []
    current = []

    def end():
        if current:
            blocks.append({"kind": "paragraph", "text": _join(current)})
            current.clear()

    previous = None                                 # the last line read, None after a blank line
    for n, (line, starts) in enumerate(prose):
        if not line:
            end()
            previous = None
            continue
        following = next((later for later, _ in prose[n + 1:] if later), None)
        if _is_heading(line, previous, following, width):
            end()
            blocks.append({"kind": "heading", "text": line.rstrip(":").strip() if line.endswith(":") else line})
            previous = None
            continue
        if (starts or previous is None or _ends_paragraph(previous, width) or _is_name(previous, width)
                or ((_is_name(line, width) or is_ingredient(line)) and _SENTENCE_END_RE.search(previous))
                or (is_ingredient(previous) and line[:1].isupper())):
            end()
        current.append(line)
        previous = line
    end()
    return blocks


def _column_width(lines):
    """How long a full line of this recipe's prose is: nearly the longest."""
    lengths = sorted(len(line) for line in lines)
    if not lengths:
        return 0
    return max(lengths[min(len(lengths) - 1, int(len(lengths) * 0.9))], 40)


def _ends_paragraph(line, width):
    return bool(_SENTENCE_END_RE.search(line)) and len(line) < width * _SHORT_SHARE


def _is_name(line, width):
    """A short line ending in no punctuation, like a recipe's name in a
    list of them ("Recommended Crusts"): never run on into the next."""
    return (_NAME_START_RE.match(line) and not _PHRASE_END_RE.search(line) and len(line) < width * _HEADING_SHARE
            and len(line.split()) <= _HEADING_MOST_WORDS)


def _is_heading(line, previous, following, width):
    """A line that's a heading of its own: ALL CAPS ("VARIATIONS"),
    ending in a colon ("Make the dough:"), or a name between paragraphs
    with a paragraph starting under it ("Second Levain Feeding", a
    variation's name). A name with another short line under it is one
    of a list of them, so not a heading."""
    if heading_text(line):
        return True
    if _COLON_HEADING_RE.match(line):
        return True
    starts_between = previous is None or _SENTENCE_END_RE.search(previous) or heading_text(previous)
    return bool(starts_between and _is_name(line, width) and following is not None
                and following[:1].isupper() and not _is_name(following, width) and not heading_text(following))


def _join(lines):
    """Lines the PDF broke, back into one: a line ending in a hyphen or a
    dash runs straight on into the next ("hands-on—" / "excellent"),
    any other gets a space."""
    text = ""
    for line in lines:
        if text and (text.endswith("—") or (text.endswith("-") and text[-2:-1].isalpha()
                                            and line[:1].islower())):
            text += line
        else:
            text = f"{text} {line}" if text else line
    return text
