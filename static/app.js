(() => {
  const $ = (id) => document.getElementById(id);

  const STATE = {
    meta: null,
    watchlist: [],
    picks: [],
    picksFilter: "ALL",
    picksTimer: null,
    instantData: null,
    instantMode: "swing",
    nseRows: [],
    liveQuotes: {},
    scrTimer: null,
    shieldPlan: null,
    theme: localStorage.getItem("gtl_theme") || "light",
  };

  function showLoader(title = "Analyzing live market data...", sub = "Fetching candles & running non-lagging checks") {
    const el = $("globalLoader");
    if (!el) return;
    $("loaderTitle").textContent = title;
    $("loaderSub").textContent = sub;
    el.classList.remove("hidden");
  }

  function hideLoader() {
    const el = $("globalLoader");
    if (el) el.classList.add("hidden");
  }

  function toast(msg, ms = 3000) {
    const t = $("toast");
    t.textContent = msg;
    t.classList.remove("hidden");
    clearTimeout(t._tid);
    t._tid = setTimeout(() => t.classList.add("hidden"), ms);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || data.remark || `HTTP ${res.status}`);
    return data;
  }

  function fmtNum(v, d = 2) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
    return Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  function fmtPct(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
  }

  function ratingBadgeClass(rating) {
    if (rating === "STRONG BUY") return "b-sb";
    if (rating === "BUY") return "b-b";
    if (rating === "SELL" || rating === "STRONG SELL") return "b-s";
    return "b-h";
  }

  function applyTheme(t) {
    const theme = ["light", "slate", "midnight"].includes(t) ? t : "light";
    STATE.theme = theme;
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("gtl_theme", theme);
    document.querySelectorAll(".theme-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.themeChoice === theme);
    });
  }

  function switchTab(tabName) {
    document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
    document.querySelectorAll(".tab-view").forEach((v) => v.classList.toggle("active", v.id === `tab-${tabName}`));
  }

  function switchSubtab(subName) {
    document.querySelectorAll(".subtab-btn").forEach((b) => b.classList.toggle("active", b.dataset.sub === subName));
    document.querySelectorAll(".sub-view").forEach((v) => v.classList.toggle("active", v.id === `sub-${subName}`));
  }

  // ==================== MARKET MOOD ====================
  async function loadMarketMood(force = false) {
    try {
      const res = await api(`/api/nse/mood?force=${force ? 1 : 0}`);
      const m = res.market || res;
      const moodCls = m.mood === "BULLISH" || m.mood === "RISK-ON" ? "mood-bull" : m.mood === "CAUTION" ? "mood-caution" : "mood-neutral";
      const vixTxt = m.vix ? `India VIX: <strong>${m.vix}</strong>` : "";
      const updTxt = m.updated_at ? `<span class="muted mono" style="font-size:11px;margin-left:auto;">${m.updated_at}</span>` : "";
      $("marketMoodBar").innerHTML = `
        <span class="mood-pill ${moodCls}">${m.mood || "NEUTRAL"}</span>
        <span>Nifty 50: <strong>${fmtNum(m.nifty ?? m.nifty_ltp, 0)}</strong> <span class="${(m.nifty_change_pct || 0) >= 0 ? "up" : "down"}">${fmtPct(m.nifty_change_pct)}</span></span>
        <span>${vixTxt}</span>
        <span class="muted">${m.note || m.advice || ""}</span>
        ${updTxt}
        <button type="button" class="btn btn-ghost btn-sm" id="btnRefreshMood" title="Refresh Nifty 50 & VIX">↻</button>
      `;
      $("btnRefreshMood").onclick = () => loadMarketMood(true);
    } catch {
      $("marketMoodBar").innerHTML = `<span class="muted">Market Mood unavailable right now.</span>`;
    }
  }

  // ==================== TAB 1: PICK & ANALYZE ====================
  async function rateInstant(sym) {
    const clean = (sym || $("instantSymbol").value || "").trim().toUpperCase();
    if (!clean) return toast("Enter an NSE stock symbol (e.g. TITAN)");
    $("instantSymbol").value = clean;
    showLoader(`Analyzing ${clean} live...`, "Checking 15m, 1h & 1d candles + 7 non-lagging setups");
    loadMarketMood(true);
    try {
      const cap = Number($("shCapital")?.value || 100000);
      const res = await api("/api/analyze", {
        method: "POST",
        body: JSON.stringify({ symbol: clean, exchange: "NSE", capital: cap, risk_pct: 1.5 }),
      });
      if (!res.ok) throw new Error(res.error || "Analysis failed");
      STATE.instantData = res;
      renderInstantResult();
    } catch (e) {
      toast(e.message || "Could not analyze stock");
    } finally {
      hideLoader();
    }
  }

  function renderInstantResult() {
    const box = $("instantResult");
    const d = STATE.instantData;
    if (!d) { box.classList.add("hidden"); return; }
    box.classList.remove("hidden");

    const modeKey = STATE.instantMode === "intraday" && d.intraday ? "intraday" : "swing";
    const pl = d[modeKey] || d.swing || d.intraday;
    if (!pl) return;

    const ce = (pl.can_enter || "").toUpperCase();
    const vbCls = ce.startsWith("YES") ? "vb-yes" : ce.startsWith("NO") ? "vb-no" : "vb-wait";
    const checksArr = pl.checks || pl.leading_checks || d.leading_checks || [];
    const checks = checksArr.map((c) => `
      <div class="check-row">
        <strong>${c.name}</strong>
        <span class="${c.status === "BULL" ? "up" : c.status === "BEAR" ? "down" : "muted"}">${c.detail}</span>
      </div>
    `).join("");

    box.innerHTML = `
      <div class="verdict-card">
        <div class="pick-top">
          <div>
            <span class="pick-sym">${d.symbol}</span>
            <span class="pick-price" style="margin-left:8px;">₹${fmtNum(d.ltp)}</span>
            <span class="${(d.change_pct || 0) >= 0 ? "up" : "down"}" style="margin-left:6px;">${fmtPct(d.change_pct)}</span>
            <div class="muted" style="font-size:12px;">Source: ${(d.source || d.data_source || "yahoo").toUpperCase()} · ${pl.confirmation} · Score ${pl.score}/100</div>
          </div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-sm ${STATE.instantMode === "intraday" ? "btn-info" : "btn-ghost"}" id="btnInstIntra">Intraday</button>
            <button type="button" class="btn btn-sm ${STATE.instantMode === "swing" ? "btn-info" : "btn-ghost"}" id="btnInstSwing">Swing</button>
            <span class="badge ${ratingBadgeClass(pl.rating)}">${pl.rating}</span>
            <button type="button" class="btn btn-sm btn-ghost" id="btnCloseInstant">✕</button>
          </div>
        </div>

        <div class="verdict-banner ${vbCls}">
          <div><strong>Can I enter now? ${pl.can_enter}</strong> — ${pl.entry_advice}</div>
          <span class="muted" style="font-size:12px;">Hold: ${pl.hold_time || pl.holding_time || "—"}</span>
        </div>

        <div class="metrics-5">
          <div class="metric-box"><small>Entry ₹</small><strong>${fmtNum(pl.entry)}</strong></div>
          <div class="metric-box"><small>Stop-Loss (-${pl.risk_pct}%)</small><strong class="down">${fmtNum(pl.stop_loss)}</strong></div>
          <div class="metric-box"><small>Target 1 (+${pl.target_1_pct}%)</small><strong class="up">${fmtNum(pl.target_1)}</strong></div>
          <div class="metric-box"><small>Target 2 (+${pl.target_2_pct}%)</small><strong class="up">${fmtNum(pl.target_2)}</strong></div>
          <div class="metric-box"><small>Safe Qty</small><strong>${pl.safe_qty} shares</strong><small>Max loss ₹${fmtNum(pl.max_loss_inr, 0)}</small></div>
        </div>

        <div class="muted" style="font-size:12px;margin-bottom:10px;"><strong>Golden Rule:</strong> ${pl.invalidation}</div>

        <div class="card-actions">
          <button type="button" class="btn btn-ghost btn-sm" id="btnToggleChecks">Why? (7 Checks) ▾</button>
          <button type="button" class="btn btn-info btn-sm" onclick="window.__openShield('${d.symbol}','${modeKey}')">Check in Risk Shield</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick="window.__openChart('NSE:${d.symbol}:CASH','${pl.timeframe}')">Open Chart</button>
          <button type="button" class="btn btn-primary btn-sm" onclick="window.__paperBuy('${d.symbol}',${pl.entry},${pl.stop_loss},${pl.target_1},${pl.safe_qty})">Paper Buy (${pl.safe_qty})</button>
        </div>

        <div id="instChecksBox" class="checks-list hidden">${checks}</div>
      </div>
    `;

    $("btnInstIntra").onclick = () => { STATE.instantMode = "intraday"; renderInstantResult(); };
    $("btnInstSwing").onclick = () => { STATE.instantMode = "swing"; renderInstantResult(); };
    $("btnCloseInstant").onclick = () => { STATE.instantData = null; renderInstantResult(); };
    $("btnToggleChecks").onclick = () => $("instChecksBox").classList.toggle("hidden");
  }

  async function loadSimplePicks(force = false) {
    if (force) {
      showLoader("Analyzing watchlist live...", "Running 7 non-lagging checks + 14 strategies");
      loadMarketMood(true);
    }
    $("picksStatus").textContent = "Loading...";
    try {
      const data = await api(`/api/simple-picks?style=overall&force=${force ? 1 : 0}`);
      STATE.picks = data.results || [];
      if (data.sources) {
        $("feedPill").textContent = `DATA: ${data.sources.groww > 0 ? "GROWW" : "YAHOO"} (${STATE.picks.length})`;
      }
      $("picksStatus").textContent = `${STATE.picks.length} stocks updated`;
      renderPicksGrid();
    } catch (e) {
      $("picksStatus").textContent = "Error loading picks";
      toast(e.message);
    } finally {
      if (force) hideLoader();
    }
  }

  function renderPicksGrid() {
    const q = ($("picksSearch").value || "").trim().toUpperCase();
    const f = STATE.picksFilter;
    const rows = STATE.picks.filter((r) => {
      if (q && !r.symbol.includes(q) && !(r.sector || "").toUpperCase().includes(q)) return false;
      if (f === "BULL_DIV") return !!(r.has_bull_div || (r.pa_badges || []).some((b) => (b.label || "").includes("BULL DIV")));
      if (f === "SELL") return r.rating === "SELL" || r.rating === "STRONG SELL";
      if (f !== "ALL") return r.rating === f;
      return true;
    });

    if (!rows.length) {
      $("picksGrid").innerHTML = `<div class="panel muted">No stocks match "${f}". Try clicking <strong>All</strong> or <strong>Analyze Watchlist</strong>.</div>`;
      return;
    }

    $("picksGrid").innerHTML = rows.map((r) => {
      const cardCls = r.rating === "STRONG BUY" ? "card-sb" : r.rating === "BUY" ? "card-b" : r.rating.includes("SELL") ? "card-s" : "";
      const divChip = r.has_bull_div ? `<span class="badge b-div">BULL RSI DIV</span>` : "";
      const delivChip = r.deliv_per ? `<span class="badge b-h">Deliv ${Number(r.deliv_per).toFixed(0)}%</span>` : "";
      const side = r.action === "SELL" ? "SELL" : "BUY";
      return `
        <div class="pick-card ${cardCls}">
          <div class="pick-top">
            <div>
              <div class="pick-sym">${r.symbol} <span class="muted" style="font-size:11px;font-weight:500;">${r.confirmation}</span></div>
              <div class="muted" style="font-size:11px;">${r.sector || "NSE"} · ${r.leading_bull}B / ${r.leading_bear}S</div>
            </div>
            <div style="text-align:right;">
              <span class="badge ${ratingBadgeClass(r.rating)}">${r.rating}</span>
              <div style="margin-top:4px;"><span class="pick-price">₹${fmtNum(r.ltp)}</span> <span class="${r.change_pct >= 0 ? "up" : "down"}" style="font-size:12px;">${fmtPct(r.change_pct)}</span></div>
            </div>
          </div>

          <div class="score-bar-wrap">
            <span class="muted">Score</span>
            <div class="score-track"><div class="score-fill" style="width:${r.score}%"></div></div>
            <strong>${r.score}/100</strong>
          </div>

          <div style="display:flex;gap:6px;flex-wrap:wrap;">${divChip}${delivChip}</div>
          <div class="muted" style="font-size:12px;">${r.summary}</div>

          <div class="plan-strip">
            <div><small>Entry</small><strong>₹${fmtNum(r.plan.entry)}</strong></div>
            <div><small>Stop-Loss</small><strong class="down">₹${fmtNum(r.plan.stop_loss)}</strong></div>
            <div><small>Target</small><strong class="up">₹${fmtNum(r.plan.target)}</strong></div>
          </div>

          <div class="card-actions">
            <button type="button" class="btn btn-info btn-sm" onclick="window.__openShield('${r.symbol}','swing')">Check Risk</button>
            <button type="button" class="btn btn-ghost btn-sm" onclick="window.__openChart('NSE:${r.symbol}:CASH','${r.plan.timeframe}')">Chart</button>
            <button type="button" class="btn btn-primary btn-sm" onclick="window.__paperOrder('${r.symbol}','${side}',${r.plan.entry},${r.plan.stop_loss},${r.plan.target})">Paper ${side}</button>
          </div>
        </div>
      `;
    }).join("");
  }

  // ==================== TAB 2: DISCOVER NSE ====================
  async function scanNse() {
    const idx = $("nseIndex").value;
    const flt = $("nseFilter").value;
    const search = $("nseSearch").value.trim();
    showLoader("Scanning NSE stocks...", "Ranking cached Bhavcopy setups by Score");
    try {
      const ratingParam = flt === "BULL_DIV" || flt === "ALL" ? "ALL" : flt;
      const data = await api(`/api/nse/ratings?index=${encodeURIComponent(idx)}&rating=${encodeURIComponent(ratingParam)}&sort=score&search=${encodeURIComponent(search)}&limit=120`);
      let rows = data.results || [];
      if (flt === "BULL_DIV") rows = rows.filter((r) => r.has_bull_div || (r.tags || []).some((t) => t.includes("BULL DIV")));
      STATE.nseRows = rows;
      $("nseStatus").textContent = `Showing ${rows.length} stocks (Bhavcopy date: ${data.trade_date || "cached"})`;
      renderNseTable();
    } catch (e) {
      toast(e.message);
    } finally {
      hideLoader();
    }
  }

  function renderNseTable() {
    const rows = STATE.nseRows || [];
    if (!rows.length) {
      $("nseBody").innerHTML = `<tr><td colspan="9" class="muted">No stocks matched. Try another universe or click Sync EOD.</td></tr>`;
      return;
    }
    $("nseBody").innerHTML = rows.map((r) => {
      const q = STATE.liveQuotes[r.symbol];
      const liveCell = q ? `₹${fmtNum(q.ltp)} <span class="${q.change_pct >= 0 ? "up" : "down"}">${fmtPct(q.change_pct)}</span>` : `<span class="muted">—</span>`;
      const tags = (r.tags || []).map((t) => `<span class="badge ${t.includes("BULL") ? "b-div" : "b-h"}">${t}</span>`).join(" ");
      return `
        <tr>
          <td><strong>${r.symbol}</strong><div class="muted" style="font-size:11px;">${r.sector || ""}</div></td>
          <td><span class="badge ${ratingBadgeClass(r.rating)}">${r.rating}</span></td>
          <td><strong>${r.score}</strong></td>
          <td>₹${fmtNum(r.close)}</td>
          <td class="${r.change_pct >= 0 ? "up" : "down"}">${fmtPct(r.change_pct)}</td>
          <td>${liveCell}</td>
          <td>${fmtNum(r.deliv_per, 0)}%</td>
          <td>${tags || "—"}</td>
          <td>
            <button type="button" class="btn btn-info btn-sm" onclick="window.__rateFromNse('${r.symbol}')">Rate Live</button>
            <button type="button" class="btn btn-ghost btn-sm" onclick="window.__openChart('NSE:${r.symbol}:CASH','1d')">Chart</button>
          </td>
        </tr>
      `;
    }).join("");
  }

  async function fetchNseLivePrices() {
    const syms = (STATE.nseRows || []).slice(0, 30).map((r) => r.symbol);
    if (!syms.length) return toast("Run Scan NSE first");
    showLoader("Fetching today's live prices...", `Checking top ${syms.length} stocks via Yahoo Finance`);
    try {
      const res = await api("/api/nse/live-quotes", { method: "POST", body: JSON.stringify({ symbols: syms }) });
      (res.quotes || []).forEach((q) => { STATE.liveQuotes[q.symbol] = q; });
      renderNseTable();
      toast(`Updated live prices for ${(res.quotes || []).length} stocks`);
    } catch (e) {
      toast(e.message);
    } finally {
      hideLoader();
    }
  }

  async function syncBhavcopy() {
    showLoader("Syncing official NSE Bhavcopy...", "Downloading latest EOD market data");
    try {
      const res = await api("/api/nse/sync", { method: "POST", body: JSON.stringify({ days: 5 }) });
      toast(res.message || "Bhavcopy synced");
      await scanNse();
    } catch (e) {
      toast(e.message);
    } finally {
      hideLoader();
    }
  }

  async function findMoversAndLookAlikes() {
    const win = $("movWindow").value;
    const minPct = $("movMinPct").value;
    showLoader("Finding Big Movers & Look-Alikes...", "Scanning EOD NSE history for 10%+ setups");
    try {
      const [mv, sim] = await Promise.all([
        api(`/api/patterns/movers?lookback_days=${win}&min_move_pct=${minPct}&limit=30`),
        api(`/api/patterns/similar?min_move_pct=${minPct}&strictness=strict&exclude_etfs=1`),
      ]);
      const movers = mv.movers || [];
      const matches = sim.matches || [];
      $("movStatus").textContent = `Found ${movers.length} big movers and ${matches.length} A+ look-alike setups today.`;

      $("moversBody").innerHTML = movers.length ? movers.map((m) => {
        const traits = (m.t0_candles && m.t0_candles.length ? m.t0_candles : (m.pre_dna?.candle_patterns || [])).slice(0, 2).join(", ");
        return `
        <tr>
          <td><strong>${m.symbol}</strong></td>
          <td class="up">+${fmtNum(m.move_pct)}%</td>
          <td class="muted">${m.move_date || m.date || "—"}</td>
          <td class="muted wrap-cell" style="font-size:11px;" title="${m.story || ""}">${traits || m.story || "—"}</td>
          <td><button type="button" class="btn btn-info btn-sm" onclick="window.__rateFromNse('${m.symbol}')">Rate</button></td>
        </tr>
      `;
      }).join("") : `<tr><td colspan="5" class="muted">No movers found in this window.</td></tr>`;

      $("lookAlikeBody").innerHTML = matches.length ? matches.map((s) => `
        <tr>
          <td><strong>${s.symbol}</strong></td>
          <td><span class="badge b-sb">${s.similarity_pct ?? s.similarity_score ?? 0}%</span></td>
          <td>₹${fmtNum(s.close)}</td>
          <td class="muted wrap-cell" style="font-size:11px;">${(s.traits || s.matched_traits || []).slice(0, 3).join(", ") || "—"}</td>
          <td><button type="button" class="btn btn-info btn-sm" onclick="window.__rateFromNse('${s.symbol}')">Rate</button></td>
        </tr>
      `).join("") : `<tr><td colspan="5" class="muted">No look-alike setups today.</td></tr>`;
    } catch (e) {
      toast(e.message);
    } finally {
      hideLoader();
    }
  }

  async function runScreener(quiet = false) {
    const strat = $("scrStrategy").value;
    const tf = $("scrTimeframe").value;
    const sig = $("scrSignal").value;
    if (!quiet) showLoader("Running live strategy scan...", `${strat} on ${tf}`);
    try {
      const data = await api(`/api/screener?strategy=${encodeURIComponent(strat)}&timeframe=${encodeURIComponent(tf)}&signal=${encodeURIComponent(sig)}&force=1`);
      const rows = data.results || [];
      $("scrStatus").textContent = `${rows.length} matches (${sig}) · Updated ${new Date().toLocaleTimeString()}`;
      $("scrBody").innerHTML = rows.length ? rows.map((r) => `
        <tr>
          <td><strong>${r.symbol}</strong></td>
          <td><span class="badge ${r.signal === "BUY" ? "b-sb" : r.signal === "SELL" ? "b-s" : "b-h"}">${r.signal}</span></td>
          <td><strong>${r.score ?? r.composite_score ?? "—"}</strong></td>
          <td>₹${fmtNum(r.entry ?? r.ltp)}</td>
          <td class="${(r.change_pct || 0) >= 0 ? "up" : "down"}">${fmtPct(r.change_pct)}</td>
          <td>${fmtNum(r.indicators?.rsi_14, 1)}</td>
          <td class="mono">${fmtNum(r.entry ?? r.plan?.entry)} / <span class="down">${fmtNum(r.stop_loss ?? r.plan?.stop_loss)}</span> / <span class="up">${fmtNum(r.target ?? r.plan?.target)}</span></td>
          <td>
            <button type="button" class="btn btn-ghost btn-sm" onclick="window.__openChart('NSE:${r.symbol}:CASH','${tf}')">Chart</button>
            <button type="button" class="btn btn-info btn-sm" onclick="window.__openShield('${r.symbol}','${tf === "1d" ? "swing" : "intraday"}')">Risk</button>
          </td>
        </tr>
      `).join("") : `<tr><td colspan="8" class="muted">No ${sig} signals right now for this strategy.</td></tr>`;
    } catch (e) {
      toast(e.message);
    } finally {
      if (!quiet) hideLoader();
    }
  }

  // ==================== TAB 3: RISK SHIELD & PAPER ====================
  async function runRiskShield() {
    const sym = ($("shSymbol").value || "").trim().toUpperCase();
    const cap = Number($("shCapital").value || 100000);
    const mode = $("shMode").value;
    const mood = $("shMood").value;
    if (!sym) return toast("Enter a stock symbol");

    showLoader(`Checking ${sym} with 6 Safety Gates...`, "Calculating safe Qty, Entry, Stop-Loss & Targets");
    try {
      const res = await api("/api/pretrade/check", {
        method: "POST",
        body: JSON.stringify({ symbol: sym, exchange: "NSE", capital: cap, mode, mood }),
      });
      if (!res.ok) throw new Error(res.error || "Check failed");
      STATE.shieldPlan = res;
      const gates = (res.checks || []).map((g) => `
        <div class="check-row">
          <strong>${g.status === "PASS" ? "✅" : g.status === "BLOCK" ? "🛑" : "⚠️"} ${g.gate || g.name}</strong>
          <span class="muted">${g.detail || ""}</span>
        </div>
      `).join("");

      const vUp = (res.verdict || "").toUpperCase();
      const vbCls = vUp === "GO" || vUp === "PROCEED" ? "vb-yes" : vUp.includes("NO") || vUp === "BLOCKED" ? "vb-no" : "vb-wait";
      const safeQty = res.safe_qty ?? res.recommended_qty ?? 0;
      const t2 = res.target_2 ?? res.target;
      $("shieldResult").innerHTML = `
        <div class="verdict-banner ${vbCls}">
          <div><strong>${res.verdict}</strong> — ${res.verdict_msg || res.entry_advice || ""}</div>
          <span class="badge ${ratingBadgeClass(res.rating)}">${res.rating || ""} · Max Risk ₹${fmtNum(res.max_loss_if_sl, 0)}</span>
        </div>
        <div class="metrics-5">
          <div class="metric-box"><small>Exact Safe Qty</small><strong>${safeQty} shares</strong><small>Uses ₹${fmtNum(res.capital_required, 0)}</small></div>
          <div class="metric-box"><small>Buy Around</small><strong>₹${fmtNum(res.entry)}</strong></div>
          <div class="metric-box"><small>Stop-Loss</small><strong class="down">₹${fmtNum(res.stop_loss)}</strong></div>
          <div class="metric-box"><small>Target 1</small><strong class="up">₹${fmtNum(res.target_1)}</strong></div>
          <div class="metric-box"><small>Final Target</small><strong class="up">₹${fmtNum(t2)}</strong></div>
        </div>
        <div class="muted" style="font-size:12px;margin-bottom:10px;"><strong>Hold:</strong> ${res.hold_time || "—"} · <strong>Rule:</strong> ${res.invalidation || "Follow Stop-Loss"}</div>
        <div class="card-actions">
          <button type="button" class="btn btn-primary btn-sm" id="btnSaveJournal">Save to Journal</button>
          <button type="button" class="btn btn-info btn-sm" onclick="window.__paperBuy('${sym}',${res.entry},${res.stop_loss},${res.target_1 || res.target},${safeQty || 1})">Paper Buy (${safeQty || 1})</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick="window.__openChart('NSE:${sym}:CASH','${mode === "swing" ? "1d" : "15m"}')">View Chart</button>
          <button type="button" class="btn btn-ghost btn-sm" id="btnToggleGates">6-Gate Details ▾</button>
        </div>
        <div id="shieldGatesBox" class="checks-list hidden">${gates}</div>
      `;
      $("btnToggleGates").onclick = () => $("shieldGatesBox").classList.toggle("hidden");
      $("btnSaveJournal").onclick = async () => {
        try {
          await api("/api/journal/add", {
            method: "POST",
            body: JSON.stringify({
              symbol: sym,
              side: res.side || "BUY",
              qty: safeQty || 1,
              entry: res.entry,
              stop_loss: res.stop_loss,
              target: res.target_1 || res.target,
              verdict: res.verdict,
              mood,
              notes: res.verdict_msg || "",
            }),
          });
          toast("Saved plan to Trade Journal");
          loadPaperAndJournal();
        } catch (e) { toast(e.message); }
      };
    } catch (e) {
      toast(e.message);
    } finally {
      hideLoader();
    }
  }

  async function loadPaperAndJournal() {
    try {
      const [port, jrn] = await Promise.all([api("/api/portfolio"), api("/api/journal")]);
      const p = port.paper || {};
      const st = jrn.stats || {};
      $("paperKpis").innerHTML = `
        <div class="kpi-card"><small>Paper Equity</small><strong>₹${fmtNum(p.equity || 100000, 0)}</strong></div>
        <div class="kpi-card"><small>Available Cash</small><strong>₹${fmtNum(p.cash || 100000, 0)}</strong></div>
        <div class="kpi-card"><small>Today P&amp;L</small><strong class="${(p.realized_pnl || 0) >= 0 ? "up" : "down"}">₹${fmtNum(p.realized_pnl || 0)}</strong></div>
        <div class="kpi-card"><small>Journal Win Rate</small><strong>${fmtNum(st.win_rate || 0, 0)}% (${st.total || 0} trades)</strong></div>
      `;

      const pos = p.positions || [];
      $("paperPosBody").innerHTML = pos.length ? pos.map((x) => `
        <tr>
          <td><strong>${x.symbol}</strong></td>
          <td>${x.side}</td>
          <td>${x.qty}</td>
          <td>₹${fmtNum(x.avg_price)} / ₹${fmtNum(x.ltp)}</td>
          <td class="${(x.unrealized_pnl || 0) >= 0 ? "up" : "down"}">₹${fmtNum(x.unrealized_pnl || 0)}</td>
          <td><button type="button" class="btn btn-danger btn-sm" onclick="window.__closePosition(${x.id})">Exit</button></td>
        </tr>
      `).join("") : `<tr><td colspan="6" class="muted">No open paper positions.</td></tr>`;

      const entries = jrn.entries || [];
      $("journalBody").innerHTML = entries.length ? entries.slice(0, 12).map((e) => `
        <tr>
          <td><strong>${e.symbol}</strong></td>
          <td class="mono">₹${fmtNum(e.entry)} / <span class="down">₹${fmtNum(e.stop_loss)}</span></td>
          <td class="muted">${e.mood || "—"}</td>
          <td>${e.status}</td>
          <td class="${(e.pnl || 0) >= 0 ? "up" : "down"}">${e.pnl != null ? "₹" + fmtNum(e.pnl) : "—"}</td>
          <td>${e.status === "OPEN" ? `<button type="button" class="btn btn-primary btn-sm" onclick="window.__closeJournal(${e.id},'WIN')">Win</button> <button type="button" class="btn btn-danger btn-sm" onclick="window.__closeJournal(${e.id},'LOSS')">Loss</button>` : "Closed"}</td>
        </tr>
      `).join("") : `<tr><td colspan="6" class="muted">No journal trades yet.</td></tr>`;
    } catch { /* ignore */ }
  }

  // ==================== TAB 4: CHART ====================
  async function loadChart() {
    const key = $("chSymbol").value;
    const tf = $("chTimeframe").value;
    if (!key) return;
    const parts = key.split(":");
    const exch = parts.length > 1 ? parts[0] : "NSE";
    const sym = parts.length > 1 ? parts[1] : key;
    const seg = parts.length > 2 ? parts[2] : "CASH";
    showLoader("Loading chart...", `${sym} (${tf})`);
    try {
      const data = await api(`/api/chart?symbol=${encodeURIComponent(sym)}&exchange=${encodeURIComponent(exch)}&segment=${encodeURIComponent(seg)}&timeframe=${encodeURIComponent(tf)}&force=1`);
      drawChart(data);
    } catch (e) {
      toast(e.message);
    } finally {
      hideLoader();
    }
  }

  function drawChart(data) {
    const candles = data.candles || [];
    const ind = data.indicators || {};
    const pa = data.price_action || {};
    const snap = data.latest || data.snapshot || {};
    $("chartTitle").textContent = `${data.symbol} · ₹${fmtNum(snap.ltp)} (${fmtPct(snap.change_pct)}) · ${data.timeframe} · ${(data.source || "yahoo").toUpperCase()}`;

    // Snapshot sidebar
    const items = [
      ["LTP", `₹${fmtNum(snap.ltp)}`],
      ["RSI (14)", fmtNum(snap.rsi_14, 1)],
      ["ADX (14)", fmtNum(snap.adx_14, 1)],
      ["ATR (14)", fmtNum(snap.atr_14, 2)],
      ["VWAP", fmtNum(snap.vwap)],
      ["Supertrend", snap.supertrend ? `${snap.supertrend_dir > 0 ? "▲" : "▼"} ${fmtNum(snap.supertrend)}` : "—"],
      ["EMA 20", fmtNum(snap.ema_20)],
      ["OBV", snap.obv_trend || "—"],
    ];
    $("chartSnapGrid").innerHTML = items.map(([k, v]) => `<div class="snap-item"><small>${k}</small><strong>${v}</strong></div>`).join("");

    const canvas = $("priceCanvas");
    const ctx = canvas.getContext("2d");
    const W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    if (!candles.length) return;

    const padL = 14, padR = 64, padT = 16, padB = 26;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const slice = candles.slice(-110);
    const offset = candles.length - slice.length;

    let minP = Infinity, maxP = -Infinity;
    slice.forEach((c) => { minP = Math.min(minP, c.low); maxP = Math.max(maxP, c.high); });
    const rng = Math.max(0.05, maxP - minP);
    minP -= rng * 0.06; maxP += rng * 0.06;

    const xOf = (i) => padL + ((i + 0.5) / slice.length) * plotW;
    const yOf = (p) => padT + ((maxP - p) / (maxP - minP)) * plotH;

    // Grid & Y-axis labels
    ctx.strokeStyle = "rgba(148,163,184,0.2)";
    ctx.fillStyle = "#64748b";
    ctx.font = "11px monospace";
    for (let g = 0; g <= 4; g++) {
      const py = padT + (g / 4) * plotH;
      const pv = maxP - (g / 4) * (maxP - minP);
      ctx.beginPath(); ctx.moveTo(padL, py); ctx.lineTo(W - padR, py); ctx.stroke();
      ctx.fillText(pv.toFixed(1), W - padR + 6, py + 4);
    }

    // X-axis timestamps
    const step = Math.max(1, Math.floor(slice.length / 6));
    for (let i = 0; i < slice.length; i += step) {
      const lbl = (slice[i].timestamp || "").slice(5, 16);
      ctx.fillText(lbl, xOf(i) - 24, H - 6);
    }

    // Candles
    const bw = Math.max(2, (plotW / slice.length) * 0.62);
    slice.forEach((c, i) => {
      const up = c.close >= c.open;
      const col = up ? "#10b981" : "#ef4444";
      const x = xOf(i);
      ctx.strokeStyle = col;
      ctx.beginPath(); ctx.moveTo(x, yOf(c.high)); ctx.lineTo(x, yOf(c.low)); ctx.stroke();
      const y1 = yOf(Math.max(c.open, c.close));
      const y2 = yOf(Math.min(c.open, c.close));
      ctx.fillStyle = col;
      ctx.fillRect(x - bw / 2, y1, bw, Math.max(1.5, y2 - y1));
    });

    const drawLine = (arr, color) => {
      if (!arr) return;
      ctx.strokeStyle = color; ctx.lineWidth = 1.5; ctx.beginPath();
      let started = false;
      for (let i = 0; i < slice.length; i++) {
        const v = arr[offset + i];
        if (v == null) continue;
        const x = xOf(i), y = yOf(v);
        if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
      }
      ctx.stroke(); ctx.lineWidth = 1;
    };

    if ($("ovEma").checked) {
      drawLine(ind.ema_9, "#0284c7");
      drawLine(ind.ema_20, "#f59e0b");
      drawLine(ind.ema_50, "#8b5cf6");
    }
    if ($("ovVwap").checked) drawLine(ind.vwap, "#ec4899");
    if ($("ovSt").checked) drawLine(ind.supertrend, "#14b8a6");

    if ($("ovCpr").checked && pa.cpr) {
      [["tc", "#0284c7"], ["bc", "#0284c7"], ["pdh", "#10b981"], ["pdl", "#ef4444"]].forEach(([k, col]) => {
        const val = pa.cpr[k];
        if (!val || val < minP || val > maxP) return;
        ctx.strokeStyle = col; ctx.setLineDash([4, 4]);
        ctx.beginPath(); ctx.moveTo(padL, yOf(val)); ctx.lineTo(W - padR, yOf(val)); ctx.stroke();
        ctx.setLineDash([]);
      });
    }

    if ($("ovDiv").checked && pa.rsi_divergence) {
      [["bullish", "#059669", "BULL DIV"], ["bearish", "#dc2626", "BEAR DIV"]].forEach(([k, col, lbl]) => {
        const d = pa.rsi_divergence[k];
        if (!d) return;
        const i1 = d.idx1 - offset, i2 = d.idx2 - offset;
        if (i2 < 0 || i1 >= slice.length) return;
        ctx.strokeStyle = col; ctx.lineWidth = 2.2;
        ctx.beginPath(); ctx.moveTo(xOf(Math.max(0, i1)), yOf(d.p1)); ctx.lineTo(xOf(i2), yOf(d.p2)); ctx.stroke();
        ctx.lineWidth = 1;
        ctx.fillStyle = col; ctx.fillText(lbl, xOf(i2) - 20, yOf(d.p2) + (k === "bullish" ? 14 : -8));
      });
    }

    // RSI pane
    const rCanvas = $("rsiCanvas");
    const rCtx = rCanvas.getContext("2d");
    const RW = rCanvas.width, RH = rCanvas.height;
    rCtx.clearRect(0, 0, RW, RH);
    const rsiArr = ind.rsi_14 || [];
    rCtx.strokeStyle = "rgba(148,163,184,0.25)";
    [30, 50, 70].forEach((lv) => {
      const y = 10 + ((100 - lv) / 100) * (RH - 20);
      rCtx.beginPath(); rCtx.moveTo(padL, y); rCtx.lineTo(RW - padR, y); rCtx.stroke();
      rCtx.fillStyle = "#64748b"; rCtx.font = "10px monospace"; rCtx.fillText(String(lv), RW - padR + 6, y + 3);
    });
    rCtx.strokeStyle = "#0284c7"; rCtx.lineWidth = 1.6; rCtx.beginPath();
    let rStart = false;
    for (let i = 0; i < slice.length; i++) {
      const v = rsiArr[offset + i];
      if (v == null) continue;
      const x = xOf(i), y = 10 + ((100 - v) / 100) * (RH - 20);
      if (!rStart) { rCtx.moveTo(x, y); rStart = true; } else rCtx.lineTo(x, y);
    }
    rCtx.stroke();

    if ($("ovDiv").checked && pa.rsi_divergence) {
      [["bullish", "#059669"], ["bearish", "#dc2626"]].forEach(([k, col]) => {
        const d = pa.rsi_divergence[k];
        if (!d) return;
        const i1 = d.idx1 - offset, i2 = d.idx2 - offset;
        if (i2 < 0 || i1 >= slice.length) return;
        const y1 = 10 + ((100 - d.r1) / 100) * (RH - 20);
        const y2 = 10 + ((100 - d.r2) / 100) * (RH - 20);
        rCtx.strokeStyle = col; rCtx.lineWidth = 2.0;
        rCtx.beginPath(); rCtx.moveTo(xOf(Math.max(0, i1)), y1); rCtx.lineTo(xOf(i2), y2); rCtx.stroke();
        rCtx.lineWidth = 1;
      });
    }
  }

  // ==================== TAB 5: SETTINGS ====================
  function renderWatchlist() {
    const wl = STATE.watchlist || [];
    $("wlChips").innerHTML = wl.map((w) => `
      <span class="wl-chip">${w.symbol} <button type="button" onclick="window.__removeWl('${w.symbol}','${w.exchange}')">×</button></span>
    `).join("");

    const chSel = $("chSymbol");
    const prev = chSel.value;
    chSel.innerHTML = wl.map((w) => `<option value="${w.exchange}:${w.symbol}:${w.segment}">${w.symbol} (${w.exchange})</option>`).join("");
    if (prev && [...chSel.options].some((o) => o.value === prev)) chSel.value = prev;
  }

  async function loadGrowwStatus() {
    try {
      const g = await api("/api/groww/status");
      $("growwStatusBox").innerHTML = `
        <div><strong>Mode:</strong> ${g.trading_mode || "paper"}</div>
        <div><strong>Groww SDK Installed:</strong> ${g.sdk_installed ? "Yes" : "No (using Yahoo Finance live)"}</div>
        <div><strong>Connected:</strong> ${g.connected ? "Yes" : "No — add GROWW_AUTH_TOKEN in .env when ready"}</div>
      `;
    } catch { $("growwStatusBox").textContent = "Status unavailable"; }
  }

  // ==================== GLOBAL ACTIONS ====================
  window.__openShield = (sym, mode = "swing") => {
    $("shSymbol").value = sym;
    $("shMode").value = mode;
    switchTab("shield");
    loadPaperAndJournal();
    runRiskShield();
  };

  window.__openChart = (key, tf = "15m") => {
    const sel = $("chSymbol");
    if (![...sel.options].some((o) => o.value === key)) {
      const sym = key.split(":")[1] || key;
      sel.add(new Option(`${sym} (NSE)`, key));
    }
    sel.value = key;
    $("chTimeframe").value = tf;
    switchTab("chart");
    loadChart();
  };

  window.__rateFromNse = (sym) => {
    switchTab("picks");
    rateInstant(sym);
  };

  window.__tryShield = (sym) => {
    $("shSymbol").value = sym;
    runRiskShield();
  };

  window.__paperBuy = async (sym, entry, sl, target, qty) => {
    return window.__paperOrder(sym, "BUY", entry, sl, target, qty);
  };

  window.__paperOrder = async (sym, side, entry, sl, target, qty = 1) => {
    try {
      const res = await api("/api/orders", {
        method: "POST",
        body: JSON.stringify({
          symbol: sym, exchange: "NSE", segment: "CASH",
          side, qty: Math.max(1, Number(qty || 1)),
          order_type: "LIMIT", price: entry, stop_loss: sl, target,
          strategy_id: "v2_manual",
        }),
      });
      toast(res.remark || `Paper ${side} placed for ${sym}`);
      loadPaperAndJournal();
    } catch (e) { toast(e.message); }
  };

  window.__closePosition = async (id) => {
    try {
      const res = await api("/api/positions/close", { method: "POST", body: JSON.stringify({ position_id: id }) });
      toast(res.remark || "Position closed");
      loadPaperAndJournal();
    } catch (e) { toast(e.message); }
  };

  window.__closeJournal = async (id, outcome) => {
    try {
      await api("/api/journal/close", { method: "POST", body: JSON.stringify({ id, outcome, pnl: outcome === "WIN" ? 1000 : -1000 }) });
      toast(`Marked ${outcome}`);
      loadPaperAndJournal();
    } catch (e) { toast(e.message); }
  };

  window.__removeWl = async (sym, exch) => {
    try {
      const res = await api("/api/watchlist/remove", { method: "POST", body: JSON.stringify({ symbol: sym, exchange: exch }) });
      const wlRes = await api("/api/watchlist");
      STATE.watchlist = wlRes.watchlist || [];
      renderWatchlist();
      toast(res.message || (res.ok ? `Removed ${sym}` : `Could not remove ${sym} (built-in)`));
    } catch (e) { toast(e.message); }
  };

  // ==================== BOOTSTRAP ====================
  async function init() {
    applyTheme(STATE.theme);

    document.querySelectorAll(".theme-btn").forEach((b) => {
      b.onclick = () => applyTheme(b.dataset.themeChoice);
    });
    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.onclick = () => {
        switchTab(b.dataset.tab);
        if (b.dataset.tab === "shield") loadPaperAndJournal();
        if (b.dataset.tab === "chart" && $("chSymbol").value) loadChart();
        if (b.dataset.tab === "settings") loadGrowwStatus();
      };
    });
    document.querySelectorAll(".subtab-btn").forEach((b) => {
      b.onclick = () => switchSubtab(b.dataset.sub);
    });

    // Pick & Analyze events
    $("btnRateInstant").onclick = () => rateInstant();
    $("instantSymbol").addEventListener("keydown", (e) => { if (e.key === "Enter") rateInstant(); });
    $("btnAnalyzeWatchlist").onclick = () => loadSimplePicks(true);
    $("picksSearch").oninput = renderPicksGrid;
    document.querySelectorAll("#picksFilterPills .filter-pill").forEach((p) => {
      p.onclick = () => {
        document.querySelectorAll("#picksFilterPills .filter-pill").forEach((x) => x.classList.remove("active"));
        p.classList.add("active");
        STATE.picksFilter = p.dataset.filter;
        renderPicksGrid();
      };
    });
    $("picksAutoRefresh").onchange = () => {
      clearInterval(STATE.picksTimer);
      const sec = Number($("picksAutoRefresh").value || 0);
      if (sec > 0) STATE.picksTimer = setInterval(() => loadSimplePicks(true), sec * 1000);
    };

    // Discover NSE events
    $("btnScanNse").onclick = scanNse;
    $("btnNseLivePrices").onclick = fetchNseLivePrices;
    $("btnSyncBhav").onclick = syncBhavcopy;
    $("btnFindMovers").onclick = findMoversAndLookAlikes;
    $("btnRunScreener").onclick = () => runScreener(false);
    $("scrAutoRefresh").onchange = () => {
      clearInterval(STATE.scrTimer);
      const sec = Number($("scrAutoRefresh").value || 0);
      if (sec > 0) STATE.scrTimer = setInterval(() => runScreener(true), sec * 1000);
    };

    // Risk Shield & Chart & Settings events
    $("btnRunShield").onclick = runRiskShield;
    $("btnRefreshPaper").onclick = loadPaperAndJournal;
    $("btnRefreshChart").onclick = loadChart;
    ["ovEma", "ovVwap", "ovSt", "ovCpr", "ovDiv"].forEach((id) => {
      $(id).onchange = loadChart;
    });

    $("btnAddWl").onclick = async () => {
      const sym = ($("wlAddInput").value || "").trim().toUpperCase();
      if (!sym) return;
      showLoader(`Adding ${sym}...`, "Validating symbol on Yahoo Finance");
      try {
        await api("/api/watchlist/add", { method: "POST", body: JSON.stringify({ symbol: sym, exchange: "NSE", segment: "CASH" }) });
        const wlRes = await api("/api/watchlist");
        STATE.watchlist = wlRes.watchlist || [];
        $("wlAddInput").value = "";
        renderWatchlist();
        toast(`Added ${sym} to watchlist`);
      } catch (e) { toast(e.message); } finally { hideLoader(); }
    };

    $("btnSaveRisk").onclick = async () => {
      try {
        await api("/api/risk", {
          method: "POST",
          body: JSON.stringify({
            max_risk_per_trade_pct: Number($("rkMaxRisk").value),
            max_daily_loss_inr: Number($("rkDailyLoss").value),
            max_open_positions: Number($("rkMaxPos").value),
          }),
        });
        $("settingsStatus").textContent = "Risk limits saved.";
        toast("Risk limits updated");
      } catch (e) { toast(e.message); }
    };

    $("btnResetPaper").onclick = async () => {
      try {
        await api("/api/paper/reset", { method: "POST", body: JSON.stringify({ initial_capital: 100000 }) });
        toast("Paper account reset to ₹1,00,000");
        loadPaperAndJournal();
      } catch (e) { toast(e.message); }
    };

    // Load initial metadata
    try {
      const meta = await api("/api/meta");
      STATE.meta = meta;
      STATE.watchlist = meta.watchlist || [];
      renderWatchlist();
      $("scrStrategy").innerHTML = (meta.strategies || []).map((s) => `<option value="${s.id}">${s.name}</option>`).join("");
      const hasDiv = (meta.strategies || []).some((s) => s.id === "rsi_divergence");
      if (hasDiv) $("scrStrategy").value = "rsi_divergence";
      if (meta.risk) {
        $("rkMaxRisk").value = meta.risk.max_risk_per_trade_pct ?? 1.5;
        $("rkDailyLoss").value = meta.risk.max_daily_loss_inr ?? 3000;
        $("rkMaxPos").value = meta.risk.max_open_positions ?? 3;
      }
    } catch (e) { toast("Failed to load app metadata"); }

    loadMarketMood();
    loadSimplePicks(false);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
