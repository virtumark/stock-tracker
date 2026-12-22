#!/usr/bin/env python3
"""Fetch the current stock of every product and append a snapshot.

Login data is NEVER stored in the repo. Set these as environment variables
(GitHub: Settings > Secrets and variables > Actions):
  BONEEK_COOKIE   full Cookie header copied from a logged-in browser session
  BONEEK_TOKEN    Bearer token, if the site uses one
  BONEEK_EXTRA_HEADERS   optional JSON object of extra headers
"""
import csv, json, os, re, sys, time
from datetime import datetime, timezone
from pathlib import Path
import requests
from auth import authenticate

ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SNAP = ROOT / "data" / "snapshots.jsonl"


def session():
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (stock-tracker)"
    s.headers["Accept"] = "application/json, text/html, */*"
    if os.getenv("BONEEK_COOKIE"):
        s.headers["Cookie"] = os.environ["BONEEK_COOKIE"]
    if os.getenv("BONEEK_TOKEN"):
        s.headers["Authorization"] = "Bearer " + os.environ["BONEEK_TOKEN"]
    if os.getenv("BONEEK_EXTRA_HEADERS"):
        s.headers.update(json.loads(os.environ["BONEEK_EXTRA_HEADERS"]))
    how = authenticate(s, CFG)
    print("auth:", how)
    return s


def dig(obj, path):
    for part in str(path).split("."):
        if part == "":
            continue
        if isinstance(obj, list):
            try:
                obj = obj[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return None
    return obj


def num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    bn = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
    t = str(v).translate(bn).replace(",", "")
    m = re.search(r"-?\d+(\.\d+)?", t)
    return float(m.group()) if m else None


def get(s, url, params=None, method="GET"):
    for attempt in range(3):
        r = s.request(method, url, params=params, timeout=40)
        if r.status_code in (401, 403):
            sys.exit(f"Login rejected ({r.status_code}). Session expired? Refresh BONEEK_COOKIE / BONEEK_TOKEN.")
        if r.status_code < 500:
            r.raise_for_status()
            return r
        time.sleep(2 * (attempt + 1))
    r.raise_for_status()


def from_json_api(s):
    c = CFG["json_api"]
    out, page = [], c.get("first_page", 1)
    for _ in range(c.get("max_pages", 100)):
        params = {c["page_param"]: page} if c.get("page_param") else None
        data = get(s, c["url"], params, c.get("method", "GET")).json()
        items = dig(data, c["items_path"]) if c.get("items_path") else data
        if not items:
            break
        for it in items:
            row = {k: dig(it, v) for k, v in c["fields"].items()}
            out.append(row)
        if not c.get("page_param"):
            break
        page += 1
    return out


def from_html(s):
    from bs4 import BeautifulSoup
    c = CFG["html"]
    out, page = [], c.get("first_page", 1)
    for _ in range(c.get("max_pages", 50)):
        params = {c["page_param"]: page} if c.get("page_param") else None
        soup = BeautifulSoup(get(s, c["url"], params).text, "html.parser")
        cards = soup.select(c["item_selector"])
        if not cards:
            break
        for card in cards:
            row = {}
            for k, spec in c["fields"].items():
                el = card if spec["selector"] == c["item_selector"] else card.select_one(spec["selector"])
                if el is None:
                    row[k] = None
                elif spec.get("attr"):
                    row[k] = el.get(spec["attr"])
                else:
                    row[k] = el.get_text(" ", strip=True)
            out.append(row)
        page += 1
    return out


def from_boneek(s):
    # ONLY Dropshipping > Find Products catalog; stock on detail pages
    out, seen = [], set()
    page=1
    while page<60:
        try:
            r = get(s, f"https://app.boneek.net/dropshipping/find-products?page={page}")
        except Exception as e:
            print("stop", page, e); break
        html = r.text
        if "/login" in r.url:
            print("relogin"); authenticate(s, CFG); continue
        print("catalog", page, r.status_code, len(html), r.url)
        i = html.find("details")
        print("snippet", html[max(0,i-300):i+100] if i>=0 else html[:500])
        print("uuids", len(re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", html)), re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", html)[:3])
        print("hrefs", re.findall(r'href="([^"]*dropshipping[^"]*)"', html)[:5])
        ids = list(dict.fromkeys(re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", html)))
        ids = [i for i in ids if i not in seen]
        seen.update(ids)
        if not ids:
            break
        from concurrent.futures import ThreadPoolExecutor
        def one(pid):
            try:
                d = get(s, f"https://app.boneek.net/dropshipping/{pid}/details").text
            except Exception:
                return None
            m = re.search(r"([\d,]+)(?:<!-- -->)?\s+available in stock", d)
            if not m and pid == ids[0]:
                i = d.lower().find("available")
                print("detail snippet", d[max(0,i-200):i+200] if i>=0 else d[:500])
            t = re.search(r"<h1[^>]*>([^<]+)</h1>", d) or re.search(r'property="og:title" content="([^"]+)"', d) or re.search(r"<title>([^<]+)</title>", d)
            name = re.sub(r"\s*[-|].*$", "", t.group(1)).strip() if t else pid
            if name.lower() in ("product details", "details", "learning center", ""):
                d2 = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", d, flags=re.S)
                txt = re.sub(r"<[^>]+>", "\n", d2)
                lines = [x.strip() for x in txt.splitlines() if x.strip()]
                i = next((j for j,x in enumerate(lines) if "available in stock" in x), 0)
                cand = [x for x in lines[max(0,i-10):i] if len(x) > 3 and x.lower() not in ("product details","learning center","dashboard","orders","products","dropshipping","settings","addons","online store") and not re.fullmatch(r"[0-9a-f-]{20,}|[\d,]+", x) and re.search(r"[A-Za-z]{3}", x)]
                name = max(cand, key=len) if cand else pid
                print("name", name)
            return {"id": pid, "name": name, "stock": m.group(1) if m else None}
        with ThreadPoolExecutor(10) as ex:
            out += [r for r in ex.map(one, ids) if r]
        print(f"page {page}: {len(out)} products"); page+=1
    return out


def from_csv():
    c = CFG["csv"]
    out = []
    with open(ROOT / c["path"], encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            out.append({k: r.get(v) for k, v in c["columns"].items()})
    return out


def main():
    adapter = (sys.argv[1] if len(sys.argv) > 1 else CFG["adapter"])
    if adapter == "boneek":
        rows = from_boneek(session())
    elif adapter == "json_api":
        rows = from_json_api(session())
    elif adapter == "html":
        rows = from_html(session())
    elif adapter == "csv":
        rows = from_csv()
    else:
        sys.exit("Unknown adapter: " + adapter)

    items, seen = {}, set()
    for r in rows:
        pid = str(r.get("id") or r.get("name") or "").strip()
        stock = num(r.get("stock"))
        if not pid or stock is None or pid in seen:
            continue
        seen.add(pid)
        items[pid] = {
            "n": (r.get("name") or pid).strip() if isinstance(r.get("name"), str) else pid,
            "s": int(stock),
            "p": num(r.get("price")),
            "i": r.get("image"),
            "c": r.get("category"),
        }
    if not items:
        sys.exit("No products read. Check config.json (endpoint, fields) and your login. Nothing saved.")

    SNAP.parent.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (ROOT / "data" / "last_check.json").write_text(json.dumps({"t": now, "products": len(items)}))
    if SNAP.exists():
        last = [l for l in SNAP.read_text(encoding="utf-8").splitlines() if l.strip()][-1:]
        if last and json.loads(last[0])["items"] == items:
            print("No change since last snapshot, nothing added")
            return
    line = {"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "items": items}
    with open(SNAP, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"Saved snapshot: {len(items)} products")


if __name__ == "__main__":
    main()
