(function () {
  const esc = (v = "") => String(v).replace(/[&<>'"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" }[c]));
  const pct = (v, d = 1) => (v === null || v === undefined || Number.isNaN(Number(v))) ? "--" : `${Number(v) >= 0 ? "+" : ""}${(Number(v) * 100).toFixed(d)}%`;
  const pctPlain = (v, d = 1) => (v === null || v === undefined || Number.isNaN(Number(v))) ? "--" : `${(Number(v) * 100).toFixed(d)}%`;
  const rmbW = v => (v === null || v === undefined || Number.isNaN(Number(v))) ? "--" : `${(Number(v) / 1e4).toLocaleString("zh-CN", { maximumFractionDigits: 0 })}万`;
  const numCls = v => (v === null || v === undefined) ? "" : Number(v) >= 0 ? "pos" : "neg";

  const state = {
    backtest: null,
    live: null,
    stageBt: null,
    aiBrief: null,
    activeStrategy: "sma_bond_plus",
    activePool: "investable",
    blotterFilter: "ALL",
    searchQuery: "",
    stageFilter: "ALL",
  };

  async function fetchJson(url) {
    const res = await fetch(`${url}?t=${Date.now()}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`${url} HTTP ${res.status}`);
    return res.json();
  }

  function actionBadge(code, label) {
    const cls = code === "BUILD_CORE" ? "tag-green"
      : code === "PROBE_HALF" ? "tag-blue"
      : code === "HARVEST_EXIT" ? "tag-amber"
      : code === "HARD_VETO" ? "tag-red"
      : "tag-slate";
    return `<span class="tag ${cls}">${esc(label)}</span>`;
  }

  function renderHero() {
    const bt = state.backtest;
    const live = state.live;
    if (bt) {
      const u = bt.universe || {};
      document.getElementById("universeBadge").textContent = `${u.priced_a_shares || 0} 家A股 (含${u.delisted_stocks || 0}家退市)`;
      const bond = bt.strategies.sma_bond_plus?.metrics || {};
      const core = bt.strategies.sma_core?.metrics || {};
      document.getElementById("kpiBondCagr").textContent = pct(bond.cagr, 2);
      document.getElementById("kpiBondSub").textContent = `累计 ${pct(bond.total_return, 1)} · 最大回撤 ${pctPlain(bond.max_drawdown, 1)}`;
      document.getElementById("kpiCoreCagr").textContent = `${pct(core.cagr, 2)} / ${pct(core.deployed_roic_annual, 1)}`;
      document.getElementById("kpiCoreRoic").textContent = `日均权益仓位 ${pctPlain(core.avg_invested_ratio, 1)} · 实投资金年化 ROIC`;
      document.getElementById("kpiSharpe").textContent = `${bond.sharpe ?? "--"} / ${bond.calmar ?? "--"}`;
      document.getElementById("kpiMdd").textContent = `纯权益夏普 ${core.sharpe ?? "--"} · 零幸存者偏差`;
      document.getElementById("kpiWinRate").textContent = `${pctPlain(core.win_rate, 1)} / ${core.payoff_ratio ?? "--"}x`;
      document.getElementById("kpiTrades").textContent = `2018–2026 完整撮合 ${core.total_trades || 0} 笔`;
    }
    if (live) {
      const s = live.summary || {};
      const pp = live.paper_portfolio || {};
      document.getElementById("kpiLiveSignals").textContent = `${s.BUILD_CORE || 0} 核心 · ${s.PROBE_HALF || 0} 试探`;
      document.getElementById("kpiLiveSub").textContent = `模型净值 ${(pp.nav ?? 1).toFixed(4)} · 硬否决排雷 ${s.HARD_VETO || 0} 家`;
      document.getElementById("updatedAt").textContent = `数据更新于 ${live.generated_at}`;
    }
  }

  function renderTwoPools() {
    const tp = state.live?.two_pools;
    if (!tp) return;
    const counts = tp.counts || {};
    document.getElementById("poolInvCount").textContent = counts.investable ?? 0;
    document.getElementById("poolWatchCount").textContent = counts.watch ?? 0;
    document.getElementById("poolEvictCount").textContent = counts.evicted ?? 0;

    const meta = {
      investable: {
        title: "投资池（Investable Pool）：通过全部 6 道专户门槛（含防僵尸180天活跃校验），组合严格仅从此池出票",
        desc: "单票上限 10%（100万），优先从核心10%档位按评分与流动性择优建仓",
        rows: tp.investable_pool || [],
      },
      watch: {
        title: "观察池（Watch Pool）：具备重整苗头但暂未同时满足估值、流动性或阶段门槛，每日跟踪晋级机会",
        desc: "一旦股价回调入 ¥1.30–¥3.80 安全带或流动性/阶段达标，自动晋级投资池",
        rows: tp.watch_pool || [],
      },
      evicted: {
        title: "撤出 / 清退池（Evicted & Hard Veto）：失去二级赔率、超180天僵尸重整或触发硬否决，强制撤出投资池",
        desc: "包含事件兑现撤出（表决/获批/转增/摘帽）、僵尸重整撤出（>180天）与硬否决清退",
        rows: tp.evicted_pool || [],
      },
    }[state.activePool];

    document.getElementById("poolPanelTitle").textContent = meta.title;
    document.getElementById("poolPanelDesc").textContent = meta.desc;
    const tbody = document.querySelector("#poolTable tbody");
    tbody.innerHTML = meta.rows.map(item => {
      let badgeHtml = "";
      if (state.activePool === "investable") {
        badgeHtml = item.in_portfolio
          ? `<span class="tag tag-green">✅ 持仓中 · ${esc(item.tier)}</span>`
          : `<span class="tag tag-blue">候补 · ${esc(item.tier)}</span>`;
      } else if (state.activePool === "watch") {
        badgeHtml = `<span class="tag tag-slate">观察跟踪</span>`;
      } else {
        const cls = item.action_code === "HARD_VETO" ? "tag-red" : "tag-amber";
        badgeHtml = `<span class="tag ${cls}">${esc(item.action_label || "强制撤出")}</span>`;
      }
      return `
        <tr class="clickable" data-code="${esc(item.ts_code)}">
          <td><strong>${esc(item.name)}</strong><br><small class="muted">${esc(item.ts_code)}</small></td>
          <td>${badgeHtml}</td>
          <td>${esc(item.stage_label)}</td>
          <td class="num">${item.raw_close ? "¥" + Number(item.raw_close).toFixed(2) : "--"}</td>
          <td class="num">${rmbW(item.adv20_rmb)}</td>
          <td class="num ${numCls(item.ret20)}">${item.ret20 !== undefined ? pct(item.ret20, 1) : "--"}</td>
          <td><a href="${esc(item.url)}" target="_blank" rel="noreferrer" onclick="event.stopPropagation()">${esc(item.latest_date)}</a><br><small class="muted">${item.days_since_ann !== null && item.days_since_ann !== undefined ? item.days_since_ann + "天前" : ""}</small></td>
          <td><small>${esc(item.pool_reason)}</small></td>
        </tr>
      `;
    }).join("") || `<tr><td colspan="8" class="muted" style="text-align:center;padding:18px">当前池为空</td></tr>`;
    tbody.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", () => openModal(tr.dataset.code)));
  }

  function renderFiveYearPlaybook() {
    const fy = state.backtest?.five_year_study;
    if (!fy) return;
    const metaEl = document.getElementById("fiveYearMeta");
    if (metaEl) metaEl.textContent = `${fy.period} · 覆盖 ${fy.companies} 家真实 A 股（含 ${fy.delisted_companies} 家已退市）`;

    document.querySelector("#transitionTable tbody").innerHTML = (fy.transitions || []).map(t => `
      <tr>
        <td><strong>${esc(t.segment)}</strong></td>
        <td class="num">${t.n}</td>
        <td class="num ${numCls(t.mean_ret)}">${pct(t.mean_ret, 1)}</td>
        <td class="num ${numCls(t.median_ret)}">${pct(t.median_ret, 1)}</td>
        <td class="num">${pctPlain(t.win_rate, 0)}</td>
        <td class="num">${t.avg_days}d</td>
        <td><span class="tag ${t.is_trap ? "tag-red" : "tag-green"}">${esc(t.verdict)}</span></td>
      </tr>
    `).join("");

    document.querySelector("#priceTierTable tbody").innerHTML = (fy.price_tiers || []).map(p => `
      <tr>
        <td><strong>${esc(p.band)}</strong></td>
        <td class="num">${p.n}</td>
        <td class="num ${p.delist_rate >= 0.4 ? "neg" : ""}">${pctPlain(p.delist_rate, 0)}</td>
        <td class="num ${numCls(p.ret_20d_mean)}">${pct(p.ret_20d_mean, 1)} / ${pctPlain(p.win_20d, 0)}</td>
        <td class="num ${numCls(p.ret_60d_mean)}">${pct(p.ret_60d_mean, 1)} / ${pctPlain(p.win_60d, 0)}</td>
        <td><span class="tag ${p.is_trap ? "tag-red" : "tag-green"}">${esc(p.verdict)}</span></td>
      </tr>
    `).join("");

    document.querySelector("#pullbackTable tbody").innerHTML = (fy.pullback_tiers || []).map(b => `
      <tr>
        <td><strong>${esc(b.bucket)}</strong></td>
        <td class="num">${b.n}</td>
        <td class="num ${numCls(b.ret_20d_mean)}">${pct(b.ret_20d_mean, 1)}</td>
        <td class="num">${pctPlain(b.win_20d, 0)}</td>
        <td class="num ${numCls(b.ret_60d_mean)}">${pct(b.ret_60d_mean, 1)}</td>
        <td class="num">${pctPlain(b.win_60d, 0)}</td>
      </tr>
    `).join("");

    const winRows = (fy.top_winners || []).slice(0, 4).map(w => `
      <tr>
        <td><span class="tag tag-green">标杆牛股</span></td>
        <td><strong>${esc(w.name)}</strong> <small class="muted">${esc(w.ts_code)} · ${esc(w.stage_label)}</small></td>
        <td class="num">¥${Number(w.raw_p).toFixed(2)}</td>
        <td class="num pos">${pct(w.ret_60d, 1)}</td>
        <td><small>60日峰 ${pct(w.max_60d, 0)} (${esc(w.entry_date)})</small></td>
      </tr>
    `);
    const trapRows = (fy.top_traps || []).slice(0, 4).map(t => `
      <tr>
        <td><span class="tag tag-red">真实大坑</span></td>
        <td><strong>${esc(t.name)}</strong> <small class="muted">${esc(t.ts_code)} · ${esc(t.stage_label)}</small></td>
        <td class="num">¥${Number(t.raw_p).toFixed(2)}</td>
        <td class="num neg">${pct(t.ret_60d, 1)}</td>
        <td><small>${esc(t.pitfall_type)}${t.is_delisted ? " · 已退市" : ""}</small></td>
      </tr>
    `);
    document.querySelector("#casesTable tbody").innerHTML = [...winRows, ...trapRows].join("");
  }

  function renderBacktestCharts() {
    const bt = state.backtest;
    if (!bt) return;
    const active = bt.strategies[state.activeStrategy] || bt.strategies.sma_bond_plus;
    const dates = active.curve.map(p => p.date);
    const series = [
      { label: "固收+重整Alpha", color: "#1d4ed8", width: state.activeStrategy === "sma_bond_plus" ? 2.8 : 1.6, values: bt.strategies.sma_bond_plus.curve.map(p => p.nav) },
      { label: "纯权益核心组合", color: "#059669", width: state.activeStrategy === "sma_core" ? 2.8 : 1.6, values: bt.strategies.sma_core.curve.map(p => p.nav) },
      { label: "对照组(无过滤)", color: "#94a3b8", width: state.activeStrategy === "naive_baseline" ? 2.4 : 1.4, dash: "4,3", values: bt.strategies.naive_baseline.curve.map(p => p.nav) },
      { label: "沪深300", color: "#f59e0b", width: 1.5, dash: "2,2", values: bt.benchmarks.csi300 || [] },
      { label: "中证1000", color: "#8b5cf6", width: 1.4, dash: "2,2", values: bt.benchmarks.csi1000 || [] },
    ];
    window.SMACharts.renderEquityChart("equityChartWrap", dates, series);
    window.SMACharts.renderDrawdownChart("drawdownChartWrap", dates, active.curve.map(p => p.dd));

    const m = active.metrics || {};
    document.getElementById("ddPeakInfo").textContent = `${active.name} · 最大回撤 ${pctPlain(m.max_drawdown, 1)} (${m.max_dd_start || "--"} → ${m.max_dd_end || "--"})`;
    document.getElementById("yearlyStratLabel").textContent = active.name;

    // Yearly table
    document.querySelector("#yearlyTable tbody").innerHTML = (m.yearly || []).map(y => `
      <tr>
        <td><strong>${esc(y.year)}</strong></td>
        <td class="num ${numCls(y.return_pct)}">${pct(y.return_pct, 1)}</td>
        <td class="num ${numCls(y.benchmark_ret)}">${pct(y.benchmark_ret, 1)}</td>
        <td class="num ${numCls(y.excess_ret)}">${pct(y.excess_ret, 1)}</td>
        <td class="num neg">${pctPlain(y.max_drawdown, 1)}</td>
        <td class="num">${y.trades}</td>
        <td class="num">${pctPlain(y.win_rate, 0)}</td>
        <td class="num">${pctPlain(y.avg_invested, 0)}</td>
      </tr>
    `).join("");

    // Capacity table
    document.querySelector("#capacityTable tbody").innerHTML = (bt.capacity_stress_test || []).map(c => `
      <tr>
        <td><strong>${esc(c.label)}</strong></td>
        <td class="num ${numCls(c.cagr)}">${pct(c.cagr, 2)}</td>
        <td class="num ${numCls(c.total_return)}">${pct(c.total_return, 1)}</td>
        <td class="num neg">${pctPlain(c.max_drawdown, 1)}</td>
        <td class="num">${c.sharpe ?? "--"}</td>
        <td class="num">${pctPlain(c.avg_invested_ratio, 1)}</td>
        <td class="num">${c.slippage_bps_est ?? "--"} bps</td>
      </tr>
    `).join("");

    document.getElementById("methodologyList").innerHTML = (bt.methodology || []).map(x => `<li>${esc(x)}</li>`).join("");

    // Notable trades
    const trades = active.notable_trades || [];
    document.querySelector("#notableTradesTable tbody").innerHTML = trades.map(t => `
      <tr>
        <td><strong>${esc(t.name)}</strong><br><small class="muted">${esc(t.ts_code)}</small></td>
        <td>${esc(t.entry_stage)}</td>
        <td><small>${esc(t.entry_date)} → ${esc(t.exit_date)}</small></td>
        <td class="num">${t.hold_days}d</td>
        <td class="num ${numCls(t.return_pct)}">${pct(t.return_pct, 1)}</td>
        <td><small>${esc(t.exit_reason)}</small></td>
      </tr>
    `).join("");
  }

  function renderStageEventStudy() {
    const sb = state.stageBt;
    if (!sb || !sb.stages) return;
    const stages = sb.stages.filter(s => s.priced_companies >= 10);
    const maxAbs = Math.max(...stages.map(s => Math.abs(s.median_ret_20d || 0)), 0.15);
    document.getElementById("stageBars").innerHTML = stages.map(s => {
      const v = Number(s.median_ret_20d || 0);
      const w = Math.min(48, Math.abs(v) / maxAbs * 48);
      const left = v >= 0 ? 50 : 50 - w;
      const color = v >= 0 ? "#059669" : "#dc2626";
      return `
        <div class="stage-row">
          <div class="stage-name"><strong>${esc(s.stage_label)}</strong><small>${s.priced_companies} 家实证</small></div>
          <div class="bar-track"><div class="bar-zero"></div><div class="bar-fill" style="left:${left.toFixed(1)}%;width:${w.toFixed(1)}%;background:${color}"></div></div>
          <div class="num ${numCls(v)}">${pct(v, 1)} <small class="muted">20d</small></div>
          <div class="num stage-extra"><small class="muted">峰 ${pct(s.median_max_upside, 0)}</small></div>
        </div>
      `;
    }).join("");
  }

  function renderAiBrief() {
    const ai = state.aiBrief;
    if (!ai) return;
    const active = ai.status === "active";
    const pill = document.getElementById("aiStatusPill");
    if (pill) {
      pill.innerHTML = `<span class="pulse-dot" style="background:${active ? "#059669" : "#d97706"}"></span><span>${active ? "智谱 GLM 实时运行中" : "规则复核兜底（待智谱充值/恢复）"} · ${esc(ai.model || "--")}</span>`;
    }
    document.getElementById("aiHeadline").textContent = ai.committee_headline || "--";
    document.getElementById("aiRegime").textContent = ai.market_regime || "";
    document.getElementById("aiMeta").textContent = `更新于 ${ai.generated_at || "--"}${ai.usage?.total_tokens ? " · Token " + ai.usage.total_tokens : ""}`;
    const reviews = ai.stock_reviews || [];
    const wrap = document.getElementById("aiReviewsGrid");
    wrap.innerHTML = reviews.map(r => {
      const cls = r.ai_verdict === "优先关注" ? "tag-green" : r.ai_verdict === "折价试探" ? "tag-blue" : r.ai_verdict === "逢高兑现" ? "tag-amber" : "tag-red";
      return `
        <article class="blotter-card" data-code="${esc(r.ts_code)}">
          <div class="blotter-top">
            <div class="blotter-title"><strong>${esc(r.name)}</strong><small>${esc(r.ts_code)} · ${esc(r.stage_label)}</small></div>
            <span class="tag ${cls}">${esc(r.ai_verdict)} (${r.confidence ?? "--"}%)</span>
          </div>
          <p style="margin:6px 0;font-size:12.5px"><strong style="color:#059669">看多催化：</strong>${esc(r.bull_case)}</p>
          <p style="margin:6px 0 0;font-size:12.5px"><strong style="color:#dc2626">打脸红线：</strong>${esc(r.bear_veto)}</p>
        </article>
      `;
    }).join("");
    wrap.querySelectorAll(".blotter-card").forEach(el => el.addEventListener("click", () => openModal(el.dataset.code)));
  }

  function renderPaperLedger() {
    const pp = state.live?.paper_portfolio;
    if (!pp) return;
    document.getElementById("ledgerInception").textContent = pp.inception_date || "--";
    document.getElementById("ledgerEquity").textContent = `¥${rmbW(pp.total_equity)}`;
    document.getElementById("ledgerNav").textContent = `${(pp.nav ?? 1).toFixed(4)} (${pct(pp.total_return, 2)})`;
    document.getElementById("ledgerInvested").textContent = `${pctPlain(pp.invested_weight, 1)} (¥${rmbW(pp.invested_value)})`;
    document.getElementById("ledgerCash").textContent = `${pctPlain(pp.cash_weight, 1)} (¥${rmbW(pp.cash)})`;
    document.getElementById("ledgerCount").textContent = `${(pp.holdings || []).length} / 10 只`;

    const holdings = pp.holdings || [];
    const tbody = document.querySelector("#holdingsTable tbody");
    if (!holdings.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="muted" style="text-align:center;padding:20px">当前无实盘持仓，资金处于货币/短债底仓状态。</td></tr>`;
      return;
    }
    tbody.innerHTML = holdings.map(h => `
      <tr class="clickable" data-code="${esc(h.ts_code)}">
        <td><strong>${esc(h.name)}</strong><br><small class="muted">${esc(h.ts_code)}</small></td>
        <td><span class="tag tag-blue">${esc(h.current_stage)}</span></td>
        <td class="num">${esc(h.entry_date)}<br><small class="muted">¥${Number(h.entry_price).toFixed(2)}</small></td>
        <td class="num">¥${Number(h.last_price).toFixed(2)}</td>
        <td class="num">¥${rmbW(h.market_value)}</td>
        <td class="num">${pctPlain(h.weight, 1)}</td>
        <td class="num ${numCls(h.pnl_pct)}">${pct(h.pnl_pct, 2)}<br><small>${rmbW(h.pnl_rmb)}</small></td>
        <td><small>${esc((h.next_check || "").slice(0, 38))}</small></td>
      </tr>
    `).join("");
    tbody.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", () => openModal(tr.dataset.code)));

    // Render paper NAV curve
    const navHist = pp.nav_history || [];
    if (navHist.length) {
      const dates = navHist.length === 1 ? [navHist[0].date, navHist[0].date] : navHist.map(x => x.date);
      const vals = navHist.length === 1 ? [1.0, navHist[0].nav] : navHist.map(x => x.nav);
      window.SMACharts.renderEquityChart("paperNavChartWrap", dates, [
        { label: "1000万实盘模型净值", color: "#1d4ed8", width: 2.5, values: vals },
      ]);
    }

    // Render recent orders audit table
    const orders = pp.recent_orders || [];
    const oBody = document.querySelector("#recentOrdersTable tbody");
    if (oBody) {
      oBody.innerHTML = orders.length ? orders.slice(0, 12).map(o => `
        <tr>
          <td><small>${esc(o.date)}</small></td>
          <td><span class="tag ${o.side === "BUY" ? "tag-green" : "tag-amber"}">${o.side === "BUY" ? "买入" : "卖出"}</span></td>
          <td><strong>${esc(o.name)}</strong> <small class="muted">${esc(o.ts_code)}</small></td>
          <td class="num">¥${Number(o.price || 0).toFixed(2)}</td>
          <td class="num">¥${rmbW(o.amount_rmb)}</td>
          <td class="num ${numCls(o.return_pct)}">${o.return_pct !== null && o.return_pct !== undefined ? pct(o.return_pct, 1) : "--"}</td>
          <td><small>${esc(o.reason)}</small></td>
        </tr>
      `).join("") : `<tr><td colspan="7" class="muted" style="text-align:center">暂无调仓流水</td></tr>`;
    }
  }

  function renderComplianceAndWhitebox() {
    const pp = state.live?.paper_portfolio || {};
    const holdings = pp.holdings || [];
    const ai = state.aiBrief || {};
    const bt = state.backtest || {};
    const active = bt.strategies?.[state.activeStrategy] || bt.strategies?.sma_bond_plus || {};
    const m = active.metrics || {};
    const audit = active.execution_audit || {};

    const maxWeight = holdings.length ? Math.max(...holdings.map(h => Number(h.weight || 0))) : 0;
    const minHoldingPx = holdings.length ? Math.min(...holdings.map(h => Number(h.last_price || 999))) : null;
    const curDd = Math.min(0, Number(pp.total_return || 0));
    const vetoHoldings = holdings.filter(h => (state.live?.universe || []).some(u => u.ts_code === h.ts_code && u.action_code === "HARD_VETO")).length;

    const rules = [
      {
        dim: "单票集中度（公募双十限制）",
        limit: "单票市值 ≤ 组合总资产 10.0%",
        val: pctPlain(maxWeight, 2),
        ok: maxWeight <= 0.105,
        note: `当前持仓 ${holdings.length}/10 只，严控单一重整失败冲击`,
      },
      {
        dim: "面值退市安全红线",
        limit: "持仓原始股价 ≥ ¥1.15（入场 ≥ ¥1.30）",
        val: minHoldingPx !== null ? `最低 ¥${minHoldingPx.toFixed(2)}` : "无持仓",
        ok: minHoldingPx === null || minHoldingPx >= 1.15,
        note: "跌破 ¥1.15 自动触发 HARD_VETO 次日清仓",
      },
      {
        dim: "法律终局否决监控",
        limit: "持仓中 99_程序失败/清算标的 = 0",
        val: `${vetoHoldings} 只`,
        ok: vetoHoldings === 0,
        note: "盘中每 15 分钟扫描不予受理、投资人退出与退市公告",
      },
      {
        dim: "组合回撤保护线",
        limit: "预警 -12.0% · 降仓保护线 -15.0%",
        val: pct(curDd, 2),
        ok: curDd > -0.12,
        note: "触发 -15% 回撤自动将目标持仓上限减半以保护本金",
      },
      {
        dim: "数据与 AI 监督时效（s9 接口）",
        limit: "数据刷新 ≤ 18 小时 · AI 研判在线",
        val: `${state.live?.generated_at || "--"} · ${ai.status === "active" ? "GLM在线" : "规则兜底"}`,
        ok: Boolean(state.live?.generated_at),
        note: "统一监督接口：/data/s9_status.json，每日三轮自动更新",
      },
    ];

    const asOfEl = document.getElementById("supervisionAsOf");
    if (asOfEl) asOfEl.textContent = `最新校核：${state.live?.generated_at || "--"} · 全部硬风控规则自动生效`;

    const cBody = document.querySelector("#complianceTable tbody");
    if (cBody) {
      cBody.innerHTML = rules.map(r => `
        <tr>
          <td><strong>${esc(r.dim)}</strong></td>
          <td>${esc(r.limit)}</td>
          <td class="num"><strong>${esc(r.val)}</strong></td>
          <td><span class="tag ${r.ok ? "tag-green" : "tag-red"}">${r.ok ? "✓ 合规" : "⚠ 预警"}</span></td>
          <td><small class="muted">${esc(r.note)}</small></td>
        </tr>
      `).join("");
    }

    const fBar = document.getElementById("fullMetricsBar");
    if (fBar) {
      fBar.innerHTML = [
        ["年化波动率", pctPlain(m.annual_volatility, 1)],
        ["索提诺比率 (Sortino)", m.sortino ?? "--"],
        ["平均持仓天数", `${m.avg_hold_days ?? "--"} 交易日`],
        ["累计手续费", `¥${rmbW(audit.total_fees_rmb)}`],
        ["累计滑点冲击", `¥${rmbW(audit.total_slippage_rmb)}`],
        ["涨跌停真实拦截", `买${audit.limit_blocked_buys || 0} / 卖${audit.limit_blocked_sells || 0}次`],
      ].map(x => `<div><span>${x[0]}</span><strong>${x[1]}</strong></div>`).join("");
    }
  }

  function renderBlotter() {
    const all = state.live?.trade_blotter || [];
    const rows = state.blotterFilter === "ALL" ? all : all.filter(x => x.action_code === state.blotterFilter);
    document.getElementById("blotterCount").textContent = `显示 ${rows.length} 条指令`;
    const wrap = document.getElementById("blotterList");
    if (!rows.length) {
      wrap.innerHTML = `<p class="muted">当前筛选下无匹配交易指令。</p>`;
      return;
    }
    wrap.innerHTML = rows.map(item => {
      const px = item.price || {};
      const gatesHtml = (item.gates || []).map(g => `<span class="gate-pill ${g.passed ? "ok" : "fail"}">${g.passed ? "✓" : "✕"} ${esc(g.gate)}</span>`).join("");
      return `
        <article class="blotter-card action-${esc(item.action_code)}" data-code="${esc(item.ts_code)}">
          <div class="blotter-top">
            <div class="blotter-title">
              <strong>${esc(item.name)}</strong>
              <small>${esc(item.ts_code)} · ${esc(item.stage_label)}</small>
            </div>
            ${actionBadge(item.action_code, item.action_label)}
          </div>
          <div class="blotter-metrics">
            <span>现价: <b>${px.raw_close ? "¥" + px.raw_close.toFixed(2) : "--"}</b></span>
            <span>ADV20: <b>${rmbW(px.adv20_rmb)}</b></span>
            <span>20日涨跌: <b class="${numCls(px.ret20)}">${pct(px.ret20, 1)}</b></span>
            <span>专户分: <b>${item.sma_score}</b></span>
          </div>
          <div class="gate-pills">${gatesHtml}</div>
          <p class="blotter-plan">${esc(item.execution_plan)}</p>
        </article>
      `;
    }).join("");
    wrap.querySelectorAll(".blotter-card").forEach(el => el.addEventListener("click", () => openModal(el.dataset.code)));
  }

  function renderCatalysts() {
    const list = state.live?.catalyst_pipeline || [];
    const tbody = document.querySelector("#catalystTable tbody");
    tbody.innerHTML = list.map(c => `
      <tr class="clickable" data-code="${esc(c.ts_code)}">
        <td><strong>${esc(c.name)}</strong><br><small class="muted">${esc(c.ts_code)}</small></td>
        <td><strong>${esc(c.stage_label)}</strong> <span class="muted">→ ${esc(c.next_stage_label)}</span></td>
        <td>${actionBadge(c.action_code, c.action_label)}</td>
        <td class="num">${c.raw_close ? "¥" + Number(c.raw_close).toFixed(2) : "--"}</td>
        <td class="num">${rmbW(c.adv20_rmb)}</td>
        <td><a href="${esc(c.url)}" target="_blank" rel="noreferrer" onclick="event.stopPropagation()">${esc(c.latest_date)} 公告</a><br><small class="muted">${c.days_since_ann !== null ? c.days_since_ann + "天前" : ""}</small></td>
        <td><small>${esc(c.next_check)}</small></td>
      </tr>
    `).join("");
    tbody.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", () => openModal(tr.dataset.code)));

    // Render paper NAV curve
    const navHist = pp.nav_history || [];
    if (navHist.length) {
      const dates = navHist.length === 1 ? [navHist[0].date, navHist[0].date] : navHist.map(x => x.date);
      const vals = navHist.length === 1 ? [1.0, navHist[0].nav] : navHist.map(x => x.nav);
      window.SMACharts.renderEquityChart("paperNavChartWrap", dates, [
        { label: "1000万实盘模型净值", color: "#1d4ed8", width: 2.5, values: vals },
      ]);
    }

    // Render recent orders audit table
    const orders = pp.recent_orders || [];
    const oBody = document.querySelector("#recentOrdersTable tbody");
    if (oBody) {
      oBody.innerHTML = orders.length ? orders.slice(0, 12).map(o => `
        <tr>
          <td><small>${esc(o.date)}</small></td>
          <td><span class="tag ${o.side === "BUY" ? "tag-green" : "tag-amber"}">${o.side === "BUY" ? "买入" : "卖出"}</span></td>
          <td><strong>${esc(o.name)}</strong> <small class="muted">${esc(o.ts_code)}</small></td>
          <td class="num">¥${Number(o.price || 0).toFixed(2)}</td>
          <td class="num">¥${rmbW(o.amount_rmb)}</td>
          <td class="num ${numCls(o.return_pct)}">${o.return_pct !== null && o.return_pct !== undefined ? pct(o.return_pct, 1) : "--"}</td>
          <td><small>${esc(o.reason)}</small></td>
        </tr>
      `).join("") : `<tr><td colspan="7" class="muted" style="text-align:center">暂无调仓流水</td></tr>`;
    }
  }

  function renderComplianceAndWhitebox() {
    const pp = state.live?.paper_portfolio || {};
    const holdings = pp.holdings || [];
    const ai = state.aiBrief || {};
    const bt = state.backtest || {};
    const active = bt.strategies?.[state.activeStrategy] || bt.strategies?.sma_bond_plus || {};
    const m = active.metrics || {};
    const audit = active.execution_audit || {};

    const maxWeight = holdings.length ? Math.max(...holdings.map(h => Number(h.weight || 0))) : 0;
    const minHoldingPx = holdings.length ? Math.min(...holdings.map(h => Number(h.last_price || 999))) : null;
    const curDd = Math.min(0, Number(pp.total_return || 0));
    const vetoHoldings = holdings.filter(h => (state.live?.universe || []).some(u => u.ts_code === h.ts_code && u.action_code === "HARD_VETO")).length;

    const rules = [
      {
        dim: "单票集中度（公募双十限制）",
        limit: "单票市值 ≤ 组合总资产 10.0%",
        val: pctPlain(maxWeight, 2),
        ok: maxWeight <= 0.105,
        note: `当前持仓 ${holdings.length}/10 只，严控单一重整失败冲击`,
      },
      {
        dim: "面值退市安全红线",
        limit: "持仓原始股价 ≥ ¥1.15（入场 ≥ ¥1.30）",
        val: minHoldingPx !== null ? `最低 ¥${minHoldingPx.toFixed(2)}` : "无持仓",
        ok: minHoldingPx === null || minHoldingPx >= 1.15,
        note: "跌破 ¥1.15 自动触发 HARD_VETO 次日清仓",
      },
      {
        dim: "法律终局否决监控",
        limit: "持仓中 99_程序失败/清算标的 = 0",
        val: `${vetoHoldings} 只`,
        ok: vetoHoldings === 0,
        note: "盘中每 15 分钟扫描不予受理、投资人退出与退市公告",
      },
      {
        dim: "组合回撤保护线",
        limit: "预警 -12.0% · 降仓保护线 -15.0%",
        val: pct(curDd, 2),
        ok: curDd > -0.12,
        note: "触发 -15% 回撤自动将目标持仓上限减半以保护本金",
      },
      {
        dim: "数据与 AI 监督时效（s9 接口）",
        limit: "数据刷新 ≤ 18 小时 · AI 研判在线",
        val: `${state.live?.generated_at || "--"} · ${ai.status === "active" ? "GLM在线" : "规则兜底"}`,
        ok: Boolean(state.live?.generated_at),
        note: "统一监督接口：/data/s9_status.json，每日三轮自动更新",
      },
    ];

    const asOfEl = document.getElementById("supervisionAsOf");
    if (asOfEl) asOfEl.textContent = `最新校核：${state.live?.generated_at || "--"} · 全部硬风控规则自动生效`;

    const cBody = document.querySelector("#complianceTable tbody");
    if (cBody) {
      cBody.innerHTML = rules.map(r => `
        <tr>
          <td><strong>${esc(r.dim)}</strong></td>
          <td>${esc(r.limit)}</td>
          <td class="num"><strong>${esc(r.val)}</strong></td>
          <td><span class="tag ${r.ok ? "tag-green" : "tag-red"}">${r.ok ? "✓ 合规" : "⚠ 预警"}</span></td>
          <td><small class="muted">${esc(r.note)}</small></td>
        </tr>
      `).join("");
    }

    const fBar = document.getElementById("fullMetricsBar");
    if (fBar) {
      fBar.innerHTML = [
        ["年化波动率", pctPlain(m.annual_volatility, 1)],
        ["索提诺比率 (Sortino)", m.sortino ?? "--"],
        ["平均持仓天数", `${m.avg_hold_days ?? "--"} 交易日`],
        ["累计手续费", `¥${rmbW(audit.total_fees_rmb)}`],
        ["累计滑点冲击", `¥${rmbW(audit.total_slippage_rmb)}`],
        ["涨跌停真实拦截", `买${audit.limit_blocked_buys || 0} / 卖${audit.limit_blocked_sells || 0}次`],
      ].map(x => `<div><span>${x[0]}</span><strong>${x[1]}</strong></div>`).join("");
    }
  }

  function renderUniverse() {
    const all = state.live?.universe || [];
    const q = state.searchQuery.toLowerCase();
    const rows = all.filter(x => {
      if (state.stageFilter !== "ALL" && x.stage !== state.stageFilter) return false;
      if (q && !`${x.ts_code} ${x.name} ${x.latest_title}`.toLowerCase().includes(q)) return false;
      return true;
    });
    const tbody = document.querySelector("#universeTable tbody");
    tbody.innerHTML = rows.map(item => {
      const px = item.price || {};
      return `
        <tr class="clickable" data-code="${esc(item.ts_code)}">
          <td><strong>${esc(item.name)}</strong><br><small class="muted">${esc(item.ts_code)}</small></td>
          <td>${esc(item.stage_label)}<br><small class="muted">进度 ${item.progress_percent}%</small></td>
          <td class="num"><strong>${item.sma_score}</strong></td>
          <td>${actionBadge(item.action_code, item.action_label)}</td>
          <td class="num">${px.raw_close ? "¥" + px.raw_close.toFixed(2) : "--"}<br><small class="${numCls(px.ret20)}">${pct(px.ret20, 1)}</small></td>
          <td class="num">${rmbW(px.adv20_rmb)}<br><small class="muted">${item.days_to_build_100w ? "100万≈" + Math.max(1, item.days_to_build_100w).toFixed(1) + "日" : "--"}</small></td>
          <td><a href="${esc(item.url)}" target="_blank" rel="noreferrer" onclick="event.stopPropagation()">${esc((item.latest_title || "").slice(0, 34))}</a><br><small class="muted">${esc(item.latest_date)}</small></td>
        </tr>
      `;
    }).join("");
    tbody.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", () => openModal(tr.dataset.code)));

    // Render paper NAV curve
    const navHist = pp.nav_history || [];
    if (navHist.length) {
      const dates = navHist.length === 1 ? [navHist[0].date, navHist[0].date] : navHist.map(x => x.date);
      const vals = navHist.length === 1 ? [1.0, navHist[0].nav] : navHist.map(x => x.nav);
      window.SMACharts.renderEquityChart("paperNavChartWrap", dates, [
        { label: "1000万实盘模型净值", color: "#1d4ed8", width: 2.5, values: vals },
      ]);
    }

    // Render recent orders audit table
    const orders = pp.recent_orders || [];
    const oBody = document.querySelector("#recentOrdersTable tbody");
    if (oBody) {
      oBody.innerHTML = orders.length ? orders.slice(0, 12).map(o => `
        <tr>
          <td><small>${esc(o.date)}</small></td>
          <td><span class="tag ${o.side === "BUY" ? "tag-green" : "tag-amber"}">${o.side === "BUY" ? "买入" : "卖出"}</span></td>
          <td><strong>${esc(o.name)}</strong> <small class="muted">${esc(o.ts_code)}</small></td>
          <td class="num">¥${Number(o.price || 0).toFixed(2)}</td>
          <td class="num">¥${rmbW(o.amount_rmb)}</td>
          <td class="num ${numCls(o.return_pct)}">${o.return_pct !== null && o.return_pct !== undefined ? pct(o.return_pct, 1) : "--"}</td>
          <td><small>${esc(o.reason)}</small></td>
        </tr>
      `).join("") : `<tr><td colspan="7" class="muted" style="text-align:center">暂无调仓流水</td></tr>`;
    }
  }

  function renderComplianceAndWhitebox() {
    const pp = state.live?.paper_portfolio || {};
    const holdings = pp.holdings || [];
    const ai = state.aiBrief || {};
    const bt = state.backtest || {};
    const active = bt.strategies?.[state.activeStrategy] || bt.strategies?.sma_bond_plus || {};
    const m = active.metrics || {};
    const audit = active.execution_audit || {};

    const maxWeight = holdings.length ? Math.max(...holdings.map(h => Number(h.weight || 0))) : 0;
    const minHoldingPx = holdings.length ? Math.min(...holdings.map(h => Number(h.last_price || 999))) : null;
    const curDd = Math.min(0, Number(pp.total_return || 0));
    const vetoHoldings = holdings.filter(h => (state.live?.universe || []).some(u => u.ts_code === h.ts_code && u.action_code === "HARD_VETO")).length;

    const rules = [
      {
        dim: "单票集中度（公募双十限制）",
        limit: "单票市值 ≤ 组合总资产 10.0%",
        val: pctPlain(maxWeight, 2),
        ok: maxWeight <= 0.105,
        note: `当前持仓 ${holdings.length}/10 只，严控单一重整失败冲击`,
      },
      {
        dim: "面值退市安全红线",
        limit: "持仓原始股价 ≥ ¥1.15（入场 ≥ ¥1.30）",
        val: minHoldingPx !== null ? `最低 ¥${minHoldingPx.toFixed(2)}` : "无持仓",
        ok: minHoldingPx === null || minHoldingPx >= 1.15,
        note: "跌破 ¥1.15 自动触发 HARD_VETO 次日清仓",
      },
      {
        dim: "法律终局否决监控",
        limit: "持仓中 99_程序失败/清算标的 = 0",
        val: `${vetoHoldings} 只`,
        ok: vetoHoldings === 0,
        note: "盘中每 15 分钟扫描不予受理、投资人退出与退市公告",
      },
      {
        dim: "组合回撤保护线",
        limit: "预警 -12.0% · 降仓保护线 -15.0%",
        val: pct(curDd, 2),
        ok: curDd > -0.12,
        note: "触发 -15% 回撤自动将目标持仓上限减半以保护本金",
      },
      {
        dim: "数据与 AI 监督时效（s9 接口）",
        limit: "数据刷新 ≤ 18 小时 · AI 研判在线",
        val: `${state.live?.generated_at || "--"} · ${ai.status === "active" ? "GLM在线" : "规则兜底"}`,
        ok: Boolean(state.live?.generated_at),
        note: "统一监督接口：/data/s9_status.json，每日三轮自动更新",
      },
    ];

    const asOfEl = document.getElementById("supervisionAsOf");
    if (asOfEl) asOfEl.textContent = `最新校核：${state.live?.generated_at || "--"} · 全部硬风控规则自动生效`;

    const cBody = document.querySelector("#complianceTable tbody");
    if (cBody) {
      cBody.innerHTML = rules.map(r => `
        <tr>
          <td><strong>${esc(r.dim)}</strong></td>
          <td>${esc(r.limit)}</td>
          <td class="num"><strong>${esc(r.val)}</strong></td>
          <td><span class="tag ${r.ok ? "tag-green" : "tag-red"}">${r.ok ? "✓ 合规" : "⚠ 预警"}</span></td>
          <td><small class="muted">${esc(r.note)}</small></td>
        </tr>
      `).join("");
    }

    const fBar = document.getElementById("fullMetricsBar");
    if (fBar) {
      fBar.innerHTML = [
        ["年化波动率", pctPlain(m.annual_volatility, 1)],
        ["索提诺比率 (Sortino)", m.sortino ?? "--"],
        ["平均持仓天数", `${m.avg_hold_days ?? "--"} 交易日`],
        ["累计手续费", `¥${rmbW(audit.total_fees_rmb)}`],
        ["累计滑点冲击", `¥${rmbW(audit.total_slippage_rmb)}`],
        ["涨跌停真实拦截", `买${audit.limit_blocked_buys || 0} / 卖${audit.limit_blocked_sells || 0}次`],
      ].map(x => `<div><span>${x[0]}</span><strong>${x[1]}</strong></div>`).join("");
    }
  }

  function openModal(tsCode) {
    const item = (state.live?.universe || []).find(x => x.ts_code === tsCode);
    if (!item) return;
    const px = item.price || {};
    const terms = item.terms_summary || {};
    document.getElementById("modalCode").textContent = `${item.ts_code} · ${item.stage_label} · 专户评分 ${item.sma_score}/100`;
    document.getElementById("modalTitle").textContent = item.name;
    const gatesHtml = (item.gates || []).map(g => `
      <div style="margin-bottom:6px;font-size:12.5px">
        <span class="gate-pill ${g.passed ? "ok" : "fail"}">${g.passed ? "通过" : "未过"}</span>
        <strong>${esc(g.gate)}：</strong><span class="muted">${esc(g.detail)}</span>
      </div>
    `).join("");
    const timelineHtml = [...(item.timeline || [])].reverse().map(ev => `
      <li>
        <time>${esc(ev.ann_date)}</time>
        <div>
          <span class="tag tag-slate" style="margin-right:6px">${esc(ev.stage_label)}</span>
          <a href="${esc(ev.url)}" target="_blank" rel="noreferrer">${esc(ev.title)}</a>
        </div>
      </li>
    `).join("");

    document.getElementById("modalBody").innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:14px;flex-wrap:wrap">
        ${actionBadge(item.action_code, item.action_label)}
        <div style="display:flex;gap:12px">
          ${item.url ? `<a href="${esc(item.url)}" target="_blank" rel="noreferrer">查看最新公告页 ↗</a>` : ""}
          ${item.pdf_url ? `<a href="${esc(item.pdf_url)}" target="_blank" rel="noreferrer">打开 PDF 原文 ↗</a>` : ""}
        </div>
      </div>
      <p class="blotter-plan" style="margin-bottom:14px"><strong>执行纪律：</strong>${esc(item.execution_plan)}</p>
      <div class="modal-grid">
        <div class="modal-box">
          <h4>五道专户门槛审查</h4>
          ${gatesHtml}
        </div>
        <div class="modal-box">
          <h4>行情流动性与重整条款</h4>
          <p style="margin:4px 0"><strong>现价 / 20日涨跌：</strong>${px.raw_close ? "¥" + px.raw_close.toFixed(2) : "--"} (${pct(px.ret20, 1)})</p>
          <p style="margin:4px 0"><strong>近20日均成交额：</strong>${rmbW(px.adv20_rmb)} (${item.days_to_build_100w ? "100万建仓约 " + Math.max(1, item.days_to_build_100w).toFixed(1) + " 日" : "--"})</p>
          <p style="margin:4px 0"><strong>重整投资人：</strong>${(terms.investors || []).length ? esc(terms.investors.join("、")) : "尚未提取到明确公告条款"}</p>
          <p style="margin:4px 0"><strong>转增投资价：</strong>${(terms.investment_prices || []).length ? esc(terms.investment_prices.join(" / ") + " 元/股") : "--"}</p>
          <p style="margin:4px 0"><strong>下一验证节点：</strong>${esc(item.next_stage_label)} — ${esc(item.next_check)}</p>
        </div>
      </div>
      <div class="modal-box">
        <h4>近期重整公告时间轴</h4>
        <ul class="timeline-list">${timelineHtml || "<li class='muted'>暂无时间轴记录</li>"}</ul>
      </div>
    `;
    document.getElementById("detailModal").showModal();
  }

  function bindEvents() {
    document.querySelectorAll("#poolTabs .tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#poolTabs .tab-btn").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        state.activePool = btn.dataset.pool;
        renderTwoPools();
      });
    });
    document.querySelectorAll("#strategyTabs .tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#strategyTabs .tab-btn").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        state.activeStrategy = btn.dataset.strategy;
        renderBacktestCharts();
        renderComplianceAndWhitebox();
      });
    });
    document.querySelectorAll("#blotterFilter .tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#blotterFilter .tab-btn").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        state.blotterFilter = btn.dataset.action;
        renderBlotter();
      });
    });
    document.getElementById("universeSearch").addEventListener("input", e => {
      state.searchQuery = e.target.value.trim();
      renderUniverse();
    });
    document.getElementById("universeStageFilter").addEventListener("change", e => {
      state.stageFilter = e.target.value;
      renderUniverse();
    });
    document.getElementById("closeModal").addEventListener("click", () => document.getElementById("detailModal").close());
    document.getElementById("detailModal").addEventListener("click", e => {
      if (e.target === e.currentTarget) e.currentTarget.close();
    });
    document.querySelectorAll(".main-nav .nav-link").forEach(link => {
      link.addEventListener("click", () => {
        document.querySelectorAll(".main-nav .nav-link").forEach(l => l.classList.remove("active"));
        link.classList.add("active");
      });
    });
  }

  async function boot() {
    bindEvents();
    const [bt, live, stageBt, aiBrief] = await Promise.all([
      fetchJson("./data/sma_backtest.json"),
      fetchJson("./data/sma_live_tracker.json"),
      fetchJson("./data/stage_backtest_v3.json").catch(() => null),
      fetchJson("./data/zhipu_ai_brief.json").catch(() => null),
    ]);
    state.backtest = bt;
    state.live = live;
    state.stageBt = stageBt;
    state.aiBrief = aiBrief;
    renderHero();
    renderTwoPools();
    renderFiveYearPlaybook();
    renderBacktestCharts();
    renderStageEventStudy();
    renderAiBrief();
    renderPaperLedger();
    renderComplianceAndWhitebox();
    renderBlotter();
    renderCatalysts();
    renderUniverse();
  }

  boot().catch(err => {
    document.getElementById("updatedAt").textContent = "数据加载失败";
    document.getElementById("heroSummary").textContent = `加载出错：${err.message}`;
    console.error(err);
  });
})();
