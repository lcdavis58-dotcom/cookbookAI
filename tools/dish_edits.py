"""
Review the dish types changed on the website (match_utils/dish_edits.py,
1.3.3) and move them into the repository.

    python3 tools/dish_edits.py          # list the changes and the types added
    python3 tools/dish_edits.py move     # move them into dish_label_overrides.json

"move" writes each changed recipe into word_lists/universal/
dish_label_overrides.json (replacing that recipe's entry if it has one)
and takes it out of the website's file, so it's kept with the code and
the test that every override applies (testing/unit/test_dish_labels.py)
covers it. Commit the file afterward.

A change using a type added on the website stays where it is until that
type is in dish_types.json, with an "about" saying what it covers: the
model is shown every type there, and a type with no "about" would
mislabel recipes. Once it's there, "move" also takes it off the
website's list of added types.

Run from app/, on the machine the website runs on.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from common.config import DISH_EDITS_PATH  # noqa: E402
from common.word_list_loader import UNIVERSAL_DIR  # noqa: E402
from match_utils import dish_edits  # noqa: E402
from match_utils.dish_labels import load_types  # noqa: E402

OVERRIDES_PATH = os.path.join(UNIVERSAL_DIR, "dish_label_overrides.json")


def read_overrides(path=OVERRIDES_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_overrides(data, path=OVERRIDES_PATH):
    """In the file's own layout: one recipe a line, so a diff shows each
    change on its own."""
    lines = ",\n".join(f"  {json.dumps(r, ensure_ascii=False)}" for r in data["recipes"])
    head = {k: v for k, v in data.items() if k != "recipes"}
    text = "{\n" + "".join(f" {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)},\n" for k, v in head.items())
    text += f' "recipes": [\n{lines}\n ]\n}}\n'
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def shown_path(path):
    """path relative to the current folder, or as it is when it can't be
    (on Windows, a path on another drive)."""
    try:
        return os.path.relpath(path)
    except ValueError:
        return path


def report(edits, repo_types, overrides):
    """The lines listing every change and added type."""
    lines = []
    if not edits["recipes"] and not edits["types"]:
        return ["No dish types have been changed on the website."]
    for r in edits["recipes"]:
        old = overrides.get(dish_edits.key(r["title"], r["book"]))
        new_types = [t for t in r["types"] if t not in repo_types]
        notes = []
        if old is not None:
            notes.append(f"was {', '.join(old) or 'none'} in the overrides")
        if new_types:
            notes.append(f"waiting on {', '.join(new_types)} in dish_types.json")
        tail = f"  ({'; '.join(notes)})" if notes else ""
        lines.append(f"{r['title']} ({r['book']}): {', '.join(r['types']) or 'none'}"
                     f"  - {r.get('by', '?')}, {r.get('when', '?')}{tail}")
    for name, info in sorted(edits["types"].items()):
        state = "in dish_types.json now" if name in repo_types else "not in dish_types.json yet"
        lines.append(f"New type {name!r}: added by {info.get('by', '?')}, {info.get('when', '?')}, {state}")
    return lines


def move(edits, repo_types, overrides_data):
    """Moves every change whose types are all in dish_types.json into
    overrides_data, and drops the added types that are there now.
    Returns (moved, kept) lists of recipes."""
    moved, kept = [], []
    for r in edits["recipes"]:
        (moved if all(t in repo_types for t in r["types"]) else kept).append(r)
    for r in moved:
        k = dish_edits.key(r["title"], r["book"])
        entry = {"title": r["title"], "book": r["book"], "types": r["types"],
                 "edit": f"{r.get('by', '?')} {r.get('when', '?')[:10]}"}
        recipes = overrides_data["recipes"]
        at = next((i for i, o in enumerate(recipes) if dish_edits.key(o["title"], o["book"]) == k), None)
        if at is None:
            recipes.append(entry)
        else:
            recipes[at] = entry
    edits["recipes"] = kept
    edits["types"] = {name: info for name, info in edits["types"].items() if name not in repo_types}
    return moved, kept


def main(argv=None, edits_path=DISH_EDITS_PATH, overrides_path=OVERRIDES_PATH):
    parser = argparse.ArgumentParser(description="Review the dish types changed on the website.")
    parser.add_argument("command", nargs="?", choices=["move"], help="move the changes into the repository")
    args = parser.parse_args(argv)
    repo_types = load_types(site=False)
    overrides_data = read_overrides(overrides_path)
    overrides = {dish_edits.key(o["title"], o["book"]): o["types"] for o in overrides_data["recipes"]}
    try:
        edits = dish_edits.load(edits_path, strict=True)
    except dish_edits.EditError as error:
        print(error)
        return 1
    if args.command != "move":
        print("\n".join(report(edits, repo_types, overrides)))
        return 0
    moved, kept = move(edits, repo_types, overrides_data)
    if moved:
        write_overrides(overrides_data, overrides_path)
    dish_edits.save(edits, edits_path)
    print(f"Moved {len(moved)} into {shown_path(overrides_path)}" + (": commit it." if moved else "."))
    for r in kept:
        waiting = ", ".join(t for t in r["types"] if t not in repo_types)
        print(f"Kept {r['title']} ({r['book']}): add {waiting} to dish_types.json first, with an \"about\".")
    return 0


if __name__ == "__main__":
    sys.exit(main())
