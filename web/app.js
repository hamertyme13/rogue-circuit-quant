const currency = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
});

const percent = new Intl.NumberFormat("en-US", {
  style: "percent",
  maximumFractionDigits: 2,
});

const metricLabels = [
  ["Tracked deposits", "deposits", "money"],
  ["Tracked withdrawals", "withdrawals", "money"],
  ["Tracked capital", "net_deposits", "money"],
];

let currentState = null;
let toastTimer = null;
const workspaceViews = ["portfolio", "markets", "paper", "readiness", "diagnostics"];

function activateWorkspace(view, focus = false) {
  if (!workspaceViews.includes(view)) return;
  document.body.dataset.activeView = view;
  document.querySelectorAll(".workspace-tab").forEach((tab) => {
    const active = tab.dataset.tab === view;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    if (active && focus) tab.focus();
  });
  sessionStorage.setItem("circuit_alpha_workspace", view);
}

function bindWorkspaceTabs() {
  document.querySelectorAll("[data-view]").forEach((node) => {
    if (node.classList.contains("workspace-view")) return;
    document.getElementById(`view-${node.dataset.view}`).appendChild(node);
  });
  document.querySelectorAll(".workspace-tab").forEach((tab) => {
    tab.addEventListener("click", () => activateWorkspace(tab.dataset.tab));
    tab.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const current = workspaceViews.indexOf(tab.dataset.tab);
      const next = event.key === "Home" ? 0 : event.key === "End" ? workspaceViews.length - 1
        : (current + (event.key === "ArrowRight" ? 1 : -1) + workspaceViews.length) % workspaceViews.length;
      activateWorkspace(workspaceViews[next], true);
    });
  });
  activateWorkspace(sessionStorage.getItem("circuit_alpha_workspace") || "portfolio");
}

async function request(path, options = {}) {
  const token = localStorage.getItem("circuit_alpha_token") || "";
  const headers = {
    "Content-Type": "application/json",
    ...(token ? { "X-Rogue-Token": token } : {}),
    ...(options.headers || {}),
  };
  const response = await fetch(path, {
    ...options,
    headers,
  });
  const data = await response.json();

  if (response.status === 401) {
    const entered = window.prompt("Circuit Alpha access token");
    if (entered) {
      localStorage.setItem("circuit_alpha_token", entered);
      return request(path, options);
    }
  }

  if (!response.ok) {
    throw new Error(data.error || "Request failed.");
  }

  return data;
}

async function loadState() {
  setStatus("Refreshing", "working");
  render(await request("/api/state"));
  setStatus("Ready", "success");
}

async function post(path, payload = {}) {
  setStatus("Working", "working");
  const data = await request(path, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  render(data);
  setStatus(data.message || "Ready", "success");

  return data;
}

function render(state) {
  currentState = state;
  renderMetrics(state.summary);
  renderAccountValues(state);
  renderPortfolioAttention(state);
  renderService(state);
  renderSystem(state);
  renderExecutionSafety(state.execution_safety, state.live_readiness, state.live_execution_telemetry || [], state.live_risk_decisions || [], state.live_equity_history || {}, state.live_equity_window || {});
  renderEquitySchedule(state.equity_schedule || {});
  renderDailySchedule(state.daily_schedule || {});
  renderPaperRuntime(state.paper_runtime || {});
  document.getElementById("bot-symbols").textContent = state.service.symbols.join(", ");
  renderWorkflow(state);
  renderServiceHealth(state.service);
  renderControls(state.controls);
  renderAllocation(state.allocation || {});
  renderChart("value-chart", state.chart_data?.equity_curve || state.snapshots);
  renderChart("paper-value-chart", [...(state.paper_snapshots || [])].reverse(), "#20cce5");
  renderRows("transactions-table", state.transactions, [
    ["type"],
    ["amount", money],
    ["note"],
    ["created_at", shortDate],
  ]);
  renderRows("trades-table", state.trades, [
    ["symbol"],
    ["side"],
    ["quantity", number],
    ["price", money],
    ["pnl", money],
    ["strategy_version_hash", (value) => value ? value.slice(0, 12) : "Unversioned"],
  ]);
  renderRows("decisions-table", state.decisions, [
    ["symbol"],
    ["action"],
    ["confidence", decimal],
    ["executed", yesNo],
    ["reason"],
  ]);
  renderRows("strategies-table", state.strategies, [
    ["symbol"],
    ["strategy"],
    ["score", decimal],
    ["net_profit", money],
    ["win_rate", ratio],
    ["drawdown", ratio],
    ["trades"],
  ]);
  renderRows("strategy-versions-table", state.strategy_versions || [], [
    ["name"],
    ["model_version"],
    ["version_hash", (value) => value.slice(0, 12)],
    ["stage"],
    ["closed_paper_trades"],
    ["paper_realized_pnl", money],
    ["resolved_shadow_samples"],
    ["created_at", shortDate],
  ]);
  const walkForwardSelect = document.getElementById("walk-forward-symbol");
  const selectedMarket = walkForwardSelect.value;
  walkForwardSelect.replaceChildren();
  (state.service.symbols || []).filter((symbol) => symbol.endsWith("/USD")).forEach((symbol) => {
    const option = document.createElement("option");
    option.value = symbol;
    option.textContent = symbol;
    walkForwardSelect.appendChild(option);
  });
  if ([...walkForwardSelect.options].some((option) => option.value === selectedMarket)) {
    walkForwardSelect.value = selectedMarket;
  }
  document.getElementById("walk-forward-button").disabled = !walkForwardSelect.options.length;
  const walkForwardReports = state.walk_forward_reports || [];
  renderRows("walk-forward-table", walkForwardReports.map((item) => ({
    symbol: item.symbol,
    window: `${shortDate(item.report.data_start)} - ${shortDate(item.report.data_end)}`,
    folds: item.report.summary.evaluated_folds,
    trades: item.report.summary.closed_trades,
    average: item.report.summary.mean_test_return_fraction,
    drawdown: item.report.summary.worst_test_drawdown_fraction,
    status: item.report.status,
  })), [
    ["symbol"], ["window"], ["folds"], ["trades"],
    ["average", (value) => value == null ? "Inconclusive" : ratio(value)],
    ["drawdown", (value) => value == null ? "Inconclusive" : ratio(value)],
    ["status"],
  ]);
  const latestWalkForward = walkForwardReports[0]?.report;
  document.getElementById("walk-forward-detail").textContent = latestWalkForward
    ? `${latestWalkForward.symbol} | ${latestWalkForward.folds.map((fold) => `Fold ${fold.fold}: ${fold.status}, ${fold.version_hash?.slice(0, 10) || "no version"}`).join(" | ")} | No promotion granted`
    : "No validation recorded.";
  renderRows("alerts-table", state.alerts, [
    ["level"],
    ["message"],
    ["source"],
    ["created_at", shortDate],
  ]);
  renderRows("audit-table", state.audit_log, [
    ["action"],
    ["detail"],
    ["source"],
    ["created_at", shortDate],
  ]);
  renderRows("paper-live-table", state.paper_live, [
    ["symbol"],
    ["paper_action"],
    ["live_action"],
    ["paper_price", money],
    ["difference", money],
    ["reason"],
  ]);
  renderRows("shadow-table", state.shadow_observations || [], [
    ["symbol"],
    ["action"],
    ["entry_price", money],
    ["exit_price", (value) => value == null ? "Pending" : money(value)],
    ["valid", yesNo],
    ["net_return", (value) => value == null ? "Pending" : ratio(value)],
  ]);
  renderRows("market-health-table", state.market_health || [], [
    ["symbol"],
    ["status"],
    ["samples"],
    ["win_rate", ratio],
    ["average_shadow_return", ratio],
    ["paper_pnl", money],
  ]);
  renderRows("live-candidates-table", state.live_candidates || [], [
    ["symbol"],
    ["eligible", yesNo],
    ["health_status"],
    ["resolved_samples"],
    ["valid_rate", ratio],
    ["profitable_rate", ratio],
    ["average_net_return", ratio],
  ]);
  renderRows("opportunities-table", state.market_opportunities || [], [
    ["rank"],
    ["symbol"],
    ["action"],
    ["confidence", ratio],
    ["score", decimal],
    ["net_profit", money],
    ["win_rate", ratio],
    ["drawdown", ratio],
  ]);
}

function renderMetrics(summary) {
  document.getElementById("metrics").innerHTML = metricLabels
    .map(([label, key, kind]) => {
      const value = kind === "percent"
        ? percent.format(summary[key])
        : currency.format(summary[key]);
      return `<article class="metric-card"><span>${label}</span><strong>${value}</strong></article>`;
    })
    .join("");
}

function renderAccountValues(state) {
  const latestKraken = state.snapshots?.[0];
  document.getElementById("kraken-account-value").textContent = latestKraken
    ? money(latestKraken.total_value) : "Unavailable";
  document.getElementById("kraken-account-updated").textContent = latestKraken
    ? `Last synced ${shortDate(latestKraken.timestamp)}` : "No Kraken snapshot recorded";
  const paper = state.allocation || {};
  document.getElementById("paper-account-value").textContent = Number.isFinite(paper.equity)
    ? money(paper.equity) : "Unavailable";
  document.getElementById("paper-account-updated").textContent = state.paper_runtime?.updated_at
    ? `Saved ${shortDate(state.paper_runtime.updated_at)}` : "Current simulation; no saved session yet";
}

function renderPortfolioAttention(state) {
  const line = document.getElementById("portfolio-attention");
  const text = document.getElementById("portfolio-attention-text");
  const action = document.getElementById("portfolio-attention-action");
  if (state.service.emergency_stop) {
    text.textContent = "Emergency stop is active.";
    line.dataset.tone = "error";
    action.dataset.target = "readiness";
  } else if (state.service.consecutive_errors) {
    text.textContent = "The paper bot has recent errors.";
    line.dataset.tone = "error";
    action.dataset.target = "paper";
  } else if (!state.credential_status.kraken_configured) {
    text.textContent = "Kraken is not connected.";
    line.dataset.tone = "warning";
    action.dataset.target = "readiness";
  } else if (!state.snapshots?.length) {
    text.textContent = "Kraken account value has not been synced.";
    line.dataset.tone = "warning";
    action.dataset.target = "sync";
  } else {
    text.textContent = state.service.running
      ? "Paper bot running. Kraken and paper values remain separate."
      : "Paper bot stopped. Kraken and paper values remain separate.";
    line.dataset.tone = "neutral";
    action.dataset.target = "";
  }
  action.hidden = !action.dataset.target;
  action.textContent = action.dataset.target === "sync" ? "Sync balance" : "Review";
}

function renderService(state) {
  const status = state.service.emergency_stop
    ? "Emergency stop active"
    : state.service.running
      ? "Bot running"
      : "Bot stopped";
  document.getElementById("service-status").textContent = status;
  document.getElementById("service-status").dataset.tone = state.service.emergency_stop
    ? "error" : state.service.running ? "success" : "neutral";
  document.getElementById("automation-status").textContent = status;
}

function renderWorkflow(state) {
  const opportunities = state.market_opportunities || [];
  const hasCredentials = state.credential_status.kraken_configured;
  const hasSelection = state.service.symbols.length > 0;

  document.getElementById("connection-step").dataset.ready = hasCredentials ? "true" : "false";
  document.getElementById("scan-step").dataset.ready = opportunities.length ? "true" : "false";
  document.getElementById("selection-step").dataset.ready = hasSelection ? "true" : "false";
  document.getElementById("automation-step").dataset.ready = state.service.running ? "true" : "false";
  document.getElementById("market-count").textContent = opportunities.length
    ? `${opportunities.length} markets ranked`
    : "No ranking yet";
}

function renderExecutionSafety(safety, readiness, telemetry, riskDecisions, equityHistory, equityWindow) {
  const permissions = safety.permissions || {};
  const modeSelect = document.getElementById("execution-mode");
  modeSelect.value = safety.mode || "paper";
  modeSelect.querySelector('option[value="limited_live"]').disabled = !readiness.ready;
  document.getElementById("permission-status").textContent = permissions.message || "Not checked";
  const journal = safety.live_order_journal || {};
  document.getElementById("live-order-journal-detail").textContent = journal.attempts
    ? `${journal.attempts} live order attempt(s); ${journal.uncertain || 0} pending or uncertain; ${journal.resolved_no_fill || 0} resolved with no fill.`
    : "No live order attempts recorded.";
  const reviewSelect = document.getElementById("review-live-order");
  const selectedOrder = reviewSelect.value;
  const reviewable = journal.reviewable || [];
  reviewSelect.replaceChildren();
  reviewable.forEach((order) => {
    const option = document.createElement("option");
    option.value = order.client_order_id;
    option.textContent = `${order.symbol} | ${order.client_order_id} | ${order.status}`;
    reviewSelect.appendChild(option);
  });
  if (reviewable.some((order) => order.client_order_id === selectedOrder)) {
    reviewSelect.value = selectedOrder;
  }
  reviewSelect.disabled = !reviewable.length;
  document.getElementById("resolve-canceled-order-button").disabled = !reviewable.length;
  const checks = journal.latest_checks || [];
  document.getElementById("live-order-check-detail").textContent = checks.length
    ? checks.map((check) => `${check.client_order_id}: ${check.exchange_status || "unknown"}, filled ${check.filled ?? "unknown"}, fills ${check.fills_verified ? "matched" : "unverified"}, balance ${check.base_balance ?? "unavailable"}, movement ${check.balance_delta ?? "no baseline"} (${check.movement_consistent ? "consistent" : "unconfirmed"}); ${check.reason} (checked ${shortDate(check.checked_at)})`).join(" | ")
    : "No order check run yet.";
  const latestExecution = telemetry[0];
  const duration = (value) => value == null ? "unavailable" : `${value} ms`;
  document.getElementById("live-execution-telemetry-detail").textContent = latestExecution
    ? `${latestExecution.symbol} ${latestExecution.side.toUpperCase()} | Validation to submit: ${duration(latestExecution.validation_to_submit_ms)} | Submit to acknowledgment: ${duration(latestExecution.submit_to_ack_ms)} | Recorded fills: ${latestExecution.filled_quantity} | Status: ${latestExecution.journal_status}`
    : "No live execution telemetry recorded.";
  const latestRisk = riskDecisions[0];
  document.getElementById("live-risk-decision-detail").textContent = latestRisk
    ? `${latestRisk.symbol} ${latestRisk.side.toUpperCase()} | ${latestRisk.allowed ? "Allowed" : "Blocked"} | Requested ${money(latestRisk.requested_notional)} | ${latestRisk.reasons.length ? latestRisk.reasons.join(" ") : "All recorded risk limits passed."}`
    : "No live risk decision recorded.";
  const adjustedChange = equityHistory.cash_flow_adjusted_change_usd;
  const observedChange = adjustedChange == null
    ? "Change unavailable" : `Observed cash-flow-adjusted change ${money(adjustedChange)}`;
  const sampledRisk = equityWindow.coverage_complete
    ? `Observed baseline ${money(equityWindow.daily_loss_baseline_usd)}, peak ${money(equityWindow.drawdown_peak_baseline_usd)} | Sampled 24h loss ${equityWindow.sampled_daily_loss_percent.toFixed(2)}%, drawdown ${equityWindow.sampled_drawdown_percent.toFixed(2)}%`
    : (equityWindow.reasons || []).join(" ");
  const authorityBlockers = (equityWindow.authority_blockers || ["Live risk is not authoritative."]).join(" ");
  document.getElementById("live-equity-history-detail").textContent = equityHistory.check_count
    ? `${equityHistory.check_count} Kraken equity check(s) | Latest ${money(equityHistory.latest_equity_usd)} | ${observedChange} | ${sampledRisk} | ${authorityBlockers} Live risk locked`
    : "No Kraken equity checks recorded.";
  document.getElementById("automation-status").textContent = safety.mode === "shadow"
    ? "Shadow mode"
    : safety.mode === "limited_live"
      ? "Limited live"
      : "Paper mode";

  const previews = Object.values(safety.order_previews || {});
  const preview = previews.at(-1);
  document.getElementById("order-preview-detail").textContent = preview
    ? `${preview.symbol} ${preview.side.toUpperCase()} | ${money(preview.notional)} notional | ${money(preview.estimated_fee)} fee | ${money(preview.estimated_slippage)} slippage | ${preview.valid ? "VALID" : preview.reasons.join(" ")}`
    : "No shadow order preview yet.";
}

function renderEquitySchedule(schedule) {
  document.getElementById("auto-equity-enabled").checked = Boolean(schedule.enabled);
  document.getElementById("auto-equity-detail").textContent = schedule.enabled
    ? `Read-only checks on; ${schedule.last_result || "waiting"} Live risk remains locked.`
    : "Automatic checks are off.";
}

function renderServiceHealth(service) {
  document.getElementById("service-cycles").textContent = service.cycles_completed || 0;
  document.getElementById("service-errors").textContent = service.errors_total || 0;
  const detail = document.getElementById("service-detail");

  if (service.consecutive_errors) {
    detail.textContent = `Retrying after error: ${service.last_error || "Unknown error"}`;
    detail.dataset.tone = "error";
  } else if (service.last_success_at) {
    detail.textContent = `Last completed run: ${shortDate(service.last_success_at)}`;
    detail.dataset.tone = "success";
  } else {
    detail.textContent = service.running ? "First cycle is running." : "Waiting to start.";
    detail.dataset.tone = "idle";
  }
}

function renderSystem(state) {
  document.getElementById("deployment-mode").textContent = state.deployment_mode.name;
  document.getElementById("auth-mode").textContent = state.auth.required
    ? "Token required"
    : "Local open";
  document.getElementById("credential-mode").textContent = state.credential_status.kraken_configured
    ? "Kraken vault ready"
    : "Vault empty";
  document.getElementById("notification-mode").textContent = state.notification_channels.length
    ? state.notification_channels.join(", ")
    : "No channels";
  renderTargetAsset(state.target_asset);
  renderLiveReadiness(state.live_readiness);
}

function renderTargetAsset(target) {
  const ready = target.ready_for_live
    ? "Live ready"
    : target.ready_for_paper
      ? "Paper ready"
      : "Locked";

  document.getElementById("target-mode").textContent = `${target.asset} ${ready}`;
  document.getElementById("target-asset-symbol").textContent = target.symbol;
  document.getElementById("target-asset-balance").textContent = number(target.balance);
  document.getElementById("target-asset-value").textContent = money(target.estimated_usd);
  document.getElementById("target-asset-ready").textContent = ready;
}

function renderLiveReadiness(readiness) {
  const validation = readiness.paper_validation || {};
  const buys = readiness.paper_signal_diagnostics || {};
  const shadow = readiness.shadow_validation || {};
  const label = readiness.ready ? "Ready" : "Locked";

  document.getElementById("live-gate-mode").textContent = label;
  document.getElementById("live-gate-mode").dataset.tone = readiness.ready ? "success" : "warning";
  document.getElementById("paper-cycles").textContent = validation.cycles || 0;
  document.getElementById("paper-closed-trades").textContent = validation.closed_trades || 0;
  document.getElementById("paper-growth").textContent = ratio(validation.growth_percent || 0);
  document.getElementById("paper-drawdown").textContent = ratio(validation.max_drawdown || 0);
  document.getElementById("shadow-samples").textContent = shadow.resolved_samples || 0;
  document.getElementById("shadow-valid-rate").textContent = ratio(shadow.valid_rate || 0);
  document.getElementById("shadow-profit-rate").textContent = ratio(shadow.profitable_rate || 0);
  document.getElementById("shadow-net-return").textContent = ratio(shadow.average_net_return || 0);
  document.getElementById("shadow-evidence-detail").textContent =
    `${shadow.resolved_samples || 0} current-strategy outcomes; ${shadow.legacy_samples || 0} older or other-version outcomes excluded from live readiness.`;
  document.getElementById("live-gate-message").textContent = readiness.ready
    ? "Live readiness criteria passed; final order checks still apply."
    : `Live trading locked · ${readiness.reasons?.length || 0} requirements outstanding.`;
  document.getElementById("live-gate-message").dataset.ready = readiness.ready ? "true" : "false";
  renderReadinessChecklist(readiness.check_groups || {});
  document.getElementById("paper-buy-gate-detail").textContent =
    `Buy gate (new qualified runs): ${buys.buy_signals || 0} BUY, ${buys.confident_buy_signals || 0} confident, ${buys.backtest_profit_gate_buys || 0} meet profit threshold, ${buys.qualified_win_rate_buys || 0} meet win-rate threshold, ${buys.opportunity_events || 0} opportunities total.`;
}

function renderReadinessChecklist(groups) {
  const list = document.getElementById("readiness-checklist");
  const expanded = new Set(
    [...list.querySelectorAll(".readiness-group details[open]")]
      .map((detail) => detail.closest(".readiness-group").dataset.group)
  );
  list.replaceChildren();
  const ordered = ["Account", "Strategy", "Risk history", "Deployment"];
  const next = ordered.flatMap((name) => groups[name] || [])[0];
  document.getElementById("readiness-next-step").textContent = next
    ? `Next review: ${next}` : "No listed blockers; review the account check before any live action.";
  ordered.forEach((name) => {
    const reasons = groups[name] || [];
    const section = document.createElement("section");
    section.className = "readiness-group";
    section.dataset.group = name;
    section.dataset.status = reasons.length ? "blocked" : "clear";
    const header = document.createElement("div");
    header.className = "readiness-group-header";
    const title = document.createElement("strong");
    title.textContent = name;
    const count = document.createElement("span");
    count.textContent = reasons.length ? `${reasons.length} blocker(s)` : "No listed blockers";
    header.append(title, count);
    section.appendChild(header);
    if (reasons.length) {
      const detail = document.createElement("details");
      detail.open = expanded.has(name);
      const summary = document.createElement("summary");
      summary.textContent = "View requirements";
      const items = document.createElement("ul");
      reasons.forEach((reason) => {
        const item = document.createElement("li");
        item.textContent = reason;
        items.appendChild(item);
      });
      detail.append(summary, items);
      section.appendChild(detail);
    }
    list.appendChild(section);
  });
}

function renderControls(controls) {
  document.getElementById("max-order").value = controls.max_order_notional;
  document.getElementById("min-confidence").value = controls.min_signal_confidence;
  document.getElementById("loop-seconds").value = controls.loop_seconds;
}

function renderAllocation(allocation) {
  document.getElementById("allocation-open").textContent = `${allocation.open_positions || 0} / ${allocation.max_open_positions || 3}`;
  document.getElementById("allocation-invested").textContent = money(allocation.invested || 0);
  document.getElementById("allocation-exposure").textContent = ratio(allocation.exposure || 0);
  document.getElementById("allocation-reserve").textContent = ratio(allocation.min_cash_reserve || 0);
  document.getElementById("max-open-positions").value = allocation.max_open_positions || 3;
  document.getElementById("max-portfolio-exposure").value = Number(allocation.max_portfolio_exposure || 0.30) * 100;
  document.getElementById("max-asset-exposure").value = Number(allocation.max_asset_exposure || 0.10) * 100;
  document.getElementById("min-cash-reserve").value = Number(allocation.min_cash_reserve || 0.20) * 100;
}

function renderDailySchedule(schedule) {
  document.getElementById("daily-enabled").checked = Boolean(schedule.enabled);
  document.getElementById("daily-time").value = schedule.time || "09:00";
  document.getElementById("daily-cycles").value = schedule.cycles || 12;
  document.getElementById("daily-auto-scan").checked = schedule.auto_scan !== false;
  document.getElementById("daily-scan-limit").value = schedule.scan_limit || 8;
  document.getElementById("daily-active-limit").value = schedule.active_limit || 3;
  document.getElementById("daily-auto-shadow").checked = schedule.auto_shadow !== false;
  document.getElementById("daily-shadow-cycles").value = schedule.shadow_cycles || 3;
  document.getElementById("daily-schedule-detail").textContent = schedule.enabled
    ? `Next session: ${shortDate(schedule.next_run)} | ${schedule.cycles} paper cycles${schedule.auto_shadow === false ? "" : ` + ${schedule.shadow_cycles || 3} no-order shadow cycles`}. ${schedule.last_result || ""}`
    : "Schedule is off. Enable it to collect paper evidence every day.";
}

function renderPaperRuntime(runtime) {
  document.getElementById("paper-runtime-detail").textContent = runtime.restored
    ? `Paper history saved | ${runtime.cycles || 0} qualified cycles | ${runtime.unverified_cycles || 0} unverified runs | ${runtime.legacy_cycles || 0} legacy cycles | ${runtime.open_positions || 0} open | ${runtime.closed_trades || 0} closed`
    : "Paper history will be saved after the next completed paper cycle.";
}

function renderChart(canvasId, snapshots, strokeColor = "#39ff88") {
  const canvas = document.getElementById(canvasId);
  const ctx = canvas.getContext("2d");
  const width = canvas.width;
  const height = canvas.height;
  const padding = 44;

  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = "#101522";
  ctx.fillRect(0, 0, width, height);

  ctx.strokeStyle = "rgba(25, 230, 255, 0.16)";
  ctx.lineWidth = 1;
  for (let x = padding; x < width; x += 56) {
    ctx.beginPath();
    ctx.moveTo(x, padding);
    ctx.lineTo(x, height - padding);
    ctx.stroke();
  }
  for (let y = padding; y < height; y += 44) {
    ctx.beginPath();
    ctx.moveTo(padding, y);
    ctx.lineTo(width - padding, y);
    ctx.stroke();
  }

  if (!snapshots.length) {
    ctx.fillStyle = "#94a3b8";
    ctx.font = "16px Arial";
    ctx.textAlign = "center";
    ctx.fillText(canvasId === "value-chart" ? "Sync Kraken to start the chart." : "Run a paper session to start the chart.", width / 2, height / 2);
    return;
  }

  const values = snapshots.map((snapshot) => snapshot.total_value ?? snapshot.value);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = Math.max(max - min, 1);

  const points = values.map((value, index) => {
    const x = padding + (index / Math.max(values.length - 1, 1)) * (width - padding * 2);
    const y = height - padding - ((value - min) / range) * (height - padding * 2);
    return [x, y];
  });

  ctx.beginPath();
  points.forEach(([x, y], index) => {
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.lineTo(points.at(-1)[0], height - padding);
  ctx.lineTo(points[0][0], height - padding);
  ctx.closePath();
  ctx.fillStyle = canvasId === "value-chart" ? "rgba(57, 255, 136, 0.12)" : "rgba(32, 204, 229, 0.12)";
  ctx.fill();

  ctx.beginPath();
  points.forEach(([x, y], index) => {
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = strokeColor;
  ctx.lineWidth = 3;
  ctx.stroke();

  ctx.fillStyle = "#94a3b8";
  ctx.font = "12px Courier New";
  ctx.textAlign = "left";
  ctx.fillText(currency.format(max), padding, 24);
  ctx.fillText(currency.format(min), padding, height - 14);
}

function renderRows(id, rows, columns) {
  const body = document.getElementById(id);
  body.innerHTML = rows.length
    ? rows.map((row) => {
      const cells = columns.map(([key, formatter]) => {
        const value = formatter ? formatter(row[key]) : row[key];
        return `<td>${escapeHtml(value ?? "")}</td>`;
      }).join("");
      return `<tr>${cells}</tr>`;
    }).join("")
    : `<tr><td colspan="${columns.length}">No records yet.</td></tr>`;
}

function money(value) {
  return currency.format(Number(value || 0));
}

function number(value) {
  return Number(value || 0).toFixed(8);
}

function decimal(value) {
  return Number(value || 0).toFixed(2);
}

function ratio(value) {
  return percent.format(Number(value || 0));
}

function yesNo(value) {
  return value ? "yes" : "no";
}

function shortDate(value) {
  return String(value || "").slice(0, 19).replace("T", " ");
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function setStatus(message, tone = "info") {
  const line = document.getElementById("status-line");
  line.textContent = message;
  line.dataset.tone = tone;
}

function showToast(message, tone = "info") {
  const toast = document.getElementById("toast");
  toast.textContent = message;
  toast.dataset.tone = tone;
  toast.classList.add("visible");

  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => {
    toast.classList.remove("visible");
  }, 2600);
}

function amountPayload(amountId, noteId = null) {
  return {
    amount: document.getElementById(amountId).value,
    note: noteId ? document.getElementById(noteId).value : "",
  };
}

function settingsPayload() {
  return {
    max_order_notional: document.getElementById("max-order").value,
    min_signal_confidence: document.getElementById("min-confidence").value,
    loop_seconds: document.getElementById("loop-seconds").value,
    max_open_positions: document.getElementById("max-open-positions").value,
    max_portfolio_exposure: Number(document.getElementById("max-portfolio-exposure").value) / 100,
    max_asset_exposure: Number(document.getElementById("max-asset-exposure").value) / 100,
    min_cash_reserve: Number(document.getElementById("min-cash-reserve").value) / 100,
  };
}

function dailySchedulePayload() {
  return {
    enabled: document.getElementById("daily-enabled").checked,
    time: document.getElementById("daily-time").value,
    cycles: document.getElementById("daily-cycles").value,
    auto_scan: document.getElementById("daily-auto-scan").checked,
    scan_limit: document.getElementById("daily-scan-limit").value,
    active_limit: document.getElementById("daily-active-limit").value,
    auto_shadow: document.getElementById("daily-auto-shadow").checked,
    shadow_cycles: document.getElementById("daily-shadow-cycles").value,
  };
}

function scanPayload() {
  return {
    scan_limit: document.getElementById("scan-limit").value,
    active_limit: document.getElementById("active-limit").value,
  };
}

function modePayload() {
  const mode = document.getElementById("execution-mode").value;
  return {
    mode,
    confirmation: mode === "limited_live"
      ? window.prompt("Type ENABLE LIMITED LIVE to confirm") || ""
      : "",
  };
}

function credentialsPayload() {
  return {
    api_key: document.getElementById("kraken-api-key").value,
    api_secret: document.getElementById("kraken-api-secret").value,
  };
}

async function saveCredentials() {
  const data = await post("/api/credentials/kraken", credentialsPayload());
  document.getElementById("kraken-api-key").value = "";
  document.getElementById("kraken-api-secret").value = "";
  return data;
}

async function runAction(button, busyLabel, task) {
  if (button.disabled) return;

  const originalLabel = button.dataset.label || button.textContent;
  const result = actionResultFor(button);
  button.dataset.label = originalLabel;
  button.disabled = true;
  button.textContent = busyLabel;
  button.classList.add("is-loading");
  button.classList.remove("is-success", "is-error");
  button.setAttribute("aria-busy", "true");
  if (result) {
    result.textContent = `${busyLabel}...`;
    result.dataset.tone = "info";
  }

  try {
    const data = await task();
    button.classList.remove("is-loading");
    button.classList.add("is-success");
    showToast(data?.message || "Action completed.", "success");
    if (result) {
      result.textContent = `${originalLabel}: ${data?.message || "Completed."}`;
      result.dataset.tone = "success";
    }
  } catch (error) {
    button.classList.remove("is-loading");
    button.classList.add("is-error");
    setStatus(error.message, "error");
    showToast(error.message, "error");
    if (result) {
      result.textContent = `${originalLabel}: ${error.message}`;
      result.dataset.tone = "error";
    }
  } finally {
    button.removeAttribute("aria-busy");
    window.setTimeout(() => {
      button.disabled = false;
      button.textContent = originalLabel;
      button.classList.remove("is-loading");
    }, 350);
    window.setTimeout(() => {
      button.classList.remove("is-success", "is-error");
    }, 1400);
  }
}

function actionResultFor(button) {
  if (["refresh-button", "check-live-account-button", "check-live-equity-button", "check-live-orders-button"].includes(button.id)) return null;
  const known = {
    "kraken-snapshot-button": "kraken-snapshot-result",
    "scan-markets-button": "scan-markets-result",
  };
  if (known[button.id]) return document.getElementById(known[button.id]);
  const parent = button.closest(".button-row") || button;
  let result = [...parent.parentElement.children].find(
    (node) => node.classList.contains("action-result") && node.dataset.actionFor === button.id,
  );
  if (!result) {
    result = document.createElement("p");
    result.className = "action-result";
    result.dataset.actionFor = button.id;
    result.setAttribute("role", "status");
    result.setAttribute("aria-live", "polite");
    parent.insertAdjacentElement("afterend", result);
  }
  return result;
}

function bindAction(id, busyLabel, task) {
  const button = document.getElementById(id);
  button.addEventListener("click", () => runAction(button, busyLabel, task));
}

function bindPressFeedback() {
  document.querySelectorAll(".button").forEach((button) => {
    button.addEventListener("pointerdown", () => {
      if (!button.disabled) button.classList.add("is-pressed");
    });
    ["pointerup", "pointercancel", "pointerleave", "blur"].forEach((event) => {
      button.addEventListener(event, () => {
        button.classList.remove("is-pressed");
      });
    });
  });
}

function ensureToast() {
  if (document.getElementById("toast")) return;

  const toast = document.createElement("div");
  toast.id = "toast";
  toast.className = "toast";
  toast.setAttribute("role", "status");
  toast.setAttribute("aria-live", "polite");
  document.body.appendChild(toast);
}

function bindActions() {
  bindPressFeedback();
  document.getElementById("portfolio-attention-action").addEventListener("click", (event) => {
    const target = event.currentTarget.dataset.target;
    if (target === "sync") document.getElementById("kraken-snapshot-button").click();
    else activateWorkspace(target, true);
  });
  bindAction("refresh-button", "Refreshing", loadState);
  bindAction("deposit-button", "Adding", () => post("/api/deposits", amountPayload("ledger-amount", "ledger-note")));
  bindAction("withdraw-button", "Withdrawing", () => post("/api/withdrawals", amountPayload("ledger-amount", "ledger-note")));
  bindAction("kraken-snapshot-button", "Checking", () => post("/api/snapshots/kraken"));
  bindAction("run-cycle-button", "Running", () => post("/api/trading/run-once"));
  bindAction("start-bot-button", "Starting", () => post("/api/bot/start"));
  bindAction("stop-bot-button", "Stopping", () => post("/api/bot/stop"));
  bindAction("emergency-button", "Stopping", () => post("/api/emergency-stop"));
  bindAction("resume-button", "Resuming", () => post("/api/resume"));
  bindAction("save-settings-button", "Saving", () => post("/api/settings", settingsPayload()));
  bindAction("save-schedule-button", "Saving", () => post("/api/schedule/daily-paper", dailySchedulePayload()));
  bindAction("save-credentials-button", "Encrypting", saveCredentials);
  bindAction("check-kraken-button", "Checking", () => post("/api/kraken/check"));
  bindAction("check-live-account-button", "Checking", async () => {
    const detailNode = document.getElementById("live-account-check-detail");
    detailNode.textContent = "Checking Kraken account and live-trading requirements...";
    detailNode.dataset.tone = "info";
    try {
      const { account_check: check } = await request("/api/kraken/check-live-account", {
        method: "POST", body: "{}",
      });
      detailNode.textContent = [
        `Permissions ${check.permissions_checked ? (check.permissions_safe ? "verified" : "unsafe") : "unverified"}`,
        `Account ${check.account_stable ? "verified" : "unverified"}`,
        check.account_stable ? `Equity ${money(check.equity_usd)}; free USD ${money(check.free_cash_usd)}` : null,
        `${check.reasons.length} live-trading blocker(s)`,
      ].filter(Boolean).join(" | ");
      detailNode.dataset.tone = check.account_stable ? "success" : "error";
      renderReadinessChecklist(check.check_groups || {});
      setStatus("Read-only account check complete; live trading remains locked", "info");
      return { message: "Read-only account check complete; no order submitted." };
    } catch (error) {
      detailNode.textContent = error.message;
      detailNode.dataset.tone = "error";
      throw error;
    }
  });
  bindAction("check-live-orders-button", "Checking", async () => {
    const detail = document.getElementById("live-order-check-detail");
    detail.textContent = "Checking Kraken orders...";
    try {
      const result = await request("/api/kraken/reconcile-orders", { method: "POST", body: "{}" });
      detail.textContent = result.orders.length
        ? result.orders.map((order) => `${order.symbol} ${order.side}: ${order.exchange_status || "unknown"}, filled ${order.filled ?? "unknown"}, fills ${order.fills_verified ? "matched" : "unverified"}, balance ${order.base_balance ?? "unavailable"}, movement ${order.balance_delta ?? "no baseline"} (${order.movement_consistent ? "consistent" : "unconfirmed"}); ${order.reason}`).join(" | ")
        : "No live order attempts to check.";
      detail.dataset.tone = "success";
      setStatus(result.message, "success");
      return result;
    } catch (error) {
      detail.textContent = error.message;
      detail.dataset.tone = "error";
      throw error;
    }
  });
  bindAction("check-live-equity-button", "Checking", async () => {
    const result = document.getElementById("live-equity-check-result");
    result.textContent = "Reading Kraken balances and ledger history...";
    result.dataset.tone = "info";
    try {
      const data = await post("/api/kraken/check-equity-history");
      result.textContent = `Equity check recorded. ${data.live_equity_history.check_count} checkpoint(s); live risk remains locked.`;
      result.dataset.tone = "success";
      return data;
    } catch (error) {
      result.textContent = error.message;
      result.dataset.tone = "error";
      throw error;
    }
  });
  document.getElementById("auto-equity-enabled").addEventListener("change", async (event) => {
    const enabled = event.target.checked;
    const detail = document.getElementById("auto-equity-detail");
    try {
      await post("/api/kraken/auto-equity", { enabled });
    } catch (error) {
      event.target.checked = !enabled;
      detail.textContent = error.message;
      detail.dataset.tone = "error";
      setStatus(error.message, "error");
      showToast(error.message, "error");
    }
  });
  bindAction("resolve-canceled-order-button", "Reviewing", () => {
    const clientOrderId = document.getElementById("review-live-order").value;
    if (!clientOrderId || !window.confirm("Check Kraken now and resolve this order only if it is canceled or expired with zero fills?")) return;
    return post("/api/kraken/resolve-canceled-order", { client_order_id: clientOrderId });
  });
  bindAction("use-target-button", "Switching", () => post("/api/kraken/use-target"));
  bindAction("scan-markets-button", "Analyzing", () => post("/api/markets/scan", scanPayload()));
  bindAction("walk-forward-button", "Validating", () => post("/api/research/walk-forward", {
    symbol: document.getElementById("walk-forward-symbol").value,
  }));
  bindAction("save-mode-button", "Applying", () => post("/api/trading/mode", modePayload()));
}

window.addEventListener("DOMContentLoaded", () => {
  ensureToast();
  bindWorkspaceTabs();
  bindActions();
  loadState().catch((error) => {
    setStatus(error.message, "error");
    showToast(error.message, "error");
  });
});
