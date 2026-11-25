# better leetcode

A terminal IDE for LeetCode practice, with Claude Haiku 5.5 as a tutor.

```bash
cp .env.example .env       # then put your ANTHROPIC_API_KEY in .env (needed for the Haiku features)
uv run leetcode            # start screen: open by number/slug, today's daily, recent problems, browse
uv run leetcode daily      # today's daily problem
uv run leetcode 146        # by number
uv run leetcode two-sum    # by slug
```

Problems are saved in `./problems/<id>-<slug>/` (or `$LEETCODE_WORKSPACE`):
`solution.py` (your code, pasted into LeetCode as is), `testcases.txt`, cached `hints.md` / `explanation.md`.
You can also edit `solution.py` in another editor; the app reloads it.

## Browsing problems

The start screen lists every LeetCode problem. You can filter it by difficulty, by one or two
topics (a problem has to match both), and by title or number. Premium problems are hidden
unless you tick *Premium*. Press Enter on a row to open it, or press **r** / 🎲 Random to open a
random match you haven't started yet. ✓ marks problems you already have locally.

The full list is downloaded once and cached in `<workspace>/.question-index.json`, so filtering
works instantly and offline. It refreshes in the background when the cache is more than a day old.

## Keys (all also available as buttons)

| Key | Action |
| --- | --- |
| F2 / Shift+F2 | Hints: which principles you need (Shift = regenerate) |
| F3 / Shift+F3 | High-level explanation of those principles |
| F4 | Ask Haiku a question (it sees your current code) |
| F5 | Run all test cases |
| F6 | Start debugging / continue |
| F7 / F8 / F10 | Step into / over / out |
| F9 or click the gutter | Toggle breakpoint |
| F12 | Stop |
| Ctrl+B | Copy the solution to the clipboard |
| Ctrl+O | Back to the problem list |
| Ctrl+Q | Quit |

With no breakpoints, the debugger pauses at the first line of your code.

## Test cases

LeetCode's public API only exposes the **example** test cases; the hidden ones are
only run when you submit on leetcode.com. The examples (with expected outputs from
the statement) go into `testcases.txt`, and you can add your own in the *Testcases* tab:

```
[2,7,11,15]
9
=> [0,1]
```

One JSON line per parameter, optional `=> expected`, blank line between cases.
`ListNode` / `TreeNode` inputs, in-place (`void`) problems and design problems
(e.g. LRU Cache) are handled. If the statement says "any order", outputs are also
compared ignoring order.
