/* MC Virtual Player — Frontend Control UI Controller */
const state = {
  config: null,
  mcInfo: null,
  installedMods: [],
  paths: {},
  accounts: [],
  officialLoginUrl: "",
  bots: [],
  selectedBotId: null,
  tools: [],
  autoShotTimer: null,
  mcpPreset: "http_json",
  armedDeleteKey: null,
  armedDeleteTimer: null,
};

const CODE_TEMPLATES = {
  groovy_status: `// 读取玩家实时状态与当前加载的 NeoForge/Fabric 模组
def info = [
    botId: config?.botId,
    inGame: (player != null),
    pos: player ? [player.getX().round(2), player.getY().round(2), player.getZ().round(2)] : null,
    health: player?.getHealth(),
    screen: screen?.class?.simpleName
]
println "Live info: " + info
return [status: info, mods: api.mods()]`,

  groovy_registry: `// 扫描所有非 minecraft 原版的模组注册物品（前 40 项）
def modItems = []
net.minecraft.core.registries.BuiltInRegistries.ITEM.keySet().each { rl ->
    if (rl.namespace != "minecraft") {
        modItems << rl.toString()
    }
}
println "Found " + modItems.size() + " mod items!"
return [totalModItems: modItems.size(), sample: modItems.take(40)]`,

  groovy_hook: `// 注册一个每 20 tick 运行一次的持久 Groovy Hook（例如低血量提醒 / 协同增强）
hooks.add("health_watcher", 20) { mc, player ->
    if (player != null && player.getHealth() < 10.0f) {
        state["lowHealthWarning"] = [hp: player.getHealth(), time: System.currentTimeMillis()]
    }
}
return hooks.names()`,

  groovy_keybinds: `// 列出所有非原版模组注册的按键绑定
def keys = api.keybindings("")
println "Total keybindings: " + keys.get("count")
return keys`,

  python_patrol: `# Python 跨版本控制器脚本（支持所有 MC 版本与加载器！）
status = call("get_status", {})
mods = call("list_mods", {})
print("Bot status:", status.get("backend"), "inGame:", status.get("inGame"))
print("Detected mods:", mods.get("count"))
result = {
    "bot": bot_id,
    "inGame": status.get("inGame"),
    "modCount": mods.get("count"),
    "hwnd": hwnd,
}`,
};

const $ = (id) => document.getElementById(id);

function toast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add("hidden"), 2800);
}

async function copyText(text, successMsg = "已复制到剪贴板") {
  const str = String(text || "");
  if (!str) return;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(str);
      toast(successMsg);
      return;
    }
  } catch (_) {}
  const ta = document.createElement("textarea");
  ta.value = str;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  try {
    document.execCommand("copy");
    toast(successMsg);
  } catch (e) {
    toast("复制失败，请手动选中复制");
  } finally {
    document.body.removeChild(ta);
  }
}

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  return await res.json();
}

function getSelectedBot() {
  return state.bots.find((b) => b.id === state.selectedBotId) || state.bots[0] || null;
}

// === Initialization ===
async function init() {
  bindEvents();
  buildHotbarButtons();
  $("codeEditor").value = CODE_TEMPLATES.groovy_status;
  await loadConfig();
  await refreshAccounts();
  await refreshBots();
  if (state.bots.length && !state.selectedBotId) {
    selectBot(state.bots[0].id);
  }
  setInterval(pollLoop, 2500);
}

function buildHotbarButtons() {
  const row = $("hotbarRow");
  row.innerHTML = "";
  for (let i = 0; i < 9; i++) {
    const btn = document.createElement("button");
    btn.className = "hotbar-slot";
    btn.textContent = `格 ${i + 1}`;
    btn.onclick = () => callTool("select_hotbar", { slot: i });
    row.appendChild(btn);
  }
}

async function loadConfig() {
  const data = await api("/api/config");
  if (!data.ok) return;
  state.config = data.config;
  state.mcInfo = data.mcInfo;
  state.installedMods = data.installedMods || [];
  state.paths = data.paths || {};

  $("mcDirInput").value = state.config.mc_game_dir || "";
  renderMcScanInfo(state.mcInfo, state.installedMods);

  const llm = state.config.llm || {};
  $("iterEngineSelect").value = llm.engine || "local_explorer";
  $("llmBaseUrl").value = llm.base_url || "";
  $("llmModel").value = llm.model || "";
  $("llmApiKey").value = llm.api_key || "";
  $("llmMaxSteps").value = llm.max_steps ?? 30;
  $("llmDelaySec").value = llm.step_delay_sec ?? 3.0;
}

function renderMcScanInfo(mcInfo, mods) {
  const badge = $("mcLoaderBadge");
  if (mcInfo && mcInfo.exists && mcInfo.version_json) {
    badge.textContent = `${(mcInfo.loader || "mc").toUpperCase()} ${mcInfo.mc_version || ""} · ${mods.length} Mods`;
    badge.className = "badge badge-online";
  } else {
    badge.textContent = "目录未检测到版本JSON";
    badge.className = "badge";
  }

  const picker = $("versionPicker");
  picker.innerHTML = "";
  const versions = (mcInfo && mcInfo.available_versions) || [];
  if (!versions.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "本地版本列表(自动检测)";
    picker.appendChild(opt);
  } else {
    versions.forEach((v) => {
      const opt = document.createElement("option");
      opt.value = v.path;
      opt.textContent = `[${v.loader}] ${v.id}`;
      if (mcInfo.version_dir && v.path.toLowerCase() === mcInfo.version_dir.toLowerCase()) {
        opt.selected = true;
      }
      picker.appendChild(opt);
    });
  }
  renderStaticModsIfNeeded();
}

async function refreshBots() {
  const data = await api("/api/bots");
  if (!data.ok) return;
  state.bots = data.bots || [];
  if (!state.selectedBotId && state.bots.length) {
    state.selectedBotId = state.bots[0].id;
  }
  renderBotList();
  renderInterfaceSelector();
  renderSelectedBotHeader();
}

function renderBotList() {
  const list = $("botList");
  list.innerHTML = "";
  if (!state.bots.length) {
    list.innerHTML = `<div class="placeholder">当前没有 Bot，点击上方“+ 新增 Bot”创建</div>`;
    return;
  }
  state.bots.forEach((bot) => {
    const rt = bot.runtime || {};
    const dotCls = rt.bridgeOnline ? "online" : rt.running ? "running" : "";
    const modeCls = bot.mode === "self_iterate" ? "badge-iterate" : bot.mode === "lazy_mcp" ? "badge-lazy" : "badge-copilot";
    const modeLabel = bot.mode === "self_iterate" ? "自我迭代" : bot.mode === "lazy_mcp" ? "懒控制" : "真人介入";
    const armKey = `card:${bot.id}`;
    const isArmed = state.armedDeleteKey === armKey;

    const card = document.createElement("div");
    card.className = `bot-card ${bot.id === state.selectedBotId ? "selected" : ""}`;
    card.onclick = () => selectBot(bot.id);
    card.innerHTML = `
      <div class="bot-card-top">
        <div class="bot-card-name">
          <span class="status-dot ${dotCls}"></span>
          <span>${bot.name}</span>
        </div>
        <div class="bot-card-actions">
          <span class="badge ${modeCls}">${modeLabel}</span>
          <button class="bot-card-del ${isArmed ? "armed" : ""}" title="删除 ${bot.name}">${isArmed ? "确认删?" : "🗑"}</button>
        </div>
      </div>
      <div class="bot-card-meta">
        <span>${bot.username} · :${bot.port}</span>
        <span>${rt.bridgeOnline ? "接口在线" : rt.running ? "启动中" : "已停止"}</span>
      </div>
    `;
    const delBtn = card.querySelector(".bot-card-del");
    delBtn.onclick = (e) => {
      e.stopPropagation();
      handleTwoStepDelete(bot.id, armKey);
    };
    list.appendChild(card);
  });
}

function clearArmedDelete() {
  state.armedDeleteKey = null;
  clearTimeout(state.armedDeleteTimer);
  ["btnDeleteBot", "btnDeleteBotSettings"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.classList.remove("btn-danger-armed");
    el.textContent = id === "btnDeleteBot" ? "🗑 删除 Bot" : "🗑 删除此 Bot";
  });
}

async function handleTwoStepDelete(botId, armKey, triggerBtn = null) {
  if (state.armedDeleteKey !== armKey) {
    clearArmedDelete();
    state.armedDeleteKey = armKey;
    if (triggerBtn) {
      triggerBtn.classList.add("btn-danger-armed");
      triggerBtn.textContent = "⚠ 再次点击确认删除";
    } else {
      renderBotList();
    }
    toast(`再次点击以确认删除 ${botId}（3秒后取消）`);
    state.armedDeleteTimer = setTimeout(() => {
      clearArmedDelete();
      renderBotList();
    }, 3500);
    return;
  }

  clearArmedDelete();
  const res = await api(`/api/bots/${botId}`, "DELETE");
  if (res && res.ok) {
    toast(`已删除 Bot: ${botId}`);
    if (state.selectedBotId === botId) {
      state.selectedBotId = null;
    }
    await refreshBots();
    if (state.bots.length) {
      selectBot(state.selectedBotId || state.bots[0].id);
    } else {
      $("selBotTitle").textContent = "暂无 Bot（请点击左侧 + 新增 Bot）";
      $("selBotMeta").textContent = "队列为空";
      $("selStatusDot").className = "status-dot";
      $("telemetryGrid").innerHTML = "";
    }
  } else {
    toast(`删除失败: ${botId}`);
  }
}

function renderInterfaceSelector() {
  const sel = $("ifaceScopeSelect");
  const prev = sel.value;
  sel.innerHTML = "";
  const fleetOpt = document.createElement("option");
  fleetOpt.value = "__fleet__";
  fleetOpt.textContent = "全部 Bot 编排网关 (Fleet MCP)";
  sel.appendChild(fleetOpt);

  state.bots.forEach((b) => {
    const opt = document.createElement("option");
    opt.value = b.id;
    opt.textContent = `${b.name} (${b.id} · :${b.port})`;
    sel.appendChild(opt);
  });
  if (prev && [...sel.options].some((o) => o.value === prev)) {
    sel.value = prev;
  } else if (state.selectedBotId) {
    sel.value = state.selectedBotId;
  }
  updateEndpointPreview();
}

function buildMcpPayload(scope, preset) {
  const origin = window.location.origin;
  const isFleet = scope === "__fleet__";
  const bot = isFleet ? null : state.bots.find((b) => b.id === scope);
  const httpUrl = isFleet ? `${origin}/mcp` : (bot?.endpoints?.mcpHttp || `${origin}/api/bots/${scope}/mcp`);
  const sseUrl = isFleet ? `${origin}/sse` : (bot?.endpoints?.mcpSse || `${origin}/api/bots/${scope}/sse`);
  const serverKey = isFleet ? "mc-virtual-player-fleet" : `mc-virtual-player-${scope}`;
  const pythonExe = state.paths.pythonExe || "python";
  const bridgeScript = state.paths.stdioBridgeScript || "backend/mcp_stdio_bridge.py";

  if (preset === "stdio_json") {
    const args = [bridgeScript, ...(isFleet ? ["--fleet"] : ["--bot", scope])];
    return {
      url: httpUrl,
      hint: "粘贴到 Claude Desktop (`claude_desktop_config.json`)、Cline、Pi 或任意支持 Stdio 的 Agent 配置中（100% 通用）。",
      text: JSON.stringify({ mcpServers: { [serverKey]: { command: pythonExe, args } } }, null, 2),
    };
  }
  if (preset === "claude_cli") {
    return {
      url: httpUrl,
      hint: "在终端执行这一行命令，直接将当前 MC Virtual Player 接入 Claude Code：",
      text: `claude mcp add --transport http ${serverKey} ${httpUrl}`,
    };
  }
  if (preset === "sse_json") {
    return {
      url: sseUrl,
      hint: "粘贴到支持 SSE 传输的 MCP 客户端（如 Cherry Studio / 旧版 MCP Host）：",
      text: JSON.stringify({ mcpServers: { [serverKey]: { url: sseUrl, transport: "sse" } } }, null, 2),
    };
  }
  if (preset === "agent_prompt") {
    const modeDesc = bot
      ? (bot.mode === "self_iterate"
          ? "自我迭代模式 (self_iterate)"
          : bot.mode === "lazy_mcp"
            ? "懒控制模式 (lazy_mcp：平时静默待机，仅按需响应你的 MCP 指令；完成任务后可调用 enter_standby 待机，无需持续轮询)"
            : `真人介入模式 (human_copilot / ${bot.human_policy})`)
      : "多开集群编排 (Fleet)";
    const scopeHint = isFleet
      ? "你拥有 MCVP 全权总控工具：list_bots / create_bot / update_bot_config / delete_bot / launch_bot / stop_bot / tile_windows / set_bot_mode / bot_call / broadcast_tool / get_bot_logs / delegate_control / get_delegation_status / send_delegation_command / revoke_delegation。"
      : "你全权掌握该 Bot：可执行玩家操作(navigate_to/attack/use_item/mine_block/place_block/send_chat/open_lan)、读模组(list_mods/query_registry/list_keybindings/trigger_keybind)、看图(capture_screenshot)、执行代码(execute_code Groovy / execute_python)、读日志(get_bot_logs)、切换模式(set_mode/enter_standby)，以及将控制权代理交接给强化学习或子 Agent (delegate_control / get_delegation_status / send_delegation_command / revoke_delegation)。";
    return {
      url: httpUrl,
      hint: "直接复制这段话发给外部 AI Agent，告诉它如何连接并操控这个虚拟玩家：",
      text: [
        `你现在可以通过 MCP 操控我的 Minecraft 虚拟玩家 (${serverKey})：`,
        `- MCP Streamable HTTP 地址: ${httpUrl}`,
        `- MCP SSE 地址: ${sseUrl}`,
        `- 当前运行模式: ${modeDesc}`,
        `- 能力说明: ${scopeHint}`,
        `请先调用 tools/list 和 get_status 了解当前游戏状态与已加载模组，然后开始行动。`,
      ].join("\n"),
    };
  }
  // Default: http_json (Streamable HTTP)
  return {
    url: httpUrl,
    hint: "粘贴到 Cursor (`.cursor/mcp.json`)、Windsurf、Cline、OpenCode 等支持 Streamable HTTP 的 AI Agent 配置中：",
    text: JSON.stringify({ mcpServers: { [serverKey]: { url: httpUrl, type: "streamable-http" } } }, null, 2),
  };
}

function setMcpPreset(preset) {
  state.mcpPreset = preset;
  if ($("mcpPresetSelect")) $("mcpPresetSelect").value = preset;
  document.querySelectorAll("#mcpPresetPills .pill").forEach((p) => {
    p.classList.toggle("active", p.dataset.preset === preset);
  });
  updateEndpointPreview();
}

function updateEndpointPreview() {
  const scope = $("ifaceScopeSelect").value || state.selectedBotId || "__fleet__";
  const built = buildMcpPayload(scope, state.mcpPreset);
  $("selectedEndpointUrl").textContent = built.url;
  $("mcpConfigPreview").textContent = built.text;
  if ($("mcpPresetHint")) $("mcpPresetHint").textContent = built.hint;
}

async function selectBot(botId) {
  state.selectedBotId = botId;
  renderBotList();
  $("ifaceScopeSelect").value = botId;
  updateEndpointPreview();
  renderSelectedBotHeader();
  populateBotSettingsForm();
  await Promise.all([refreshBotTools(), refreshIteration(), refreshLogs(), refreshTelemetry()]);
}

function renderSelectedBotHeader() {
  const bot = getSelectedBot();
  if (!bot) return;
  const rt = bot.runtime || {};
  const st = rt.status || {};

  $("selBotTitle").textContent = `${bot.name} (${bot.username})`;
  $("selStatusDot").className = `status-dot ${rt.bridgeOnline ? "online" : rt.running ? "running" : ""}`;
  $("selAdapterBadge").textContent = rt.effectiveAdapter && rt.effectiveAdapter !== "idle"
    ? rt.effectiveAdapter
    : bot.adapter_mode || "auto";

  const isIter = bot.mode === "self_iterate";
  const isLazy = bot.mode === "lazy_mcp";
  $("selModeBadge").textContent = isIter ? "🔄 自我迭代模式" : isLazy ? "😴 懒控制模式" : "🤝 真人介入模式";
  $("selModeBadge").className = `badge ${isIter ? "badge-iterate" : isLazy ? "badge-lazy" : "badge-copilot"}`;

  // Sync top segmented mode switch
  document.querySelectorAll("#modeSegmented .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === bot.mode);
  });
  $("humanModeStrip").classList.toggle("hidden", isIter || isLazy);
  $("lazyModeStrip").classList.toggle("hidden", !isLazy);
  $("selfIterModeStrip").classList.toggle("hidden", !isIter);

  if (isLazy) {
    const lastTs = rt.lastMcpCallTs;
    const ageSec = lastTs ? Math.max(0, Math.round((Date.now() - lastTs) / 1000)) : null;
    const badge = $("lazyStatusBadge");
    if (lastTs && ageSec < 12 && !rt.standby) {
      badge.textContent = `⚡ 刚响应 MCP: ${rt.lastMcpTool || "tool"} (${ageSec}s 前)`;
      badge.className = "badge badge-online";
    } else if (lastTs) {
      badge.textContent = `💤 待机中 (上次指令: ${rt.lastMcpTool || "-"} · ${ageSec}s 前)`;
      badge.className = "badge badge-lazy";
    } else {
      badge.textContent = "💤 待机中 — 零主动 AI 调用，等待 Agent 对话触发";
      badge.className = "badge badge-lazy";
    }
  }

  $("humanPolicySelect").value = bot.human_policy || "assist_merge";
  $("humanYieldInput").value = bot.human_yield_ms ?? 1500;
  $("preventGrabCheck").checked = Boolean(bot.prevent_mouse_grab);
  if (document.activeElement !== $("iterGoalInput")) {
    $("iterGoalInput").value = bot.self_iterate_goal || "";
  }

  const idleMs = st.humanIdleMs ?? st.osHumanIdleMs;
  if (typeof idleMs === "number" && idleMs >= 0) {
    const overriding = st.humanOverriding ? " · 真人接管中" : "";
    $("humanActivityBadge").textContent = `人类空闲: ${(idleMs / 1000).toFixed(1)}s${overriding}`;
  } else {
    $("humanActivityBadge").textContent = "人类空闲: 待检测";
  }

  const stateLabel = rt.bridgeOnline
    ? (st.inGame ? `游戏中 (${st.serverAddress || "单人/本地"})` : `菜单界面 (${st.screen || "Title"})`)
    : rt.running ? "客户端启动中..." : "已停止";
  const authLabel = bot.auth_type === "microsoft" ? "正版" : "离线";
  $("selBotMeta").textContent = `ID: ${bot.id} · ${authLabel} · PID: ${rt.pid || "-"} · Port: ${bot.port} · ${stateLabel}`;

  // Sync active sub-agent / RL delegation strip
  const del = bot.delegation;
  const delStrip = $("delegateActiveStrip");
  if (del && del.active) {
    delStrip.classList.remove("hidden");
    $("delegateStripTitle").textContent = `🛰️ 子代理控制中: ${del.delegateName} (${del.delegateType})${del.paused ? " [已暂停]" : ""}`;
    $("delegateStatsBadge").textContent = `Ep#${del.episode} · Steps:${del.stepCount} (${del.stepsPerSec}/s) · Rew:${del.cumulativeReward}`;
    $("btnDelegatePause").classList.toggle("hidden", del.paused);
    $("btnDelegateResume").classList.toggle("hidden", !del.paused);
    $("delegateProxyUrl").textContent = del.proxyMcpUrl || "-";
    $("delegateStatusPre").textContent = JSON.stringify(del, null, 2);
  } else {
    delStrip.classList.add("hidden");
  }
}

async function refreshAccounts() {
  const data = await api("/api/auth/accounts");
  if (!data.ok) return;
  state.accounts = data.accounts || [];
  state.officialLoginUrl = data.officialLoginUrl || "";
  renderAuthAccounts();
}

function renderAuthAccounts() {
  const sel = $("cfgAccountSelect");
  const bot = getSelectedBot();
  if (sel) {
    sel.innerHTML = `<option value="">— 选择已登录的正版账号 —</option>`;
    state.accounts.forEach((acc) => {
      const opt = document.createElement("option");
      opt.value = acc.id;
      opt.textContent = `${acc.username} (${acc.expired ? "待续期" : "有效"})`;
      if (bot && bot.account_id === acc.id) opt.selected = true;
      sel.appendChild(opt);
    });
  }
  const box = $("authAccountList");
  if (!box) return;
  if (!state.accounts.length) {
    box.innerHTML = `<div class="placeholder">尚未登录正版账号（离线多开无需登录）</div>`;
    return;
  }
  box.innerHTML = "";
  state.accounts.forEach((acc) => {
    const div = document.createElement("div");
    div.className = "list-item";
    div.innerHTML = `
      <div class="list-item-main">
        <div class="list-item-title">${acc.username} <span class="badge ${acc.expired ? "" : "badge-online"}">${acc.expired ? "待刷新" : "正版有效"}</span></div>
        <div class="list-item-sub">UUID: ${acc.uuid}</div>
      </div>
      <div class="row-gap">
        <button class="btn btn-secondary btn-xs btn-ref-acc">刷新</button>
        <button class="btn btn-danger btn-xs btn-del-acc">移除</button>
      </div>
    `;
    div.querySelector(".btn-ref-acc").onclick = async () => {
      const r = await api(`/api/auth/accounts/${acc.id}/refresh`, "POST", {});
      toast(r.ok ? `已刷新 ${acc.username} 令牌` : `刷新失败: ${r.error}`);
      await refreshAccounts();
    };
    div.querySelector(".btn-del-acc").onclick = async () => {
      await api(`/api/auth/accounts/${acc.id}`, "DELETE");
      await refreshAccounts();
      await refreshBots();
      toast(`已移除正版账号 ${acc.username}`);
    };
    box.appendChild(div);
  });
}

function renderBotSkin() {
  const bot = getSelectedBot();
  const box = $("skinPreviewBox");
  if (!bot || !box) return;
  $("skinModelSelect").value = bot.skin_model || "classic";
  if (bot.skin_enabled && bot.skin_hash) {
    box.innerHTML = `<img src="/api/bots/${bot.id}/skin.png?h=${bot.skin_hash}" alt="Bot Skin" />`;
    $("skinStatusHint").textContent = `已启用自定义皮肤 (${bot.skin_model || "classic"} · 来源: ${bot.skin_source || "upload"}) · CSL 接口: ${window.location.origin}/api/skins/csl/${bot.username}.json`;
  } else {
    box.innerHTML = `<span class="placeholder">默认皮肤</span>`;
    $("skinStatusHint").textContent = "上传或拉取皮肤后，所有通过本工具启动的客户端自动互相可见；也兼容 CustomSkinLoader 接口。";
  }
}

async function refreshDelegation() {
  const bot = getSelectedBot();
  if (!bot) return;
  const data = await api(`/api/bots/${bot.id}/delegation?includeClientLogs=false&logLimit=25`);
  if (!data.ok) return;
  if (data.delegation && data.delegation.active) {
    $("delegateProxyUrl").textContent = data.delegation.proxyMcpUrl || "-";
    $("delegateStatusPre").textContent = JSON.stringify(data.delegation, null, 2);
  } else {
    $("delegateProxyUrl").textContent = "尚未签发代理交接";
    $("delegateStatusPre").textContent = "当前无活跃子代理（主 Agent / 用户全权掌握）";
  }
}

function populateBotSettingsForm() {
  const bot = getSelectedBot();
  if (!bot) return;
  $("cfgBotName").value = bot.name || "";
  $("cfgAuthType").value = bot.auth_type || "offline";
  renderAuthAccounts();
  if ($("cfgAccountSelect")) $("cfgAccountSelect").value = bot.account_id || "";
  $("cfgUsername").value = bot.username || "";
  $("cfgPort").value = bot.port || 25580;
  $("cfgAdapterMode").value = bot.adapter_mode || "auto";
  $("cfgServerAddr").value = bot.server_address || "";
  $("serverAddrInput").value = bot.server_address || "";
  $("cfgGameDirOverride").value = bot.mc_game_dir || "";
  $("cfgRamMb").value = bot.ram_mb || 3072;
  $("cfgWinW").value = bot.window_width || 960;
  $("cfgWinH").value = bot.window_height || 540;
  $("cfgDisabledMods").value = (bot.disabled_mods || []).join(", ");
  $("cfgMuteSound").checked = Boolean(bot.mute_sound);
  $("cfgBgActive").checked = Boolean(bot.background_active);
  renderExtInterfacesList();
  renderBotSkin();
  refreshDelegation();
}

function renderExtInterfacesList() {
  const bot = getSelectedBot();
  const box = $("extIfaceList");
  if (!bot) return;
  const list = bot.external_interfaces || [];
  if (!list.length) {
    box.innerHTML = `<div class="placeholder">尚未添加外部模组 MCP 接口（例如 photon-mcp）</div>`;
    return;
  }
  box.innerHTML = "";
  list.forEach((item, idx) => {
    const div = document.createElement("div");
    div.className = "list-item";
    div.innerHTML = `
      <div class="list-item-main">
        <div class="list-item-title">${item.name}</div>
        <div class="list-item-sub">${item.url}</div>
      </div>
      <button class="btn btn-danger btn-xs">移除</button>
    `;
    div.querySelector("button").onclick = async () => {
      const next = list.filter((_, i) => i !== idx);
      await api(`/api/bots/${bot.id}`, "PUT", { external_interfaces: next });
      await refreshBots();
      renderExtInterfacesList();
      await refreshBotTools();
    };
    box.appendChild(div);
  });
}

// === Tool Calling & Telemetry ===
async function callTool(toolName, args = {}, silent = false) {
  const bot = getSelectedBot();
  if (!bot) return null;
  const res = await api(`/api/bots/${bot.id}/call/${toolName}`, "POST", args);
  if (!silent) {
    $("quickResultPre").textContent = JSON.stringify(res, null, 2);
  }
  return res;
}

async function refreshTelemetry() {
  const bot = getSelectedBot();
  if (!bot) return;
  const st = (bot.runtime && bot.runtime.status) || {};
  let player = {};
  if (bot.runtime && bot.runtime.bridgeOnline && st.inGame) {
    player = (await callTool("get_player_state", {}, true)) || {};
  }
  const pos = player.pos || st.pos;
  const posStr = pos ? `${pos.x}, ${pos.y}, ${pos.z}` : "-";
  const tiles = [
    ["游戏状态", st.inGame ? "在游戏中" : (bot.runtime?.running ? "菜单/加载中" : "未启动")],
    ["生命 / 饱食", player.health != null ? `${player.health}/${player.maxHealth} · 🍖${player.food}` : "-"],
    ["坐标 (X,Y,Z)", posStr],
    ["维度 / 群系", player.dimension ? `${player.dimension.split(":")[1] || player.dimension}` : "-"],
    ["当前界面", st.screen || (st.inGame ? "HUD" : "-")],
    ["接管后端", st.backend || bot.runtime?.effectiveAdapter || bot.adapter_mode],
  ];
  $("telemetryGrid").innerHTML = tiles.map(([k, v]) => `
    <div class="stat-tile">
      <div class="stat-label">${k}</div>
      <div class="stat-val">${v}</div>
    </div>
  `).join("");
}

async function captureScreenshot() {
  const res = await callTool("capture_screenshot", { maxWidth: 854, maxHeight: 480 }, true);
  const box = $("screenshotBox");
  if (res && res.ok && res.base64) {
    box.innerHTML = `<img src="data:image/png;base64,${res.base64}" alt="Live MC Screen" />`;
  } else {
    box.innerHTML = `<div class="placeholder">${(res && res.error) || "截屏失败（请先启动客户端）"}</div>`;
  }
}

async function refreshBotTools() {
  const bot = getSelectedBot();
  if (!bot) return;
  const data = await api(`/api/bots/${bot.id}/tools`);
  state.tools = data.tools || [];
  $("toolCountLabel").textContent = state.tools.length;
  const sel = $("mcpToolSelect");
  sel.innerHTML = "";
  state.tools.forEach((t) => {
    const opt = document.createElement("option");
    opt.value = t.name;
    opt.textContent = t.name;
    sel.appendChild(opt);
  });
  updateSelectedToolDesc();
}

function updateSelectedToolDesc() {
  const name = $("mcpToolSelect").value;
  const spec = state.tools.find((t) => t.name === name);
  if (!spec) return;
  $("mcpToolDesc").textContent = spec.description || "";
  const props = (spec.inputSchema && spec.inputSchema.properties) || {};
  const sample = {};
  Object.keys(props).forEach((k) => {
    const tp = props[k].type;
    sample[k] = tp === "integer" || tp === "number" ? 0 : tp === "boolean" ? false : "";
  });
  $("mcpToolArgs").value = JSON.stringify(sample, null, 2);
}

// === Mods & Registry Explorer ===
function renderStaticModsIfNeeded() {
  if (!state.installedMods.length) return;
  renderModsList(state.installedMods.map((m) => ({
    modId: m.mod_id,
    displayName: m.name,
    version: m.version,
    loader: m.loader,
    description: m.description,
    provides_mcp: m.provides_mcp,
    counts: m.lang_counts,
  })));
}

function renderModsList(mods) {
  const box = $("modListBox");
  if (!mods.length) {
    box.innerHTML = `<div class="placeholder">未检测到模组</div>`;
    return;
  }
  box.innerHTML = mods.map((m) => {
    const id = m.modId || m.mod_id || "unknown";
    const name = m.displayName || m.name || id;
    const mcpTag = m.provides_mcp ? `<span class="badge badge-online">MCP</span>` : "";
    const loaderTag = m.loader ? `<span class="badge">${m.loader}</span>` : "";
    return `
      <div class="list-item">
        <div class="list-item-main">
          <div class="list-item-title">${name} <code style="color:#93c5fd">(${id})</code> ${loaderTag} ${mcpTag}</div>
          <div class="list-item-sub">v${m.version || "?"} · ${(m.description || "").slice(0, 120)}</div>
        </div>
        <div class="row-gap">
          <button class="btn btn-secondary btn-xs" onclick="window._filterMod('${id}')">查注册项</button>
          <button class="btn btn-secondary btn-xs" onclick="window._inspectModSource('${id}')">🔬 源码</button>
        </div>
      </div>
    `;
  }).join("");
}

window._filterMod = (modId) => {
  $("regModIdInput").value = modId;
  $("modSrcModId").value = modId;
  queryRegistryUI();
};

window._inspectModSource = async (modId) => {
  $("modSrcModId").value = modId;
  $("modSourceOutputPre").textContent = `正在分析模组 JAR: ${modId} ...`;
  const res = await api("/api/mods/inspect", "POST", { modId, botId: state.selectedBotId, limit: 80 });
  $("modSourceOutputPre").textContent = JSON.stringify(res, null, 2);
};

async function refreshModsUI() {
  const res = await callTool("list_mods", {}, true);
  if (res && res.ok && Array.isArray(res.mods)) {
    renderModsList(res.mods);
    toast(`已读取 ${res.mods.length} 个模组 (${res.source || "live JVM"})`);
  }
}

async function queryRegistryUI() {
  const type = $("regTypeSelect").value;
  const modId = $("regModIdInput").value.trim();
  const query = $("regQueryInput").value.trim();
  const box = $("registryResultsBox");
  box.innerHTML = `<div class="placeholder">查询中...</div>`;

  if (type === "__keybindings") {
    const res = await callTool("list_keybindings", { query }, true);
    const list = (res && res.keybindings) || [];
    if (!list.length) {
      box.innerHTML = `<div class="placeholder">未找到按键绑定</div>`;
      return;
    }
    box.innerHTML = "";
    list.forEach((k) => {
      const keyName = k.name || k.id;
      const div = document.createElement("div");
      div.className = "list-item";
      div.innerHTML = `
        <div class="list-item-main">
          <div class="list-item-title">${keyName} ${k.isVanilla === false ? '<span class="badge badge-iterate">MOD</span>' : ""}</div>
          <div class="list-item-sub">${k.displayName || k.category || ""} · 按键: ${k.boundKey || k.keyCode || "-"}</div>
        </div>
        <button class="btn btn-primary btn-xs">触发</button>
      `;
      div.querySelector("button").onclick = async () => {
        const r = await callTool("trigger_keybind", { keyName, action: "click" }, true);
        toast(r && r.ok ? `已触发按键: ${keyName}` : `触发失败: ${r?.error}`);
      };
      box.appendChild(div);
    });
    return;
  }

  if (type === "__commands") {
    const res = await callTool("list_commands", { prefix: query }, true);
    const cmds = (res && res.commands) || [];
    if (!cmds.length) {
      box.innerHTML = `<div class="placeholder">${res?.error || "未找到指令（需进入世界后查询）"}</div>`;
      return;
    }
    box.innerHTML = cmds.map((c) => `
      <div class="list-item">
        <div class="list-item-main">
          <div class="list-item-title">${c.name}</div>
          <div class="list-item-sub">${(c.usages || []).slice(0, 3).join(" | ") || c.name}</div>
        </div>
      </div>
    `).join("");
    return;
  }

  const res = await callTool("query_registry", { registry: type, modId, query, limit: 150 }, true);
  if (!res || !res.ok) {
    box.innerHTML = `<div class="placeholder">${res?.error || "查询失败"}</div>`;
    return;
  }
  if (type === "list_registries") {
    const all = [...(res.builtinRegistries || []), ...(res.dynamicRegistries || [])];
    box.innerHTML = all.map((r) => `
      <div class="list-item">
        <div class="list-item-main">
          <div class="list-item-title">${r.id}</div>
          <div class="list-item-sub">source: ${r.source} · 条目数: ${r.size ?? "-"}</div>
        </div>
      </div>
    `).join("");
    return;
  }

  const entries = res.entries || [];
  if (!entries.length) {
    box.innerHTML = `<div class="placeholder">无匹配注册项</div>`;
    return;
  }
  box.innerHTML = entries.map((e) => `
    <div class="list-item">
      <div class="list-item-main">
        <div class="list-item-title">${e.id}</div>
        <div class="list-item-sub">${e.displayName || ""} ${e.class ? "· " + e.class : ""}</div>
      </div>
    </div>
  `).join("");
}

// === Self-Iteration & Skill Library ===
async function refreshIteration() {
  const bot = getSelectedBot();
  if (!bot) return;
  const data = await api(`/api/bots/${bot.id}/iteration`);
  if (!data.ok) return;
  const sess = data.session;

  const tl = $("iterTimeline");
  const hist = (sess.history || []).slice().reverse();
  if (!hist.length) {
    tl.innerHTML = `<div class="placeholder">尚未运行自我迭代（点击顶部“自我迭代模式”→“开始迭代”或“单步”）</div>`;
  } else {
    tl.innerHTML = hist.map((h) => `
      <div class="list-item">
        <div class="list-item-main">
          <div class="list-item-title">Step #${h.step} <span class="badge">${h.engine}</span></div>
          <div class="list-item-sub"><b>Plan:</b> ${h.plan || "-"}</div>
          <div class="list-item-sub"><b>Actions:</b> ${(h.actions || []).map((a) => `${a.tool}(${a.ok ? "ok" : "err"})`).join(", ") || "none"}</div>
          <div class="list-item-sub"><b>Reflect:</b> ${h.reflection || "-"}</div>
        </div>
      </div>
    `).join("");
  }

  const sBox = $("skillListBox");
  const skills = sess.skills || [];
  if (!skills.length) {
    sBox.innerHTML = `<div class="placeholder">技能库为空（可在代码执行页保存，或由自我迭代自动沉淀）</div>`;
  } else {
    sBox.innerHTML = "";
    skills.forEach((sk) => {
      const div = document.createElement("div");
      div.className = "list-item";
      div.innerHTML = `
        <div class="list-item-main">
          <div class="list-item-title">${sk.name} <span class="badge badge-info">${sk.language}</span></div>
          <div class="list-item-sub">${sk.description || ""}</div>
        </div>
        <div class="row-gap">
          <button class="btn btn-primary btn-xs btn-run-sk">运行</button>
          <button class="btn btn-secondary btn-xs btn-load-sk">编辑</button>
          <button class="btn btn-danger btn-xs btn-del-sk">删</button>
        </div>
      `;
      div.querySelector(".btn-run-sk").onclick = async () => {
        const tool = sk.language === "python" ? "execute_python" : "execute_code";
        const r = await callTool(tool, { code: sk.code }, true);
        $("codeOutputPre").textContent = JSON.stringify(r, null, 2);
        toast(`技能 ${sk.name} 执行${r?.ok ? "成功" : "失败"}`);
      };
      div.querySelector(".btn-load-sk").onclick = () => {
        $("codeLangSelect").value = sk.language === "python" ? "python" : "groovy";
        $("codeEditor").value = sk.code;
        $("skillNameInput").value = sk.name;
        switchTab("code");
      };
      div.querySelector(".btn-del-sk").onclick = async () => {
        await api(`/api/bots/${bot.id}/skills/${sk.name}`, "DELETE");
        await refreshIteration();
      };
      sBox.appendChild(div);
    });
  }

  $("iterMemoryPre").textContent = JSON.stringify(sess.memory || {}, null, 2);
}

async function refreshLogs() {
  const bot = getSelectedBot();
  if (!bot) return;
  const data = await api(`/api/bots/${bot.id}/logs?limit=160`);
  if (!data.ok) return;
  const lines = (data.logs || []).map((l) => `[${new Date(l.ts).toLocaleTimeString()}] [${l.stream}] ${l.text}`);
  $("logsPre").textContent = lines.length ? lines.join("\n") : "暂无日志（启动客户端后实时显示）";
}

function switchTab(tabName) {
  document.querySelectorAll("#mainTabs .tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
}

async function pollLoop() {
  await refreshBots();
  const activeTab = document.querySelector("#mainTabs .tab.active")?.dataset.tab;
  if (activeTab === "control") await refreshTelemetry();
  if (activeTab === "iterate") await refreshIteration();
  if (activeTab === "logs") await refreshLogs();
}

// === Event Bindings ===
function bindEvents() {
  // Tabs
  document.querySelectorAll("#mainTabs .tab").forEach((btn) => {
    btn.onclick = () => {
      switchTab(btn.dataset.tab);
      if (btn.dataset.tab === "logs") refreshLogs();
      if (btn.dataset.tab === "iterate") refreshIteration();
      if (btn.dataset.tab === "mods") refreshModsUI();
    };
  });

  // MC Directory Scan & Picker
  $("btnScanDir").onclick = async () => {
    const path = $("mcDirInput").value.trim();
    const res = await api("/api/config", "POST", { mc_game_dir: path });
    if (res.ok) {
      state.config = res.config;
      state.mcInfo = res.mcInfo;
      state.installedMods = res.installedMods || [];
      renderMcScanInfo(state.mcInfo, state.installedMods);
      toast(`已扫描目录：${state.mcInfo.loader} ${state.mcInfo.mc_version} (${state.installedMods.length} Mods)`);
    }
  };
  $("versionPicker").onchange = async (e) => {
    if (!e.target.value) return;
    $("mcDirInput").value = e.target.value;
    $("btnScanDir").click();
  };

  // Global / Per-bot Mode Switch (human_copilot | lazy_mcp | self_iterate)
  document.querySelectorAll("#modeSegmented .seg-btn").forEach((btn) => {
    btn.onclick = async () => {
      const mode = btn.dataset.mode;
      const bot = getSelectedBot();
      if (!bot) return;
      const patch = mode === "human_copilot"
        ? { mode, human_policy: "assist_merge", prevent_mouse_grab: false }
        : { mode, human_policy: "ai_full", prevent_mouse_grab: true, background_active: true };
      await api(`/api/bots/${bot.id}`, "PUT", patch);
      await api("/api/config", "POST", { global_mode: mode });
      await refreshBots();
      const label = mode === "self_iterate"
        ? "已切换为：🔄 自我迭代模式"
        : mode === "lazy_mcp"
          ? "已切换为：😴 懒控制模式（静默待机，仅按外部 Agent MCP 指令行动）"
          : "已切换为：🤝 真人介入模式";
      toast(label);
    };
  });

  // Lazy MCP Standby Strip Buttons
  $("btnLazyStandby").onclick = async () => {
    const res = await callTool("enter_standby", { reason: "manual_standby" }, true);
    await refreshBots();
    toast(res && res.ok ? "💤 已停止当前动作并进入安静待机" : "已发送待机指令");
  };
  $("btnLazyCopyMcp").onclick = () => $("btnQuickCopyMcp").click();

  // Human Co-pilot Policy Apply
  $("btnApplyModePolicy").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    await api(`/api/bots/${bot.id}`, "PUT", {
      mode: "human_copilot",
      human_policy: $("humanPolicySelect").value,
      human_yield_ms: Number($("humanYieldInput").value || 1500),
      prevent_mouse_grab: $("preventGrabCheck").checked,
    });
    await refreshBots();
    toast("已应用人机协同策略");
  };

  // Self-Iteration Controls
  $("iterEngineSelect").onchange = async (e) => {
    await api("/api/config", "POST", { llm: { engine: e.target.value } });
    toast(`迭代引擎已切换为: ${e.target.value}`);
  };
  $("btnIterStart").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    await api(`/api/bots/${bot.id}/iteration/start`, "POST", { goal: $("iterGoalInput").value });
    await refreshBots();
    await refreshIteration();
    toast("已启动 MCP 自我迭代循环");
  };
  $("btnIterStep").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    toast("正在执行单步 MCP 迭代...");
    await api(`/api/bots/${bot.id}/iteration/step`, "POST", {});
    await refreshIteration();
    toast("单步 MCP 迭代完成");
  };
  $("btnIterStop").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    await api(`/api/bots/${bot.id}/iteration/stop`, "POST", {});
    await refreshIteration();
    toast("已暂停自我迭代");
  };
  $("btnSaveLlm").onclick = async () => {
    await api("/api/config", "POST", {
      llm: {
        engine: $("iterEngineSelect").value,
        base_url: $("llmBaseUrl").value.trim(),
        model: $("llmModel").value.trim(),
        api_key: $("llmApiKey").value.trim(),
        max_steps: Number($("llmMaxSteps").value || 30),
        step_delay_sec: Number($("llmDelaySec").value || 3.0),
      },
    });
    toast("LLM 配置已保存");
  };
  $("btnRefreshIter").onclick = refreshIteration;

  // Fleet Controls
  $("btnAddBot").onclick = async () => {
    const res = await api("/api/bots", "POST", {});
    if (res.ok) {
      await refreshBots();
      selectBot(res.bot.id);
      toast(`已创建新 Bot: ${res.bot.id} (Port ${res.bot.port})`);
    }
  };
  $("btnLaunchAll").onclick = async () => {
    const res = await api("/api/fleet/launch-all", "POST", {});
    toast("已发送全部启动命令");
    await refreshBots();
  };
  $("btnStopAll").onclick = async () => {
    await api("/api/fleet/stop-all", "POST", {});
    toast("已停止全部 Bot");
    await refreshBots();
  };
  $("btnTileWindows").onclick = async () => {
    const res = await api("/api/fleet/tile-windows", "POST", {});
    toast(res.ok ? `已自动平铺 ${res.arranged.length} 个窗口` : (res.error || "无运行中窗口"));
  };

  // Selected Bot Controls
  $("btnLaunchBot").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    const res = await api(`/api/bots/${bot.id}/launch`, "POST", {});
    toast(res.ok ? `正在启动 ${bot.id} (PID ${res.pid}, ${res.effectiveAdapter})` : `启动失败: ${res.error}`);
    await refreshBots();
  };
  $("btnStopBot").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    await api(`/api/bots/${bot.id}/stop`, "POST", {});
    toast(`已停止 ${bot.id}`);
    await refreshBots();
  };
  $("btnFocusWin").onclick = () => callTool("focus_window", {}, true);
  $("btnDeleteBot").onclick = () => {
    const bot = getSelectedBot();
    if (!bot) return;
    handleTwoStepDelete(bot.id, `banner:${bot.id}`, $("btnDeleteBot"));
  };
  $("btnDeleteBotSettings").onclick = () => {
    const bot = getSelectedBot();
    if (!bot) return;
    handleTwoStepDelete(bot.id, `settings:${bot.id}`, $("btnDeleteBotSettings"));
  };

  // Endpoint selector & One-Click Copy buttons for AI Agents
  $("ifaceScopeSelect").onchange = updateEndpointPreview;
  $("mcpPresetSelect").onchange = (e) => setMcpPreset(e.target.value);
  document.querySelectorAll("#mcpPresetPills .pill").forEach((pill) => {
    pill.onclick = () => setMcpPreset(pill.dataset.preset);
  });
  $("btnCopyEndpoint").onclick = () => copyText($("selectedEndpointUrl").textContent, "已复制 MCP 接口 URL");
  const copyMcp = () => {
    const presetLabel = $("mcpPresetSelect").selectedOptions[0]?.textContent || "MCP 配置";
    copyText($("mcpConfigPreview").textContent, `✓ 已一键复制：${presetLabel}`);
  };
  $("btnCopyMcpJson").onclick = copyMcp;
  $("btnCopyMcpConfig2").onclick = copyMcp;
  $("btnQuickCopyMcp").onclick = () => {
    const bot = getSelectedBot();
    if (bot) {
      $("ifaceScopeSelect").value = bot.id;
      updateEndpointPreview();
    }
    copyMcp();
  };

  // Quick Player Control Tab
  $("btnRefreshState").onclick = refreshTelemetry;
  $("btnConnectServer").onclick = () => callTool("connect_server", { address: $("serverAddrInput").value.trim() });
  $("btnDisconnect").onclick = () => callTool("disconnect", {});
  $("btnOpenLanOffline").onclick = async () => {
    const res = await callTool("open_lan", { onlineMode: false, allowCommands: true, gameMode: "survival", port: 0 });
    if (res && res.ok && res.address) {
      $("serverAddrInput").value = res.address;
      copyText(res.address, `✓ 已开放离线局域网 ${res.address}（已复制，其他离线 Bot 可直接加入）`);
    } else {
      toast(`开放局域网失败: ${res?.error || "请先进入单人世界"}`);
    }
  };
  $("btnSendChat").onclick = async () => {
    const msg = $("chatInput").value.trim();
    if (!msg) return;
    await callTool("send_chat", { message: msg });
    $("chatInput").value = "";
  };
  document.querySelectorAll(".pad-btn").forEach((btn) => {
    btn.onclick = () => {
      const [strafe, forward, jump] = btn.dataset.move.split(",").map(Number);
      callTool("set_movement", { forward, strafe, jump: Boolean(jump), durationTicks: 15 });
    };
  });
  $("btnActJump").onclick = () => callTool("set_movement", { forward: 0, strafe: 0, jump: true, durationTicks: 8 });
  $("btnActAttack").onclick = () => callTool("attack", {});
  $("btnActUse").onclick = () => callTool("use_item", { hand: "MAIN_HAND", holdTicks: 2 });
  $("btnActInv").onclick = () => callTool("trigger_keybind", { keyName: "key.inventory", action: "click" });
  $("btnActRespawn").onclick = () => callTool("respawn", {});
  $("btnActStop").onclick = () => callTool("stop_movement", {});
  $("btnCaptureShot").onclick = captureScreenshot;
  $("autoShotCheck").onchange = (e) => {
    clearInterval(state.autoShotTimer);
    if (e.target.checked) {
      captureScreenshot();
      state.autoShotTimer = setInterval(captureScreenshot, 2500);
    }
  };
  $("btnScanEntities").onclick = () => callTool("get_nearby_entities", { radius: 24 });

  // Groovy / Python Code Studio
  $("codeTemplateSelect").onchange = (e) => {
    const key = e.target.value;
    if (!key || !CODE_TEMPLATES[key]) return;
    $("codeLangSelect").value = key.startsWith("python") ? "python" : "groovy";
    $("codeEditor").value = CODE_TEMPLATES[key];
  };
  $("btnRunCode").onclick = async () => {
    const lang = $("codeLangSelect").value;
    const code = $("codeEditor").value;
    $("codeOutputPre").textContent = "执行中...";
    const res = await callTool(lang === "python" ? "execute_python" : "execute_code", { code }, true);
    $("codeOutputPre").textContent = JSON.stringify(res, null, 2);
  };
  $("btnSaveSkill").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    const name = $("skillNameInput").value.trim() || `skill_${Date.now()}`;
    await api(`/api/bots/${bot.id}/skills`, "POST", {
      name,
      language: $("codeLangSelect").value,
      description: "Saved from Code Studio",
      code: $("codeEditor").value,
    });
    toast(`已保存技能: ${name}`);
    await refreshIteration();
  };
  $("btnListHooks").onclick = async () => {
    const res = await callTool("manage_hooks", { action: "list" }, true);
    $("codeOutputPre").textContent = JSON.stringify(res, null, 2);
  };

  // Mod & Registry Explorer
  $("btnRefreshMods").onclick = refreshModsUI;
  $("btnQueryReg").onclick = queryRegistryUI;
  $("btnInspectModJar").onclick = async () => {
    const modId = $("modSrcModId").value.trim();
    const classFilter = $("modSrcQuery").value.trim();
    if (!modId) return toast("请先填入 modId 或点击左侧模组的「源码」按钮");
    $("modSourceOutputPre").textContent = "正在分析模组 JAR 结构...";
    const res = await api("/api/mods/inspect", "POST", { modId, classFilter, botId: state.selectedBotId });
    $("modSourceOutputPre").textContent = JSON.stringify(res, null, 2);
  };
  $("btnSearchModClasses").onclick = async () => {
    const modId = $("modSrcModId").value.trim();
    const query = $("modSrcQuery").value.trim();
    if (!query) return toast("请输入搜索关键词（类名或字符串常量）");
    $("modSourceOutputPre").textContent = "正在扫描类名与字节码常量池...";
    const res = await api("/api/mods/search-classes", "POST", { modId, query, botId: state.selectedBotId });
    $("modSourceOutputPre").textContent = JSON.stringify(res, null, 2);
  };
  $("btnDecompileClass").onclick = async () => {
    const modId = $("modSrcModId").value.trim();
    const className = $("modSrcQuery").value.trim();
    if (!className) return toast("请输入完整类名或简短类名（如 GunbaiItem）");
    $("modSourceOutputPre").textContent = "正在反编译 Java 源码（首次使用将自动准备 CFR 反编译器并缓存）...";
    const res = await api("/api/mods/decompile", "POST", { modId, className, botId: state.selectedBotId });
    if (res.ok && res.source) {
      $("modSourceOutputPre").textContent = `// [${res.backend}] ${res.className} (cached=${res.cached})\n\n${res.source}`;
    } else {
      $("modSourceOutputPre").textContent = JSON.stringify(res, null, 2);
    }
  };
  $("btnExplainModFeature").onclick = async () => {
    const modId = $("modSrcModId").value.trim();
    const query = $("modSrcQuery").value.trim();
    if (!query) return toast("请输入要理解用法的物品名、中文名、技能或关键词");
    $("modSourceOutputPre").textContent = "正在汇总翻译/Tooltip/配方/按键并反编译核心逻辑类...";
    const res = await api("/api/mods/explain", "POST", { modId, query, botId: state.selectedBotId, decompileTopClasses: true });
    $("modSourceOutputPre").textContent = JSON.stringify(res, null, 2);
  };

  // MCP Debugger & External Interface Federation
  $("mcpToolSelect").onchange = updateSelectedToolDesc;
  $("btnInvokeTool").onclick = async () => {
    const toolName = $("mcpToolSelect").value;
    let args = {};
    try {
      args = JSON.parse($("mcpToolArgs").value || "{}");
    } catch (e) {
      toast("JSON 参数格式错误");
      return;
    }
    $("mcpToolResultPre").textContent = "调用中...";
    const res = await callTool(toolName, args, true);
    $("mcpToolResultPre").textContent = JSON.stringify(res, null, 2);
  };
  $("btnAddExtIface").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    const name = $("extNameInput").value.trim();
    const url = $("extUrlInput").value.trim();
    if (!name || !url) return toast("请输入名称和 MCP URL");
    const next = [...(bot.external_interfaces || []), { name, url }];
    await api(`/api/bots/${bot.id}`, "PUT", { external_interfaces: next });
    $("extNameInput").value = "";
    $("extUrlInput").value = "";
    await refreshBots();
    renderExtInterfacesList();
    await refreshBotTools();
    toast(`已添加外部接口: ${name}`);
  };
  $("btnProbeExt").onclick = async () => {
    const res = await callTool("list_external_interfaces", {}, true);
    $("mcpToolResultPre").textContent = JSON.stringify(res, null, 2);
  };

  // Bot Instance Settings Save (with Auth & Account binding)
  $("btnSaveBotCfg").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    const disabled = $("cfgDisabledMods").value.split(",").map((s) => s.trim()).filter(Boolean);
    const authType = $("cfgAuthType").value;
    const accountId = $("cfgAccountSelect").value;
    let username = $("cfgUsername").value.trim();
    if (authType === "microsoft" && accountId) {
      const acc = state.accounts.find((a) => a.id === accountId);
      if (acc) username = acc.username;
    }
    await api(`/api/bots/${bot.id}`, "PUT", {
      name: $("cfgBotName").value.trim(),
      auth_type: authType,
      account_id: authType === "microsoft" ? accountId : "",
      username,
      port: Number($("cfgPort").value || 25580),
      adapter_mode: $("cfgAdapterMode").value,
      server_address: $("cfgServerAddr").value.trim(),
      mc_game_dir: $("cfgGameDirOverride").value.trim(),
      ram_mb: Number($("cfgRamMb").value || 3072),
      window_width: Number($("cfgWinW").value || 960),
      window_height: Number($("cfgWinH").value || 540),
      disabled_mods: disabled,
      mute_sound: $("cfgMuteSound").checked,
      background_active: $("cfgBgActive").checked,
    });
    await refreshBots();
    populateBotSettingsForm();
    toast("Bot 实例配置已保存");
  };

  // Skin Controls
  $("skinFileInput").onchange = (e) => {
    const bot = getSelectedBot();
    const file = e.target.files?.[0];
    if (!bot || !file) return;
    const reader = new FileReader();
    reader.onload = async () => {
      const res = await api(`/api/bots/${bot.id}/skin/upload`, "POST", {
        base64: reader.result,
        model: $("skinModelSelect").value,
      });
      if (res.ok) {
        await refreshBots();
        renderBotSkin();
        toast(`✓ 已为 ${bot.name} 设置自定义皮肤 (${res.width}x${res.height})`);
      } else {
        toast(`皮肤上传失败: ${res.error}`);
      }
      e.target.value = "";
    };
    reader.readAsDataURL(file);
  };
  $("skinModelSelect").onchange = async (e) => {
    const bot = getSelectedBot();
    if (!bot) return;
    await api(`/api/bots/${bot.id}/skin/model`, "PUT", { model: e.target.value });
    await refreshBots();
    renderBotSkin();
    toast(`皮肤臂型已切换为: ${e.target.value}`);
  };
  $("btnFetchMojangSkin").onclick = async () => {
    const bot = getSelectedBot();
    const uname = $("skinMojangNameInput").value.trim();
    if (!bot || !uname) return toast("请输入正版玩家 ID");
    toast(`正在从 Mojang 拉取 ${uname} 的皮肤...`);
    const res = await api(`/api/bots/${bot.id}/skin/fetch-mojang`, "POST", { username: uname });
    if (res.ok) {
      await refreshBots();
      renderBotSkin();
      toast(`✓ 已拉取并应用 ${uname} 的皮肤 (${res.model})`);
    } else {
      toast(`拉取失败: ${res.error}`);
    }
  };
  $("btnClearSkin").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    await api(`/api/bots/${bot.id}/skin`, "DELETE");
    await refreshBots();
    renderBotSkin();
    toast("已恢复默认皮肤");
  };

  // Microsoft Auth Controls
  $("btnRefreshAccounts").onclick = refreshAccounts;
  $("btnOpenMsLogin").onclick = () => {
    if (!state.officialLoginUrl) return toast("请先刷新账号配置");
    window.open(state.officialLoginUrl, "_blank");
    toast("已打开微软登录页，登录后请复制浏览器地址栏网址并粘贴到下方");
  };
  $("btnCopyMsLoginUrl").onclick = () => copyText(state.officialLoginUrl, "已复制微软官方登录链接");
  $("btnCompleteMsLogin").onclick = async () => {
    const codeOrUrl = $("msCodeOrUrlInput").value.trim();
    if (!codeOrUrl) return toast("请粘贴登录跳转后的网址或授权码");
    toast("正在完成 Xbox / Minecraft 正版鉴权...");
    const res = await api("/api/auth/official/complete", "POST", { codeOrUrl });
    if (res.ok) {
      $("msCodeOrUrlInput").value = "";
      await refreshAccounts();
      toast(`✓ 正版账号登录成功: ${res.account.username}`);
    } else {
      toast(`正版登录失败: ${res.error}`);
    }
  };

  // Sub-Agent / RL Delegation Controls
  $("btnRefreshDelegation").onclick = refreshDelegation;
  $("btnCopyDelegateUrl").onclick = () => copyText($("delegateProxyUrl").textContent, "已复制子代理受限 MCP 地址");
  $("btnStartDelegationUi").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    const res = await api(`/api/bots/${bot.id}/delegation/start`, "POST", {
      delegateName: $("delNameInput").value.trim() || "rl_trainer",
      delegateType: $("delTypeSelect").value,
      mode: $("delModeSelect").value || null,
      stepIntervalMs: Number($("delIntervalInput").value || 250),
      endpointUrl: $("delEndpointInput").value.trim(),
      pythonCode: $("delPyCodeInput").value,
    });
    if (res.ok) {
      await refreshBots();
      await refreshDelegation();
      toast(`✓ 已交接控制权给子代理: ${res.delegation.delegateName}`);
    } else {
      toast(`交接失败: ${res.error}`);
    }
  };
  const doRevoke = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    await api(`/api/bots/${bot.id}/delegation/revoke`, "POST", { stopMovement: true, switchMode: "lazy_mcp" });
    await refreshBots();
    await refreshDelegation();
    toast("⛔ 已吊销子代理并收回主控制权（回到懒控制待机）");
  };
  $("btnRevokeDelegationUi").onclick = doRevoke;
  $("btnDelegateRevoke").onclick = doRevoke;
  $("btnDelegatePause").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    await api(`/api/bots/${bot.id}/delegation/command`, "POST", { command: "pause" });
    await refreshBots();
    toast("⏸ 已暂停子代理执行");
  };
  $("btnDelegateResume").onclick = async () => {
    const bot = getSelectedBot();
    if (!bot) return;
    await api(`/api/bots/${bot.id}/delegation/command`, "POST", { command: "resume" });
    await refreshBots();
    toast("▶ 已恢复子代理执行");
  };

  $("btnRefreshLogs").onclick = refreshLogs;
}

init();
