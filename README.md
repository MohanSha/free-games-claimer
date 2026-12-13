# Free Games Claimer

Python scripts that claim free games on the Epic Games Store,
[GOG.com](#gogcom) and [Steam](#steam) for you. They drive your own browser with
[Playwright](https://playwright.dev/python/).

`claim_epic_free_games.py` has two modes:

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

## GOG.com

`claim_gog_free_games.py` claims every free title on
[GOG](https://www.gog.com/en/games?order=asc:price) that isn't in your library
yet (about 440 free games and packs, mostly demos and prologues).

It uses the same debug Edge window. Sign in to gog.com in that window first,
then:

```bash
# See which free titles you don't own yet (changes nothing)
python3 claim_gog_free_games.py --check

# Try it on 3 games
python3 claim_gog_free_games.py --limit 3

# Claim all of them
python3 claim_gog_free_games.py
```

How it works:

1. Reads all titles priced at 0 from GOG's public catalog, and your owned
   games from your GOG account, and skips what you own.
2. Adds the rest to your cart in batches of 25, using 4 tabs at once. It
   clicks only each game's own **Add to cart** button, never "Buy now" or
   "Add series to cart".
3. Opens checkout, checks that the **order total is 0**, and clicks
   **Get for free**. If the total isn't 0 it stops without ordering. It
   never touches the donation or gift options.
   Some free items are mods or toolkits that need a paid base game (for
   example Baldur's Gate 3 Toolkit needs Baldur's Gate 3). GOG won't check
   them out without the base game, so the script removes them from the cart
   and reports which game each one needs. It remembers them in
   `.gog_needs_base_game.json` (not committed) and skips them on later
   runs; use `--retry-blocked` after buying a base game.

Mature titles show GOG's **18+ notice**. Its Continue button confirms that
you are 18 or older, so by default the script waits up to 3 minutes for you
to click it in that tab. If you're 18+ and want the script to click it for
you, add `--confirm-age`. Some of GOG's free 18+ titles are adult-content
demos.
4. Checks your library again and lists anything still missing. GOG's
   owned-games list can take up to a minute to update after an order.

If your cart already holds something that costs money, the script stops
before adding anything. Empty the cart first.

| Option | Default | What it does |
| --- | --- | --- |
| `--check` | | Only list free titles you don't own |
| `--confirm-age` | off | You're 18+: click Continue on GOG's 18+ notice for you |
| `--retry-blocked` | off | Retry items remembered as needing a base game |
| `--limit N` | `0` (all) | Claim at most N titles |
| `--batch N` | `25` | Titles per checkout |
| `--workers N` | `4` | Tabs adding to the cart at the same time |
| `--types` | `game,pack` | GOG product types; add `dlc` for free DLC |
| `--country` | `NO` | Store country for the catalog |
| `--cdp URL` | `http://localhost:9222` | Debug browser address |

## Steam

`claim_steam_free_games.py` claims every **free-to-keep** game and DLC on
Steam that isn't in your account yet. These are the 100%-off deals whose store
page has an **Add to Account** button.

With `--f2p` it instead adds Steam's **free-to-play / free games** (about
16,000) to your library, using the store's own **Add to Library** button. It adds
games as fast as Steam accepts them (about one every 3 seconds). When Steam
refuses two in a row (its rate limit, which Valve doesn't publish), it waits an
hour, retries those games and carries on. Use `--per-hour N` to pace it
instead. Stop it any time; a re-run skips what you own.

Sign in to [store.steampowered.com](https://store.steampowered.com/) in the
same debug Edge window, then run:

```bash
# See which free-to-keep items you don't own yet (changes nothing)
python3 claim_steam_free_games.py --check

# Claim them
python3 claim_steam_free_games.py

# Add every free-to-play game to your library (runs for days; keeps the Mac awake)
caffeinate -i python3 claim_steam_free_games.py --f2p
```

The free games list is downloaded once and saved in
`.steam_free_games_list.json`; it's downloaded again when it's over a day old
or with `--refresh-list`. Games whose page has no Add to Library button are
remembered in `.steam_no_free_license.json` and skipped next time.

How it works:

1. Reads Steam's search for items priced 0 that are on special, and your
   owned apps from your Steam account, and skips what you own.
2. Opens each store page and clicks **Add to Account** only inside a purchase
   box that shows 100% off or a 0 price. It never clicks Add to Cart or Buy.
3. Skips DLC whose base game you don't own; Steam refuses those ("There was a
   problem adding this product"). They're listed as *not claimable*.
4. Checks your owned list again and lists anything still missing.

If a game has Steam's age check, pick your birth date in the browser; the
script waits up to 3 minutes for you. Steam also limits how many free
licences an account can add per hour; if it says so, the script stops and you
can run it again later.

| Option | Default | What it does |
| --- | --- | --- |
| `--check` | | Only list free-to-keep items you don't own |
| `--delay` | `3` | Seconds between claims |
| `--f2p` | off | Add free-to-play games instead of free-to-keep deals |
| `--per-hour N` | `0` (no pacing) | `--f2p`: pace to N games an hour |
| `--limit N` | `0` (all) | `--f2p`: add at most N games |
| `--limit-wait N` | `60` | `--f2p`: minutes to wait when Steam refuses |
| `--refresh-list` | off | `--f2p`: download the free games list again |
| `--retry-skipped` | off | `--f2p`: retry games remembered as having no button |
| `--country` | `NO` | Store country for the search |
| `--cdp URL` | `http://localhost:9222` | Debug browser address |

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
