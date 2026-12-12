#!/usr/bin/env python3
"""
Claim every free game on GOG.com that isn't in your library yet.

How it works:
  1. Reads all titles priced at 0 from GOG's public catalog
     (the same list as https://www.gog.com/en/games?order=asc:price, free part).
  2. Asks GOG which games you own (needs you signed in) and skips those.
  3. Adds the rest to your cart in batches, using several tabs at once.
  4. For each batch opens checkout, checks that the order total is 0, and
     clicks "Get for free". It never places an order with a non-zero total.
  5. Checks your owned-games list again and reports anything still missing.

Setup:
    pip3 install -r requirements.txt
    Start Edge with debugging on (same window as the Epic script):
      open -na "Microsoft Edge" --args --remote-debugging-port=9222 --user-data-dir=$HOME/edge-debug
    Sign in to gog.com in that window and keep the window open.

Run:
    python3 claim_gog_free_games.py              # claim everything free
    python3 claim_gog_free_games.py --limit 3    # try it on 3 games first
    python3 claim_gog_free_games.py --check      # only report what's missing
"""

import argparse
import json
import queue
import re
import sys
import threading
import time
from pathlib import Path

import requests
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

CATALOG_URL = "https://catalog.gog.com/v1/catalog"
CHECKOUT_URL = "https://www.gog.com/en/checkout"
# Free items GOG won't hand out without a paid base game you don't own.
# Remembered between runs so they aren't added and removed every time.
NEEDS_BASE_FILE = Path(__file__).parent / ".gog_needs_base_game.json"


def load_needs_base():
    try:
        return {int(k): v for k, v in json.loads(NEEDS_BASE_FILE.read_text()).items()}
    except (OSError, ValueError):
        return {}


def save_needs_base(data):
    NEEDS_BASE_FILE.write_text(json.dumps({str(k): v for k, v in sorted(data.items())}, indent=1))


def get_free_catalog(country, product_types):
    """All titles priced at 0 in GOG's catalog: list of dicts with id, title, url, type."""
    items, page = [], 1
    while True:
        r = requests.get(CATALOG_URL, timeout=30, params={
            "limit": 48, "order": "asc:price", "productType": f"in:{product_types}",
            "page": page, "price": "between:0,0", "countryCode": country,
            "locale": "en-US",
        })
        r.raise_for_status()
        d = r.json()
        for p in d.get("products", []):
            items.append({"id": int(p["id"]), "title": p["title"],
                          "url": p["storeLink"], "type": p.get("productType", "")})
        if page >= d.get("pages", 1):
            break
        page += 1
    return items


def owned_ids(page):
    """IDs of the games you own. The cache-buster matters: without it GOG can
    serve a stale list for a while after an order."""
    data = page.evaluate(
        "async () => { const r = await fetch('https://www.gog.com/user/data/games?_=' + Date.now(),"
        " {credentials: 'include', cache: 'no-store'}); return r.ok ? await r.json() : null; }")
    if not data or "owned" not in data:
        raise RuntimeError("couldn't read your GOG library (signed out?)")
    return set(int(x) for x in data["owned"])


def signed_in(page):
    return page.evaluate(
        "async () => { const r = await fetch('/userData.json?_=' + Date.now(),"
        " {credentials: 'include', cache: 'no-store'}); return (await r.json()).isLoggedIn; }")


def handle_age_gate(page, confirm_age, log, title, wait_seconds=180):
    """GOG covers mature titles with an 18+ notice whose Continue button
    confirms the user's age. Click it only with --confirm-age; otherwise wait
    for the person at the browser to click it. Returns False if not passed."""
    gate = page.locator(".age-gate__button").first
    try:
        gate.wait_for(state="visible", timeout=2500)
    except PWTimeout:
        return True  # no age check
    if confirm_age:
        gate.click(timeout=10000)
    else:
        log(f"  18+ check on '{title}': click Continue in that tab if you're 18 or older "
            f"(waiting up to {wait_seconds}s; --confirm-age clicks it for you)")
        page.bring_to_front()
        for _ in range(wait_seconds * 2):
            if not gate.is_visible():
                break
            page.wait_for_timeout(500)
        else:
            return False
    page.wait_for_timeout(1500)
    return not gate.is_visible()


def add_to_cart(page, item, confirm_age=False, log=print):
    """Open the product page and click its own "Add to cart" button.
    Only the button GOG marks as AddToCartButton with exactly that text is
    clicked, never "Buy now" or "Add series to cart"."""
    page.goto(item["url"], wait_until="domcontentloaded")
    if not handle_age_gate(page, confirm_age, log, item["title"]):
        return "18+ check not confirmed"
    btn = page.locator("[selenium-id='AddToCartButton']").first
    # Once this product is in the cart, its own button becomes "Check out now"
    # (CheckoutButton). Don't look for "in cart" text: the cart drop-down lists
    # other games that way.
    in_cart = page.locator("[selenium-id='CheckoutButton']").first
    owned = page.get_by_role("button", name=re.compile(r"^\s*Go to my library\s*$", re.I))
    # An item that's already in the cart can briefly show a disabled
    # "Add to cart" before "Check out now" appears, so only click it once
    # it's enabled.
    for _ in range(30):  # up to ~15 s for the page to render
        if owned.count() > 0 and owned.first.is_visible():
            return "already owned"
        if in_cart.count() > 0 and in_cart.is_visible():
            return "in cart"
        if btn.count() > 0 and btn.is_visible() and btn.is_enabled():
            break
        page.wait_for_timeout(500)
    else:
        if btn.count() > 0 and btn.is_visible():
            return "Add to cart button stays disabled"
        return "no Add to cart button"
    label = btn.inner_text().strip().lower()
    if "check out now" in label:
        return "in cart"  # the wrapper also holds the in-cart state
    if label != "add to cart":
        return f"unexpected button: {label!r}"
    try:
        btn.click(timeout=10000)
    except PWTimeout:
        if in_cart.count() > 0 and in_cart.is_visible():
            return "in cart"
        raise
    for _ in range(20):  # wait for the cart to accept it
        page.wait_for_timeout(500)
        if in_cart.count() > 0 and in_cart.is_visible():
            return "in cart"
    return "in cart?"  # click went through; checkout will confirm


def read_checkout(page):
    """Open checkout and return (total_text, item_count, page_text).
    total_text is None when the cart is empty."""
    page.goto(CHECKOUT_URL, wait_until="domcontentloaded")
    text = ""
    for _ in range(30):
        page.wait_for_timeout(500)
        text = page.inner_text("body")
        if "Order total" in text or re.search(r"cart is empty", text, re.I):
            break
    m = re.search(r"Order total\s*([^\n]+)", text)
    n = re.search(r"(\d+)\s+items?\s+in your cart", text)
    return (m.group(1).strip() if m else None), (int(n.group(1)) if n else 0), text


def is_zero(total):
    return total is not None and re.search(r"\d", total) and not re.search(r"[1-9]", total)


_BLOCKED_RX = re.compile(
    r"required to own (.+?) on GOG\.com to be able to purchase and play ([^\n]+)")


def remove_blocked(page, text):
    """Some free items (mods, toolkits) need a paid base game. While one is in
    the cart GOG disables "Get for free", so remove each item the checkout
    warning names. Returns {item title: base game it needs}."""
    blocked = {}
    for base, title in _BLOCKED_RX.findall(text):
        title = title.strip()
        # GOG sometimes names two items in one warning: "Mod A AND Mod B".
        names = [title]
        if page.get_by_text(title, exact=True).count() == 0 and " AND " in title:
            names = [t.strip() for t in title.split(" AND ") if t.strip()]
        for name in names:
            rows = page.locator("div, li, article") \
                .filter(has=page.get_by_text(name, exact=True)) \
                .filter(has=page.get_by_text("Remove", exact=True))
            row = None
            for i in range(rows.count()):  # innermost visible row with one Remove
                r = rows.nth(i)
                if r.get_by_text("Remove", exact=True).count() == 1 and r.is_visible():
                    row = r
            if row is None:
                continue
            row.get_by_text("Remove", exact=True).first.click(timeout=10000)
            page.wait_for_timeout(2500)
            blocked[name] = base.strip()
    return blocked


def checkout_free(page):
    """Place the order only if the total is exactly 0.
    Returns (short result, {removed item title: base game it needs})."""
    total, count, text = read_checkout(page)
    if total is None or count == 0:
        return "cart empty", {}
    btn = page.get_by_role("button", name=re.compile(r"^\s*Get for free\s*$", re.I))
    blocked = {}
    # The "needs a base game" warnings can appear a few seconds after the
    # order total, so keep looking until the button is enabled.
    for _ in range(40):  # up to ~20 s plus removals
        page.wait_for_timeout(500)
        text = page.inner_text("body")
        if _BLOCKED_RX.search(text):
            removed = remove_blocked(page, text)
            if not removed:
                return "STOPPED: couldn't remove an item that needs a base game", blocked
            blocked.update(removed)
            continue
        if btn.count() > 0 and btn.first.is_visible() and btn.first.is_enabled():
            break
    else:
        return "STOPPED: 'Get for free' stays disabled (check the browser)", blocked
    # Re-check the total right before ordering.
    m = re.search(r"Order total\s*([^\n]+)", page.inner_text("body"))
    total = m.group(1).strip() if m else None
    n = re.search(r"(\d+)\s+items?\s+in your cart", page.inner_text("body"))
    count = int(n.group(1)) if n else 0
    if count == 0:
        return "cart empty after removing items that need a base game", blocked
    if not is_zero(total):
        return f"STOPPED: order total is {total!r}, not 0", blocked
    btn.first.click(timeout=10000)
    try:
        page.wait_for_url(re.compile(r"/checkout/.*/complete"), timeout=60000)
        return f"order complete ({count} item(s))", blocked
    except PWTimeout:
        return "order not confirmed (check the browser)", blocked


def fill_cart(cdp_url, items, workers, log, confirm_age=False):
    """Add `items` to the cart using `workers` tabs. Returns {id: result}."""
    todo = queue.Queue()
    for it in items:
        todo.put(it)
    results, lock = {}, threading.Lock()

    def worker(wid):
        try:
            with sync_playwright() as p:
                browser = p.chromium.connect_over_cdp(cdp_url)
                page = browser.contexts[0].new_page()
                page.set_default_timeout(30000)
                while True:
                    try:
                        it = todo.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        res = add_to_cart(page, it, confirm_age, log)
                    except Exception as e:
                        res = f"error: {str(e).splitlines()[0]}"
                    log(f"  [tab {wid}] {it['title']}: {res}")
                    with lock:
                        results[it["id"]] = res
                page.close()
        except Exception as e:
            log(f"  [tab {wid}] stopped: {str(e).splitlines()[0]}")

    threads = [threading.Thread(target=worker, args=(i + 1,), daemon=True)
               for i in range(min(workers, len(items)))]
    for t in threads:
        t.start()
        time.sleep(0.5)
    for t in threads:
        while t.is_alive():
            t.join(0.5)
    return results


def main():
    ap = argparse.ArgumentParser(description="Claim free games on GOG.com")
    ap.add_argument("--cdp", default="http://localhost:9222",
                    help="debug browser address (default http://localhost:9222)")
    ap.add_argument("--country", default="NO", help="store country code (default NO)")
    ap.add_argument("--types", default="game,pack",
                    help="GOG product types to include (default game,pack; add dlc for free DLC)")
    ap.add_argument("--batch", type=int, default=25,
                    help="games per checkout (default 25)")
    ap.add_argument("--workers", type=int, default=4,
                    help="tabs adding to the cart at the same time (default 4)")
    ap.add_argument("--limit", type=int, default=0,
                    help="claim at most this many games (0 = all)")
    ap.add_argument("--check", action="store_true",
                    help="only report which free games are missing from your library")
    ap.add_argument("--confirm-age", action="store_true",
                    help="you are 18 or older: click Continue on GOG's 18+ notice for you "
                         "(without it the script waits for you to click it)")
    ap.add_argument("--retry-blocked", action="store_true",
                    help="also retry items remembered as needing a base game "
                         "(use after buying the base game)")
    args = ap.parse_args()

    lock = threading.Lock()

    def log(msg):
        with lock:
            print(msg, flush=True)

    log("Reading GOG's free catalog ...")
    catalog = get_free_catalog(args.country, args.types)
    log(f"  {len(catalog)} free title(s) in the catalog")

    try:
        targets = requests.get(f"{args.cdp}/json/list", timeout=5).json()
    except requests.ConnectionError:
        log("No debug browser is running. Start Edge with:\n"
            '  open -na "Microsoft Edge" --args --remote-debugging-port=9222 '
            "--user-data-dir=$HOME/edge-debug")
        return 1
    if not targets:
        log("The debug browser has no windows open. Open one (Cmd+N) and run again.")
        return 1

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(args.cdp)
        page = browser.contexts[0].new_page()
        page.set_default_timeout(30000)
        try:
            page.goto("https://www.gog.com/en/", wait_until="domcontentloaded")
            if not signed_in(page):
                log("You're not signed in to GOG in the debug browser. Sign in and run again.")
                return 1

            owned = owned_ids(page)
            missing = [it for it in catalog if it["id"] not in owned]
            log(f"  you own {len(owned)} game(s); {len(missing)} free title(s) not in your library")
            needs_base = load_needs_base()
            by_title = {it["title"]: it for it in catalog}

            if args.check:
                for it in missing:
                    note = f" - needs {needs_base[it['id']]['needs']}" if it["id"] in needs_base else ""
                    log(f"  missing: {it['title']} ({it['type']}){note}  {it['url']}")
                return 0

            # Never mix in anything already sitting in the cart that costs money.
            total, count, _ = read_checkout(page)
            if count and not is_zero(total):
                log(f"Your GOG cart already has {count} item(s) totalling {total}. "
                    "Empty it (or buy them) first; this script only places 0 orders.")
                return 1
            if count:
                log(f"Cart already holds {count} free item(s); they'll be checked out too.")

            blocked_known = [] if args.retry_blocked else \
                [it for it in missing if it["id"] in needs_base]
            if blocked_known:
                log(f"  skipping {len(blocked_known)} item(s) that need a base game you don't own "
                    "(--retry-blocked to try them)")
            todo = [it for it in missing if it not in blocked_known]
            todo = todo[:args.limit] if args.limit else todo
            skipped = {}
            for start in range(0, len(todo), args.batch):
                batch = todo[start:start + args.batch]
                log(f"Batch {start // args.batch + 1}: adding {len(batch)} game(s) to the cart ...")
                res = fill_cart(args.cdp, batch, args.workers, log, args.confirm_age)
                for it in batch:
                    r = res.get(it["id"], "not processed")
                    if not r.startswith("in cart") and r != "already owned":
                        skipped[it["id"]] = (it, r)
                result, blocked = checkout_free(page)
                for title, base in blocked.items():
                    log(f"  removed from cart: {title} (needs {base})")
                    it = by_title.get(title)
                    if it:
                        skipped[it["id"]] = (it, f"needs {base}, which you don't own")
                        needs_base[it["id"]] = {"title": title, "needs": base}
                if blocked:
                    save_needs_base(needs_base)
                log(f"  checkout: {result}")
                if result.startswith("STOPPED"):
                    return 1

            # Verify against the library. GOG's owned list can lag behind a
            # completed order by 20-60 seconds, so keep checking for 2 minutes.
            log("Checking your library (GOG can take up to a minute to update) ...")
            still = []
            for attempt in range(24):
                time.sleep(5)
                owned = owned_ids(page)
                still = [it for it in todo if it["id"] not in owned]
                if not still:
                    break
                if attempt % 4 == 3:
                    log(f"  still waiting for {len(still)} ...")
            claimed = len(todo) - len(still)
            log(f"Done: {claimed} of {len(todo)} now in your library.")
            for it in still:
                why = skipped.get(it["id"], (it, "not in library after checkout"))[1]
                log(f"  not claimed: {it['title']} ({it['type']}) - {why}  {it['url']}")
            for it in blocked_known:
                log(f"  not claimable: {it['title']} - needs {needs_base[it['id']]['needs']}, "
                    "which you don't own")
            return 0 if not still else 2
        finally:
            page.close()


if __name__ == "__main__":
    sys.exit(main())
