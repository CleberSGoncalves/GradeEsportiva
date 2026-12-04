/* Central de Grade Esportiva — Frontend SPA (Zero-CDN, Dark NOC) */

const STATE = {
  token: localStorage.getItem("grade_token") || "",
  user: null,
  activeTab: "dashboard",
  preset: "d1",
  dateFrom: "",
  dateTo: "",
  prefixes: [],
  prefixColors: {},
  sources: [],
  events: [],
  selectedIds: new Set(),
  sortBy: "",
  sortDir: "asc",
  colFilters: {
    col_date: "",
    col_broadcaster: "",
    col_time: "",
    col_home: "",
    col_away: "",
    col_championship: "",
    col_source: "",
  },
  onlyPending: false,
  settings: null,
  headlessMode: true,
  learnerLastResult: null,
  learnerEditSourceId: null,
  siteTemplates: [],
  discoveryFilter: "pending",
  logTimer: null,
  liveScreenTimer: null,
  discoveryTimer: null,
};

// --- Utilitários ---
function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function fmtDateISO(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function fmtDateBR(iso) {
  if (!iso || !iso.includes("-")) return iso || "";
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y}`;
}

function showToast(msg, type = "info") {
  const cont = document.getElementById("toastContainer");
  if (!cont) return;
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  cont.appendChild(el);
  setTimeout(() => el.remove(), 4600);
}

function openModal(id) {
  const m = document.getElementById(id);
  if (m) m.classList.remove("hidden");
}

function closeModal(id) {
  const m = document.getElementById(id);
  if (m) m.classList.add("hidden");
}
window.closeModal = closeModal;

async function apiFetch(path, options = {}) {
  const headers = Object.assign({}, options.headers || {});
  if (STATE.token) {
    headers["Authorization"] = `Bearer ${STATE.token}`;
  }
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(path, Object.assign({}, options, { headers }));
  if (resp.status === 401) {
    handleForceLogout();
    throw new Error("Sessão expirada. Faça login novamente.");
  }
  const ctype = (resp.headers.get("content-type") || "").toLowerCase();
  if (ctype.includes("application/json")) {
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.detail || data.error || `Erro HTTP ${resp.status}`);
    }
    return data;
  }
  if (!resp.ok) {
    throw new Error(`Erro HTTP ${resp.status}`);
  }
  return resp;
}

// --- Autenticação ---
function handleForceLogout() {
  STATE.token = "";
  STATE.user = null;
  localStorage.removeItem("grade_token");
  stopLogPolling();
  document.getElementById("appShell").classList.add("hidden");
  document.getElementById("loginOverlay").classList.remove("hidden");
}

async function checkSessionAndBoot() {
  if (!STATE.token) {
    document.getElementById("loginOverlay").classList.remove("hidden");
    return;
  }
  try {
    const res = await apiFetch("/api/auth/me");
    STATE.user = res.user;
    enterApp();
  } catch (_) {
    handleForceLogout();
  }
}

async function onLoginSubmit(e) {
  e.preventDefault();
  const username = document.getElementById("loginUser").value.trim();
  const password = document.getElementById("loginPass").value;
  const errBox = document.getElementById("loginError");
  const btn = document.getElementById("btnLoginSubmit");
  errBox.classList.add("hidden");
  btn.disabled = true;
  btn.textContent = "Autenticando...";

  try {
    const resp = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Falha no login");
    STATE.token = data.token;
    STATE.user = data.user;
    localStorage.setItem("grade_token", data.token);
    document.getElementById("loginPass").value = "";
    enterApp();
  } catch (err) {
    errBox.textContent = err.message;
    errBox.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Entrar no Dashboard";
  }
}

function enterApp() {
  document.getElementById("loginOverlay").classList.add("hidden");
  document.getElementById("appShell").classList.remove("hidden");
  document.getElementById("navUserName").textContent = STATE.user.full_name || STATE.user.username;
  document.getElementById("navUserRole").textContent = (STATE.user.role || "operador").toUpperCase();

  // Controla visibilidade de abas/botões por RBAC
  const isAdmin = STATE.user.role === "admin";
  const isViewer = STATE.user.role === "visualizador";
  document.getElementById("btnOpenCollectModal").classList.toggle("hidden", isViewer);
  document.getElementById("btnOpenNewEvent").classList.toggle("hidden", isViewer);
  document.getElementById("btnOpenImportExcel")?.classList.toggle("hidden", isViewer);
  document.getElementById("btnClearLogs").classList.toggle("hidden", !isAdmin);

  applyDatePreset("d1", false);
  loadPrefixes().then(() => {
    refreshDashboard();
    loadSources();
    loadSiteTemplates();
    loadDiscoveredSources();
  });
  checkSystemUpdates(true);
}

// --- Auto-Update via GitHub ---
async function checkSystemUpdates(silent = false) {
  const btn = document.getElementById("btnVersionUpdate");
  const verTxt = document.getElementById("navVersionText");
  const subTxt = document.getElementById("brandVersionSub");
  const banner = document.getElementById("updStatusBanner");
  const applyBtn = document.getElementById("btnApplyUpdate");

  if (!silent && banner) {
    banner.innerHTML = `⏳ Consultando repositório <code>kimsuportecaptacao/GradeEsportiva</code> no GitHub...`;
  }

  try {
    const res = await apiFetch("/api/system/check-update");
    const curVer = res.current_version || "v1.0.1";
    const remVer = res.remote_version || curVer;
    if (verTxt) verTxt.textContent = res.has_update ? `${curVer} → ${remVer}` : curVer;
    if (subTxt) subTxt.textContent = `IBOPE Repucom • ${curVer}`;

    if (btn) {
      btn.classList.toggle("has-update", !!res.has_update);
      if (res.has_update) {
        btn.innerHTML = `<span class="update-dot"></span><span>⬆ ${esc(remVer)} disponível</span>`;
      } else {
        btn.innerHTML = `<span>🔄</span><span id="navVersionText">${esc(curVer)}</span>`;
      }
    }

    document.getElementById("updLocalVersion").textContent = curVer;
    document.getElementById("updLocalSha").textContent = res.local_commit || "local";
    document.getElementById("updRemoteVersion").textContent = res.offline_mode ? "Offline / Local" : remVer;
    document.getElementById("updRemoteSha").textContent = res.remote_commit || "-";

    const isAdmin = STATE.user?.role === "admin";
    if (res.offline_mode) {
      banner.innerHTML = `ℹ️ <strong>Modo Local:</strong> ${esc(res.note || "Sem acesso ao GitHub no momento.")}<br><span style="color:var(--text-muted);">${esc(res.commit_message || "")}</span>`;
      applyBtn.classList.add("hidden");
    } else if (res.has_update) {
      banner.innerHTML = `🎉 <strong>Nova versão disponível no GitHub!</strong><br>Último commit: <em>"${esc(res.commit_message || "Melhorias")}"</em> ${res.commit_author ? `por ${esc(res.commit_author)}` : ""}`;
      applyBtn.classList.toggle("hidden", !isAdmin);
      if (!silent) showToast(`Nova versão ${remVer} disponível no GitHub!`, "success");
    } else {
      banner.innerHTML = `✅ <strong>Sistema 100% atualizado!</strong> Você já está na versão mais recente publicada.<br><span style="color:var(--text-muted);">Último commit: "${esc(res.commit_message || "-")}"</span>`;
      // Permite ao admin forçar sincronização se quiser
      applyBtn.classList.toggle("hidden", !isAdmin);
      applyBtn.textContent = "🔄 Re-sincronizar do GitHub";
    }
    if (res.has_update && isAdmin) {
      applyBtn.textContent = "🚀 Atualizar para Nova Versão";
    }
  } catch (err) {
    if (!silent) {
      if (banner) banner.textContent = `⚠️ Erro ao verificar atualizações: ${err.message}`;
      showToast(`Erro ao verificar atualização: ${err.message}`, "warning");
    }
  }
}

async function applySystemUpdate() {
  if (!confirm("Aplicar atualização do GitHub agora? O serviço será reiniciado automaticamente por alguns segundos.")) return;
  const applyBtn = document.getElementById("btnApplyUpdate");
  const progArea = document.getElementById("updProgressArea");
  const progText = document.getElementById("updProgressText");
  const progFill = document.getElementById("updProgressFill");
  const oldSha = (document.getElementById("updLocalSha")?.textContent || "").trim();

  applyBtn.disabled = true;
  progArea.classList.remove("hidden");
  progFill.style.width = "30%";
  progText.textContent = "⏳ Baixando arquivos atualizados do GitHub (preservando banco e configurações)...";

  try {
    const res = await apiFetch("/api/system/apply-update", { method: "POST" });
    progFill.style.width = "65%";
    progText.textContent = `✅ ${res.message || "Arquivos atualizados!"} Aguardando reinício do servidor...`;
    showToast(res.message || "Atualização aplicada! Reiniciando serviço...", "success");

    let attempts = 0;
    let sawOffline = false;
    const waitReboot = setInterval(async () => {
      attempts++;
      try {
        const h = await fetch(`/api/health?_t=${Date.now()}`, { cache: "no-store" });
        if (h.ok) {
          const hd = await h.json();
          const newSha = String(hd.commit_sha || "");
          if (sawOffline || (newSha && oldSha && newSha !== oldSha) || attempts >= 5) {
            clearInterval(waitReboot);
            progFill.style.width = "100%";
            progText.textContent = `🎉 Servidor reiniciado na versão ${hd.version_display || ""}! Recarregando...`;
            setTimeout(() => { window.location.href = `/?updated=${Date.now()}`; }, 900);
          }
        }
      } catch (_) {
        sawOffline = true;
        progFill.style.width = "82%";
        progText.textContent = `🔄 Serviço reiniciando na porta 8095 (${attempts})...`;
      }
      if (attempts > 30) {
        clearInterval(waitReboot);
        progText.textContent = "⚠️ Recarregue a página manualmente (Ctrl+F5) para carregar a nova interface.";
        applyBtn.disabled = false;
      }
    }, 1500);
  } catch (err) {
    progArea.classList.add("hidden");
    applyBtn.disabled = false;
    showToast(`Falha ao aplicar atualização: ${err.message}`, "error");
  }
}

// --- Navegação de Abas ---
function switchTab(tabName) {
  STATE.activeTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((sec) => {
    sec.classList.toggle("hidden", sec.id !== `tab-${tabName}`);
  });

  if (tabName === "dashboard") {
    stopLogPolling();
    refreshDashboard();
  } else if (tabName === "sources") {
    stopLogPolling();
    loadSources();
    loadYoutubeChannels();
    loadDiscoveredSources();
  } else if (tabName === "logs") {
    loadLogs();
    loadJobsHistory();
    startLogPolling();
  } else if (tabName === "settings") {
    stopLogPolling();
    loadSettingsAll();
  }
}

function switchSettingsSub(subName) {
  document.querySelectorAll(".settings-nav-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.sub === subName);
  });
  document.querySelectorAll(".settings-sub").forEach((panel) => {
    panel.classList.toggle("hidden", panel.id !== `sub-${subName}`);
  });
}

// --- Datas & Presets ---
function applyDatePreset(preset, triggerRefresh = true) {
  STATE.preset = preset;
  document.querySelectorAll(".preset-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.preset === preset);
  });

  const now = new Date();
  let dFrom = "";
  let dTo = "";
  if (preset === "d1") {
    const y = new Date(now);
    y.setDate(now.getDate() - 1);
    dFrom = fmtDateISO(y);
    dTo = dFrom;
  } else if (preset === "today") {
    dFrom = fmtDateISO(now);
    dTo = dFrom;
  } else if (preset === "7d") {
    const s = new Date(now);
    s.setDate(now.getDate() - 6);
    dFrom = fmtDateISO(s);
    dTo = fmtDateISO(now);
  } else if (preset === "30d") {
    const s = new Date(now);
    s.setDate(now.getDate() - 29);
    dFrom = fmtDateISO(s);
    dTo = fmtDateISO(now);
  } else {
    dFrom = "";
    dTo = "";
  }

  STATE.dateFrom = dFrom;
  STATE.dateTo = dTo;
  document.getElementById("filterDateFrom").value = dFrom;
  document.getElementById("filterDateTo").value = dTo;
  if (triggerRefresh) refreshDashboard();
}

// --- Prefixos ---
async function loadPrefixes() {
  try {
    const res = await apiFetch("/api/prefixes");
    STATE.prefixes = res.prefixes || [];
    STATE.prefixColors = {};
    STATE.prefixes.forEach((p) => { STATE.prefixColors[p.code] = p.color; });

    const populateSelect = (elId, defaultLabel) => {
      const sel = document.getElementById(elId);
      if (!sel) return;
      const cur = sel.value;
      sel.innerHTML = `<option value="${elId === 'filterPrefix' ? 'ALL' : ''}">${defaultLabel}</option>` +
        STATE.prefixes.map((p) => `<option value="${esc(p.code)}">${esc(p.code)} — ${esc(p.modality)}</option>`).join("");
      if (cur) sel.value = cur;
    };
    populateSelect("filterPrefix", "Todas Modalidades");
    populateSelect("learnerPrefix", "Detectar automaticamente");
    populateSelect("ytNewPrefix", "Prefixo auto");
    populateSelect("bulkNewPrefix", "Manter atual");
  } catch (_) {}
}

// --- ABA 1: DASHBOARD & GRADE ---
async function refreshDashboard() {
  try {
    const qs = new URLSearchParams();
    if (STATE.dateFrom) qs.set("date_from", STATE.dateFrom);
    if (STATE.dateTo) qs.set("date_to", STATE.dateTo);

    const [summary, evRes] = await Promise.all([
      apiFetch(`/api/dashboard/summary?${qs.toString()}`),
      loadEventsTable(),
    ]);

    renderDashboardSummary(summary);
  } catch (err) {
    showToast(`Erro ao carregar dashboard: ${err.message}`, "error");
  }
}

function renderDashboardSummary(data) {
  const k = data.kpis || {};
  document.getElementById("kpiPeriodEvents").textContent = k.period_events ?? 0;
  document.getElementById("kpiTotalDb").textContent = `Total histórico: ${k.total_db_events ?? 0}`;
  document.getElementById("kpiBroadcasters").textContent = k.active_broadcasters ?? 0;
  document.getElementById("kpiModalities").textContent = k.active_modalities ?? 0;
  document.getElementById("kpiSourcesHealth").textContent = `${k.sources_healthy ?? 0}/${k.sources_active ?? 0}`;
  document.getElementById("kpiSourcesSub").textContent = k.sources_relearn > 0
    ? `⚠️ ${k.sources_relearn} fonte(s) p/ re-aprender`
    : "Conectores oficiais saudáveis";
  document.getElementById("kpiDuplicates").textContent = k.duplicates_blocked ?? 0;

  const sch = data.scheduler || {};
  const nextStr = sch.enabled ? (sch.next_run_human || `${sch.schedule_time} BRT`) : "Pausado";
  document.getElementById("kpiNextRunSub").textContent = `Próx. rotina: ${nextStr}`;
  document.getElementById("navScheduleBadge").textContent = sch.enabled ? `⏰ ${sch.schedule_time} BRT` : "⏸ Agendador OFF";

  STATE.headlessMode = !!data.headless_mode;
  const hBadge = document.getElementById("navHeadlessBadge");
  if (data.headless_mode) {
    hBadge.className = "status-pill green";
    hBadge.textContent = "🕵️ Headless ON";
  } else {
    hBadge.className = "status-pill amber";
    hBadge.textContent = "👁️ Navegador Visível";
  }

  const revBadge = document.getElementById("reviewProgressBadge");
  if (revBadge) {
    const rev = k.reviewed_count ?? 0;
    const tot = k.period_events ?? 0;
    const pct = tot > 0 ? Math.round((rev / tot) * 100) : 0;
    revBadge.textContent = `${rev}/${tot} conferidos (${pct}%)`;
  }

  // Atualiza select de emissoras
  const bcSel = document.getElementById("filterBroadcaster");
  const prevBc = bcSel.value;
  bcSel.innerHTML = `<option value="ALL">Todas Emissoras</option>` +
    (data.filters?.broadcasters || []).map((b) => `<option value="${esc(b)}">${esc(b)}</option>`).join("");
  if (prevBc && Array.from(bcSel.options).some((o) => o.value === prevBc)) {
    bcSel.value = prevBc;
  }

  renderCharts(data.charts || {});
}

function renderCharts(charts) {
  // 1. Top Emissoras
  const bcEl = document.getElementById("chartBroadcasters");
  const topBc = charts.top_broadcasters || [];
  if (!topBc.length) {
    bcEl.innerHTML = `<div class="empty-state" style="padding:20px;">Sem dados no período</div>`;
  } else {
    const maxV = Math.max(...topBc.map((x) => x.count), 1);
    bcEl.innerHTML = topBc.slice(0, 6).map((item) => {
      const pct = Math.round((item.count / maxV) * 100);
      return `<div class="hbar-row" onclick="quickFilterBroadcaster('${esc(item.label)}')">
        <span class="hbar-label" title="${esc(item.label)}">${esc(item.label)}</span>
        <div class="hbar-track"><div class="hbar-fill" style="width:${pct}%"></div></div>
        <span class="hbar-val">${item.count}</span>
      </div>`;
    }).join("");
  }

  // 2. Modalidades (SVG Donut)
  const modEl = document.getElementById("chartModalities");
  const mods = charts.modalities || [];
  if (!mods.length) {
    modEl.innerHTML = `<div class="empty-state" style="padding:20px;">Sem dados no período</div>`;
  } else {
    const total = mods.reduce((acc, m) => acc + m.count, 0) || 1;
    let offset = 0;
    const r = 38;
    const circ = 2 * Math.PI * r;
    const slices = mods.map((m) => {
      const dash = (m.count / total) * circ;
      const seg = `<circle r="${r}" cx="50" cy="50" fill="transparent" stroke="${esc(m.color)}" stroke-width="14" stroke-dasharray="${dash.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 50 50)"/>`;
      offset += dash;
      return seg;
    }).join("");

    const legend = mods.slice(0, 6).map((m) => `
      <div class="legend-item" onclick="quickFilterPrefix('${esc(m.code)}')">
        <span style="display:flex; align-items:center; gap:6px;">
          <span class="legend-dot" style="background:${esc(m.color)}"></span>
          <strong>${esc(m.code)}</strong>
        </span>
        <span style="color:var(--text-muted);">${m.count}</span>
      </div>`).join("");

    modEl.innerHTML = `<div class="donut-wrap">
      <svg width="104" height="104" viewBox="0 0 100 100" style="flex-shrink:0;">
        <circle r="${r}" cx="50" cy="50" fill="transparent" stroke="rgba(255,255,255,0.06)" stroke-width="14"/>
        ${slices}
        <text x="50" y="54" text-anchor="middle" fill="#fff" font-size="14" font-weight="800">${total}</text>
      </svg>
      <div class="donut-legend">${legend}</div>
    </div>`;
  }

  // 3. Pico por Horário
  const hrEl = document.getElementById("chartHourly");
  const hrs = charts.hourly_peaks || [];
  const maxH = Math.max(...hrs.map((x) => x.count), 0);
  if (!maxH) {
    hrEl.innerHTML = `<div class="empty-state" style="padding:20px;">Sem horários registrados</div>`;
  } else {
    hrEl.innerHTML = `<div class="vbars-wrap">` + hrs.map((h, i) => {
      const pct = Math.max(4, Math.round((h.count / maxH) * 100));
      const lbl = i % 3 === 0 ? h.hour.replace("h", "") : "";
      return `<div class="vbar-col" title="${h.hour}: ${h.count} evento(s)">
        <div class="vbar-bar" style="height:${h.count ? pct : 3}%; opacity:${h.count ? 1 : 0.2}"></div>
        <span class="vbar-lbl">${lbl}</span>
      </div>`;
    }).join("") + `</div>`;
  }

  // 4. Volume Diário 14 dias
  const dayEl = document.getElementById("chartDaily");
  const days = charts.daily_trend || [];
  if (!days.length) {
    dayEl.innerHTML = `<div class="empty-state" style="padding:20px;">Sem histórico ainda</div>`;
  } else {
    const maxD = Math.max(...days.map((x) => x.count), 1);
    dayEl.innerHTML = `<div class="vbars-wrap">` + days.map((d) => {
      const pct = Math.max(8, Math.round((d.count / maxD) * 100));
      const shortD = (d.date || "").slice(0, 5);
      return `<div class="vbar-col" title="${d.date}: ${d.count} evento(s)">
        <div class="vbar-bar" style="height:${pct}%; background:linear-gradient(180deg,#10b981,#059669);"></div>
        <span class="vbar-lbl">${shortD}</span>
      </div>`;
    }).join("") + `</div>`;
  }
}

window.quickFilterBroadcaster = function (bc) {
  const sel = document.getElementById("filterBroadcaster");
  sel.value = sel.value === bc ? "ALL" : bc;
  loadEventsTable();
};

window.quickFilterPrefix = function (pref) {
  const sel = document.getElementById("filterPrefix");
  sel.value = sel.value === pref ? "ALL" : pref;
  loadEventsTable();
};

function normTxt(str) {
  return String(str ?? "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .trim();
}

function buildEventFilterParams(includeColumnAndSort = true) {
  const qs = new URLSearchParams();
  if (STATE.dateFrom) qs.set("date_from", STATE.dateFrom);
  if (STATE.dateTo) qs.set("date_to", STATE.dateTo);
  const bc = document.getElementById("filterBroadcaster").value;
  const pr = document.getElementById("filterPrefix").value;
  const search = document.getElementById("filterSearch").value.trim();
  if (bc && bc !== "ALL") qs.set("broadcaster", bc);
  if (pr && pr !== "ALL") qs.set("prefix", pr);
  if (search) qs.set("search", search);

  if (includeColumnAndSort) {
    if (STATE.sortBy) {
      qs.set("sort_by", STATE.sortBy);
      qs.set("sort_dir", STATE.sortDir);
    }
    Object.entries(STATE.colFilters || {}).forEach(([k, v]) => {
      if (v && v.trim()) qs.set(k, v.trim());
    });
  }
  return qs;
}

function populateGridDatalists(events) {
  const fillDl = (id, values) => {
    const dl = document.getElementById(id);
    if (!dl) return;
    const uniq = Array.from(new Set(values.filter(Boolean))).sort((a, b) => a.localeCompare(b, "pt-BR"));
    dl.innerHTML = uniq.map((v) => `<option value="${esc(v)}"></option>`).join("");
  };
  fillDl("dlBroadcasters", events.map((e) => e.broadcaster));
  fillDl("dlChampionships", events.map((e) => e.championship));
  fillDl("dlSources", events.map((e) => e.source_name || e.source_slug || "Oficial"));
}

function updateSortIndicators() {
  document.querySelectorAll("#eventsGridTable thead th.sortable").forEach((th) => {
    const col = th.dataset.sort;
    const ind = th.querySelector(".sort-ind");
    const isAct = STATE.sortBy === col;
    th.classList.toggle("sort-active", isAct);
    if (ind) {
      ind.textContent = !isAct ? "⇅" : (STATE.sortDir === "asc" ? "▲" : "▼");
    }
  });
}

function toggleGridSort(col) {
  if (STATE.sortBy !== col) {
    STATE.sortBy = col;
    STATE.sortDir = "asc";
  } else if (STATE.sortDir === "asc") {
    STATE.sortDir = "desc";
  } else {
    STATE.sortBy = "";
    STATE.sortDir = "asc";
  }
  updateSortIndicators();
  renderEventsGrid();
}

function clearColumnFiltersAndSort() {
  STATE.sortBy = "";
  STATE.sortDir = "asc";
  Object.keys(STATE.colFilters).forEach((k) => { STATE.colFilters[k] = ""; });
  document.querySelectorAll(".col-filter-input").forEach((inp) => {
    inp.value = "";
    inp.classList.remove("has-value");
  });
  updateSortIndicators();
  renderEventsGrid();
}

function updateBulkBar() {
  const bar = document.getElementById("bulkActionBar");
  const cnt = STATE.selectedIds.size;
  const isViewer = STATE.user?.role === "visualizador";
  if (!bar) return;
  bar.classList.toggle("hidden", cnt === 0 || isViewer);
  const cntEl = document.getElementById("bulkSelectedCount");
  if (cntEl) cntEl.textContent = String(cnt);
}

window.toggleRowSelect = function (id, checked) {
  if (checked) STATE.selectedIds.add(id);
  else STATE.selectedIds.delete(id);
  updateBulkBar();
};

window.toggleEventReviewedQuick = async function (id, nextVal) {
  try {
    await apiFetch(`/api/events/${id}/inline`, {
      method: "PATCH",
      body: JSON.stringify({ field: "is_reviewed", value: nextVal }),
    });
    const ev = STATE.events.find((e) => e.id === id);
    if (ev) ev.is_reviewed = nextVal ? 1 : 0;
    renderEventsGrid();
    refreshDashboard();
  } catch (err) {
    showToast(err.message, "error");
  }
};

window.startInlineEdit = function (td, id, field, rawVal) {
  if (STATE.user?.role === "visualizador" || td.querySelector("input")) return;
  const originalHtml = td.innerHTML;
  const inp = document.createElement("input");
  inp.type = "text";
  inp.className = "inline-edit-input";
  inp.value = rawVal || "";
  td.innerHTML = "";
  td.appendChild(inp);
  inp.focus();
  inp.select();

  let finished = false;
  const restore = () => { if (!finished) { finished = true; td.innerHTML = originalHtml; } };
  const commit = async () => {
    if (finished) return;
    finished = true;
    const newVal = inp.value.trim();
    if (newVal === String(rawVal || "").trim()) {
      td.innerHTML = originalHtml;
      return;
    }
    try {
      const res = await apiFetch(`/api/events/${id}/inline`, {
        method: "PATCH",
        body: JSON.stringify({ field, value: newVal }),
      });
      const idx = STATE.events.findIndex((e) => e.id === id);
      if (idx >= 0 && res.event) STATE.events[idx] = res.event;
      showToast("Alteração salva inline!", "success");
      renderEventsGrid();
    } catch (err) {
      td.innerHTML = originalHtml;
      showToast(err.message, "error");
    }
  };

  inp.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); commit(); }
    else if (e.key === "Escape") { e.preventDefault(); restore(); }
  });
  inp.addEventListener("blur", commit);
};

function renderEventsGrid() {
  const f = STATE.colFilters;
  const fDate = normTxt(f.col_date);
  const fBc = normTxt(f.col_broadcaster);
  const fTime = normTxt(f.col_time);
  const fHome = normTxt(f.col_home);
  const fAway = normTxt(f.col_away);
  const fComp = normTxt(f.col_championship);
  const fSrc = normTxt(f.col_source);

  const hasColFilter = Boolean(fDate || fBc || fTime || fHome || fAway || fComp || fSrc || STATE.onlyPending);

  let rows = STATE.events.filter((ev) => {
    if (STATE.onlyPending && ev.is_reviewed) return false;
    if (fDate && !normTxt(ev.event_date).includes(fDate) && !normTxt(ev.event_date_iso).includes(fDate)) return false;
    if (fBc && !normTxt(ev.broadcaster).includes(fBc)) return false;
    if (fTime && !normTxt(ev.event_time).includes(fTime)) return false;
    if (fHome && !normTxt(ev.home_team).includes(fHome)) return false;
    if (fAway) {
      if (fAway === "-" || fAway === "—" || fAway === "vazio") {
        if ((ev.away_team || "").trim() !== "") return false;
      } else if (!normTxt(ev.away_team).includes(fAway)) {
        return false;
      }
    }
    if (fComp && !normTxt(ev.championship).includes(fComp)) return false;
    if (fSrc && !normTxt(ev.source_name || ev.source_slug || "Oficial").includes(fSrc)) return false;
    return true;
  });

  if (STATE.sortBy) {
    const dir = STATE.sortDir === "desc" ? -1 : 1;
    const key = STATE.sortBy;
    rows = rows.slice().sort((a, b) => {
      let va, vb;
      if (key === "event_date") {
        va = `${a.event_date_iso || ""} ${a.event_time || ""}`;
        vb = `${b.event_date_iso || ""} ${b.event_time || ""}`;
        return va.localeCompare(vb) * dir;
      }
      if (key === "event_time") {
        va = `${a.event_time || ""} ${a.event_date_iso || ""}`;
        vb = `${b.event_time || ""} ${b.event_date_iso || ""}`;
        return va.localeCompare(vb) * dir;
      }
      va = String(a[key] || "");
      vb = String(b[key] || "");
      return va.localeCompare(vb, "pt-BR", { sensitivity: "base" }) * dir;
    });
  }

  const totalBase = STATE.events.length;
  const revCount = STATE.events.filter((e) => e.is_reviewed).length;
  document.getElementById("tableCountBadge").textContent = hasColFilter
    ? `${rows.length} de ${totalBase} registro(s)`
    : `${totalBase} registro(s)`;
  const revBadge = document.getElementById("reviewProgressBadge");
  if (revBadge) {
    const pct = totalBase > 0 ? Math.round((revCount / totalBase) * 100) : 0;
    revBadge.textContent = `${revCount}/${totalBase} conferidos (${pct}%)`;
  }

  const tbody = document.getElementById("eventsTableBody");
  const isViewer = STATE.user?.role === "visualizador";

  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="empty-state">${
      hasColFilter
        ? "Nenhum evento corresponde aos filtros aplicados nas colunas. Clique no <strong>✕</strong> para limpar."
        : "Nenhum evento encontrado para o período/filtros selecionados. Clique em <strong>▶ Coletar Agora</strong> ou ajuste o período."
    }</td></tr>`;
    updateBulkBar();
    return;
  }

  tbody.innerHTML = rows.map((ev) => {
    const pColor = STATE.prefixColors[ev.prefix_code] || "#3b82f6";
    const awayDisplay = ev.away_team ? esc(ev.away_team) : `<span style="color:var(--text-muted);">—</span>`;
    const compBody = ev.championship.startsWith(ev.prefix_code + " ")
      ? ev.championship.slice(ev.prefix_code.length + 1)
      : ev.championship;
    const srcCell = ev.source_url
      ? `<a href="${esc(ev.source_url)}" target="_blank" rel="noopener" style="color:#60a5fa; text-decoration:none;">${esc(ev.source_name || ev.source_slug || "Oficial")} ↗</a>`
      : esc(ev.source_name || "Oficial");

    const confCnt = Number(ev.confirmed_count || 1);
    let confTitle = "";
    try { confTitle = (JSON.parse(ev.confirmed_sources || "[]") || []).join(" + "); } catch (_) {}
    const confBadge = confCnt >= 2
      ? ` <span class="badge badge-ok" title="Validação cruzada oficial: ${esc(confTitle)}">✓ ${confCnt} fontes</span>`
      : "";

    const revPill = ev.is_reviewed
      ? `<span class="review-pill done" title="Clique para marcar como Pendente" onclick="${isViewer ? "" : `toggleEventReviewedQuick(${ev.id}, false)`}">✓ Conferido</span>`
      : `<span class="review-pill pending" title="Clique para marcar como Conferido" onclick="${isViewer ? "" : `toggleEventReviewedQuick(${ev.id}, true)`}">⏳ Pendente</span>`;

    const actions = isViewer ? "—" : `
      <button class="btn btn-ghost btn-sm" onclick="openEditEvent(${ev.id})" title="Editar">✏️</button>
      <button class="btn btn-danger btn-sm" onclick="deleteEvent(${ev.id})" title="Excluir">🗑</button>
    `;
    const chk = STATE.selectedIds.has(ev.id) ? "checked" : "";
    const dbl = (fld, val) => isViewer ? "" : `class="editable-cell" ondblclick="startInlineEdit(this, ${ev.id}, '${fld}', '${esc(val)}')" title="Duplo clique para editar inline"`;

    return `<tr>
      <td style="text-align:center;"><input type="checkbox" class="row-select-chk" data-id="${ev.id}" ${chk} onchange="toggleRowSelect(${ev.id}, this.checked)"></td>
      <td><strong>${esc(ev.event_date)}</strong></td>
      <td ${dbl("broadcaster", ev.broadcaster)}><span class="badge badge-bc">${esc(ev.broadcaster)}</span></td>
      <td ${dbl("event_time", ev.event_time)}><code>${esc(ev.event_time)}</code></td>
      <td ${dbl("home_team", ev.home_team)}><strong>${esc(ev.home_team)}</strong></td>
      <td ${dbl("away_team", ev.away_team || "")}>${awayDisplay}</td>
      <td ${dbl("championship", ev.championship)}><span class="badge-prefix" style="background:${esc(pColor)}">${esc(ev.prefix_code)}</span>${esc(compBody)}</td>
      <td style="font-size:11.5px; color:var(--text-muted);"><div style="display:flex; flex-direction:column; gap:3px;"><span>${srcCell}${confBadge}</span><span>${revPill}</span></div></td>
      <td style="white-space:nowrap;">${actions}</td>
    </tr>`;
  }).join("");
  updateBulkBar();
}

async function loadEventsTable() {
  const qs = buildEventFilterParams(false);
  const res = await apiFetch(`/api/events?${qs.toString()}`);
  STATE.events = res.events || [];
  populateGridDatalists(STATE.events);
  updateSortIndicators();
  renderEventsGrid();
  return res;
}

// --- CRUD Evento ---
function openNewEventModal() {
  document.getElementById("modalEventTitle").textContent = "➕ Novo Evento Esportivo";
  document.getElementById("evEditId").value = "";
  const d = STATE.dateFrom ? fmtDateBR(STATE.dateFrom) : fmtDateBR(fmtDateISO(new Date(Date.now() - 86400000)));
  document.getElementById("evDate").value = d;
  document.getElementById("evTime").value = "19:00";
  document.getElementById("evBroadcaster").value = "";
  document.getElementById("evChampionship").value = "";
  document.getElementById("evHome").value = "";
  document.getElementById("evAway").value = "";
  document.getElementById("evSourceUrl").value = "";
  openModal("modalEvent");
}

window.openEditEvent = function (id) {
  const ev = STATE.events.find((x) => x.id === id);
  if (!ev) return;
  document.getElementById("modalEventTitle").textContent = `✏️ Editar Evento #${id}`;
  document.getElementById("evEditId").value = String(id);
  document.getElementById("evDate").value = ev.event_date;
  document.getElementById("evTime").value = ev.event_time;
  document.getElementById("evBroadcaster").value = ev.broadcaster;
  document.getElementById("evChampionship").value = ev.championship;
  document.getElementById("evHome").value = ev.home_team;
  document.getElementById("evAway").value = ev.away_team || "";
  document.getElementById("evSourceUrl").value = ev.source_url || "";
  openModal("modalEvent");
};

async function saveEventForm() {
  const editId = document.getElementById("evEditId").value;
  const payload = {
    event_date: document.getElementById("evDate").value.trim(),
    event_time: document.getElementById("evTime").value.trim(),
    broadcaster: document.getElementById("evBroadcaster").value.trim(),
    championship: document.getElementById("evChampionship").value.trim(),
    home_team: document.getElementById("evHome").value.trim(),
    away_team: document.getElementById("evAway").value.trim(),
    source_url: document.getElementById("evSourceUrl").value.trim(),
    is_reviewed: true,
  };
  try {
    if (editId) {
      await apiFetch(`/api/events/${editId}`, { method: "PUT", body: JSON.stringify(payload) });
      showToast("Evento atualizado com sucesso!", "success");
    } else {
      await apiFetch("/api/events", { method: "POST", body: JSON.stringify(payload) });
      showToast("Evento inserido na grade!", "success");
    }
    closeModal("modalEvent");
    refreshDashboard();
  } catch (err) {
    showToast(err.message, "error");
  }
}

window.deleteEvent = async function (id) {
  if (!confirm(`Deseja realmente excluir o evento #${id}?`)) return;
  try {
    await apiFetch(`/api/events/${id}`, { method: "DELETE" });
    showToast("Evento excluído.", "info");
    refreshDashboard();
  } catch (err) {
    showToast(err.message, "error");
  }
};

// --- Modal Coletar Agora (Backfill + Monitor Visual do Robô) ---
function startLiveBrowserPolling() {
  stopLiveBrowserPolling();
  const panel = document.getElementById("liveBrowserPanel");
  if (panel) panel.classList.remove("hidden");
  const poll = async () => {
    try {
      const f = await apiFetch("/api/browser/live-frame");
      const hdr = document.getElementById("liveBrowserHeaderTitle");
      const stepEl = document.getElementById("liveBrowserStep");
      const urlEl = document.getElementById("liveBrowserUrl");
      const apiCard = document.getElementById("liveApiCard");
      const img = document.getElementById("liveBrowserImg");

      if (stepEl) stepEl.textContent = `${f.step || ""} ${f.timestamp ? `(${f.timestamp})` : ""}`;

      if (f.mode === "api") {
        if (hdr) hdr.textContent = `🔌 Monitor Visual — ${f.provider || "API Oficial"}`;
        if (urlEl) urlEl.textContent = "";
        if (img) img.classList.add("hidden");
        if (apiCard) {
          apiCard.classList.remove("hidden");
          document.getElementById("liveApiSiteName").textContent = f.site_name || f.provider || "API Oficial";
          document.getElementById("liveApiStatusBadge").textContent = `HTTP ${f.http_status || 200}`;
          document.getElementById("liveApiCountBadge").textContent = `${f.items_found || 0} evento(s)`;
          document.getElementById("liveApiEndpoint").textContent = f.url || "";
          const samplesEl = document.getElementById("liveApiSamples");
          const list = f.samples || [];
          samplesEl.innerHTML = list.length
            ? list.map((s) => `<div>✓ ${esc(s)}</div>`).join("")
            : `<div style="color:var(--text-muted);">Consultando dados estruturados diretamente na API oficial...</div>`;
        }
      } else if (f.mode === "web_scrape" && f.screenshot_b64) {
        if (hdr) hdr.textContent = "🌐 Monitor Visual — Navegador Web Scraping (Ao Vivo)";
        if (urlEl) urlEl.textContent = f.url || "";
        if (apiCard) apiCard.classList.add("hidden");
        if (img) {
          img.src = `data:image/jpeg;base64,${f.screenshot_b64}`;
          img.classList.remove("hidden");
        }
      } else {
        if (hdr) hdr.textContent = "👁️ Monitor Visual do Robô (Ao Vivo)";
        if (urlEl) urlEl.textContent = f.url || "";
        if (apiCard) apiCard.classList.add("hidden");
        if (img) img.classList.add("hidden");
      }
    } catch (_) {}
  };
  poll();
  STATE.liveScreenTimer = setInterval(poll, 850);
}

function stopLiveBrowserPolling() {
  if (STATE.liveScreenTimer) {
    clearInterval(STATE.liveScreenTimer);
    STATE.liveScreenTimer = null;
  }
}

window.closeCollectModal = function () {
  stopLiveBrowserPolling();
  closeModal("modalCollect");
};

function openCollectModal() {
  const y = new Date(Date.now() - 86400000);
  const defStart = STATE.dateFrom || fmtDateISO(y);
  const defEnd = STATE.dateTo || defStart;
  document.getElementById("collectTargetDate").value = defStart;
  document.getElementById("collectTargetDateEnd").value = defEnd;
  document.getElementById("collectProgressArea").classList.add("hidden");
  document.getElementById("btnStartCollect").disabled = false;

  // Se modo Headless está desligado, já ativa o Monitor Visual do Robô automaticamente!
  const showLiveChk = document.getElementById("chkShowLiveScreen");
  showLiveChk.checked = !STATE.headlessMode;
  document.getElementById("liveBrowserPanel").classList.toggle("hidden", !showLiveChk.checked);

  const list = document.getElementById("collectSourcesChecklist");
  list.innerHTML = STATE.sources.map((s) => {
    const tagCls = s.is_builtin ? "badge-info" : (s.is_official ? "badge-ok" : "badge-warn");
    const tagTxt = s.is_builtin ? "🏛️ Oficial Nativo" : (s.is_official ? "🏛️ Oficial Aprendido" : "🔀 Alternativa");
    return `<label style="display:flex; align-items:center; gap:8px; font-size:12.5px; cursor:pointer;">
      <input type="checkbox" class="collect-src-chk" value="${esc(s.slug)}" ${s.is_active ? "checked" : ""}>
      <span>${esc(s.name)}</span>
      <span class="badge ${tagCls}" style="margin-left:auto;">${tagTxt}</span>
    </label>`;
  }).join("");
  openModal("modalCollect");
}

async function startCollectionJob() {
  const targetDate = document.getElementById("collectTargetDate").value;
  const targetDateEnd = document.getElementById("collectTargetDateEnd").value || targetDate;
  const slugs = Array.from(document.querySelectorAll(".collect-src-chk:checked")).map((c) => c.value);
  if (!slugs.length) {
    showToast("Selecione pelo menos uma fonte oficial.", "warning");
    return;
  }

  const btn = document.getElementById("btnStartCollect");
  btn.disabled = true;
  document.getElementById("collectProgressArea").classList.remove("hidden");
  document.getElementById("collectProgressFill").style.width = "10%";
  document.getElementById("collectProgressLabel").textContent = "Disparando coletores oficiais...";
  document.getElementById("collectProgressPct").textContent = "10%";
  document.getElementById("collectProgressDetails").textContent = "";

  if (document.getElementById("chkShowLiveScreen").checked || !STATE.headlessMode) {
    startLiveBrowserPolling();
  }

  try {
    const res = await apiFetch("/api/collect/run", {
      method: "POST",
      body: JSON.stringify({ target_date: targetDate, target_date_end: targetDateEnd, source_slugs: slugs }),
    });
    pollCollectionJob(res.job_id);
  } catch (err) {
    showToast(err.message, "error");
    btn.disabled = false;
    stopLiveBrowserPolling();
  }
}

async function pollCollectionJob(jobId) {
  try {
    const res = await apiFetch(`/api/collect/status/${jobId}`);
    const job = res.job;
    const total = Math.max(1, job.total_sources || 1);
    const done = job.completed_sources || 0;
    const pct = job.status === "running" ? Math.max(12, Math.round((done / total) * 100)) : 100;

    document.getElementById("collectProgressFill").style.width = `${pct}%`;
    document.getElementById("collectProgressPct").textContent = `${pct}%`;
    document.getElementById("collectProgressLabel").textContent = job.status === "running"
      ? `Coletando: ${job.current_source || "..."} (${done}/${total})`
      : `Concluído! +${job.events_inserted} novos • ${job.duplicates_skipped} duplicatas bloqueadas`;

    if (job.per_source && job.per_source.length) {
      document.getElementById("collectProgressDetails").innerHTML = job.per_source.map((ps) =>
        `<div>• <strong>${esc(ps.name)}</strong>: ${ps.found} encontrado(s), +${ps.inserted} novo(s) (${ps.latency_ms}ms) ${ps.warnings?.length ? "⚠️ " + esc(ps.warnings[0]) : "✅"}</div>`
      ).join("");
    }

    if (job.status === "running") {
      setTimeout(() => pollCollectionJob(jobId), 900);
    } else {
      stopLiveBrowserPolling();
      document.getElementById("btnStartCollect").disabled = false;
      const crossMsg = job.cross_confirmed ? ` • ✓ ${job.cross_confirmed} confirmados cruzados` : "";
      showToast(`Coleta #${jobId} finalizada: +${job.events_inserted} novos${crossMsg}!`, "success");
      refreshDashboard();
      loadSources();
    }
  } catch (err) {
    showToast(`Erro monitorando coleta: ${err.message}`, "error");
    document.getElementById("btnStartCollect").disabled = false;
  }
}

// --- Modal Exportar Excel (com Barra de Progresso Real) ---
function setExportProgress(show, pct = 0, text = "") {
  const box = document.getElementById("exportProgressBox");
  const fill = document.getElementById("exportProgressFill");
  const txt = document.getElementById("exportProgressText");
  const pctEl = document.getElementById("exportProgressPct");
  const btns = ["btnDownloadNewExcel", "btnAppendUploadExcel", "btnAppendMasterExcel"];
  btns.forEach((id) => {
    const b = document.getElementById(id);
    if (b) b.disabled = show;
  });
  if (!box) return;
  box.classList.toggle("hidden", !show);
  if (show) {
    if (fill) fill.style.width = `${Math.max(5, Math.min(100, pct))}%`;
    if (txt) txt.textContent = text;
    if (pctEl) pctEl.textContent = `${Math.round(pct)}%`;
  }
}

async function openExportModal() {
  setExportProgress(false);
  if (!STATE.settings) {
    try {
      const s = await apiFetch("/api/settings");
      STATE.settings = s.settings;
    } catch (_) {}
  }
  document.getElementById("exportMasterPathInput").value = STATE.settings?.excel_master_path || "";
  openModal("modalExport");
}

async function downloadCanonicalExcel() {
  setExportProgress(true, 25, "⏳ Consultando registros filtrados da Grade...");
  try {
    const qs = buildEventFilterParams(true);
    const resp = await apiFetch(`/api/export/excel?${qs.toString()}`);
    setExportProgress(true, 75, "📊 Gerando arquivo Excel canônico (.xlsx)...");
    const blob = await resp.blob();
    const disp = resp.headers.get("Content-Disposition") || "";
    const m = disp.match(/filename="([^"]+)"/);
    const filename = m ? m[1] : "Grade_Esportiva.xlsx";

    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);

    setExportProgress(true, 100, `✅ Planilha '${filename}' baixada (${Math.max(1, Math.round(blob.size / 1024))} KB)!`);
    showToast(`Planilha '${filename}' exportada com sucesso!`, "success");
    setTimeout(() => setExportProgress(false), 1800);
  } catch (err) {
    setExportProgress(false);
    showToast(`Erro na exportação Excel: ${err.message}`, "error");
  }
}

async function appendUploadExcel() {
  const fileInput = document.getElementById("exportUploadFile");
  if (!fileInput.files || !fileInput.files.length) {
    showToast("Selecione um arquivo .xlsx primeiro.", "warning");
    return;
  }
  const fd = new FormData();
  fd.append("file", fileInput.files[0]);
  const qs = buildEventFilterParams(true);
  for (const [k, v] of qs.entries()) fd.append(k, v);

  setExportProgress(true, 20, `📤 Enviando '${fileInput.files[0].name}' e verificando duplicatas...`);
  let animPct = 20;
  const animT = setInterval(() => {
    animPct = Math.min(85, animPct + 8);
    setExportProgress(true, animPct, "⚙️ Mesclando registros preservando estilos (zero duplicatas)...");
  }, 450);

  try {
    const resp = await apiFetch("/api/export/append-upload", { method: "POST", body: fd });
    clearInterval(animT);
    setExportProgress(true, 92, "⬇️ Preparando download da planilha atualizada...");
    const appended = resp.headers.get("X-Grade-Appended") || "0";
    const dups = resp.headers.get("X-Grade-Duplicates") || "0";
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fileInput.files[0].name.replace(/\.xlsx$/i, "_atualizada.xlsx");
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    setExportProgress(true, 100, `✅ Concluído! +${appended} novos anexados • ${dups} duplicatas bloqueadas.`);
    showToast(`Planilha atualizada! +${appended} novos anexados, ${dups} duplicatas bloqueadas.`, "success");
    setTimeout(() => setExportProgress(false), 2400);
  } catch (err) {
    clearInterval(animT);
    setExportProgress(false);
    showToast(err.message, "error");
  }
}

async function appendMasterExcel() {
  const filePath = document.getElementById("exportMasterPathInput").value.trim();
  const payload = { file_path: filePath };
  for (const [k, v] of buildEventFilterParams(true).entries()) payload[k] = v;

  setExportProgress(true, 35, "💾 Criando backup e anexando registros na planilha mestre...");
  try {
    const res = await apiFetch("/api/export/append-master", { method: "POST", body: JSON.stringify(payload) });
    setExportProgress(true, 100, `✅ Gravado! +${res.appended} novos • ${res.duplicates_skipped} duplicatas bloqueadas.`);
    showToast(`Planilha mestre gravada! +${res.appended} novos, ${res.duplicates_skipped} duplicatas bloqueadas.`, "success");
    setTimeout(() => { setExportProgress(false); closeModal("modalExport"); }, 1400);
  } catch (err) {
    setExportProgress(false);
    showToast(err.message, "error");
  }
}

// --- ABA 2: FONTES & SITE LEARNER ---
async function loadSources() {
  try {
    const res = await apiFetch("/api/sources");
    STATE.sources = res.sources || [];
    const grid = document.getElementById("sourcesGrid");
    const isViewer = STATE.user?.role === "visualizador";

    grid.innerHTML = STATE.sources.map((s) => {
      let badgeCls = "badge-info", badgeTxt = "Aguardando";
      if (s.needs_relearn) { badgeCls = "badge-warn"; badgeTxt = "⚠️ Re-aprender"; }
      else if (s.last_status === "ok") { badgeCls = "badge-ok"; badgeTxt = "● OK"; }
      else if (s.last_status === "warning") { badgeCls = "badge-warn"; badgeTxt = "▲ Atenção"; }
      else if (s.last_status === "error") { badgeCls = "badge-err"; badgeTxt = "✕ Erro"; }

      const originBadge = s.is_builtin
        ? `<span class="badge badge-info">🏛️ Oficial Nativo</span>`
        : (s.is_official ? `<span class="badge badge-ok">🏛️ Oficial</span>` : `<span class="badge badge-warn">🔀 Alternativa</span>`);

      return `<div class="source-card ${s.is_active ? "" : "inactive"} ${s.needs_relearn ? "relearn" : ""}">
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px;">
          <div>
            <strong style="color:#fff; font-size:13.5px;">${esc(s.name)}</strong>
            <div style="margin:3px 0;">${originBadge}</div>
            <div style="font-size:11px; color:var(--text-muted); word-break:break-all;">${esc(s.url)}</div>
          </div>
          <span class="badge ${badgeCls}">${badgeTxt}</span>
        </div>
        <p style="font-size:12px; color:var(--text-secondary);">${esc(s.description || s.user_instruction || "Fonte oficial configurada.")}</p>
        <div class="source-meta">
          <span>Tipo: <strong>${esc(s.source_type)}</strong></span>
          <span>Últ. coleta: <strong>${esc(s.last_run_at || "Nunca")}</strong></span>
          <span>Itens: <strong>${s.last_events_count ?? 0}</strong></span>
          <span>Latência: <strong>${s.last_latency_ms ?? 0}ms</strong></span>
        </div>
        ${s.last_error ? `<div style="font-size:11px; color:#fca5a5; background:rgba(239,68,68,0.1); padding:5px 8px; border-radius:6px;">${esc(s.last_error)}</div>` : ""}
        ${s.draft_recipe_json ? `<div style="font-size:11.5px; color:#fde68a; background:rgba(245,158,11,0.14); border:1px solid rgba(245,158,11,0.4); padding:7px 9px; border-radius:6px; display:flex; justify-content:space-between; align-items:center; gap:8px;">
          <span>🩺 Auto-Cura sugeriu nova receita (${s.draft_preview_count || 0} eventos)</span>
          ${isViewer ? "" : `<button class="btn btn-success btn-sm" onclick="approveDraftRecipe(${s.id})">Aprovar 1-Clique</button>`}
        </div>` : ""}
        ${isViewer ? "" : `<div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:auto; padding-top:6px;">
          <button class="btn btn-cyan btn-sm" onclick="testSingleSource(${s.id})">▶ Testar</button>
          <button class="btn btn-ghost btn-sm" onclick="toggleSourceActive(${s.id}, ${s.is_active ? "false" : "true"})">${s.is_active ? "⏸ Pausar" : "▶ Ativar"}</button>
          ${!s.is_builtin ? `<button class="btn btn-ghost btn-sm" onclick="loadSourceIntoLearner(${s.id})">🔄 Re-aprender</button>` : ""}
          ${!s.is_builtin ? `<button class="btn btn-danger btn-sm" onclick="deleteLearnedSource(${s.id})">🗑</button>` : ""}
        </div>`}
      </div>`;
    }).join("");
  } catch (err) {
    showToast(`Erro ao carregar fontes: ${err.message}`, "error");
  }
}

window.toggleSourceActive = async function (id, active) {
  try {
    await apiFetch(`/api/sources/${id}`, { method: "PUT", body: JSON.stringify({ is_active: active }) });
    showToast(active ? "Fonte ativada!" : "Fonte pausada.", "info");
    loadSources();
  } catch (err) { showToast(err.message, "error"); }
};

window.testSingleSource = async function (id) {
  showToast("Testando conector oficial...", "info");
  try {
    const res = await apiFetch(`/api/sources/${id}/test`, { method: "POST", body: JSON.stringify({}) });
    const j = res.job || {};
    showToast(`Teste finalizado: ${j.events_found ?? 0} encontrados, +${j.events_inserted ?? 0} novos inseridos!`, "success");
    loadSources();
    refreshDashboard();
  } catch (err) { showToast(err.message, "error"); }
};

window.deleteLearnedSource = async function (id) {
  if (!confirm("Remover esta fonte aprendida do coletor?")) return;
  try {
    await apiFetch(`/api/sources/${id}`, { method: "DELETE" });
    showToast("Fonte removida.", "info");
    loadSources();
  } catch (err) { showToast(err.message, "error"); }
};

window.loadSourceIntoLearner = function (id) {
  const src = STATE.sources.find((x) => x.id === id);
  if (!src) return;
  STATE.learnerEditSourceId = src.id;
  document.getElementById("learnerUrl").value = src.url;
  document.getElementById("learnerName").value = src.name;
  document.getElementById("learnerBroadcaster").value = src.default_broadcaster || "";
  document.getElementById("learnerPrefix").value = src.default_prefix || "";
  document.getElementById("learnerInstruction").value = src.user_instruction || src.description || "";
  window.scrollTo({ top: 0, behavior: "smooth" });
  showToast(`Fonte '${src.name}' carregada no Site Learner para re-aprendizado.`, "info");
};

async function runSiteLearner(isRefine = false) {
  const url = document.getElementById("learnerUrl").value.trim();
  if (!url) {
    showToast("Informe a URL do site oficial para o motor analisar.", "warning");
    return;
  }

  const btn = document.getElementById("btnAnalyzeSite");
  const loadMsg = document.getElementById("learnerLoadingMsg");
  btn.disabled = true;
  loadMsg.classList.remove("hidden");

  let prevRecipe = null;
  if (isRefine) {
    try {
      const txt = document.getElementById("learnerRecipeJson").value.trim();
      if (txt) prevRecipe = JSON.parse(txt);
    } catch (_) {
      prevRecipe = STATE.learnerLastResult?.recipe || null;
    }
  }

  try {
    const res = await apiFetch("/api/site-learner/analyze", {
      method: "POST",
      body: JSON.stringify({
        url,
        user_instruction: document.getElementById("learnerInstruction").value.trim(),
        default_broadcaster: document.getElementById("learnerBroadcaster").value.trim(),
        default_prefix: document.getElementById("learnerPrefix").value.trim(),
        force_visible: document.getElementById("learnerForceVisible").checked,
        feedback: isRefine ? document.getElementById("learnerFeedback").value.trim() : "",
        previous_recipe: prevRecipe,
      }),
    });

    STATE.learnerLastResult = res;
    renderLearnerResult(res);

    if (!document.getElementById("learnerName").value.trim() && res.page_title) {
      document.getElementById("learnerName").value = res.page_title.slice(0, 60);
    }

    if (res.success) {
      showToast(`Site aprendido com ${res.confidence}% de confiança (${res.total_extracted} eventos na prévia)!`, "success");
    } else {
      showToast(res.error || "Não foi possível extrair eventos automaticamente.", "warning");
    }
  } catch (err) {
    showToast(`Erro no Site Learner: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    loadMsg.classList.add("hidden");
  }
}

function renderLearnerResult(res) {
  document.getElementById("learnerResultBox").classList.remove("hidden");
  document.getElementById("learnerStrategyBadge").textContent = res.strategy_label || res.recipe?.strategy || "Receita";
  const conf = res.confidence ?? 0;
  const cBadge = document.getElementById("learnerConfidenceBadge");
  cBadge.textContent = `Confiança: ${conf}%${res.used_ai ? " (IA Gemini)" : " (Motor Local)"}`;
  cBadge.className = `badge ${conf >= 75 ? "badge-ok" : conf >= 45 ? "badge-warn" : "badge-err"}`;
  document.getElementById("learnerCountBadge").textContent = `${res.total_extracted ?? (res.preview_events || []).length} evento(s) extraído(s)`;
  document.getElementById("learnerSummaryText").textContent = res.analysis_summary || "";
  document.getElementById("learnerRecipeJson").value = JSON.stringify(res.recipe || {}, null, 2);

  // APIs XHR descobertas
  const apis = res.discovered_apis || [];
  const apiBox = document.getElementById("learnerApisBox");
  if (apis.length) {
    apiBox.classList.remove("hidden");
    document.getElementById("learnerApisList").innerHTML = apis.slice(0, 8).map((a) =>
      `<span class="badge badge-info" title="${esc(a.url)}" style="cursor:pointer;" onclick="document.getElementById('learnerUrl').value='${esc(a.url)}'">${esc(a.url.slice(0, 68))}${a.url.length > 68 ? "…" : ""}</span>`
    ).join("");
  } else {
    apiBox.classList.add("hidden");
  }

  // Screenshot visual capturado pelo Playwright no Site Learner
  const shotBox = document.getElementById("learnerScreenshotBox");
  const shotImg = document.getElementById("learnerScreenshotImg");
  if (shotBox && shotImg) {
    if (res.screenshot_b64) {
      shotImg.src = `data:image/jpeg;base64,${res.screenshot_b64}`;
      shotBox.classList.remove("hidden");
    } else {
      shotBox.classList.add("hidden");
    }
  }

  // Tabela de prévia
  const evs = res.preview_events || [];
  const tbody = document.getElementById("learnerPreviewBody");
  if (!evs.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-state">Nenhum evento na prévia. Tente informar um ajuste abaixo ou editar a receita JSON.</td></tr>`;
  } else {
    tbody.innerHTML = evs.slice(0, 20).map((e) => `<tr>
      <td>${esc(e.event_date || e.DATA)}</td>
      <td><span class="badge badge-bc">${esc(e.broadcaster || e.EMISSORA)}</span></td>
      <td><code>${esc(e.event_time || e.HORA)}</code></td>
      <td><strong>${esc(e.home_team || e["TIME CASA"])}</strong></td>
      <td>${esc(e.away_team || e["TIME VISITANTE"] || "—")}</td>
      <td>${esc(e.championship || e.CAMPEONATO)}</td>
    </tr>`).join("");
  }
}

async function saveLearnedSite() {
  const name = document.getElementById("learnerName").value.trim();
  const url = document.getElementById("learnerUrl").value.trim();
  if (!name || !url) {
    showToast("Preencha o Nome da Fonte e a URL.", "warning");
    return;
  }

  let recipe;
  try {
    recipe = JSON.parse(document.getElementById("learnerRecipeJson").value);
  } catch (err) {
    showToast("JSON da receita inválido. Revise antes de salvar.", "error");
    return;
  }

  const importNow = document.getElementById("learnerImportNow").checked;
  try {
    const res = await apiFetch("/api/site-learner/save", {
      method: "POST",
      body: JSON.stringify({
        name,
        url,
        default_broadcaster: document.getElementById("learnerBroadcaster").value.trim(),
        default_prefix: document.getElementById("learnerPrefix").value.trim(),
        user_instruction: document.getElementById("learnerInstruction").value.trim(),
        recipe,
        import_preview_events: importNow ? (STATE.learnerLastResult?.preview_events || []) : null,
        source_id: STATE.learnerEditSourceId,
      }),
    });
    showToast(`Fonte '${name}' salva e ativada! ${res.imported_now ? `(+${res.imported_now} eventos importados agora)` : ""}`, "success");
    resetLearnerForm();
    loadSources();
    refreshDashboard();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function resetLearnerForm() {
  STATE.learnerLastResult = null;
  STATE.learnerEditSourceId = null;
  document.getElementById("learnerUrl").value = "";
  document.getElementById("learnerName").value = "";
  document.getElementById("learnerBroadcaster").value = "";
  document.getElementById("learnerPrefix").value = "";
  document.getElementById("learnerInstruction").value = "";
  document.getElementById("learnerFeedback").value = "";
  document.getElementById("learnerForceVisible").checked = false;
  document.getElementById("learnerResultBox").classList.add("hidden");
  document.getElementById("learnerRecipeEditorWrap").classList.add("hidden");
}

async function loadSiteTemplates() {
  try {
    const res = await apiFetch("/api/site-learner/templates");
    STATE.siteTemplates = res.templates || [];
    const bar = document.getElementById("learnerTemplatesBar");
    if (!bar) return;
    bar.innerHTML = STATE.siteTemplates.map((t) =>
      `<button type="button" class="template-chip" onclick="applySiteTemplate('${esc(t.id)}')">⚡ ${esc(t.name)}</button>`
    ).join("");
  } catch (_) {}
}

window.applySiteTemplate = function (tid) {
  const t = STATE.siteTemplates.find((x) => x.id === tid);
  if (!t) return;
  document.getElementById("learnerUrl").value = t.url;
  document.getElementById("learnerName").value = t.name;
  document.getElementById("learnerBroadcaster").value = t.default_broadcaster || "";
  document.getElementById("learnerPrefix").value = t.default_prefix || "";
  document.getElementById("learnerInstruction").value = t.instruction || "";
  showToast(`Template '${t.name}' carregado! Clique em "Analisar e Aprender Site".`, "info");
};

window.approveDraftRecipe = async function (id) {
  try {
    const res = await apiFetch(`/api/sources/${id}/approve-draft`, { method: "POST" });
    showToast(res.message || "Receita auto-curada aprovada!", "success");
    loadSources();
  } catch (err) {
    showToast(err.message, "error");
  }
};

async function runBulkAction(action, extra = {}) {
  const ids = Array.from(STATE.selectedIds);
  if (!ids.length) return;
  if (action === "delete" && !confirm(`Excluir permanentemente ${ids.length} evento(s) selecionado(s)?`)) return;
  try {
    const res = await apiFetch("/api/events/bulk", {
      method: "POST",
      body: JSON.stringify(Object.assign({ action, ids }, extra)),
    });
    showToast(`Ação em lote aplicada a ${res.affected} evento(s)!`, "success");
    STATE.selectedIds.clear();
    const selAll = document.getElementById("chkSelectAll");
    if (selAll) selAll.checked = false;
    updateBulkBar();
    refreshDashboard();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function exportSelectedEventsExcel() {
  const ids = Array.from(STATE.selectedIds);
  if (!ids.length) return;
  try {
    const resp = await apiFetch("/api/export/excel-selected", {
      method: "POST",
      body: JSON.stringify({ ids }),
    });
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "Grade_Esportiva_Selecionados.xlsx";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showToast(`Exportados ${ids.length} eventos selecionados para Excel!`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function runImportHistoricalExcel() {
  const inp = document.getElementById("importExcelFile");
  if (!inp.files || !inp.files.length) {
    showToast("Selecione um arquivo Pasta1.xlsx primeiro.", "warning");
    return;
  }
  const fd = new FormData();
  fd.append("file", inp.files[0]);
  const resBox = document.getElementById("importExcelResult");
  try {
    const res = await apiFetch("/api/import/excel", { method: "POST", body: fd });
    resBox.classList.remove("hidden");
    resBox.innerHTML = `✅ <strong>Importação concluída (${esc(res.sheet_name)}):</strong> +${res.imported} novos eventos importados • ${res.duplicates_skipped} duplicatas bloqueadas • ${res.invalid_rows} linha(s) ignorada(s).`;
    showToast(`Importação concluída: +${res.imported} eventos no banco!`, "success");
    refreshDashboard();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function openAuditTrailModal() {
  openModal("modalAudit");
  const tbody = document.getElementById("auditTableBody");
  tbody.innerHTML = `<tr><td colspan="4" class="empty-state">Carregando trilha de auditoria...</td></tr>`;
  try {
    const res = await apiFetch("/api/audit/events?limit=80");
    const list = res.audits || [];
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="empty-state">Nenhuma alteração manual registrada ainda.</td></tr>`;
      return;
    }
    tbody.innerHTML = list.map((a) => `<tr>
      <td style="white-space:nowrap;"><code>${esc(a.created_at)}</code></td>
      <td><strong>${esc(a.actor_username)}</strong></td>
      <td><span class="badge badge-info">${esc(a.action)}</span></td>
      <td>${esc(a.summary)}</td>
    </tr>`).join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="4" class="empty-state">${esc(err.message)}</td></tr>`;
  }
}

// --- Radar de Descoberta Automática de Novas Fontes (10:00 BRT) ---
async function loadDiscoveredSources() {
  try {
    const res = await apiFetch(`/api/discovery/sources?status=${encodeURIComponent(STATE.discoveryFilter)}`);
    const counts = res.counts || { pending: 0, approved: 0, rejected: 0 };
    const sch = res.scheduler || {};
    const radar = res.radar || {};

    const pEl = document.getElementById("discCntPending");
    const aEl = document.getElementById("discCntApproved");
    const rEl = document.getElementById("discCntRejected");
    if (pEl) pEl.textContent = String(counts.pending || 0);
    if (aEl) aEl.textContent = String(counts.approved || 0);
    if (rEl) rEl.textContent = String(counts.rejected || 0);

    const navBadge = document.getElementById("navDiscoveryPendingBadge");
    if (navBadge) {
      navBadge.textContent = String(counts.pending || 0);
      navBadge.classList.toggle("hidden", !(counts.pending > 0));
    }

    const schBadge = document.getElementById("discScheduleBadge");
    if (schBadge) {
      schBadge.textContent = sch.discovery_enabled
        ? `⏰ Diário ${sch.discovery_time || "10:00"} BRT`
        : "⏸ Radar automático pausado";
    }

    if (radar.running) {
      showDiscoveryProgress(radar);
      startDiscoveryPolling();
    } else {
      stopDiscoveryPolling();
      document.getElementById("discProgressBox")?.classList.add("hidden");
    }

    const grid = document.getElementById("discoveryGrid");
    if (!grid) return;
    const items = res.items || [];
    const isViewer = STATE.user?.role === "visualizador";

    if (!items.length) {
      grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">${
        STATE.discoveryFilter === "pending"
          ? "Nenhuma nova fonte pendente no momento. Clique em <strong>🔎 Buscar Novas Fontes Agora</strong> ou aguarde a rotina das 10:00 BRT."
          : "Nenhum item nesta categoria."
      }</div>`;
      return;
    }

    grid.innerHTML = items.map((d) => {
      const catBadge = d.category === "official"
        ? `<span class="badge badge-ok">🏛️ Oficial</span>`
        : `<span class="badge badge-warn">🔀 Alternativa</span>`;
      const kindBadge = d.discovery_kind === "youtube_channel"
        ? `<span class="badge badge-bc">▶️ Canal YouTube</span>`
        : `<span class="badge badge-info">🌐 Site / API (${esc(d.strategy || "web")})</span>`;
      const confBadge = `<span class="badge ${d.confidence >= 80 ? "badge-ok" : "badge-info"}">${d.confidence}% confiança</span>`;

      const samples = d.sample_events || [];
      const previewHtml = samples.length
        ? `<details style="font-size:11.5px; margin-top:4px;">
             <summary style="cursor:pointer; color:#93c5fd; font-weight:600;">👁️ Ver amostra capturada (${samples.length} evento(s))</summary>
             <div style="margin-top:6px; background:rgba(6,9,17,0.8); padding:6px 8px; border-radius:6px; max-height:140px; overflow-y:auto;">
               ${samples.slice(0, 5).map((e) => `<div style="border-bottom:1px solid rgba(255,255,255,0.05); padding:2px 0;">• <code>${esc(e.DATA || "")} ${esc(e.HORA || "")}</code> — <strong>${esc(e["TIME CASA"] || e.home_team || "")}</strong> ${e["TIME VISITANTE"] ? "x " + esc(e["TIME VISITANTE"]) : ""} (${esc(e.EMISSORA || "")})</div>`).join("")}
             </div>
           </details>`
        : "";

      let actionsHtml = "";
      if (d.status === "pending" && !isViewer) {
        actionsHtml = `<div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:auto; padding-top:8px;">
          <button class="btn btn-success btn-sm" onclick="approveDiscoveredSource(${d.id}, false)">✅ Autorizar (Alternativa)</button>
          <button class="btn btn-primary btn-sm" onclick="approveDiscoveredSource(${d.id}, true)">🏛️ Autorizar (Oficial)</button>
          <button class="btn btn-danger btn-sm" onclick="rejectDiscoveredSource(${d.id})">✕ Descartar</button>
        </div>`;
      } else if (d.status === "approved") {
        actionsHtml = `<div style="font-size:11.5px; color:#34d399; margin-top:auto; padding-top:6px;">✅ Autorizada por <strong>${esc(d.reviewed_by)}</strong> em ${esc(d.reviewed_at)}</div>`;
      } else if (d.status === "rejected") {
        actionsHtml = `<div style="display:flex; justify-content:space-between; align-items:center; margin-top:auto; padding-top:6px; font-size:11.5px; color:var(--text-muted);">
          <span>✕ Descartada por ${esc(d.reviewed_by)}</span>
          ${isViewer ? "" : `<button class="btn btn-ghost btn-sm" onclick="approveDiscoveredSource(${d.id}, false)">Reativar</button>`}
        </div>`;
      }

      return `<div class="source-card">
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:6px; flex-wrap:wrap;">
          <strong style="color:#fff; font-size:13.5px;">${esc(d.name)}</strong>
          ${confBadge}
        </div>
        <div style="display:flex; gap:5px; flex-wrap:wrap;">${catBadge}${kindBadge}${d.default_prefix ? `<span class="badge badge-bc">${esc(d.default_prefix)}</span>` : ""}</div>
        <div style="font-size:11px; color:var(--text-muted); word-break:break-all;"><a href="${esc(d.url)}" target="_blank" rel="noopener" style="color:#60a5fa; text-decoration:none;">${esc(d.url)} ↗</a></div>
        <p style="font-size:12px; color:var(--text-secondary);">${esc(d.reason)}</p>
        ${previewHtml}
        ${actionsHtml}
      </div>`;
    }).join("");
  } catch (_) {}
}

function showDiscoveryProgress(radar) {
  const box = document.getElementById("discProgressBox");
  const txt = document.getElementById("discProgressText");
  if (!box || !txt) return;
  box.classList.remove("hidden");
  txt.textContent = `⏳ ${radar.current_step || "Buscando novas fontes..."} (${radar.checked || 0} avaliadas • ${radar.new_found || 0} nova(s) encontrada(s))`;
}

function startDiscoveryPolling() {
  stopDiscoveryPolling();
  STATE.discoveryTimer = setInterval(async () => {
    try {
      const st = await apiFetch("/api/discovery/status");
      if (st.running) {
        showDiscoveryProgress(st);
      } else {
        stopDiscoveryPolling();
        document.getElementById("discProgressBox")?.classList.add("hidden");
        document.getElementById("btnRunDiscovery").disabled = false;
        showToast(st.last_summary || "Radar de descoberta concluído!", "success");
        loadDiscoveredSources();
      }
    } catch (_) {
      stopDiscoveryPolling();
    }
  }, 1200);
}

function stopDiscoveryPolling() {
  if (STATE.discoveryTimer) {
    clearInterval(STATE.discoveryTimer);
    STATE.discoveryTimer = null;
  }
}

async function runDiscoveryNow() {
  const btn = document.getElementById("btnRunDiscovery");
  const focusQ = (document.getElementById("discFocusQuery")?.value || "").trim();
  btn.disabled = true;
  showDiscoveryProgress({ current_step: "Iniciando Radar de Descoberta...", checked: 0, new_found: 0 });
  try {
    await apiFetch("/api/discovery/run", { method: "POST", body: JSON.stringify({ focus_query: focusQ }) });
    startDiscoveryPolling();
  } catch (err) {
    btn.disabled = false;
    document.getElementById("discProgressBox")?.classList.add("hidden");
    showToast(err.message, "error");
  }
}

window.approveDiscoveredSource = async function (id, asOfficial) {
  try {
    const res = await apiFetch(`/api/discovery/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ as_official: !!asOfficial }),
    });
    showToast(`Fonte '${res.name}' autorizada como ${asOfficial ? "Oficial" : "Alternativa"} e integrada à coleta!`, "success");
    loadDiscoveredSources();
    loadSources();
    loadYoutubeChannels();
  } catch (err) {
    showToast(err.message, "error");
  }
};

window.rejectDiscoveredSource = async function (id) {
  try {
    await apiFetch(`/api/discovery/${id}/reject`, { method: "POST" });
    showToast("Sugestão descartada (não será sugerida novamente).", "info");
    loadDiscoveredSources();
  } catch (err) {
    showToast(err.message, "error");
  }
};

// --- Canais YouTube ---
async function loadYoutubeChannels() {
  try {
    const res = await apiFetch("/api/youtube/channels");
    const tbody = document.getElementById("ytChannelsBody");
    tbody.innerHTML = (res.channels || []).map((c) => `<tr>
      <td><strong>${esc(c.name)}</strong></td>
      <td><code>${esc(c.channel_id)}</code></td>
      <td><span class="badge badge-bc">${esc(c.broadcaster)}</span></td>
      <td>${esc(c.default_prefix || "Auto")}</td>
      <td><button class="btn btn-danger btn-sm" onclick="deleteYtChannel(${c.id})">🗑</button></td>
    </tr>`).join("");
  } catch (_) {}
}

async function addYtChannel() {
  const payload = {
    channel_id: document.getElementById("ytNewChannelId").value.trim(),
    name: document.getElementById("ytNewName").value.trim(),
    broadcaster: document.getElementById("ytNewBroadcaster").value.trim(),
    default_prefix: document.getElementById("ytNewPrefix").value.trim(),
    is_active: true,
  };
  if (!payload.channel_id || !payload.name) {
    showToast("Informe Channel ID e Nome do canal.", "warning");
    return;
  }
  try {
    await apiFetch("/api/youtube/channels", { method: "POST", body: JSON.stringify(payload) });
    document.getElementById("ytNewChannelId").value = "";
    document.getElementById("ytNewName").value = "";
    document.getElementById("ytNewBroadcaster").value = "";
    showToast("Canal oficial YouTube adicionado!", "success");
    loadYoutubeChannels();
  } catch (err) { showToast(err.message, "error"); }
}

window.deleteYtChannel = async function (id) {
  if (!confirm("Remover canal YouTube?")) return;
  try {
    await apiFetch(`/api/youtube/channels/${id}`, { method: "DELETE" });
    loadYoutubeChannels();
  } catch (err) { showToast(err.message, "error"); }
};

// --- ABA 3: CENTRAL DE LOGS ---
function startLogPolling() {
  stopLogPolling();
  STATE.logTimer = setInterval(() => {
    if (STATE.activeTab === "logs" && document.getElementById("logAutoRefresh").checked) {
      loadLogs();
    }
  }, 4000);
}

function stopLogPolling() {
  if (STATE.logTimer) {
    clearInterval(STATE.logTimer);
    STATE.logTimer = null;
  }
}

async function loadLogs() {
  const qs = new URLSearchParams({ limit: "250" });
  const sev = document.getElementById("logSeverity").value;
  const mod = document.getElementById("logModule").value;
  const search = document.getElementById("logSearch").value.trim();
  if (sev && sev !== "ALL") qs.set("severity", sev);
  if (mod && mod !== "ALL") qs.set("module", mod);
  if (search) qs.set("search", search);

  try {
    const res = await apiFetch(`/api/logs?${qs.toString()}`);
    const modSel = document.getElementById("logModule");
    const curMod = modSel.value;
    modSel.innerHTML = `<option value="ALL">Todos Módulos</option>` +
      (res.modules || []).map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
    if (curMod && Array.from(modSel.options).some((o) => o.value === curMod)) modSel.value = curMod;

    document.getElementById("logStatsBadge").textContent = `${res.counts.total} linhas (${res.counts.error} erros • ${res.file_size_kb} KB)`;

    const con = document.getElementById("logConsole");
    if (!res.logs.length) {
      con.innerHTML = `<div class="empty-state">Nenhum registro de log com os filtros aplicados.</div>`;
      return;
    }
    con.innerHTML = res.logs.map((l) => {
      const bCls = l.severity === "ERROR" ? "badge-err" : l.severity === "WARNING" ? "badge-warn" : "badge-info";
      return `<div class="log-line ${esc(l.severity)}">
        <span class="log-ts">${esc(l.timestamp)}</span>
        <span><span class="badge ${bCls}">${esc(l.severity)}</span></span>
        <span class="log-mod" title="${esc(l.module)}">${esc(l.module)}</span>
        <span class="log-msg">${esc(l.message)}</span>
      </div>`;
    }).join("");
  } catch (err) {
    showToast(`Erro ao ler logs: ${err.message}`, "error");
  }
}

async function loadJobsHistory() {
  try {
    const res = await apiFetch("/api/collect/jobs?limit=30");
    const tbody = document.getElementById("jobsHistoryBody");
    const jobs = res.jobs || [];
    if (!jobs.length) {
      tbody.innerHTML = `<tr><td colspan="10" class="empty-state">Nenhuma execução registrada ainda.</td></tr>`;
      return;
    }
    tbody.innerHTML = jobs.map((j) => {
      const stCls = j.status === "completed" ? "badge-ok" : j.status === "running" ? "badge-info" : "badge-warn";
      return `<tr>
        <td><strong>#${j.id}</strong></td>
        <td>${esc(j.trigger_type)}</td>
        <td>${esc(j.triggered_by)}</td>
        <td>${esc(fmtDateBR(j.target_date))}</td>
        <td>${esc(j.started_at)}</td>
        <td>${((j.duration_ms || 0) / 1000).toFixed(1)}s</td>
        <td>${j.events_found ?? 0}</td>
        <td><strong style="color:#34d399;">+${j.events_inserted ?? 0}</strong></td>
        <td>${j.duplicates_skipped ?? 0}</td>
        <td><span class="badge ${stCls}">${esc(j.status)}</span></td>
      </tr>`;
    }).join("");
  } catch (_) {}
}

// --- ABA 4: CONFIGURAÇÕES ---
async function loadSettingsAll() {
  try {
    const res = await apiFetch("/api/settings");
    const s = res.settings || {};
    STATE.settings = s;

    document.getElementById("cfgHeadless").checked = !!s.headless_mode;
    document.getElementById("cfgBlockAssets").checked = !!s.block_heavy_assets;
    document.getElementById("cfgScheduleEnabled").checked = !!s.schedule_enabled;
    document.getElementById("cfgScheduleTime").value = s.schedule_time || "09:00";
    const dEn = document.getElementById("cfgDiscoveryEnabled");
    const dTm = document.getElementById("cfgDiscoveryTime");
    if (dEn) dEn.checked = s.discovery_enabled !== false;
    if (dTm) dTm.value = s.discovery_time || "10:00";
    document.getElementById("cfgWindowDays").value = s.default_window_days ?? 1;
    document.getElementById("cfgTimeout").value = s.request_timeout_sec ?? 30;
    document.getElementById("cfgRetries").value = s.max_retries ?? 2;
    document.getElementById("cfgUserAgent").value = s.user_agent || "";

    document.getElementById("cfgExcelPath").value = s.excel_master_path || "";
    document.getElementById("cfgExcelAutoAppend").checked = !!s.excel_auto_append;
    document.getElementById("cfgExcelAutoBackup").checked = !!s.excel_auto_backup;

    document.getElementById("cfgYoutubeKey").value = res.secrets?.youtube_api_key_masked || "";
    document.getElementById("ytKeyStatus").textContent = res.secrets?.youtube_configured
      ? "✅ Chave YouTube configurada e protegida."
      : "⚠️ Nenhuma chave YouTube configurada ainda.";

    const ghInput = document.getElementById("cfgGithubToken");
    const ghStatus = document.getElementById("ghTokenStatus");
    if (ghInput) ghInput.value = res.secrets?.github_token_masked || "";
    if (ghStatus) {
      ghStatus.textContent = res.secrets?.github_configured
        ? "✅ Token GitHub configurado para Auto-Update."
        : "ℹ️ Opcional para repositórios públicos.";
    }

    document.getElementById("cfgGeminiEnabled").checked = !!s.gemini_enabled;
    document.getElementById("cfgGeminiModel").value = s.gemini_model || "gemini-2.5-flash";
    const g = res.secrets?.gemini || {};
    document.getElementById("cfgGeminiKey").value = g.api_key_masked || "";
    document.getElementById("geminiUsageBox").textContent =
      `Consumo mensal IA: ${g.monthly_calls || 0} chamadas • ${g.monthly_tokens || 0} tokens • US$ ${(g.monthly_cost_usd || 0).toFixed(4)} (R$ ${(g.monthly_cost_brl || 0).toFixed(2)})`;

    document.getElementById("learnerAiModePill").textContent = g.configured && s.gemini_enabled
      ? "Modo Híbrido: Local + Gemini AI Ativo"
      : "Modo Local Gratuito (XHR + DOM)";

    loadDictionaryTables();
    loadLdapAndUsers();

    const isAdmin = STATE.user?.role === "admin";
    const roBanner = document.getElementById("settingsReadOnlyBanner");
    if (roBanner) {
      roBanner.classList.toggle("hidden", isAdmin);
      const roLbl = document.getElementById("roRoleLabel");
      if (roLbl) roLbl.textContent = (STATE.user?.role || "operador").toUpperCase();
    }
    document.querySelectorAll(".admin-only-btn").forEach((b) => {
      b.disabled = !isAdmin;
      b.title = isAdmin ? "" : "Ação exclusiva para Administradores";
    });
  } catch (err) {
    showToast(`Erro ao carregar configurações: ${err.message}`, "error");
  }
}

async function saveSettingsBlock(payload, msg) {
  try {
    const res = await apiFetch("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
    STATE.settings = res.settings;
    STATE.headlessMode = !!res.settings.headless_mode;
    showToast(msg, "success");
    // Atualiza badges do topo imediatamente
    const hBadge = document.getElementById("navHeadlessBadge");
    hBadge.className = res.settings.headless_mode ? "status-pill green" : "status-pill amber";
    hBadge.textContent = res.settings.headless_mode ? "🕵️ Headless ON" : "👁️ Navegador Visível";
    document.getElementById("navScheduleBadge").textContent = res.settings.schedule_enabled
      ? `⏰ ${res.settings.schedule_time} BRT`
      : "⏸ Agendador OFF";
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function loadDictionaryTables() {
  try {
    const [pRes, aRes] = await Promise.all([apiFetch("/api/prefixes"), apiFetch("/api/aliases")]);
    document.getElementById("prefixesBody").innerHTML = (pRes.prefixes || []).map((p) => `<tr>
      <td><span class="badge-prefix" style="background:${esc(p.color)}">${esc(p.code)}</span></td>
      <td>${esc(p.modality)}</td>
      <td>${p.is_individual ? "Sim" : "Não"}</td>
      <td style="font-size:11.5px; color:var(--text-muted); max-width:340px;">${esc(p.keywords)}</td>
      <td><button class="btn btn-danger btn-sm" onclick="deletePrefix('${esc(p.code)}')">🗑</button></td>
    </tr>`).join("");

    document.getElementById("aliasesBody").innerHTML = (aRes.aliases || []).map((a) => `<tr>
      <td><code>${esc(a.alias)}</code></td>
      <td><span class="badge badge-bc">${esc(a.canonical)}</span></td>
      <td><button class="btn btn-danger btn-sm" onclick="deleteAlias('${esc(a.alias)}')">🗑</button></td>
    </tr>`).join("");
  } catch (_) {}
}

window.deletePrefix = async function (code) {
  try {
    await apiFetch(`/api/prefixes/${encodeURIComponent(code)}`, { method: "DELETE" });
    loadPrefixes();
    loadDictionaryTables();
  } catch (err) { showToast(err.message, "error"); }
};

window.deleteAlias = async function (alias) {
  try {
    await apiFetch(`/api/aliases/${encodeURIComponent(alias)}`, { method: "DELETE" });
    loadDictionaryTables();
  } catch (err) { showToast(err.message, "error"); }
};

async function loadLdapAndUsers() {
  try {
    const [lRes, uRes] = await Promise.all([apiFetch("/api/ldap/config"), apiFetch("/api/users")]);
    const c = lRes.config || {};
    const canManage = !!uRes.can_manage;

    document.getElementById("ldapActive").checked = !!c.is_active;
    document.getElementById("ldapName").value = c.name || "";
    document.getElementById("ldapServer").value = c.server || "";
    document.getElementById("ldapPort").value = c.port || 389;
    document.getElementById("ldapTimeout").value = c.timeout_sec || 5;
    document.getElementById("ldapBindUser").value = c.bind_user || "";
    document.getElementById("ldapBindPass").value = c.bind_password || "";
    document.getElementById("ldapBaseDn").value = c.base_dn || "";
    document.getElementById("ldapDefaultRole").value = c.default_role || "operador";
    const admField = document.getElementById("ldapAdminUsers");
    if (admField) {
      admField.value = Array.isArray(c.admin_users) ? c.admin_users.join(", ") : (c.admin_users || "");
    }

    const users = uRes.users || [];
    const tbody = document.getElementById("usersBody");
    if (!users.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="empty-state">Nenhum usuário cadastrado.</td></tr>`;
      return;
    }

    tbody.innerHTML = users.map((u) => {
      const roleCell = canManage
        ? `<select onchange="changeUserRole(${u.id}, this.value)" style="padding:3px 6px; font-size:11.5px;">
             <option value="admin" ${u.role === "admin" ? "selected" : ""}>🛡️ admin</option>
             <option value="operador" ${u.role === "operador" ? "selected" : ""}>operador</option>
             <option value="visualizador" ${u.role === "visualizador" ? "selected" : ""}>visualizador</option>
           </select>`
        : `<span class="badge ${u.role === "admin" ? "badge-ok" : "badge-info"}">${u.role === "admin" ? "🛡️ ADMIN" : esc(u.role.toUpperCase())}</span>`;

      const actionCell = canManage
        ? `<div style="display:flex; gap:5px; flex-wrap:wrap;">
             ${u.role !== "admin" ? `<button class="btn btn-primary btn-sm" onclick="changeUserRole(${u.id}, 'admin', true)">🛡️ Tornar Admin</button>` : ""}
             <button class="btn btn-ghost btn-sm" onclick="toggleUserActive(${u.id}, ${u.is_active ? "false" : "true"})">${u.is_active ? "Desativar" : "Ativar"}</button>
             ${u.username.toLowerCase() !== (STATE.user?.username || "").toLowerCase() ? `<button class="btn btn-danger btn-sm" onclick="deleteUserAccount(${u.id}, '${esc(u.username)}')" title="Excluir">🗑</button>` : ""}
           </div>`
        : `<span style="font-size:11px; color:var(--text-muted);">Somente Admin</span>`;

      return `<tr>
        <td><strong>${esc(u.username)}</strong></td>
        <td>${esc(u.full_name)}</td>
        <td><span class="badge ${u.auth_type === "ldap" ? "badge-info" : "badge-bc"}">${esc(u.auth_type.toUpperCase())}</span></td>
        <td>${roleCell}</td>
        <td><span class="badge ${u.is_active ? "badge-ok" : "badge-err"}">${u.is_active ? "Ativo" : "Inativo"}</span></td>
        <td style="font-size:11.5px; color:var(--text-muted);">${esc(u.last_login || "—")}</td>
        <td>${actionCell}</td>
      </tr>`;
    }).join("");
  } catch (_) {}
}

async function searchLdapDirectoryUI() {
  const q = (document.getElementById("ldapSearchQuery")?.value || "").trim();
  const box = document.getElementById("ldapSearchResults");
  if (!q) {
    showToast("Digite um nome ou login de rede para buscar no AD.", "warning");
    return;
  }
  box.innerHTML = `<span style="font-size:12px; color:#93c5fd;">⏳ Buscando '${esc(q)}' no Active Directory...</span>`;
  try {
    const res = await apiFetch(`/api/ldap/search?q=${encodeURIComponent(q)}`);
    const list = res.results || [];
    if (!list.length) {
      box.innerHTML = `<span style="font-size:12px; color:var(--text-muted);">Nenhum usuário encontrado no AD.</span>`;
      return;
    }
    box.innerHTML = list.map((u) => `
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; padding:6px 10px; background:rgba(30,41,59,0.6); border-radius:6px;">
        <div>
          <strong style="color:#fff;">${esc(u.full_name)}</strong>
          <code style="margin-left:6px; color:#93c5fd;">${esc(u.username)}</code>
          <span style="font-size:11px; color:var(--text-muted); margin-left:6px;">${esc(u.email || "")} • ${esc(u.department || "")}</span>
        </div>
        <div style="display:flex; gap:6px;">
          <button class="btn btn-primary btn-sm" onclick="quickAddAdUser('${esc(u.username)}','${esc(u.full_name)}','${esc(u.email)}','admin')">🛡️ Tornar Admin</button>
          <button class="btn btn-ghost btn-sm" onclick="quickAddAdUser('${esc(u.username)}','${esc(u.full_name)}','${esc(u.email)}','operador')">+ Operador</button>
        </div>
      </div>`).join("");
  } catch (err) {
    box.innerHTML = `<span style="font-size:12px; color:#fca5a5;">${esc(err.message)}</span>`;
  }
}

window.quickAddAdUser = async function (username, fullName, email, role) {
  try {
    await apiFetch("/api/users", {
      method: "POST",
      body: JSON.stringify({ username, full_name: fullName, email, role, auth_type: "ldap", password: "" }),
    });
    showToast(`Usuário '${username}' salvo com perfil ${role.toUpperCase()}!`, "success");
    loadLdapAndUsers();
  } catch (err) {
    showToast(err.message, "error");
  }
};

window.changeUserRole = async function (id, role, reload = false) {
  try {
    await apiFetch(`/api/users/${id}`, { method: "PUT", body: JSON.stringify({ role }) });
    showToast(`Perfil de acesso atualizado para ${role.toUpperCase()}!`, "success");
    if (reload) loadLdapAndUsers();
  } catch (err) { showToast(err.message, "error"); }
};

window.deleteUserAccount = async function (id, username) {
  if (!confirm(`Remover o usuário '${username}'?`)) return;
  try {
    await apiFetch(`/api/users/${id}`, { method: "DELETE" });
    showToast(`Usuário '${username}' removido.`, "info");
    loadLdapAndUsers();
  } catch (err) { showToast(err.message, "error"); }
};

window.toggleUserActive = async function (id, active) {
  try {
    await apiFetch(`/api/users/${id}`, { method: "PUT", body: JSON.stringify({ is_active: active }) });
    loadLdapAndUsers();
  } catch (err) { showToast(err.message, "error"); }
};

// --- Bind de Eventos ---
document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("loginForm").addEventListener("submit", onLoginSubmit);
  document.getElementById("btnLogout").addEventListener("click", async () => {
    try { await apiFetch("/api/auth/logout", { method: "POST" }); } catch (_) {}
    handleForceLogout();
  });

  document.querySelectorAll(".nav-tab").forEach((b) => {
    b.addEventListener("click", () => switchTab(b.dataset.tab));
  });
  document.querySelectorAll(".settings-nav-btn").forEach((b) => {
    b.addEventListener("click", () => switchSettingsSub(b.dataset.sub));
  });
  document.querySelectorAll(".preset-btn").forEach((b) => {
    b.addEventListener("click", () => applyDatePreset(b.dataset.preset));
  });

  document.getElementById("btnApplyDates").addEventListener("click", () => {
    STATE.dateFrom = document.getElementById("filterDateFrom").value;
    STATE.dateTo = document.getElementById("filterDateTo").value;
    document.querySelectorAll(".preset-btn").forEach((b) => b.classList.remove("active"));
    refreshDashboard();
  });

  document.getElementById("filterBroadcaster").addEventListener("change", loadEventsTable);
  document.getElementById("filterPrefix").addEventListener("change", loadEventsTable);
  document.getElementById("filterSearch").addEventListener("input", () => {
    clearTimeout(window._srchT);
    window._srchT = setTimeout(loadEventsTable, 250);
  });
  document.getElementById("btnClearFilters").addEventListener("click", () => {
    document.getElementById("filterBroadcaster").value = "ALL";
    document.getElementById("filterPrefix").value = "ALL";
    document.getElementById("filterSearch").value = "";
    clearColumnFiltersAndSort();
    loadEventsTable();
  });

  // Ordenação clicável e filtros por coluna no grid principal
  document.querySelectorAll("#eventsGridTable thead th.sortable").forEach((th) => {
    th.addEventListener("click", () => toggleGridSort(th.dataset.sort));
  });
  document.querySelectorAll(".col-filter-input").forEach((inp) => {
    inp.addEventListener("input", () => {
      const colKey = inp.dataset.col;
      STATE.colFilters[colKey] = inp.value;
      inp.classList.toggle("has-value", Boolean(inp.value.trim()));
      renderEventsGrid();
    });
  });
  document.getElementById("btnClearColFilters")?.addEventListener("click", clearColumnFiltersAndSort);

  // Workflow de conferência, seleção em lote, importação Excel, auditoria e monitor visual
  document.getElementById("filterOnlyPending")?.addEventListener("change", (e) => {
    STATE.onlyPending = !!e.target.checked;
    renderEventsGrid();
  });
  document.getElementById("chkSelectAll")?.addEventListener("change", (e) => {
    const checked = !!e.target.checked;
    document.querySelectorAll(".row-select-chk").forEach((chk) => {
      chk.checked = checked;
      const id = Number(chk.dataset.id);
      if (checked) STATE.selectedIds.add(id);
      else STATE.selectedIds.delete(id);
    });
    updateBulkBar();
  });
  document.getElementById("btnBulkReview")?.addEventListener("click", () => runBulkAction("mark_reviewed"));
  document.getElementById("btnBulkPending")?.addEventListener("click", () => runBulkAction("mark_pending"));
  document.getElementById("btnBulkDelete")?.addEventListener("click", () => runBulkAction("delete"));
  document.getElementById("btnBulkExport")?.addEventListener("click", exportSelectedEventsExcel);
  document.getElementById("btnBulkEdit")?.addEventListener("click", () => {
    document.getElementById("bulkNewBroadcaster").value = "";
    document.getElementById("bulkNewPrefix").value = "";
    document.getElementById("bulkNewChampionship").value = "";
    openModal("modalBulkEdit");
  });
  document.getElementById("btnConfirmBulkEdit")?.addEventListener("click", async () => {
    await runBulkAction("update_fields", {
      broadcaster: document.getElementById("bulkNewBroadcaster").value.trim() || null,
      prefix_code: document.getElementById("bulkNewPrefix").value.trim() || null,
      championship: document.getElementById("bulkNewChampionship").value.trim() || null,
    });
    closeModal("modalBulkEdit");
  });

  document.getElementById("btnOpenImportExcel")?.addEventListener("click", () => {
    document.getElementById("importExcelResult").classList.add("hidden");
    openModal("modalImportExcel");
  });
  document.getElementById("btnRunImportExcel")?.addEventListener("click", runImportHistoricalExcel);
  document.getElementById("btnCleanupNormalize")?.addEventListener("click", async () => {
    if (!confirm("Higienizar a base agora? Isso remove programas/debates que não são partidas, emissoras regionais estrangeiras e re-normaliza prefixos e campeonatos.")) return;
    try {
      const res = await apiFetch("/api/events/cleanup-normalize", { method: "POST" });
      showToast(
        `Base higienizada! ${res.updated} corrigidos • ${res.removed_editorial} debates removidos • ${res.removed_foreign} emissoras EUA removidas • ${res.removed_dups} duplicatas fundidas.`,
        "success"
      );
      refreshDashboard();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  document.getElementById("btnOpenAuditModal")?.addEventListener("click", openAuditTrailModal);
  document.getElementById("chkShowLiveScreen")?.addEventListener("change", (e) => {
    const panel = document.getElementById("liveBrowserPanel");
    if (e.target.checked) startLiveBrowserPolling();
    else { stopLiveBrowserPolling(); panel?.classList.add("hidden"); }
  });

  document.getElementById("btnOpenCollectModal").addEventListener("click", openCollectModal);
  document.getElementById("btnStartCollect").addEventListener("click", startCollectionJob);
  document.getElementById("btnOpenNewEvent").addEventListener("click", openNewEventModal);
  document.getElementById("btnSaveEvent").addEventListener("click", saveEventForm);
  document.getElementById("btnOpenExportModal").addEventListener("click", openExportModal);
  document.getElementById("btnDownloadNewExcel").addEventListener("click", downloadCanonicalExcel);
  document.getElementById("btnAppendUploadExcel").addEventListener("click", appendUploadExcel);
  document.getElementById("btnAppendMasterExcel").addEventListener("click", appendMasterExcel);

  // Site Learner
  document.getElementById("btnAnalyzeSite").addEventListener("click", () => runSiteLearner(false));
  document.getElementById("btnRefineSite").addEventListener("click", () => runSiteLearner(true));
  document.getElementById("btnSaveLearnedSite").addEventListener("click", saveLearnedSite);
  document.getElementById("btnResetLearner").addEventListener("click", resetLearnerForm);
  document.getElementById("btnToggleRecipeEditor").addEventListener("click", () => {
    document.getElementById("learnerRecipeEditorWrap").classList.toggle("hidden");
  });
  document.getElementById("btnRefreshSources").addEventListener("click", loadSources);
  document.getElementById("btnAddYtChannel").addEventListener("click", addYtChannel);

  // Logs
  document.getElementById("logSeverity").addEventListener("change", loadLogs);
  document.getElementById("logModule").addEventListener("change", loadLogs);
  document.getElementById("logSearch").addEventListener("input", () => {
    clearTimeout(window._logSrchT);
    window._logSrchT = setTimeout(loadLogs, 250);
  });
  document.getElementById("btnRefreshLogs").addEventListener("click", () => { loadLogs(); loadJobsHistory(); });
  document.getElementById("btnDownloadLogs").addEventListener("click", () => {
    window.location.href = `/api/logs/download?token=${encodeURIComponent(STATE.token)}`;
  });
  document.getElementById("btnClearLogs").addEventListener("click", async () => {
    if (!confirm("Limpar o arquivo de log atual?")) return;
    await apiFetch("/api/logs/clear", { method: "POST" });
    loadLogs();
  });

  // Configurações: Motor & Agendamento
  document.getElementById("btnSaveScraping").addEventListener("click", () => {
    saveSettingsBlock({
      headless_mode: document.getElementById("cfgHeadless").checked,
      block_heavy_assets: document.getElementById("cfgBlockAssets").checked,
      schedule_enabled: document.getElementById("cfgScheduleEnabled").checked,
      schedule_time: document.getElementById("cfgScheduleTime").value || "09:00",
      discovery_enabled: document.getElementById("cfgDiscoveryEnabled")?.checked ?? true,
      discovery_time: document.getElementById("cfgDiscoveryTime")?.value || "10:00",
      default_window_days: parseInt(document.getElementById("cfgWindowDays").value || "1", 10),
      request_timeout_sec: parseInt(document.getElementById("cfgTimeout").value || "30", 10),
      max_retries: parseInt(document.getElementById("cfgRetries").value || "2", 10),
      user_agent: document.getElementById("cfgUserAgent").value.trim(),
    }, "Configurações do motor e agendamento salvas!");
  });

  // Radar de Descoberta de Novas Fontes
  document.getElementById("btnRunDiscovery")?.addEventListener("click", runDiscoveryNow);
  document.querySelectorAll(".disc-filter-btn").forEach((b) => {
    b.addEventListener("click", () => {
      STATE.discoveryFilter = b.dataset.dstatus;
      document.querySelectorAll(".disc-filter-btn").forEach((x) => x.classList.toggle("active", x === b));
      loadDiscoveredSources();
    });
  });

  // Configurações: Excel Mestre
  document.getElementById("btnTestExcelPath").addEventListener("click", async () => {
    const box = document.getElementById("excelTestResult");
    box.classList.remove("hidden");
    try {
      const res = await apiFetch("/api/export/validate-path", {
        method: "POST",
        body: JSON.stringify({ file_path: document.getElementById("cfgExcelPath").value.trim() }),
      });
      box.style.color = res.success ? "#34d399" : "#fca5a5";
      box.textContent = res.success ? `✅ ${res.message}` : `❌ ${res.error}`;
    } catch (err) {
      box.style.color = "#fca5a5";
      box.textContent = `❌ ${err.message}`;
    }
  });

  document.getElementById("btnSaveExcelCfg").addEventListener("click", () => {
    saveSettingsBlock({
      excel_master_path: document.getElementById("cfgExcelPath").value.trim(),
      excel_auto_append: document.getElementById("cfgExcelAutoAppend").checked,
      excel_auto_backup: document.getElementById("cfgExcelAutoBackup").checked,
    }, "Configuração da planilha mestre Excel salva!");
  });

  // Configurações: APIs
  document.getElementById("btnSaveApis").addEventListener("click", () => {
    saveSettingsBlock({
      youtube_api_key: document.getElementById("cfgYoutubeKey").value.trim(),
      gemini_api_key: document.getElementById("cfgGeminiKey").value.trim(),
      github_token: (document.getElementById("cfgGithubToken")?.value || "").trim(),
      gemini_enabled: document.getElementById("cfgGeminiEnabled").checked,
      gemini_model: document.getElementById("cfgGeminiModel").value,
    }, "Chaves de API salvas com segurança!");
  });

  // Auto-Update modal
  document.getElementById("btnVersionUpdate").addEventListener("click", () => {
    openModal("modalUpdate");
    checkSystemUpdates(false);
  });
  document.getElementById("btnRecheckUpdate").addEventListener("click", () => checkSystemUpdates(false));
  document.getElementById("btnApplyUpdate").addEventListener("click", applySystemUpdate);

  document.getElementById("btnTestYoutube").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/settings/test-youtube", {
        method: "POST",
        body: JSON.stringify({ api_key: document.getElementById("cfgYoutubeKey").value.trim() }),
      });
      showToast(res.success ? res.message : res.error, res.success ? "success" : "error");
    } catch (err) { showToast(err.message, "error"); }
  });

  document.getElementById("btnTestGemini").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/settings/test-gemini", {
        method: "POST",
        body: JSON.stringify({
          api_key: document.getElementById("cfgGeminiKey").value.trim(),
          model: document.getElementById("cfgGeminiModel").value,
        }),
      });
      showToast(res.success ? res.message : res.error, res.success ? "success" : "error");
    } catch (err) { showToast(err.message, "error"); }
  });

  // Dicionários
  document.getElementById("btnAddPrefix").addEventListener("click", async () => {
    try {
      await apiFetch("/api/prefixes", {
        method: "POST",
        body: JSON.stringify({
          code: document.getElementById("prefCode").value.trim(),
          modality: document.getElementById("prefModality").value.trim(),
          color: document.getElementById("prefColor").value,
          keywords: document.getElementById("prefKeywords").value.trim(),
          is_individual: document.getElementById("prefIndividual").checked,
        }),
      });
      document.getElementById("prefCode").value = "";
      document.getElementById("prefModality").value = "";
      document.getElementById("prefKeywords").value = "";
      showToast("Prefixo canônico salvo!", "success");
      loadPrefixes();
      loadDictionaryTables();
    } catch (err) { showToast(err.message, "error"); }
  });

  document.getElementById("btnAddAlias").addEventListener("click", async () => {
    try {
      await apiFetch("/api/aliases", {
        method: "POST",
        body: JSON.stringify({
          alias: document.getElementById("aliasRaw").value.trim(),
          canonical: document.getElementById("aliasCanonical").value.trim(),
        }),
      });
      document.getElementById("aliasRaw").value = "";
      document.getElementById("aliasCanonical").value = "";
      showToast("Alias de emissora salvo!", "success");
      loadDictionaryTables();
    } catch (err) { showToast(err.message, "error"); }
  });

  // LDAP & Usuários
  document.getElementById("btnSearchLdap")?.addEventListener("click", searchLdapDirectoryUI);
  document.getElementById("ldapSearchQuery")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); searchLdapDirectoryUI(); }
  });

  document.getElementById("btnSaveLdap").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/ldap/config", {
        method: "PUT",
        body: JSON.stringify({
          is_active: document.getElementById("ldapActive").checked,
          name: document.getElementById("ldapName").value.trim(),
          server: document.getElementById("ldapServer").value.trim(),
          port: parseInt(document.getElementById("ldapPort").value || "389", 10),
          timeout_sec: parseInt(document.getElementById("ldapTimeout").value || "5", 10),
          bind_user: document.getElementById("ldapBindUser").value.trim(),
          bind_password: document.getElementById("ldapBindPass").value,
          base_dn: document.getElementById("ldapBaseDn").value.trim(),
          default_role: document.getElementById("ldapDefaultRole").value,
          admin_users: (document.getElementById("ldapAdminUsers")?.value || "").trim(),
        }),
      });
      const prom = res.promoted_admins ? ` (${res.promoted_admins} usuário(s) promovido(s) a Admin)` : "";
      showToast(`Configuração Active Directory salva!${prom}`, "success");
      loadLdapAndUsers();
    } catch (err) { showToast(err.message, "error"); }
  });

  document.getElementById("btnTestLdap").addEventListener("click", async () => {
    showToast("Testando conectividade LDAP...", "info");
    try {
      const res = await apiFetch("/api/ldap/test", {
        method: "POST",
        body: JSON.stringify({
          name: document.getElementById("ldapName").value.trim(),
          server: document.getElementById("ldapServer").value.trim(),
          port: parseInt(document.getElementById("ldapPort").value || "389", 10),
          timeout_sec: parseInt(document.getElementById("ldapTimeout").value || "5", 10),
          bind_user: document.getElementById("ldapBindUser").value.trim(),
          bind_password: document.getElementById("ldapBindPass").value,
        }),
      });
      showToast(res.success ? res.message : res.error, res.success ? "success" : "error");
    } catch (err) { showToast(err.message, "error"); }
  });

  document.getElementById("btnCreateUser").addEventListener("click", async () => {
    try {
      await apiFetch("/api/users", {
        method: "POST",
        body: JSON.stringify({
          username: document.getElementById("newUserUsername").value.trim(),
          full_name: document.getElementById("newUserFullName").value.trim(),
          email: document.getElementById("newUserEmail").value.trim(),
          auth_type: document.getElementById("newUserAuthType").value,
          role: document.getElementById("newUserRole").value,
          password: document.getElementById("newUserPass").value,
        }),
      });
      document.getElementById("newUserUsername").value = "";
      document.getElementById("newUserFullName").value = "";
      document.getElementById("newUserEmail").value = "";
      document.getElementById("newUserPass").value = "";
      showToast("Usuário adicionado com sucesso!", "success");
      loadLdapAndUsers();
    } catch (err) { showToast(err.message, "error"); }
  });

  checkSessionAndBoot();
});
