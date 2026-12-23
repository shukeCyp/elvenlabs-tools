(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const FALLBACK_VOICES = [
    ["21m00Tcm4TlvDq8ikWAM", "Rachel", "female · american · calm"],
    ["pNInz6obpgDQGcFmaJgB", "Adam", "male · american · deep"],
    ["ErXwobaYiN019PkySvjV", "Antoni", "male · american · well-rounded"],
    ["EXAVITQu4vr4xnSDxMaL", "Bella", "female · american · soft"],
    ["AZnzlk1XvdvUeBnXmlld", "Domi", "female · american · strong"],
    ["MF3mGyEYCl7XYWbV9V6O", "Elli", "female · american · emotional"],
    ["TxGEqnHWrfWFTfGW9XjX", "Josh", "male · american · young"],
    ["yoZ06aMxZJJ28mfd3POQ", "Sam", "male · american · raspy"],
  ].map(([voice_id, name, labels]) => ({ voice_id, name, labels }));

  const STATUS_LABELS = {
    ok: "可用",
    needs_login: "未登录",
    logging_in: "登录中",
    needs_human: "待验证",
    exhausted: "额度耗尽",
    cooldown: "冷却中",
    error: "异常",
  };

  const VIEW_META = {
    overview: { title: "主页概览", subtitle: "账号池、额度容量与局域网服务实时总览" },
    accounts: { title: "账号池", subtitle: "管理 Google 登录态、Token 自动刷新与字符额度" },
    tts: { title: "TTS 生成", subtitle: "纯 HTTP Bearer 接口合成，无需启动浏览器" },
    api: { title: "API 与文档", subtitle: "局域网接入地址、完整文档、上游抓包与实时日志" },
    settings: { title: "设置", subtitle: "局域网安全鉴权、浏览器自动化与号池调度参数" },
  };

  const ENDPOINT_ORDER = ["generation", "classic_tts", "refresh", "subscription", "voices"];

  const state = {
    data: null,
    voices: [],
    voiceFilter: "",
    selectedVoiceId: "pNInz6obpgDQGcFmaJgB",
    models: ["eleven_v3", "eleven_v4_exp_baseref_pi", "eleven_multilingual_v2", "eleven_turbo_v2_5", "eleven_flash_v2_5"],
    modelCatalog: [],
    outputFormats: [
      { id: "mp3_44100_128", label: "MP3 · 44.1kHz · 128kbps（推荐）", ext: "mp3" },
      { id: "mp3_44100_64", label: "MP3 · 44.1kHz · 64kbps（省流量）", ext: "mp3" },
      { id: "mp3_22050_32", label: "MP3 · 22.05kHz · 32kbps（极小）", ext: "mp3" },
      { id: "pcm_16000", label: "PCM · 16kHz（原始波形）", ext: "pcm" },
      { id: "ulaw_8000", label: "u-law · 8kHz（电话语音）", ext: "ulaw" },
    ],
    languages: [
      { code: "", label: "自动检测" },
      { code: "zh", label: "中文 (zh)" },
      { code: "en", label: "英语 (en)" },
      { code: "ja", label: "日语 (ja)" },
      { code: "ko", label: "韩语 (ko)" },
      { code: "es", label: "西班牙语 (es)" },
      { code: "fr", label: "法语 (fr)" },
      { code: "de", label: "德语 (de)" },
    ],
    activeView: "overview",
    activeApiSubtab: "docs",
    docCodeLang: "curl",
    accountFilter: "all",
    accountQuery: "",
    logLevel: "all",
    logsClearedSeq: 0,
    fetching: false,
    offline: false,
    configDirty: false,
    settingsInitialized: false,
    lastAccountsKey: "",
    lastEndpointsJson: "",
    lastHistoryJson: "",
    lastNetworkJson: "",
    lastEventsKey: "",
    currentAudioObjectUrl: "",
    generating: false,
  };

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatNumber(value) {
    const n = Number(value || 0);
    return Number.isFinite(n) ? n.toLocaleString("zh-CN") : "0";
  }

  function formatTime(ts) {
    if (!ts) return "—";
    const date = new Date(Number(ts) * 1000);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }

  function relativeTime(ts) {
    if (!ts) return "未同步";
    const diff = Date.now() / 1000 - Number(ts);
    if (diff < 15) return "刚刚";
    if (diff < 60) return `${Math.floor(diff)} 秒前`;
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    return formatTime(ts);
  }

  function accountLabel(accountId) {
    if (!accountId || !state.data) return "";
    const account = (state.data.accounts || []).find((item) => item.id === accountId);
    return account ? account.label : accountId.slice(0, 6);
  }

  function labelSummary(voice) {
    const labels = voice.labels || {};
    if (typeof labels === "string") return labels;
    return ["gender", "accent", "description"].map((k) => labels[k]).filter(Boolean).join(" · ");
  }

  let toastTimer = null;
  function toast(message, type = "ok") {
    const el = $("#toast");
    el.textContent = message;
    el.classList.toggle("error", type === "error");
    el.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 3800);
  }

  async function copyText(value) {
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      return;
    } catch (_) {
      const textarea = document.createElement("textarea");
      textarea.value = value;
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      try { document.execCommand("copy"); } catch (_) {}
      document.body.removeChild(textarea);
    }
  }

  async function readError(response) {
    try {
      const data = await response.json();
      return { error: data.error || `HTTP ${response.status}`, detail: data.detail || "", code: data.code || "" };
    } catch (_) {
      return { error: `HTTP ${response.status}`, detail: "", code: "" };
    }
  }

  async function apiJson(path, options = {}) {
    const response = await fetch(path, {
      cache: "no-store",
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    });
    if (!response.ok) {
      const info = await readError(response);
      const error = new Error(info.error);
      error.info = info;
      throw error;
    }
    return response.json();
  }

  function primaryApiBase() {
    const net = state.data && state.data.network;
    if (net && net.lan_urls && net.lan_urls.length) return net.lan_urls[0];
    if (net && net.primary_url) return net.primary_url;
    return location.origin;
  }

  function configuredApiKey() {
    return state.data && state.data.config && state.data.config.api_key
      ? String(state.data.config.api_key).trim()
      : "";
  }

  // ------------------------------------------------------------------ navigation
  function setView(viewName, { subtab = null } = {}) {
    if (!VIEW_META[viewName]) return;
    state.activeView = viewName;
    $$(".nav-item").forEach((btn) => btn.classList.toggle("active", btn.dataset.view === viewName));
    $$(".view").forEach((sec) => sec.classList.toggle("active", sec.id === `view-${viewName}`));

    const meta = VIEW_META[viewName];
    $("#viewTitle").textContent = meta.title;
    $("#viewSubtitle").textContent = meta.subtitle;

    if (viewName === "api" && subtab) {
      setApiSubtab(subtab);
    }
    if (viewName === "settings") {
      state.settingsInitialized = false;
      renderConfig(state.data || {});
    }
    if (viewName === "api" && state.activeApiSubtab === "logs") {
      const lv = $("#logView");
      if (lv) lv.scrollTop = lv.scrollHeight;
    }
    closeMobileDrawer();
  }

  function setApiSubtab(name) {
    state.activeApiSubtab = name;
    $$("#apiSubTabs .seg-btn").forEach((btn) => btn.classList.toggle("active", btn.dataset.subtab === name));
    $$(".subpanel").forEach((panel) => panel.classList.toggle("active", panel.id === `subtab-${name}`));
    if (name === "logs") {
      const lv = $("#logView");
      if (lv) lv.scrollTop = lv.scrollHeight;
    }
  }

  function closeMobileDrawer() {
    $("#appShell").classList.remove("drawer-open");
    $("#drawerBackdrop").classList.add("hidden");
  }

  function openMobileDrawer() {
    $("#appShell").classList.add("drawer-open");
    $("#drawerBackdrop").classList.remove("hidden");
  }

  // ------------------------------------------------------------------ polling
  function setServerOnline(online) {
    const pill = $("#serverPill");
    const label = $("#serverStatus");
    if (pill) pill.classList.toggle("offline", !online);
    if (label) label.textContent = online ? "服务已连接" : "连接中断";
    if (!online && !state.offline) {
      toast("无法连接本地服务，正在自动重试…", "error");
    }
    state.offline = !online;
  }

  async function fetchState() {
    if (state.fetching) return;
    state.fetching = true;
    try {
      const response = await fetch("/api/state", { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      state.data = await response.json();
      setServerOnline(true);
      renderAll();
    } catch (_) {
      setServerOnline(false);
    } finally {
      state.fetching = false;
    }
  }

  async function pollLoop() {
    await new Promise((resolve) => setTimeout(resolve, 1400));
    await fetchState();
    pollLoop();
  }

  // ------------------------------------------------------------------ render
  function renderAll() {
    const data = state.data;
    if (!data) return;
    renderChrome(data);
    renderStats(data);
    renderAttention(data);
    renderAccounts(data);
    renderSelectors(data);
    renderNetworkAndDocs(data);
    renderEndpoints(data);
    renderHistory(data);
    renderLogs(data);
    renderConfig(data);
  }

  function renderChrome(data) {
    const auto = Boolean(data.config && data.config.auto_relogin);
    const badge = $("#autoBadge");
    badge.textContent = `自动补登：${auto ? "开" : "关"}`;
    badge.classList.toggle("on", auto);

    const accounts = data.accounts || [];
    const available = accounts.filter((a) => a.status === "ok" && a.has_refresh_token).length;
    const needsHuman = accounts.filter((a) => a.status === "needs_human").length;
    const navBadge = $("#navAccountsBadge");
    if (navBadge) {
      navBadge.textContent = needsHuman ? `${available}/${accounts.length} · 待验` : `${available}/${accounts.length}`;
      navBadge.classList.toggle("warn", needsHuman > 0);
    }
  }

  function renderStats(data) {
    const stats = data.stats || {};
    $("#statAvailable").textContent = String(stats.available || 0);
    $("#statTotal").textContent = `/ ${stats.total || 0}`;
    $("#statAvailableFoot").textContent = stats.available ? "纯 HTTP Token 就绪" : "请先登录账号";

    const limit = Number(stats.total_limit || 0);
    const used = Number(stats.total_used || 0);
    const remaining = Math.max(0, limit - used);
    $("#statRemaining").textContent = limit > 0 ? formatNumber(remaining) : "—";
    $("#statUsed").textContent = limit > 0
      ? `已用 ${formatNumber(used)} / ${formatNumber(limit)}`
      : `已用 ${formatNumber(used)}`;
    const pct = limit > 0 ? Math.min(100, Math.round((remaining / limit) * 100)) : 0;
    const bar = $("#statQuotaBar");
    if (bar) bar.style.width = `${pct}%`;

    const needs = (stats.needs_login || 0) + (stats.needs_human || 0);
    $("#statNeeds").textContent = String(needs);
    $("#statNeedsFoot").textContent = `未登录 ${stats.needs_login || 0} · 待验证 ${stats.needs_human || 0}`;

    $("#statHistory").textContent = String((data.history || []).length);
    $("#statTasks").textContent = `活动任务 ${data.active_tasks || 0}`;
  }

  function renderAttention(data) {
    const tasks = data.tasks || [];
    const human = tasks.find((t) => t.status === "needs_human");
    const capture = tasks.find((t) => t.type === "capture" && (t.status === "running" || t.status === "queued"));
    const box = $("#attention");
    if (human) {
      box.classList.remove("hidden");
      $("#attentionText").innerHTML =
        `<b>${esc(accountLabel(human.account_id))}</b> 等待人工验证：Chrome 窗口已打开，请在 Google 页面完成验证，程序会自动继续。`;
    } else if (capture) {
      box.classList.remove("hidden");
      const suffix = capture.status === "queued" ? "排队中" : "抓包监听中：请在弹出的 Chrome 里点击一次 <b>Generate</b>";
      $("#attentionText").innerHTML = `<b>${esc(accountLabel(capture.account_id))}</b> ${suffix}。`;
    } else {
      box.classList.add("hidden");
    }
  }

  function filterAccounts(accounts) {
    const q = state.accountQuery.trim().toLowerCase();
    return accounts.filter((a) => {
      if (state.accountFilter === "ok" && !(a.status === "ok" && a.has_refresh_token)) return false;
      if (state.accountFilter === "needs" && !["needs_login", "needs_human", "logging_in", "error"].includes(a.status)) return false;
      if (state.accountFilter === "exhausted" && !["exhausted", "cooldown"].includes(a.status)) return false;
      if (q) {
        const hay = `${a.label || ""} ${a.email || ""} ${a.tier || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function accountRowHtml(account) {
    const status = account.status || "needs_login";
    const active = Boolean(account.active_task);
    const loginText = active && account.active_task.type === "login"
      ? "登录中"
      : (account.has_refresh_token ? "重登" : "登录");
    const sniffText = active && account.active_task.type === "capture" ? "抓包中" : "抓包";
    const usedPercent = Math.max(0, Math.min(100, Number(account.used_percent || 0)));
    const limitText = account.character_limit ? formatNumber(account.character_limit) : "—";
    const tokenLine = account.has_refresh_token ? `Token 至 ${formatTime(account.token_expires_at)}` : "无 Token";
    const creditLine = account.last_credit_at ? `额度 ${relativeTime(account.last_credit_at)}` : "额度未同步";
    const extraError = account.last_error
      ? `<div class="acc-extra-note" title="${esc(account.last_error)}">${esc(account.last_error)}</div>`
      : "";
    const extraTask = active
      ? `<div class="acc-task-note"><span class="spinner"></span><span>${esc(account.active_task.message || "处理中")}</span></div>`
      : "";

    return `
      <div class="account-row" data-id="${esc(account.id)}">
        <div class="acc-identity">
          <div class="acc-title-line">
            <span class="status-dot" data-status="${esc(status)}"></span>
            <span>${esc(account.label)}</span>
          </div>
          <div class="acc-email" title="${esc(account.email)}">${esc(account.email)}</div>
          ${extraError}
          ${extraTask}
        </div>
        <div>
          <span class="status-pill" data-status="${esc(status)}">
            <span class="status-dot" data-status="${esc(status)}"></span>
            <span>${esc(STATUS_LABELS[status] || status)}</span>
          </span>
        </div>
        <div class="quota-cell">
          <div class="quota-numbers">
            <span>${formatNumber(account.character_count)} / ${limitText}</span>
            <span class="quota-tier">${esc(account.tier || "—")}</span>
          </div>
          <div class="quota-track ${usedPercent >= 80 ? "high" : ""}">
            <span style="width:${usedPercent}%"></span>
          </div>
        </div>
        <div class="meta-cell">
          <span>${esc(tokenLine)}</span>
          <span>${esc(creditLine)}</span>
        </div>
        <div class="row-btn-group">
          <button class="btn tiny primary" type="button" data-action="login" ${active || !account.has_password ? "disabled" : ""}>${loginText}</button>
          <button class="btn tiny" type="button" data-action="refresh">刷新</button>
          <button class="btn tiny ghost" type="button" data-action="sniff" ${active ? "disabled" : ""}>${sniffText}</button>
          <button class="btn tiny danger" type="button" data-action="delete" ${active ? "disabled" : ""}>删除</button>
        </div>
      </div>
    `;
  }

  function renderAccounts(data) {
    const accounts = data.accounts || [];
    const key = JSON.stringify({ accounts, f: state.accountFilter, q: state.accountQuery });
    if (key === state.lastAccountsKey) return;
    state.lastAccountsKey = key;

    // Filter counts
    $("#cntAll").textContent = String(accounts.length);
    $("#cntOk").textContent = String(accounts.filter((a) => a.status === "ok" && a.has_refresh_token).length);
    $("#cntNeeds").textContent = String(accounts.filter((a) => ["needs_login", "needs_human", "logging_in", "error"].includes(a.status)).length);
    $("#cntExh").textContent = String(accounts.filter((a) => ["exhausted", "cooldown"].includes(a.status)).length);

    // Full table in Accounts view
    const filtered = filterAccounts(accounts);
    const list = $("#accountList");
    if (!accounts.length) {
      list.innerHTML = `<div class="empty-state">号池为空，点击右上角「＋ 导入账号」粘贴 <code>邮箱----密码</code></div>`;
    } else if (!filtered.length) {
      list.innerHTML = `<div class="empty-state">当前筛选条件下没有匹配的账号</div>`;
    } else {
      list.innerHTML = filtered.map(accountRowHtml).join("");
    }

    // Overview compact health list
    const overviewList = $("#overviewAccountList");
    $("#overviewAccountSub").textContent = `共 ${accounts.length} 个账号 · ${accounts.filter((a) => a.status === "ok" && a.has_refresh_token).length} 个可用`;
    if (!accounts.length) {
      overviewList.innerHTML = `<div class="empty-state">尚未导入账号</div>`;
    } else {
      overviewList.innerHTML = accounts.slice(0, 8).map((a) => {
        const status = a.status || "needs_login";
        const rem = a.character_limit ? `余 ${formatNumber(Math.max(0, a.character_limit - a.character_count))}` : "—";
        return `
          <div class="compact-row" data-id="${esc(a.id)}">
            <div class="compact-row-main">
              <span class="status-dot" data-status="${esc(status)}"></span>
              <div style="min-width:0">
                <div class="compact-row-title">${esc(a.label)} <span class="mono-muted">${esc(a.tier || "")}</span></div>
                <div class="compact-row-sub">${esc(a.email)}</div>
              </div>
            </div>
            <span class="mono-muted">${esc(rem)}</span>
            <span class="status-pill" data-status="${esc(status)}">${esc(STATUS_LABELS[status] || status)}</span>
          </div>
        `;
      }).join("");
    }
  }

  function renderSelectors(data) {
    const accounts = data.accounts || [];

    const ttsAccount = $("#ttsAccount");
    const currentTts = ttsAccount.value;
    ttsAccount.innerHTML = `<option value="">自动轮换（推荐）</option>` + accounts.map((a) => {
      const suffix = a.has_refresh_token && a.status !== "exhausted" ? "" : `（${STATUS_LABELS[a.status] || a.status}）`;
      return `<option value="${esc(a.id)}" ${!a.has_refresh_token ? "disabled" : ""}>${esc(a.label)} · ${esc(a.email)}${suffix}</option>`;
    }).join("");
    if (currentTts && accounts.some((a) => a.id === currentTts)) ttsAccount.value = currentTts;

    const sniffAccount = $("#sniffAccount");
    const currentSniff = sniffAccount.value;
    sniffAccount.innerHTML = accounts.length
      ? accounts.map((a) => `<option value="${esc(a.id)}">${esc(a.label)} · ${esc(a.email)}</option>`).join("")
      : `<option value="">（无账号）</option>`;
    if (currentSniff && accounts.some((a) => a.id === currentSniff)) {
      sniffAccount.value = currentSniff;
    } else if (accounts.length) {
      sniffAccount.value = (accounts.find((a) => a.has_refresh_token) || accounts[0]).id;
    }

    const catalog = data.model_catalog && data.model_catalog.length ? data.model_catalog : state.modelCatalog;
    state.modelCatalog = catalog;
    const modelSelect = $("#modelSelect");
    if (!modelSelect.options.length) {
      const items = catalog.length ? catalog : state.models.map((id) => ({ id, name: id }));
      modelSelect.innerHTML = items.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("");
      modelSelect.value = "eleven_v3";
    }

    const formats = data.output_formats && data.output_formats.length ? data.output_formats : state.outputFormats;
    state.outputFormats = formats;
    const fmtSelect = $("#outputFormat");
    if (!fmtSelect.options.length) {
      fmtSelect.innerHTML = formats.map((f) => `<option value="${esc(f.id)}">${esc(f.label)}</option>`).join("");
      fmtSelect.value = "mp3_44100_128";
    }

    const langs = data.languages && data.languages.length ? data.languages : state.languages;
    state.languages = langs;
    const langSelect = $("#languageCode");
    if (!langSelect.options.length) {
      langSelect.innerHTML = langs.map((l) => `<option value="${esc(l.code)}">${esc(l.label)}</option>`).join("");
      langSelect.value = "";
    }

    syncModeUI();
  }

  function renderNetworkAndDocs(data) {
    const net = data.network || {};
    const apiKey = configuredApiKey();
    const key = JSON.stringify({ net, apiKey, lang: state.docCodeLang });
    if (key === state.lastNetworkJson) return;
    state.lastNetworkJson = key;

    const primary = primaryApiBase();
    const cleanHost = primary.replace(/^https?:\/\//, "");
    $("#sidebarLanUrl").textContent = cleanHost;
    $("#sidebarNetSub").textContent = net.lan_enabled ? `LAN · :${net.port || 8787}` : `Local · :${net.port || 8787}`;

    const authBadge = $("#apiAuthBadge");
    if (authBadge) {
      authBadge.textContent = net.auth_enabled ? "已开启 API Key 鉴权" : "局域网免鉴权";
      authBadge.classList.toggle("warn", Boolean(net.auth_enabled));
      authBadge.classList.toggle("on", !net.auth_enabled);
    }

    const lanDesc = $("#lanShareDesc");
    if (lanDesc) {
      if (!net.lan_enabled) {
        lanDesc.textContent = "当前仅监听 127.0.0.1，去掉 --local-only 启动即可开放局域网。";
      } else if (net.auth_enabled) {
        lanDesc.textContent = "已开放局域网共享并开启 API Key 校验（非本机需传 X-API-Key）。";
      } else {
        lanDesc.textContent = "已开放局域网免鉴权共享，同局域网设备可直接调用或访问 /docs。";
      }
    }

    const items = [
      { label: "内网 Base URL", url: primary },
      { label: "TTS 主接口 (POST)", url: `${primary}/api/tts` },
      { label: "交互式在线文档", url: `${primary}/docs` },
      { label: "OpenAPI 3.0 规范", url: `${primary}/openapi.json` },
    ];

    const kvHtml = (list) => list.map((item) => `
      <div class="kv-item">
        <div class="kv-item-left">
          <span>${esc(item.label)}</span>
          <code title="${esc(item.url)}">${esc(item.url)}</code>
        </div>
        <button class="btn tiny ghost" type="button" data-copy="${esc(item.url)}">复制</button>
      </div>
    `).join("");

    $("#lanUrlList").innerHTML = kvHtml(items);
    $("#overviewLanBox").innerHTML = kvHtml(items.slice(0, 3));
    $("#overviewLanDesc").textContent = net.auth_enabled ? "已开启内网 API Key 保护" : "局域网免鉴权直连 · 支持 OpenAI/ElevenLabs 兼容";

    renderDocCodeSample();
  }

  function renderDocCodeSample() {
    const base = primaryApiBase();
    const apiKey = configuredApiKey();
    const hCurl = apiKey ? ` \\\n  -H 'X-API-Key: ${apiKey}'` : "";
    const hPy = apiKey ? `,\n    "X-API-Key": "${apiKey}"` : "";
    const samples = {
      curl: `curl -X POST '${base}/api/tts'${hCurl} \\
  -H 'Content-Type: application/json' \\
  -d '{
    "text": "你好，这是通过局域网 ElevenLabs 号池生成的语音。",
    "voice_id": "Adam",
    "model_id": "eleven_v3",
    "output_format": "mp3_44100_128",
    "language_code": "zh",
    "stability": 0.5
  }' \\
  --output output.mp3`,
      python: `import requests

url = "${base}/api/tts"
headers = {
    "Content-Type": "application/json"${hPy}
}
payload = {
    "text": "Hello from another computer on the LAN!",
    "voice_id": "Adam",  # 支持传音色名或 voice_id
    "model_id": "eleven_v3",
    "output_format": "mp3_44100_128",
    "stability": 0.5,
    "similarity_boost": 0.75,
}
resp = requests.post(url, headers=headers, json=payload, timeout=180)
resp.raise_for_status()
with open("output.mp3", "wb") as f:
    f.write(resp.content)
print("账号:", resp.headers.get("X-Account-Id"), "通道:", resp.headers.get("X-Endpoint-Kind"))`,
      js: `const resp = await fetch("${base}/api/tts", {
  method: "POST",
  headers: {
    "Content-Type": "application/json"${hPy}
  },
  body: JSON.stringify({
    text: "Hello from Node or browser on LAN!",
    voice_id: "pNInz6obpgDQGcFmaJgB",
    model_id: "eleven_v3",
    output_format: "mp3_44100_128",
    response_format: "json"
  })
});
const data = await resp.json();
console.log("下载链接:", data.download_url, "消耗字符:", data.characters);`,
      openai: `from openai import OpenAI

client = OpenAI(
    base_url="${base}/v1",
    api_key="${apiKey || "not-needed"}",
)
with client.audio.speech.with_streaming_response.create(
    model="eleven_v3",
    voice="Adam",
    input="Using OpenAI SDK directly against our LAN pool.",
    speed=1.0,
) as response:
    response.stream_to_file("openai_tts.mp3")`,
      dialogue: `curl -X POST '${base}/api/v1/dialogue'${hCurl} \\
  -H 'Content-Type: application/json' \\
  -d '{
    "model_id": "eleven_v3",
    "stability": 0.5,
    "output_format": "mp3_44100_128",
    "inputs": [
      {"voice_id": "Adam", "text": "Hey Rachel, is our LAN TTS API ready?"},
      {"voice_id": "Rachel", "text": "Yes! Pure token HTTP streaming works cleanly."}
    ]
  }' \\
  --output dialogue.mp3`,
    };
    $("#docCodeSample").textContent = samples[state.docCodeLang] || samples.curl;
  }

  function renderEndpoints(data) {
    const endpoints = data.endpoints || {};
    const serialized = JSON.stringify(endpoints);
    if (serialized === state.lastEndpointsJson) return;
    state.lastEndpointsJson = serialized;

    const html = ENDPOINT_ORDER.filter((k) => endpoints[k]).map((key) => {
      const e = endpoints[key];
      const captured = e.source === "captured";
      const bodyStr = e.body ? JSON.stringify(e.body, null, 2) : (e.form ? JSON.stringify(e.form, null, 2) : "");
      return `
        <article class="endpoint-card">
          <div class="endpoint-head">
            <div class="endpoint-title">
              <span>${esc(e.label || key)}</span>
              <span class="source-badge ${captured ? "captured" : ""}">${captured ? "已抓包" : "内置"}</span>
            </div>
            <span class="m-badge ${(e.method || "POST").toLowerCase()}">${esc(e.method || "POST")}</span>
          </div>
          <div class="endpoint-url">
            <code>${esc(e.url || "")}</code>
            <button class="btn tiny ghost" type="button" data-copy="${esc(e.url || "")}">复制</button>
          </div>
          ${bodyStr ? `<pre class="code-block">${esc(bodyStr)}</pre>` : ""}
          <dl class="endpoint-meta">
            ${e.auth ? `<dt>认证</dt><dd><code>${esc(e.auth)}</code></dd>` : ""}
            ${e.captured_at ? `<dt>抓包时间</dt><dd>${esc(formatTime(e.captured_at))}</dd>` : ""}
            ${e.response_status ? `<dt>状态码</dt><dd>${esc(e.response_status)}</dd>` : ""}
            <dt>说明</dt><dd>${esc(e.note || "")}</dd>
          </dl>
        </article>
      `;
    }).join("");
    $("#endpointCards").innerHTML = html;
  }

  function renderHistory(data) {
    const history = (data.history || []).slice().reverse().slice(0, 10);
    const serialized = JSON.stringify(history);
    if (serialized === state.lastHistoryJson) return;
    state.lastHistoryJson = serialized;

    $("#historyCount").textContent = history.length ? `最近 ${history.length} 条记录` : "暂无生成记录";
    const list = $("#historyList");
    const ovList = $("#overviewHistoryList");
    if (!history.length) {
      list.innerHTML = `<div class="empty-state">还没有生成记录</div>`;
      ovList.innerHTML = `<div class="empty-state">还没有生成记录</div>`;
      return;
    }

    list.innerHTML = history.map((entry) => `
      <div class="history-item">
        <div class="history-main">
          <div class="history-text">${esc(entry.text_preview || "")}</div>
          <div class="history-meta">
            ${esc(entry.account_label || accountLabel(entry.account_id))} ·
            ${esc(entry.model_id || "")} ·
            ${esc(entry.output_format || "mp3")} ·
            ${formatNumber(entry.characters || 0)} 字符 ·
            ${esc(formatTime(entry.created_at))}
          </div>
        </div>
        <button class="btn tiny" type="button" data-history-play="${esc(entry.audio_url || "")}">播放</button>
        <a class="btn tiny ghost" href="${esc(entry.audio_url || "#")}" download>下载</a>
      </div>
    `).join("");

    ovList.innerHTML = history.slice(0, 4).map((entry) => `
      <div class="compact-row">
        <div class="compact-row-main">
          <div style="min-width:0">
            <div class="compact-row-title">${esc(entry.text_preview || "")}</div>
            <div class="compact-row-sub">${esc(entry.account_label || "")} · ${esc(entry.model_id || "")} · ${formatNumber(entry.characters || 0)} 字</div>
          </div>
        </div>
        <button class="btn tiny" type="button" data-history-play="${esc(entry.audio_url || "")}" data-jump-play="1">播放</button>
      </div>
    `).join("");
  }

  function renderLogs(data) {
    const events = (data.events || []).filter((e) => Number(e.id) > state.logsClearedSeq);
    const filtered = state.logLevel === "all"
      ? events
      : events.filter((e) => String(e.level || "info").toLowerCase() === state.logLevel);
    const key = `${filtered.length}:${filtered.length ? filtered[filtered.length - 1].id : 0}:${state.logLevel}:${events.length}`;
    if (key === state.lastEventsKey) return;
    state.lastEventsKey = key;

    const rowHtml = (ev) => {
      const lv = String(ev.level || "info").toLowerCase();
      const tag = ev.account_id ? `<span class="log-account">${esc(accountLabel(ev.account_id))}</span>` : "";
      return `
        <div class="log-row">
          <span class="log-time">${esc((ev.time || "").slice(-8))}</span>
          <span class="log-level ${esc(lv)}">${esc(lv.toUpperCase())}</span>
          <span class="log-message">${tag}${esc(ev.message || "")}</span>
        </div>
      `;
    };

    const view = $("#logView");
    const wasAtBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 60;
    view.innerHTML = filtered.length
      ? filtered.map(rowHtml).join("")
      : `<div class="empty-state">暂无匹配的日志</div>`;
    if (wasAtBottom) view.scrollTop = view.scrollHeight;

    const ovLogs = $("#overviewLogList");
    const recent = events.slice(-6).reverse();
    ovLogs.innerHTML = recent.length
      ? recent.map(rowHtml).join("")
      : `<div class="empty-state">暂无运行动态</div>`;
  }

  function renderConfig(data) {
    if (!data.config) return;
    const cfg = data.config;
    if (state.settingsInitialized && state.configDirty) return;
    $("#cfgAutoRelogin").checked = Boolean(cfg.auto_relogin);
    $("#cfgHeadless").checked = Boolean(cfg.headless_login);
    $("#cfgHumanTimeout").value = cfg.human_timeout;
    $("#cfgOverallTimeout").value = cfg.overall_timeout;
    $("#cfgCaptureDuration").value = cfg.capture_duration;
    $("#cfgCreditRefresh").value = cfg.credit_refresh_seconds;
    $("#cfgTtsTimeout").value = cfg.tts_timeout;
    $("#cfgApiKey").value = cfg.api_key || "";
    $("#settingsHint").textContent = "修改后点击保存生效";
    state.settingsInitialized = true;
    state.configDirty = false;
  }

  // ------------------------------------------------------------------ voices & TTS
  async function loadVoices(force = false) {
    try {
      const response = await fetch(`/api/voices${force ? "?force=1" : ""}`, { cache: "no-store" });
      const data = await response.json();
      const voices = Array.isArray(data.voices) ? data.voices : [];
      state.voices = voices.length ? voices : FALLBACK_VOICES;
    } catch (_) {
      state.voices = FALLBACK_VOICES;
    }
    populateVoices();
  }

  function populateVoices() {
    const select = $("#voiceSelect");
    const filter = state.voiceFilter.trim().toLowerCase();
    const voices = state.voices.filter((v) => {
      if (!filter) return true;
      return `${v.name || ""} ${v.voice_id || ""} ${labelSummary(v)}`.toLowerCase().includes(filter);
    });
    const ordered = voices.slice().sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));
    select.innerHTML = ordered.map((v) => `<option value="${esc(v.voice_id)}">${esc(v.name)} — ${esc(v.voice_id)}</option>`).join("");
    if (!ordered.length) {
      $("#voiceMeta").textContent = "没有匹配的音色";
      $("#ttsVoiceSummary").textContent = "没有匹配的音色";
      return;
    }
    if (ordered.some((v) => v.voice_id === state.selectedVoiceId)) {
      select.value = state.selectedVoiceId;
    } else {
      const preferred = ordered.find((v) => v.voice_id === "pNInz6obpgDQGcFmaJgB") || ordered[0];
      state.selectedVoiceId = preferred.voice_id;
      select.value = preferred.voice_id;
    }
    updateVoiceSummary();
  }

  function updateVoiceSummary() {
    const selected = state.voices.find((v) => v.voice_id === state.selectedVoiceId);
    if (!selected) return;
    const summary = labelSummary(selected);
    const meta = `${selected.name} · ${selected.voice_id}${summary ? " · " + summary : ""}`;
    $("#voiceMeta").textContent = meta;
    $("#ttsVoiceSummary").textContent = `当前音色：${selected.name} (${selected.voice_id})`;
  }

  function collectTtsPayload() {
    const payload = {
      text: $("#ttsText").value.trim(),
      voice_id: $("#voiceSelect").value,
      model_id: $("#modelSelect").value || "eleven_v3",
      endpoint_mode: $("#endpointMode").value || "auto",
      output_format: $("#outputFormat").value || "mp3_44100_128",
      stability: Number($("#stability").value),
      similarity_boost: Number($("#similarityBoost").value),
      style: Number($("#styleSlider").value),
      speed: Number($("#speedSlider").value),
      use_speaker_boost: $("#useSpeakerBoost").checked,
    };
    const lang = $("#languageCode").value;
    const acc = $("#ttsAccount").value;
    if (lang) payload.language_code = lang;
    if (acc) payload.account_id = acc;
    return payload;
  }

  function buildCurlCommand(payload) {
    const base = primaryApiBase();
    const apiKey = configuredApiKey();
    const authLine = apiKey ? `  -H 'X-API-Key: ${apiKey}' \\\n` : "";
    const fmt = state.outputFormats.find((f) => f.id === payload.output_format);
    const ext = (fmt && fmt.ext) || "mp3";
    const body = JSON.stringify(payload, null, 2).replace(/'/g, "'\\''");
    return (
      `curl -X POST '${base}/api/tts' \\\n` +
      authLine +
      `  -H 'Content-Type: application/json' \\\n` +
      `  -d '${body}' \\\n` +
      `  --output out.${ext}`
    );
  }

  function syncModeUI() {
    const mode = $("#endpointMode").value;
    const modelSelect = $("#modelSelect");
    const model = modelSelect.value || "eleven_v3";
    const isWebModel = model === "eleven_v3" || model === "eleven_v4_exp_baseref_pi";

    if (mode === "web" && !isWebModel) modelSelect.value = "eleven_v3";
    if (mode === "classic" && model === "eleven_v4_exp_baseref_pi") modelSelect.value = "eleven_multilingual_v2";

    const effModel = modelSelect.value || "eleven_v3";
    const effWeb = mode === "web" || (mode === "auto" && (effModel === "eleven_v3" || effModel === "eleven_v4_exp_baseref_pi"));

    $("#classicParamRow").classList.toggle("param-dimmed", effWeb);
    $("#useSpeakerBoost").closest("label").classList.toggle("param-dimmed", effWeb);
    $("#wrapSimilarity").classList.toggle("param-dimmed", effWeb && effModel === "eleven_v3");

    $("#modeHint").textContent = effWeb
      ? (effModel === "eleven_v4_exp_baseref_pi"
          ? "网页流式接口 · 生效: stability / similarity / language / output_format"
          : "网页流式接口 (text-to-dialogue/stream) · 生效: stability / language / output_format")
      : "经典 TTS 接口 · 生效: stability / similarity_boost / style / speed / speaker_boost";
  }

  function playHistoryAudio(url, { switchToTts = false } = {}) {
    if (!url) return;
    if (switchToTts) setView("tts");
    const audio = $("#audioPlayer");
    $("#audioArea").classList.remove("hidden");
    audio.src = url;
    audio.hidden = false;
    audio.play().catch(() => {});
    const dl = $("#downloadLink");
    dl.href = url;
    dl.textContent = "下载音频";
    dl.classList.remove("hidden");
    $("#generationMeta").classList.remove("error");
    $("#generationMeta").textContent = "正在播放历史生成音频";
  }

  async function generateSpeech() {
    if (state.generating) return;
    const payload = collectTtsPayload();
    if (!payload.text) return toast("请输入要合成的文本", "error");
    if (!payload.voice_id) return toast("请选择音色", "error");

    const button = $("#btnGenerate");
    state.generating = true;
    button.disabled = true;
    const startedAt = Date.now();
    const charLen = payload.text.length;
    const updateElapsed = () => {
      const sec = Math.floor((Date.now() - startedAt) / 1000);
      button.textContent = sec > 0 ? `生成中… (${sec}s)` : "生成中…";
      $("#generationMeta").textContent =
        `正在通过纯 HTTP 接口请求 ElevenLabs（${charLen} 字符，长文本可能需要 20–90 秒，可在终端或日志查看实时流进度）… 已等待 ${sec}s`;
    };
    $("#audioArea").classList.remove("hidden");
    $("#generationMeta").classList.remove("error");
    updateElapsed();
    const elapsedTimer = setInterval(updateElapsed, 1000);

    try {
      const response = await fetch("/api/tts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) {
        const info = await readError(response);
        const error = new Error(info.error);
        error.info = info;
        throw error;
      }

      const blob = await response.blob();
      if (state.currentAudioObjectUrl) URL.revokeObjectURL(state.currentAudioObjectUrl);
      const objectUrl = URL.createObjectURL(blob);
      state.currentAudioObjectUrl = objectUrl;

      const usedFormat = response.headers.get("X-Output-Format") || payload.output_format || "mp3_44100_128";
      const fmtObj = state.outputFormats.find((f) => f.id === usedFormat);
      const ext = (fmtObj && fmtObj.ext) || "mp3";
      const audio = $("#audioPlayer");
      if (ext === "mp3") {
        audio.src = objectUrl;
        audio.hidden = false;
        audio.load();
        audio.play().catch(() => {});
      } else {
        audio.hidden = true;
      }

      const audioId = response.headers.get("X-Audio-Id") || "";
      const usedAccountId = response.headers.get("X-Account-Id") || "";
      const endpointKind = response.headers.get("X-Endpoint-Kind") || "";
      const usedModel = response.headers.get("X-Model-Id") || payload.model_id;
      const elapsedSec = ((Date.now() - startedAt) / 1000).toFixed(1);

      const dl = $("#downloadLink");
      dl.href = objectUrl;
      dl.download = `elevenlabs-${audioId || Date.now()}.${ext}`;
      dl.textContent = `下载 ${ext.toUpperCase()}`;
      dl.classList.remove("hidden");

      $("#generationMeta").textContent =
        `账号 ${accountLabel(usedAccountId) || usedAccountId || "自动"} · 模型 ${usedModel} · 通道 ${endpointKind || payload.endpoint_mode} · 格式 ${usedFormat} · ${(blob.size / 1024).toFixed(1)} KB · 耗时 ${elapsedSec}s`;
      toast("语音生成完成");
      await fetchState();
    } catch (error) {
      const detail = error.info && error.info.detail ? `：${String(error.info.detail).slice(0, 260)}` : "";
      $("#generationMeta").classList.add("error");
      $("#generationMeta").textContent = `生成失败：${error.message}${detail}`;
      toast(`生成失败：${error.message}`, "error");
    } finally {
      clearInterval(elapsedTimer);
      state.generating = false;
      button.disabled = false;
      button.textContent = "生成语音";
    }
  }

  // ------------------------------------------------------------------ account actions
  async function handleAccountAction(button) {
    const row = button.closest("[data-id]");
    if (!row) return;
    const accountId = row.dataset.id;
    const action = button.dataset.action;
    if (!accountId || !action) return;

    if (action === "delete") {
      const emailEl = row.querySelector(".acc-email");
      if (!window.confirm(`确定删除账号 ${emailEl ? emailEl.textContent : accountId}？`)) return;
      try {
        await apiJson(`/api/accounts/${encodeURIComponent(accountId)}`, { method: "DELETE" });
        toast("账号已删除");
        await fetchState();
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }

    const oldText = button.textContent;
    button.disabled = true;
    button.textContent = "处理中…";
    try {
      if (action === "login") {
        await apiJson(`/api/accounts/${encodeURIComponent(accountId)}/login`, { method: "POST", body: "{}" });
        toast("登录任务已加入队列，Chrome 会自动打开");
      } else if (action === "refresh") {
        await apiJson(`/api/accounts/${encodeURIComponent(accountId)}/refresh`, {
          method: "POST",
          body: JSON.stringify({ tokens: true, credits: true }),
        });
        toast("Token 与额度已刷新");
      } else if (action === "sniff") {
        await apiJson("/api/sniff", { method: "POST", body: JSON.stringify({ account_id: accountId }) });
        toast("已打开抓包浏览器，请在新窗口点一次 Generate");
      }
      await fetchState();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      if (document.body.contains(button)) {
        button.disabled = false;
        button.textContent = oldText;
      }
    }
  }

  // ------------------------------------------------------------------ bindings
  function bindEvents() {
    // Sidebar nav & drawer
    $$(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => setView(btn.dataset.view));
    });
    $("#btnSideNewTts").addEventListener("click", () => {
      setView("tts");
      setTimeout(() => $("#ttsText").focus(), 40);
    });
    $("#btnToggleSidebar").addEventListener("click", () => {
      $("#appShell").classList.toggle("sidebar-collapsed");
    });
    $("#btnMobileMenu").addEventListener("click", openMobileDrawer);
    $("#drawerBackdrop").addEventListener("click", closeMobileDrawer);

    document.addEventListener("click", async (event) => {
      const jump = event.target.closest("[data-jump]");
      if (jump) {
        setView(jump.dataset.jump);
        return;
      }
      const copyBtn = event.target.closest("[data-copy]");
      if (copyBtn) {
        await copyText(copyBtn.dataset.copy || "");
        toast("已复制到剪贴板");
        return;
      }
      const playBtn = event.target.closest("[data-history-play]");
      if (playBtn) {
        playHistoryAudio(playBtn.dataset.historyPlay, { switchToTts: Boolean(playBtn.dataset.jumpPlay) });
      }
    });

    $("#btnOverviewLogs").addEventListener("click", () => setView("api", { subtab: "logs" }));

    // Top bar global actions
    $("#btnTopLoginAll").addEventListener("click", async () => {
      const btn = $("#btnTopLoginAll");
      btn.disabled = true;
      btn.textContent = "排队中…";
      try {
        const data = await apiJson("/api/login-all", { method: "POST", body: "{}" });
        toast(data.task_ids && data.task_ids.length ? `已加入 ${data.task_ids.length} 个登录任务` : "所有账号均已可用");
        await fetchState();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "一键登录全部";
      }
    });

    $("#btnTopRefreshAll").addEventListener("click", async () => {
      const btn = $("#btnTopRefreshAll");
      btn.disabled = true;
      btn.textContent = "刷新中…";
      try {
        const data = await apiJson("/api/refresh-all", {
          method: "POST",
          body: JSON.stringify({ tokens: true, credits: true }),
        });
        const failed = (data.results || []).filter((r) => !r.ok).length;
        toast(failed ? `刷新完成，${failed} 个账号有错误` : "全部账号已刷新", failed ? "error" : "ok");
        await fetchState();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "刷新全部";
      }
    });

    // Accounts view
    $("#accountList").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-action]");
      if (btn) handleAccountAction(btn);
    });

    $("#accountFilterBar").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-filter]");
      if (!btn) return;
      state.accountFilter = btn.dataset.filter;
      $$("#accountFilterBar .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (state.data) renderAccounts(state.data);
    });

    $("#accountSearch").addEventListener("input", (e) => {
      state.accountQuery = e.target.value;
      if (state.data) renderAccounts(state.data);
    });

    $("#btnToggleImport").addEventListener("click", () => {
      $("#importDrawer").classList.toggle("hidden");
      if (!$("#importDrawer").classList.contains("hidden")) $("#importText").focus();
    });
    $("#btnCloseImport").addEventListener("click", () => $("#importDrawer").classList.add("hidden"));

    $("#btnImport").addEventListener("click", async () => {
      const text = $("#importText").value;
      if (!text.trim()) return toast("请粘贴账号，每行一个", "error");
      const btn = $("#btnImport");
      btn.disabled = true;
      try {
        const data = await apiJson("/api/accounts/import", { method: "POST", body: JSON.stringify({ text }) });
        toast(data.count ? `已导入 ${data.count} 个账号` : "没有新增账号（可能已存在）");
        if (data.count) {
          $("#importText").value = "";
          $("#importDrawer").classList.add("hidden");
        }
        await fetchState();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    // TTS Studio
    $("#voiceSearch").addEventListener("input", (e) => {
      state.voiceFilter = e.target.value;
      populateVoices();
    });
    $("#voiceSelect").addEventListener("change", (e) => {
      state.selectedVoiceId = e.target.value;
      updateVoiceSummary();
    });
    $("#btnReloadVoices").addEventListener("click", async () => {
      $("#btnReloadVoices").textContent = "刷新中…";
      await loadVoices(true);
      $("#btnReloadVoices").textContent = "刷新音色";
      toast("音色列表已刷新");
    });

    $("#endpointMode").addEventListener("change", syncModeUI);
    $("#modelSelect").addEventListener("change", syncModeUI);

    const ttsText = $("#ttsText");
    const syncChars = () => { $("#charCount").textContent = `${ttsText.value.length} / 5000`; };
    ttsText.addEventListener("input", syncChars);
    syncChars();

    const bindRange = (id, labelId, suffix = "") => {
      const el = $(`#${id}`);
      const out = $(`#${labelId}`);
      const sync = () => { out.textContent = `${Number(el.value).toFixed(2)}${suffix}`; };
      el.addEventListener("input", sync);
      sync();
    };
    bindRange("stability", "stabilityVal");
    bindRange("similarityBoost", "similarityVal");
    bindRange("styleSlider", "styleVal");
    bindRange("speedSlider", "speedVal", "x");

    $("#btnSample").addEventListener("click", () => {
      ttsText.value = "你好，这是一段通过 ElevenLabs 局域网号池纯 Token 接口生成的测试语音。";
      syncChars();
      ttsText.focus();
    });
    $("#btnCopyCurrentCurl").addEventListener("click", async () => {
      const payload = collectTtsPayload();
      if (!payload.text) payload.text = "Hello from ElevenLabs LAN pool.";
      await copyText(buildCurlCommand(payload));
      toast("已复制当前参数 curl 命令");
    });
    $("#btnGenerate").addEventListener("click", generateSpeech);

    // API & Docs view
    $("#apiSubTabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-subtab]");
      if (btn) setApiSubtab(btn.dataset.subtab);
    });

    $("#docCodeTabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-lang]");
      if (!btn) return;
      state.docCodeLang = btn.dataset.lang;
      $$("#docCodeTabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderDocCodeSample();
    });

    $("#btnCopyDocCode").addEventListener("click", async () => {
      await copyText($("#docCodeSample").textContent || "");
      toast("已复制示例代码");
    });

    $("#btnSniff").addEventListener("click", async () => {
      const accountId = $("#sniffAccount").value;
      if (!accountId) return toast("没有可用于抓包的账号", "error");
      const btn = $("#btnSniff");
      btn.disabled = true;
      btn.textContent = "打开中…";
      try {
        await apiJson("/api/sniff", { method: "POST", body: JSON.stringify({ account_id: accountId }) });
        toast("抓包浏览器已打开，请在新窗口点一次 Generate");
        await fetchState();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "打开浏览器抓包";
      }
    });

    $("#logLevelFilter").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-level]");
      if (!btn) return;
      state.logLevel = btn.dataset.level;
      $$("#logLevelFilter .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      state.lastEventsKey = "";
      if (state.data) renderLogs(state.data);
    });

    $("#btnClearLogView").addEventListener("click", () => {
      const events = (state.data && state.data.events) || [];
      if (events.length) state.logsClearedSeq = Math.max(...events.map((e) => Number(e.id) || 0));
      state.lastEventsKey = "";
      if (state.data) renderLogs(state.data);
    });

    // Settings view
    [
      "cfgAutoRelogin", "cfgHeadless", "cfgHumanTimeout", "cfgOverallTimeout",
      "cfgCaptureDuration", "cfgCreditRefresh", "cfgTtsTimeout", "cfgApiKey",
    ].forEach((id) => {
      const el = $(`#${id}`);
      const mark = () => {
        state.configDirty = true;
        $("#settingsHint").textContent = "有未保存修改";
      };
      el.addEventListener("input", mark);
      el.addEventListener("change", mark);
    });

    $("#btnGenApiKey").addEventListener("click", () => {
      const bytes = new Uint8Array(18);
      crypto.getRandomValues(bytes);
      $("#cfgApiKey").value = "elpool_" + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
      state.configDirty = true;
      $("#settingsHint").textContent = "已生成新 Key，请点击保存设置";
    });
    $("#btnClearApiKey").addEventListener("click", () => {
      $("#cfgApiKey").value = "";
      state.configDirty = true;
      $("#settingsHint").textContent = "已清空 API Key，请点击保存设置";
    });

    $("#btnSaveSettings").addEventListener("click", async () => {
      const btn = $("#btnSaveSettings");
      btn.disabled = true;
      btn.textContent = "保存中…";
      try {
        const payload = {
          auto_relogin: $("#cfgAutoRelogin").checked,
          headless_login: $("#cfgHeadless").checked,
          human_timeout: Number($("#cfgHumanTimeout").value),
          overall_timeout: Number($("#cfgOverallTimeout").value),
          capture_duration: Number($("#cfgCaptureDuration").value),
          credit_refresh_seconds: Number($("#cfgCreditRefresh").value),
          tts_timeout: Number($("#cfgTtsTimeout").value),
          api_key: $("#cfgApiKey").value.trim(),
        };
        await apiJson("/api/config", { method: "POST", body: JSON.stringify(payload) });
        state.configDirty = false;
        state.settingsInitialized = false;
        state.lastNetworkJson = "";
        toast("设置已保存");
        await fetchState();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "保存设置";
      }
    });

    // Keyboard shortcuts (Linear style: 1-5 switch views, Cmd+\ toggles sidebar, Cmd+Enter generates)
    document.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "\\") {
        event.preventDefault();
        $("#appShell").classList.toggle("sidebar-collapsed");
        return;
      }
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        if (state.activeView === "tts") generateSpeech();
        return;
      }
      const tag = (event.target && event.target.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      const map = { "1": "overview", "2": "accounts", "3": "tts", "4": "api", "5": "settings" };
      if (map[event.key]) setView(map[event.key]);
    });
  }

  async function init() {
    bindEvents();
    await loadVoices(false);
    await fetchState();
    pollLoop();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
