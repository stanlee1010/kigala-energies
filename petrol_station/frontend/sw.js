/* ==========================================================================
   Service worker: opens pages at once and keeps the station system usable on a slow or
   missing connection.
   - Pages, styles, scripts and images: shown from the copy saved on this device, so opening a
     page never waits for the network. Every reply from the server says which version of the
     site it runs (X-App-Version); when that changes, all saved copies are fetched again in the
     background and the next page opened uses them.
   - Data (GET /api/...): fetched fresh when possible; the last copy is shown offline.
     The copy is deleted when the person logs out. Data asked for together (GET /api/batch, see
     app.js) is kept address by address, as if each had been asked for on its own.
   - Saves are never handled here: the page keeps them in its outbox (see app.js).
   Works on HTTPS (and on localhost); browsers do not allow it on plain http://<ip>.
   ========================================================================== */
const VERSION = "v5";   // v5: drops API copies saved before the security fixes (salaries, users, audit...)
const API = `api-${VERSION}`;
const META = `meta-${VERSION}`;   // which saved copy of the site is in use, and its version
// Every page of the system, so each opens at once even the first time (tests/test_site_basics.py
// checks that new pages are added here).
const PRECACHE = [
  "/login.html", "/change-password.html", "/404.html", "/privacy.html", "/index.html", "/dashboard.html", "/messages.html",
  "/staff/index.html", "/staff/records.html", "/staff/refill.html", "/staff/salary.html",
  "/manager/alerts.html", "/manager/salaries.html", "/manager/government.html", "/manager/audit.html", "/manager/capital.html", "/manager/expenses.html",
  "/manager/prices.html", "/manager/pumps.html", "/manager/refills.html", "/manager/reports.html",
  "/manager/settings.html", "/manager/shifts.html", "/manager/staff.html", "/manager/stock.html",
  "/director/index.html", "/director/managers.html", "/director/stations.html", "/director/oversight.html",
  "/css/style.css", "/css/forms.css", "/css/dashboard.css",
  "/js/app.js", "/js/validation.js", "/js/dashboard.js", "/js/vendor/chart-4.4.4.umd.min.js",
  "/js/pages/login.js", "/js/pages/change-password.js", "/js/pages/index.js", "/js/pages/messages.js",
  "/js/pages/staff-shift.js", "/js/pages/staff-records.js", "/js/pages/staff-refill.js", "/js/pages/staff-salary.js",
  "/js/pages/manager-salaries.js", "/js/pages/manager-government.js",
  "/js/pages/manager-alerts.js", "/js/pages/manager-audit.js", "/js/pages/manager-capital.js",
  "/js/pages/manager-expenses.js", "/js/pages/manager-prices.js", "/js/pages/manager-pumps.js",
  "/js/pages/manager-refills.js", "/js/pages/manager-reports.js", "/js/pages/manager-settings.js",
  "/js/pages/manager-shifts.js", "/js/pages/manager-staff.js", "/js/pages/manager-stock.js",
  "/js/pages/director-dashboard.js", "/js/pages/director-managers.js", "/js/pages/director-stations.js", "/js/pages/director-oversight.js",
  "/speculation-rules.json",
  "/img/logo.png", "/img/logo-mark.png", "/img/login-bg.png", "/img/favicon.png",
  "/manifest.webmanifest", "/img/icon-192.png", "/img/icon-512.png", "/img/apple-touch-icon.png",
];

/* ------------------------------------------------- which copy is in use */
let meta = null;   // { shell: cache name, version: site version }
async function getMeta() {
  if (meta) return meta;
  const saved = await (await caches.open(META)).match("/__meta");
  meta = saved ? await saved.json() : { shell: null, version: null };
  return meta;
}
async function setMeta(value) {
  meta = value;
  await (await caches.open(META)).put("/__meta", new Response(JSON.stringify(value)));
}

const pathOf = (url) => { const u = new URL(url, self.location.origin); return u.pathname; };

/** Save fresh copies of these files into a new cache (a file that cannot be fetched keeps its old copy). */
async function fillShell(urls, old) {
  const name = `shell-${Date.now()}`;
  const cache = await caches.open(name);
  let version = null;
  await Promise.all(urls.map(async (url) => {
    try {
      const response = await fetch(url, { cache: "no-store", credentials: "same-origin" });
      if (response.ok && !response.redirected) {
        version = version || response.headers.get("X-App-Version");
        await cache.put(url, response);
        return;
      }
    } catch (e) { /* offline: keep the old copy below */ }
    const previous = old && await old.match(url);
    if (previous) await cache.put(url, previous);
  }));
  return { name, version };
}

let updating = null;
/** The server runs a newer version of the site: fetch every saved file again, then switch over. */
function checkVersion(version) {
  if (!version || updating) return;
  updating = (async () => {
    const current = await getMeta();
    if (current.version === version) return;
    const old = current.shell ? await caches.open(current.shell) : null;
    const saved = old ? (await old.keys()).map((r) => pathOf(r.url)) : [];
    const fresh = await fillShell([...new Set([...PRECACHE, ...saved])], old);
    await setMeta({ shell: fresh.name, version: fresh.version || version });
    if (current.shell) await caches.delete(current.shell);
  })().catch(() => null).finally(() => { updating = null; });
}

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const fresh = await fillShell(PRECACHE, null);
    await setMeta({ shell: fresh.name, version: fresh.version });
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    const { shell } = await getMeta();
    const keep = new Set([shell, API, META]);
    await Promise.all((await caches.keys()).filter((k) => !keep.has(k)).map((k) => caches.delete(k)));
    await self.clients.claim();
  })());
});

self.addEventListener("message", (event) => {
  if (event.data === "clear-data") event.waitUntil(caches.delete(API));   // on log out
});

/* --------------------------------------------- pages, styles, scripts, images */
async function savedFirst(request) {
  const { shell } = await getMeta();
  const cache = shell ? await caches.open(shell) : null;
  // Copies are saved under their address without "?..." (see fillShell and below), so the exact address
  // finds them. (Never { ignoreSearch: true }: the browser then reads every saved file, ~0.2 s per file.)
  const saved = cache && await cache.match(pathOf(request.url));
  if (saved) return saved;
  try {
    const response = await fetch(request);
    checkVersion(response.headers.get("X-App-Version"));
    if (cache && response.ok && response.type === "basic" && !response.redirected) {
      await cache.put(pathOf(request.url), response.clone());
    }
    return response;
  } catch (err) {
    return (cache && await cache.match("/404.html")) || Response.error();
  }
}

/* ----------------------------------------------------------------- data */
const timeout = (ms) => new Promise((resolve, reject) => setTimeout(() => reject(new Error("timeout")), ms));

async function networkFirst(request, ms) {
  const cache = await caches.open(API);
  try {
    const response = await Promise.race([fetch(request), timeout(ms)]);
    checkVersion(response.headers.get("X-App-Version"));
    // Logged out or the session ran out: copies saved during it must not stay readable on this
    // device (a shared computer or phone). Security audit S-06.
    if (response.status === 401) { await caches.delete(API); return response; }
    if (response.ok && response.type === "basic") {
      // Keep the time it was saved, so the page can say how old an offline copy is.
      const headers = new Headers(response.headers);
      headers.set("X-Saved-At", new Date().toISOString());
      const body = await response.clone().blob();
      cache.put(request, new Response(body, { status: response.status, statusText: response.statusText, headers }));
    }
    return response;
  } catch (err) {
    const saved = await cache.match(request);
    if (saved) {
      const headers = new Headers(saved.headers);
      headers.set("X-Offline-Copy", saved.headers.get("X-Saved-At") || "");
      return new Response(await saved.blob(), { status: saved.status, headers });
    }
    return new Response(JSON.stringify({ error: "No internet connection.", offline: true }),
      { status: 503, headers: { "Content-Type": "application/json" } });
  }
}

// Files, training and the clock are never kept: an old saved time would make the clock wrong.
// Private figures are never left on the device either: salaries, capital/profit, staff details,
// the audit log, government payments and the director's all-station figures (audit S-06).
const NOT_KEPT = /^\/api\/(attachments|reports|demo|time|salaries|salary-advances|staff\/my-salary|capital|users|audit|government-payments|director)/;

/* Data asked for together (one request, see app.js): each part is kept and found again under its own
   address, exactly as networkFirst does for data asked for alone, so the private figures above are
   never kept, and a page shows the same offline copies whichever way it asked. */
async function together(request, ms) {
  const cache = await caches.open(API);
  const addresses = new URL(request.url).searchParams.getAll("p");
  const keyOf = (address) => new URL(address, self.location.origin).href;
  const kept = (address) => !NOT_KEPT.test(pathOf(address));
  try {
    const response = await Promise.race([fetch(request), timeout(ms)]);
    checkVersion(response.headers.get("X-App-Version"));
    const payload = response.ok ? await response.clone().json().catch(() => null) : null;
    const results = payload && Array.isArray(payload.results) ? payload.results : [];
    // A part that says "log in again" ends every saved copy, as in networkFirst (audit S-06).
    if (results.some((r) => r && r.status === 401)) { await caches.delete(API); return response; }
    const savedAt = new Date().toISOString();
    results.forEach((r, i) => {
      if (r && r.status === 200 && addresses[i] && kept(addresses[i])) {
        cache.put(keyOf(addresses[i]), new Response(JSON.stringify(r.body),
          { headers: { "Content-Type": "application/json", "X-Saved-At": savedAt } }));
      }
    });
    return response;
  } catch (err) {
    // No connection: every part from its own saved copy, the others say so (as networkFirst).
    const results = await Promise.all(addresses.map(async (address) => {
      const saved = kept(address) && await cache.match(keyOf(address), { ignoreVary: true });
      if (!saved) return { status: 503, body: { error: "No internet connection.", offline: true } };
      return { status: saved.status, body: await saved.json().catch(() => null), offline: saved.headers.get("X-Saved-At") || "" };
    }));
    return new Response(JSON.stringify({ results }), { headers: { "Content-Type": "application/json" } });
  }
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin || url.pathname === "/healthz") return;
  if (url.pathname.startsWith("/api/")) {
    if (url.pathname === "/api/batch") return event.respondWith(together(request, 8000));
    if (NOT_KEPT.test(url.pathname)) return;
    event.respondWith(networkFirst(request, 8000));
  } else {
    event.respondWith(savedFirst(request));
  }
});
