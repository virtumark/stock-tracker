#!/usr/bin/env python3
"""Auto-learn: log in with a real browser, look at every JSON response the site loads,
find the one that looks like a product/stock list, and write it into config.json.
Also learns the login API call so later runs can log in without a browser.

  BONEEK_EMAIL=... BONEEK_PASSWORD=... python discover.py
Optional: python discover.py https://app.boneek.net/some/stock/page   (extra pages to visit)
"""
import json, os, re, sys
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
from auth import fill_login_form, find_token

ROOT = Path(__file__).parent
CFG_PATH = ROOT / "config.json"
CFG = json.loads(CFG_PATH.read_text(encoding="utf-8"))
LOGIN = CFG.get("login_url", "https://app.boneek.net/login")
STOCK_WORDS = ("stock", "qty", "quantity", "inventory", "available", "count")
NAME_WORDS = ("name", "title", "product")
ID_WORDS = ("id", "sku", "code", "uuid")
PAGE_WORDS = ("product", "stock", "inventory", "catalog", "item", "shop", "order")


def find_lists(obj, path=""):
    """yield (path, list_of_dicts)"""
    if isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj[:5]):
        yield path, obj
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from find_lists(v, f"{path}.{k}" if path else k)


def pick(keys, words, exact_first=True):
    low = {k.lower(): k for k in keys}
    for w in words:
        if w in low:
            return low[w]
    for w in words:
        for lk, k in low.items():
            if w in lk:
                return k
    return None


def flatten(d, pre=""):
    out = {}
    for k, v in d.items():
        key = f"{pre}.{k}" if pre else k
        if isinstance(v, dict):
            out.update(flatten(v, key))
        else:
            out[key] = v
    return out


def score(items):
    flat = flatten(items[0])
    keys = list(flat)
    stock = pick([k for k in keys if isinstance(flat[k], (int, float, str)) and re.fullmatch(r"-?\d+(\.\d+)?", str(flat[k]))], STOCK_WORDS)
    name = pick([k for k in keys if isinstance(flat[k], str)], NAME_WORDS)
    pid = pick(keys, ID_WORDS) or name
    if not (stock and name):
        return 0, None
    return len(items) + 50, {"id": pid, "name": name, "stock": stock,
                             "price": pick(keys, ("price", "selling", "mrp", "cost")),
                             "image": pick(keys, ("image", "photo", "thumb")),
                             "category": pick(keys, ("category", "cat"))}


def main():
    email, pw = os.getenv("BONEEK_EMAIL"), os.getenv("BONEEK_PASSWORD")
    if not (email and pw):
        sys.exit("Set BONEEK_EMAIL and BONEEK_PASSWORD first.")
    extra = sys.argv[1:]
    found, login_req, report = [], {}, []
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        page = ctx.new_page()

        def on_req(req):
            if req.method == "POST" and req.post_data and email in req.post_data and "login_api" not in login_req:
                try:
                    body = json.loads(req.post_data); as_json = True
                except Exception:
                    from urllib.parse import parse_qsl
                    body = dict(parse_qsl(req.post_data)); as_json = False
                if not isinstance(body, dict):
                    return
                body = {k: ("{email}" if v == email else "{password}" if v == pw else v) for k, v in body.items()}
                login_req["login_api"] = {"url": req.url, "method": "POST", "as_json": as_json, "body": body}

        def on_resp(resp):
            try:
                if "json" not in (resp.headers.get("content-type") or ""):
                    return
                data = resp.json()
            except Exception:
                return
            if resp.request.method == "POST" and resp.url == login_req.get("login_api", {}).get("url"):
                login_req["has_token"] = bool(find_token(data))
            for path, items in find_lists(data):
                report.append(f"JSON {resp.request.method} {resp.url} path={path} n={len(items)} keys={list(flatten(items[0]))[:20]}")
                sc, fields = score(items)
                if sc:
                    found.append((sc, resp.url, path, fields, resp.request.method, len(items)))

        page.on("request", on_req)
        page.on("response", on_resp)
        fill_login_form(page, LOGIN, email, pw)
        page.wait_for_timeout(5000)
        report.append("Page text: " + page.inner_text("body")[:500].replace("\n", " | "))
        report.append("After login URL: " + page.url)
        # ONLY Boneek Dropshipping > Find Products catalog, never store/published products
        for u in ["https://app.boneek.net/dropshipping/find-products"]:
            try:
                page.goto(u, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(5000)
                report.append("Visited " + u)
                # open first catalog product so its stock detail traffic is captured
                links = page.eval_on_selector_all("a[href*='/dropshipping/'][href*='/details']", "els => els.map(e => e.href)")
                if links:
                    page.goto(links[0], wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(1500)
                    report.append("Visited detail " + links[0])
            except Exception as e:
                report.append(f"Could not open {u}: {e}")
        if not found:
            Path(ROOT / "data").mkdir(exist_ok=True)
            (ROOT / "data" / "discover_page.html").write_text(page.content(), encoding="utf-8")
        b.close()

    print("\n".join(report))
    if login_req.get("login_api"):
        CFG["login_api"] = login_req["login_api"]
        print("Learned login API:", login_req["login_api"]["url"], "(returns token)" if login_req.get("has_token") else "(cookie session)")
    if not found:
        print("\nNo product list found in JSON traffic. Saved data/discover_page.html. "
              "Re-run with the stock page URL, e.g. python discover.py https://app.boneek.net/products")
        CFG_PATH.write_text(json.dumps(CFG, indent=2, ensure_ascii=False))
        return
    found.sort(key=lambda x: -x[0])
    print("\nCandidates:")
    for sc, url, path, f, m, n in found[:5]:
        print(f" {n:>5} items  {m} {url}  items_path='{path}'  fields={f}")
    sc, url, path, fields, method, n = found[0]
    base = url.split("?")[0]
    CFG["adapter"] = "json_api"
    CFG["json_api"].update({"url": url, "method": method, "items_path": path,
                            "fields": {k: v for k, v in fields.items() if v}})
    # pagination param guess
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
    parts = urlsplit(url)
    qs = parse_qsl(parts.query)
    pg = next((k for k, v in qs if k in ("page", "p", "pageNo", "page_no") and v.isdigit()), None)
    if pg:
        CFG["json_api"]["page_param"] = pg
        rest = [(k, v) for k, v in qs if k != pg]
        CFG["json_api"]["url"] = urlunsplit(parts._replace(query=urlencode(rest)))
    else:
        CFG["json_api"]["page_param"] = None
    CFG_PATH.write_text(json.dumps(CFG, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nconfig.json updated. Best match: {url}  ({n} items on first page)")


if __name__ == "__main__":
    main()
