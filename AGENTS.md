# AGENTS.md

Guidance for AI coding agents working on this repository. For what the tool
does and how people use it, see [README.md](README.md).

## Project overview

Three standalone Python scripts that claim free items by driving a real
browser with Playwright (sync API). Both attach over the Chrome DevTools
Protocol (`--cdp`) to an Edge or Chrome window the user is already signed in
to.

```
claim_epic_free_games.py   Epic Games Store
claim_gog_free_games.py    GOG.com
claim_steam_free_games.py  Steam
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

### GOG (`claim_gog_free_games.py`)

| Function | Role |
| --- | --- |
| `get_free_catalog()` | Public `catalog.gog.com/v1/catalog` with `price=between:0,0`, paged by 48. |
| `owned_ids()` | `https://www.gog.com/user/data/games` fetched inside the signed-in page. Always add a cache-buster (`?_=Date.now()`); GOG serves stale lists otherwise. |
| `add_to_cart()` | Product page: clicks `[selenium-id=AddToCartButton]` only if its text is exactly "Add to cart". In the cart = the product's own `[selenium-id=CheckoutButton]` ("Check out now"). Don't search for "in cart" text: the cart drop-down lists other games that way. |
| `read_checkout()` / `checkout_free()` | `/en/checkout`: parses "Order total" and clicks "Get for free" only when the total has no non-zero digit. Success URL ends in `/checkout/<id>/complete`. |
| `remove_blocked()` | Items needing a paid base game ("required to own X on GOG.com to be able to purchase and play Y") keep "Get for free" disabled even at a 0 total. Removes each named item from the cart. Cart rows have no stable ids: find the innermost visible container with the exact title and exactly one "Remove". The header cart drop-down has hidden "Remove" buttons too; ignore them. |
| `fill_cart()` | Thread-per-tab cart filling, same pattern as Epic's `run_parallel()`. |
| `handle_age_gate()` | GOG's `.age-gate` overlay covers mature titles and swallows clicks. Its Continue confirms the user is 18+: click it only with `--confirm-age`, otherwise wait for the user. |
| `load_needs_base()` / `save_needs_base()` | `.gog_needs_base_game.json` (git-ignored): items removed at checkout because they need a base game, skipped on later runs unless `--retry-blocked`. |

GOG's owned list can lag a completed order by 20–60 s; verification polls for
up to 2 minutes before reporting anything as missing.

### Steam (`claim_steam_free_games.py`)

| Function | Notes |
| --- | --- |
| `get_giveaways()` | Public `store.steampowered.com/search/results/` with `maxprice=free&specials=1&infinite=1`, 100 per page. Row attributes carry `data-ds-appid` / `data-ds-packageid`. |
| `owned()` | `/dynamicstore/userdata/` fetched inside the signed-in page (cache-buster added): `rgOwnedApps`, `rgOwnedPackages`. |
| `base_game()` | DLC pages have a `.game_area_dlc_bubble` linking the base game. If it isn't owned, Steam refuses the licence, so skip before clicking. |
| `claim()` | Clicks the link whose whole text is `Add to Account` only inside a `.game_area_purchase_game` box with `-100%`, a 0 final price or "free to keep" (`_FREE_BOX_JS`). It posts to `/freelicense/addfreelicense/`; the result page says "Oops, sorry! … problem adding this product" on failure. |
| `add_to_library()` / `run_f2p()` | `--f2p`. Signed-in users see an "Add to Library" span in the purchase box of free games; the `AddFreeLicense(subid, name)` action is on a parent element's `onclick` (sometimes an `href`), not always an `<a>`. Success dialog: "has been added to your account". Free games list cached in `.steam_free_games_list.json` (24 h); no-button games in `.steam_no_free_license.json`. |

"Play Game" / "Download" are `steam://` links that open the Steam client;
never use them. Steam's "price 0" search also returns paid games such as
Battlefield 6 whose box says "Add to Cart", so never click by search price
alone. Steam rate-limits free licences but doesn't publish the limit
(community reports say about 30 per hour). By the user's choice `--f2p` adds
as fast as Steam accepts; two refusals in a row count as the limit: wait
`--limit-wait` minutes, retry those games and continue. A single refusal
followed by a success gets one retry at the end, then is skipped.

## Safety rules (must keep)

These protect the user's account and money. Don't weaken them.

- **Only click buttons whose entire text is exactly `Get` or `Claim`.** Store
  pages also carry paid buttons ("Add to Cart", "Buy Now"). Never use
  substring or fuzzy matches for purchase buttons. On Steam the only button
  clicked is an exact `Add to Account` inside a 100%-off / 0-price box.
- **GOG: only place orders whose total is 0.** Check the total at checkout
  every time, stop if the cart holds anything paid, and never click "Buy
  now", "Add series to cart", donation amounts, or "Gift this order".
- **Age checks belong to the user.** Don't click an 18+ confirmation or fill
  in a birth date unless the user opted in (`--confirm-age` on GOG).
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

- Always run `python3 -m py_compile` on the script you edited.
- Steam: `python3 claim_steam_free_games.py --check` is read-only.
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
