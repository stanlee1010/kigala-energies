"""Site basics: 404 page, robots.txt / noindex, meta descriptions, share image, alt text, privacy page."""
import re
from pathlib import Path

FRONT = Path(__file__).resolve().parents[1] / "frontend"
PAGES = sorted(FRONT.rglob("*.html"))


def test_custom_404_page(app):
    r = app.test_client().get("/this/page/does/not/exist.html")
    assert r.status_code == 404 and b"Page not found" in r.data and b"Go to my dashboard" in r.data
    api = app.test_client().get("/api/nothing-here")
    assert api.status_code == 404 and api.is_json


def test_search_engines_are_told_not_to_list_the_private_system(app):
    r = app.test_client().get("/robots.txt")
    assert r.status_code == 200 and "Disallow: /" in r.get_data(as_text=True)
    assert app.test_client().get("/login.html").headers["X-Robots-Tag"] == "noindex, nofollow"


def test_every_page_has_meta_description_robots_and_share_tags():
    for page in PAGES:
        html = page.read_text(encoding="utf-8")
        head = html.split("</head>")[0]
        name = page.relative_to(FRONT).as_posix()
        assert re.search(r'<meta name="description" content="[^"]{20,}">', head), name
        assert '<meta name="robots" content="noindex, nofollow">' in head, name
        assert '<meta property="og:image" content="/img/share.png">' in head, name


def test_share_image_exists(app):
    r = app.test_client().get("/img/share.png")
    assert r.status_code == 200 and r.mimetype == "image/png" and r.data.startswith(b"\x89PNG")


def test_images_and_charts_have_text_alternatives():
    for path in PAGES + sorted((FRONT / "js").rglob("*.js")):
        text = path.read_text(encoding="utf-8")
        for tag in re.findall(r"<img\b[^>]*>", text):
            assert "alt=" in tag, f"{path.name}: {tag}"
        for tag in re.findall(r'<canvas\b[^>]*>', text):
            assert 'role="img"' in tag and "aria-label=" in tag, f"{path.name}: {tag}"
        for tag in re.findall(r'<div class="sidebar__logo"[^>]*>', text):
            assert "aria-label=" in tag, f"{path.name}: {tag}"


def test_privacy_policy_page(app):
    r = app.test_client().get("/privacy.html")
    body = r.get_data(as_text=True)
    assert r.status_code == 200 and "Privacy policy" in body
    for topic in ("What information is kept", "Who can see it", "How long it is kept", "no advertising or tracking"):
        assert topic in body
    assert "/privacy.html" in (FRONT / "login.html").read_text(encoding="utf-8")


def test_page_files_have_content_etags_and_come_back_304(app):
    client = app.test_client()
    r = client.get("/js/app.js")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-cache"
    etag = r.headers["ETag"].strip('"')
    assert len(etag) == 20                                              # from the file's contents, not its time
    assert client.get("/js/app.js", headers={"If-None-Match": f'"{etag}"'}).status_code == 304
    assert "Vercel-CDN-Cache-Control" not in r.headers                  # only on Vercel
    assert client.get("/../backend/config.py").status_code == 404
    assert client.get("/js/../../backend/config.py").status_code == 404


def test_vercel_keeps_page_files_in_its_cdn_but_never_api_replies(app, manager):
    app.config["VERCEL"] = True
    client = app.test_client()
    page = client.get("/staff/index.html")
    assert page.headers["Vercel-CDN-Cache-Control"] == "max-age=31536000"
    mine = manager.get("/staff/index.html")                 # logged in: still nothing personal in the reply
    assert "Set-Cookie" not in mine.headers and "Cookie" not in mine.headers.get("Vary", "")
    assert manager.get("/api/auth/me").headers.get("Set-Cookie")   # the API keeps the login fresh
    assert "Vercel-CDN-Cache-Control" not in client.get("/no-such-page.html").headers   # 404s are not kept
    api = manager.get("/api/auth/me")
    assert api.headers["Cache-Control"] == "no-store" and "Vercel-CDN-Cache-Control" not in api.headers
    health = client.get("/healthz")          # always asks the server and its database, never a kept "ok"
    assert health.json == {"status": "ok"}
    assert health.headers["Cache-Control"] == "no-store" and "Vercel-CDN-Cache-Control" not in health.headers


def test_pages_ask_the_browser_to_build_the_next_page_early(app):
    client = app.test_client()
    page = client.get("/staff/index.html")
    assert page.headers["Speculation-Rules"] == '"/speculation-rules.json"'
    assert "Speculation-Rules" not in client.get("/js/app.js").headers          # pages only
    rules = client.get("/speculation-rules.json")
    assert rules.status_code == 200 and rules.mimetype == "application/speculationrules+json"
    excluded = str(rules.json)
    assert all(x in excluded for x in ("/api/*", "/login.html", "/change-password.html"))


def test_every_reply_says_which_version_of_the_site_it_runs(app, manager):
    page = app.test_client().get("/staff/index.html").headers["X-App-Version"]
    api = manager.get("/api/auth/me").headers["X-App-Version"]
    assert page == api and len(page) == 12           # phones compare it to refresh their saved copies


def test_service_worker_saves_every_page_and_script():
    import re
    front = Path(__file__).resolve().parents[1] / "frontend"
    listed = set(re.findall(r'"(/[^"]+)"', (front / "sw.js").read_text(encoding="utf-8").split("const PRECACHE")[1].split("];")[0]))
    files = {"/" + f.relative_to(front).as_posix() for f in front.rglob("*")
             if f.suffix in (".html", ".js", ".css") and f.name not in ("sw.js", "training.html", "training.js")}   # training: no service worker
    assert files - listed == set(), "add these to PRECACHE in sw.js"
    assert all((front / u.lstrip("/")).is_file() for u in listed)


def test_pages_with_the_menu_are_drawn_with_it_from_the_first_frame():
    """No blank frame between pages: the browser waits to show a page until its scripts have drawn the
    menu and top bar (app.js draws them before the page's data arrives)."""
    for page in PAGES:
        html = page.read_text(encoding="utf-8")
        if 'id="shell"' not in html:
            continue
        name = page.relative_to(FRONT).as_posix()
        head, body = html.split("</head>")
        assert '<link rel="expect" href="#page-drawn" blocking="render">' in head, name
        assert re.search(r'<script src="[^"]+"></script>\s*<div id="page-drawn" hidden></div>\s*</body>', body), name


def test_scripts_come_from_this_site_only_and_chart_js_is_unchanged():
    import base64
    import hashlib
    for page in PAGES:
        for src in re.findall(r'<script[^>]*\ssrc="([^"]+)"', page.read_text(encoding="utf-8")):
            assert not re.match(r"([a-z][a-z0-9+.-]*:|//)", src, re.I), (page.name, src)   # no other site
    chart = FRONT / "js" / "vendor" / "chart-4.4.4.umd.min.js"
    digest = "sha384-" + base64.b64encode(hashlib.sha384(chart.read_bytes()).digest()).decode()
    for name in ("dashboard.html", "director/index.html"):
        assert f'<script src="/js/vendor/chart-4.4.4.umd.min.js" integrity="{digest}"></script>' in \
            (FRONT / name).read_text(encoding="utf-8"), name


def test_pages_open_as_in_the_hotel_system():
    """Opening another page: the menu and top bar stay still and the menu stays scrolled where it was;
    the page's content shows at once instead of waiting for its data. Nothing fades (owner's choice)."""
    css = (FRONT / "css" / "style.css").read_text(encoding="utf-8")
    assert "@view-transition" not in css and "page-in" not in css and "content-in" not in css
    assert "visibility: hidden" not in css.split("/* Opening another page, as in the hotel system")[1].split("@keyframes page-loading")[0]
    js = (FRONT / "js" / "app.js").read_text(encoding="utf-8")
    assert "keepMenuScroll(App.$(\".sidebar .nav\", shell));" in js.split("function renderShell")[1]


def test_the_pages_own_data_goes_before_counters_and_checks():
    """The server answers a few requests at a time: the menu counters, the manager's prompts and the
    once-a-minute login check wait until the page's own data has arrived."""
    js = (FRONT / "js" / "app.js").read_text(encoding="utf-8")
    opened = js.split("const whenOpened = () => {")[1].split("\n    };")[0]
    for call in ("App.refreshCounts", "managerPrompts", "App.refreshCheckCount"):
        assert f"App.afterPageData({call})" in opened, call
    assert "App.afterPageData(() => ask()" in js


def test_data_asked_for_at_the_same_moment_goes_as_one_request():
    """GETs asked for together go to /api/batch; the service worker keeps each part under its own
    address with the same never-kept list (private figures never stay on the device)."""
    js = (FRONT / "js" / "app.js").read_text(encoding="utf-8")
    assert 'method === "GET" && !ON_ITS_OWN.test(url) ? await together(url, init)' in js
    assert '"/api/batch?"' in js and "BUNDLE_MAX = 12" in js
    sw = (FRONT / "sw.js").read_text(encoding="utf-8")
    assert 'url.pathname === "/api/batch") return event.respondWith(together(request, 8000))' in sw
    kept = sw.split("async function together(")[1].split("\nself.addEventListener")[0]
    assert "!NOT_KEPT.test(pathOf(address))" in kept and "caches.delete(API)" in kept
    for private in ("salaries", "capital", "users", "audit", "director", "time"):
        assert private in sw.split("const NOT_KEPT = ")[1].split("\n")[0], private


def test_the_start_up_info_is_fetched_before_the_first_page_opens():
    """Opening the site or signing in: who is logged in, the settings and the clock in one request,
    kept so the first page draws at once. The sign-in page keeps the server awake meanwhile."""
    login_js = (FRONT / "js" / "pages" / "login.js").read_text(encoding="utf-8")
    finish = login_js.split("async function finish(user) {")[1].split("\n  }")[0]
    assert finish.index("App.fetchStart()") < finish.index("location.href")
    assert "const wake = () =>" in login_js
    assert "App.fetchStart()" in (FRONT / "js" / "pages" / "index.js").read_text(encoding="utf-8")


def test_the_secret_scan_skips_only_made_up_values_in_tests():
    """.gitleaksignore lists findings the weekly secret scan may skip (commit:file:rule:line).
    Only test files belong there: a secret found in the app itself must fail the scan."""
    lines = (FRONT.parents[1] / ".gitleaksignore").read_text(encoding="utf-8").splitlines()
    skipped = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    assert skipped
    for entry in skipped:
        commit, path, rule, line = entry.split(":")
        assert re.fullmatch(r"[0-9a-f]{40}", commit) and line.isdigit() and rule, entry
        assert path.startswith("petrol_station/tests/test_") and path.endswith(".py"), entry
