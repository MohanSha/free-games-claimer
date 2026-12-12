# AGENTS.md

Guidance for AI coding agents working on this repository. For what the tool
does and how people use it, see [README.md](README.md).

## Project overview

A single-file Python script, `claim_epic_free_games.py`, that claims free
items on the Epic Games Store by driving a real browser with Playwright (sync
API). It normally attaches over the Chrome DevTools Protocol (`--cdp`) to an
Edge or Chrome window the user is already signed in to.

```
claim_epic_free_games.py   the whole tool
README.md                  user documentation
requirements.txt           playwright, requests
AGENTS.md                  this file
```

## Setup

```bash
pip3 install -r requirements.txt
```

On macOS use `python3`; plain `python` may not exist or may be the wrong
architecture. Python 3.9 is the oldest version in use, so don't use syntax
newer than 3.9 (no `match`, no `X | Y` type unions at runtime).

## Code map

| Function | Role |
| --- | --- |
| `get_free_games()` | Weekly giveaway list from Epic's public `freeGamesPromotions` feed. Free = a promotion running now and `discountPrice == 0`. Don't require `originalPrice > 0`: some giveaways list 0 for both. |
| `collect_browse()` | Walks the store's Free list (`BROWSE_URL`, 40 per page, `&start=N`) and reads cards with `_CARDS_JS`. Stops only when a page brings no new items; pages with 37–39 cards are normal. |
| `claim()` | One item: open page, age check, find **Get**, then wait for "Device not supported" / "In Library" / "Place Order". Returns a short result string. |
| `handle_age_gate()` | Waits for the user to pick a birth date; never fills one in. |
| `dismiss_device_warning()` | Clicks Continue inside the "Device not supported" dialog only. |
| `find_in_frames()` | Finds a visible, enabled button by exact text in the page and all iframes (checkout lives in an iframe). |
| `run_parallel()` | `--workers` threads; each starts its **own** `sync_playwright()` and CDP connection (the sync API isn't thread-safe), sharing a `queue.Queue` of items. |
| `main()` | CLI options, CDP pre-checks (`/json/list`: no browser, or browser with no windows), dispatch. |

`claim()` returns one of: `claimed`, `already owned`, or a reason string. The
summary in `main()` counts anything else as `skipped/failed`, so keep those
two exact strings if you change messages.

## Safety rules (must keep)

These protect the user's account and money. Don't weaken them.

- **Only click buttons whose entire text is exactly `Get` or `Claim`.** Store
  pages also carry paid buttons ("Add to Cart", "Buy Now"). Never use
  substring or fuzzy matches for purchase buttons.
- **Never enter credentials, payment details, or a birth date.** Sign-in,
  age checks and captchas are left to the person at the browser.
- **Never try to solve or bypass captchas or bot detection.** Wait, report,
  and move on.
- **Never store or log passwords, cookies or tokens.** Browser profiles
  (`epic_profile/`, `~/edge-debug`) stay out of git.
- **Don't close the user's browser or its existing tabs.** Close only pages
  the script opened.

## Testing changes

There is no automated test suite; Epic's pages can only be checked live.

- Always run `python3 -m py_compile claim_epic_free_games.py` after editing.
- Prefer read-only checks first: connect over CDP, open a store page, and
  inspect buttons, dialogs and frames without clicking. Epic's markup has no
  stable `data-testid`s; match on roles and exact visible text.
- Clicking **Get** on a free item really claims it. Only do a live claim when
  the user has asked for one, and test with `--browse --max-pages 1` first.
- The user's debug browser must have at least one window open; on macOS it
  keeps running with zero windows and then refuses CDP connections.

## Conventions

- Keep it a single dependency-light script (Playwright + requests).
- Print progress with `flush=True`; in parallel mode go through `log()` so
  lines from different tabs don't interleave.
- Keep README.md's options table and result table in sync with the code.
- Commit messages: imperative subject, short body. Don't add AI co-author or
  attribution trailers.
