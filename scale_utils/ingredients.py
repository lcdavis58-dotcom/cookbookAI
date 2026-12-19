"""
Shared ingredient-block engine: finds a recipe's ingredient list and
splits it into groups, using the book's own format rules from
books/.

Every book's ingredient list has the same overall shape: some header
material, then ingredient lines (optionally split into labeled groups),
then instruction steps, then maybe notes/variations. What differs per
book is only how to recognize each of those (ingredient_start, STEP_RE,
section_label, BATCH_LABEL_RE, SKIP_RE, parse_ingredient_line on the
book's module), so this engine, including line-wrap joining and finding
component labels, is shared by every book.
"""

import re

from books import profile_for
from common.text_parsing import heading_text, is_component_label
from scale_utils.line_fallbacks import parse_fallback

# Asides at the end of a recipe ("DO AHEAD", "NOTES", "VARIATION 2"). Once
# one starts, nothing after it belongs in the scaled list: a variation's
# ingredients are an alternative, not an addition, and a variation can
# carry its own component labels that would otherwise restart the list.
# A book can name more of its own (ASIDE_RE, Book on Pie's "PIE-DEAS").
ASIDE_LABEL_RE = re.compile(r"^(?:DO AHEAD|NOTES?|TIPS?|VARIATIONS?)(?:\s+\d+)?$")

# A batch label's one-line description right under it, e.g. "(for
# a thick layer over the whole pie)" under FULL BATCH.
_DESCRIPTION_RE = re.compile(r"^\(.*\)$")


class IngredientGroups(dict):
    """{group_name: [ingredients]} in the order they appear, plus what
    each group is:
      kinds         group_name -> "batch" (one of several alternative
                    sizes, only one gets made), "optional" (a component
                    the recipe can do without) or "component" (always
                    made). "default", the ingredients before any label,
                    is a component.
      descriptions  group_name -> the line describing a batch, if any.
    """

    def __init__(self):
        super().__init__()
        self.kinds = {}
        self.descriptions = {}

    @property
    def batches(self):
        return [name for name in self if self.kinds.get(name) == "batch"]


_SMALL_WORDS = {"a", "an", "and", "as", "for", "in", "of", "on", "or", "the", "to", "with"}


def label_title(heading):
    """An ALL-CAPS heading as a display name: "RICE PUDDING CAKE AND
    ASSEMBLY" -> "Rice Pudding Cake and Assembly", "BEEF-AND MUSHROOM
    FILLING" -> "Beef-and Mushroom Filling"."""
    words = []
    for i, word in enumerate(heading.lower().split()):
        parts = word.split("-")
        parts = [p if (i or j) and p in _SMALL_WORDS else p[:1].upper() + p[1:]
                 for j, p in enumerate(parts)]
        words.append("-".join(parts))
    return " ".join(words)


def group_kind(label, book):
    """"batch", "optional" or "component" for a label as printed."""
    upper = label.upper()
    if book.BATCH_LABEL_RE is not None and book.BATCH_LABEL_RE.match(upper):
        return "batch"
    if "OPTIONAL" in upper:
        return "optional"
    return "component"


# A wrapped line with the next ingredient after it: "sugar 11/2 cups
# cream". Only after a word or two that end a name: not when the amount
# belongs to the wrap ("sugar, plus 2 tablespoons", "or 1 cup", "mixed
# with 3/4 cup water", "feed the cakes 2 tablespoons a week").
_NEXT_INGREDIENT_RE = re.compile(
    r"^([a-z][\w’'-]*(?:\s+[a-z][\w’'-]*)?(?<!\bplus)(?<!\bor)(?<!\bto)(?<!\babout)(?<!\band)"
    r"(?<!\bwith)(?<!\bof)(?<!\bthe))"
    r"\s+(\d[\d/]*\s+(?:cups?|tablespoons?|teaspoons?)\s+[a-z].*)$")


def _is_wrapped_continuation(pending, line):
    """Whether `line` is the PDF's line-wrap of the ingredient line before
    it rather than a new line of its own. Any of three signals is enough:
      - the previous line left a parenthesis open, e.g. "coarsely chopped
        (2.1 oz /" followed by "60g)". This one wins even when the next
        line starts with a digit.
      - the line starts lowercase ("to liquefy", "bananas", "temperature").
        Ingredient lines start with an amount, and the few that don't
        ("Neutral oil for the pan", "Flaky salt, for sprinkling") start
        with a capital, so a lowercase start can only be a continuation.
      - the line starts with "(", an aside about the line above, like
        "(optional)" or "(about 3 medium)". A batch label's own "(for
        ...)" description is taken before this is ever asked.
    """
    return (pending.count("(") > pending.count(")") or line[:1].islower()
            or line.startswith("("))


def _continues_skipped(skipped, line, parse):
    """Whether `line` is the wrap of a skipped line ("Special Equipment:
    9-inch round cake" then "pan (preferably light-colored)"), so it's skipped
    too. Same signals as an ingredient's wrap, plus a digit start that
    doesn't parse ("8-inch square pans (measured across the top)"), since an
    equipment list isn't an ingredient. A capitalized line right after it,
    like "Butter for the pan", is the list resuming."""
    return (_is_wrapped_continuation(skipped, line)
            or (line[:1].isdigit() and not parse(line)))


def _labels_group(lines, i, parse, in_ingredients):
    """Whether the heading at lines[i] labels a group of ingredients: an
    ingredient the book's parser reads follows it (is_component_label).
    While the list is still going, a line only the fallbacks read will
    do too, for a group of unmeasured things ("GARNISH" / "Cherry
    tomatoes, halved"); after the steps start, that would let any
    heading restart the list."""
    if is_component_label(lines, i, parse):
        return True
    return in_ingredients and is_component_label(lines, i, lambda s: parse_fallback(s, parse))


def extract_ingredient_groups(chunk_text, strategy, trace=None):
    """Split a recipe's ingredient block into named groups using the
    book's format rules. Wrapped ingredient lines are joined back into one
    line before parsing, so the name and the metric amount aren't lost
    when the PDF breaks a long ingredient across two lines.

    A line the book's own parser rejects gets a second try with the
    book-independent fallbacks in scale_utils/line_fallbacks.py ("Pinch
    of salt", "Scant 1 g / ...", "Butter for the pan").

    A group label is either one the book itself recognizes (its
    section_label, e.g. Book on Pie's "FULL BATCH"), or any ALL-CAPS
    heading followed within a few lines by an ingredient
    (is_component_label, the same rule ingest uses to keep components
    inside their recipe).

    Returns an IngredientGroups: {group_name: [ingredients]}, "default"
    for ingredients before any label, plus each group's kind (batch,
    component or optional) and any batch descriptions. Empty groups are
    dropped (a label with nothing parsed under it isn't a real choice to
    offer, or a heading worth printing).

    trace, if given, is called as trace(kind, text) for every line, saying
    what was decided about it ("before start", "label", "step", "parsed",
    "rejected", "blank", ...). The diagnostics pass it (tools/diagnostics/
    ingredient_trace.py), and so does the website's recipe layout
    (chat/layout.py); it never changes the result.
    """
    book = profile_for(strategy)
    if trace is None:
        def trace(kind, text):
            pass
    groups = IngredientGroups()
    groups["default"] = []
    groups.kinds["default"] = "component"
    current = "default"
    in_ingredients = True
    in_aside = False
    describing = None
    skipped_text = None
    pending = None
    last_line = None  # the last line added to pending, as printed

    def flush():
        nonlocal pending
        if pending is not None:
            parsed = (book.parse_ingredient_line(pending)
                      or parse_fallback(pending, book.parse_ingredient_line))
            if parsed:
                groups[current].append(parsed)
            trace("parsed" if parsed else "rejected", pending)
            pending = None

    lines = chunk_text.splitlines()
    start = book.ingredient_start(lines)
    # A book whose steps can't be told from a line alone says where its
    # list ends instead (BraveTart's "Make the dough:" looks just like
    # its "Cookies:" label).
    end = book.ingredient_end(lines, start) if hasattr(book, "ingredient_end") else len(lines)
    for line in lines[:start]:
        trace("before start" if line.strip() else "blank", line)
    for i in range(start, len(lines)):
        stripped = lines[i].strip()
        if i >= end:
            flush()
            trace("after list ended" if stripped else "blank", stripped)
            continue
        if not stripped:
            flush()
            trace("blank", "")
            continue
        if in_aside:
            trace("after aside", stripped)
            continue
        if skipped_text is not None:
            if _continues_skipped(skipped_text, stripped, book.parse_ingredient_line):
                skipped_text = f"{skipped_text} {stripped}"
                trace("skipped", stripped)
                continue
            skipped_text = None
        heading = heading_text(stripped)
        if heading and (ASIDE_LABEL_RE.match(heading)
                        or (book.ASIDE_RE is not None and book.ASIDE_RE.match(heading))):
            flush()
            in_aside = True
            trace("aside (ends list)", stripped)
            continue
        if describing and _DESCRIPTION_RE.match(stripped):
            groups.descriptions[describing] = stripped[1:-1].strip()
            describing = None
            trace("batch description", stripped)
            continue
        describing = None
        # A line the book says to skip is never a group label, even when
        # it's shaped like one (Flour Water Salt Yeast's "QUANTITY" column
        # header).
        if book.SKIP_RE and book.SKIP_RE.match(stripped):
            flush()
            skipped_text = stripped
            trace("skipped", stripped)
            continue
        group_name = book.section_label(stripped)
        if not group_name and heading and _labels_group(lines, i, book.parse_ingredient_line,
                                                        in_ingredients):
            group_name = label_title(heading)
        if group_name:
            flush()
            current = group_name
            groups.setdefault(current, [])
            groups.kinds[current] = group_kind(group_name, book)
            if groups.kinds[current] == "batch":
                describing = current
            in_ingredients = True
            trace("group label", stripped)
            continue
        if book.STEP_RE.match(stripped):
            flush()
            in_ingredients = False
            trace("step (ends list)", stripped)
            continue
        if not in_ingredients:
            trace("after list ended", stripped)
            continue

        if pending is not None and not (hasattr(book, "starts_new_line") and book.starts_new_line(stripped)) \
                and (_is_wrapped_continuation(pending, stripped)
                     or (hasattr(book, "is_continuation") and book.is_continuation(pending, last_line, stripped))):
            # "1/4 cup confectioners’" / "sugar 11/2 cups cream" (HTCEV):
            # the wrap and the next ingredient printed on one line.
            joined_next = _NEXT_INGREDIENT_RE.match(stripped) if stripped[:1].islower() else None
            if joined_next:
                pending = f"{pending} {joined_next.group(1)}"
                trace("joined to line above", joined_next.group(1))
                flush()
                pending = stripped = joined_next.group(2)
            else:
                pending = f"{pending} {stripped}"
                trace("joined to line above", stripped)
        else:
            flush()
            pending = stripped
        last_line = stripped
    flush()

    for name in [name for name, ings in groups.items() if not ings]:
        del groups[name]
    return groups


def pick_default_batch(groups):
    """When a scaling request doesn't specify which batch size to start
    from, decide a reasonable default: prefer a batch named "Full Batch"
    or "Regular Batch" (Book on Pie's names for "the normal amount"), fall
    back to the only group if there's just one, otherwise return None to
    signal that this is genuinely ambiguous and needs to be asked about.
    """
    if len(groups) == 1:
        return next(iter(groups))
    for name in groups:
        if name.lower() in ("full batch", "regular batch"):
            return name
    return None


# "3 large eggs plus 1 large egg yolk", "zest and 2 teaspoons juice":
# a second ingredient, with its own amount, after the first one's name.
_SECOND_AMOUNT_RE = re.compile(r",?\s+(plus|and)\s+(?=[\d½¼¾⅓⅔⅛])")
# A name that is only a unit ("1 tablespoon" read as 1 "tablespoon").
_UNIT_ONLY_RE = re.compile(r"^(?:cups?|tablespoons?|teaspoons?|tbsp|tsp|ounces?|oz|pounds?|lbs?|grams?|g|ml)\.?$",
                           re.IGNORECASE)
_LEADING_UNIT_RE = re.compile(r"^(cups?|tablespoons?|teaspoons?|tbsp\.?|tsp\.?|ounces?|oz\.?|pounds?|lbs?\.?)\s+",
                              re.IGNORECASE)
_UNIT_NAMES = {"tbsp": "tablespoon", "tsp": "teaspoon", "ounce": "oz", "ounces": "oz", "pound": "lb", "pounds": "lb",
               "lbs": "lb"}
# A choice of amounts before the plus: "flour or 2 cups all-purpose".
_OR_AN_AMOUNT_RE = re.compile(r"\bor\s+[\d½¼¾⅓⅔⅛]")
# What a part names the whole of: a yolk is an egg's, juice a lemon's.
_PART_OF = {"yolk": ("egg",), "white": ("egg",),
            "juice": ("lemon", "lime", "orange", "grapefruit"), "zest": ("lemon", "lime", "orange", "grapefruit")}


def _whole_named(part_name, first_name):
    """'large yolk' -> 'large egg yolk', 'juice' -> 'lemon juice' (from a
    first name of 'grated lemon zest'), so the part reads, and is
    flagged, as what it is."""
    m = re.match(r"^(.*?)(\w+)(\s*\(.*\))?$", part_name)
    if not m:
        return part_name
    before, part, after = m.group(1), m.group(2), m.group(3) or ""
    wholes = _PART_OF.get(part.lower().rstrip("s"), ())
    if not wholes or any(w in before.lower() for w in wholes):
        return part_name
    whole = "egg" if wholes == ("egg",) else next((w for w in wholes if w in first_name), None)
    return f"{before}{whole} {part}{after}" if whole else part_name


def split_plus(ing, strategy):
    """One parsed ingredient as the ingredients its line names. "3 large
    eggs plus 1 large egg yolk" is 3 eggs and 1 yolk, each scaled on its
    own (before 1.1.2 the yolk's 1 was part of the name and never
    scaled). What follows "plus" goes back through the book's own line
    parser; the line is left as it is when that fails, or the plus is
    inside a choice of amounts ("flour or 2 cups all-purpose plus ...")
    or parentheses ("8 ounces eggs (4 large eggs plus 1 large yolk)",
    where the weight covers both), or the second part is a bare count
    after "and" ("2 limes, 1 halved and 1 quartered"). A second amount
    with no name of its own ("olive oil, plus 1 tablespoon") is more of
    the first ingredient."""
    name = ing.get("name") or ""
    m = None if ing.get("unmeasured") else _SECOND_AMOUNT_RE.search(name)
    if not m:
        return [ing]
    first, rest = name[:m.start()].rstrip(" ,"), name[m.end():]
    outside_parens = re.sub(r"\([^)]*\)", "", first)
    if (not re.search(r"[a-z]", outside_parens, re.IGNORECASE) or _OR_AN_AMOUNT_RE.search(first)
            or first.count("(") != first.count(")") or re.match(r"to\b", first)):
        return [ing]
    book = profile_for(strategy)

    def parse(line):
        found = book.parse_ingredient_line(line) or parse_fallback(line, book.parse_ingredient_line)
        named = found and found.get("name") and not _UNIT_ONLY_RE.match(found["name"])
        if not named or found.get("unmeasured"):
            return None
        # A book whose lines lead with grams reads "1 tablespoon olive
        # oil" as 1 "tablespoon olive oil": the unit goes back where it
        # belongs.
        unit = _LEADING_UNIT_RE.match(found["name"])
        if unit and not found.get("imperial_unit") and not found.get("metric_amount"):
            word = unit.group(1).lower().rstrip(".")
            found = dict(found, name=found["name"][unit.end():],
                         imperial_unit=_UNIT_NAMES.get(word, word.rstrip("s")))
        return found
    second = parse(rest) or parse(f"{rest} {' '.join(outside_parens.split())}")
    if not second:
        return [ing]
    if m.group(1) == "and" and not second.get("imperial_unit") and not second.get("metric_amount"):
        return [ing]
    second = dict(second, name=_whole_named(second["name"], first.lower()), plus=True)
    return [dict(ing, name=first), second]
