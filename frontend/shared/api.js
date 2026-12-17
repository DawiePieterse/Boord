// Shared API helpers used by the field, packhouse and admin views.
// Everything is served from the same origin as the backend, so API_BASE is relative.
const API_BASE = "";

const Boord = {
  // Bump on every deploy that touches frontend code. Shown in each screen's
  // header so it's obvious at a glance whether a device's cached copy is
  // actually up to date - especially useful given the service workers'
  // cache-first strategy (see field/packhouse/admin service-worker.js).
  // Reset to 2.0 on 2026-08-26 for the Boord rename and clean reinstall.
  VERSION: "3.75",

  getDeviceId() { return localStorage.getItem("boord_device_id"); },
  // Re-pointing a tablet at a different device slot has to drop the picking
  // slip in progress. A slip is minted from the device id
  // (device-01-20260830132301), so one left over from the previous identity
  // makes every crate captured next carry a slip that names a station this
  // tablet is no longer standing at - and the lot then arrives at the pack
  // house filed under the wrong one. Crates already saved keep their own
  // slip and still sync; only the next one starts fresh.
  setDeviceId(id) {
    if (localStorage.getItem("boord_device_id") !== id) {
      localStorage.removeItem("boord_current_slip");
    }
    localStorage.setItem("boord_device_id", id);
  },
  clearDeviceId() { localStorage.removeItem("boord_device_id"); },

  getLastReceivedBy() { return localStorage.getItem("boord_last_received_by") || ""; },
  setLastReceivedBy(name) { localStorage.setItem("boord_last_received_by", name); },

  // A device whose WiFi is up but that cannot actually reach the farm server
  // gets no error from fetch() - the request just hangs until the OS gives up,
  // which can be minutes. Every request is therefore given a deadline, and a
  // blown deadline is reported as a normal network failure so callers fall
  // back to cached data instead of waiting.
  NETWORK_TIMEOUT_MS: 8000,
  // File transfers are legitimately slow; they opt into a longer deadline.
  UPLOAD_TIMEOUT_MS: 120000,

  async _fetchWithTimeout(url, options = {}, timeoutMs) {
    const limit = timeoutMs || Boord.NETWORK_TIMEOUT_MS;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), limit);
    try {
      return await fetch(url, { ...options, signal: controller.signal });
    } finally {
      clearTimeout(timer);
    }
  },

  // True when a request failed because the server could not be reached
  // (offline, unreachable, or timed out) rather than because it answered
  // with an error. Screens use this to tell "no connection" apart from
  // "rejected" - e.g. the device setup screen must not wipe a saved device
  // id just because the server is unreachable.
  isNetworkError(e) {
    return e instanceof TypeError || (!!e && (e.name === "AbortError" || e.name === "TimeoutError"));
  },

  // Anything from the server that is interpolated into innerHTML goes through
  // here - names, slip numbers, notes, error text. They are typed by people
  // (or quoted back from an imported spreadsheet), and a stray "<" or quote
  // otherwise becomes markup: at best it silently eats the rest of the line,
  // at worst it runs. Safe inside attribute values as well as text.
  escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  },

  // FastAPI's "detail" in words. Most rejections carry a plain sentence, but
  // a request that fails validation (422) carries a LIST of problems, each
  // {loc: ["body", "weight_kg"], msg: "Input should be a valid number"}.
  // Shown raw, that is a lump of JSON in a toast that a picker in an orchard
  // cannot act on, so only the first problem is shown, named by its field.
  // Returns null for anything it does not recognise, so callers fall back.
  _detailText(detail) {
    if (typeof detail === "string") return detail;
    if (!Array.isArray(detail) || !detail.length) return null;
    const first = detail[0];
    if (typeof first === "string") return first;
    if (!first || typeof first.msg !== "string" || !first.msg) return null;
    const loc = Array.isArray(first.loc) ? first.loc : [];
    const field = loc.length ? loc[loc.length - 1] : null;
    // "body" or a list index on its own names nothing a person would recognise.
    if (typeof field === "string" && !["body", "query", "path"].includes(field)) {
      return `${field.replace(/_/g, " ")}: ${first.msg}`;
    }
    return first.msg;
  },

  // The human-readable half of a server rejection. api() attaches FastAPI's
  // JSON "detail" (or the raw body) as e.detail, so showing e.message raw
  // would hand the user a status code and a lump of JSON. Errors that did
  // not come from api() are still parsed out of `${status} ${body}` if they
  // are shaped that way, and otherwise shown whole.
  errorDetail(e, fallback = "Something went wrong") {
    if (e && typeof e.detail === "string") {
      // An older caller (or a body api() could not parse) may still hand over
      // the raw JSON text; read it rather than showing it.
      try {
        const text = Boord._detailText(JSON.parse(e.detail).detail);
        if (text) return text;
      } catch (_) { /* plain text - shown as it is */ }
      return e.detail.trim() || fallback;
    }
    if (e && e.detail != null) {
      const text = Boord._detailText(e.detail);
      if (text) return text;
    }
    // Read .message directly rather than `e.message || e`: an Error with an
    // empty message would otherwise stringify to the bare word "Error" and
    // that would win over the caller's fallback.
    const raw = e && typeof e.message === "string" ? e.message : String(e || "");
    const body = raw.replace(/^\d{3}\s*/, "");
    try {
      const parsed = JSON.parse(body);
      const text = parsed ? Boord._detailText(parsed.detail) : null;
      if (text) return text;
      // JSON, but not a shape we know: never show it raw.
      return fallback;
    } catch (_) { /* not JSON - fall through to the raw text */ }
    return body.trim() || fallback;
  },

  // True when the server actively refused this request rather than failing to
  // answer it. There are no credentials to refuse any more - a 403 from the
  // Admin app means it was reached from an address that is not the server
  // console or the tailnet (backend/security.py).
  isAuthError(e) {
    const status = e && e.status;
    return status === 401 || status === 403;
  },

  // Goes through api() like every other request, so it gets the same
  // deadline and offline-banner bookkeeping. Any rejection - a 404 for an
  // id the server has never heard of included - reads as "Unknown device id".
  async fetchDeviceConfig(deviceId) {
    let config;
    try {
      config = await Boord.api(`/api/devices/${encodeURIComponent(deviceId)}`);
    } catch (e) {
      if (Boord.isNetworkError(e)) throw e;
      const err = new Error("Unknown device id");
      err.status = e.status;
      throw err;
    }
    localStorage.setItem("boord_device_config", JSON.stringify(config));
    return config;
  },

  // The device config a Field or Receiving screen runs under. A device this
  // browser has already set up keeps working from its cached config forever;
  // only a never-seen device needs the server, and only that case may bounce
  // the user to setup - an unreachable server must never be mistaken for an
  // unknown device. `onFresh(config)` runs only when the server answered, so
  // the screen can redraw whatever depends on it. Resolves to null when there
  // is no config to run under (redirecting, or offline with nothing cached).
  async resolveDeviceConfig(deviceId, cachedConfig, onFresh) {
    try {
      const config = await Boord.fetchDeviceConfig(deviceId);
      if (onFresh) onFresh(config);
      return config;
    } catch (e) {
      if (Boord.isNetworkError(e)) {
        if (cachedConfig) return cachedConfig;
        Boord.toast("No connection - cannot set up this device yet");
        return null;
      }
      if (cachedConfig) return cachedConfig; // server says unknown, but we've run before
      location.href = "../";
      return null;
    }
  },

  // Reads a cached JSON blob, tolerating a missing or corrupted entry.
  getCachedJSON(key) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : null;
    } catch (e) {
      localStorage.removeItem(key);
      return null;
    }
  },

  // Fetch a list or setting and keep a copy on the device, or - when that
  // fails for any reason - hand back the copy kept last time. Resolves to
  // {data, cached}: `cached` true means `data` is the saved copy (null if
  // nothing was ever saved) and the fetch did not succeed. Never rejects, so
  // a screen in a dead spot carries on with what it already has.
  async cachedLoad(key, fetchFn) {
    try {
      const data = await fetchFn();
      if (data != null) {
        try {
          localStorage.setItem(key, JSON.stringify(data));
        } catch (e) { /* out of quota - the live data still renders */ }
      }
      return { data, cached: false };
    } catch (e) {
      return { data: Boord.getCachedJSON(key), cached: true };
    }
  },

  // The config saved the last time this device successfully reached the
  // server. Screens paint from this immediately so a device that has been set
  // up before never has to wait on the network to become usable.
  getCachedDeviceConfig(deviceId) {
    const config = Boord.getCachedJSON("boord_device_config");
    return config && config.id === deviceId ? config : null;
  },

  // No auth option: Boord has no accounts. Whether a caller may see admin
  // data is decided by the network its request arrives on, server-side, and
  // there is nothing for the browser to attach.
  async api(path, { method = "GET", body, isForm = false, timeoutMs } = {}) {
    const headers = {};
    let payload = body;
    if (body && !isForm) {
      headers["Content-Type"] = "application/json";
      payload = JSON.stringify(body);
    }
    // The offline banner is kept here rather than at every call site: a
    // request that never got an answer means the server is unreachable, and
    // any answer at all - an error status included - means it is not.
    let res;
    try {
      res = await Boord._fetchWithTimeout(
        `${API_BASE}${path}`, { method, headers, body: payload }, timeoutMs);
    } catch (e) {
      if (Boord.isNetworkError(e)) Boord.setOffline(true);
      throw e;
    }
    Boord.setOffline(false);
    // 401 means one thing only: this device reached Admin from the internet
    // (the Cloudflare Tunnel) and is not signed in, or its sign-in was
    // removed in Settings > Devices. The Admin shell is cached, so without
    // this it would open as usual and then fail every request with no way
    // forward. Everywhere else the server still answers 403, which is not
    // something a sign-in page can fix. Admin only: a capture screen must
    // never be navigated away from under a picker's hands.
    if (res.status === 401 && location.pathname.startsWith("/admin")) {
      location.replace("/login/");
    }
    if (!res.ok) {
      const text = await res.text().catch(() => "");
      // e.status and e.detail carry the rejection in usable form; the
      // message keeps the `${status} ${body}` shape for logs and old callers.
      const err = new Error(`${res.status} ${text}`);
      err.status = res.status;
      err.detail = text;
      try {
        const parsed = JSON.parse(text);
        const detail = parsed ? Boord._detailText(parsed.detail) : null;
        if (detail) err.detail = detail;
      } catch (_) { /* not JSON - the body text is the detail */ }
      throw err;
    }
    const contentType = res.headers.get("content-type") || "";
    if (contentType.includes("application/json")) return res.json();
    return res.blob();
  },

  // The server records every timestamp in UTC, but SQLite hands them back
  // without a timezone marker, so they reach the browser looking like
  // "2026-08-08T13:46:21". JavaScript reads a bare date-time string as LOCAL
  // time, which meant every screen printed UTC digits as if they were farm
  // time (two hours slow in SAST). parseServerDate pins a naive string to UTC
  // first; the fmt* helpers then render it in the device's own timezone.
  // Always format server timestamps through these - never new Date(x) directly.
  parseServerDate(value) {
    if (value === null || value === undefined || value === "") return null;
    if (value instanceof Date) return isNaN(value.getTime()) ? null : value;
    let s = String(value).trim();
    // A bare "YYYY-MM-DD" is a calendar date, not an instant, so it is left
    // as-is; only strings carrying a time-of-day need the UTC marker.
    if (/\d{1,2}:\d{2}/.test(s)) {
      s = s.replace(" ", "T");
      if (!/(Z|[+-]\d{2}:?\d{2})$/.test(s)) s += "Z";
    }
    const d = new Date(s);
    return isNaN(d.getTime()) ? null : d;
  },

  // Every date, time, rand amount and weight a person reads goes through the
  // fmt* helpers below, all pinned to en-ZA. Left to the device, the same
  // number came out three ways: a tablet set to US English showed 1:46:21 PM,
  // the admin PC showed 13:46:21, and a phone showed 08/08/2026 - which in
  // South Africa reads as the 8th of August but in the US as the 8th of
  // anything. A wage slip that reads differently on two screens is a dispute
  // at the packhouse door, so everything reads the way a South African writes
  // it: 24-hour time, day before month, "R 1 234,50". Times drop the seconds;
  // nobody needs them, and they make a crate list harder to scan.
  //
  // Exports (CSV/XLSX), values sent to the server and values put into input
  // fields must NOT use these: those are read by machines, which want
  // "1234.50", not "1 234,50".
  _dateOnly(value) {
    // A bare "YYYY-MM-DD" is a calendar date. new Date() would read it as UTC
    // midnight, which is the previous evening anywhere west of Greenwich, so
    // it is built from its parts in local time instead.
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value == null ? "" : value).trim());
    return m ? new Date(+m[1], +m[2] - 1, +m[3]) : Boord.parseServerDate(value);
  },

  fmtDateTime(value, fallback = "") {
    const d = Boord.parseServerDate(value);
    return d ? d.toLocaleString("en-ZA", {
      day: "numeric", month: "short", year: "numeric",
      hour: "2-digit", minute: "2-digit", hour12: false,
    }) : fallback;
  },

  fmtDate(value, fallback = "") {
    const d = Boord._dateOnly(value);
    return d ? d.toLocaleDateString("en-ZA", { day: "numeric", month: "short", year: "numeric" }) : fallback;
  },

  fmtTime(value, fallback = "") {
    const d = Boord.parseServerDate(value);
    return d ? d.toLocaleTimeString("en-ZA", { hour: "2-digit", minute: "2-digit", hour12: false }) : fallback;
  },

  // A plain number for a table column already headed "Kg" or "Hours".
  fmtNum(n, maxDigits = 1) {
    const v = Number(n);
    if (!isFinite(v)) return "-";
    return v.toLocaleString("en-ZA", { maximumFractionDigits: maxDigits });
  },

  fmtRand(n) {
    const v = Number(n);
    if (!isFinite(v)) return "-";
    return "R " + v.toLocaleString("en-ZA", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  },

  fmtKg(n) {
    return Boord.fmtNum(n, 1) + " kg";
  },

  // "Today" as the farm sees it, formatted for a date input. toISOString()
  // would give the UTC date, which is still yesterday between midnight and
  // 02:00 local - early enough to matter once picking starts before dawn.
  localDateStr(d = new Date()) {
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  },

  // Maps backend/weather.py's fixed condition strings to a Font Awesome
  // icon class - update both places together if a new condition is added.
  weatherIcon(condition) {
    const icons = {
      "Clear": "fa-sun",
      "Partly Cloudy": "fa-cloud-sun",
      "Overcast": "fa-cloud",
      "Cloudy": "fa-cloud",
      "Foggy": "fa-smog",
      "Drizzle": "fa-cloud-rain",
      "Rain": "fa-cloud-rain",
      "Heavy Rain": "fa-cloud-showers-heavy",
      "Showers": "fa-cloud-rain",
      "Heavy Showers": "fa-cloud-showers-heavy",
      "Snow": "fa-snowflake",
      "Heavy Snow": "fa-snowflake",
      "Storm": "fa-bolt",
    };
    return icons[condition] || "fa-cloud";
  },

  // Slim amber banner pinned under the header telling the user the screen is
  // offline. Wired to the browser's online/offline events, and api() also
  // flips it from every request's result: navigator.onLine only reflects the
  // radio, not whether the farm server is actually reachable (WiFi up +
  // server unreachable is the common case).
  //
  // serverMessage, when given, is shown instead while the phone does have a
  // network (navigator.onLine) but the server still doesn't answer. On a phone
  // that reaches Boord over Tailscale that is nearly always Tailscale asleep:
  // Android stops it to save battery, and the screen then says "offline" with
  // full Wi-Fi bars, which looks like the app is broken (Boord Packhouse 0.91
  // tells the two apart the same way). Screens on the farm LAN without
  // Tailscale (the field tablets) leave it out and keep the one message.
  offlineBanner(message, serverMessage) {
    let el = document.getElementById("boord-offline-banner");
    if (!el) {
      el = document.createElement("div");
      el.id = "boord-offline-banner";
      el.className = "offline-banner hidden";
      const header = document.querySelector(".boord-header");
      if (header && header.parentNode) header.parentNode.insertBefore(el, header.nextSibling);
      else document.body.prepend(el);
    }
    Boord._offlineMessages = { network: message, server: serverMessage || message };
    Boord._renderOfflineBanner();
    window.addEventListener("offline", () => { Boord.setOffline(true); Boord._renderOfflineBanner(); });
    window.addEventListener("online", () => { Boord.setOffline(false); Boord._renderOfflineBanner(); });
    if (!navigator.onLine) Boord._offline = true;
    // Reflect state already set by requests that ran before this call.
    el.classList.toggle("hidden", !Boord._offline);
  },

  // The banner's text for why it is offline right now: no network at all, or
  // a network but no server. Redrawn on every flip, since the reason can
  // change while the banner stays up.
  _renderOfflineBanner() {
    const el = document.getElementById("boord-offline-banner");
    const msgs = Boord._offlineMessages;
    if (!el || !msgs) return;
    const text = navigator.onLine ? msgs.server : msgs.network;
    el.innerHTML = `<i class="fa-solid fa-wifi"></i> ${Boord.escapeHtml(text)}`;
  },

  setOffline(isOffline) {
    const val = !!isOffline;
    if (Boord._offline === val) return; // only react to actual flips
    Boord._offline = val;
    const el = document.getElementById("boord-offline-banner");
    if (el) el.classList.toggle("hidden", !val);
    Boord._renderOfflineBanner();
    if (typeof Boord.onOfflineChange === "function") Boord.onOfflineChange(val);
  },

  isOffline() { return !!Boord._offline; },

  // Screens can set this to react to offline flips (e.g. recolor a status pill).
  onOfflineChange: null,

  // Start a screen, and make sure a failure in its first moments is visible
  // rather than a white page.
  //
  // Every screen's init() opens by reaching for elements out of its own
  // index.html. If a device ends up with one release's HTML and another's
  // JavaScript - which a service worker CAN do, by revalidating the two files
  // at different moments - that lookup returns null, init() throws, and the
  // screen paints nothing at all. That happened on 2026-09-04: the Admin app
  // went blank on a farm server, and from the outside it looked exactly like
  // the server was down.
  //
  // A blank screen is the worst possible presentation of this, because it
  // gives whoever is standing there nothing to act on. So: catch it, say what
  // it is in words a picker or an admin can use, and offer the one button
  // that actually fixes it.
  boot(init) {
    try {
      Promise.resolve(init()).catch(Boord._bootFailed);
    } catch (e) {
      Boord._bootFailed(e);
    }
  },

  _bootFailed(error) {
    console.error("Boord: this screen failed to start", error);
    // Built with inline styles and no classes on purpose. The stylesheet is
    // one of the files that may be stale or missing, so this has to look
    // right without it.
    const panel = document.createElement("div");
    panel.setAttribute("style", [
      "position:fixed", "inset:0", "z-index:99999",
      "background:#f1f5f9", "color:#0f172a",
      "font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif",
      "display:flex", "align-items:center", "justify-content:center",
      "padding:24px", "text-align:center",
    ].join(";"));
    panel.innerHTML = `
      <div style="max-width:26rem">
        <div style="font-size:20px;font-weight:700;margin-bottom:12px">
          This device is running an old copy
        </div>
        <div style="margin-bottom:20px">
          The app on this phone or PC does not match the farm server, so this
          screen could not start. Nothing has been lost, and nothing is wrong
          with the server - this device just needs to fetch the new version.
        </div>
        <button id="boord-boot-reload" style="
          background:#0A2F6B;color:#fff;border:0;border-radius:10px;
          padding:14px 22px;font-size:16px;font-weight:600;cursor:pointer">
          Update this device
        </button>
        <div style="margin-top:16px;font-size:13px;color:#475569">
          If this keeps happening, close the app completely and open it again.
        </div>
      </div>`;
    document.body.appendChild(panel);
    panel.querySelector("#boord-boot-reload")
      .addEventListener("click", () => Boord._reinstall());
  },

  // Throw away everything this device has cached for the app and load it
  // fresh. Deliberately more than location.reload(): a reload is answered by
  // the very service worker whose cache is the problem, which is why "just
  // refresh the page" does not clear this and people end up clearing site
  // data by hand.
  async _reinstall() {
    try {
      if ("serviceWorker" in navigator) {
        const registrations = await navigator.serviceWorker.getRegistrations();
        await Promise.all(registrations.map((r) => r.unregister()));
      }
      if (window.caches) {
        const keys = await caches.keys();
        await Promise.all(keys.map((k) => caches.delete(k)));
      }
    } catch (e) {
      // Nothing useful to do - reload anyway, it may be enough on its own.
      console.error("Boord: could not clear the cache", e);
    }
    location.reload();
  },

  // A toast is the only thing most rejections ever show, so it must last
  // long enough to read. A flat 2.2 s was fine for "Saved" and gone before
  // anyone got halfway through "That worker is not registered at this
  // station", so it stays up longer the more it says, capped at 6 s so a long
  // one does not sit over the keypad. role="status" makes a screen reader
  // announce it without stealing focus from what the user is doing.
  toast(message) {
    let el = document.getElementById("boord-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "boord-toast";
      el.className = "toast";
      el.setAttribute("role", "status");
      el.setAttribute("aria-live", "polite");
      document.body.appendChild(el);
    }
    const text = String(message == null ? "" : message);
    el.textContent = text;
    el.classList.add("show");
    clearTimeout(el._timer);
    const ms = Math.min(6000, 2200 + 40 * text.length);
    el._timer = setTimeout(() => el.classList.remove("show"), ms);
  },

  // Short synthesized tones (no audio files needed, works fully offline).
  // Two distinct patterns so a worker can tell them apart by ear:
  // a single beep for a QR match, a two-note rising chime for a saved crate.
  _tone(frequency, duration, delay = 0) {
    try {
      const ctx = Boord._audioCtx || (Boord._audioCtx = new (window.AudioContext || window.webkitAudioContext)());
      if (ctx.state === "suspended") ctx.resume();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = frequency;
      const startAt = ctx.currentTime + delay;
      gain.gain.setValueAtTime(0.2, startAt);
      gain.gain.exponentialRampToValueAtTime(0.001, startAt + duration);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(startAt);
      osc.stop(startAt + duration);
    } catch (e) { /* audio isn't critical - never block the capture flow on it */ }
  },
  beepScanned() { Boord._tone(880, 0.12); },
  beepSaved() { Boord._tone(660, 0.09); Boord._tone(988, 0.14, 0.1); },

  // The year a season starting on month/day (1-based month) is in on date `d`:
  // if `d` is on or after this year's anchor it is this year's season,
  // otherwise last year's. A season is labelled by the year it starts in.
  seasonYearFor(month, day, d = new Date()) {
    const m = parseInt(month, 10) || 1;
    const dy = parseInt(day, 10) || 1;
    const anchorThisYear = new Date(d.getFullYear(), m - 1, dy);
    return d >= anchorThisYear ? d.getFullYear() : d.getFullYear() - 1;
  },

  // The ISO 8601 week `d` falls in (farm-local): its number, and its Monday
  // and Sunday. Week 1 is the week holding the year's first Thursday, so the
  // number is counted from the Thursday of d's own week; the first days of
  // January can belong to week 52 or 53, and the last of December to week 1.
  // Counted in UTC from the local calendar date so a daylight-saving hour
  // can never shift a day.
  isoWeek(d = new Date()) {
    const dow = (d.getDay() + 6) % 7; // Monday 0 ... Sunday 6
    const start = new Date(d.getFullYear(), d.getMonth(), d.getDate() - dow);
    const end = new Date(d.getFullYear(), d.getMonth(), d.getDate() - dow + 6);
    const thu = Date.UTC(d.getFullYear(), d.getMonth(), d.getDate() - dow + 3);
    const jan1 = Date.UTC(new Date(thu).getUTCFullYear(), 0, 1);
    return { week: Math.floor((thu - jan1) / 86400000 / 7) + 1, start, end };
  },

  // Wires a Today/Week/Season button group to a pair of date inputs: clicking
  // a button sets the inputs and highlights that button; editing a date input
  // directly clears the highlight since the selection no longer matches a preset.
  // `seasonAnchor()` returns {month, day} (1-based month) for the season start;
  // the Season preset then spans [anchor(year), anchor(year+1) - 1 day].
  bindDateRangePresets({ todayBtn, weekBtn, seasonBtn, startInput, endInput, seasonAnchor, onChange }) {
    const buttons = [todayBtn, weekBtn, seasonBtn];
    const setActive = (btn) => buttons.forEach((b) => b.classList.toggle("active", b === btn));
    const clearActive = () => buttons.forEach((b) => b.classList.remove("active"));

    todayBtn.addEventListener("click", () => {
      const t = Boord.localDateStr();
      startInput.value = t; endInput.value = t;
      setActive(todayBtn); if (onChange) onChange();
    });
    // The week is the ISO week today falls in, Monday to Sunday, the same
    // week the Planner and the pack house's date codes count in: the office
    // talks about "week 47", not "the last seven days". Sunday may still be
    // ahead; those days simply have nothing yet. The button carries the
    // week's number, set again on each click so a screen left open over a
    // Sunday night doesn't go on naming last week.
    const nameWeek = () => { weekBtn.textContent = "Week " + Boord.isoWeek().week; };
    weekBtn.addEventListener("click", () => {
      const w = Boord.isoWeek();
      startInput.value = Boord.localDateStr(w.start); endInput.value = Boord.localDateStr(w.end);
      nameWeek();
      setActive(weekBtn); if (onChange) onChange();
    });
    nameWeek();
    seasonBtn.addEventListener("click", () => {
      const anchor = seasonAnchor ? seasonAnchor() : null;
      const month = anchor && anchor.month ? parseInt(anchor.month, 10) : 1;
      const day = anchor && anchor.day ? parseInt(anchor.day, 10) : 1;
      const year = Boord.seasonYearFor(month, day);
      const start = new Date(year, month - 1, day);
      const end = new Date(year + 1, month - 1, day);
      end.setDate(end.getDate() - 1);
      startInput.value = Boord.localDateStr(start);
      endInput.value = Boord.localDateStr(end);
      setActive(seasonBtn); if (onChange) onChange();
    });
    startInput.addEventListener("change", clearActive);
    endInput.addEventListener("change", clearActive);
    setActive(todayBtn); // screens all initialize inputs to "today"
  },

  // Where Boord Packhouse is, from wherever this page was opened. On the
  // farm's own domain each app has its own name (boord.<domain>,
  // packhouse.<domain>); on the tailnet it is this host on port 8060.
  packhouseUrl(path = "/") {
    const { protocol, hostname } = location;
    const host = hostname.startsWith("boord.") ? hostname.replace("boord.", "packhouse.") : `${hostname}:8060`;
    return `${protocol}//${host}${path}`;
  },

  downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  },

  uuid() {
    if (crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
      const r = (Math.random() * 16) | 0;
      const v = c === "x" ? r : (r & 0x3) | 0x8;
      return v.toString(16);
    });
  },
};
