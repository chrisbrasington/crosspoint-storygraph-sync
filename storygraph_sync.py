import argparse
import difflib
import hashlib
import json
import os
import re
import sys
import time
import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

SG_BASE = "https://app.thestorygraph.com"


def parse_args():
    parser = argparse.ArgumentParser(
        description="Sync CrossPoint reading progress for a single user to StoryGraph."
    )
    parser.add_argument("--env-file", default=".env", help="Path to .env file")
    parser.add_argument("--live", action="store_true", help="Disable dry-run and save/push updates")
    parser.add_argument("--user", help="Override CROSSPOINT_USER")
    parser.add_argument("--book", help="Only process books matching this title substring")
    parser.add_argument("--force", action="store_true", help="Evaluate even if percentage is unchanged")
    parser.add_argument("--state-file", help="Override STATE_FILE path")
    parser.add_argument("--cookie-file", help="Override COOKIE_FILE path")
    parser.add_argument(
        "--reset-cookies",
        action="store_true",
        help="Discard persisted cookie jar and re-seed from .env cookies.",
    )
    parser.add_argument(
        "--heartbeat",
        action="store_true",
        help="Ping StoryGraph even when no reading progress changed to keep session cookies fresh.",
    )
    parser.add_argument(
        "--heartbeat-hours",
        type=float,
        default=None,
        help="Automatically run a keep-alive heartbeat if no StoryGraph request occurred in N hours (default: 24).",
    )
    parser.add_argument(
        "--debug-shelf",
        action="store_true",
        help="Print all books detected on your StoryGraph Currently Reading shelf.",
    )
    parser.add_argument(
        "--debug-form",
        action="store_true",
        help="Inspect the HTML progress widget and POST responses on the StoryGraph book page.",
    )
    parser.add_argument(
        "--map",
        nargs=2,
        metavar=("TITLE_SUBSTRING", "STORYGRAPH_ID_OR_URL"),
        help="Manually bind a CrossPoint book title to a StoryGraph book UUID or URL and save to state.",
    )
    return parser.parse_args()


def get_config(args):
    load_dotenv(args.env_file)
    state_file = args.state_file or os.getenv("STATE_FILE", "storygraph_sync_state.json")
    default_cookie_file = os.path.join(os.path.dirname(state_file) or ".", "sg_cookies.json")

    hb_env = os.getenv("HEARTBEAT_HOURS", "24")
    hb_hours = args.heartbeat_hours if args.heartbeat_hours is not None else float(hb_env)

    config = {
        "cp_url": os.getenv("CROSSPOINT_URL", "http://localhost:8080").rstrip("/"),
        "cp_user": args.user or os.getenv("CROSSPOINT_USER"),
        "cp_pass": os.getenv("CROSSPOINT_PASS"),
        "sg_user": os.getenv("STORYGRAPH_USER"),
        "sg_session": os.getenv("STORYGRAPH_SESSION_COOKIE"),
        "sg_remember": os.getenv("STORYGRAPH_REMEMBER_TOKEN"),
        "state_file": state_file,
        "cookie_file": args.cookie_file or os.getenv("COOKIE_FILE", default_cookie_file),
        "reset_cookies": args.reset_cookies,
        "heartbeat": args.heartbeat,
        "heartbeat_hours": hb_hours,
        "dry_run": not args.live,
        "book_filter": args.book.lower() if args.book else None,
        "force": args.force,
        "debug_shelf": args.debug_shelf,
        "debug_form": args.debug_form,
        "manual_map": args.map,
    }

    missing = [k for k in ("cp_user", "cp_pass", "sg_session") if not config[k]]
    if missing:
        sys.exit(f"[ERROR] Missing required config values: {', '.join(missing)}")
    return config


def normalize_title(title):
    """Strips parentheticals like '(light novel)', series tags, and punctuation."""
    cleaned = re.sub(r"\([^)]*\)", "", title.lower())
    cleaned = re.sub(r"\bvol\.?\s*", "volume ", cleaned)
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    return " ".join(cleaned.split())


def fuzzy_score(title_a, title_b):
    """Combines sequence similarity and token overlap for resilient title matching."""
    norm_a = normalize_title(title_a)
    norm_b = normalize_title(title_b)
    if not norm_a or not norm_b:
        return 0.0

    seq_ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()

    tokens_a = set(norm_a.split())
    tokens_b = set(norm_b.split())
    overlap = len(tokens_a & tokens_b) / max(len(tokens_a), len(tokens_b))

    return max(seq_ratio, overlap)


def extract_sg_uuid(id_or_url):
    match = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", id_or_url.lower())
    if not match:
        sys.exit(f"[ERROR] Could not extract a valid StoryGraph UUID from: {id_or_url}")
    return match.group(1)


def get_crosspoint_progress(cp_url, cp_user, cp_pass):
    pass_md5 = hashlib.md5(cp_pass.encode("utf-8")).hexdigest()
    headers = {
        "x-auth-user": cp_user,
        "x-auth-key": pass_md5,
        "accept": "application/json",
    }
    resp = requests.get(f"{cp_url}/api/v1/progress", headers=headers, timeout=10)
    resp.raise_for_status()
    return resp.json().get("items", [])


def load_state(state_file):
    if os.path.exists(state_file):
        with open(state_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
        migrated = {}
        for k, v in raw.items():
            if k == "_meta":
                migrated[k] = v
            else:
                migrated[k] = v if isinstance(v, dict) else {"percentage": v}
        return migrated
    return {}


def save_state(state_file, state, dry_run=False):
    if dry_run:
        print(f"[DRY-RUN] Skipping write to {state_file}.")
        return
    parent = os.path.dirname(state_file)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(state_file, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    print(f"[SAVED] Updated {state_file}.")


def build_sg_session(session_cookie, remember_token=None, cookie_file=None, reset_cookies=False):
    session = requests.Session()
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })

    loaded_from_disk = False
    if cookie_file and not reset_cookies and os.path.exists(cookie_file):
        try:
            with open(cookie_file, "r", encoding="utf-8") as f:
                saved_cookies = json.load(f)
            for c in saved_cookies:
                session.cookies.set(
                    c["name"],
                    c["value"],
                    domain=c.get("domain", "app.thestorygraph.com"),
                    path=c.get("path", "/"),
                )
            if saved_cookies:
                loaded_from_disk = True
        except Exception as exc:
            print(f"[WARN] Could not load persisted cookies from {cookie_file}: {exc}")

    if not loaded_from_disk:
        session.cookies.set("_story_graph_session", session_cookie, domain="app.thestorygraph.com", path="/")
        if remember_token:
            session.cookies.set("remember_user_token", remember_token, domain="app.thestorygraph.com", path="/")

    return session


def persist_sg_cookies(session, cookie_file, dry_run=False):
    if not cookie_file:
        return
    if dry_run:
        print(f"[DRY-RUN] Skipping cookie jar write to {cookie_file}.")
        return

    parent = os.path.dirname(cookie_file)
    if parent:
        os.makedirs(parent, exist_ok=True)

    serialized = [
        {
            "name": c.name,
            "value": c.value,
            "domain": c.domain,
            "path": c.path,
            "expires": c.expires,
        }
        for c in session.cookies
    ]
    with open(cookie_file, "w", encoding="utf-8") as f:
        json.dump(serialized, f, indent=2)


def run_heartbeat(session, sg_user):
    """Performs a lightweight GET to StoryGraph to trigger sliding cookie renewal."""
    target = f"{SG_BASE}/currently-reading/{sg_user}" if sg_user else f"{SG_BASE}/"
    resp = session.get(target, timeout=15)
    if "users/sign_in" in resp.url:
        raise RuntimeError(
            "StoryGraph session expired (redirected to sign-in). Refresh .env cookies and run with --reset-cookies."
        )
    resp.raise_for_status()
    return resp.status_code


def extract_books_from_html(html):
    """Parses unique /books/<uuid> titles from StoryGraph book cards."""
    soup = BeautifulSoup(html, "html.parser")
    books = {}
    for link in soup.select('a[href*="/books/"]'):
        href = link.get("href", "")
        match = re.search(r"/books/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", href)
        if not match:
            continue
        book_id = match.group(1)

        text = link.get_text(" ", strip=True)
        if not text or text.lower() in {"update progress", "view editions", "read", "currently reading"}:
            continue

        if book_id not in books:
            books[book_id] = {
                "id": book_id,
                "title": text,
                "url": f"{SG_BASE}/books/{book_id}",
            }
    return list(books.values())


def fetch_currently_reading(session, sg_user, debug=False):
    if not sg_user:
        print("[WARN] STORYGRAPH_USER is not set in .env; skipping Currently Reading shelf lookup.")
        return [], ""

    shelf_url = f"{SG_BASE}/currently-reading/{sg_user}"
    resp = session.get(shelf_url, timeout=15)
    if "users/sign_in" in resp.url:
        raise RuntimeError(
            "StoryGraph redirected to sign-in. Refresh STORYGRAPH_SESSION_COOKIE in .env and pass --reset-cookies."
        )
    resp.raise_for_status()

    books = extract_books_from_html(resp.text)
    if debug:
        print(f"[DEBUG] Found {len(books)} book(s) on {shelf_url}:")
        for b in books:
            print(f"   - '{b['title']}' -> {b['id']}")
    return books, resp.text


def pick_best_match(target_title, candidates, threshold=0.72):
    best_book = None
    best_score = 0.0

    for book in candidates:
        score = fuzzy_score(target_title, book["title"])
        if score > best_score:
            best_score = score
            best_book = dict(book)

    if best_book and best_score >= threshold:
        best_book["score"] = round(best_score, 2)
        return best_book
    return None


def find_storygraph_book(session, shelf_books, title, author):
    if shelf_books:
        match = pick_best_match(title, shelf_books, threshold=0.72)
        if match:
            match["source"] = "currently-reading shelf"
            return match

    clean_query = f"{normalize_title(title)} {author or ''}".strip()
    resp = session.get(f"{SG_BASE}/browse", params={"search_term": clean_query}, timeout=15)
    if "users/sign_in" in resp.url:
        raise RuntimeError(
            "StoryGraph redirected to sign-in. Refresh STORYGRAPH_SESSION_COOKIE in .env and pass --reset-cookies."
        )
    if resp.ok:
        search_books = extract_books_from_html(resp.text)
        match = pick_best_match(title, search_books, threshold=0.70)
        if match:
            match["source"] = "catalog search"
            return match

    return None


def dump_progress_widget_html(soup, html_text):
    """Dumps the exact HTML elements around StoryGraph's progress button/widget for inspection."""
    print("   [DEBUG-FORM] --- Inspecting Progress Elements in HTML ---")
    for el in soup.find_all(attrs={"data-controller": True}):
        ctrl = el.get("data-controller", "")
        if any(k in ctrl.lower() for k in ("progress", "read", "status", "journal", "modal")):
            attrs = {k: v for k, v in el.attrs.items() if k.startswith("data-")}
            print(f"     <div/el data-controller='{ctrl}'> attrs={attrs}")

    for el in soup.find_all(["button", "a", "input"]):
        text = el.get_text(" ", strip=True)
        attrs_str = " ".join(f"{k}={v}" for k, v in el.attrs.items())
        if any(k in (text + " " + attrs_str).lower() for k in ("progress", "percentage", "journal", "read_status")):
            if el.name == "meta":
                continue
            print(f"     <{el.name}> text={text!r} attrs={el.attrs}")

    pattern = re.compile(
        r"[\x27\x22](/[^\x27\x22]*(?:progress|read_status|read-status|journal)[^\x27\x22]*)[\x27\x22]",
        re.I,
    )
    for m in pattern.finditer(html_text):
        print(f"     Inline URL match: {m.group(1)}")


def push_storygraph_progress(session, book_id, pct_int, shelf_html="", debug_form=False):
    """Fetches CSRF token and submits progress via StoryGraph's Rails endpoint."""
    book_url = f"{SG_BASE}/books/{book_id}"
    resp = session.get(book_url, timeout=15)
    if "users/sign_in" in resp.url:
        raise RuntimeError(
            "StoryGraph redirected to sign-in. Refresh STORYGRAPH_SESSION_COOKIE in .env and pass --reset-cookies."
        )
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    csrf_meta = soup.find("meta", attrs={"name": "csrf-token"})
    csrf_token = csrf_meta["content"] if csrf_meta and csrf_meta.get("content") else None

    if debug_form:
        dump_progress_widget_html(soup, resp.text)

    read_status_id = None
    for html_blob in (resp.text, shelf_html):
        if not html_blob:
            continue
        m = re.search(
            r"read_status(?:es)?[/_-]([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
            html_blob,
            re.I,
        )
        if m:
            read_status_id = m.group(1)
            break

    headers = {
        "Referer": book_url,
        "Origin": SG_BASE,
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "text/javascript, application/javascript, text/vnd.turbo-stream.html, text/html, */*",
    }
    if csrf_token:
        headers["X-CSRF-Token"] = csrf_token

    status_extra = {"read_status[status]": "read"} if pct_int >= 100 else {}
    attempts = [
        (
            f"{SG_BASE}/update-progress.js",
            {
                "authenticity_token": csrf_token or "",
                "book_id": book_id,
                "progress_number": str(pct_int),
                "progress_type": "percentage",
                **status_extra,
            },
        ),
        (
            f"{SG_BASE}/update-progress",
            {
                "authenticity_token": csrf_token or "",
                "book_id": book_id,
                "read_status[progress_number]": str(pct_int),
                "read_status[progress_type]": "percentage",
                **status_extra,
            },
        ),
        (
            f"{SG_BASE}/update-progress.js",
            {
                "authenticity_token": csrf_token or "",
                "book_id": book_id,
                "read_status[progress_number]": str(pct_int),
                "read_status[progress_type]": "percentage",
                **status_extra,
            },
        ),
    ]

    if read_status_id:
        attempts.insert(
            0,
            (
                f"{SG_BASE}/read_statuses/{read_status_id}",
                {
                    "_method": "patch",
                    "authenticity_token": csrf_token or "",
                    "read_status[progress_number]": str(pct_int),
                    "read_status[progress_type]": "percentage",
                    **status_extra,
                },
            ),
        )

    if pct_int >= 100:
        attempts.extend([
            (
                f"{SG_BASE}/update-status",
                {
                    "authenticity_token": csrf_token or "",
                    "book_id": book_id,
                    "status": "read",
                },
            ),
            (
                f"{SG_BASE}/read_statuses",
                {
                    "authenticity_token": csrf_token or "",
                    "read_status[book_id]": book_id,
                    "read_status[status]": "read",
                },
            ),
        ])

    last_status = None
    for endpoint, payload in attempts:
        if debug_form:
            safe_payload = {k: ("***" if "token" in k else v) for k, v in payload.items()}
            print(f"   [DEBUG-FORM] Trying POST {endpoint} -> {safe_payload}")

        post_resp = session.post(endpoint, data=payload, headers=headers, timeout=15)
        last_status = post_resp.status_code

        if debug_form:
            print(f"   [DEBUG-FORM] Response HTTP {post_resp.status_code}: {post_resp.text[:300]!r}")

        if post_resp.ok:
            verify_resp = session.get(book_url, timeout=15)
            if pct_int >= 100:
                if re.search(r">\s*read\s*<", verify_resp.text, re.I) and "currently reading" not in verify_resp.text.lower():
                    return post_resp.status_code, True
            elif f"{pct_int}%" in verify_resp.text:
                return post_resp.status_code, True

    return last_status, False


def main():
    args = parse_args()
    cfg = get_config(args)

    items = get_crosspoint_progress(cfg["cp_url"], cfg["cp_user"], cfg["cp_pass"])
    state = load_state(cfg["state_file"])

    if cfg["manual_map"]:
        substr, sg_ref = cfg["manual_map"]
        sg_id = extract_sg_uuid(sg_ref)
        matched_any = False
        for item in items:
            title = item.get("title") or ""
            if substr.lower() in title.lower():
                doc_hash = item["document"]
                entry = state.get(doc_hash, {})
                entry["sg_id"] = sg_id
                entry["sg_url"] = f"{SG_BASE}/books/{sg_id}"
                entry["title"] = title
                state[doc_hash] = entry
                print(f"[MAPPED] '{title}' ({doc_hash[:8]}...) -> {entry['sg_url']}")
                matched_any = True
        if not matched_any:
            sys.exit(f"[ERROR] No CrossPoint book matched '{substr}'.")
        save_state(cfg["state_file"], state, dry_run=False)
        return

    mode_label = "DRY-RUN" if cfg["dry_run"] else "LIVE"
    print(f"=== CrossPoint -> StoryGraph Sync [{mode_label}] (user: {cfg['cp_user']}) ===")

    sg_session = build_sg_session(
        cfg["sg_session"],
        cfg["sg_remember"],
        cookie_file=cfg["cookie_file"],
        reset_cookies=cfg["reset_cookies"],
    )

    # Identify which books actually have pending updates before hitting StoryGraph
    pending_items = []
    for item in items:
        doc_hash = item["document"]
        title = item.get("title")
        status_str = str(item.get("status", "")).lower()
        is_finished = bool(item.get("finished") or status_str in {"finished", "read", "completed"})
        raw_pct = 100 if is_finished else round(item.get("percentage", 0) * 100)
        pct_int = min(100, max(0, raw_pct))

        if not title:
            print(f" - Skipping {doc_hash[:8]}... (no title metadata)")
            continue

        if cfg["book_filter"] and cfg["book_filter"] not in title.lower():
            continue

        entry = state.get(doc_hash, {})
        last_synced = entry.get("percentage")

        if not cfg["force"] and last_synced == pct_int:
            print(f" - Unchanged: '{title}' ({pct_int}%)")
            continue

        pending_items.append((item, pct_int, entry))

    meta = state.get("_meta", {})
    last_sg_touch = float(meta.get("last_sg_activity", 0))
    now_ts = time.time()
    hours_since_touch = (now_ts - last_sg_touch) / 3600.0 if last_sg_touch else float("inf")

    need_heartbeat = cfg["heartbeat"] or (
        cfg["heartbeat_hours"] > 0 and hours_since_touch >= cfg["heartbeat_hours"]
    )

    if not pending_items and not need_heartbeat and not cfg["debug_shelf"]:
        print("No progress changes and heartbeat interval not reached. Exiting cleanly.")
        return

    touched_sg = False
    state_dirty = False
    shelf_books = []
    shelf_html = ""

    # Only fetch Currently Reading shelf if at least one pending book has no cached sg_id (or --debug-shelf)
    needs_shelf_lookup = cfg["debug_shelf"] or any(
        not entry.get("sg_id") for _, _, entry in pending_items
    )
    if needs_shelf_lookup:
        shelf_books, shelf_html = fetch_currently_reading(
            sg_session, cfg["sg_user"], debug=cfg["debug_shelf"]
        )
        touched_sg = True

    for item, pct_int, entry in pending_items:
        doc_hash = item["document"]
        title = item.get("title")
        author = item.get("author")
        last_synced = entry.get("percentage")

        print(f"\n[UPDATE] '{title}' by {author or 'Unknown'}: {last_synced}% -> {pct_int}%")

        if entry.get("sg_id"):
            match = {
                "id": entry["sg_id"],
                "title": entry.get("sg_title", title),
                "url": f"{SG_BASE}/books/{entry['sg_id']}",
                "source": "cached state",
                "score": 1.0,
            }
        else:
            match = find_storygraph_book(sg_session, shelf_books, title, author)
            touched_sg = True

        if not match:
            print(f"   [WARN] No match found on StoryGraph for '{title}'.")
            print(f"   [TIP]  Bind manually with: python storygraph_sync.py --map \"{title}\" <STORYGRAPH_URL>")
            continue

        print(f"   [MATCH] '{match['title']}' ({match['source']}, score={match['score']}) -> {match['url']}")

        if cfg["dry_run"]:
            print(f"   [DRY-RUN] Would update book_id={match['id']} to {pct_int}%")
        else:
            try:
                status_code, verified = push_storygraph_progress(
                    sg_session,
                    match["id"],
                    pct_int,
                    shelf_html=shelf_html,
                    debug_form=cfg["debug_form"],
                )
                touched_sg = True
                if verified:
                    print(f"   [LIVE] Updated & verified {pct_int}% on StoryGraph (HTTP {status_code}).")
                else:
                    print(
                        f"   [WARN] POST returned HTTP {status_code}, but {pct_int}% was not confirmed on reload."
                    )
                    continue
            except Exception as exc:
                print(f"   [ERROR] Failed to push update to StoryGraph: {exc}")
                continue

        state[doc_hash] = {
            "title": title,
            "sg_id": match["id"],
            "sg_title": match["title"],
            "sg_url": match["url"],
            "percentage": pct_int,
        }
        state_dirty = True

    if not touched_sg and need_heartbeat:
        try:
            hb_status = run_heartbeat(sg_session, cfg["sg_user"])
            touched_sg = True
            print(f"[HEARTBEAT] Keep-alive GET succeeded (HTTP {hb_status}).")
        except Exception as exc:
            print(f"[ERROR] Heartbeat failed: {exc}")

    if touched_sg:
        persist_sg_cookies(sg_session, cfg["cookie_file"], dry_run=cfg["dry_run"])
        if not cfg["dry_run"]:
            meta["last_sg_activity"] = now_ts
            state["_meta"] = meta
            state_dirty = True

    if state_dirty:
        save_state(cfg["state_file"], state, cfg["dry_run"])


if __name__ == "__main__":
    main()
