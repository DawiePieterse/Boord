let deviceConfig = null;
let selectedLot = null;
let _lastRefreshed = null;
let _suppliersCache = [];

// Built from local data first, then enriched from the server - a device that
// cannot reach the server gets no error from fetch(), only a long wait, so
// nothing the receiver needs may sit behind a request. See the same note in
// field/app.js.
async function init() {
  document.getElementById("appVersion").textContent = `v${Boord.VERSION}`;
  const deviceId = Boord.getDeviceId();
  if (!deviceId) { location.href = "../"; return; }

  const cachedConfig = Boord.getCachedDeviceConfig(deviceId);
  if (cachedConfig) {
    deviceConfig = cachedConfig;
    document.getElementById("stationLabel").textContent = deviceConfig.station;
  }
  _suppliersCache = Boord.getCachedJSON("boord_cached_suppliers") || [];

  document.getElementById("refreshBtn").addEventListener("click", refresh);
  document.getElementById("cancelReceiveBtn").addEventListener("click", closeModal);
  document.getElementById("confirmReceiveBtn").addEventListener("click", confirmReceipt);
  document.getElementById("externalLotBtn").addEventListener("click", openExternalLotModal);
  document.getElementById("cancelExternalLotBtn").addEventListener("click", closeExternalLotModal);
  document.getElementById("confirmExternalLotBtn").addEventListener("click", confirmExternalLot);

  Boord.offlineBanner(
    "Offline - no Wi-Fi or data on this phone. Showing the last loaded queue; it will refresh when back in range",
    "Can't reach the Boord server, though this phone has Wi-Fi or data. Open Tailscale and check it says Connected. Showing the last loaded queue.",
  );
  Boord.onOfflineChange = (off) => {
    updateLastUpdatedLabel();
    if (!off) refresh(); // reconnected - get the real queue right away
  };
  LWPTR.attach(async () => {
    await loadSuppliers();
    await refresh();
  });

  // Name this pack house in the header - from cache first, like everything
  // else on this screen, so a gate device that starts up out of range still
  // says which pack house it belongs to rather than showing a blank line.
  renderPackhouseLabel();
  loadPackhouseLabel();

  // Show the queue and today's accepted slips this device already has
  // before touching the network.
  renderCachedQueue();
  renderCachedAccepted();
  setInterval(refresh, 30000);
  setInterval(updateLastUpdatedLabel, 10000);

  // Background from here; the screen is already usable.
  const config = await Boord.resolveDeviceConfig(deviceId, cachedConfig, (fresh) => {
    deviceConfig = fresh;
    document.getElementById("stationLabel").textContent = deviceConfig.station;
  });
  if (!config) return;
  await loadSuppliers();
  await refresh();
}

async function loadSuppliers() {
  const { data, cached } = await Boord.cachedLoad("boord_cached_suppliers", () => Boord.api("/api/suppliers"));
  if (!cached) _suppliersCache = data; // else keep the last known list
}

function renderPackhouseLabel() {
  const el = document.getElementById("packhouseLabel");
  if (!el) return;
  const s = Boord.getCachedJSON("boord_cached_settings");
  if (!s) return;
  const name = s.packhouse_name || "";
  el.textContent = s.packhouse_code ? `${name} · ${s.packhouse_code}` : name;
}

async function loadPackhouseLabel() {
  const { data, cached } = await Boord.cachedLoad("boord_cached_settings", () => Boord.api("/api/system-settings"));
  if (!cached && data) renderPackhouseLabel(); // else keep the cached name
}

const QUEUE_CACHE_KEY = "boord_cached_intransit";

async function refresh() {
  let lots = [];
  try {
    lots = await Boord.api("/api/lots/in-transit");
    localStorage.setItem(QUEUE_CACHE_KEY, JSON.stringify({ at: Date.now(), lots }));
  } catch (e) {
    if (!Boord.isNetworkError(e)) { Boord.toast("Could not reach server"); return; }
    // Server unreachable (api() has already raised the offline banner).
    // Fall back to the last queue we saw, so the receiver still knows which
    // loads are on their way in. Only useful on a cold load - if lots are
    // already on screen, leave them alone.
    if (!_lastRefreshed) renderCachedQueue();
    renderCachedAccepted();
    return;
  }
  renderQueue(lots);
  loadAccepted();
  _lastRefreshed = Date.now();
  updateLastUpdatedLabel();
}

// Today's accepted loads, newest first, so the receiver can see a load
// went through after it leaves the queue. Display only: offline it keeps
// whatever is on screen rather than erroring.
//
// Kept on the phone too, with the day it is for. Without that a receiving
// phone that lost the server and was closed and reopened came back with an
// empty "Recently accepted", as if the morning's loads had gone (seen on the
// farm, 17 Dec 2026, with Tailscale asleep on the phone). Yesterday's copy is
// never shown: the heading means today.
const ACCEPTED_CACHE_KEY = "boord_cached_accepted";

async function loadAccepted() {
  let lots;
  const today = Boord.localDateStr();
  try { lots = await Boord.api(`/api/lots/received?period_start=${today}&period_end=${today}`); } catch (e) { return; }
  try { localStorage.setItem(ACCEPTED_CACHE_KEY, JSON.stringify({ day: today, lots })); } catch (e) { /* full: screen still shows it */ }
  renderAccepted(lots);
}

function renderCachedAccepted() {
  const cached = Boord.getCachedJSON(ACCEPTED_CACHE_KEY);
  if (!cached || cached.day !== Boord.localDateStr() || !Array.isArray(cached.lots)) return;
  // Only fill an empty list: one already drawn from the server is as new.
  if (document.getElementById("acceptedList").children.length) return;
  renderAccepted(cached.lots);
}

function renderAccepted(lots) {
  document.getElementById("acceptedCount").textContent = `(${lots.length} slip${lots.length === 1 ? "" : "s"})`;
  document.getElementById("acceptedList").innerHTML = lots.map((lot) => `
    <div class="rounded-xl p-3 bg-white shadow flex justify-between items-center">
      <div>
        <div class="font-bold">${Boord.escapeHtml(lot.slip_number)}</div>
        <div class="text-sm text-slate-600">${lotSubtitleHtml(lot)}</div>
      </div>
      <div class="text-right shrink-0 pl-2">
        <div class="font-semibold whitespace-nowrap">${sentCrates(lot)} crates - ${Boord.fmtKg(lot.total_kg)}</div>
        <div class="text-xs text-slate-500 whitespace-nowrap">${Boord.fmtTime(lot.received_at)}</div>
      </div>
    </div>
  `).join("");
}

// Draws the last in-transit queue this device saw. Used at startup and
// whenever a cold refresh can't reach the server.
function renderCachedQueue() {
  const cached = Boord.getCachedJSON(QUEUE_CACHE_KEY);
  if (!cached || !cached.lots) {
    document.getElementById("emptyState").classList.add("hidden");
    document.getElementById("lotsList").innerHTML =
      `<div class="text-center text-slate-400 py-10">No queue saved on this device yet - reconnect to load it.</div>`;
    updateLastUpdatedLabel();
    return;
  }
  _lastRefreshed = cached.at;
  renderQueue(cached.lots);
}

// "Team A - Driver Sipho", minus whatever this lot hasn't got. An external
// delivery has no team and often no driver, and printing "Team ?" for it
// reads as missing data rather than as not-applicable.
function lotSubtitleParts(lot) {
  const parts = [];
  if (lot.blocks && lot.blocks.length) parts.push(blocksLabel(lot));
  if (lot.team_id) parts.push(`Team ${lot.team_id}`);
  if (lot.driver) parts.push(`Driver ${lot.driver}`);
  return parts;
}

// The same line for the queue card, where the supplier leads in bold.
// Crates on the truck: the field combines light crates for transport, so this
// can be fewer than the picking count (total_crates). Old slips have none.
function sentCrates(lot) {
  return lot.transport_crates ?? lot.total_crates;
}

function blocksLabel(lot) {
  return lot.blocks && lot.blocks.length ? `Block ${lot.blocks.join(", ")}` : "";
}

function lotSubtitleHtml(lot) {
  const parts = lotSubtitleParts(lot);
  const lead = lot.supplier_name ? `<span class="font-semibold">${Boord.escapeHtml(lot.supplier_name)}</span>` : "";
  const rest = Boord.escapeHtml(parts.join(" - "));
  if (!parts.length) return lead;
  return lead ? `${lead} - ${rest}` : rest;
}

function renderQueue(lots) {
  const list = document.getElementById("lotsList");
  const empty = document.getElementById("emptyState");
  empty.classList.toggle("hidden", lots.length > 0);

  list.innerHTML = lots.map((lot) => `
    <button class="w-full text-left rounded-xl p-4 shadow urgency-${Boord.escapeHtml(lot.urgency)} lot-item" data-id="${Boord.escapeHtml(lot.id)}">
      <div class="flex justify-between items-center">
        <div>
          <div class="font-bold">${Boord.escapeHtml(lot.slip_number)}</div>
          <div class="text-sm text-slate-600">${lotSubtitleHtml(lot)}</div>
        </div>
        <div class="text-right shrink-0 pl-2">
          <div class="font-semibold whitespace-nowrap">${sentCrates(lot)} crates</div>
          <div class="font-semibold whitespace-nowrap">${Boord.fmtKg(lot.total_kg)}</div>
          <div class="text-xs text-slate-500 whitespace-nowrap">${lot.age_minutes} min ago</div>
        </div>
      </div>
      ${lot.related_lots && lot.related_lots.length ? `
        <div class="text-xs text-amber-700 font-semibold mt-1">
          <i class="fa-solid fa-triangle-exclamation"></i> Split load - ${lot.related_lots.length} related slip(s)
        </div>` : ""}
    </button>
  `).join("");

  list.querySelectorAll(".lot-item").forEach((el) => {
    el.addEventListener("click", () => openReceiveModal(lots.find((l) => l.id == el.dataset.id)));
  });
  updateLastUpdatedLabel();
}

function updateLastUpdatedLabel() {
  const btn = document.getElementById("refreshBtn");
  const el = document.getElementById("lastUpdatedLabel");
  if (!btn || !el) return;
  if (!_lastRefreshed) {
    el.textContent = Boord.isOffline() ? "offline" : "updating...";
  } else {
    const secs = Math.round((Date.now() - _lastRefreshed) / 1000);
    const age = secs < 60 ? (secs < 5 ? "just now" : `${secs}s ago`) : `${Math.round(secs / 60)} min ago`;
    el.textContent = Boord.isOffline() ? `offline - last update ${age}` : age;
  }
  btn.classList.toggle("bg-red-600", Boord.isOffline());
  btn.classList.toggle("bg-white/20", !Boord.isOffline());
}

function renderRelatedLots(lot) {
  const box = document.getElementById("relatedLotsBox");
  const related = lot.related_lots || [];
  if (!related.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const statusText = (r) => {
    if (r.status === "received") return `received ${Boord.fmtTime(r.received_at)}`;
    if (r.status === "in_transit") return "still in transit";
    return "still being picked in the field";
  };
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="text-xs font-semibold text-amber-700 mb-1">
      <i class="fa-solid fa-triangle-exclamation"></i> Split load - part of this pickup was also sent separately:
    </div>
    ${related.map((r) => `
      <div class="text-xs text-amber-700">Slip ${Boord.escapeHtml(r.slip_number)} - ${r.total_crates} crates / ${Boord.fmtKg(r.total_kg)} - ${statusText(r)}</div>
    `).join("")}
  `;
}

function openReceiveModal(lot) {
  selectedLot = lot;
  document.getElementById("modalSlip").textContent = lot.slip_number;
  document.getElementById("modalMeta").textContent = [
    lot.supplier_name,
    ...lotSubtitleParts(lot),
    `dispatched ${lot.age_minutes} min ago`,
  ].filter(Boolean).join(" - ");
  document.getElementById("expectedCrates").textContent = sentCrates(lot);
  document.getElementById("actualCrates").value = sentCrates(lot);
  document.getElementById("notes").value = "";
  document.getElementById("receivedBy").value = Boord.getLastReceivedBy();
  document.querySelectorAll("#conditionOptions input").forEach((cb) => { cb.checked = cb.value === "Good"; });
  renderRelatedLots(lot);

  document.getElementById("receiveModal").classList.remove("hidden");
  document.getElementById("receiveModal").classList.add("flex");
}

function closeModal() {
  document.getElementById("receiveModal").classList.add("hidden");
  document.getElementById("receiveModal").classList.remove("flex");
  selectedLot = null;
}

// One request per tap. Both confirm buttons go to the server, which on the
// pack house Wi-Fi can take seconds to answer, and a second tap in that time
// posted the receipt (or the external delivery) twice. Greyed out until the
// answer is back, so the second tap has nothing to land on.
function busy(btn, on) {
  btn.disabled = on;
  btn.classList.toggle("opacity-50", on);
}

let _confirming = false;
async function confirmReceipt() {
  if (!selectedLot || _confirming) return;
  const actualCrates = parseInt(document.getElementById("actualCrates").value, 10) || 0;
  const condition = Array.from(document.querySelectorAll("#conditionOptions input:checked")).map((cb) => cb.value).join(", ") || "Good";
  const notes = document.getElementById("notes").value;
  const receivedBy = document.getElementById("receivedBy").value.trim();
  if (!receivedBy) { Boord.toast("Enter who received this lot"); return; }
  Boord.setLastReceivedBy(receivedBy);

  const btn = document.getElementById("confirmReceiveBtn");
  _confirming = true;
  busy(btn, true);
  try {
    await Boord.api("/api/receiving", {
      method: "POST",
      body: {
        lot_id: selectedLot.id,
        timestamp: new Date().toISOString(),
        expected_crates: sentCrates(selectedLot),
        actual_crates: actualCrates,
        condition,
        notes,
        received_by: receivedBy,
      },
    });
  } catch (e) {
    // A server that answered said something worth reading - "Lot not found"
    // when the office deleted the slip while this modal was open - and
    // "check connection" would send the clerk looking at the Wi-Fi instead.
    Boord.toast(Boord.isNetworkError(e)
      ? "Could not confirm - check connection and retry"
      : Boord.errorDetail(e, "The server did not accept this receipt"));
    return;
  } finally {
    _confirming = false;
    busy(btn, false);
  }

  Boord.beepSaved();
  Boord.toast("Receipt confirmed");
  closeModal();
  await refresh();
}

function openExternalLotModal() {
  const select = document.getElementById("extSupplierSelect");
  const external = _suppliersCache.filter((s) => s.active && !s.is_own_farm);
  select.innerHTML = external.length
    ? external.map((s) => `<option value="${Boord.escapeHtml(s.id)}">${Boord.escapeHtml(s.name)}</option>`).join("")
    : `<option value="">(no external suppliers set up yet)</option>`;
  document.getElementById("extCrates").value = "";
  document.getElementById("extKg").value = "";
  document.getElementById("extDriver").value = "";
  document.getElementById("extNotes").value = "";

  document.getElementById("externalLotModal").classList.remove("hidden");
  document.getElementById("externalLotModal").classList.add("flex");
}

function closeExternalLotModal() {
  document.getElementById("externalLotModal").classList.add("hidden");
  document.getElementById("externalLotModal").classList.remove("flex");
}

let _loggingExternal = false;
async function confirmExternalLot() {
  if (_loggingExternal) return;
  const supplierId = parseInt(document.getElementById("extSupplierSelect").value, 10);
  const crates = parseInt(document.getElementById("extCrates").value, 10) || 0;
  const kg = parseFloat(document.getElementById("extKg").value) || 0;
  const driver = document.getElementById("extDriver").value.trim();
  const notes = document.getElementById("extNotes").value;
  if (!supplierId) { Boord.toast("Select a supplier"); return; }
  // Not just "filled in": a minus sign from the number pad made a lot of -5
  // crates, which the server now refuses too.
  if (!(crates > 0) || !(kg > 0)) { Boord.toast("Enter crates and kg, both more than zero"); return; }

  const btn = document.getElementById("confirmExternalLotBtn");
  _loggingExternal = true;
  busy(btn, true);
  try {
    await Boord.api("/api/lots/external", {
      method: "POST",
      body: { supplier_id: supplierId, driver, total_crates: crates, total_kg: kg, notes },
    });
    Boord.beepSaved();
    Boord.toast("Delivery logged");
    closeExternalLotModal();
    await refresh();
  } catch (e) {
    Boord.toast(Boord.isNetworkError(e)
      ? "Could not log delivery - check connection and retry"
      : Boord.errorDetail(e, "The server did not accept this delivery"));
  } finally {
    _loggingExternal = false;
    busy(btn, false);
  }
}

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("service-worker.js").catch(() => {});
}

// Through Boord.boot so a failure in here shows a message and an Update
// button rather than a blank screen - see shared/api.js.
Boord.boot(init);
