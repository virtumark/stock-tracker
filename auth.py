"""Automatic Boneek login. Credentials come only from environment variables:
  BONEEK_EMAIL, BONEEK_PASSWORD  (use the sub account)
Order tried on every run:
  1. login_api   (fast, plain HTTP; learned by discover.py)
  2. browser     (Playwright fills the real login form; slower but works for any site)
  3. BONEEK_COOKIE / BONEEK_TOKEN fallback (manual)
"""
import json, os, re
from urllib.parse import urlparse
import requests

TOKEN_KEYS = ("access_token", "token", "accessToken", "jwt", "id_token", "authToken")


def find_token(obj):
    if isinstance(obj, dict):
        for k in TOKEN_KEYS:
            if isinstance(obj.get(k), str) and len(obj[k]) > 15:
                return obj[k]
        for v in obj.values():
            t = find_token(v)
            if t:
                return t
    elif isinstance(obj, list):
        for v in obj:
            t = find_token(v)
            if t:
                return t
    return None


def login_via_api(s, cfg):
    la = cfg.get("login_api")
    email, pw = os.getenv("BONEEK_EMAIL"), os.getenv("BONEEK_PASSWORD")
    if not (la and email and pw):
        return False
    body = {k: (email if v == "{email}" else pw if v == "{password}" else v) for k, v in la["body"].items()}
    kw = {"json": body} if la.get("as_json", True) else {"data": body}
    r = s.request(la.get("method", "POST"), la["url"], timeout=40, **kw)
    if r.status_code >= 400:
        print("login_api failed:", r.status_code)
        return False
    try:
        tok = find_token(r.json())
    except Exception:
        tok = None
    if tok:
        s.headers["Authorization"] = "Bearer " + tok
    return True  # cookies (if any) are kept by the session


def login_via_browser(s, cfg):
    email, pw = os.getenv("BONEEK_EMAIL"), os.getenv("BONEEK_PASSWORD")
    if not (email and pw and cfg.get("login_url")):
        return False
    from playwright.sync_api import sync_playwright
    seen = {}
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        page = ctx.new_page()
        host = urlparse(cfg["login_url"]).netloc

        def on_req(req):
            a = req.headers.get("authorization")
            if a and host.split(".", 1)[-1] in req.url:
                seen["auth"] = a
        page.on("request", on_req)
        fill_login_form(page, cfg["login_url"], email, pw)
        page.wait_for_timeout(2500)
        for c in ctx.cookies():
            s.cookies.set(c["name"], c["value"], domain=c["domain"], path=c["path"])
        # token kept in localStorage by many SPAs
        if "auth" not in seen:
            try:
                dump = page.evaluate("() => JSON.stringify({...localStorage})")
                tok = find_token(json.loads(dump)) or next(
                    (v for v in json.loads(dump).values() if isinstance(v, str) and re.match(r"^eyJ[\w-]+\.", v)), None)
                if not tok:
                    for v in json.loads(dump).values():
                        try:
                            tok = find_token(json.loads(v))
                        except Exception:
                            pass
                        if tok:
                            break
                if tok:
                    seen["auth"] = "Bearer " + tok
            except Exception:
                pass
        b.close()
    if seen.get("auth"):
        s.headers["Authorization"] = seen["auth"]
    return True


def fill_login_form(page, url, email, pw):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    user = page.locator('input[type="email"], input[name*="email" i], input[name*="user" i], input[name*="phone" i], input[name*="mobile" i], input[type="text"]').first
    user.fill(email)
    page.locator('input[type="password"]').first.fill(pw)
    btn = page.locator('button[type="submit"], input[type="submit"], button:has-text("Login"), button:has-text("Log in"), button:has-text("Sign in"), button:has-text("লগ")').first
    if btn.count():
        btn.click()
    else:
        page.keyboard.press("Enter")
    try:
        page.wait_for_load_state("domcontentloaded", timeout=30000)
    except Exception:
        pass


def authenticate(s, cfg):
    if login_via_api(s, cfg):
        return "login_api"
    if login_via_browser(s, cfg):
        return "browser"
    return "manual"
