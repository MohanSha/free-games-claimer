# Epic Free Games Claimer

A Python script that claims free games on the Epic Games Store for you. It
drives your own browser with [Playwright](https://playwright.dev/python/):

- **Weekly giveaway mode** (default): reads Epic's public giveaway feed and
  claims the games that are free right now.
- **Browse mode** (`--browse`): goes through the store's whole
  [Free list](https://store.epicgames.com/browse?sortBy=releaseDate&sortDir=DESC&priceTier=tierFree&count=40),
  page by page, and claims every item that isn't in your library yet. By
  default it uses 5 browser tabs at once.

Items you already own are skipped, so you can run it again at any time to pick
up new free games.

## Requirements

- Python 3.9 or newer (`python3` on macOS)
- Microsoft Edge or Google Chrome
- An Epic Games account

```bash
pip3 install -r requirements.txt
```

## Usage

### 1. Start your browser with debugging on

The script attaches to a browser you're signed in to. Start a separate copy of
Edge with its own profile folder, so it doesn't clash with your normal Edge:

```bash
open -na "Microsoft Edge" --args --remote-debugging-port=9222 --user-data-dir=$HOME/edge-debug
```

For Chrome, use `open -na "Google Chrome"` with the same arguments.

The first time, sign in to [epicgames.com](https://store.epicgames.com/) in that
window. The login is saved in the profile folder, so you only do this once.

**Keep that window open while the script runs.** On macOS the browser keeps
running after its last window is closed, and then it refuses connections.

### 2. Run the script

```bash
# This week's giveaway
python3 claim_epic_free_games.py --cdp

# Everything in the Free list, 5 tabs at once
python3 claim_epic_free_games.py --cdp --browse

# Try it on the first page only
python3 claim_epic_free_games.py --cdp --browse --max-pages 1
```

At the end the script prints a summary, for example
`Done: claimed: 35, already owned: 34, skipped/failed: 10`.

## Options

| Option | Default | What it does |
| --- | --- | --- |
| `--cdp [URL]` | `http://localhost:9222` | Attach to your running browser |
| `--browse` | off | Claim the whole Free list instead of the weekly giveaway |
| `--types` | `all` | With `--browse`: which card types to claim, comma-separated (`Base Game`, `Add-On`, `Demo`, `Bundle`, ...) or `all` |
| `--max-pages N` | `0` (all) | With `--browse`: stop after N pages of 40 items |
| `--workers N` | `5` | With `--cdp`: how many tabs claim at the same time |
| `--delay S` | `5` | Seconds each tab waits after a successful claim |
| `--login` | | Option B: open a separate browser profile once to sign in |
| `--headless` | | Option B: run without a visible window (fails if Epic shows a captcha) |

## How a claim works

For each item the script opens the store page in its own tab and then:

1. **Age check** (mature games): waits up to 3 minutes for you to pick your
   birth date in the browser. The script never fills in your birth date.
2. Clicks the button whose whole text is **Get**. It matches the text exactly,
   so paid buttons like "Add to Cart" or "Buy Now" are never clicked.
3. **"Device not supported"** (Windows-only games on a Mac): clicks Continue.
   The game is still added to your library.
4. Free-to-play games and demos go straight to your library ("In Library").
   Giveaways open a checkout, where the script clicks **Place Order** (and
   **I Agree** if a notice appears).

## Results you may see

| Result | Meaning |
| --- | --- |
| `claimed` | Added to your library |
| `already owned` | Already in your library, skipped |
| `no Get button (...)` | Not free right now, coming soon, or an add-on that needs a base game you don't own |
| `nothing happened after Get` | Paid item in the free list, a captcha, or a sign-in problem. Check the browser |
| `not confirmed (captcha or error...)` | Place Order was clicked but no confirmation appeared, often a captcha |

## Good to know

- **Captchas and rate limits.** After many claims in a row Epic may show
  captchas or slow you down. If many items end with "nothing happened after
  Get", stop with Ctrl+C and run again later, or with fewer tabs
  (`--workers 2`, or `--workers 1` for one at a time). The script doesn't
  solve captchas; solve them yourself in the browser window.
- **Some free items are trials or offers.** For example, the "Discord Nitro"
  item is usually a trial code that may need a payment method when you redeem
  it. Claiming it on Epic costs nothing; read the terms before redeeming.
- **The full Free list is large** (about 1,500 items, 40 pages), so a full run
  can take an hour or two. Keep your Mac awake.
- **Epic's store pages change.** If the script suddenly finds no buttons, Epic
  has probably changed its page layout and the button lookup needs updating.
- **Your password is never stored.** The login session lives in the browser
  profile folder (`~/edge-debug`, or `./epic_profile` for Option B), which is
  excluded from git.

## Option B: separate browser profile

Instead of attaching to Edge, the script can run its own Chromium with a
profile folder `./epic_profile`:

```bash
python3 -m playwright install chromium
python3 claim_epic_free_games.py --login    # sign in once, then press Enter
python3 claim_epic_free_games.py            # later runs
```

Browse mode works here too, but without parallel tabs (`--workers` only
applies with `--cdp`).
