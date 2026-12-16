"use strict";

const PRESETS = {
  standard: {
    order_id: "O_STD_DEMO",
    customer: "Customer 01",
    pickup_lat: 28.61,
    pickup_lon: 77.21,
    drop_lat: 28.70,
    drop_lon: 77.10,
    weight_kg: 300,
    volume_m3: 1.5,
    temp_controlled: false,
    hazmat: false,
    priority: "standard",
  },
  express: {
    order_id: "O_EXP_DEMO",
    customer: "Customer 05",
    pickup_lat: 12.97,
    pickup_lon: 77.59,
    drop_lat: 13.05,
    drop_lon: 77.65,
    weight_kg: 450,
    volume_m3: 2.2,
    temp_controlled: false,
    hazmat: false,
    priority: "express",
  },
  temp: {
    order_id: "O0001_DEMO",
    customer: "Customer 13",
    pickup_lat: 19.0625,
    pickup_lon: 72.8046,
    drop_lat: 19.8629,
    drop_lon: 73.0565,
    weight_kg: 2704,
    volume_m3: 17.0,
    temp_controlled: true,
    hazmat: false,
    priority: "standard",
  },
  hazmat_unsupported: {
    order_id: "O0027_DEMO",
    customer: "Customer 07",
    pickup_lat: 19.07,
    pickup_lon: 72.88,
    drop_lat: 19.20,
    drop_lon: 72.90,
    weight_kg: 500,
    volume_m3: 2.0,
    temp_controlled: true,
    hazmat: true,
    priority: "express",
  },
  oversized: {
    order_id: "O0026_DEMO",
    customer: "Customer 03",
    pickup_lat: 28.61,
    pickup_lon: 77.21,
    drop_lat: 28.70,
    drop_lon: 77.10,
    weight_kg: 9000,
    volume_m3: 30.0,
    temp_controlled: false,
    hazmat: false,
    priority: "standard",
  },
  excess_hours: {
    order_id: "O0029_DEMO",
    customer: "Customer 11",
    pickup_lat: 17.39,
    pickup_lon: 78.49,
    drop_lat: 28.61,
    drop_lon: 77.21,
    weight_kg: 300,
    volume_m3: 1.5,
    temp_controlled: false,
    hazmat: false,
    priority: "standard",
  },
  invalid_dims: {
    order_id: "O0028_DEMO",
    customer: "Customer 11",
    pickup_lat: 12.97,
    pickup_lon: 77.59,
    drop_lat: 12.99,
    drop_lon: 77.60,
    weight_kg: 0,
    volume_m3: 0,
    temp_controlled: false,
    hazmat: false,
    priority: "standard",
  },
};

const state = {
  drivers: [],
  trucks: [],
  assignments: [],
  inspectorHistory: [],
  selectedInspectorId: null,
  nextInspectorSeq: 1,
};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function showGlobalError(msg) {
  const banner = document.getElementById("global-alert");
  if (!msg) {
    banner.classList.add("hidden");
    banner.textContent = "";
    return;
  }
  banner.textContent = msg;
  banner.classList.remove("hidden");
}

function renderInspectorEntry(entry) {
  if (!entry) return;
  document.getElementById("insp-method").textContent = entry.method;
  document.getElementById("insp-url").textContent = entry.url;
  const stEl = document.getElementById("insp-status");
  stEl.textContent = entry.status === null ? "ERR" : String(entry.status);
  stEl.className = "badge " + (entry.status >= 200 && entry.status < 300 ? "badge-green" : entry.status >= 400 ? "badge-red" : "badge-neutral");
  document.getElementById("insp-req").textContent = entry.reqPayload !== undefined ? JSON.stringify(entry.reqPayload, null, 2) : "(none)";
  document.getElementById("insp-res").textContent = entry.resData !== undefined ? JSON.stringify(entry.resData, null, 2) : "(no body)";
}

function updateInspector(method, url, reqPayload, status, resData, isBackground = false) {
  const entry = {
    id: state.nextInspectorSeq++,
    method,
    url,
    reqPayload,
    status,
    resData,
    isBackground,
    timeLabel: new Date().toLocaleTimeString(),
  };
  state.inspectorHistory.unshift(entry);
  if (state.inspectorHistory.length > 10) {
    state.inspectorHistory.length = 10;
  }

  // Keep latest user-triggered operation selected; background refresh only fills if nothing is selected yet
  if (!isBackground || state.selectedInspectorId === null) {
    state.selectedInspectorId = entry.id;
  } else if (!state.inspectorHistory.some((item) => item.id === state.selectedInspectorId)) {
    state.selectedInspectorId = entry.id;
  }

  const select = document.getElementById("insp-history-select");
  select.textContent = "";
  state.inspectorHistory.forEach((item) => {
    const opt = document.createElement("option");
    opt.value = String(item.id);
    const stText = item.status === null ? "ERR" : `HTTP ${item.status}`;
    const tag = item.isBackground ? " [refresh]" : "";
    opt.textContent = `[${item.timeLabel}] ${item.method} ${item.url} (${stText})${tag}`;
    if (item.id === state.selectedInspectorId) opt.selected = true;
    select.appendChild(opt);
  });

  const selected = state.inspectorHistory.find((item) => item.id === state.selectedInspectorId);
  renderInspectorEntry(selected);
}

async function apiFetch(method, url, body, { background = false } = {}) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(url, opts);
  } catch (err) {
    updateInspector(method, url, body, null, { error: err.message }, background);
    throw new Error("Backend unreachable: " + err.message);
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  updateInspector(method, url, body, res.status, data, background);
  return { status: res.status, ok: res.ok, data };
}

function formatErrorDetail(data, status) {
  if (!data) return `HTTP ${status} error`;
  if (typeof data.detail === "string") return data.detail;
  if (Array.isArray(data.detail)) {
    return data.detail.map((e) => `${(e.loc || []).join(".")}: ${e.msg}`).join("; ");
  }
  return JSON.stringify(data);
}

// ---- Dashboard & Refresh ----
async function refreshDashboard() {
  showGlobalError("");
  try {
    const [h, d, t, a] = await Promise.all([
      apiFetch("GET", "/health", undefined, { background: true }),
      apiFetch("GET", "/drivers", undefined, { background: true }),
      apiFetch("GET", "/trucks", undefined, { background: true }),
      apiFetch("GET", "/assignments", undefined, { background: true }),
    ]);

    const pill = document.getElementById("health-pill");
    if (h.ok) {
      pill.textContent = "Health: OK";
      pill.className = "pill pill-green";
    } else {
      pill.textContent = `Health: HTTP ${h.status}`;
      pill.className = "pill pill-red";
    }

    state.drivers = Array.isArray(d.data) ? d.data : [];
    state.trucks = Array.isArray(t.data) ? t.data : [];
    state.assignments = Array.isArray(a.data) ? a.data : [];

    const availDrivers = state.drivers.filter((x) => x.available).length;
    const availTrucks = state.trucks.filter((x) => x.available).length;
    const assignedCount = state.assignments.filter((x) => x.assignment_status === "assigned").length;
    const completedCount = state.assignments.filter((x) => x.assignment_status === "completed").length;
    const cancelledCount = state.assignments.filter((x) => x.assignment_status === "cancelled").length;

    document.getElementById("kpi-drivers").textContent = `${availDrivers} / ${state.drivers.length}`;
    document.getElementById("kpi-trucks").textContent = `${availTrucks} / ${state.trucks.length}`;
    document.getElementById("kpi-assigned").textContent = String(assignedCount);
    document.getElementById("kpi-completed").textContent = String(completedCount);
    document.getElementById("kpi-cancelled").textContent = String(cancelledCount);

    renderFleetTables();
    renderAssignmentsTable();
  } catch (err) {
    const pill = document.getElementById("health-pill");
    pill.textContent = "Health: Offline";
    pill.className = "pill pill-red";
    showGlobalError(err.message);
  }
}

// ---- Tabs ----
function initTabs() {
  const tabs = document.querySelectorAll(".tab");
  tabs.forEach((btn) => {
    btn.addEventListener("click", () => {
      tabs.forEach((t) => {
        t.classList.remove("active");
        t.setAttribute("aria-selected", "false");
      });
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });
}

// ---- Single-Order Routing ----
function applyPreset(key) {
  const p = PRESETS[key];
  if (!p) return;
  document.getElementById("f-order-id").value = p.order_id;
  document.getElementById("f-customer").value = p.customer;
  document.getElementById("f-pickup-lat").value = p.pickup_lat;
  document.getElementById("f-pickup-lon").value = p.pickup_lon;
  document.getElementById("f-drop-lat").value = p.drop_lat;
  document.getElementById("f-drop-lon").value = p.drop_lon;
  document.getElementById("f-weight").value = p.weight_kg;
  document.getElementById("f-volume").value = p.volume_m3;
  document.getElementById("f-priority").value = p.priority;
  document.getElementById("f-temp").checked = p.temp_controlled;
  document.getElementById("f-hazmat").checked = p.hazmat;
}

function renderSingleResult(status, data) {
  const badge = document.getElementById("single-http-badge");
  const empty = document.getElementById("single-result-empty");
  const body = document.getElementById("single-result-body");
  const rawWrap = document.getElementById("single-raw-details");
  const rawPre = document.getElementById("single-raw-json");

  empty.classList.add("hidden");
  body.classList.remove("hidden");
  rawWrap.classList.remove("hidden");
  body.textContent = "";
  rawPre.textContent = JSON.stringify(data, null, 2);

  badge.textContent = `HTTP ${status}`;
  badge.className = "badge " + (status === 200 ? "badge-green" : "badge-red");

  if (status !== 200) {
    const errBox = el("div", "failure-item");
    errBox.appendChild(el("strong", "", `Error (HTTP ${status}): `));
    errBox.appendChild(document.createTextNode(formatErrorDetail(data, status)));
    body.appendChild(errBox);
    return;
  }

  if (data.status === "routed") {
    const headerRow = el("div", "summary-pills");
    headerRow.appendChild(el("span", "badge badge-green", "Outcome: routed"));
    headerRow.appendChild(el("span", "badge badge-blue", `Lifecycle: ${data.assignment_status}`));
    if (data.idempotent_replay) {
      headerRow.appendChild(el("span", "badge badge-amber", "Idempotent Replay"));
    }
    body.appendChild(headerRow);

    const kv = el("div", "kv-grid");
    const items = [
      ["Selected Depot", data.depot],
      ["Driver", `${data.driver.driver_id} — ${data.driver.name} (${data.driver.licence_class}, ★${data.driver.rating})`],
      ["Truck", `${data.truck.truck_id} (${data.truck.type}, ${data.truck.capacity_kg} kg / ${data.truck.capacity_m3} m³)`],
      ["Distance", `${Number(data.total_distance_km).toFixed(2)} km (pickup ${Number(data.depot_to_pickup_km).toFixed(2)} km)`],
      ["Estimated Hours", `${Number(data.estimated_hours).toFixed(2)} h`],
      ["Total Score", `${Number(data.score).toFixed(4)} (Lower score is better.)`],
      [
        "Score Components (Lower score is better.)",
        `Truck Right-Sizing: ${data.score_breakdown.fit_cost.toFixed(3)} | ` +
        `Resource Preservation: ${data.score_breakdown.specialization_cost.toFixed(3)} | ` +
        `Pickup Distance: ${data.score_breakdown.distance_cost.toFixed(3)} | ` +
        `Driver Suitability: ${data.score_breakdown.driver_cost.toFixed(3)}`,
      ],
    ];
    items.forEach(([k, v]) => {
      const box = el("div", "kv-item");
      box.appendChild(el("span", "k", k));
      box.appendChild(el("span", "v", v));
      kv.appendChild(box);
    });
    body.appendChild(kv);

    const reason = el("div", "reason-box");
    reason.appendChild(el("strong", "", "Selection Reason: "));
    reason.appendChild(document.createTextNode(data.reason));
    body.appendChild(reason);
  } else {
    badge.className = "badge badge-amber";
    const headerRow = el("div", "summary-pills");
    headerRow.appendChild(el("span", "badge badge-amber", "Outcome: unroutable"));
    headerRow.appendChild(el("span", "badge badge-neutral", `Pairs evaluated: ${data.same_depot_pairs_evaluated}`));
    body.appendChild(headerRow);
    body.appendChild(el("p", "", data.summary));
    (data.failure_reasons || []).forEach((fr) => {
      const box = el("div", "failure-item");
      box.appendChild(el("strong", "", `[${fr.code}] `));
      box.appendChild(document.createTextNode(fr.message));
      body.appendChild(box);
    });
  }
}

function initSingleOrderForm() {
  applyPreset("standard");
  document.getElementById("btn-load-preset").addEventListener("click", () => {
    applyPreset(document.getElementById("preset-select").value);
  });
  document.getElementById("btn-reset-single").addEventListener("click", () => {
    document.getElementById("single-order-form").reset();
  });

  document.getElementById("single-order-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = document.getElementById("btn-route-single");
    btn.disabled = true;
    btn.textContent = "Routing...";
    showGlobalError("");

    const payload = {
      order_id: document.getElementById("f-order-id").value,
      customer: document.getElementById("f-customer").value,
      pickup_lat: Number(document.getElementById("f-pickup-lat").value),
      pickup_lon: Number(document.getElementById("f-pickup-lon").value),
      drop_lat: Number(document.getElementById("f-drop-lat").value),
      drop_lon: Number(document.getElementById("f-drop-lon").value),
      weight_kg: Number(document.getElementById("f-weight").value),
      volume_m3: Number(document.getElementById("f-volume").value),
      temp_controlled: document.getElementById("f-temp").checked,
      hazmat: document.getElementById("f-hazmat").checked,
      priority: document.getElementById("f-priority").value,
    };

    try {
      const res = await apiFetch("POST", "/orders/route", payload);
      renderSingleResult(res.status, res.data);
      if (res.ok && res.data && res.data.status === "routed") {
        await refreshDashboard();
      }
    } catch (err) {
      showGlobalError(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Route Order";
    }
  });
}

// ---- Batch Routing ----
function parseCsvRows(text) {
  const lines = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n").filter((l) => l.trim() !== "");
  if (lines.length < 2) throw new Error("CSV must have a header row and at least one data row.");
  const splitLine = (line) => {
    const out = [];
    let cur = "";
    let inQ = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (ch === '"') {
        if (inQ && line[i + 1] === '"') { cur += '"'; i++; }
        else { inQ = !inQ; }
      } else if (ch === "," && !inQ) {
        out.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    out.push(cur.trim());
    return out;
  };

  const headers = splitLine(lines[0]);
  const numCols = new Set(["pickup_lat", "pickup_lon", "drop_lat", "drop_lon", "weight_kg", "volume_m3"]);
  const boolCols = new Set(["temp_controlled", "hazmat"]);

  return lines.slice(1).map((line) => {
    const cols = splitLine(line);
    const obj = {};
    headers.forEach((h, idx) => {
      const raw = cols[idx] !== undefined ? cols[idx] : "";
      if (numCols.has(h)) {
        const n = Number(raw);
        obj[h] = raw !== "" && Number.isFinite(n) ? n : raw;
      } else if (boolCols.has(h)) {
        const low = raw.toLowerCase();
        obj[h] = low === "true" ? true : low === "false" ? false : raw;
      } else {
        obj[h] = raw;
      }
    });
    return obj;
  });
}

function renderBatchPreview(items) {
  const sec = document.getElementById("batch-preview-section");
  const tbody = document.querySelector("#batch-preview-table tbody");
  tbody.textContent = "";
  document.getElementById("batch-preview-count").textContent = String(items.length);
  sec.classList.remove("hidden");

  items.forEach((item, idx) => {
    const tr = el("tr");
    const isObj = item !== null && typeof item === "object" && !Array.isArray(item);
    tr.appendChild(el("td", "", idx));
    tr.appendChild(el("td", "", isObj ? (item.order_id ?? "(missing)") : "(non-object)"));
    tr.appendChild(el("td", "", isObj ? (item.priority ?? "--") : "--"));
    tr.appendChild(el("td", "", isObj ? (item.weight_kg ?? "--") : "--"));
    tr.appendChild(el("td", "", isObj ? (item.volume_m3 ?? "--") : "--"));
    tr.appendChild(el("td", "", isObj ? `${item.temp_controlled} / ${item.hazmat}` : "--"));
    tr.appendChild(el("td", "", isObj ? "object" : typeof item));
    tbody.appendChild(tr);
  });
}

function renderValidationErrorCell(td, rawError) {
  const text = String(rawError || "Invalid input");
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const countMatch = lines[0] ? lines[0].match(/^(\d+)\s+validation errors?/i) : null;
  const heading = countMatch
    ? `Invalid input — ${countMatch[1]} validation error${countMatch[1] === "1" ? "" : "s"}`
    : "Invalid input";

  const issueMessages = [];
  let hasMissing = false;
  for (let i = 1; i < lines.length; i++) {
    const line = lines[i];
    if (line.startsWith("For further information")) continue;
    if (/Field required/i.test(line)) {
      hasMissing = true;
    } else if (/input_value=|input_type=/.test(line) && !line.includes(" ")) {
      continue;
    } else if (i % 2 === 0 || /Input should|Value error/i.test(line)) {
      const cleanMsg = line.replace(/\s*\[type=.*\]$/, "");
      if (!issueMessages.includes(cleanMsg)) issueMessages.push(cleanMsg);
    }
  }

  const summaryParts = [];
  if (hasMissing) summaryParts.push("Missing required fields");
  if (issueMessages.length > 0) {
    summaryParts.push(issueMessages.slice(0, 2).join("; "));
  }
  const summaryText = summaryParts.length > 0 ? `${summaryParts.join(" and ")}.` : text;

  td.appendChild(el("strong", "", heading));
  td.appendChild(el("div", "validation-summary", summaryText));

  const details = el("details", "validation-details");
  details.appendChild(el("summary", "", "Full validation details"));
  details.appendChild(el("pre", "", text));
  td.appendChild(details);
}

function renderBatchResults(data) {
  const sec = document.getElementById("batch-results-section");
  const pills = document.getElementById("batch-summary-pills");
  const tbody = document.querySelector("#batch-results-table tbody");
  sec.classList.remove("hidden");
  pills.textContent = "";
  tbody.textContent = "";

  [
    [`Total: ${data.total}`, "badge-neutral"],
    [`Routed: ${data.routed_count}`, "badge-green"],
    [`Unroutable: ${data.unroutable_count}`, "badge-amber"],
    [`Invalid: ${data.invalid_count}`, "badge-red"],
    [`Conflict: ${data.conflict_count}`, "badge-red"],
  ].forEach(([txt, cls]) => pills.appendChild(el("span", `badge ${cls}`, txt)));

  (data.results || []).forEach((r) => {
    const tr = el("tr");
    tr.appendChild(el("td", "", r.index));
    tr.appendChild(el("td", "", r.order_id || "(none)"));
    tr.appendChild(el("td", "", r.assignment ? r.assignment.priority : "--"));

    const badgeCls = r.outcome === "routed" ? "badge-green" : r.outcome === "unroutable" ? "badge-amber" : "badge-red";
    const tdOut = el("td");
    tdOut.appendChild(el("span", `badge ${badgeCls}`, r.outcome));
    tr.appendChild(tdOut);

    if (r.assignment) {
      tr.appendChild(el("td", "", `${r.assignment.depot}: ${r.assignment.driver.driver_id} + ${r.assignment.truck.truck_id}`));
      tr.appendChild(el("td", "wrap-cell", r.assignment.reason));
    } else if (r.failure) {
      tr.appendChild(el("td", "", "--"));
      tr.appendChild(el("td", "wrap-cell", r.failure.failure_reasons.map((f) => `[${f.code}] ${f.message}`).join(" | ")));
    } else {
      tr.appendChild(el("td", "", "--"));
      const tdErr = el("td", "wrap-cell");
      renderValidationErrorCell(tdErr, r.error || "Invalid");
      tr.appendChild(tdErr);
    }
    tbody.appendChild(tr);
  });
}

function initBatch() {
  document.getElementById("btn-batch-preset").addEventListener("click", () => {
    const sample = [
      { ...PRESETS.standard, order_id: "BATCH_STD_1" },
      { ...PRESETS.express, order_id: "BATCH_EXP_1" },
      { ...PRESETS.oversized, order_id: "BATCH_BIG_1" },
      { order_id: "BATCH_BAD_1", weight_kg: 0 },
    ];
    document.getElementById("batch-json-input").value = JSON.stringify(sample, null, 2);
    renderBatchPreview(sample);
  });

  document.getElementById("batch-csv-input").addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const rows = parseCsvRows(text);
      document.getElementById("batch-json-input").value = JSON.stringify(rows, null, 2);
      renderBatchPreview(rows);
      showGlobalError("");
    } catch (err) {
      showGlobalError("CSV parse error: " + err.message);
    }
  });

  document.getElementById("btn-batch-preview").addEventListener("click", () => {
    try {
      const parsed = JSON.parse(document.getElementById("batch-json-input").value);
      if (!Array.isArray(parsed)) throw new Error("Batch payload must be a JSON array.");
      renderBatchPreview(parsed);
      showGlobalError("");
    } catch (err) {
      showGlobalError("Invalid JSON: " + err.message);
    }
  });

  document.getElementById("btn-batch-submit").addEventListener("click", async () => {
    const btn = document.getElementById("btn-batch-submit");
    let parsed;
    try {
      parsed = JSON.parse(document.getElementById("batch-json-input").value);
      if (!Array.isArray(parsed)) throw new Error("Batch payload must be a JSON array.");
    } catch (err) {
      showGlobalError("Invalid JSON: " + err.message);
      return;
    }

    btn.disabled = true;
    btn.textContent = "Submitting...";
    showGlobalError("");
    try {
      const res = await apiFetch("POST", "/orders/route-batch", parsed);
      if (!res.ok) {
        showGlobalError(formatErrorDetail(res.data, res.status));
        return;
      }
      renderBatchResults(res.data);
      await refreshDashboard();
    } catch (err) {
      showGlobalError(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Submit Batch";
    }
  });
}

// ---- Fleet Tables ----
function renderFleetTables() {
  const availOnly = document.getElementById("fleet-avail-only").checked;
  const depot = document.getElementById("fleet-depot-filter").value;
  const q = document.getElementById("fleet-search").value.trim().toLowerCase();

  const drivers = state.drivers.filter((d) => {
    if (availOnly && !d.available) return false;
    if (depot && d.depot !== depot) return false;
    if (q && !d.driver_id.toLowerCase().includes(q) && !d.name.toLowerCase().includes(q)) return false;
    return true;
  });

  const trucks = state.trucks.filter((t) => {
    if (availOnly && !t.available) return false;
    if (depot && t.depot !== depot) return false;
    if (q && !t.truck_id.toLowerCase().includes(q) && !t.type.toLowerCase().includes(q)) return false;
    return true;
  });

  document.getElementById("drivers-count").textContent = String(drivers.length);
  const dBody = document.querySelector("#drivers-table tbody");
  dBody.textContent = "";
  drivers.forEach((d) => {
    const tr = el("tr");
    tr.appendChild(el("td", "", d.driver_id));
    tr.appendChild(el("td", "", d.name));
    tr.appendChild(el("td", "", d.depot));
    tr.appendChild(el("td", "", d.licence_class));
    tr.appendChild(el("td", "", d.hazmat_certified ? "Yes" : "No"));
    tr.appendChild(el("td", "", Number(d.hours_driven_today).toFixed(2)));
    tr.appendChild(el("td", "", Number(d.rating).toFixed(1)));
    tr.appendChild(el("td", "", d.on_duty ? "Yes" : "No"));
    const tdAvail = el("td");
    tdAvail.appendChild(el("span", `badge ${d.available ? "badge-green" : "badge-red"}`, d.available ? "Available" : "Unavailable"));
    tr.appendChild(tdAvail);
    dBody.appendChild(tr);
  });

  document.getElementById("trucks-count").textContent = String(trucks.length);
  const tBody = document.querySelector("#trucks-table tbody");
  tBody.textContent = "";
  trucks.forEach((t) => {
    const tr = el("tr");
    tr.appendChild(el("td", "", t.truck_id));
    tr.appendChild(el("td", "", t.type));
    tr.appendChild(el("td", "", t.depot));
    tr.appendChild(el("td", "", t.capacity_kg));
    tr.appendChild(el("td", "", t.capacity_m3));
    tr.appendChild(el("td", "", t.gvw_kg));
    tr.appendChild(el("td", "", t.refrigerated ? "Yes" : "No"));
    tr.appendChild(el("td", "", t.hazmat_approved ? "Yes" : "No"));
    tr.appendChild(el("td", "", t.status));
    const tdAvail = el("td");
    tdAvail.appendChild(el("span", `badge ${t.available ? "badge-green" : "badge-red"}`, t.available ? "Available" : "Unavailable"));
    tr.appendChild(tdAvail);
    tBody.appendChild(tr);
  });
}

function initFleetFilters() {
  document.getElementById("fleet-avail-only").addEventListener("change", renderFleetTables);
  document.getElementById("fleet-depot-filter").addEventListener("change", renderFleetTables);
  document.getElementById("fleet-search").addEventListener("input", renderFleetTables);
}

// ---- Assignments ----
function showAssignmentDetail(a) {
  const box = document.getElementById("assign-detail-card");
  const content = document.getElementById("assign-detail-content");
  document.getElementById("assign-detail-title").textContent = `Assignment Snapshot: ${a.order_id}`;
  box.classList.remove("hidden");
  content.textContent = "";

  const kv = el("div", "kv-grid");
  [
    ["Lifecycle Status", a.assignment_status],
    ["Customer / Priority", `${a.customer} (${a.priority})`],
    ["Depot", a.depot],
    ["Driver (at routing)", `${a.driver.driver_id} — ${a.driver.name} (${a.driver.hours_driven_today.toFixed(2)}h driven then)`],
    ["Truck (at routing)", `${a.truck.truck_id} (${a.truck.type})`],
    ["Distance / Hours", `${a.total_distance_km.toFixed(2)} km / ${a.estimated_hours.toFixed(2)} h`],
    ["Score", `${a.score.toFixed(4)}`],
    ["Reason", a.reason],
  ].forEach(([k, v]) => {
    const item = el("div", "kv-item");
    item.appendChild(el("span", "k", k));
    item.appendChild(el("span", "v", v));
    kv.appendChild(item);
  });
  content.appendChild(kv);
}

function renderAssignmentsTable(overrideList) {
  const statusFilter = document.getElementById("assign-status-filter").value;
  const rows = overrideList || state.assignments.filter((a) => !statusFilter || a.assignment_status === statusFilter);

  const empty = document.getElementById("assign-empty");
  const tbody = document.querySelector("#assignments-table tbody");
  tbody.textContent = "";
  empty.classList.toggle("hidden", rows.length > 0);

  rows.forEach((a) => {
    const tr = el("tr");
    tr.appendChild(el("td", "", a.order_id));
    tr.appendChild(el("td", "", a.customer));
    tr.appendChild(el("td", "", a.priority));
    tr.appendChild(el("td", "", a.depot));
    tr.appendChild(el("td", "", a.driver.driver_id));
    tr.appendChild(el("td", "", a.truck.truck_id));
    tr.appendChild(el("td", "", `${a.total_distance_km.toFixed(1)} km / ${a.estimated_hours.toFixed(2)} h`));
    tr.appendChild(el("td", "", a.score.toFixed(4)));

    const tdSt = el("td");
    const cls = a.assignment_status === "completed" ? "badge-green" : a.assignment_status === "assigned" ? "badge-amber" : "badge-red";
    tdSt.appendChild(el("span", `badge ${cls}`, a.assignment_status));
    tr.appendChild(tdSt);

    const tdAct = el("td");
    const isTerminal = a.assignment_status !== "assigned";

    const btnDet = el("button", "btn btn-secondary btn-sm", "Details");
    btnDet.type = "button";
    btnDet.addEventListener("click", () => showAssignmentDetail(a));
    tdAct.appendChild(btnDet);

    const btnComp = el("button", "btn btn-success btn-sm", "Complete");
    btnComp.type = "button";
    btnComp.disabled = isTerminal;
    btnComp.style.marginLeft = "4px";
    btnComp.addEventListener("click", async () => {
      if (!window.confirm(`Mark assignment '${a.order_id}' as completed and add ${a.estimated_hours.toFixed(2)}h to driver ${a.driver.driver_id}?`)) return;
      btnComp.disabled = true;
      try {
        const res = await apiFetch("POST", `/assignments/${encodeURIComponent(a.order_id)}/complete`);
        if (!res.ok) showGlobalError(formatErrorDetail(res.data, res.status));
        await refreshDashboard();
      } catch (err) {
        showGlobalError(err.message);
      }
    });
    tdAct.appendChild(btnComp);

    const btnCancel = el("button", "btn btn-danger btn-sm", "Cancel");
    btnCancel.type = "button";
    btnCancel.disabled = isTerminal;
    btnCancel.style.marginLeft = "4px";
    btnCancel.addEventListener("click", async () => {
      if (!window.confirm(`Cancel assignment '${a.order_id}' and release driver ${a.driver.driver_id} & truck ${a.truck.truck_id}?`)) return;
      btnCancel.disabled = true;
      try {
        const res = await apiFetch("DELETE", `/assignments/${encodeURIComponent(a.order_id)}`);
        if (!res.ok) showGlobalError(formatErrorDetail(res.data, res.status));
        await refreshDashboard();
      } catch (err) {
        showGlobalError(err.message);
      }
    });
    tdAct.appendChild(btnCancel);

    tr.appendChild(tdAct);
    tbody.appendChild(tr);
  });
}

function initAssignments() {
  document.getElementById("assign-status-filter").addEventListener("change", () => renderAssignmentsTable());
  document.getElementById("btn-close-detail").addEventListener("click", () => {
    document.getElementById("assign-detail-card").classList.add("hidden");
  });
  document.getElementById("btn-assign-clear").addEventListener("click", () => {
    document.getElementById("assign-lookup-id").value = "";
    renderAssignmentsTable();
  });
  document.getElementById("btn-assign-lookup").addEventListener("click", async () => {
    const oid = document.getElementById("assign-lookup-id").value.trim();
    if (!oid) return;
    showGlobalError("");
    try {
      const res = await apiFetch("GET", `/assignments/${encodeURIComponent(oid)}`);
      if (!res.ok) {
        showGlobalError(formatErrorDetail(res.data, res.status));
        return;
      }
      renderAssignmentsTable([res.data]);
      showAssignmentDetail(res.data);
    } catch (err) {
      showGlobalError(err.message);
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  initTabs();
  initSingleOrderForm();
  initBatch();
  initFleetFilters();
  initAssignments();
  document.getElementById("btn-refresh-all").addEventListener("click", refreshDashboard);
  document.getElementById("insp-history-select").addEventListener("change", (ev) => {
    const chosenId = Number(ev.target.value);
    state.selectedInspectorId = chosenId;
    const entry = state.inspectorHistory.find((item) => item.id === chosenId);
    renderInspectorEntry(entry);
  });
  refreshDashboard();
});
