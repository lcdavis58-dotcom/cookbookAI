"""
How the website's recipe layout (chat/layout.py, 1.3.0) does on every
recipe in the index: per book, how many are laid out and how many fall
back to the book's plain lines, and why. Also counts what's worth a
look in the laid-out ones: headings that look too long to be headings,
and paragraphs that start like an ingredient (a list the parser missed).

Needs the database and the recipe index. Run from the repo folder:
    python tools/diagnostics/layout_report.py
    python tools/diagnostics/layout_report.py --book "The Cookie Book"

Prints counts only; the titles, and the lines in question, which quote
the books, go to testing/one_off/layout_report.txt.
"""

import argparse
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from books import RECIPE_AWARE_BOOKS, profile_for  # noqa: E402  (imports need the path above)
from chat import layout  # noqa: E402
from common.config import PROJECT_ROOT  # noqa: E402
from match_utils.recipe_index import load_index  # noqa: E402
from query_utils.retrieval import recipe_text_by_id  # noqa: E402

REPORT_PATH = os.path.join(PROJECT_ROOT, "testing", "one_off", "layout_report.txt")
LONG_HEADING = 60


def check(entry):
    """(why it's plain or None, [things worth a look])."""
    book = entry["book"]
    strategy = RECIPE_AWARE_BOOKS.get(book.lower().strip())
    if strategy is None:
        return "no book module", []
    text = recipe_text_by_id(entry["recipe_id"])
    if not text:
        return "not in the database", []
    blocks = layout.recipe(text, book)
    if blocks is None:
        has_table = any(line.strip() in ("INGREDIENT", "QUANTITY") for line in text.splitlines())
        return ("a table" if has_table else "no ingredients found"), []
    profile = profile_for(strategy)
    looks = []
    for block in blocks:
        if block["kind"] == "heading" and len(block["text"]) > LONG_HEADING:
            looks.append(f"long heading: {block['text']}")
        start = block.get("text", "")[:80]
        if (block["kind"] == "paragraph" and not profile.STEP_RE.match(start)
                and profile.parse_ingredient_line(start)):
            looks.append(f"paragraph like an ingredient: {block['text'][:100]}")
    return None, looks


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--book", help="only this book")
    args = parser.parse_args()
    entries = [e for e in load_index() if not args.book or e["book"] == args.book]
    counts = defaultdict(Counter)
    details = defaultdict(list)
    for entry in entries:
        why, looks = check(entry)
        book = entry["book"]
        counts[book]["recipes"] += 1
        counts[book][f"plain: {why}" if why else "laid out"] += 1
        counts[book]["worth a look"] += bool(looks)
        if why:
            details[book].append(f"  plain ({why}): {entry['title']}")
        details[book] += [f"  {entry['title']}: {look}" for look in looks]

    for book in sorted(counts):
        c = counts[book]
        plain = ", ".join(f"{k[7:]} {v}" for k, v in sorted(c.items()) if k.startswith("plain: "))
        print(f"{book}: {c['laid out']}/{c['recipes']} laid out"
              + (f"; plain: {plain}" if plain else "") + f"; worth a look: {c['worth a look']}")
    os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
    with open(REPORT_PATH, "w", encoding="utf-8", newline="\n") as f:
        for book in sorted(details):
            f.write(f"{book}\n" + "\n".join(details[book]) + "\n\n")
    print(f"\nDetails: {REPORT_PATH}")


if __name__ == "__main__":
    main()
