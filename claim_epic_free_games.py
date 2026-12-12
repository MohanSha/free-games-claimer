#!/usr/bin/env python3
"""
Claim free games on the Epic Games Store: this week's giveaway, or (with
--browse) everything in the store's Free list. See README.md for details.

Setup:
    pip3 install -r requirements.txt

Option A: attach to Edge or Chrome you're logged in to (recommended)
    1. Start the browser with debugging on and its own profile folder:
         macOS Edge:   open -na "Microsoft Edge" --args --remote-debugging-port=9222 --user-data-dir=$HOME/edge-debug
         macOS Chrome: open -na "Google Chrome" --args --remote-debugging-port=9222 --user-data-dir=$HOME/chrome-debug
    2. Sign in to epicgames.com in that window and keep the window open.
    3. python3 claim_epic_free_games.py --cdp            (weekly giveaway)
       python3 claim_epic_free_games.py --cdp --browse   (whole Free list, 5 tabs at once)

Option B: separate browser profile (needs: playwright install chromium)
First run:
    python claim_epic_free_games.py --login
    (a browser opens, log in to Epic manually, then press Enter in the terminal)

Later runs:
    python claim_epic_free_games.py
    python claim_epic_free_games.py --headless   (only works if Epic does not show a captcha)

Your password is never stored by this script. The login session is kept in a
local browser profile folder (./epic_profile).
"""

import argparse
import queue
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

PROFILE_DIR = Path(__file__).parent / "epic_profile"
LOCALE = "en-US"
COUNTRY = "NO"
API_URL = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    f"?locale={LOCALE}&country={COUNTRY}&allowCountries={COUNTRY}"
)


def _parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def get_free_games():
    """Return a list of (title, url) for games that are free right now."""
    data = requests.get(API_URL, timeout=30).json()
    elements = data["data"]["Catalog"]["searchStore"]["elements"]
    games = []
    now = datetime.now(timezone.utc)
    for el in elements:
        # Free = a promotion running right now and a current price of 0.
        # Don't require originalPrice > 0: some giveaways (e.g. holiday
        # mystery games) are listed with an original price of 0 too.
        promos = el.get("promotions") or {}
        offers = [o for g in (promos.get("promotionalOffers") or [])
                  for o in (g.get("promotionalOffers") or [])]
        if not any(_parse(o["startDate"]) <= now < _parse(o["endDate"]) for o in offers):
            continue
        price = (el.get("price") or {}).get("totalPrice") or {}
        if price.get("discountPrice") != 0:
            continue

        slug = None
        for m in (el.get("offerMappings") or []) + (el.get("catalogNs") or {}).get("mappings", []):
            if m and m.get("pageSlug"):
                slug = m["pageSlug"]
                break
        slug = slug or el.get("productSlug") or el.get("urlSlug")
        if not slug or slug == "[]":
            continue
        slug = slug.split("/home")[0]
        kind = "bundles" if el.get("offerType") == "BUNDLE" else "p"
        games.append((el["title"], f"https://store.epicgames.com/{LOCALE}/{kind}/{slug}"))
    return games


def click_if_visible(locator, timeout=3000):
    """Click the element if it shows up and can be clicked. Never blocks long."""
    try:
        locator.first.wait_for(state="visible", timeout=timeout)
        if not locator.first.is_enabled():
            return False
        locator.first.click(timeout=5000)
        return True
    except PWTimeout:
        return False


def handle_age_gate(page, wait_seconds=180):
    """Epic's age check for mature games: its Continue button stays disabled
    until a birth date is picked. The script doesn't fill in your birth date;
    it waits for you to pick it in the browser, then clicks Continue."""
    btn = page.get_by_role("button", name="Continue").first
    try:
        btn.wait_for(state="visible", timeout=2000)
    except PWTimeout:
        return  # no age check on this page
    if not btn.is_enabled():
        print("  Age check shown: pick your birth date in the browser "
              f"(waiting up to {wait_seconds}s)...", flush=True)
        for _ in range(wait_seconds):
            page.wait_for_timeout(1000)
            if btn.count() == 0 or not btn.is_visible():
                return  # you clicked Continue yourself
            if btn.is_enabled():
                break
        else:
            raise RuntimeError("age check not completed in time")
    try:
        btn.click(timeout=5000)
    except PWTimeout:
        pass
    page.wait_for_timeout(2500)


def find_in_frames(page, pattern, seconds):
    """Return the first visible, enabled button whose text matches `pattern`
    in the page or any of its iframes, waiting up to `seconds`."""
    rx = re.compile(pattern, re.I)
    for _ in range(max(1, int(seconds * 2))):
        for fr in page.frames:
            try:
                btn = fr.get_by_role("button", name=rx).first
                if btn.count() > 0 and btn.is_visible() and btn.is_enabled():
                    return btn
            except Exception:
                pass  # frame went away while we looked
        page.wait_for_timeout(500)
    return None


def dismiss_device_warning(page, seconds=3):
    """Click Continue on the "Device not supported" dialog, if it shows up."""
    for _ in range(int(seconds * 2)):
        warning = page.get_by_text("Device not supported", exact=False)
        if warning.count() > 0 and warning.first.is_visible():
            # Prefer the Continue button inside the same dialog.
            dialog = page.locator("[role=dialog], [role=alertdialog]").filter(
                has_text="Device not supported")
            scope = dialog.first if dialog.count() > 0 else page
            btn = scope.get_by_role("button", name=re.compile(r"^\s*Continue\s*$", re.I))
            if btn.count() > 0:
                btn.first.click(timeout=5000)
                page.wait_for_timeout(1500)
                return True
        page.wait_for_timeout(500)
    return False


def claim(page, title, url):
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)

    # Age / mature content gate
    handle_age_gate(page)

    # The main button is a plain <button> whose whole text is "Get" (free)
    # or "In Library" (owned). Match the text exactly so paid buttons such
    # as "Add to Cart" or "Buy Now" are never clicked.
    owned_btn = page.get_by_role("button", name=re.compile(r"^\s*(In Library|Owned)\s*$", re.I))
    get_btn = page.get_by_role("button", name=re.compile(r"^\s*(Get|Claim)\s*$", re.I))
    for _ in range(20):
        if owned_btn.count() > 0 or page.get_by_text("In Library", exact=True).count() > 0:
            return "already owned"
        if get_btn.count() > 0 and get_btn.first.is_visible():
            break
        page.wait_for_timeout(500)
    else:
        return "no Get button (not free, coming soon, or needs the base game)"

    get_btn.first.click()

    # What comes after Get differs per game, so watch for all of these:
    #  - "Device not supported" (Windows-only game on a Mac): click Continue
    #  - the button turns into "In Library": free-to-play games are added
    #    straight away, with no checkout
    #  - a checkout with "Place Order" (giveaways and some other games)
    place = None
    for _ in range(60):  # up to about a minute
        if dismiss_device_warning(page, seconds=0.5):
            print("  'Device not supported' warning: clicked Continue", flush=True)
            continue
        if owned_btn.count() > 0:
            return "claimed"
        place = find_in_frames(page, r"^\s*Place Order\s*$", 0.5)
        if place is not None:
            break
    if place is None:
        return "nothing happened after Get (signed out? check the browser)"

    # Some regions show a EULA / refund notice first
    agree = find_in_frames(page, r"^\s*I Agree\s*$", 1.5)
    if agree is not None:
        agree.click(timeout=5000)
        page.wait_for_timeout(1000)
    place.click(timeout=10000)

    # A captcha may appear here. In headed mode, solve it by hand.
    try:
        page.get_by_text("Thanks for your order", exact=False).first.wait_for(timeout=60000)
        return "claimed"
    except PWTimeout:
        if page.get_by_text("In Library", exact=True).count() > 0:
            return "claimed"
        return "not confirmed (captcha or error, check the browser)"


BROWSE_URL = (
    "https://store.epicgames.com/en-US/browse"
    "?sortBy=releaseDate&sortDir=DESC&priceTier=tierFree&count=40"
)

# Reads the result cards on one browse page: link, title and type
# ("Base Game", "Add-On", "Demo", ...), plus the card's full text.
_CARDS_JS = """
() => [...document.querySelectorAll('main li')]
  .map(li => {
    const a = li.querySelector('a[href^="/p/"], a[href^="/bundles/"], a[href*="/en-US/p/"]');
    if (!a) return null;
    const lines = li.innerText.split('\\n').map(s => s.trim()).filter(Boolean);
    return {href: a.getAttribute('href'), title: lines[0] || '', type: lines[1] || '',
            text: lines.join(' | ')};
  })
  .filter(Boolean)
"""


def collect_browse(page, types, max_pages):
    """Walk the store's Free list 40 at a time and return (title, url) pairs."""
    wanted = None if types.strip().lower() == "all" else {
        t.strip().lower() for t in types.split(",") if t.strip()}
    games, seen, start, pages = [], set(), 0, 0
    while True:
        print(f"Reading free list, page {pages + 1} ...", flush=True)
        page.goto(f"{BROWSE_URL}&start={start}", wait_until="domcontentloaded")
        # Wait until the cards have rendered and can be read (the first link
        # can be a hidden image, so don't wait for a link to be "visible").
        cards = []
        for _ in range(30):
            page.wait_for_timeout(1000)
            cards = page.evaluate(_CARDS_JS)
            if cards and all(c["title"] for c in cards):
                page.wait_for_timeout(1000)
                cards = page.evaluate(_CARDS_JS)
                break
        if not cards:
            break  # past the last page (or the page didn't load)
        new = 0
        for c in cards:
            href = c["href"].split("?")[0]
            if href in seen:
                continue
            seen.add(href)
            new += 1
            if wanted is not None and c["type"].lower() not in wanted:
                continue
            low = c["text"].lower()
            if "owned" in low or "in library" in low:
                continue  # the card already says you have it
            if not href.startswith("http"):
                href = "https://store.epicgames.com" + (
                    href if href.startswith(f"/{LOCALE}/") else f"/{LOCALE}{href}")
            games.append((c["title"], href))
        print(f"  {len(cards)} cards, {len(games)} to claim so far", flush=True)
        pages += 1
        # Some pages show 39 cards (one card has no game link), so a short
        # page doesn't mean the end. Stop when a page brings nothing new.
        if new == 0 or (max_pages and pages >= max_pages):
            break
        start += 40
    return games


def run_parallel(cdp_url, games, workers, delay, counts):
    """Claim `games` using `workers` tabs at once. Playwright's sync API is
    not thread-safe, so every thread starts its own Playwright and its own
    connection to the browser; they share only a queue of games."""
    todo = queue.Queue()
    for n, g in enumerate(games, 1):
        todo.put((n, g))
    lock = threading.Lock()
    total = len(games)

    def log(msg):
        with lock:
            print(msg, flush=True)

    def worker(wid):
        try:
            with sync_playwright() as p:
                browser = p.chromium.connect_over_cdp(cdp_url)
                page = browser.contexts[0].new_page()
                page.set_default_timeout(30000)
                while True:
                    try:
                        n, (title, url) = todo.get_nowait()
                    except queue.Empty:
                        break
                    log(f"[tab {wid}] [{n}/{total}] Claiming: {title} ...")
                    try:
                        result = claim(page, title, url)
                    except Exception as e:  # keep going on failures
                        result = f"error: {str(e).splitlines()[0]}"
                        if "has been closed" in result:
                            # This tab was closed; open a fresh one.
                            try:
                                page = browser.contexts[0].new_page()
                                page.set_default_timeout(30000)
                            except Exception:
                                log(f"[tab {wid}] browser gone, stopping this tab")
                                break
                    log(f"[tab {wid}] [{title}] {result}")
                    key = result if result in ("claimed", "already owned") else "skipped/failed"
                    with lock:
                        counts[key] = counts.get(key, 0) + 1
                    if result == "claimed":
                        page.wait_for_timeout(int(delay * 1000))
                try:
                    page.close()
                except Exception:
                    pass
        except Exception as e:
            log(f"[tab {wid}] stopped: {str(e).splitlines()[0]}")

    threads = [threading.Thread(target=worker, args=(i + 1,), daemon=True)
               for i in range(workers)]
    for i, t in enumerate(threads):
        t.start()
        time.sleep(1)  # stagger the tabs a little
    for t in threads:
        while t.is_alive():
            t.join(0.5)  # short joins keep Ctrl+C working


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--login", action="store_true", help="open browser to log in once")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--cdp", nargs="?", const="http://localhost:9222",
                    help="attach to your running Chrome (default http://localhost:9222)")
    ap.add_argument("--browse", action="store_true",
                    help="claim everything in the store's Free list, page by page, "
                         "instead of only this week's giveaway")
    ap.add_argument("--types", default="all",
                    help="--browse: comma-separated card types to claim "
                         "(Base Game, Add-On, Demo, Bundle...) or 'all'. Default: all")
    ap.add_argument("--max-pages", type=int, default=0,
                    help="--browse: stop after this many pages of 40 (0 = all pages)")
    ap.add_argument("--delay", type=float, default=5,
                    help="seconds to wait between claims, per tab (default 5)")
    ap.add_argument("--workers", type=int, default=5,
                    help="with --cdp: how many tabs claim at the same time (default 5)")
    args = ap.parse_args()

    games = []
    if not args.login and not args.browse:
        print("Fetching free games list from Epic...", flush=True)
        games = get_free_games()
        if not games:
            print("No free games found right now.")
            return
        print(f"Found {len(games)} free game(s):", flush=True)
        for title, url in games:
            print(f"  - {title}  {url}", flush=True)

    with sync_playwright() as p:
        if args.cdp:
            print(f"Connecting to browser at {args.cdp} ...", flush=True)
            # On macOS the browser keeps running after its last window is
            # closed, and then refuses connections ("Browser context
            # management is not supported"). Catch that case with a clear message.
            try:
                open_targets = requests.get(f"{args.cdp}/json/list", timeout=5).json()
            except requests.ConnectionError:
                print("No debug browser is running on that port. Start Edge with:\n"
                      '  open -na "Microsoft Edge" --args --remote-debugging-port=9222 '
                      "--user-data-dir=$HOME/edge-debug\n"
                      "then log in to Epic in it (if needed) and run this again.")
                return 1
            except Exception:
                open_targets = None
            if open_targets == []:
                print("The debug browser is running but has no windows open. "
                      "Open a window in it (Cmd+N), then run this again.")
                return 1
            browser = p.chromium.connect_over_cdp(args.cdp)
            ctx = browser.contexts[0]
            print(f"Connected. Open tabs: {len(ctx.pages)}", flush=True)
            page = ctx.new_page()
            page.set_default_timeout(30000)
        else:
            ctx = p.chromium.launch_persistent_context(
                str(PROFILE_DIR),
                headless=args.headless and not args.login,
                viewport={"width": 1280, "height": 900},
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

        if args.login:
            page.goto("https://www.epicgames.com/id/login")
            input("Log in to Epic in the browser window, then press Enter here... ")
            ctx.close()
            print("Session saved. Run the script again without --login.")
            return

        if args.browse:
            games = collect_browse(page, args.types, args.max_pages)
            print(f"Found {len(games)} item(s) to check.", flush=True)

        counts = {}
        workers = max(1, args.workers) if args.cdp else 1
        workers = min(workers, len(games)) or 1
        if workers > 1:
            # Parallel: each worker thread opens its own connection and tab.
            print(f"Claiming with {workers} tabs in parallel ...", flush=True)
            run_parallel(args.cdp, games, workers, args.delay, counts)
        else:
            for i, (title, url) in enumerate(games, 1):
                print(f"[{i}/{len(games)}] Claiming: {title} ...", flush=True)
                try:
                    result = claim(page, title, url)
                except Exception as e:  # keep going on failures
                    result = f"error: {e}"
                print(f"[{title}] {result}", flush=True)
                key = result if result in ("claimed", "already owned") else "skipped/failed"
                counts[key] = counts.get(key, 0) + 1
                if result == "claimed" and i < len(games):
                    page.wait_for_timeout(int(args.delay * 1000))
        if games:
            print("Done: " + ", ".join(f"{k}: {v}" for k, v in counts.items()), flush=True)

        if args.cdp:
            page.close()  # leave your Chrome open
        else:
            ctx.close()


if __name__ == "__main__":
    sys.exit(main())
