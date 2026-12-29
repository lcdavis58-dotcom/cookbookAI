# CookbookAI

[![CI](https://github.com/lcdavis58-dotcom/cookbookAI/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lcdavis58-dotcom/cookbookAI/actions/workflows/ci.yml)

Version 1.3.5

A local, private assistant for your own cookbooks. It reads cookbook PDFs into a vector database, then lets you ask questions about the recipes, scale them up or down, and find what you can make, in a chat on the command line or a website for your household. All of it runs on your own hardware with [Ollama](https://ollama.com) and [Chroma](https://www.trychroma.com); nothing is sent to a cloud service unless you choose to reach the website through one (see [The website](#the-website)).

Currently supported books (each has its own settings in `books/`):
- *The Book On Pie*
- *Dessert Person*
- *BraveTart*
- *The Fearless Baker*
- *What's For Dessert*
- *The Cookie Book*
- *Savory Baking*
- *Momofuku Milk Bar*
- *Genius Desserts*
- *Genius Recipes*
- *The Complete Cooking For Two Cookbook*
- *How to Cook Everything Vegetarian*
- *The Food Lab*
- *Salt Fat Acid Heat*
- *Flour Water Salt Yeast*
- *Ratio*

## What it does

**Chat** (`chat.py`): all of the below in one conversation, with follow-ups. Answer "which one?" with a number or part of the name, scale what's on screen again ("now halve it" builds on the last scale; "back to the original" undoes it), change the ingredients you searched ("add lemons", "without the pecans"), or ask about the recipe you're looking at.

```
python3 chat.py
> double the whipped cream
I found 2 recipes that could be. Which one? ...
> the classic one
Scaling 'Classic Whipped Cream' (Full Batch) from The Book On Pie... 2.0x
> now halve it
0.5x the 2x version = 1x the recipe as written
> what can I make with pecans and cream cheese
> add lemons
> #1
> how long does it chill?
```

Every message is saved as it's sent (in `chats/`), so a chat can be picked up later: `python3 chat.py` offers to continue the latest one and to answer a message that never got a reply. `--new` starts a new chat, `--list` lists them, `--open N` opens one; in a chat, `/help` lists the commands, and `/flag` marks the last reply as wrong (see Flagged replies below). Plain rules handle the common follow-ups; anything else goes to the chat model, and when it's unclear what you mean, it asks.

In a chat, "what pumpkin pie recipes do I have" (or just "pumpkin pie recipes") lists every recipe with those words in its title, by book (a roll is a bun too: "cinnamon roll recipes" finds "Cinnamon Buns"), plus the recipes with a variation of that name, saying which ("Rich Golden Bread, 6 Ways (its Cinnamon Buns variation)"), and a general name like "pie crust" lists every recipe of that kind, whatever the book calls it. A dish type like "cookies" or "soup" also finds recipes whose titles don't say so ("Brown Butter Snickerdoodles"): each recipe is labeled with its dish types when the index is built (see [Dish types](#dish-types)). "Show me a chocolate chip cookie recipe" offers every one you have, not just the closest titles. "More" shows the rest of a long list, numbered on from it. With a recipe on screen, "what about the extra-thick one" shows another recipe of that dish, and "show me the one from dessert person" shows that book's. "Show me the recipes from milk bar", "milk bar recipes" or "what recipes are in milk bar" lists every recipe in a book; part of a book's name is enough.

Lists can be filtered by an ingredient: "do any of these use half and half" lists the ones that do and says how many don't, "which ones don't use eggs" or "without nuts" lists the ones that don't, and a dish and an ingredient work in one go ("a pumpkin pie without half and half", "do I have a whipped cream recipe that uses chocolate"). An ingredient counts wherever it is: in a crust or other sub-recipe the recipe calls for ("in All-Buttah Pie Dough"), on an optional line, as one choice of a line ("heavy cream or half-and-half", so it can do without it), or in the title ("Chocolate Whipped Cream" uses cocoa). A general name finds its kinds ("chocolate" finds bittersweet chocolate and chocolate chips), except the ones that are different foods (white chocolate, `word_lists/universal/ingredient_varieties.json`). "Something with a pineapple flavor" lists the recipes with pineapple in the title.

More than 30 recipes ("show me a cookie recipe" finds about 200) and it asks you to narrow them down, suggesting the title words and books they have most of. Answer with one of those or anything else, and it's read within the same recipes: "a chocolate chip one", "with peanut butter", "no nuts", "from dessert person", or "show them all". Narrowing again keeps what you said before.

Any list on screen can be cut down the same way ("just the ones from milk bar", "only the chocolate ones"), and asking words are ignored ("just show me cakes", "let me see my filling recipes"); a book with none of the list's recipes says so. The last three lists are kept: "back" (or the "Back to the list" button under a recipe opened from a list) shows the list again, "back" once more the one before it, and "nevermind, show me the chicken ones" finds them in an earlier list or narrowing menu. A recipe on the list can still be named after opening another from it ("mint cheesecake"). When the rules can't read a reply to a list, the model reads it, choosing only among a pick, title words, a book, an ingredient to have or leave out, the whole list or going back; the answer is checked against the list before it's used (`chat/list_reader.py`).

**Ask about a recipe** (`query.py`): finds a recipe by its title (forgiving of plurals, accents, typos, filler words and words written apart or together, "butter cream" for "Buttercream"; add "from <book>" to pick a book, misspelled, shortened or as an acronym like "sfah") or by semantic search, and answers using only the text of your books, with book and page citations. A variation printed inside a recipe finds that recipe, and the reply says so ("Brown Butter Cream Cheese Frosting is a variation of Classic Cream Cheese Frosting"). A question that names a recipe ("what can I substitute for buttermilk in the pancakes?") is answered from that recipe's text instead of showing it. When no title matches exactly, the closest one is shown if it's clearly the closest.

```
python3 query.py "What page has the recipe for sweet tart dough?"
```

**Scale a recipe** (`scale.py`): by a multiplier, to a target yield, to a pan size, or to fit an ingredient you're short on. Amounts are converted to measuring tools you actually own, and ingredients that shouldn't scale linearly are flagged. A yield you state ("it usually feeds 5", "feeds five") is used over the recipe's own, and an amount you have is compared in its own unit (1 egg against the eggs, not their grams). A line naming two ingredients ("3 large eggs plus 1 large egg yolk", "lemon zest plus 1 teaspoon juice") scales both. Things that only come whole (`ingredient_rules/whole_items.json`) are rounded to whole eggs, cans, jars or pinches, with the exact amount in a note, and a crust isn't scaled at all, with a note that more or less filling usually means a different pan.

```
python3 scale.py "please double the classic whipped cream recipe"
python3 scale.py "the chocolate whipped cream feeds 6, I need 10"
python3 scale.py "classic whipped cream needs 2 eggs, I only have 1"
```

**Find recipes from what you have** (`match.py`): lists recipes that use what you name, the ones using the most of it first, then the ones using the rarer of your ingredients (pumpkin before heavy cream), then the ones missing the least. A recipe has to use all of one or two ingredients, or two-thirds of a longer list; if none do, it says so and shows the closest. Pantry staples (`word_lists/universal/pantry_staples.json`) are assumed on hand, and don't count toward how much of your list a recipe uses. A recipe that calls for another of the book's recipes (a crust, a curd, a sauce) counts it as on hand if you have it, have a general form of it ("pie crust" for a specific pie dough), or can make it from what you have. Misspelled ingredients ("cinamon") are corrected, and the correction is printed first.

```
python3 match.py "pecans, cream cheese, lemons"
```

Add `-d` to any of these commands for debug output.

## The website

The same chat in a browser (`serve.py`), for phones and computers: each person signs in and has their own chats, which they can rename (the pencil beside the title) or delete (the ✕ in the chat list). Replies are worked out in the background so a locked phone or lost signal doesn't lose one, and lists and ingredients can be tapped instead of typed.

A new reply appears word by word rather than all at once: an answer the model wrote at reading pace, anything else (a recipe, a list) in about a second. Tapping or scrolling shows the rest straight away. Recipes are laid out to read like a page: the intro, the yield, the ingredients as a list under their groups' headings, and the steps, with the lines the PDF broke joined back into paragraphs. Each part (intro, ingredients, steps, and the notes after them) is in its own colored box, which can be tapped closed to get it out of the way. The top bar names the recipe the chat is on, and its scale once it's scaled ("Classic Whipped Cream · The Book On Pie · 2×"), so it's always clear what "double it" or "how long does it chill?" is about. Scaled recipes list the new amounts beside the old in the same ingredients box, and lists of recipes are grouped by book. A recipe the layout can't read with confidence (a table in *Flour Water Salt Yeast*, a recipe with no ingredient list of its own) is shown as the book's lines, as before.

```
pip install flask flask-login flask-wtf waitress
python3 tools/add_user.py NAME     # create an account, or change its password
python3 serve.py                   # http://127.0.0.1:8000, this computer only
python3 serve.py --lan             # also reachable from your home network
```

Under a shown recipe's title is its dish types line ("Dish types: cookie, bar", then Change). Tap Change to untick a wrong type or type another; a name that isn't a type yet is asked about first ("Add it as a new type"). Either account can change them, and the change is used straight away, with no rebuild (see [Dish types](#dish-types)). `SHOW_DISH_TYPES=0` hides the line.

A recipe or scaled recipe in a chat has a print button beside its flag. It opens the recipe on a page of its own, laid out as in the chat (its intro, ingredients, steps and notes, without the chat around it), and the browser's print dialog, where "Save as PDF" saves it as a file named after the recipe. A scaled recipe prints its scaled ingredients (each with what the book says) and then the book's own steps and notes, with a reminder that the steps aren't scaled.

When it asks you to narrow a long list down, its suggestions can be tapped too. Under each reply is a small grey flag: tap it to say the reply was wrong, with an optional note on what was wrong. A flagged reply's flag turns red (tap it again to take the flag back), and green once the problem is fixed.

There's no sign-up page: `tools/add_user.py` also has `--list` and `--remove NAME`. Changing a password signs that account out everywhere. Each account's chats are in `chats/users/<name>/`, separate from the command line's in `chats/`.

**Reaching it from outside your home:** don't forward a router port to it. Use something that gates access first; [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) with an Access email allowlist works, and connects outward from your machine. Run `python3 serve.py --https`, without `--lan`, which also stops the login cookie being sent without HTTPS. Note that your chats and recipe text then pass through Cloudflare.

## Flagged replies

Replies flagged as wrong, on the website or with `/flag`, are saved in `flags/`, one file each, apart from the chats. Each one keeps everything needed to understand it, even after its chat is deleted: the whole chat up to the flagged reply, the note, what the chat was focused on, how each message was routed and how long the model took, the version, the model, and when the recipe index was built.

```
python3 tools/flagged.py                               # write the summaries, print how many are open
python3 tools/flagged.py handled ID "what covers it"   # a version or a test, e.g. "1.1.2"
python3 tools/flagged.py reopen ID                     # undo a mistaken "handled"
```

Each run rewrites `flags/open_flags.md` (still to fix) and `flags/handled_flags.md`, so they can be read without running it again. Marking a flag handled turns its flag green on the website. Like the chats, flags quote the books, so they stay out of the repository.

## Reliability, evals and guardrails

The model is a small local one (`qwen2.5:7b`), so the app is built not to trust it more than it has to.

- **Rules first, the model for what's left.** Plain rules over the recipe index handle the common requests (a title, a number from a list, "double it", "without the pecans", "what can I make with..."), with no model call: 82% of the 71 replies saved before 1.2.1, 10% more from answering a question the chat asked. The model routes the rest by calling one of a fixed set of tools.
- **Every tool call is checked before it runs.** An unknown tool, a list number that isn't on the list, a scale with no amount in her message, or a "current recipe" when there isn't one is refused and she's asked to say it another way. Scale amounts the model reads are checked against her words and the recipe (a yield it took from the recipe over the one she stated is corrected; made-up yields are refused), and the arithmetic is code, never the model. Dish labels must be one of the listed types.
- **Answers are checked against their sources** (`actions/answer_checks.py`). The prompt tells the model to use only the excerpts it's given, quote amounts exactly and cite only those books and pages. Before an answer is shown, every number in it (with its unit: "1½ cups", "350°F", "12 to 14 minutes") must be in an excerpt, every page cited must be a page it was given, and every one of the library's books it names must be a source. An answer that fails is sent back once with what was wrong; if it still fails, it's shown with a note saying what couldn't be found, so she checks the book. Known gaps: an amount copied from another line of the recipe passes, and advice with no number in it isn't checked.
- **Real-use mistakes become tests.** Any reply can be flagged as wrong (see [Flagged replies](#flagged-replies)). Each flag is reviewed, gets a regression test (skipped as a known gap until it's fixed), and is marked handled with what covers it.
- **Evals.** `tools/run_evals.py` scores 47 chat messages end to end against the real books, index and model (the routes, lists, scale factors and cited books), and reports the answer checks too (see [Evals](#evals)). Dish labels are scored against a hand-checked set and a 50-recipe hold-out set that is never tuned to (38 right, 10 with an extra wrong type, 2 wrong).
- **Metrics.** `tools/metrics.py` writes `metrics.md` in the data folder from every saved chat and flag, per version: how replies were routed, the model's tool calls that couldn't run as called, reply and model times, how many answers passed their checks at once, needed a second try or were shown with a warning, and flags per version. Chats keep the version of each reply from 1.2.1 on.

## Setup

```
pip install pymupdf chromadb ollama
ollama pull nomic-embed-text
ollama pull qwen2.5:7b         # the chat model, see below
```

Expected layout:

```
CookbookAI/
├── app/          <- this repository
├── chroma_db/    <- created by ingest.py
├── chats/        <- saved chats, one file each (CHATS_DIR overrides it)
├── flags/        <- replies flagged as wrong, and their summaries (FLAGS_DIR)
├── extracted/    <- saved PDF extractions, created by ingest.py
├── users.json    <- website accounts, password hashes only (USERS_PATH)
├── web_secret.key <- signs website logins, created on first run (WEB_SECRET_PATH)
└── cookbooks/    <- your PDFs (not included)
```

Book titles and PDF filenames are in `BOOK_FILES` in `common/config.py`, and the books to ingest in `INGEST_BOOKS` in `ingest.py`. To keep the PDFs somewhere else, set the `COOKBOOKS_DIR` environment variable. `COOKBOOK_DATA_DIR` moves everything the app writes (`chroma_db/`, `recipe_index.json`, `chats/`, `flags/`, `extracted/`) to another folder; keep it out of a synced folder like OneDrive or Dropbox, which would keep re-uploading a live database. `EXTRACT_DIR`, `CHATS_DIR` and `FLAGS_DIR` move just those. Then:

```
python3 ingest.py               # build or update the database
python3 tools/build_recipe_index.py   # rebuild only the recipe index, no re-ingest
python3 tools/clear_chroma.py   # wipe the database and index
```

Ingest runs in stages: extract (PDF to lines with layout, saved and reused until the PDF changes), structure (lines to recipe chunks), embed (only chunks whose text changed), index. Re-running it after a parsing change only embeds what changed, and replaces each book's old chunks.

Run every script from `app/`.

After cloning, run `git config core.hooksPath .githooks` once. Its pre-commit hook refuses a commit that includes anything `.gitignore` keeps out (a PDF, the database, website accounts, a key), even one added with `git add -f`. CI runs the same check.

### Models

One chat model, `CHAT_MODEL` in `common/config.py` (`qwen2.5:7b`), does every model job: answering questions, reading scaling requests, and routing chat messages. Set the `CHAT_MODEL` environment variable to try another. It's slow on a Raspberry Pi's CPU; most common requests are handled by plain rules and never reach it.

A model call that runs past `MODEL_TIMEOUT` seconds (300 by default) is given up on, and the message stays saved to try again.

Every chat reply saves how long each model call took, and `tools/diagnostics/model_timing.py` summarizes them per model and job, for comparing a larger model's accuracy against its wait.

### Dish types

Building the index (`ingest.py` or `tools/build_recipe_index.py`) also labels each recipe with its dish types ("cookie", "soup", "cheesecake"), chosen by a model, one recipe at a time, from `word_lists/universal/dish_types.json`. That model is `LABEL_MODEL` in `common/config.py` (`qwen2.5:14b`; `ollama pull qwen2.5:14b`), bigger than the chat's because it runs once per recipe rather than while you wait, and it got far more right on a hand-checked set (`testing/evals/dish_label_key.json`, scored with `tools/diagnostics/dish_labels.py --key`). Without it, the chat model labels them, with a warning. When the model gives no type, or Ollama isn't running, a title whose last word names a type ("...Snickerdoodles") gets that type. Some types bring another with them: chicken, turkey, beef, pork, lamb and seafood are meat too, a salsa is a dip, a sweet roll (cinnamon rolls, sticky buns) is bread, and sushi is rice and grains. The labels are kept in `dish_labels.json` in the data folder, so a rebuild only asks about recipes that changed. Editing one type's description asks again only the recipes that have that type or whose titles name it (minutes); editing its title words, keywords or the types it brings with it asks nothing again; changing the prompt or the model labels everything again (about 80 minutes for 2,700 recipes with `qwen2.5:14b` on an RTX 2070 Super). A type can be kept only when the title or chapter names it (`needs_name`: a doughnut always says so). A frosting, filling or dessert sauce type is dropped when the title's last word names a whole dish and the title doesn't name the part (`part` in `dish_types.json`): the model calls a tart with a caramel sauce a dessert sauce. Recipes found wrong in real use get their types set by hand in `word_lists/universal/dish_label_overrides.json`, which replaces what the model and the rules gave and survives every relabel. Types changed on the website (1.3.3) are saved in `dish_type_edits.json` in the data folder, win over that file, and are written into the recipe index at once. A type added on the website is used by the search but never shown to the model, which has no description of it. To keep the changes with the code, run `python3 tools/dish_edits.py` on the website's machine to list them, then `python3 tools/dish_edits.py move` to move them into `dish_label_overrides.json` (a test checks every entry there) and commit it; a change using a type added on the website waits until that type is in `dish_types.json` with a description. `tools/diagnostics/dish_labels.py --holdout` scores the labels against `testing/evals/dish_label_holdout.json`, 50 recipes picked at random and never tuned to (38 right, 10 with an extra wrong type, 2 wrong, 2026-11-25). If Ollama isn't running, the index is still built, with the labels kept from before. `tools/diagnostics/dish_labels.py` shows how they came out: how many recipes have each type, and the ones where the model and the title disagree.

### Evals

`tools/run_evals.py` runs a scored set of chat messages (`testing/evals/cases.json`) against your books, database and model, and checks what came of each one: the route, the recipe or list shown, the scale factor, the books an answer cites. It prints the score, how many messages the model routed rather than rules, and the model's time, and saves each run in `evals/` in the data folder, named by version and model, so runs can be compared. Set `CHAT_MODEL` to score another model, and `--repeat 3` to ask each case three times (model answers vary). Cases are added with each version; since 1.3.0 a case can also say how the website lays its reply out.

## Project layout

| Path | Purpose |
|---|---|
| `ingest.py`, `ingest_utils/` | PDF → lines with layout (saved) → recipe-aware chunks → Chroma |
| `actions/` | What `query.py`, `scale.py` and `match.py` do, and filtering a list by an ingredient, each returning its result as data plus the text the command line prints; the scripts are thin wrappers |
| `chat.py`, `chat/` | The chat: the terminal loop, routing each message to an action (rules first, then the model), what a chat remembers (the recipe it's on, the last numbered list, a question waiting for an answer), its reply wording, how the website lays a reply out, saving it to `chats/`, and replies flagged as wrong (`flags/`) |
| `serve.py`, `web/` | The website: sign-in, the chat pages, replies worked out in the background |
| `query.py`, `query_utils/` | Retrieval, split-recipe reassembly, title lookup over the recipe index |
| `scale.py`, `scale_utils/` | Ingredient parsing, scale factors, measurement display |
| `match.py`, `match_utils/` | Ingredient name normalization, the recipe index (built at ingest, with sub-recipe links and dish types), matching, whether a recipe uses an ingredient |
| `books/` | Per-book settings, the shared engine that applies them, and ingredient line styles |
| `common/` | Shared config, embeddings, CLI helpers |
| `word_lists/`, `ingredient_rules/` | Data files for detection and scaling rules |
| `tools/` | Maintenance scripts; `tools/diagnostics/` for seeing how ingest and the parsers read a book |
| `testing/` | Unit tests (`python3 -m unittest discover -s testing/unit -t .`), local tests that need the PDFs, database and model (`testing/local/`), and a local-only scratch folder (see `testing/README.md`) |

## Tests

The unit tests (`testing/unit/`) run in CI on every pull request and cover 86% of the code. The local tests (`testing/local/`) need the cookbook PDFs, the database built from them and the model, so they can't run in the cloud: the books are copyrighted and stay on your own machine. With them included, coverage is 91% (measured for 1.1.1).

## Adding a book

Most books need only settings. Run `tools/diagnostics/book_report.py "<title>" --anchor "<yield line regex>"` to see the type size of the lines just above each yield line ("Makes ...", "YIELD: ..."), then write a `books/` module giving `TITLE_MIN_SIZE`, `YIELD_RE` and `INGREDIENT_STYLE` (one of the styles in `books/line_styles.py`), plus any of the other settings listed in `books/__init__.py` that the book needs. `books/fearless_baker.py` is a complete example. The shared engine (`books/engine.py`) does the rest; a module defines a function of its own only for something truly specific to the book (BraveTart's ingredient list end, for one).

Where the PDF's text is wrong, a module can fix exact lines (`LINE_FIXES`: The Book On Pie's garbled "Make Ahead and Storage") and name the line where a recipe ends because a chapter does (`RECIPE_END_RE`: "OceanofPDF.com" in Momofuku Milk Bar, Ratio and Genius Desserts; what follows is stored as its own chunk). Both apply at ingest and whenever stored text is read, so a fix needs no re-ingest.

Register the module in `books/__init__.py`, then add its title to `INGEST_BOOKS` in `ingest.py` (and to `BOOK_FILES` in `common/config.py` if it isn't there). Re-run `book_report.py` to check its recipes, groups and rejected lines, and `tools/diagnostics/structure_baseline.py compare` to check that a change didn't break the books already working.

## Releasing

1. In a pull request, change the `Version` line at the top of this README (and anywhere else listed in `PLACES` in `tools/check_version.py`). CI fails if the places disagree.
2. Once it's merged, tag the merge on `main` and push the tag:
   ```
   git switch main && git pull
   git tag v1.0.1
   git push origin v1.0.1
   ```
3. The Release workflow checks that the tag is on `main` and matches the version written, then publishes a GitHub release listing the pull requests merged since the last one.

## Roadmap

- **1.4.0:** add your own recipes through a form on the website (title, yield, ingredients, steps); any account can add them, everyone shares them, they can be searched right away, and they rank first when they fit the question (the same boost later serves favorites). A weekly job rebuilds the index and backs up the added recipes
- **1.5.0:** calorie counts for every recipe, from USDA FoodData Central: the whole recipe (and per serving when the yield is known), plus each ingredient's calories per 100 g, saying which ingredients weren't counted. You can replace an ingredient's calories with the number from the brand you buy, and every recipe using it updates; any recipe can switch an ingredient between your number and USDA's
- **1.6.0:** a shopping list from the recipes you pick: their ingredients at the scale shown, combined across recipes, without pantry staples
- **1.7.0 (tentative):** use the technique and "why" chapters of the books about cooking (Salt Fat Acid Heat, Flour Water Salt Yeast, Ratio, The Food Lab), and answer general cooking questions ("what's the difference between baking soda and baking powder?")
- Move from the Raspberry Pi to a GPU machine
- tick ingredients and steps off on a shown recipe while cooking
- compare recipes, mark recipes as favorites so they are prioritized when retrieving recipes
- show the recipes that use a sub-recipe ("what uses mother dough?"), from the sub-recipe links made at ingest
- answer pan questions without a recipe ("a recipe for three 8-inch pans, how do I scale it for two 6-inch pans?"): give the factor from the pan areas
- **Ongoing:** the scored eval set (`tools/run_evals.py`, see [Evals](#evals)), started in 1.2.0 from the existing tests, with cases added for each version above where it applies

## Note

Cookbook PDFs are copyrighted and are not part of this repository. Use books you own.
