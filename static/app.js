// Frontend PWA Tapo Tempo

let appState = null;
let localSchedules = [];
let localColors = { "1": true, "2": true, "3": false };
let historyCache = [];
let chartDays = 7;
let activeChartTab = "step";
let onChartInstance = null;

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/static/sw.js").catch(() => {});
}

function showToast(msg, type = "info") {
  const el = document.getElementById("toast");
  const colors = {
    info: "bg-slate-800 text-white border border-slate-700",
    success: "bg-emerald-700 text-white border border-emerald-500",
    error: "bg-rose-700 text-white border border-rose-500",
    warn: "bg-amber-700 text-white border border-amber-500",
  };
  el.className = `fixed bottom-6 left-1/2 -translate-x-1/2 z-50 px-4 py-2.5 rounded-xl shadow-2xl text-xs font-semibold transition-all duration-300 ${colors[type] || colors.info}`;
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.add("hidden"), 3500);
}

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== null) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || data.error || `Erreur HTTP ${res.status}`);
  }
  return data;
}

function renderTempoBadge(code, label) {
  const badge = document.getElementById("tempo-badge");
  if (code === 1) {
    badge.className = "px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-sky-600 text-white border border-sky-400";
    badge.textContent = "Tempo : Bleu";
  } else if (code === 2) {
    badge.className = "px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-slate-100 text-slate-900 border border-white";
    badge.textContent = "Tempo : Blanc";
  } else if (code === 3) {
    badge.className = "px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-rose-600 text-white border border-rose-400";
    badge.textContent = "Tempo : Rouge";
  } else {
    badge.className = "px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-slate-800 text-slate-300 border border-slate-700";
    badge.textContent = `Tempo : ${label || "?"}`;
  }
}

function renderColorButtons() {
  ["1", "2", "3"].forEach((code) => {
    const active = !!localColors[code];
    const btn = document.getElementById(`btn-color-${code}`);
    const lbl = document.getElementById(`label-color-${code}`);
    if (active) {
      btn.className = "p-3 rounded-xl border border-emerald-500/70 bg-emerald-950/50 text-emerald-200 text-center transition flex flex-col items-center space-y-1 shadow";
      lbl.textContent = "✅ Autorisé";
    } else {
      btn.className = "p-3 rounded-xl border border-slate-700 bg-slate-950/70 text-slate-400 text-center transition flex flex-col items-center space-y-1";
      lbl.textContent = "⛔ Bloqué";
    }
  });
}

function renderSchedules() {
  const container = document.getElementById("schedules-list");
  if (!localSchedules.length) {
    container.innerHTML = `<p class="text-xs text-slate-500 italic">Aucune plage définie.</p>`;
    return;
  }
  container.innerHTML = localSchedules
    .map(
      (slot, idx) => `
    <div class="flex items-center justify-between gap-2 p-2.5 rounded-xl bg-slate-950 border border-slate-800">
      <div class="flex items-center space-x-2">
        <input type="checkbox" ${slot.enabled !== false ? "checked" : ""}
               onchange="localSchedules[${idx}].enabled = this.checked"
               class="rounded bg-slate-900 border-slate-700 text-brand-600">
        <input type="time" value="${slot.start || "22:00"}"
               onchange="localSchedules[${idx}].start = this.value"
               class="px-2 py-1 rounded-lg bg-slate-900 border border-slate-700 text-xs text-white">
        <span class="text-xs text-slate-400">→</span>
        <input type="time" value="${slot.end || "06:00"}"
               onchange="localSchedules[${idx}].end = this.value"
               class="px-2 py-1 rounded-lg bg-slate-900 border border-slate-700 text-xs text-white">
      </div>
      <button onclick="removeScheduleSlot(${idx})"
              class="px-2 py-1 text-xs text-rose-400 hover:text-rose-300">✕</button>
    </div>
  `
    )
    .join("");
}

function renderLogs(logs) {
  const el = document.getElementById("logs-list");
  if (!logs || !logs.length) {
    el.innerHTML = `<p class="text-slate-500 italic">Aucune entrée.</p>`;
    return;
  }
  el.innerHTML = logs
    .map((l) => {
      const color =
        l.level === "ERROR"
          ? "text-rose-400"
          : l.level === "WARNING"
          ? "text-amber-300"
          : "text-slate-300";
      return `<div class="border-b border-slate-800/60 pb-1"><span class="text-slate-500">${l.timestamp}</span> <span class="${color}">${l.message}</span></div>`;
    })
    .join("");
}

function renderDevices(devices, selectedDevice) {
  const container = document.getElementById("devices-container");
  const list = document.getElementById("devices-list");
  if (!devices || !devices.length) {
    container.classList.add("hidden");
    return;
  }
  container.classList.remove("hidden");
  list.innerHTML = devices
    .map((d, idx) => {
      const isSelected = selectedDevice && selectedDevice.device_id === d.device_id;
      const border = isSelected
        ? "border-brand-500 bg-brand-600/15"
        : "border-slate-800 bg-slate-950";
      return `
      <button onclick="selectDevice(${idx})"
              class="w-full text-left p-2.5 rounded-xl border ${border} flex items-center justify-between transition">
        <div>
          <div class="text-xs font-bold text-white">${d.alias}</div>
          <div class="text-[10px] text-slate-400">${d.model || d.device_type} · ${d.online ? "🟢 En ligne" : "🔴 Hors ligne"}</div>
        </div>
        <span class="text-xs font-semibold ${isSelected ? "text-brand-400" : "text-slate-500"}">
          ${isSelected ? "✓ Sélectionnée" : "Choisir"}
        </span>
      </button>
    `;
    })
    .join("");
}

async function refreshStatus() {
  try {
    const data = await api("/api/status");
    appState = data;
    const cfg = data.config;
    const decision = data.decision;

    // Header badges
    renderTempoBadge(decision.tempo_code, decision.tempo_label);
    const hdrBadge = document.getElementById("header-status-badge");
    if (cfg.enabled) {
      hdrBadge.innerHTML = `<span class="w-2 h-2 rounded-full bg-emerald-400"></span><span>Actif</span>`;
      document.getElementById("bypass-active-bar").classList.remove("hidden");
      document.getElementById("bypass-paused-banner").classList.add("hidden");
    } else {
      hdrBadge.innerHTML = `<span class="w-2 h-2 rounded-full bg-amber-400"></span><span>Débrayé</span>`;
      document.getElementById("bypass-active-bar").classList.add("hidden");
      document.getElementById("bypass-paused-banner").classList.remove("hidden");
    }

    // Selected device & state
    const dev = cfg.selected_device;
    document.getElementById("selected-device-name").textContent =
      (cfg.provider === "webhook")
        ? "Webhook Alexa / Voice Monkey"
        : dev
        ? `${dev.alias} (${dev.model || "Tapo"})`
        : "Aucune prise sélectionnée";

    const pill = document.getElementById("plug-state-pill");
    if (cfg.last_known_plug_state === true) {
      pill.className = "inline-flex items-center px-3 py-1 rounded-full text-xs font-bold bg-emerald-950 text-emerald-300 border border-emerald-600";
      pill.textContent = "⚡ Allumée";
    } else if (cfg.last_known_plug_state === false) {
      pill.className = "inline-flex items-center px-3 py-1 rounded-full text-xs font-bold bg-slate-800 text-slate-300 border border-slate-700";
      pill.textContent = "⭘ Éteinte";
    } else {
      pill.className = "inline-flex items-center px-3 py-1 rounded-full text-xs font-bold bg-slate-800 text-slate-400 border border-slate-700";
      pill.textContent = "État : Inconnu";
    }

    document.getElementById("last-sync-text").textContent = cfg.last_sync
      ? `Maj : ${cfg.last_sync.slice(11, 19)}`
      : "Jamais synchronisé";

    document.getElementById("decision-reason").textContent = decision.reason;
    const tCache = cfg.tempo_cache || {};
    document.getElementById("tomorrow-tempo").textContent = tCache.tomorrow_label || "Non publié";

    // Colors & schedules
    localColors = { ...(cfg.allowed_colors || { "1": true, "2": true, "3": false }) };
    renderColorButtons();

    localSchedules = JSON.parse(JSON.stringify(cfg.schedules || []));
    renderSchedules();

    // Form fields
    const provider = cfg.provider || "smartthings";
    document.getElementById("select-provider").value = provider;
    onProviderChange(false);

    const oauthPill = document.getElementById("oauth-status-pill");
    if (cfg.has_smartthings_oauth) {
      oauthPill.className = "text-[11px] font-semibold text-emerald-400";
      oauthPill.textContent = "✅ Connecté (auto-renouvelé)";
    } else if (cfg.has_smartthings_token) {
      oauthPill.className = "text-[11px] font-semibold text-amber-300";
      oauthPill.textContent = "⏳ Jeton temporaire 24h";
    } else {
      oauthPill.className = "text-[11px] font-semibold text-slate-400";
      oauthPill.textContent = "Non connecté";
    }

    document.getElementById("input-webhook-on").value = cfg.webhook_on_url || "";
    document.getElementById("input-webhook-off").value = cfg.webhook_off_url || "";
    document.getElementById("input-st-client-id").value = cfg.smartthings_client_id || "";
    document.getElementById("input-st-client-secret").placeholder = cfg.oauth_configured
      ? "Client Secret enregistré (laisser vide)"
      : "Client Secret SmartThings";
    document.getElementById("input-st-token").placeholder = cfg.has_smartthings_token
      ? "Token enregistré (laisser vide si inchangé)"
      : "Collez votre token SmartThings";
    document.getElementById("input-email").value = cfg.email || "";
    document.getElementById("input-ntfy").value = cfg.ntfy_topic || "";
    document.getElementById("chk-notify-red").checked = cfg.notify_on_red !== false;
    document.getElementById("chk-notify-switch").checked = !!cfg.notify_on_switch;

    renderDevices(data.devices_cache, cfg.selected_device);
    renderLogs(data.logs);
    await loadHistory();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function loadHistory() {
  try {
    const res = await api("/api/history?limit=400");
    historyCache = res.rows || [];
    renderCharts();
  } catch (_) {}
}

function setChartDays(days) {
  chartDays = days;
  [1, 7, 15, 30].forEach((d) => {
    const btn = document.getElementById(`btn-days-${d}`);
    if (!btn) return;
    btn.className =
      d === days
        ? "px-2 py-0.5 rounded bg-brand-600 text-white font-semibold"
        : "px-2 py-0.5 rounded bg-slate-800 text-slate-300";
  });
  renderCharts();
}

function switchChartTab(tab) {
  activeChartTab = tab;
  document.getElementById("chart-step-view").classList.toggle("hidden", tab !== "step");
  document.getElementById("chart-gantt-view").classList.toggle("hidden", tab !== "gantt");
  document.getElementById("tab-step").className =
    tab === "step"
      ? "px-3 py-1 rounded-lg bg-brand-600 text-white font-semibold"
      : "px-3 py-1 rounded-lg bg-slate-800 text-slate-300";
  document.getElementById("tab-gantt").className =
    tab === "gantt"
      ? "px-3 py-1 rounded-lg bg-brand-600 text-white font-semibold"
      : "px-3 py-1 rounded-lg bg-slate-800 text-slate-300";
  renderCharts();
}

function renderCharts() {
  const nowMs = Date.now();
  const cutoff = nowMs - chartDays * 86400 * 1000;
  const allSorted = [...historyCache]
    .filter((r) => r.recorded_at && r.plug_on !== null && r.plug_on !== undefined)
    .sort((a, b) => new Date(a.recorded_at) - new Date(b.recorded_at));

  const rows = allSorted.filter((r) => new Date(r.recorded_at).getTime() >= cutoff);
  const beforeRows = allSorted.filter((r) => new Date(r.recorded_at).getTime() < cutoff);
  const initialRow = beforeRows.length ? beforeRows[beforeRows.length - 1] : null;

  if (activeChartTab === "step") {
    renderStepChart(rows, initialRow, cutoff, nowMs);
  } else {
    renderGanttChart(rows);
  }
}

function renderStepChart(rows, initialRow, cutoff, nowMs) {
  const canvas = document.getElementById("on-chart-canvas");
  if (!canvas || typeof Chart === "undefined") return;
  if (onChartInstance) {
    onChartInstance.destroy();
    onChartInstance = null;
  }

  const points = [];
  let prevY = 0;
  if (initialRow) {
    prevY = initialRow.plug_on ? 1 : 0;
    points.push({
      x: cutoff,
      y: prevY,
      tempo: initialRow.tempo_color || "",
      action: "État initial",
    });
  }

  rows.forEach((r) => {
    const t = new Date(r.recorded_at).getTime();
    const curY = r.plug_on ? 1 : 0;
    if (points.length) {
      points.push({
        x: t,
        y: prevY,
        tempo: r.tempo_color || "",
        action: r.action_taken || "",
      });
    }
    points.push({
      x: t,
      y: curY,
      tempo: r.tempo_color || "",
      action: r.action_taken || "",
    });
    prevY = curY;
  });

  if (!points.length && appState?.config?.last_known_plug_state !== null && appState?.config?.last_known_plug_state !== undefined) {
    const val = appState.config.last_known_plug_state ? 1 : 0;
    points.push({ x: cutoff, y: val, tempo: "", action: "État connu" });
    points.push({ x: nowMs, y: val, tempo: "", action: "Maintenant" });
  } else if (points.length) {
    const last = points[points.length - 1];
    points.push({
      x: nowMs,
      y: last.y,
      tempo: last.tempo,
      action: "Maintenant",
    });
  }

  const stepSizeMs =
    chartDays === 1
      ? 4 * 3600 * 1000
      : chartDays <= 7
      ? 24 * 3600 * 1000
      : chartDays <= 15
      ? 2 * 24 * 3600 * 1000
      : 5 * 24 * 3600 * 1000;

  onChartInstance = new Chart(canvas, {
    type: "line",
    data: {
      datasets: [
        {
          label: "Prise (1 = ON, 0 = OFF)",
          data: points,
          stepped: false,
          borderColor: "#10b981",
          backgroundColor: "rgba(16, 185, 129, 0.35)",
          fill: "origin",
          borderWidth: 1.5,
          pointRadius: 0,
          pointHoverRadius: 4,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { labels: { color: "#cbd5e1", font: { size: 10 } } },
        tooltip: {
          callbacks: {
            title: (items) => {
              if (!items.length) return "";
              return new Date(items[0].parsed.x).toLocaleString("fr-FR", {
                day: "2-digit",
                month: "2-digit",
                hour: "2-digit",
                minute: "2-digit",
              });
            },
            label: (ctx) => {
              const pt = points[ctx.dataIndex];
              return `${pt.y === 1 ? "⚡ ON" : "⭘ OFF"} (${pt.tempo || "Tempo ?"} · ${pt.action})`;
            },
          },
        },
      },
      scales: {
        x: {
          type: "linear",
          min: cutoff,
          max: nowMs,
          ticks: {
            stepSize: stepSizeMs,
            color: "#94a3b8",
            font: { size: 9 },
            maxRotation: 35,
            callback: (val) => {
              const d = new Date(val);
              return chartDays === 1
                ? d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })
                : d.toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit" });
            },
          },
          grid: { color: "#1e293b" },
        },
        y: {
          min: -0.15,
          max: 1.2,
          ticks: {
            stepSize: 1,
            color: "#94a3b8",
            font: { size: 10 },
            callback: (v) => (v === 1 ? "ON" : v === 0 ? "OFF" : ""),
          },
          grid: { color: "#1e293b" },
        },
      },
    },
  });
}

function renderGanttChart(rows) {
  const container = document.getElementById("chart-gantt-view");

  // Générer tous les jours calendaires de la fenêtre (y compris les jours sans allumage)
  const byDay = {};
  const today = new Date();
  const numDays = Math.max(1, chartDays);
  for (let offset = numDays - 1; offset >= 0; offset--) {
    const d = new Date(today.getFullYear(), today.getMonth(), today.getDate() - offset);
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    byDay[key] = { tempo: null, hoursOn: 0, anyOn: false };
  }

  for (let i = 0; i < rows.length; i++) {
    const cur = rows[i];
    const t0 = new Date(cur.recorded_at).getTime();
    const dLocal = new Date(t0);
    const dayKey = `${dLocal.getFullYear()}-${String(dLocal.getMonth() + 1).padStart(2, "0")}-${String(dLocal.getDate()).padStart(2, "0")}`;
    if (!byDay[dayKey]) byDay[dayKey] = { tempo: cur.tempo_color, hoursOn: 0, anyOn: false };
    if (cur.tempo_color) byDay[dayKey].tempo = cur.tempo_color;
    if (cur.plug_on) {
      byDay[dayKey].anyOn = true;
      const t1 = i + 1 < rows.length ? new Date(rows[i + 1].recorded_at).getTime() : Date.now();
      const hrs = Math.max(0, Math.min(24, (t1 - t0) / 3600000));
      byDay[dayKey].hoursOn += hrs;
    }
  }

  const days = Object.keys(byDay).sort();
  const tempoDot = (t) => {
    if (t === "Bleu") return '<span class="inline-block w-2 h-2 rounded-full bg-sky-400"></span>';
    if (t === "Blanc") return '<span class="inline-block w-2 h-2 rounded-full bg-slate-100"></span>';
    if (t === "Rouge") return '<span class="inline-block w-2 h-2 rounded-full bg-rose-500"></span>';
    return '<span class="inline-block w-2 h-2 rounded-full bg-slate-700"></span>';
  };

  const headers = days
    .map(
      (d) => `
    <th class="px-1 py-1 text-center font-normal min-w-[42px]">
      <div class="flex flex-col items-center gap-1">
        ${tempoDot(byDay[d].tempo)}
        <span class="text-[9px] text-slate-400">${d.slice(8, 10)}/${d.slice(5, 7)}</span>
      </div>
    </th>
  `
    )
    .join("");

  const cells = days
    .map((d) => {
      const info = byDay[d];
      const hrsLbl = info.hoursOn >= 0.1 ? `${info.hoursOn.toFixed(1)}h` : "ON";
      if (info.anyOn) {
        return `<td class="px-0.5 py-1.5 text-center"><span class="inline-flex w-full h-6 rounded-md bg-emerald-600 text-white text-[9px] font-bold items-center justify-center">${hrsLbl}</span></td>`;
      }
      return `<td class="px-0.5 py-1.5 text-center"><span class="inline-flex w-full h-6 rounded-md bg-slate-950 border border-slate-800 text-[9px] text-slate-600 items-center justify-center">-</span></td>`;
    })
    .join("");

  container.innerHTML = `
    <div class="text-[11px] text-slate-400 flex flex-wrap items-center gap-3">
      <span class="flex items-center gap-1"><span class="w-3 h-3 rounded bg-emerald-600 inline-block"></span> Prise allumée</span>
      <span class="flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-sky-400 inline-block"></span> Bleu</span>
      <span class="flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-slate-100 inline-block"></span> Blanc</span>
      <span class="flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-rose-500 inline-block"></span> Rouge</span>
    </div>
    <div class="overflow-x-auto">
      <table class="w-full border-collapse">
        <thead><tr>${headers}</tr></thead>
        <tbody><tr>${cells}</tr></tbody>
      </table>
    </div>
  `;
}

async function setBypass(enabled) {
  try {
    await api("/api/bypass", "POST", { enabled });
    showToast(enabled ? "Automatisation réactivée" : "Automatisation débrayée (en pause)", enabled ? "success" : "warn");
    await refreshStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function toggleColor(code) {
  localColors[code] = !localColors[code];
  renderColorButtons();
  try {
    await api("/api/config", "POST", { allowed_colors: localColors });
    showToast("Règle Tempo mise à jour", "success");
    await refreshStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function addScheduleSlot() {
  localSchedules.push({ start: "22:00", end: "06:00", enabled: true });
  renderSchedules();
}

function removeScheduleSlot(idx) {
  localSchedules.splice(idx, 1);
  renderSchedules();
}

function onProviderChange() {
  const provider = document.getElementById("select-provider").value;
  document.getElementById("panel-webhook").classList.toggle("hidden", provider !== "webhook");
  document.getElementById("panel-smartthings").classList.toggle("hidden", provider !== "smartthings");
  document.getElementById("panel-tplink").classList.toggle("hidden", provider !== "tplink_cloud");
}

async function saveSettings() {
  const payload = {
    provider: document.getElementById("select-provider").value,
    webhook_on_url: document.getElementById("input-webhook-on").value.trim(),
    webhook_off_url: document.getElementById("input-webhook-off").value.trim(),
    email: document.getElementById("input-email").value.trim(),
    ntfy_topic: document.getElementById("input-ntfy").value.trim(),
    notify_on_red: document.getElementById("chk-notify-red").checked,
    notify_on_switch: document.getElementById("chk-notify-switch").checked,
    allowed_colors: localColors,
    schedules: localSchedules,
    smartthings_client_id: document.getElementById("input-st-client-id").value.trim(),
  };
  const pwd = document.getElementById("input-password").value;
  if (pwd) payload.password = pwd;
  const stSecret = document.getElementById("input-st-client-secret").value.trim();
  if (stSecret) payload.smartthings_client_secret = stSecret;
  const stToken = document.getElementById("input-st-token").value.trim();
  if (stToken) payload.smartthings_token = stToken;

  try {
    await api("/api/config", "POST", payload);
    document.getElementById("input-password").value = "";
    document.getElementById("input-st-client-secret").value = "";
    document.getElementById("input-st-token").value = "";
    showToast("Configuration enregistrée", "success");
    await refreshStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function connectSmartThingsOAuth() {
  const clientId = document.getElementById("input-st-client-id").value.trim();
  const clientSecret = document.getElementById("input-st-client-secret").value.trim();
  if (clientId || clientSecret) {
    const payload = {};
    if (clientId) payload.smartthings_client_id = clientId;
    if (clientSecret) payload.smartthings_client_secret = clientSecret;
    try {
      await api("/api/config", "POST", payload);
    } catch (err) {
      showToast(err.message, "error");
      return;
    }
  }
  window.location.href = "/api/smartthings/oauth/start";
}

async function loadSmartThingsDevices() {
  const token = document.getElementById("input-st-token").value.trim();
  try {
    showToast("Connexion à SmartThings...", "info");
    const res = await api("/api/smartthings/devices", "POST", { token });
    document.getElementById("input-st-token").value = "";
    showToast(`${res.devices.length} appareil(s) trouvé(s)`, "success");
    await refreshStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function loadTapoDevices() {
  const email = document.getElementById("input-email").value.trim();
  const password = document.getElementById("input-password").value;
  try {
    showToast("Connexion au Cloud TP-Link...", "info");
    const res = await api("/api/tapo/devices", "POST", { email, password });
    showToast(`${res.devices.length} appareil(s) trouvé(s)`, "success");
    await refreshStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function selectDevice(idx) {
  const dev = appState?.devices_cache?.[idx];
  if (!dev) return;
  try {
    await api("/api/config", "POST", { selected_device: dev });
    showToast(`Prise '${dev.alias}' sélectionnée`, "success");
    await refreshStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function manualPlug(turnOn) {
  try {
    await api(turnOn ? "/api/plug/on" : "/api/plug/off", "POST");
    showToast(turnOn ? "Prise allumée" : "Prise éteinte", "success");
    await refreshStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function syncNow() {
  try {
    const res = await api("/api/sync", "POST");
    if (res.status === "error") {
      showToast(res.error || "Erreur synchronisation", "error");
    } else {
      showToast("Synchronisation effectuée", "success");
    }
    await refreshStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function testNtfy() {
  await saveSettings();
  try {
    await api("/api/ntfy/test", "POST");
    showToast("Notification ntfy envoyée !", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

refreshStatus();
setInterval(refreshStatus, 60000);
