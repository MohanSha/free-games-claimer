#!/usr/bin/env python3
"""
Claim every free-to-keep game and DLC on Steam that isn't in your account yet.

What Steam lets a website claim:
  Only 100%-off "free to keep" deals. Their store page has an "Add to Account"
  button that adds the licence for good. Free-to-play games (thousands of them)
  only have "Play Game" or "Download", which launch the Steam app, and they stay
  free anyway, so this script leaves them alone.

How it works:
  1. Reads Steam's search for items priced 0 that are on special (the giveaways).
  2. Asks Steam which apps and packages you own (needs you signed in) and skips those.
  3. Opens each remaining store page and clicks "Add to Account" only inside a
     purchase box that shows 100% off / a 0 price. It never clicks "Add to Cart",
     "Buy" or anything that costs money.
  4. Checks your owned list again and reports anything still missing.

Setup:
    pip3 install -r requirements.txt
    Start Edge with debugging on (same window as the Epic and GOG scripts):
      open -na "Microsoft Edge" --args --remote-debugging-port=9222 --user-data-dir=$HOME/edge-debug
    Sign in to store.steampowered.com in that window and keep the window open.

Run:
    python3 claim_steam_free_games.py            # claim every free-to-keep item
    python3 claim_steam_free_games.py --check    # only report what's missing
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

import requests
from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

SEARCH_URL = "https://store.steampowered.com/search/results/"
USERDATA_URL = "https://store.steampowered.com/dynamicstore/userdata/"

# Pulls one search-result row apart: link, app/package/bundle ids, title, discount.
_ROW_RX = re.compile(r'<a href="([^"]+)"([^>]*class="search_result_row[^>]*)>(.*?)</a>', re.S)


def search(country, **params):
    """Rows of a Steam store search. Each: dict with url, title, appids, packageid."""
    items, start, seen = [], 0, set()
    while True:
        for attempt in range(5):
            r = requests.get(SEARCH_URL, timeout=30, params={
                "start": start, "count": 100, "maxprice": "free", "infinite": 1,
                "cc": country, "l": "english", **params,
            })
            if r.ok:
                break
            time.sleep(10 * (attempt + 1))
        r.raise_for_status()
        d = r.json()
        rows = _ROW_RX.findall(d.get("results_html", ""))
        for url, attrs, body in rows:
            appids = re.search(r'data-ds-appid="([\d,]*)"', attrs)
            pkg = re.search(r'data-ds-packageid="(\d+)"', attrs)
            title = re.search(r'<span class="title">([^<]*)</span>', body)
            url = url.split("?")[0]
            if url in seen:
                continue
            seen.add(url)
            items.append({
                "url": url,
                "title": (title.group(1) if title else url).replace("&amp;", "&"),
                "appids": [int(a) for a in (appids.group(1).split(",") if appids else []) if a],
                "packageid": int(pkg.group(1)) if pkg else None,
            })
        start += 100
        if params.get("category1"):
            print(f"\r  read {min(start, d.get('total_count', 0))}/{d.get('total_count', 0)} search results",
                  end="", flush=True)
        if not rows or start >= d.get("total_count", 0):
            break
        time.sleep(0.4)
    if params.get("category1"):
        print()
    return items


def get_giveaways(country):
    """Items priced 0 that are on special: the free-to-keep deals."""
    return search(country, specials=1)


# The free-games list is big (16k+ rows, a few minutes to read), so it's saved
# once and reused until it's older than LIST_MAX_AGE or --refresh-list is given.
LIST_FILE = Path(__file__).parent / ".steam_free_games_list.json"
LIST_MAX_AGE = 24 * 3600


def get_free_games(country, refresh=False):
    """Free-to-play / free games (Steam's 'Free' price filter, games only), most reviewed first."""
    if not refresh and LIST_FILE.exists():
        age = time.time() - LIST_FILE.stat().st_mtime
        if age < LIST_MAX_AGE:
            items = json.loads(LIST_FILE.read_text())
            print(f"Using the saved list of {len(items)} free games "
                  f"({age / 3600:.1f} h old; --refresh-list to download it again).")
            return items
    print("Downloading Steam's free games list (once; takes a few minutes)...")
    items = [i for i in search(country, category1=998, sort_by="Reviews_DESC") if i["appids"]]
    LIST_FILE.write_text(json.dumps(items))
    print(f"Saved {len(items)} free games to {LIST_FILE.name}.")
    return items


def owned(page):
    """(owned app ids, owned package ids) for the signed-in account."""
    data = page.evaluate(
        "async u => { const r = await fetch(u + '?_=' + Date.now(), {credentials: 'include'});"
        " return r.ok ? r.json() : null; }", USERDATA_URL)
    if not data:
        return None, None
    return set(data.get("rgOwnedApps", [])), set(data.get("rgOwnedPackages", []))


def signed_in(page):
    return bool(page.evaluate("() => typeof g_AccountID !== 'undefined' && g_AccountID > 0"))


def is_owned(item, apps, pkgs):
    if item["packageid"] and item["packageid"] in pkgs:
        return True
    return bool(item["appids"]) and all(a in apps for a in item["appids"])


def wait_age_gate(page, title, wait_seconds=180):
    """Steam's age check asks for a birth date. That's the user's to give, so
    wait for them to pass it in the browser window."""
    if "/agecheck/" not in page.url:
        return True
    print(f"    Age check for {title}: pick your birth date and click 'View Page' "
          f"in the Edge window (waiting up to {wait_seconds} s)...")
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if "/agecheck/" not in page.url:
            page.wait_for_load_state("domcontentloaded")
            return True
        time.sleep(1)
    return False


_FREE_BOX_JS = """() => {
  // Purchase boxes that are free to keep: an 'Add to Account' link plus a 100% discount,
  // a 0 final price or the 'free to keep' text. Returns the index of each one.
  const boxes = [...document.querySelectorAll('.game_area_purchase_game')];
  return boxes.map((b, i) => {
    const link = [...b.querySelectorAll('a')].find(a => a.innerText.trim() === 'Add to Account');
    if (!link) return null;
    const text = b.innerText.toLowerCase();
    const pct = b.querySelector('.discount_pct')?.innerText.trim();
    const fin = (b.querySelector('.discount_final_price, .game_purchase_price')?.innerText || '');
    const zero = /^\\D*0([.,]0+)?\\D*$/.test(fin.trim());
    const ok = pct === '-100%' || zero || text.includes('free to keep');
    const sub = (link.getAttribute('href') || '').match(/(\\d{2,})/);
    return ok ? {i, sub: sub ? +sub[1] : null} : null;
  }).filter(Boolean);
}"""


def base_game(page):
    """For DLC: (app id, name) of the base game it needs, else None."""
    return page.evaluate("""() => {
      const a = document.querySelector('.game_area_dlc_bubble a[href*="/app/"]');
      if (!a) return null;
      const m = a.getAttribute('href').match(/\\/app\\/(\\d+)/);
      return m ? [+m[1], a.innerText.trim()] : null; }""")


def open_page(page, url):
    """Load a store page. A late reload from the previous page (the OK click)
    can interrupt or abort the load, so try once more before giving up."""
    for attempt in range(2):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            return True
        except PWTimeout:
            return False
        except PWError:
            if attempt:
                return False
            time.sleep(3)
    return False


def claim(page, item, apps):
    """Returns 'claimed', 'owned', or a reason it wasn't claimed."""
    if not open_page(page, item["url"]):
        return "page did not load"
    if not wait_age_gate(page, item["title"]):
        return "age check not passed"
    if page.locator(".game_area_already_owned").count():
        return "owned"
    base = base_game(page)
    if base and base[0] not in apps:
        return f"needs {base[1]} (DLC for a game you don't own)"
    boxes = page.evaluate(_FREE_BOX_JS)
    if not boxes:
        if not page.locator(".game_area_purchase_game").count():
            return "no purchase box (region locked or removed?)"
        return "no free 'Add to Account' button"
    box = page.locator(".game_area_purchase_game").nth(boxes[0]["i"])
    link = box.locator("a", has_text=re.compile(r"^\s*Add to Account\s*$")).first
    link.click()
    # Steam posts to /freelicense/addfreelicense/ and shows a result page or dialog.
    deadline = time.time() + 30
    while time.time() < deadline:
        time.sleep(1)
        try:
            body = page.inner_text("body").lower()
        except Exception:
            continue
        if "too many" in body or "rate limit" in body:
            return "STOPPED: Steam says too many recent activations, try again in an hour"
        if "problem adding this product" in body or "oops, sorry" in body:
            return "Steam refused: there was a problem adding this product"
        if "has been added to your account" in body or "game_area_already_owned" in page.content():
            return "claimed"
        if "addfreelicense" in page.url and page.locator("#footer").count():
            return "claimed"
    return "no answer from Steam after clicking"


# Free games whose page has no "Add to Library" button (region locked, unreleased,
# playtest only...). Remembered between runs so they aren't reopened every time.
NO_BUTTON_FILE = Path(__file__).parent / ".steam_no_free_license.json"


def load_no_button():
    try:
        return {int(k): v for k, v in json.loads(NO_BUTTON_FILE.read_text()).items()}
    except (OSError, ValueError):
        return {}


def save_no_button(data):
    NO_BUTTON_FILE.write_text(json.dumps({str(k): v for k, v in sorted(data.items())}, indent=1))


def add_to_library(page, item):
    """Free-to-play game: click Steam's own 'Add to Library' (AddFreeLicense).
    Returns 'added', 'owned', 'LIMIT: <Steam's message>' or a reason it has no button."""
    if not open_page(page, item["url"]):
        return "page did not load"
    if not wait_age_gate(page, item["title"]):
        return "age check not passed"
    if page.locator(".game_area_already_owned").count():
        return "owned"
    # Only an element whose whole text is 'Add to Library' and whose action is
    # AddFreeLicense, inside a purchase box. Free licences only: Steam's server
    # refuses AddFreeLicense for anything that costs money.
    target = page.evaluate("""() => {
      for (const b of document.querySelectorAll('.game_area_purchase_game')) {
        for (const e of b.querySelectorAll('a, span')) {
          if (e.innerText.trim() !== 'Add to Library') continue;
          // The action sits on the span's link (href) or a parent (onclick).
          let a = e;
          while (a && a !== b) {
            const act = (a.getAttribute('href') || '') + ' ' + (a.getAttribute('onclick') || '');
            if (act.includes('AddFreeLicense')) { a.setAttribute('data-claimer', '1'); return act.trim(); }
            a = a.parentElement;
          }
        }
      }
      return null; }""")
    if not target:
        return "no Add to Library button"
    try:
        page.locator('[data-claimer="1"]').first.click(timeout=30000)
    except PWTimeout:
        return "Add to Library click timed out"
    deadline = time.time() + 30
    while time.time() < deadline:
        time.sleep(1)
        dlg = page.locator(".newmodal")
        if not dlg.count():
            continue
        try:
            text = dlg.first.inner_text(timeout=5000).strip()
        except PWError:
            # The dialog went away or stalled mid-render (slow machine): look again.
            # If no readable answer comes by the deadline, it counts as a refusal,
            # and the game gets another try later.
            continue
        ok = page.locator(".newmodal .btn_green_steamui, .newmodal .btn_grey_steamui", has_text="OK")
        if ok.count():
            # OK reloads the page. The result is already decided by the dialog text,
            # so don't wait for that navigation: on a slow machine it can outlast
            # the click timeout and crash the run after a successful add.
            try:
                ok.first.click(timeout=10000, no_wait_after=True)
            except PWError:
                pass
        if "has been added to your account" in text:
            return "added"
        return "LIMIT: " + " ".join(text.split())[:200]
    return "LIMIT: no answer from Steam after clicking"


# Skip reasons that are usually a slow page rather than the game; tried once more.
RETRY_LATER = {"page did not load", "Add to Library click timed out", "age check not passed"}


def run_f2p(page, items, apps, pkgs, args):
    """Add free-to-play games as fast as Steam accepts them. When Steam returns an
    error twice in a row (its rate limit), wait --limit-wait minutes, then retry
    the refused games and carry on. --per-hour N paces it instead."""
    from collections import deque
    skip = {} if args.retry_skipped else load_no_button()
    todo = [i for i in items if not is_owned(i, apps, pkgs) and i["appids"][0] not in skip]
    if args.limit:
        todo = todo[:args.limit]
    gap = 3600 / args.per_hour if args.per_hour > 0 else 0
    total = len(todo)
    pace = f"{args.per_hour}/hour" if gap else "as fast as Steam accepts, waiting when it refuses"
    print(f"{len(items)} free games found, {total} to add ({pace}). Stop any time with "
          "Ctrl+C; a re-run picks up where it left off.")
    queue_ = deque(todo)
    refused = []          # refused in the current streak; retried after the wait
    retried = set()       # games already given a second chance
    added = skipped = already = done = limits = 0
    started = time.time()

    def fmt(sec):
        sec = int(sec)
        d, h, m = sec // 86400, sec % 86400 // 3600, sec % 3600 // 60
        return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m}m {sec % 60}s"

    while queue_:
        item = queue_.popleft()
        res = add_to_library(page, item)
        requeued = False
        if res == "added":
            added += 1
            done += 1
            # A single refusal followed by a success was about that game, not the limit:
            # give it one more try at the end.
            for r in refused:
                if r["url"] not in retried:
                    retried.add(r["url"])
                    queue_.append(r)
                else:
                    skipped += 1
                    done += 1
            refused = []
        elif res == "owned":
            already += 1
            done += 1
        elif res.startswith("LIMIT"):
            refused.append(item)
        elif res in RETRY_LATER and item["url"] not in retried:
            # Usually a slow page, not the game: one more try at the end of the run.
            retried.add(item["url"])
            queue_.append(item)
            requeued = True
        else:
            skipped += 1
            done += 1
            if res.startswith("no Add to Library"):
                skip[item["appids"][0]] = item["title"]
                save_no_button(skip)

        elapsed = time.time() - started
        eta = fmt(elapsed / done * (total - done)) if done else "?"
        mark = {"added": "+ added", "owned": "= owned"}.get(
            res, "! Steam refused" if res.startswith("LIMIT") else
            f"~ retry: {res}" if requeued else "- " + res)
        print(f"[{done}/{total} {done * 100 // max(total, 1)}%] {mark:<28} {item['title'][:50]:<50} "
              f"| added {added}, skipped {skipped}, waits {limits} | running {fmt(elapsed)}, ~{eta} left",
              flush=True)
        if res.startswith("LIMIT"):
            print(f"    Steam said: {res[7:]}", flush=True)

        if len(refused) >= 2:
            limits += 1
            until = time.strftime("%H:%M", time.localtime(time.time() + args.limit_wait * 60))
            print(f"    Steam refused {len(refused)} in a row after {added} added: rate limit. "
                  f"Waiting {args.limit_wait} min (until {until}), then retrying.", flush=True)
            # Leave the store page while waiting, so the browser goes idle and other
            # work on the machine (e.g. a small VM's other services) gets the CPU.
            try:
                page.goto("about:blank", timeout=30000)
            except PWError:
                pass
            time.sleep(args.limit_wait * 60)
            queue_.extendleft(reversed(refused))
            refused = []
        elif res == "added" and gap:
            time.sleep(gap)
        else:
            time.sleep(1)
    print(f"\nAdded {added} free game(s) this run; skipped {skipped}; waited for Steam {limits} time(s).")
    return 0


TAB_FILE = Path(__file__).parent / ".steam_claimer_tab"


def connect(cdp):
    # A run that was killed or crashed can leave its tab open; each leftover tab
    # makes attaching slower. Close it by id over plain HTTP before attaching.
    try:
        requests.get(cdp.rstrip("/") + "/json/close/" + TAB_FILE.read_text().strip(), timeout=10)
    except (OSError, requests.RequestException):
        pass
    try:
        targets = requests.get(cdp.rstrip("/") + "/json/list", timeout=30).json()
    except requests.RequestException:
        sys.exit(f"No debug browser at {cdp}. Start it with:\n  open -na \"Microsoft Edge\" --args "
                 "--remote-debugging-port=9222 --user-data-dir=$HOME/edge-debug")
    if not any(t.get("type") == "page" for t in targets):
        requests.put(cdp.rstrip("/") + "/json/new?https://store.steampowered.com/", timeout=30)


def main():
    sys.stdout.reconfigure(line_buffering=True)  # show progress live, even when piped
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cdp", default="http://localhost:9222", help="Edge debug address")
    ap.add_argument("--country", default="NO", help="store country code for the search (default NO)")
    ap.add_argument("--check", action="store_true", help="only report what's not claimed yet")
    ap.add_argument("--delay", type=float, default=3, help="seconds between claims (default 3)")
    ap.add_argument("--f2p", action="store_true",
                    help="add free-to-play games to your library instead of free-to-keep deals")
    ap.add_argument("--per-hour", type=int, default=0,
                    help="--f2p: pace to N games an hour (default 0: as fast as Steam accepts)")
    ap.add_argument("--limit-wait", type=int, default=60,
                    help="--f2p: minutes to wait when Steam refuses (default 60)")
    ap.add_argument("--limit", type=int, default=0, help="--f2p: add at most N games")
    ap.add_argument("--refresh-list", action="store_true",
                    help="--f2p: download the free games list again instead of using the saved one")
    ap.add_argument("--retry-skipped", action="store_true",
                    help="--f2p: reopen games remembered as having no Add to Library button")
    args = ap.parse_args()

    connect(args.cdp)
    if args.f2p:
        items = get_free_games(args.country, args.refresh_list)
    else:
        items = get_giveaways(args.country)
        print(f"Steam has {len(items)} free-to-keep item(s) right now.")

    with sync_playwright() as p:
        # Attaching walks every open tab, which is slow on a small VM.
        browser = p.chromium.connect_over_cdp(args.cdp, timeout=120000)
        ctx = browser.contexts[0]
        page = ctx.new_page()
        try:
            info = ctx.new_cdp_session(page).send("Target.getTargetInfo")
            TAB_FILE.write_text(info["targetInfo"]["targetId"])
        except Exception:
            pass
        try:
            page.goto("https://store.steampowered.com/", wait_until="domcontentloaded", timeout=60000)
            if not signed_in(page):
                sys.exit("Not signed in to Steam. Sign in to store.steampowered.com in the Edge window and run again.")
            apps, pkgs = owned(page)
            print(f"You own {len(apps)} apps.")
            if args.f2p and not args.check:
                return run_f2p(page, items, apps, pkgs, args)
            todo = [i for i in items if not is_owned(i, apps, pkgs)]
            for i in items:
                if i not in todo:
                    print(f"  owned    {i['title']}")
            if args.check or not todo:
                for i in todo:
                    print(f"  missing  {i['title']}  {i['url']}")
                return 2 if todo else 0

            results = {}
            for n, item in enumerate(todo, 1):
                print(f"[{n}/{len(todo)}] {item['title']}")
                res = claim(page, item, apps)
                results[item["title"]] = res
                print(f"    {res}")
                if res.startswith("STOPPED"):
                    break
                time.sleep(args.delay)

            # Verify against the owned list, which can take a moment to update.
            missing = todo
            for _ in range(12):
                apps, pkgs = owned(page)
                missing = [i for i in todo if not is_owned(i, apps, pkgs)]
                if not missing:
                    break
                time.sleep(5)
            blocked = [i for i in missing if results.get(i["title"], "").startswith("needs ")]
            missing = [i for i in missing if i not in blocked]
            print(f"\nClaimed {len(todo) - len(missing) - len(blocked)} of {len(todo)}.")
            for i in blocked:
                print(f"  not claimable: {i['title']} ({results[i['title']]})")
            for i in missing:
                print(f"  not claimed: {i['title']} ({results.get(i['title'], 'not tried')})  {i['url']}")
            return 2 if missing else 0
        finally:
            page.close()


if __name__ == "__main__":
    sys.exit(main())
