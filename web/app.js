const COLUMNS = ["name", "freq", "asic", "hash", "watts", "best", "shares", "up", "phase"];
const TUNER_FIELDS = [
  "min_freq", "start_freq", "max_freq",
  "min_volt", "start_volt", "max_volt",
  "max_temp", "max_watts", "max_vr_temp", "min_input_voltage", "max_error_percentage",
  "max_droop_mv", "max_core_amps",
];
const GLOBAL_FIELDS = [
  "voltage_step", "frequency_step", "monitor_interval", "refresh_interval",
  "default_target_temp", "temp_tolerance", "vr_temp_tolerance",
  "flatline_hashrate_repeat_count",
];
// Global Settings switches for each read that leaves the local network.
const INTERNET_SWITCHES = [
  "network_stats_enabled", "pool_check_enabled", "firmware_check_enabled",
];
const FALLBACK_PROMPT = "Set every miner to the Gamma 601 stock clocks (525 MHz / 1150 mV) and make those its start clocks?\n\nThe next Start Autotuner tunes every miner up from there.";
const FALLBACK_MINER_PROMPT = "Set {miner} to the {board} stock clocks ({stock}) and make those its start clocks?\n\nHistory marks the reset, so Since reset can start there.";

const MINER_SAVE_FEEDBACK_MS = 10_000;
const $ = (id) => document.getElementById(id);

let logCursor = 0;
let selectedIp = "";
let editSession = null;
let scanWasRunning = false;
let fullscreen = false;
let polling = null;
let confirmResolver = null;
let pollStarted = false;
let tunerSession = null;
let tunerOpenPending = null;
let tunerRows = [];
let tunerIndex = -1;
let tunerClipboard = null;
let tunerModes = [];
let lastSnapshot = {
  miners: [],
  updated: "--:--:--",
  prompts: { baseline: FALLBACK_PROMPT, miner_baseline: FALLBACK_MINER_PROMPT },
  controls: {
    status: "idle",
    status_label: "Monitoring",
    reset_enabled: true,
    restart_all_enabled: true,
    scan_enabled: true,
  },
};

function api() {
  if (!window.pywebview || !window.pywebview.api) return null;
  return window.pywebview.api;
}

function openModal(id) {
  const modal = $(id);
  modal.hidden = false;
  const focus = modal.querySelector("[data-autofocus]");
  if (focus) focus.focus();
}

function closeModal(id) {
  if (id === "edit") editSession = null;
  if (id === "tuner") tunerSession = null;
  $(id).hidden = true;
  if (id === "notice" || id === "confirm") focusMinerSave(activeMinerForm());
  // A delayed reply can show a notice over a different miner's menu.
  if (id === "notice" && !$("row-menu").hidden) return;
  clearSelection();
}

function setFormError(id, message) {
  $(id).textContent = message || "";
}

function showNotice(notice) {
  if (!notice || !notice.message) return;
  $("notice-title").textContent = notice.title || "Notice";
  $("notice-message").textContent = notice.message;
  openModal("notice");
}

function confirmAction({ title, message, confirmLabel, danger }) {
  if (confirmResolver) confirmResolver(false);
  return new Promise((resolve) => {
    confirmResolver = resolve;
    $("confirm-title").textContent = title;
    $("confirm-message").textContent = message;
    const ok = $("confirm-ok");
    ok.textContent = confirmLabel || "Confirm";
    ok.className = danger ? "danger" : "accent";
    openModal("confirm");
    (danger ? $("confirm-cancel") : ok).focus();
  });
}

function settleConfirm(value) {
  closeModal("confirm");
  const resolve = confirmResolver;
  confirmResolver = null;
  if (resolve) resolve(value);
}

function selectedMiner() {
  return (lastSnapshot.miners || []).find((miner) => miner.ip === selectedIp) || null;
}

function clearSelection() {
  if (!selectedIp) return;
  selectedIp = "";
  renderTable(lastSnapshot.miners || []);
}

function hideMenu() {
  $("row-menu").hidden = true;
  document.removeEventListener("pointerdown", hideMenuOnAway, true);
}

function hideMenuOnAway(event) {
  if (event.target.closest("#row-menu, #notice")) return;
  hideMenu();
}

function hideSettingsMenu() {
  $("settings-menu").hidden = true;
  $("settings-open").setAttribute("aria-expanded", "false");
  document.removeEventListener("pointerdown", hideSettingsOnAway, true);
}

function hideSettingsOnAway(event) {
  if (event.target.closest("#settings-menu, #settings-open, #notice")) return;
  hideSettingsMenu();
}

function showSettingsMenu() {
  hideMenu();
  const menu = $("settings-menu");
  const button = $("settings-open");
  menu.hidden = false;
  const buttonRect = button.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  const left = Math.min(buttonRect.right - menuRect.width, window.innerWidth - menuRect.width - 8);
  const top = Math.min(buttonRect.bottom + 6, window.innerHeight - menuRect.height - 8);
  menu.style.left = `${Math.max(8, left)}px`;
  menu.style.top = `${Math.max(8, top)}px`;
  button.setAttribute("aria-expanded", "true");
  setTimeout(() => {
    document.removeEventListener("pointerdown", hideSettingsOnAway, true);
    document.addEventListener("pointerdown", hideSettingsOnAway, true);
  }, 0);
}

function toggleSettingsMenu() {
  if ($("settings-menu").hidden) showSettingsMenu();
  else hideSettingsMenu();
}

let runBusy = false;
let runAwaitingSnapshot = false;

function applyControls(controls) {
  controls = controls || {};
  const status = controls.status || "idle";
  const pill = $("status-pill");
  pill.textContent = controls.status_label || "Monitoring";
  pill.className = `pill ${status}`;
  $("updated").textContent = `Updated ${lastSnapshot.updated || "--:--:--"}`;
  const run = $("run");
  if (status === "running" || status === "stopping") {
    run.textContent = status === "stopping" ? "Pausing…" : "Pause tuning";
    run.title = "Stop adjustments and leave current clocks and fan settings in place.";
    run.className = status === "stopping" ? "danger is-busy" : "danger";
    run.dataset.action = "stop";
  } else {
    run.textContent = "Start Autotuner";
    run.title = "Allow adjustments and automatic recovery on selected miners.";
    run.className = "accent";
    run.dataset.action = "start";
  }
  const actionable = status === "idle" || status === "running";
  const awaitingRun = runBusy || runAwaitingSnapshot;
  run.disabled = awaitingRun || !actionable;
  if (awaitingRun) run.classList.add("is-busy");
  const busy = awaitingRun || status === "stopping";
  run.setAttribute("aria-busy", busy ? "true" : "false");
  $("reset").disabled = !controls.reset_enabled;
  $("restart-all").disabled = !controls.restart_all_enabled;
  $("scan-open").disabled = !controls.scan_enabled;
  if ($("empty-scan")) $("empty-scan").disabled = !controls.scan_enabled;
}

let tableKey = "";
let sortColumn = "best";
let sortDirection = "desc";

const NUMERIC_COLUMNS = new Set(["freq", "asic", "hash", "watts", "best", "shares", "up"]);
const DIFFICULTY_SUFFIX = { k: 1e3, M: 1e6, G: 1e9, T: 1e12, P: 1e15 };

function plainNumber(text) {
  if (text == null) return null;
  const trimmed = String(text).trim().replace(/%$/, "");
  if (!trimmed || trimmed === "-") return null;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : null;
}

function difficultyNumber(miner, column) {
  const exact = plainNumber(miner[`${column}_title`]);
  if (exact != null) return exact;
  const match = String(miner[column] ?? "").trim().match(/^(-?\d+(?:\.\d+)?)([kMGTP])?$/);
  if (!match) return null;
  return Number(match[1]) * (DIFFICULTY_SUFFIX[match[2]] || 1);
}

function shareNumber(text) {
  const match = String(text ?? "").trim().match(/^(-?\d+)\s*\/\s*(-?\d+)$/);
  if (!match) return null;
  return Number(match[1]) * 1e9 + Number(match[2]);
}

function sortValue(miner, column) {
  if (column === "best" || column === "session") return difficultyNumber(miner, column);
  if (column === "shares") return shareNumber(miner.shares);
  if (column === "up") return plainNumber(miner.up_seconds);
  if (NUMERIC_COLUMNS.has(column)) return plainNumber(miner[column]);
  const text = String(miner[column] ?? "").trim();
  if (!text || text === "-") return null;
  return text.toLowerCase();
}

function compareMiners(a, b) {
  const av = sortValue(a, sortColumn);
  const bv = sortValue(b, sortColumn);
  if (av == null && bv == null) return 0;
  if (av == null) return 1;
  if (bv == null) return -1;
  let result = 0;
  // AxeOS can report two whole difficulties that round to the same JS number.
  if (sortColumn === "best" && /^\d+$/.test(a.best_title) && /^\d+$/.test(b.best_title)) {
    const left = BigInt(a.best_title);
    const right = BigInt(b.best_title);
    result = left < right ? -1 : left > right ? 1 : 0;
  } else if (typeof av === "number" && typeof bv === "number") result = av - bv;
  else result = String(av).localeCompare(String(bv), undefined, { numeric: true, sensitivity: "base" });
  return sortDirection === "asc" ? result : -result;
}

function syncSortHeaders() {
  document.querySelectorAll("[data-sort]").forEach((button) => {
    const column = button.getAttribute("data-sort");
    const header = button.closest("th");
    if (!header) return;
    if (column !== sortColumn) header.setAttribute("aria-sort", "none");
    else header.setAttribute("aria-sort", sortDirection === "asc" ? "ascending" : "descending");
  });
}

function shown(value) {
  return value != null && String(value).trim() !== "" && String(value).trim() !== "-";
}

function addLine(cell, text, className) {
  const line = document.createElement("span");
  line.className = className ? `line ${className}` : "line";
  line.textContent = text;
  cell.appendChild(line);
}

function addNote(cell, text, note, className, noteClass) {
  const line = document.createElement("span");
  line.className = className ? `line ${className}` : "line";
  line.append(document.createTextNode(`${text} `));
  const label = document.createElement("span");
  label.className = noteClass ? `note ${noteClass}` : "note";
  label.textContent = note;
  line.append(label);
  cell.appendChild(line);
}

function setTitle(cell, title) {
  if (title) cell.title = title;
}

function firmwareTitle(miner) {
  const running = String(miner.name_title || "").trim();
  if (!shown(miner.firmware_update)) return running;
  const available = `Stable firmware ${miner.firmware_update} is available`;
  return running ? `${running}\n${available}` : available;
}

function localDay(moment) {
  const pad = (value) => String(value).padStart(2, "0");
  return `${moment.getFullYear()}-${pad(moment.getMonth() + 1)}-${pad(moment.getDate())}`;
}

// "Hardware changed Oct 4, 2026 (yesterday)" for a saved YYYY-MM-DD, or "".
function repasteText(day) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(day || "").trim());
  if (!match) return "";
  const then = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  // Rounding absorbs a daylight-saving hour between the two midnights.
  const days = Math.round((today - then) / 86400000);
  const ago = days <= 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`;
  const date = then.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
  return `Hardware changed ${date} (${ago})`;
}

function nameTitle(miner) {
  const board = [miner.board, miner.mode && `${miner.mode} mode`].filter(Boolean).join(", ");
  return [board, firmwareTitle(miner), repasteText(miner.repasted_on)].filter(Boolean).join("\n");
}

function levelClass(level, quiet) {
  if (level === "warn" || level === "bad") return level;
  return quiet ? "muted" : "";
}

const PHASE_TAGS = new Set(["hold", "climb", "trim", "alert"]);

function renderCell(miner, column) {
  const cell = document.createElement("td");
  if (column === "name") {
    cell.className = "left";
    if (!shown(miner.name) && !shown(miner.ip)) cell.textContent = "-";
    else {
      const update = shown(miner.firmware_update) ? miner.firmware_update : "";
      if (shown(miner.name) && miner.wifi_weak && shown(miner.wifi)) {
        addNote(cell, miner.name, `${miner.wifi} dBm`, "", "bad");
        if (update) addLine(cell, update, "warn");
      } else if (shown(miner.name) && update) {
        addNote(cell, miner.name, update, "", "warn");
      } else if (shown(miner.name)) addLine(cell, miner.name);
      else if (update) addLine(cell, update, "warn");
      if (shown(miner.ip)) addLine(cell, miner.ip, "muted");
      if (shown(miner.pool)) {
        addLine(cell, miner.fallback ? `${miner.pool} fallback` : miner.pool, "muted");
      }
    }
    setTitle(cell, nameTitle(miner));
    return cell;
  }
  if (column === "freq") {
    if (!shown(miner.freq) && !shown(miner.mv)) cell.textContent = "-";
    else {
      if (shown(miner.freq)) addLine(cell, `${miner.freq} MHz`, miner.floor_alert ? "bad" : "");
      if (shown(miner.mv)) {
        const mvClass = miner.mv_alert ? "droop" : miner.floor_alert ? "bad" : "muted";
        addLine(cell, `${miner.mv} mV`, mvClass);
      }
    }
    setTitle(cell, miner.mv_title);
    return cell;
  }
  if (column === "asic") {
    if (!shown(miner.asic) && !shown(miner.vr)) cell.textContent = "-";
    else {
      if (shown(miner.asic)) addNote(cell, `${miner.asic}°C`, "asic", levelClass(miner.asic_level, false));
      if (shown(miner.vr)) addNote(cell, `${miner.vr}°C`, "vr", levelClass(miner.vr_level, true));
    }
    return cell;
  }
  if (column === "hash") {
    if (!shown(miner.hash) && !shown(miner.jth)) cell.textContent = "-";
    else {
      if (shown(miner.hash)) addLine(cell, miner.hash_label || `${miner.hash} GH/s`);
      if (shown(miner.jth)) addLine(cell, `${miner.jth} J/TH`, "muted");
    }
    setTitle(cell, miner.hash_title);
    return cell;
  }
  if (column === "watts") {
    if (!shown(miner.watts) && !shown(miner.vin)) cell.textContent = "-";
    else {
      if (shown(miner.watts)) addLine(cell, `${miner.watts} W`, miner.watts_alert ? "bad" : "");
      if (shown(miner.amps)) addLine(cell, `${miner.amps} A`, levelClass(miner.amps_level, true));
      if (shown(miner.vin)) addLine(cell, `${miner.vin} V`, miner.vin_alert ? "bad" : "muted");
    }
    setTitle(cell, miner.watts_title);
    return cell;
  }
  if (column === "best") {
    if (!shown(miner.best) && !shown(miner.session)) cell.textContent = "-";
    else {
      if (shown(miner.best)) addLine(cell, miner.best);
      if (shown(miner.session)) addNote(cell, miner.session, "session", "muted");
    }
    const titles = [];
    if (miner.best_title) titles.push(miner.best_title);
    if (miner.session_title) titles.push(`Session ${miner.session_title}`);
    setTitle(cell, titles.join("\n"));
    return cell;
  }
  if (column === "shares") {
    if (!shown(miner.shares) && !shown(miner.error)) cell.textContent = "-";
    else {
      if (shown(miner.shares)) addLine(cell, miner.shares);
      if (shown(miner.error)) addLine(cell, miner.error, miner.error_alert ? "bad" : "muted");
    }
    setTitle(cell, miner.shares_title);
    return cell;
  }
  if (column === "phase") {
    cell.className = "phase";
    const value = miner.phase;
    if (!shown(value)) {
      cell.textContent = "-";
      return cell;
    }
    const pill = document.createElement("span");
    const tag = PHASE_TAGS.has(miner.tag) ? miner.tag : "idle";
    pill.className = `phase-pill ${tag}`;
    pill.textContent = value;
    cell.appendChild(pill);
    if (shown(miner.reason)) addLine(cell, miner.reason, "muted reason");
    if (shown(miner.limit)) addLine(cell, `held back by ${miner.limit}`, "muted reason");
    setTitle(cell, miner.limit_title);
    return cell;
  }
  if (column === "up") cell.className = "quiet";
  const value = miner[column];
  cell.textContent = value == null || value === "" ? "-" : value;
  return cell;
}

function renderTable(miners) {
  const rows = miners.slice().sort(compareMiners);
  // Keep the clicked cell mounted so the browser can deliver a double-click.
  const key = `${sortColumn}|${sortDirection}|${JSON.stringify(rows)}`;
  syncSortHeaders();
  if (key === tableKey) {
    for (const tr of $("miner-body").rows) tr.classList.toggle("selected", tr.dataset.ip === selectedIp);
    $("empty").hidden = miners.length > 0;
    return;
  }
  tableKey = key;
  const body = $("miner-body");
  const scroll = $("table-scroll");
  const top = scroll.scrollTop;
  body.replaceChildren();
  rows.forEach((miner) => {
    const tr = document.createElement("tr");
    tr.className = `tag-${miner.tag || "idle"}`;
    if (miner.ip === selectedIp) tr.classList.add("selected");
    tr.dataset.ip = miner.ip;
    COLUMNS.forEach((column) => {
      tr.appendChild(renderCell(miner, column));
    });
    body.appendChild(tr);
  });
  scroll.scrollTop = top;
  $("empty").hidden = miners.length > 0;
  if (selectedIp && !miners.some((row) => row.ip === selectedIp)) selectedIp = "";
}

function appendLog(lines) {
  if (!lines || !lines.length) return;
  // Two snapshot calls can overlap and return the same lines, or an older
  // reply can land after a newer one. Keep only lines past the cursor.
  lines = lines.filter((line) => Number(line.id) > logCursor);
  if (!lines.length) return;
  const log = $("log");
  const stick = log.scrollHeight - log.scrollTop - log.clientHeight < 48;
  lines.forEach((line) => {
    const row = document.createElement("div");
    row.className = `log-line ${line.level || "info"}`;
    row.textContent = line.text;
    log.appendChild(row);
  });
  while (log.children.length > 500) log.removeChild(log.firstChild);
  if (stick) log.scrollTop = log.scrollHeight;
  logCursor = Math.max(logCursor, Number(lines[lines.length - 1].id) || 0);
}

function syncScan(scan) {
  const running = Boolean(scan && scan.running);
  if (running) {
    scanWasRunning = true;
    $("scan-progress").textContent = scan.message || "";
    $("scan-start").disabled = true;
    $("scan-start-ip").disabled = true;
    $("scan-end-ip").disabled = true;
    return;
  }
  if (!scanWasRunning) return;
  scanWasRunning = false;
  $("scan-start").disabled = false;
  $("scan-start-ip").disabled = false;
  $("scan-end-ip").disabled = false;
  $("scan-progress").textContent = "";
  closeModal("scan");
}

function renderNetwork(network) {
  if (!network) return;
  const diff = $("network-diff");
  diff.textContent = network.difficulty || "--";
  const label = diff.parentElement;
  label.hidden = network.difficulty_enabled === false;
  const exact = network.difficulty_title || "";
  label.title = exact
    ? `Difficulty a share must beat to find a block\n${exact}`
    : "Difficulty a share must beat to find a block";
  // One dot per pool the miners report, primary and fallback.
  const pools = $("network-pools");
  pools.replaceChildren();
  (network.pools || []).forEach((pool) => {
    const item = document.createElement("span");
    const state = pool.online === true ? "online" : pool.online === false ? "offline" : "unknown";
    item.className = `pool ${state}`;
    item.dataset.pool = pool.name;
    item.title = state === "online" ? "Online" : state === "offline" ? "Offline" : "Checking";
    item.textContent = pool.name;
    pools.appendChild(item);
  });
}

function addStat(parent, label, value, tone, title, unit) {
  const item = document.createElement("span");
  item.className = tone ? `stat ${tone}` : "stat";
  if (title) item.title = title;
  if (shown(label)) {
    const name = document.createElement("span");
    name.className = "stat-label";
    name.textContent = label;
    item.appendChild(name);
  }
  const figure = document.createElement("strong");
  figure.textContent = value;
  item.appendChild(figure);
  if (shown(unit)) item.append(document.createTextNode(unit));
  parent.appendChild(item);
}

function renderFleet(fleet, miners) {
  const strip = $("summary");
  const fleetEl = $("fleet");
  if (!fleetEl) return;
  if (!miners || !miners.length || !fleet) {
    if (strip) strip.hidden = true;
    fleetEl.hidden = true;
    fleetEl.replaceChildren();
    return;
  }
  fleetEl.replaceChildren();
  addStat(fleetEl, "Online", String(fleet.online));
  if (fleet.offline) addStat(fleetEl, "Offline", String(fleet.offline), "offline");
  if (shown(fleet.hash)) addStat(fleetEl, "Hash", fleet.hash);
  if (shown(fleet.watts)) addStat(fleetEl, "Power", `${fleet.watts} W`);
  if (shown(fleet.jth)) addStat(fleetEl, "", fleet.jth, "", "", "J/TH");
  if (shown(fleet.odds)) addStat(fleetEl, "Odds/yr", fleet.odds, "", fleet.odds_title);
  if (fleet.hold) addStat(fleetEl, "Holding", String(fleet.hold), "hold");
  if (fleet.trim) addStat(fleetEl, "Trimming", String(fleet.trim), "trim");
  fleetEl.hidden = false;
  if (strip) strip.hidden = false;
}

let configErrorShown = false;

function applySnapshot(snapshot) {
  // Never carry a selection or its open menu over to a replacement at the same IP.
  if (selectedIp) {
    const selected = selectedMiner();
    const next = (snapshot.miners || []).find((row) => row.ip === selectedIp);
    if (!selected || !next || next.row_id !== selected.row_id) {
      selectedIp = "";
      hideMenu();
    }
  }
  lastSnapshot = snapshot;
  if (snapshot.config_error && !configErrorShown) {
    configErrorShown = true;
    showNotice({
      title: "Config file damaged",
      message: snapshot.config_error,
      level: "error",
    });
  }
  applyControls(snapshot.controls || lastSnapshot.controls);
  renderTable(snapshot.miners || []);
  appendLog(snapshot.log || []);
  syncScan(snapshot.scan);
  renderNetwork(snapshot.network);
  renderFleet(snapshot.fleet, snapshot.miners || []);
}

function windowFocused() {
  return document.visibilityState === "visible" && document.hasFocus();
}

const TUNER_SNAPSHOT_TIMEOUT_MS = 2000;
const RECOVERY_SNAPSHOT_TIMEOUT_MS = 10_000;
const MAX_RECOVERY_READS = 3;
const TUNER_STATUSES = new Set(["idle", "running", "stopping", "resetting", "restarting"]);
let recoveryReads = 0;

function statusCheckAvailable() {
  return runAwaitingSnapshot && recoveryReads >= MAX_RECOVERY_READS && (!polling || polling.expired);
}

function syncStatusCheck() {
  $("check-status").hidden = !statusCheckAvailable();
}

async function readSnapshot(bridge, request) {
  try {
    const snapshot = await bridge.get_snapshot(logCursor, windowFocused());
    if (polling === request && Array.isArray(snapshot?.miners) && TUNER_STATUSES.has(snapshot.controls?.status)) {
      applySnapshot(snapshot);
      if (runAwaitingSnapshot) {
        runAwaitingSnapshot = false;
        recoveryReads = 0;
        applyControls(snapshot.controls);
      }
    }
  } catch (_error) {
    // A failed read cannot rearm Run.
  } finally {
    if (polling === request) {
      polling = null;
      syncStatusCheck();
    }
  }
}

async function poll(source = "timer") {
  const bridge = api();
  if (!bridge || (source !== "change" && polling && !polling.expired)) return;
  if (source === "manual" && !statusCheckAvailable()) return;
  const recovering = runAwaitingSnapshot && source === "timer";
  // pywebview cannot cancel a lost call. Bound unattended retries; an explicit
  // Check status can try again without replaying a tuner command.
  if (recovering && recoveryReads >= MAX_RECOVERY_READS) return;
  if (recovering) recoveryReads++;
  const request = { source, expired: false };
  polling = request;
  syncStatusCheck();
  const read = readSnapshot(bridge, request);
  if (!runAwaitingSnapshot && source !== "change") return read;

  // Let the timer retry after the deadline, but accept a late reply if no
  // newer poll has superseded it. Ordinary polls stay single-flight.
  let deadline;
  const timeout = new Promise((resolve) => {
    deadline = setTimeout(() => {
      request.expired = true;
      if (polling === request) syncStatusCheck();
      resolve();
    }, source === "change" ? TUNER_SNAPSHOT_TIMEOUT_MS : RECOVERY_SNAPSHOT_TIMEOUT_MS);
  });
  try {
    await Promise.race([read, timeout]);
  } finally {
    clearTimeout(deadline);
  }
}

function refreshTunerSnapshot() {
  // A tuner or active-roster change invalidates the old Run action and any
  // pending read. Only a current snapshot can rearm Run, even after a timeout.
  runAwaitingSnapshot = true;
  applyControls(lastSnapshot.controls);
  return poll("change");
}

function requireSelection(message) {
  const miner = selectedMiner();
  if (miner) return miner;
  showNotice({ title: "No Selection", message: message || "Please select a miner first.", level: "warning" });
  return null;
}

async function onRun() {
  const bridge = api();
  const run = $("run");
  if (!bridge || runBusy || run.disabled) return;
  const action = run.dataset.action || "start";
  runBusy = true;
  applyControls(lastSnapshot.controls);
  try {
    if (action === "stop") {
      await bridge.stop_autotuner();
    } else {
      let result = await bridge.start_autotuner();
      if (result && result.confirm) {
        const yes = await confirmAction(result.confirm);
        result = yes ? await bridge.start_autotuner(result.confirm.token) : null;
      }
      if (result && result.notice) showNotice(result.notice);
    }
    await refreshTunerSnapshot();
  } catch (_error) {
    // The next poll reconciles the button with the tuner.
  } finally {
    runBusy = false;
    applyControls(lastSnapshot.controls);
  }
}

async function restartAll() {
  const bridge = api();
  if (!bridge) return;
  const rowIds = lastSnapshot.miners.map((row) => row.row_id);
  const yes = await confirmAction({
    title: "Restart All Miners",
    message: "Restart every saved miner?",
    confirmLabel: "Restart",
    danger: true,
  });
  if (!yes) return;
  const result = await bridge.restart_all_miners(rowIds);
  if (result && result.notice) showNotice(result.notice);
  poll();
}

async function onReset() {
  const bridge = api();
  if (!bridge) return;
  const rowIds = lastSnapshot.miners.map((row) => row.row_id);
  const prompt = (lastSnapshot.prompts && lastSnapshot.prompts.baseline) || FALLBACK_PROMPT;
  const yes = await confirmAction({
    title: "Reset All to Baseline",
    message: prompt,
    confirmLabel: "Reset",
    danger: true,
  });
  if (!yes) return;
  const result = await bridge.reset_baseline(rowIds);
  if (result && result.notice) showNotice(result.notice);
  poll();
}

function openScan() {
  setFormError("scan-error", "");
  if (!scanWasRunning) $("scan-progress").textContent = "";
  const range = lastSnapshot.scan_range || {};
  if (!$("scan-start-ip").value.trim() && range.start) $("scan-start-ip").value = range.start;
  if (!$("scan-end-ip").value.trim() && range.end) $("scan-end-ip").value = range.end;
  openModal("scan");
}

async function submitScan(event) {
  event.preventDefault();
  const bridge = api();
  if (!bridge) return;
  const button = $("scan-start");
  button.disabled = true;
  setFormError("scan-error", "");
  try {
    const result = await bridge.start_scan($("scan-start-ip").value, $("scan-end-ip").value);
    if (!result.ok) {
      setFormError("scan-error", result.message);
      button.disabled = false;
      return;
    }
  } catch (_error) {
    button.disabled = false;
    return;
  }
  scanWasRunning = true;
  $("scan-progress").textContent = "Starting scan...";
  $("scan-start-ip").disabled = true;
  $("scan-end-ip").disabled = true;
  poll();
}

async function closeScan() {
  const bridge = api();
  if (!bridge) {
    closeModal("scan");
    return;
  }
  const result = await bridge.cancel_scan();
  if (!result.running) closeModal("scan");
  poll();
}

async function removeSelected() {
  hideMenu();
  const miner = requireSelection("Please select a miner to delete.");
  const bridge = api();
  if (!miner || !bridge) return;
  const yes = await confirmAction({
    title: "Delete Miner",
    message: `Remove ${miner.name} (${miner.ip})?`,
    confirmLabel: "Remove",
    danger: true,
  });
  if (!yes) return;
  const result = await bridge.remove_miner_address(miner.ip, miner.row_id);
  if (result && !result.ok && result.notice) showNotice(result.notice);
  if (result?.ok) refreshTunerSnapshot();
  else poll();
}

/* Limits screen: chip, regulator, firmware, and tuner limits */

let limitsLoaded = false;

function renderLimits(sections) {
  const body = $("limits-body");
  body.replaceChildren();
  sections.forEach((section) => {
    const card = document.createElement("section");
    card.className = "card limits-card";
    const title = document.createElement("h2");
    title.textContent = section.title;
    card.appendChild(title);
    if (section.intro) {
      const intro = document.createElement("p");
      intro.className = "card-sub";
      intro.textContent = section.intro;
      card.appendChild(intro);
    }
    const table = document.createElement("table");
    table.className = "limits-table";
    const tbody = document.createElement("tbody");
    section.rows.forEach(([name, value, note]) => {
      const row = document.createElement("tr");
      const label = document.createElement("th");
      label.scope = "row";
      label.textContent = name;
      const figure = document.createElement("td");
      figure.className = "limits-value";
      figure.textContent = value;
      const detail = document.createElement("td");
      detail.className = "limits-note";
      detail.textContent = note || "";
      row.append(label, figure, detail);
      tbody.appendChild(row);
    });
    table.appendChild(tbody);
    card.appendChild(table);
    body.appendChild(card);
  });
}

async function loadLimits() {
  const bridge = api();
  if (!bridge || limitsLoaded) return;
  const result = await bridge.get_hardware_limits();
  if (result && result.ok) {
    renderLimits(result.sections || []);
    limitsLoaded = true;
  }
}

function setMinerSaving(id, saving, label = "Saving...") {
  // Closing the dialog doesn't cancel a write already sent to the bridge.
  const form = $(`${id}-form`);
  form.querySelectorAll("input, select, button:not([data-close])").forEach((control) => {
    control.disabled = saving;
  });
  if (!saving && id === "tuner") {
    for (const field of tunerRows[tunerIndex].unused) tunerField(field).disabled = true;
  }
  form.querySelector("button[data-close]").textContent = saving ? "Close" : "Cancel";
  $(`${id}-submit`).textContent = saving ? label : "Save";
}

function activeMinerForm() {
  // The last visible modal is on top (notice, then confirmation, then forms).
  const modals = document.querySelectorAll(".modal:not([hidden])");
  const id = modals[modals.length - 1]?.id;
  return id === "edit" || id === "tuner" ? id : null;
}

function minerFormSession(id) {
  return id === "edit" ? editSession : tunerSession;
}

function focusMinerSave(id) {
  if (!id || id !== activeMinerForm()) return;
  const session = minerFormSession(id);
  if (!session?.saving && !session?.showSaveError) return;
  const form = $(`${id}-form`);
  const target = session.saving ? form.querySelector("button[data-close]") : $(`${id}-submit`);
  // Reveal the feedback above the actions as well as the focused button.
  form.scrollTop = form.scrollHeight;
  target.focus({ preventScroll: true });
  session.showSaveError = false;
}

function beginMinerSave(id, session, affectsTuning, label, metadataChanged = false) {
  session.saving = true;
  session.showSaveError = false;
  setFormError(`${id}-error`, "");
  setMinerSaving(id, true, label);
  focusMinerSave(id);
  return setTimeout(() => {
    // Even a dismissed save may have changed the workers or the saved row.
    if (affectsTuning) refreshTunerSnapshot();
    else if (metadataChanged) poll("change");
    if (session !== minerFormSession(id)) return;
    // No reply is not a refusal. Keep the submitted form locked until it settles.
    setFormError(`${id}-error`, "Could not confirm the save yet. Closing does not cancel it. Reopen settings to check what was saved before trying again.");
    focusMinerSave(id);
  }, MINER_SAVE_FEEDBACK_MS);
}

function finishMinerSave(id, session, timer, message) {
  clearTimeout(timer);
  if (session !== minerFormSession(id)) return;
  session.saving = false;
  setMinerSaving(id, false);
  setFormError(`${id}-error`, message);
  session.showSaveError = Boolean(message);
  focusMinerSave(id);
}

function completeMinerSave(id, session, affectsTuning, metadata) {
  if (session === minerFormSession(id)) {
    closeModal(id);
  } else {
    // A dismissed save may still retire a worker. Supersede any pending
    // snapshot, but leave a settled idle dashboard to its regular timer.
    const settled = !polling && !runBusy && !runAwaitingSnapshot;
    if (affectsTuning && settled && lastSnapshot.controls.status === "idle") return;
  }
  if (affectsTuning) refreshTunerSnapshot();
  else if (metadata) {
    const current = lastSnapshot.miners.find((row) => row.ip === session.ip && row.row_id === session.rowId);
    const alreadyRead = current?.name === metadata[0] && (current.repasted_on || "") === metadata[1];
    if (polling || !alreadyRead) poll("change");
  }
}

function openEdit() {
  const miner = requireSelection("Please select a miner first.");
  if (!miner) return;
  // The same address can be reopened before a previous save returns.
  editSession = { ip: miner.ip, rowId: miner.row_id, metadata: [miner.name, miner.repasted_on || ""] };
  $("edit-name").value = miner.name === "-" ? "" : miner.name;
  $("edit-ip").value = miner.ip;
  $("edit-repasted").value = miner.repasted_on || "";
  $("edit-repasted").max = localDay(new Date());
  setFormError("edit-error", "");
  setMinerSaving("edit", false);
  hideMenu();
  openModal("edit");
}

async function submitEdit(event) {
  event.preventDefault();
  const bridge = api();
  const session = editSession;
  if (!bridge || !session || $("edit-submit").disabled) return;
  const newIp = $("edit-ip").value.trim();
  const affectsTuning = newIp !== session.ip;
  const nickname = $("edit-name").value;
  const repasted = $("edit-repasted").value;
  const metadata = nickname !== session.metadata[0] || repasted !== session.metadata[1] ? [nickname, repasted] : null;
  const timer = beginMinerSave("edit", session, affectsTuning, affectsTuning ? "Checking board..." : "Saving...", Boolean(metadata));
  let message;
  try {
    const result = await bridge.edit_miner(
      session.ip, nickname, newIp, repasted, session.rowId, session.metadata,
    );
    if (!result.ok) {
      message = result.message;
      // The form may have been reopened from a stale row. Read back without
      // treating the refusal as a write or replacing a pending change read.
      if (session === editSession && (polling?.source !== "change" || polling.expired)) poll("change");
      return;
    }
    completeMinerSave("edit", session, affectsTuning, metadata);
  } catch {
    if (affectsTuning) refreshTunerSnapshot();
    else if (metadata) poll("change");
    message = "Could not confirm the save. Check the miner list before trying again.";
  } finally {
    finishMinerSave("edit", session, timer, message);
  }
}

async function restartSelected() {
  hideMenu();
  const miner = requireSelection("Please select a miner first.");
  const bridge = api();
  if (!miner || !bridge) return;
  const yes = await confirmAction({
    title: "Restart Miner",
    message: `Restart ${miner.name} (${miner.ip})?`,
    confirmLabel: "Restart",
    danger: true,
  });
  if (!yes) return;
  const result = await bridge.restart_miner(miner.ip, miner.row_id);
  if (result && result.notice) showNotice(result.notice);
  poll();
}

async function resetSelected() {
  hideMenu();
  const miner = requireSelection("Please select a miner first.");
  const bridge = api();
  if (!miner || !bridge) return;
  const template = (lastSnapshot.prompts && lastSnapshot.prompts.miner_baseline) || FALLBACK_MINER_PROMPT;
  const fields = {
    miner: `${miner.name} (${miner.ip})`,
    board: miner.board || "Gamma 601",
    stock: miner.stock || "525 MHz / 1150 mV",
  };
  const yes = await confirmAction({
    title: "Reset Miner to Baseline",
    // Format only the template, never placeholders or $ sequences in a nickname.
    message: template.replace(/\{(miner|board|stock)\}/g, (_, key) => fields[key]),
    confirmLabel: "Reset",
    danger: true,
  });
  if (!yes) return;
  const result = await bridge.reset_miner_baseline(miner.ip, miner.row_id);
  if (result && result.notice) showNotice(result.notice);
  poll();
}

async function openGlobal() {
  const bridge = api();
  if (!bridge) return;
  setFormError("global-error", "");
  const result = await bridge.get_global_settings();
  if (!result.ok) {
    showNotice(result.notice || { title: "Error", message: result.message });
    return;
  }
  const settings = result.settings || {};
  GLOBAL_FIELDS.forEach((key) => {
    $(key).value = settings[key] == null ? "" : settings[key];
  });
  $("flatline_detection_enabled").checked = Boolean(settings.flatline_detection_enabled);
  $("fast_start").checked = settings.fast_start === true;
  $("continue_from_live").checked = settings.continue_from_live !== false;
  fillSelect($("default_mode"), settings.modes || [], settings.default_mode);
  INTERNET_SWITCHES.forEach((key) => {
    $(key).checked = settings[key] !== false;
  });
  openModal("global");
  $("voltage_step").focus();
}

async function submitGlobal(event) {
  event.preventDefault();
  const bridge = api();
  if (!bridge) return;
  const settings = {};
  GLOBAL_FIELDS.forEach((key) => {
    settings[key] = $(key).value.trim();
  });
  settings.flatline_detection_enabled = $("flatline_detection_enabled").checked;
  settings.fast_start = $("fast_start").checked;
  settings.continue_from_live = $("continue_from_live").checked;
  if ($("default_mode").value) settings.default_mode = $("default_mode").value;
  INTERNET_SWITCHES.forEach((key) => {
    settings[key] = $(key).checked;
  });
  const result = await bridge.save_global_settings(settings);
  if (!result.ok) {
    setFormError("global-error", result.message);
    return;
  }
  closeModal("global");
  poll();
}

function tunerField(name) {
  return $(`tune-${name}`);
}

function fillSelect(select, options, value) {
  select.replaceChildren();
  options.forEach((option) => {
    const item = document.createElement("option");
    item.value = option.key;
    item.textContent = option.name;
    select.appendChild(item);
  });
  if (value) select.value = value;
}

// True when every limit this board uses matches the mode's preset.
function matchesPreset(row) {
  const preset = (row.presets || {})[row.mode];
  if (!preset) return true;
  return TUNER_FIELDS.every((field) => {
    if (row.unused.includes(field)) return true;
    const typed = tunerField(field).value.trim();
    return typed === "" ? preset[field] === "" : Number(typed) === Number(preset[field]);
  });
}

function showModeNote(row) {
  const mode = tunerModes.find((item) => item.key === row.mode);
  const fan = row.mode === "max_hashrate" ? "100% fan. Custom cooling required." : "AxeOS auto fan.";
  $("tuner-mode-note").textContent = mode && matchesPreset(row) ? mode.summary : `Custom limits. ${fan}`;
}

async function changeTunerMode() {
  const row = tunerRows[tunerIndex];
  if (!row) return;
  const select = $("tune-mode");
  const next = select.value;
  const mode = tunerModes.find((item) => item.key === next);
  const yes = await confirmAction({
    title: "Change Mode",
    message: `Replace ${row.name}'s limits with the ${mode ? mode.name : next} preset?\n\n${mode ? mode.summary : ""}\n\nSave keeps them; Cancel leaves this miner as it was.`,
    danger: next === "max_hashrate",
    confirmLabel: "Replace",
  });
  if (!yes) {
    select.value = row.mode;
    return;
  }
  row.mode = next;
  const preset = (row.presets || {})[next] || {};
  TUNER_FIELDS.forEach((field) => {
    if (!row.unused.includes(field) && field in preset) tunerField(field).value = preset[field];
  });
  validateTuner();
  storeTunerForm();
}

function storeTunerForm() {
  if (tunerIndex < 0 || !tunerRows[tunerIndex]) return;
  const row = tunerRows[tunerIndex];
  const box = $("tune-enabled");
  row.enabled = box.checked && !box.disabled;
  TUNER_FIELDS.forEach((field) => {
    if (row.unused.includes(field)) return;
    row.fields[field] = tunerField(field).value.trim();
  });
}

function validateTuner() {
  // Replacing a number briefly empties the input. Only the checkbox changes consent.
  const row = tunerRows[tunerIndex];
  if (row) showModeNote(row);
}

function showTuner(index) {
  tunerIndex = index;
  const row = tunerRows[index];
  setMinerSaving("tuner", false);
  $("tuner-title").textContent = row.label;
  $("tune-enabled").checked = Boolean(row.enabled);
  fillSelect($("tune-mode"), tunerModes, row.mode);
  TUNER_FIELDS.forEach((field) => {
    const input = tunerField(field);
    const unused = row.unused.includes(field);
    input.placeholder = unused ? "No sensor" : "";
    input.value = unused || row.fields[field] == null ? "" : row.fields[field];
  });
  tunerField("max_core_amps").closest("label").title = row.ampsNote;
  if (row.freqHint) $("tuner-freq-hint").textContent = row.freqHint;
  if (row.voltHint) $("tuner-volt-hint").textContent = row.voltHint;
  $("tuner-board-note").hidden = !row.experimental;
  validateTuner();
  Array.from($("tuner-list").children).forEach((button, buttonIndex) => {
    button.classList.toggle("selected", buttonIndex === index);
  });
}

function renderTunerList() {
  const list = $("tuner-list");
  list.replaceChildren();
  tunerRows.forEach((row, index) => {
    const button = document.createElement("button");
    button.type = "button";
    const name = document.createElement("span");
    name.className = "tuner-name";
    name.textContent = row.name || row.ip;
    button.append(name);
    if (row.ip && row.ip !== row.name) {
      const address = document.createElement("span");
      address.className = "tuner-ip";
      address.textContent = row.ip;
      button.append(address);
    }
    button.addEventListener("click", () => {
      if (index === tunerIndex) return;
      storeTunerForm();
      showTuner(index);
    });
    list.appendChild(button);
  });
}

async function openTuner(ip = "") {
  const bridge = api();
  if (!bridge) return;
  const session = tunerSession = {};
  setFormError("tuner-error", "");
  // The backend keeps one draft. Share the read so an older click cannot
  // supersede the latest click's draft if bridge calls execute out of order.
  const request = tunerOpenPending ??= Promise.resolve().then(() => bridge.get_autotuner_settings());
  let result;
  try {
    result = await request;
  } catch {
    if (session === tunerSession) {
      showNotice({ title: "AutoTuner Settings", message: "Could not open settings. Please try again.", level: "error" });
    }
    return;
  } finally {
    if (tunerOpenPending === request) tunerOpenPending = null;
  }
  if (session !== tunerSession) return;
  if (!result.ok) {
    showNotice(result.notice || { title: "No Miners Found", message: result.message, level: "warning" });
    return;
  }
  session.draft = result.draft;
  tunerModes = result.modes || [];
  tunerRows = (result.miners || []).map((miner) => ({
    ip: miner.ip,
    name: miner.name || miner.label || miner.ip,
    label: miner.label,
    enabled: Boolean(miner.enabled),
    board: miner.board,
    reviewed: { ...miner.fields },
    fields: { ...miner.fields },
    unused: miner.unused || [],
    mode: miner.mode || "",
    presets: miner.presets || {},
    ampsNote: miner.amps_note || "",
    freqHint: miner.freq_hint || "",
    voltHint: miner.volt_hint || "",
    experimental: Boolean(miner.experimental),
  }));
  const index = ip ? tunerRows.findIndex((row) => row.ip === ip) : 0;
  if (index < 0 || !tunerRows.length) return;
  tunerIndex = -1;
  tunerClipboard = null;
  renderTunerList();
  openModal("tuner");
  showTuner(index);
}

const LIMIT_LABELS = {
  min_freq: ["Minimum frequency", "MHz"], start_freq: ["Start frequency", "MHz"], max_freq: ["Maximum frequency", "MHz"],
  min_volt: ["Minimum voltage", "mV"], start_volt: ["Start voltage", "mV"], max_volt: ["Maximum voltage", "mV"],
  max_temp: ["ASIC temperature", "°C"], max_vr_temp: ["Regulator temperature", "°C"], max_watts: ["Power", "W"],
  min_input_voltage: ["Input floor", "V"], max_error_percentage: ["Errors", "%"],
  max_droop_mv: ["Droop", "mV"], max_core_amps: ["Core current", "A"],
};

function limitChanges(row, before, after) {
  const changes = [];
  for (const field of TUNER_FIELDS) {
    if (row.unused.includes(field)) continue;
    const old = before[field];
    const next = after[field];
    if (old === next || (old && next && Number(old) === Number(next))) continue;
    const [label, unit] = LIMIT_LABELS[field];
    const raised = !old || (field === "min_input_voltage" ? Number(next) < Number(old) : Number(next) > Number(old));
    changes.push({ field, text: `${label}: ${old || "—"} → ${next || "—"} ${unit}`, raised });
  }
  return changes;
}

function copyTuner() {
  storeTunerForm();
  const { name, board, mode, fields, unused } = tunerRows[tunerIndex];
  if (TUNER_FIELDS.some((key) => !unused.includes(key) && (!fields[key] || !Number.isFinite(Number(fields[key]))))) {
    tunerClipboard = null;
    showNotice({ title: "Incomplete limits", message: "Enter a number for each available limit before copying." });
    return;
  }
  tunerClipboard = { name, board, mode, fields: { ...fields } };
}

async function pasteTuner() {
  const source = tunerClipboard;
  if (!source) {
    showNotice({ title: "No Data", message: "No row has been copied yet.", level: "warning" });
    return;
  }
  storeTunerForm();
  const row = tunerRows[tunerIndex];
  if (!source.board || source.board !== row.board || !source.mode || source.mode !== row.mode) {
    showNotice({ title: "Incompatible limits", message: "Paste only between miners with the same board and mode. To change modes, select a preset first." });
    return;
  }
  const changes = limitChanges(row, row.fields, source.fields);
  if (!changes.length) {
    showNotice({ title: "No changes", message: "These limits already match." });
    return;
  }
  const raised = limitChanges(row, row.reviewed, source.fields).filter((item) => item.raised);
  const danger = changes.some((change) => change.raised || raised.some((item) => item.field === change.field));
  const yes = await confirmAction({
    title: `Paste limits from ${source.name} to ${row.name}?`,
    message: changes.map((change) => change.text).join("\n") +
      (danger ? "\n\nCheck the receiving miner’s cooling, supply and wiring first." : "") +
      "\n\nMode and tuning selection stay unchanged. Save to apply.",
    confirmLabel: danger ? "Accept higher limits" : "Paste", danger,
  });
  if (!yes || row !== tunerRows[tunerIndex]) return;
  for (const field of TUNER_FIELDS) {
    if (!row.unused.includes(field)) tunerField(field).value = source.fields[field];
  }
  validateTuner();
  storeTunerForm();
  // Only the changes actually shown in this preview have been acknowledged.
  for (const { field } of changes) row.reviewed[field] = row.fields[field];
}

async function submitTuner(event) {
  event.preventDefault();
  const bridge = api();
  const session = tunerSession;
  const button = $("tuner-submit");
  if (!bridge || !session?.draft || button.disabled || confirmResolver || $("tuner").hidden) return;
  storeTunerForm();
  const warnings = [];
  for (const [index, row] of tunerRows.entries()) {
    for (const key of TUNER_FIELDS) {
      if (row.unused.includes(key)) continue;
      const value = row.fields[key];
      if ((!value && row.enabled) || (value && !Number.isFinite(Number(value)))) {
        showTuner(index);
        setFormError("tuner-error", `${row.name}: enter a number for ${LIMIT_LABELS[key][0]}.`);
        tunerField(key).focus();
        return;
      }
    }
    const increases = limitChanges(row, row.reviewed, row.fields).filter((item) => item.raised);
    if (increases.length) warnings.push(`${row.label}\n${increases.map((item) => item.text).join("\n")}`);
  }
  const payload = tunerRows.map(({ ip, enabled, mode, fields }) => ({ ip, enabled, mode, fields: { ...fields } }));
  if (warnings.length) {
    const yes = await confirmAction({
      title: "Allow higher limits?",
      message: `${warnings.join("\n\n")}\n\nCheck cooling, power supply and wiring before saving.`,
      danger: true, confirmLabel: "Save higher limits",
    });
    if (!yes || session !== tunerSession) return;
  }
  const timer = beginMinerSave("tuner", session, true);
  let message;
  try {
    const result = await bridge.save_autotuner_settings(payload, session.draft);
    if (!result.ok) {
      message = result.message;
      return;
    }
    completeMinerSave("tuner", session, true);
  } catch {
    refreshTunerSnapshot();
    message = "Could not confirm the save. Reopen AutoTuner Settings to check what was saved.";
  } finally {
    finishMinerSave("tuner", session, timer, message);
  }
}

async function setFullscreen(enabled) {
  const bridge = api();
  fullscreen = Boolean(enabled);
  if (bridge) {
    const result = await bridge.set_fullscreen(fullscreen);
    if (result && result.ok === false) fullscreen = !fullscreen;
    else if (result && typeof result.fullscreen === "boolean") fullscreen = result.fullscreen;
  }
  const label = fullscreen ? "Exit fullscreen" : "Fullscreen";
  const button = $("fullscreen");
  button.setAttribute("aria-label", label);
  button.title = label;
  button.querySelector(".icon-expand").hidden = fullscreen;
  button.querySelector(".icon-compress").hidden = !fullscreen;
  document.body.classList.toggle("fullscreen", fullscreen);
}

function showRowMenu(event) {
  hideSettingsMenu();
  const menu = $("row-menu");
  menu.hidden = false;
  const rect = menu.getBoundingClientRect();
  const left = Math.min(event.clientX, window.innerWidth - rect.width - 8);
  const top = Math.min(event.clientY, window.innerHeight - rect.height - 8);
  menu.style.left = `${Math.max(8, left)}px`;
  menu.style.top = `${Math.max(8, top)}px`;
  setTimeout(() => {
    document.removeEventListener("pointerdown", hideMenuOnAway, true);
    document.addEventListener("pointerdown", hideMenuOnAway, true);
  }, 0);
}

function bind() {
  $("fullscreen").addEventListener("click", () => setFullscreen(!fullscreen));
  $("settings-open").addEventListener("click", toggleSettingsMenu);
  $("scan-open").addEventListener("click", openScan);
  $("empty-scan").addEventListener("click", openScan);
  $("run").addEventListener("click", onRun);
  $("check-status").addEventListener("click", () => poll("manual"));
  $("scan-form").addEventListener("submit", submitScan);
  $("scan-cancel").addEventListener("click", closeScan);
  $("edit-form").addEventListener("submit", submitEdit);
  $("global-form").addEventListener("submit", submitGlobal);
  $("setup-form").addEventListener("submit", submitSetup);
  document
    .querySelectorAll('#setup-form input[type="radio"], #setup-ack')
    .forEach((input) => input.addEventListener("change", previewSetup));
  $("tuner-form").addEventListener("submit", submitTuner);
  for (const id of ["edit", "tuner"]) {
    $(`${id}-error`).setAttribute("role", "alert");
    $(`${id}-submit`).setAttribute("aria-describedby", `${id}-error`);
  }
  $("tuner-copy").addEventListener("click", copyTuner);
  $("tuner-paste").addEventListener("click", pasteTuner);
  TUNER_FIELDS.forEach((field) => {
    tunerField(field).addEventListener("input", validateTuner);
  });
  $("tune-mode").addEventListener("change", changeTunerMode);
  $("confirm-ok").addEventListener("click", () => settleConfirm(true));
  $("confirm-cancel").addEventListener("click", () => settleConfirm(false));
  $("notice-ok").addEventListener("click", () => closeModal("notice"));

  document.querySelectorAll("[data-close]").forEach((element) => {
    element.addEventListener("click", () => {
      const id = element.getAttribute("data-close");
      if (id === "scan") closeScan();
      else if (id === "confirm") settleConfirm(false);
      else closeModal(id);
    });
  });

  $("settings-menu").addEventListener("click", (event) => {
    if (!$("notice").hidden) return;
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    const action = button.getAttribute("data-settings");
    if (!action) return;
    hideSettingsMenu();
    if (action === "global") openGlobal();
    if (action === "tuner") openTuner();
    if (action === "restart-all") restartAll();
    if (action === "reset") onReset();
  });

  $("row-menu").addEventListener("click", (event) => {
    if (!$("notice").hidden) return;
    const action = event.target.getAttribute("data-menu");
    if (action === "edit") openEdit();
    if (action === "restart") restartSelected();
    if (action === "reset-miner") resetSelected();
    if (action === "remove") removeSelected();
  });

  $("miner-body").addEventListener("click", (event) => {
    const row = event.target.closest("tr");
    if (!row) return;
    selectedIp = row.dataset.ip;
    renderTable(lastSnapshot.miners || []);
  });
  document.addEventListener("pointerdown", (event) => {
    if (event.target.closest("#miner-body tr")) return;
    if (event.target.closest("#row-menu")) return;
    if (event.target.closest(".modal:not([hidden])")) return;
    clearSelection();
  }, true);
  $("miner-body").addEventListener("dblclick", (event) => {
    const row = event.target.closest("tr");
    if (!row || !row.dataset.ip) return;
    selectedIp = row.dataset.ip;
    renderTable(lastSnapshot.miners || []);
    openTuner(selectedIp);
  });
  $("miner-body").addEventListener("contextmenu", (event) => {
    const row = event.target.closest("tr");
    if (!row) return;
    event.preventDefault();
    selectedIp = row.dataset.ip;
    renderTable(lastSnapshot.miners || []);
    showRowMenu(event);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.repeat) {
      const id = activeMinerForm();
      // A held Enter must not activate Close or Save after save feedback moves focus.
      if (id && (event.target === $(`${id}-submit`) ||
          (minerFormSession(id)?.saving && event.target.matches?.(`button[data-close="${id}"]`)))) {
        event.preventDefault();
        return;
      }
    }
    if (!$("notice").hidden) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeModal("notice");
        return;
      }
      if (event.key === "Tab") {
        // OK is the only focusable control in the notice.
        event.preventDefault();
        $("notice-ok").focus();
        return;
      }
    }
    if (event.key === "Tab" && !$("confirm").hidden) {
      // The two confirmation buttons are the only active controls during review.
      event.preventDefault();
      const cancel = $("confirm-cancel");
      (document.activeElement === cancel ? $("confirm-ok") : cancel).focus();
      return;
    }
    if (event.key === "Tab") {
      const id = activeMinerForm();
      if (id && minerFormSession(id)?.saving) {
        event.preventDefault();
        focusMinerSave(id);
        return;
      }
    }
    if (event.key === "Escape") {
      if (!$("settings-menu").hidden) {
        hideSettingsMenu();
        return;
      }
      if (!$("row-menu").hidden) {
        hideMenu();
        clearSelection();
        return;
      }
      if (!$("confirm").hidden) {
        settleConfirm(false);
        return;
      }
      const open = ["tuner", "global", "edit", "scan"].find((id) => !$(id).hidden);
      if (open === "scan") {
        closeScan();
        return;
      }
      if (open) {
        closeModal(open);
        return;
      }
      if (fullscreen) setFullscreen(false);
      return;
    }
    if (event.key === "F11") {
      event.preventDefault();
      setFullscreen(!fullscreen);
    }
  });
  window.addEventListener("resize", () => {
    hideMenu();
    hideSettingsMenu();
  });
  document.querySelector(".table-card").addEventListener("scroll", () => {
    hideMenu();
    hideSettingsMenu();
  }, true);
  document.querySelectorAll("[data-sort]").forEach((button) => {
    button.addEventListener("click", () => {
      const column = button.getAttribute("data-sort");
      if (sortColumn === column) {
        sortDirection = sortDirection === "asc" ? "desc" : "asc";
      } else {
        sortColumn = column;
        sortDirection = NUMERIC_COLUMNS.has(column) ? "desc" : "asc";
      }
      renderTable(lastSnapshot.miners || []);
    });
  });
}

let setupModes = [];

function checkedValue(name) {
  const input = document.querySelector(`input[name="${name}"]:checked`);
  return input ? input.value : "";
}

// Mirrors dashboard.setup_mode: Max hashrate needs custom cooling and an OK.
function setupModeKey() {
  const cooling = checkedValue("setup-cooling");
  const goal = checkedValue("setup-goal");
  if (!cooling || !goal) return "";
  if (goal === "efficiency") return "efficiency";
  if (goal === "hashrate" && cooling === "custom" && $("setup-ack").checked) return "max_hashrate";
  return "balanced";
}

function previewSetup() {
  const cooling = checkedValue("setup-cooling");
  const goal = checkedValue("setup-goal");
  $("setup-ack-label").hidden = !(goal === "hashrate" && cooling === "custom");
  const key = setupModeKey();
  const mode = setupModes.find((item) => item.key === key);
  let text = mode ? `New miners start in ${mode.name} mode. ${mode.summary}` : "";
  if (goal === "hashrate" && key === "balanced") {
    text += cooling === "custom"
      ? " Tick the box above for Max hashrate."
      : " Max hashrate is for custom cooling only.";
  }
  $("setup-mode").textContent = text;
}

async function checkSetup() {
  const bridge = api();
  if (!bridge || !bridge.get_setup_state) return;
  const state = await bridge.get_setup_state();
  if (!state || !state.ok || state.setup_done) return;
  setupModes = state.modes || [];
  setFormError("setup-error", "");
  previewSetup();
  openModal("setup");
}

async function submitSetup(event) {
  event.preventDefault();
  const bridge = api();
  if (!bridge) return;
  const result = await bridge.complete_setup({
    cooling: checkedValue("setup-cooling"),
    goal: checkedValue("setup-goal"),
    acknowledged: $("setup-ack").checked,
    supply_watts: $("setup-watts").value.trim(),
    network_stats: $("setup-network-stats").checked,
    pool_check: $("setup-pool-check").checked,
    firmware_check: $("setup-firmware-check").checked,
  });
  if (!result || !result.ok) {
    setFormError("setup-error", (result && result.message) || "Setup was not saved.");
    return;
  }
  closeModal("setup");
  openScan();
}

function startPolling() {
  if (pollStarted) return;
  pollStarted = true;
  poll();
  setInterval(poll, 500);
  checkSetup();
}

bind();
if (api()) startPolling();
else window.addEventListener("pywebviewready", startPolling);
