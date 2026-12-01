/* Tariff Optimizer — Interactive Client (Home Assistant Ingress compatible) */
(function () {
  "use strict";

  const state = {
    simulation: null,
    advisor: null,
    advisorScenariosById: {},
    marketCatalog: null,
    tariffsList: [],
    selectedBreakdownTariffId: null,
    debounceTimer: null,
    inHaAddon: false,
    energyEntities: [],
    powerEntities: [],
    selectedEntities: {
      "cfg-import": "",
      "cfg-export": "",
      "cfg-solar-prod": "",
      "cfg-ev": "",
      "cfg-heating": "",
      "cfg-freezer": "",
      "cfg-peak": "",
    },
  };

  const fmtEur = (n) =>
    new Intl.NumberFormat("fr-FR", {
      style: "currency",
      currency: "EUR",
      maximumFractionDigits: 0,
    }).format(n);

  const fmtEurExact = (n) =>
    new Intl.NumberFormat("fr-FR", {
      style: "currency",
      currency: "EUR",
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(n);

  const fmtNum = (n, decimals = 0) =>
    new Intl.NumberFormat("fr-FR", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    }).format(n);

  const fmtSignedEur = (n) => {
    const prefix = n > 0 ? "+" : "";
    return `${prefix}${fmtEurExact(n)}`;
  };

  const APPLIANCE_COLORS = {
    heating: "#334155",
    ev: "#1d4ed8",
    other: "#64748b",
    freezer: "#0d7a5f",
  };

  const $ = (id) => document.getElementById(id);

  async function api(path, options = {}) {
    const resp = await fetch(`./api${path}`, options);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `Erreur HTTP ${resp.status}`);
    }
    return data;
  }

  /* ------------------ Tab Navigation ------------------ */
  function switchTab(target) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const active = b.dataset.tab === target;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `panel-${target}`);
    });
    if (state.simulation) {
      if (target === "compare") renderMonthlyChart(state.simulation);
      if (target === "solar") {
        renderSolarTab(state.simulation);
        renderBatteryTab(state.simulation);
      }
      if (target === "advisor") {
        ensureMarketCatalogLoaded();
        runAdvisorNow();
      }
      if (target === "appliances") {
        renderHourlyChart(state.simulation);
        renderAnomaliesTab(state.simulation);
      }
    }
  }

  function initTabs() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
  }

  /* ------------------ Params Collection ------------------ */
  function getWhatIfParams() {
    return {
      subscribed_kva: parseInt($("sel-kva").value, 10) || 9,
      current_tariff_id: $("sel-current-tariff").value || "edf_bleu_base",
      ev_shift_to_hc_pct: parseFloat($("inp-ev-hc").value) || 0,
      ev_shift_to_solar_pct: parseFloat($("inp-ev-solar").value) || 0,
      heating_red_curtailment_pct: parseFloat($("inp-heat-red").value) || 0,
      generic_hp_to_hc_pct: parseFloat($("inp-gen-hc").value) || 0,
      battery_capacity_kwh: parseFloat($("inp-battery").value) || 0,
      battery_price_eur: parseFloat($("inp-battery-price").value) || 0,
      battery_lifespan_years: parseInt($("inp-battery-life").value, 10) || 12,
      battery_roundtrip_eff: 0.9,
      battery_max_power_kw: parseFloat($("inp-battery-power").value) || 3.0,
      battery_grid_arbitrage: Boolean($("inp-battery-arb").checked),
      solar_mode: $("sel-solar-mode").value || "oa_sell",
      solar_export_price_eur: parseFloat($("inp-oa-price").value) || 0.1,
      virtual_battery_monthly_eur: parseFloat($("inp-vb-monthly").value) || 12,
      virtual_battery_turpe_eur: parseFloat($("inp-vb-turpe").value) || 0.055,
      existing_solar_south_kwp: parseFloat($("inp-ex-south").value) || 0,
      existing_solar_east_kwp: parseFloat($("inp-ex-east").value) || 0,
      existing_solar_west_kwp: parseFloat($("inp-ex-west").value) || 0,
      existing_solar_tilt_deg: parseInt($("inp-ex-tilt").value, 10) || 30,
      solar_add_south_kwp: parseFloat($("inp-sol-south").value) || 0,
      solar_add_east_kwp: parseFloat($("inp-sol-east").value) || 0,
      solar_add_west_kwp: parseFloat($("inp-sol-west").value) || 0,
      solar_add_price_eur: parseFloat($("inp-sol-price").value) || 0,
      solar_add_tilt_deg: parseInt($("inp-sol-tilt").value, 10) || 30,
      solar_add_lifespan_years: parseInt($("inp-sol-life").value, 10) || 25,
      solar_latitude: parseFloat($("inp-sol-lat").value) || 46.5,
    };
  }

  function updateSliderLabels() {
    $("val-oa-price").textContent = `${fmtNum(parseFloat($("inp-oa-price").value), 3)} €/kWh`;
    $("val-ev-hc").textContent = `${$("inp-ev-hc").value} %`;
    $("val-ev-solar").textContent = `${$("inp-ev-solar").value} %`;
    $("val-heat-red").textContent = `${$("inp-heat-red").value} %`;
    $("val-gen-hc").textContent = `${$("inp-gen-hc").value} %`;
    $("val-battery").textContent = `${$("inp-battery").value} kWh`;
    $("val-sol-south").textContent = `${fmtNum(parseFloat($("inp-sol-south").value) || 0, 1)} kWc`;
    $("val-sol-east").textContent = `${fmtNum(parseFloat($("inp-sol-east").value) || 0, 1)} kWc`;
    $("val-sol-west").textContent = `${fmtNum(parseFloat($("inp-sol-west").value) || 0, 1)} kWc`;

    const mode = $("sel-solar-mode").value;
    $("group-oa-price").classList.toggle("hidden", mode !== "oa_sell");
    $("group-vb-params").classList.toggle("hidden", mode !== "virtual_battery");
  }

  function scheduleSimulate() {
    updateSliderLabels();
    clearTimeout(state.debounceTimer);
    $("sim-status").textContent = "Calcul...";
    state.debounceTimer = setTimeout(runSimulationNow, 110);
  }

  async function runSimulationNow() {
    try {
      const sim = await api("/simulate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(getWhatIfParams()),
      });
      state.simulation = sim;
      renderAll(sim);
      $("sim-status").textContent = `${sim.dataset.days_count} jours analysés`;
    } catch (err) {
      $("sim-status").textContent = "Erreur";
      console.error(err);
    }
  }

  /* ------------------ Renderers ------------------ */
  function renderAll(sim) {
    renderHeader(sim);
    renderKpis(sim);
    renderTariffsTable(sim);
    renderMonthlyChart(sim);
    renderSolarTab(sim);
    renderBatteryTab(sim);
    renderAppliancesTab(sim);
    renderHourlyChart(sim);
    renderAnomaliesTab(sim);
    renderExpensiveDays(sim);
    renderKvaTable(sim);
  }

  function renderHeader(sim) {
    const d = sim.dataset;
    const stepTxt = d.step_minutes ? `pas ${d.step_minutes} min` : "pas 60 min";
    $("dataset-subtitle").textContent =
      `Du ${d.start_date} au ${d.end_date} · ${fmtNum(d.hours_count)} h (${stepTxt}) · Tempo : ${d.tempo_days_blue}B / ${d.tempo_days_white}W / ${d.tempo_days_red}R`;
    $("source-badge").textContent = d.source;
    $("source-badge").title = d.source;

    const banner = $("demo-ha-banner");
    if (banner) {
      const isDemo = String(d.source || "").toLowerCase().includes("démo");
      banner.classList.toggle("hidden", !(state.inHaAddon && isDemo));
    }
  }

  function renderKpis(sim) {
    const best = sim.tariffs.find((t) => t.tariff_id === sim.best_tariff_id) || sim.tariffs[0];
    const current = sim.tariffs.find((t) => t.tariff_id === sim.current_tariff_id) || best;

    $("kpi-best-name").textContent = best.name;
    $("kpi-best-total").textContent = `${fmtEurExact(best.net_total_eur)} net (${fmtNum(best.avg_kwh_price_eur, 3)} €/kWh)`;

    const savEl = $("kpi-savings");
    if (sim.annual_savings_eur > 0.5) {
      savEl.textContent = `${fmtEurExact(sim.annual_savings_eur)} / an`;
      savEl.className = "kpi-value mono text-emerald";
    } else {
      savEl.textContent = "0,00 € (déjà optimal)";
      savEl.className = "kpi-value mono";
    }
    $("kpi-current-ref").textContent = `Actuel (${current.name}) : ${fmtEurExact(current.net_total_eur)}`;

    const be = sim.breakeven;
    $("kpi-hc-share").textContent = `${fmtNum(be.current_hc_share_pct, 1)} % HC`;
    $("kpi-hc-target").textContent = `seuil ${fmtNum(be.hphc_breakeven_pct, 1)} %`;
    $("kpi-hc-verdict").textContent = be.is_hphc_profitable
      ? "HP/HC bat déjà le tarif Base sur votre profil."
      : `Il manque ${fmtNum(be.hphc_breakeven_pct - be.current_hc_share_pct, 1)} pts d'HC pour battre Base.`;

    $("kpi-import-kwh").textContent = `${fmtNum(sim.solar_summary.total_import_kwh)} kWh`;
    $("kpi-export-kwh").textContent =
      `Injection solaire : ${fmtNum(sim.solar_summary.total_export_kwh)} kWh · VE : ${fmtNum(sim.dataset.total_ev_kwh)} kWh`;

    const bat = sim.battery_analysis;
    const sa = sim.solar_analysis;
    const hasAddedPv = Boolean(sa && sa.added_total_kwp > 0.01);
    const hasBat = Boolean(bat);
    const solMini = $("solar-mini-roi");
    const solCta = $("solar-mini-cta");

    if (hasAddedPv || hasBat) {
      solMini.classList.remove("hidden");
      solCta.classList.add("hidden");
      const parts = [];
      if (hasAddedPv) parts.push(`+${fmtNum(sa.added_total_kwp, 1)} kWc`);
      if (hasBat) parts.push(`Bat. ${fmtNum(bat.capacity_kwh, 0)} kWh`);
      const gain = sa ? sa.combined_annual_net_savings_eur : bat.annual_net_savings_eur;
      const pb = sa ? sa.combined_payback_years : bat.payback_years;
      const pbTxt = pb !== null ? `${fmtNum(pb, 1)} ans` : "—";
      $("solar-roi-summary").innerHTML =
        `<strong>${parts.join(" + ")}</strong> · +${fmtEur(gain)}/an · ROI <strong>${pbTxt}</strong>`;
      if (hasBat) {
        $("battery-feedback").textContent =
          `Batterie : ${fmtNum(bat.solar_surplus_capture_pct, 0)} % du surplus solaire capté (${fmtNum(bat.total_discharged_kwh)} kWh restitués/an).`;
      } else {
        $("battery-feedback").textContent =
          `Extension active (+${fmtNum(sa.added_prod_kwh, 0)} kWh/an) · ajoutez une batterie dans Solaire & Batterie.`;
      }
    } else {
      solMini.classList.add("hidden");
      solCta.classList.remove("hidden");
      $("battery-feedback").textContent =
        "Configurez votre extension solaire et votre batterie dans l'onglet Solaire & Batterie.";
    }
  }

  function renderTariffsTable(sim) {
    const tbody = $("tariffs-tbody");
    tbody.innerHTML = "";

    sim.tariffs.forEach((t) => {
      const isBest = t.tariff_id === sim.best_tariff_id;
      const isCurrent = t.tariff_id === sim.current_tariff_id;

      const tr = document.createElement("tr");
      if (isBest) tr.classList.add("row-best");
      if (isCurrent) tr.classList.add("row-current");

      const badges = [];
      if (isBest) badges.push(`<span class="badge badge-best">Optimal</span>`);
      if (isCurrent) badges.push(`<span class="badge badge-current">Actuel</span>`);

      const solarCell =
        sim.params.solar_mode === "virtual_battery"
          ? `+${fmtEurExact(t.virtual_battery_cost_eur)} BV`
          : t.solar_revenue_eur > 0
          ? `−${fmtEurExact(t.solar_revenue_eur)}`
          : "0,00 €";

      const deltaClass =
        t.delta_vs_current_eur < -0.5
          ? "text-emerald"
          : t.delta_vs_current_eur > 0.5
          ? "text-crimson"
          : "text-muted";

      tr.innerHTML = `
        <td>
          <div class="offer-cell">
            <div class="offer-name-row">
              <span class="offer-title">${escapeHtml(t.name)}</span>
              ${badges.join("")}
            </div>
            <span class="offer-sub">${escapeHtml(t.description)}</span>
          </div>
        </td>
        <td class="num">${fmtEurExact(t.subscription_eur)}</td>
        <td class="num">${fmtEurExact(t.energy_cost_eur)}</td>
        <td class="num ${t.solar_revenue_eur > 0 ? "text-amber" : "text-muted"}">${solarCell}</td>
        <td class="num"><strong>${fmtEurExact(t.net_total_eur)}</strong></td>
        <td class="num ${deltaClass}"><strong>${isCurrent ? "Réf." : fmtSignedEur(t.delta_vs_current_eur)}</strong></td>
        <td class="num text-muted">${fmtNum(t.avg_kwh_price_eur, 4)} €</td>
      `;
      tbody.appendChild(tr);
    });
  }

  /* ------------------ SVG Charts (Offline-Ready, Crisp) ------------------ */
  function renderMonthlyChart(sim) {
    const container = $("chart-monthly");
    const legendEl = $("monthly-legend");
    const months = sim.months;
    if (!months.length) return;

    const current = sim.tariffs.find((t) => t.tariff_id === sim.current_tariff_id) || sim.tariffs[0];
    const best = sim.tariffs.find((t) => t.tariff_id === sim.best_tariff_id) || sim.tariffs[0];
    const tempo = sim.tariffs.find((t) => t.type === "tempo");

    const series = [
      { key: current.tariff_id, label: `Actuel (${shortName(current.name)})`, color: "#475569", data: current.monthly_totals },
    ];
    if (best.tariff_id !== current.tariff_id) {
      series.push({ key: best.tariff_id, label: `Optimal (${shortName(best.name)})`, color: "#0d7a5f", data: best.monthly_totals });
    }
    if (tempo && tempo.tariff_id !== current.tariff_id && tempo.tariff_id !== best.tariff_id) {
      series.push({ key: tempo.tariff_id, label: "EDF Tempo", color: "#1d4ed8", data: tempo.monthly_totals });
    }

    legendEl.innerHTML = series
      .map((s) => `<span class="legend-item"><span class="legend-swatch" style="background:${s.color}"></span>${escapeHtml(s.label)}</span>`)
      .join("");

    const W = 820;
    const H = 270;
    const pad = { top: 18, right: 16, bottom: 34, left: 54 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    let minVal = 0;
    let maxVal = 10;
    series.forEach((s) => {
      months.forEach((m) => {
        const v = s.data[m] ?? 0;
        if (v < minVal) minVal = v;
        if (v > maxVal) maxVal = v;
      });
    });
    maxVal = Math.ceil(maxVal / 25) * 25 || 50;
    minVal = Math.floor(minVal / 25) * 25;
    const range = maxVal - minVal || 1;
    const yScale = (v) => pad.top + plotH - ((v - minVal) / range) * plotH;
    const zeroY = yScale(0);

    const groupW = plotW / months.length;
    const barGap = 3;
    const barW = Math.min(18, (groupW - 14 - barGap * (series.length - 1)) / series.length);

    let gridLines = "";
    const steps = 4;
    for (let i = 0; i <= steps; i++) {
      const val = minVal + (range * i) / steps;
      const y = yScale(val);
      gridLines += `
        <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="${Math.abs(val) < 0.01 ? "#cbd5e1" : "#ecece5"}" stroke-width="1"/>
        <text x="${pad.left - 8}" y="${y + 4}" text-anchor="end" fill="#788291" font-size="11" font-family="JetBrains Mono, monospace">${Math.round(val)} €</text>
      `;
    }

    let bars = "";
    let xLabels = "";
    months.forEach((m, mIdx) => {
      const groupStart = pad.left + mIdx * groupW + (groupW - (series.length * barW + (series.length - 1) * barGap)) / 2;
      series.forEach((s, sIdx) => {
        const v = s.data[m] ?? 0;
        const x = groupStart + sIdx * (barW + barGap);
        const y = v >= 0 ? yScale(v) : zeroY;
        const h = Math.max(1, Math.abs(yScale(v) - zeroY));
        bars += `<rect class="chart-bar" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="2.5" fill="${s.color}" opacity="0.92" data-tip="${escapeAttr(`${formatMonth(m)} · ${s.label} : ${fmtEurExact(v)}`)}"/>`;
      });
      const cx = pad.left + mIdx * groupW + groupW / 2;
      xLabels += `<text x="${cx.toFixed(1)}" y="${H - 10}" text-anchor="middle" fill="#64748b" font-size="11">${formatMonthShort(m)}</text>`;
    });

    container.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Comparaison mensuelle des coûts">${gridLines}${bars}${xLabels}</svg>`;
    bindTooltips(container);
  }

  function renderHourlyChart(sim) {
    const container = $("chart-hourly");
    const legendEl = $("hourly-legend");
    const pts = sim.hourly_profile;
    if (!pts.length) return;

    const layers = [
      { key: "freezer_kwh", label: "Congélateur", color: "#0d7a5f" },
      { key: "other_kwh", label: "Talon & Autres", color: "#94a3b8" },
      { key: "heating_kwh", label: "Chauffage", color: "#334155" },
      { key: "ev_kwh", label: "VE", color: "#1d4ed8" },
    ];

    legendEl.innerHTML =
      layers.map((l) => `<span class="legend-item"><span class="legend-swatch" style="background:${l.color}"></span>${l.label}</span>`).join("") +
      `<span class="legend-item"><span class="legend-swatch" style="background:#d97706"></span>Injection solaire</span>`;

    const W = 920;
    const H = 285;
    const pad = { top: 18, right: 20, bottom: 34, left: 52 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    let maxPos = 0.5;
    let maxNeg = 0.2;
    pts.forEach((p) => {
      const sum = p.freezer_kwh + p.other_kwh + p.heating_kwh + p.ev_kwh;
      if (sum > maxPos) maxPos = sum;
      if (p.grid_export_kwh > maxNeg) maxNeg = p.grid_export_kwh;
    });
    maxPos = Math.ceil(maxPos * 2) / 2;
    maxNeg = Math.ceil(maxNeg * 2) / 2;
    const totalRange = maxPos + maxNeg;
    const yScale = (v) => pad.top + ((maxPos - v) / totalRange) * plotH;
    const zeroY = yScale(0);

    const stepW = plotW / 24;
    const barW = Math.max(8, stepW * 0.62);

    let grid = "";
    const ticks = [maxPos, maxPos / 2, 0, -maxNeg];
    ticks.forEach((tv) => {
      const y = yScale(tv);
      grid += `
        <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="${tv === 0 ? "#94a3b8" : "#ecece5"}" stroke-width="${tv === 0 ? 1.2 : 1}"/>
        <text x="${pad.left - 8}" y="${y + 4}" text-anchor="end" fill="#788291" font-size="11" font-family="JetBrains Mono, monospace">${fmtNum(Math.abs(tv), 1)} kWh</text>
      `;
    });

    let shapes = "";
    let labels = "";
    pts.forEach((p, idx) => {
      const x = pad.left + idx * stepW + (stepW - barW) / 2;
      let acc = 0;
      const tipParts = [
        `<strong>${String(p.hour).padStart(2, "0")}h00</strong>`,
        `Soutirage moy. : ${fmtNum(p.grid_import_kwh, 2)} kWh`,
        `Chauffage : ${fmtNum(p.heating_kwh, 2)} kWh · VE : ${fmtNum(p.ev_kwh, 2)} kWh`,
        `Injection solaire : ${fmtNum(p.grid_export_kwh, 2)} kWh`,
      ];
      const tip = tipParts.join("<br/>");

      layers.forEach((l) => {
        const val = p[l.key] || 0;
        if (val > 0.001) {
          const yTop = yScale(acc + val);
          const yBot = yScale(acc);
          shapes += `<rect x="${x.toFixed(1)}" y="${yTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, yBot - yTop).toFixed(1)}" fill="${l.color}" opacity="0.9" data-tip="${escapeAttr(tip)}"/>`;
          acc += val;
        }
      });

      if (p.grid_export_kwh > 0.005) {
        const yBot = yScale(-p.grid_export_kwh);
        shapes += `<rect x="${x.toFixed(1)}" y="${zeroY.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, yBot - zeroY).toFixed(1)}" rx="2" fill="#d97706" opacity="0.88" data-tip="${escapeAttr(tip)}"/>`;
      }

      if (idx % 2 === 0) {
        labels += `<text x="${(x + barW / 2).toFixed(1)}" y="${H - 10}" text-anchor="middle" fill="#64748b" font-size="11">${String(p.hour).padStart(2, "0")}h</text>`;
      }
    });

    container.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Profil horaire moyen 24h">${grid}${shapes}${labels}</svg>`;
    bindTooltips(container);
  }

  /* ------------------ Tab 2: Appliances & Solar ------------------ */
  function renderAppliancesTab(sim) {
    const sel = $("sel-breakdown-tariff");
    const prev = state.selectedBreakdownTariffId || sim.best_tariff_id;
    sel.innerHTML = sim.tariffs
      .map((t) => `<option value="${escapeAttr(t.tariff_id)}">${escapeHtml(t.name)}</option>`)
      .join("");
    sel.value = sim.tariffs.some((t) => t.tariff_id === prev) ? prev : sim.best_tariff_id;
    state.selectedBreakdownTariffId = sel.value;

    const chosen = sim.tariffs.find((t) => t.tariff_id === sel.value) || sim.tariffs[0];
    const barsEl = $("appliance-bars");
    barsEl.innerHTML = chosen.appliance_breakdown
      .map((a) => {
        const color = APPLIANCE_COLORS[a.key] || "#334155";
        return `
          <div class="appliance-row">
            <div class="appliance-row-head">
              <span class="appliance-name">${escapeHtml(a.label)}</span>
              <span class="appliance-nums mono">
                <strong>${fmtEurExact(a.cost_eur)}</strong> (${fmtNum(a.share_cost_pct, 1)} %) · ${fmtNum(a.kwh, 0)} kWh
              </span>
            </div>
            <div class="bar-track">
              <div class="bar-fill" style="width:${Math.min(100, a.share_cost_pct)}%; background:${color};"></div>
            </div>
          </div>
        `;
      })
      .join("");

    const s = sim.solar_summary;
    const metrics = [
      { label: "Surplus solaire injecté (brut)", val: `${fmtNum(s.total_export_kwh)} kWh` },
      { label: "Surplus capté par VE (What-If)", val: `${fmtNum(s.ev_solar_charged_kwh)} kWh` },
      { label: "Autoconso gagnée (Batterie phys.)", val: `${fmtNum(s.battery_self_consumed_kwh)} kWh` },
      { label: "Surplus restant vendu / injecté", val: `${fmtNum(s.export_remaining_kwh)} kWh` },
      { label: "Revenu revente OA Solaire", val: fmtEurExact(s.solar_revenue_eur) },
      { label: "Batterie virtuelle (stocké / restitué)", val: `${fmtNum(s.virtual_battery_stored_kwh)} / ${fmtNum(s.virtual_battery_drawn_kwh)} kWh` },
    ];
    $("solar-metrics-grid").innerHTML = metrics
      .map(
        (m) => `
          <div class="mini-metric">
            <span class="mini-metric-label">${m.label}</span>
            <strong class="mini-metric-val mono">${m.val}</strong>
          </div>
        `
      )
      .join("");
  }

  function renderExpensiveDays(sim) {
    const tbody = $("expensive-days-tbody");
    tbody.innerHTML = sim.top_expensive_days
      .map((d) => {
        const cls = d.tempo_color === "RED" ? "badge-red" : d.tempo_color === "WHITE" ? "badge-white" : "badge-blue";
        const lbl = d.tempo_color === "RED" ? "Rouge" : d.tempo_color === "WHITE" ? "Blanc" : "Bleu";
        return `
          <tr>
            <td class="mono">${d.date}</td>
            <td><span class="badge ${cls}">${lbl}</span></td>
            <td class="num">${fmtNum(d.total_kwh, 1)} kWh</td>
            <td class="num">${fmtNum(d.heating_kwh, 1)} kWh</td>
            <td class="num">${fmtNum(d.ev_kwh, 1)} kWh</td>
            <td class="num text-amber">${fmtNum(d.export_kwh, 1)} kWh</td>
            <td class="num"><strong>${fmtEurExact(d.cost_current_eur)}</strong></td>
            <td class="num text-emerald">${fmtEurExact(d.cost_best_eur)}</td>
            <td class="num">${fmtEurExact(d.cost_tempo_eur)}</td>
          </tr>
        `;
      })
      .join("");
  }

  /* ------------------ Tab 3: kVA Table ------------------ */
  function renderKvaTable(sim) {
    const tbody = $("kva-tbody");
    const curKva = sim.params.subscribed_kva;
    tbody.innerHTML = sim.kva_analysis
      .map((k) => {
        const isCur = k.kva === curKva;
        const deltaCls =
          k.delta_subscription_vs_current_eur < -0.5
            ? "text-emerald"
            : k.delta_subscription_vs_current_eur > 0.5
            ? "text-crimson"
            : "text-muted";
        return `
          <tr class="${isCur ? "row-current" : ""}">
            <td><strong>${k.kva} kVA</strong> ${isCur ? '<span class="badge badge-current">Actuel</span>' : ""}</td>
            <td class="num">${fmtEurExact(k.annual_subscription_eur)}</td>
            <td class="num ${deltaCls}">${isCur ? "Réf." : fmtSignedEur(k.delta_subscription_vs_current_eur)}</td>
            <td class="num ${k.hours_exceeded > 40 ? "text-crimson" : ""}">${k.hours_exceeded} h</td>
            <td class="num">${k.days_exceeded} j</td>
            <td class="num">${k.max_excess_kw > 0 ? `+${fmtNum(k.max_excess_kw, 2)} kW` : "—"}</td>
            <td class="num">${k.hours_exceeded > 0 ? `${fmtNum(k.sheddable_with_ev_or_heating_pct, 0)} %` : "100 %"}</td>
            <td>${escapeHtml(k.recommendation)}</td>
          </tr>
        `;
      })
      .join("");
  }

  /* ------------------ Tab 2: Solar Production & Extension ------------------ */
  function renderSolarTab(sim) {
    const sa = sim.solar_analysis;
    if (!sa) return;

    const hasFullExisting = Boolean(sa.has_production_sensor || sa.existing_prod_is_estimated);

    const noSensorBanner = $("solar-no-sensor-banner");
    if (noSensorBanner) {
      noSensorBanner.classList.toggle("hidden", Boolean(sa.has_production_sensor));
      if (!sa.has_production_sensor) {
        $("solar-no-sensor-text").innerHTML = sa.existing_prod_is_estimated
          ? `Capteur de production cumulée PV non lié : la production actuelle est <strong>estimée d'après vos ${fmtNum(sa.existing_configured_kwp, 1)} kWc déclarés</strong> + votre export réseau. Liez votre compteur <strong>cumulatif (kWh)</strong> d'onduleur dans <strong>Sources HA</strong> pour des mesures exactes.`
          : `Capteur de production solaire cumulée non configuré : seul le surplus injecté est mesuré. Configurez vos panneaux actuels ci-dessous (estimation auto) ou liez votre compteur <strong>cumulatif (kWh)</strong> d'onduleur dans <strong>Sources HA</strong>.`;
      }
    }

    // Source status pill & existing config hint
    const srcPill = $("sol-ex-source-pill");
    if (sa.has_production_sensor) {
      srcPill.textContent = "Mesuré (capteur HA)";
      srcPill.style.background = "#e7f5f0";
      srcPill.style.color = "#0d7a5f";
    } else if (sa.existing_prod_is_estimated) {
      srcPill.textContent = `Estimé (${fmtNum(sa.existing_configured_kwp, 1)} kWc)`;
      srcPill.style.background = "#fef4e4";
      srcPill.style.color = "#c97308";
    } else {
      srcPill.textContent = "Injection seule";
      srcPill.style.background = "#eceef2";
      srcPill.style.color = "#4c5563";
    }

    if (sa.existing_configured_kwp > 0.05) {
      const parts = [];
      if (sa.existing_south_kwp > 0) parts.push(`${fmtNum(sa.existing_south_kwp, 1)} kWc Sud`);
      if (sa.existing_east_kwp > 0) parts.push(`${fmtNum(sa.existing_east_kwp, 1)} kWc Est`);
      if (sa.existing_west_kwp > 0) parts.push(`${fmtNum(sa.existing_west_kwp, 1)} kWc Ouest`);
      $("sol-ex-config-hint").textContent =
        `Existant déclaré : ${parts.join(" + ")} (inclinaison ${sa.existing_tilt_deg}°) — calibration météo exacte active.`;
    } else {
      $("sol-ex-config-hint").textContent =
        `Mode auto (0 kWc) : puissance existante estimée à ~${fmtNum(sa.estimated_existing_kwp, 1)} kWc d'après vos données.`;
    }

    // 1. Existing installation telemetry
    $("sol-ex-prod").textContent = `${fmtNum(sa.existing_prod_kwh, 0)} kWh`;
    const yieldTxt =
      sa.existing_specific_yield_kwh_per_kwp !== null
        ? ` · ${fmtNum(sa.existing_specific_yield_kwh_per_kwp, 0)} kWh/kWc/an`
        : "";
    if (sa.existing_configured_kwp > 0.05) {
      $("sol-ex-kwp").textContent =
        `${fmtNum(sa.existing_configured_kwp, 1)} kWc déclarés${yieldTxt}`;
    } else if (sa.has_production_sensor) {
      $("sol-ex-kwp").textContent =
        `~${fmtNum(sa.estimated_existing_kwp, 1)} kWc estimés${yieldTxt}`;
    } else {
      $("sol-ex-kwp").textContent =
        `Surplus injecté seul (est. ~${fmtNum(sa.estimated_existing_kwp, 1)} kWc)`;
    }

    $("sol-ex-sc").textContent = hasFullExisting
      ? `${fmtNum(sa.existing_self_consumption_rate_pct, 1)} %`
      : "—";
    $("sol-ex-sc-kwh").textContent = hasFullExisting
      ? `${fmtNum(sa.existing_self_consumed_kwh, 0)} kWh autoconso. · ${fmtNum(sa.existing_export_kwh, 0)} kWh injectés`
      : `${fmtNum(sa.existing_export_kwh, 0)} kWh injectés (capteur PV non lié)`;

    $("sol-ex-auto").textContent = hasFullExisting
      ? `${fmtNum(sa.existing_autoproduction_rate_pct, 1)} %`
      : "—";

    $("sol-ex-savings").textContent = `${fmtEurExact(sa.existing_annual_savings_eur)} / an`;
    $("sol-ex-ref").textContent = `Sur offre optimale : ${shortName(sa.reference_tariff_name)}`;

    // 2. Extension KPI strip
    const extKpis = $("solar-ext-kpis");
    if (sa.added_total_kwp > 0.01) {
      extKpis.classList.remove("hidden");
      const pbEl = $("sol-add-payback");
      if (sa.payback_years !== null) {
        pbEl.textContent = `${fmtNum(sa.payback_years, 1)} ans`;
        pbEl.className = `kpi-value mono ${sa.payback_years <= sa.lifespan_years ? "text-emerald" : "text-crimson"}`;
      } else {
        pbEl.textContent = "Non rentable";
        pbEl.className = "kpi-value mono text-crimson";
      }
      $("sol-add-amort").textContent =
        `+${fmtNum(sa.added_total_kwp, 1)} kWc · ${fmtEur(sa.purchase_price_eur)} (${fmtEurExact(sa.amortized_annual_cost_eur)}/an sur ${sa.lifespan_years} ans)`;

      const savEl = $("sol-add-savings");
      savEl.textContent = `${sa.annual_net_savings_eur >= 0 ? "+" : ""}${fmtEurExact(sa.annual_net_savings_eur)} / an`;
      savEl.className = `kpi-value mono ${sa.annual_net_savings_eur > 0 ? "text-emerald" : "text-crimson"}`;
      $("sol-add-savings-detail").textContent =
        `Import évité : ${fmtEur(sa.annual_import_savings_eur)} · Revente OA : +${fmtEur(sa.annual_export_revenue_eur)}`;

      $("sol-add-prod").textContent = `+${fmtNum(sa.added_prod_kwh, 0)} kWh/an`;
      const lcoeTxt = sa.lcoe_eur_per_kwh !== null ? `${fmtNum(sa.lcoe_eur_per_kwh, 3)} €/kWh` : "—";
      const profCls = sa.net_profit_over_lifespan_eur >= 0 ? "text-emerald" : "text-crimson";
      $("sol-add-lcoe").innerHTML =
        `LCOE <strong>${lcoeTxt}</strong> · Bilan ${sa.lifespan_years} ans : <strong class="${profCls}">${fmtSignedEur(sa.net_profit_over_lifespan_eur)}</strong>`;

      $("sol-new-rates").textContent = hasFullExisting
        ? `Autoprod ${fmtNum(sa.existing_autoproduction_rate_pct, 1)} % → ${fmtNum(sa.new_autoproduction_rate_pct, 1)} %`
        : `${fmtNum(sa.added_prod_kwh > 0 ? (sa.added_self_consumed_kwh / sa.added_prod_kwh) * 100 : 0, 1)} % autoconso. ajout`;
      $("sol-add-sc-split").textContent = hasFullExisting
        ? `Autoconso : ${fmtNum(sa.existing_self_consumption_rate_pct, 1)} % → ${fmtNum(sa.new_self_consumption_rate_pct, 1)} % · Ajout : ${fmtNum(sa.added_self_consumed_kwh, 0)} kWh autoconso.`
        : `Extension : ${fmtNum(sa.added_self_consumed_kwh, 0)} kWh autoconsommés · ${fmtNum(sa.added_export_kwh, 0)} kWh injectés`;
    } else {
      extKpis.classList.add("hidden");
    }

    // 3. Charts
    renderSolarHourlyChart(sa);
    renderSolarMonthlyChart(sa);

    // 4. Orientation Duel table
    const benchKwp = sa.added_total_kwp > 0.05 ? sa.added_total_kwp : 1.6;
    const benchPrice = sa.purchase_price_eur > 0 ? sa.purchase_price_eur : 1800;
    const modeLabels = {
      oa_sell: `Revente OA (${fmtNum(sim.params.solar_export_price_eur, 3)} €/kWh)`,
      virtual_battery: "Batterie virtuelle",
      none: "Sans revente (CACSI)",
    };
    $("solar-duel-sub").textContent =
      `Comparaison pour +${fmtNum(benchKwp, 1)} kWc · ${fmtEur(benchPrice)} · Inclinaison ${sa.tilt_deg}° · Offre ${shortName(sa.reference_tariff_name)} · ${modeLabels[sim.params.solar_mode] || sim.params.solar_mode}`;

    $("solar-duel-tbody").innerHTML = sa.orientation_comparison
      .map((sc, idx) => {
        const isTop = idx === 0;
        const pbStr = sc.payback_years !== null ? `${fmtNum(sc.payback_years, 1)} ans` : "—";
        const pbCls =
          sc.payback_years !== null && sc.payback_years <= sa.lifespan_years
            ? "text-emerald"
            : "text-crimson";
        const profCls = sc.net_profit_lifespan_eur >= 0 ? "text-emerald" : "text-crimson";
        const isActive =
          sa.added_total_kwp > 0.05 &&
          Math.abs(sa.added_south_kwp - sc.south_kwp) < 0.05 &&
          Math.abs(sa.added_east_kwp - sc.east_kwp) < 0.05 &&
          Math.abs(sa.added_west_kwp - sc.west_kwp) < 0.05;
        return `
          <tr class="${isTop ? "row-best" : ""}">
            <td>
              <strong>${escapeHtml(sc.label)}</strong>
              ${isTop ? ' <span class="badge badge-best">Optimal</span>' : ""}
              ${isActive ? ' <span class="badge badge-current">Actif</span>' : ""}
            </td>
            <td class="num">${fmtNum(sc.south_kwp, 1)} / ${fmtNum(sc.east_kwp, 1)} / ${fmtNum(sc.west_kwp, 1)}</td>
            <td class="num">${fmtNum(sc.added_prod_kwh, 0)} kWh</td>
            <td class="num text-emerald">${fmtNum(sc.added_self_consumed_kwh, 0)} kWh</td>
            <td class="num"><strong>${fmtNum(sc.self_consumption_rate_pct, 1)} %</strong></td>
            <td class="num">${fmtNum(sc.added_export_kwh, 0)} kWh</td>
            <td class="num text-emerald"><strong>+${fmtEurExact(sc.annual_net_savings_eur)}</strong></td>
            <td class="num ${pbCls}"><strong>${pbStr}</strong></td>
            <td class="num ${profCls}"><strong>${fmtSignedEur(sc.net_profit_lifespan_eur)}</strong></td>
            <td class="num">
              <button type="button" class="btn-text sol-apply-duel-btn" data-s="${sc.south_kwp}" data-e="${sc.east_kwp}" data-w="${sc.west_kwp}">Appliquer</button>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  function renderSolarHourlyChart(sa) {
    const container = $("chart-solar-hourly");
    const pts = sa.hourly_curve;
    if (!pts || !pts.length) return;

    const hasAddedS = sa.added_south_kwp > 0.01;
    const hasAddedE = sa.added_east_kwp > 0.01;
    const hasAddedW = sa.added_west_kwp > 0.01;
    const hasBat = pts.some(
      (p) =>
        (p.battery_charge_solar_kwh || 0) > 0.001 ||
        (p.battery_charge_grid_kwh || 0) > 0.001 ||
        (p.battery_discharge_kwh || 0) > 0.001
    );
    const hasBatGrid = pts.some((p) => (p.battery_charge_grid_kwh || 0) > 0.001);

    $("solar-hourly-legend").innerHTML = `
      <span class="legend-item"><span class="legend-swatch" style="background:#d97706"></span>${sa.has_production_sensor || sa.existing_prod_is_estimated ? "Existant" : "Surplus existant"}</span>
      ${hasAddedS ? '<span class="legend-item"><span class="legend-swatch" style="background:#f59e0b"></span>+Sud</span>' : ""}
      ${hasAddedE ? '<span class="legend-item"><span class="legend-swatch" style="background:#0284c7"></span>+Est</span>' : ""}
      ${hasAddedW ? '<span class="legend-item"><span class="legend-swatch" style="background:#7c3aed"></span>+Ouest</span>' : ""}
      ${hasBat ? '<span class="legend-item"><span class="legend-swatch" style="background:#0d7a5f"></span>Décharge batterie</span>' : ""}
      ${hasBat ? '<span class="legend-item"><span class="legend-swatch" style="background:#0891b2"></span>Charge bat. (surplus)</span>' : ""}
      ${hasBatGrid ? '<span class="legend-item"><span class="legend-swatch" style="background:#1d4ed8"></span>Charge bat. (HC)</span>' : ""}
      <span class="legend-item"><span class="legend-swatch" style="background:#141920"></span>Conso maison</span>
    `;

    const W = 520;
    const H = hasBat ? 270 : 250;
    const pad = { top: 18, right: 16, bottom: 32, left: 46 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    let maxPos = 0.5;
    let maxNeg = 0.0;
    pts.forEach((p) => {
      const dis = p.battery_discharge_kwh || 0;
      const chTot = (p.battery_charge_solar_kwh || 0) + (p.battery_charge_grid_kwh || 0);
      maxPos = Math.max(maxPos, p.total_prod_kwh + dis, p.gross_load_kwh);
      maxNeg = Math.max(maxNeg, chTot);
    });
    maxPos = Math.ceil(maxPos * 4) / 4;
    maxNeg = hasBat ? Math.max(0.25, Math.ceil(maxNeg * 4) / 4) : 0.0;
    const totalSpan = maxPos + maxNeg;

    const xSlot = (i) => pad.left + (i / 24) * plotW;
    const slotW = plotW / 24;
    const barW = Math.max(8, slotW * 0.72);
    const yPos = (v) => pad.top + ((maxPos - v) / totalSpan) * plotH;

    let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Courbe solaire et batterie 24 heures">`;

    // Positive horizontal grid lines
    const posTicks = 4;
    for (let t = 0; t <= posTicks; t++) {
      const val = (maxPos * t) / posTicks;
      const y = yPos(val);
      const isZero = t === 0;
      svg += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="${isZero && hasBat ? "#94a3b8" : "#e4e4dc"}" stroke-width="${isZero && hasBat ? "1.3" : "1"}" />`;
      svg += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#788291" font-family="JetBrains Mono, monospace">${fmtNum(val, 1)}</text>`;
    }
    if (hasBat && maxNeg > 0) {
      const negTicks = [maxNeg * 0.5, maxNeg];
      negTicks.forEach((nv) => {
        const y = yPos(-nv);
        svg += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="#e4e4dc" stroke-dasharray="3 3" />`;
        svg += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="#0891b2" font-family="JetBrains Mono, monospace">−${fmtNum(nv, 1)}</text>`;
      });
    }
    svg += `<text x="10" y="${pad.top - 4}" font-size="10" fill="#788291">kWh/h</text>`;

    const loadPts = [];
    pts.forEach((p, idx) => {
      const x = xSlot(idx) + (slotW - barW) / 2;
      const cx = xSlot(idx) + slotW / 2;
      loadPts.push(`${cx.toFixed(1)},${yPos(p.gross_load_kwh).toFixed(1)}`);

      const batChSol = p.battery_charge_solar_kwh || 0;
      const batChGrd = p.battery_charge_grid_kwh || 0;
      const batDis = p.battery_discharge_kwh || 0;
      const batSoc = p.battery_soc_pct || 0;

      const tip = escapeAttr(
        `<strong>${String(p.hour).padStart(2, "0")}h – ${String((p.hour + 1) % 24).padStart(2, "0")}h</strong><br>` +
          `Existant : ${fmtNum(p.existing_prod_kwh, 2)} kWh<br>` +
          (hasAddedS ? `+Sud : ${fmtNum(p.added_south_kwh, 2)} kWh<br>` : "") +
          (hasAddedE ? `+Est : ${fmtNum(p.added_east_kwh, 2)} kWh<br>` : "") +
          (hasAddedW ? `+Ouest : ${fmtNum(p.added_west_kwh, 2)} kWh<br>` : "") +
          `Total solaire : <strong>${fmtNum(p.total_prod_kwh, 2)} kWh</strong><br>` +
          (hasBat && batChSol > 0.001 ? `Charge bat. (surplus) : <strong>−${fmtNum(batChSol, 2)} kWh</strong><br>` : "") +
          (hasBat && batChGrd > 0.001 ? `Charge bat. (réseau HC) : −${fmtNum(batChGrd, 2)} kWh<br>` : "") +
          (hasBat && batDis > 0.001 ? `Décharge batterie : <strong>+${fmtNum(batDis, 2)} kWh</strong><br>` : "") +
          (hasBat ? `SOC moyen batterie : ${fmtNum(batSoc, 0)} %<br>` : "") +
          `Conso maison : ${fmtNum(p.gross_load_kwh, 2)} kWh`
      );

      // Positive stacked supply: Solar (Existing + South + East + West) + Battery Discharge
      let cum = 0;
      const stacks = [
        { val: p.existing_prod_kwh, color: "#d97706" },
        { val: p.added_south_kwh, color: "#f59e0b" },
        { val: p.added_east_kwh, color: "#0284c7" },
        { val: p.added_west_kwh, color: "#7c3aed" },
        { val: batDis, color: "#0d7a5f" },
      ];
      stacks.forEach((seg) => {
        if (seg.val <= 0.001) return;
        const yTop = yPos(cum + seg.val);
        const yBot = yPos(cum);
        svg += `<rect x="${x.toFixed(1)}" y="${yTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(0.8, yBot - yTop).toFixed(1)}" fill="${seg.color}" rx="1.5" opacity="0.88" class="tip-target" data-tip="${tip}" />`;
        cum += seg.val;
      });

      // Negative stacked battery charge (below 0 axis): Solar surplus first, then optional HC grid
      if (hasBat) {
        let negCum = 0;
        const negStacks = [
          { val: batChSol, color: "#0891b2" },
          { val: batChGrd, color: "#1d4ed8" },
        ];
        negStacks.forEach((seg) => {
          if (seg.val <= 0.001) return;
          const yTop = yPos(-negCum);
          const yBot = yPos(-(negCum + seg.val));
          svg += `<rect x="${x.toFixed(1)}" y="${yTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(0.8, yBot - yTop).toFixed(1)}" fill="${seg.color}" rx="1.5" opacity="0.86" class="tip-target" data-tip="${tip}" />`;
          negCum += seg.val;
        });
      }

      if (p.hour % 3 === 0) {
        svg += `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10.5" fill="#788291">${String(p.hour).padStart(2, "0")}h</text>`;
      }
    });

    // Gross load line overlay
    svg += `<polyline fill="none" stroke="#141920" stroke-width="2.2" points="${loadPts.join(" ")}" />`;
    pts.forEach((p, idx) => {
      const cx = xSlot(idx) + slotW / 2;
      const cy = yPos(p.gross_load_kwh);
      const batDis = p.battery_discharge_kwh || 0;
      const batCh = (p.battery_charge_solar_kwh || 0) + (p.battery_charge_grid_kwh || 0);
      const tip = escapeAttr(
        `<strong>${String(p.hour).padStart(2, "0")}h</strong><br>` +
          `Conso foyer : ${fmtNum(p.gross_load_kwh, 2)} kWh<br>` +
          `Production solaire : ${fmtNum(p.total_prod_kwh, 2)} kWh` +
          (hasBat && batDis > 0.001 ? `<br>Décharge batterie : +${fmtNum(batDis, 2)} kWh` : "") +
          (hasBat && batCh > 0.001 ? `<br>Charge batterie : −${fmtNum(batCh, 2)} kWh` : "")
      );
      svg += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="2.6" fill="#141920" class="tip-target" data-tip="${tip}" />`;
    });

    svg += `</svg>`;
    container.innerHTML = svg;
    bindTooltips(container);
  }

  function renderSolarMonthlyChart(sa) {
    const container = $("chart-solar-monthly");
    const pts = sa.monthly_curve;
    if (!pts || !pts.length) {
      container.innerHTML = `<p class="panel-sub" style="padding: 20px 0;">Aucune donnée mensuelle disponible sur cette période.</p>`;
      return;
    }

    const hasAdded = sa.added_total_kwp > 0.01;
    $("solar-monthly-legend").innerHTML = `
      <span class="legend-item"><span class="legend-swatch" style="background:#d97706"></span>Existant (kWh)</span>
      ${hasAdded ? '<span class="legend-item"><span class="legend-swatch" style="background:#0d7a5f"></span>Extension ajoutée (kWh)</span>' : ""}
      ${hasAdded ? '<span class="legend-item"><span class="legend-swatch" style="background:#141920"></span>Gain net mensuel (€)</span>' : ""}
    `;

    const W = 520;
    const H = 250;
    const pad = { top: 18, right: 44, bottom: 32, left: 48 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const maxKwh = Math.max(100, ...pts.map((p) => p.existing_prod_kwh + p.added_prod_kwh)) * 1.12;
    const maxEur = Math.max(10, ...pts.map((p) => Math.max(0, p.added_net_savings_eur))) * 1.18;

    const slotW = plotW / pts.length;
    const barW = Math.max(12, Math.min(28, slotW * 0.62));
    const yKwh = (v) => pad.top + plotH - (v / maxKwh) * plotH;
    const yEur = (v) => pad.top + plotH - (Math.max(0, v) / maxEur) * plotH;

    let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Production solaire mensuelle">`;

    for (let t = 0; t <= 4; t++) {
      const vK = (maxKwh * t) / 4;
      const y = yKwh(vK);
      svg += `<line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="#e4e4dc" />`;
      svg += `<text x="${pad.left - 8}" y="${y + 4}" text-anchor="end" font-size="10" fill="#788291" font-family="JetBrains Mono, monospace">${Math.round(vK)}</text>`;
      if (hasAdded) {
        const vE = (maxEur * t) / 4;
        svg += `<text x="${W - pad.right + 6}" y="${y + 4}" text-anchor="start" font-size="10" fill="#141920" font-family="JetBrains Mono, monospace">${Math.round(vE)}€</text>`;
      }
    }
    svg += `<text x="8" y="${pad.top - 4}" font-size="10" fill="#788291">kWh</text>`;

    const eurPts = [];
    pts.forEach((p, idx) => {
      const cx = pad.left + idx * slotW + slotW / 2;
      const x = cx - barW / 2;
      eurPts.push(`${cx.toFixed(1)},${yEur(p.added_net_savings_eur).toFixed(1)}`);

      const tip = escapeAttr(
        `<strong>${formatMonth(p.month)}</strong><br>` +
          `Existant : ${fmtNum(p.existing_prod_kwh, 0)} kWh<br>` +
          (hasAdded ? `Extension : +${fmtNum(p.added_prod_kwh, 0)} kWh<br>` : "") +
          `Autoconsommé : ${fmtNum(p.self_consumed_kwh, 0)} kWh · Injecté : ${fmtNum(p.exported_kwh, 0)} kWh` +
          (hasAdded ? `<br>Gain extension : <strong>+${fmtEurExact(p.added_net_savings_eur)}</strong>` : "")
      );

      // Existing bar
      const yExTop = yKwh(p.existing_prod_kwh);
      const hEx = pad.top + plotH - yExTop;
      if (hEx > 0.5) {
        svg += `<rect x="${x.toFixed(1)}" y="${yExTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${hEx.toFixed(1)}" fill="#d97706" rx="2" opacity="0.82" class="tip-target" data-tip="${tip}" />`;
      }
      // Added bar stacked on top
      if (p.added_prod_kwh > 0.1) {
        const yAddTop = yKwh(p.existing_prod_kwh + p.added_prod_kwh);
        const hAdd = yExTop - yAddTop;
        svg += `<rect x="${x.toFixed(1)}" y="${yAddTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, hAdd).toFixed(1)}" fill="#0d7a5f" rx="2" opacity="0.9" class="tip-target" data-tip="${tip}" />`;
      }

      svg += `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10.5" fill="#788291">${formatMonthShort(p.month)}</text>`;
    });

    if (hasAdded) {
      svg += `<polyline fill="none" stroke="#141920" stroke-width="2" points="${eurPts.join(" ")}" />`;
      pts.forEach((p, idx) => {
        const cx = pad.left + idx * slotW + slotW / 2;
        const cy = yEur(p.added_net_savings_eur);
        const tip = escapeAttr(`<strong>${formatMonth(p.month)}</strong><br>Gain net extension : +${fmtEurExact(p.added_net_savings_eur)}`);
        svg += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="3" fill="#141920" class="tip-target" data-tip="${tip}" />`;
      });
    }

    svg += `</svg>`;
    container.innerHTML = svg;
    bindTooltips(container);
  }

  /* ------------------ Step 3 (in Solar Tab): Battery & Solar Surplus ------------------ */
  function renderBatteryTab(sim) {
    const bat = sim.battery_analysis;
    const sa = sim.solar_analysis;
    const activeEl = $("battery-active-content");
    const combinedBanner = $("solar-bat-combined-banner");

    // Combined PV extension + Battery banner when both are active
    if (combinedBanner && sa && sa.added_total_kwp > 0.01 && bat) {
      combinedBanner.classList.remove("hidden");
      const pbTxt = sa.combined_payback_years !== null ? `${fmtNum(sa.combined_payback_years, 1)} ans` : "Non amorti";
      const hasFullEx = Boolean(sa.has_production_sensor || sa.existing_prod_is_estimated);
      const ratesTxt = hasFullEx
        ? ` · Autoconso globale <strong>${fmtNum(sa.existing_self_consumption_rate_pct, 1)} % → ${fmtNum(sa.new_self_consumption_rate_pct, 1)} %</strong> · Autoprod <strong>${fmtNum(sa.existing_autoproduction_rate_pct, 1)} % → ${fmtNum(sa.new_autoproduction_rate_pct, 1)} %</strong>`
        : "";
      $("solar-bat-combined-text").innerHTML =
        `<strong>Bilan combiné (+${fmtNum(sa.added_total_kwp, 1)} kWc + Batterie ${fmtNum(bat.capacity_kwh, 0)} kWh) :</strong> ` +
        `Investissement <strong>${fmtEur(sa.combined_investment_eur)}</strong> · Gain net combiné <strong>+${fmtEurExact(sa.combined_annual_net_savings_eur)}/an</strong> · ROI combiné <strong>${pbTxt}</strong>${ratesTxt}`;
    } else if (combinedBanner) {
      combinedBanner.classList.add("hidden");
    }

    if (!bat) {
      activeEl.classList.add("hidden");
      return;
    }

    activeEl.classList.remove("hidden");

    const modeTxt = bat.grid_arbitrage_enabled
      ? "Surplus solaire + Arbitrage réseau HC → HP/Rouge"
      : "100 % sur surplus solaire";
    $("bat-hdr-title").textContent =
      `Batterie ${fmtNum(bat.capacity_kwh, 0)} kWh (${fmtNum(bat.max_power_kw, 1)} kW) · ${fmtEur(bat.purchase_price_eur)} (${bat.lifespan_years} ans) — Référence : ${bat.reference_tariff_name}`;
    $("bat-hdr-sub").textContent =
      `${modeTxt} · Surplus dispo ${fmtNum(bat.available_solar_surplus_kwh)} kWh → Chargé solaire ${fmtNum(bat.total_charged_solar_kwh)} kWh (${fmtNum(bat.solar_surplus_capture_pct, 0)} %)` +
      (bat.total_charged_grid_kwh > 0.5 ? ` · Chargé réseau ${fmtNum(bat.total_charged_grid_kwh)} kWh` : "") +
      ` · Restitué ${fmtNum(bat.total_discharged_kwh)} kWh`;

    const pbEl = $("bat-kpi-payback");
    if (bat.payback_years !== null) {
      pbEl.textContent = `${fmtNum(bat.payback_years, 1)} ans`;
      pbEl.className = `kpi-value mono ${bat.payback_years <= bat.lifespan_years ? "text-emerald" : "text-crimson"}`;
    } else {
      pbEl.textContent = "Non rentable";
      pbEl.className = "kpi-value mono text-crimson";
    }
    $("bat-kpi-amort").textContent =
      `Amortissement linéaire : ${fmtEurExact(bat.amortized_annual_cost_eur)} / an sur ${bat.lifespan_years} ans`;

    const savEl = $("bat-kpi-savings");
    savEl.textContent = `${bat.annual_net_savings_eur >= 0 ? "+" : ""}${fmtEurExact(bat.annual_net_savings_eur)} / an`;
    savEl.className = `kpi-value mono ${bat.annual_net_savings_eur > 0 ? "text-emerald" : "text-crimson"}`;
    $("bat-kpi-savings-detail").textContent =
      `Éco. réseau ${fmtEur(bat.annual_gross_import_savings_eur)} − Manque OA ${fmtEur(bat.annual_lost_export_revenue_eur)}`;

    $("bat-kpi-capture").textContent = `${fmtNum(bat.solar_surplus_capture_pct, 1)} % du surplus`;
    const lcosTxt = bat.lcos_eur_per_kwh !== null ? `${fmtNum(bat.lcos_eur_per_kwh, 3)} €/kWh` : "—";
    const profCls = bat.net_profit_over_lifespan_eur >= 0 ? "text-emerald" : "text-crimson";
    $("bat-kpi-lcos-profit").innerHTML =
      `${fmtNum(bat.total_charged_solar_kwh, 0)} / ${fmtNum(bat.available_solar_surplus_kwh, 0)} kWh · LCOS <strong>${lcosTxt}</strong> · Bilan ${bat.lifespan_years} ans : <strong class="${profCls}">${fmtSignedEur(bat.net_profit_over_lifespan_eur)}</strong>`;

    const hasFullEx = Boolean(sa && (sa.has_production_sensor || sa.existing_prod_is_estimated));
    $("bat-kpi-cycles").textContent = `${fmtNum(bat.equivalent_full_cycles_per_year, 0)} cycles/an`;
    $("bat-kpi-days").textContent =
      `${bat.days_used} j actifs · ${bat.days_full_charge} j pleins (≥90%)` +
      (hasFullEx
        ? ` · Autoconso ${fmtNum(sa.new_self_consumption_rate_pct, 1)} % / Autoprod ${fmtNum(sa.new_autoproduction_rate_pct, 1)} %`
        : ` · ${fmtNum(bat.projected_lifetime_cycles, 0)} cycles sur ${bat.lifespan_years} ans`);

    renderBatteryHourlyChart(bat);
    renderBatteryMonthlyChart(bat);
    renderBatteryDailyChart(bat);

    $("bat-roi-tbody").innerHTML = bat.roi_by_tariff
      .map((r) => {
        const isRef = r.tariff_id === bat.reference_tariff_id;
        const pbStr = r.payback_years !== null ? `${fmtNum(r.payback_years, 1)} ans` : "—";
        const pbCls =
          r.payback_years !== null && r.payback_years <= bat.lifespan_years
            ? "text-emerald"
            : "text-crimson";
        const profClsRow = r.net_profit_over_lifespan_eur >= 0 ? "text-emerald" : "text-crimson";
        return `
          <tr class="${isRef ? "row-best" : ""}">
            <td>
              <strong>${escapeHtml(r.tariff_name)}</strong>
              ${isRef ? ' <span class="badge badge-best">Réf.</span>' : ""}
            </td>
            <td class="num">${fmtEurExact(r.cost_without_battery_eur)}</td>
            <td class="num">${fmtEurExact(r.cost_with_battery_eur)}</td>
            <td class="num text-emerald">+${fmtEurExact(r.gross_import_savings_eur)}</td>
            <td class="num text-amber">−${fmtEurExact(r.lost_export_revenue_eur)}</td>
            <td class="num ${r.annual_net_savings_eur > 0 ? "text-emerald" : "text-crimson"}"><strong>${fmtSignedEur(r.annual_net_savings_eur)}</strong></td>
            <td class="num">${fmtNum(r.equivalent_cycles_per_year, 0)}</td>
            <td class="num ${pbCls}"><strong>${pbStr}</strong></td>
            <td class="num ${profClsRow}"><strong>${fmtSignedEur(r.net_profit_over_lifespan_eur)}</strong></td>
          </tr>
        `;
      })
      .join("");
  }

  function renderBatteryHourlyChart(bat) {
    const container = $("chart-bat-hourly");
    const pts = bat.hourly_profile;
    if (!pts.length) return;

    $("bat-hourly-legend").innerHTML = `
      <span class="legend-item"><span class="legend-swatch" style="background:#d97706"></span>Charge solaire</span>
      ${bat.grid_arbitrage_enabled ? '<span class="legend-item"><span class="legend-swatch" style="background:#1d4ed8"></span>Charge HC</span>' : ""}
      <span class="legend-item"><span class="legend-swatch" style="background:#0d7a5f"></span>Décharge</span>
      <span class="legend-item"><span class="legend-swatch" style="background:#141920"></span>SOC moyen (%)</span>
    `;

    const W = 520;
    const H = 250;
    const pad = { top: 18, right: 44, bottom: 32, left: 46 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    let maxFlow = 0.5;
    pts.forEach((p) => {
      maxFlow = Math.max(maxFlow, p.avg_charge_solar_kwh + p.avg_charge_grid_kwh, p.avg_discharge_kwh);
    });
    maxFlow = Math.ceil(maxFlow * 2) / 2;

    const yFlow = (v) => pad.top + ((maxFlow - v) / (2 * maxFlow)) * plotH;
    const ySoc = (pct) => pad.top + plotH - (pct / 100) * plotH;
    const zeroY = yFlow(0);
    const stepW = plotW / 24;
    const barW = Math.max(6, stepW * 0.58);

    let grid = "";
    [0, 50, 100].forEach((pct) => {
      const y = ySoc(pct);
      grid += `
        <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="${pct === 50 ? "#cbd5e1" : "#ecece5"}" stroke-width="1"/>
        <text x="${W - pad.right + 6}" y="${y + 4}" text-anchor="start" fill="#4c5563" font-size="10.5" font-family="JetBrains Mono, monospace">${pct}%</text>
      `;
    });
    [maxFlow, 0, -maxFlow].forEach((v) => {
      const y = yFlow(v);
      grid += `<text x="${pad.left - 6}" y="${y + 4}" text-anchor="end" fill="#788291" font-size="10.5" font-family="JetBrains Mono, monospace">${v > 0 ? "+" : ""}${fmtNum(v, 1)}</text>`;
    });

    let bars = "";
    let labels = "";
    const socPoints = [];

    pts.forEach((p, idx) => {
      const cx = pad.left + idx * stepW + stepW / 2;
      const x = cx - barW / 2;
      const tip = [
        `<strong>${String(p.hour).padStart(2, "0")}h00</strong>`,
        `SOC moyen : <strong>${fmtNum(p.avg_soc_pct, 1)} %</strong>`,
        `Charge solaire : +${fmtNum(p.avg_charge_solar_kwh, 2)} kWh`,
        p.avg_charge_grid_kwh > 0 ? `Charge réseau HC : +${fmtNum(p.avg_charge_grid_kwh, 2)} kWh` : "",
        `Décharge : −${fmtNum(p.avg_discharge_kwh, 2)} kWh`,
      ]
        .filter(Boolean)
        .join("<br/>");

      let chAcc = 0;
      if (p.avg_charge_solar_kwh > 0.005) {
        const yT = yFlow(p.avg_charge_solar_kwh);
        bars += `<rect x="${x.toFixed(1)}" y="${yT.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, zeroY - yT).toFixed(1)}" rx="1.5" fill="#d97706" opacity="0.82" data-tip="${escapeAttr(tip)}"/>`;
        chAcc += p.avg_charge_solar_kwh;
      }
      if (p.avg_charge_grid_kwh > 0.005) {
        const yT = yFlow(chAcc + p.avg_charge_grid_kwh);
        const yB = yFlow(chAcc);
        bars += `<rect x="${x.toFixed(1)}" y="${yT.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, yB - yT).toFixed(1)}" rx="1.5" fill="#1d4ed8" opacity="0.82" data-tip="${escapeAttr(tip)}"/>`;
      }
      if (p.avg_discharge_kwh > 0.005) {
        const yB = yFlow(-p.avg_discharge_kwh);
        bars += `<rect x="${x.toFixed(1)}" y="${zeroY.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, yB - zeroY).toFixed(1)}" rx="1.5" fill="#0d7a5f" opacity="0.82" data-tip="${escapeAttr(tip)}"/>`;
      }

      socPoints.push(`${cx.toFixed(1)},${ySoc(p.avg_soc_pct).toFixed(1)}`);
      if (idx % 3 === 0) {
        labels += `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#64748b" font-size="10.5">${String(p.hour).padStart(2, "0")}h</text>`;
      }
    });

    const socLine = `<polyline fill="none" stroke="#141920" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" points="${socPoints.join(" ")}"/>`;
    const socDots = pts
      .map((p, idx) => {
        const cx = pad.left + idx * stepW + stepW / 2;
        const cy = ySoc(p.avg_soc_pct);
        const tip = `<strong>${String(p.hour).padStart(2, "0")}h00</strong><br/>SOC moyen : ${fmtNum(p.avg_soc_pct, 1)} %`;
        return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="3" fill="#141920" data-tip="${escapeAttr(tip)}"/>`;
      })
      .join("");

    container.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Cycle quotidien moyen de la batterie">${grid}${bars}${socLine}${socDots}${labels}</svg>`;
    bindTooltips(container);
  }

  function renderBatteryMonthlyChart(bat) {
    const container = $("chart-bat-monthly");
    const pts = bat.monthly_usage;
    if (!pts.length) return;

    $("bat-monthly-legend").innerHTML = `
      <span class="legend-item"><span class="legend-swatch" style="background:#0d7a5f"></span>kWh restitués</span>
      <span class="legend-item"><span class="legend-swatch" style="background:#d97706"></span>Gain net (€)</span>
    `;

    const W = 520;
    const H = 250;
    const pad = { top: 18, right: 44, bottom: 32, left: 48 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const maxKwh = Math.max(50, Math.ceil(Math.max(...pts.map((p) => p.discharged_kwh)) / 50) * 50);
    const maxEur = Math.max(10, Math.ceil(Math.max(...pts.map((p) => Math.max(0, p.net_savings_eur))) / 10) * 10);

    const yKwh = (v) => pad.top + plotH - (v / maxKwh) * plotH;
    const yEur = (v) => pad.top + plotH - (Math.max(0, v) / maxEur) * plotH;
    const stepW = plotW / pts.length;
    const barW = Math.min(22, stepW * 0.56);

    let grid = "";
    for (let i = 0; i <= 4; i++) {
      const kv = (maxKwh * i) / 4;
      const ev = (maxEur * i) / 4;
      const y = yKwh(kv);
      grid += `
        <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="#ecece5" stroke-width="1"/>
        <text x="${pad.left - 6}" y="${y + 4}" text-anchor="end" fill="#788291" font-size="10.5" font-family="JetBrains Mono, monospace">${Math.round(kv)}</text>
        <text x="${W - pad.right + 6}" y="${y + 4}" text-anchor="start" fill="#c97308" font-size="10.5" font-family="JetBrains Mono, monospace">${Math.round(ev)}€</text>
      `;
    }

    let bars = "";
    let labels = "";
    const eurPts = [];
    pts.forEach((p, idx) => {
      const cx = pad.left + idx * stepW + stepW / 2;
      const x = cx - barW / 2;
      const y = yKwh(p.discharged_kwh);
      const h = Math.max(1, pad.top + plotH - y);
      const tip = [
        `<strong>${formatMonth(p.month)}</strong>`,
        `Restitué : <strong>${fmtNum(p.discharged_kwh, 0)} kWh</strong> (${fmtNum(p.cycles, 1)} cycles)`,
        `SOC max moyen : ${fmtNum(p.avg_max_soc_pct, 0)} %`,
        `Gain net mensuel : <strong>${fmtSignedEur(p.net_savings_eur)}</strong>`,
      ].join("<br/>");
      bars += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="2.5" fill="#0d7a5f" opacity="0.86" data-tip="${escapeAttr(tip)}"/>`;
      eurPts.push(`${cx.toFixed(1)},${yEur(p.net_savings_eur).toFixed(1)}`);
      labels += `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#64748b" font-size="10.5">${formatMonthShort(p.month)}</text>`;
    });

    const eurLine = `<polyline fill="none" stroke="#d97706" stroke-width="2.2" stroke-linejoin="round" points="${eurPts.join(" ")}"/>`;
    const eurDots = pts
      .map((p, idx) => {
        const cx = pad.left + idx * stepW + stepW / 2;
        const cy = yEur(p.net_savings_eur);
        return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="3.2" fill="#d97706" data-tip="${escapeAttr(`${formatMonth(p.month)} · Gain net : ${fmtSignedEur(p.net_savings_eur)}`)}"/>`;
      })
      .join("");

    container.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Utilisation mensuelle de la batterie">${grid}${bars}${eurLine}${eurDots}${labels}</svg>`;
    bindTooltips(container);
  }

  function renderBatteryDailyChart(bat) {
    const container = $("chart-bat-daily");
    const days = bat.daily_usage;
    if (!days.length) return;

    const W = 980;
    const H = 200;
    const pad = { top: 14, right: 16, bottom: 28, left: 46 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const maxCycles = Math.max(1.0, Math.ceil(Math.max(...days.map((d) => d.cycles)) * 4) / 4);
    const yS = (c) => pad.top + plotH - (c / maxCycles) * plotH;
    const barW = Math.max(1.2, plotW / days.length);

    let grid = "";
    [0, 0.5, 1.0].forEach((c) => {
      if (c <= maxCycles) {
        const y = yS(c);
        grid += `
          <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="${c === 1.0 ? "#cbd5e1" : "#ecece5"}" stroke-width="1" stroke-dasharray="${c === 1.0 ? "3 3" : ""}"/>
          <text x="${pad.left - 6}" y="${y + 4}" text-anchor="end" fill="#788291" font-size="10.5" font-family="JetBrains Mono, monospace">${Math.round(c * 100)}%</text>
        `;
      }
    });

    let bars = "";
    let labels = "";
    let lastMonth = "";
    days.forEach((d, idx) => {
      const x = pad.left + idx * barW;
      const y = yS(d.cycles);
      const h = Math.max(1, pad.top + plotH - y);
      const col =
        d.tempo_color === "RED"
          ? "#c42424"
          : d.soc_max_pct >= 90
          ? "#d97706"
          : "#0d7a5f";
      const tip = [
        `<strong>${d.date}</strong> (${d.tempo_color})`,
        `SOC : ${fmtNum(d.soc_min_pct, 0)} % → <strong>${fmtNum(d.soc_max_pct, 0)} %</strong>`,
        `Chargé : ${fmtNum(d.charged_solar_kwh + d.charged_grid_kwh, 2)} kWh (solaire ${fmtNum(d.charged_solar_kwh, 1)} / réseau ${fmtNum(d.charged_grid_kwh, 1)})`,
        `Restitué : <strong>${fmtNum(d.discharged_kwh, 2)} kWh</strong> (${fmtNum(d.cycles * 100, 0)} % cycle)`,
      ].join("<br/>");
      bars += `<rect x="${x.toFixed(2)}" y="${y.toFixed(1)}" width="${Math.max(1, barW - 0.35).toFixed(2)}" height="${h.toFixed(1)}" fill="${col}" opacity="0.88" data-tip="${escapeAttr(tip)}"/>`;

      const m = d.date.slice(0, 7);
      if (m !== lastMonth) {
        lastMonth = m;
        labels += `<text x="${(x + 4).toFixed(1)}" y="${H - 8}" text-anchor="start" fill="#64748b" font-size="10.5">${formatMonthShort(m)}</text>`;
      }
    });

    container.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Utilisation quotidienne de la batterie sur 365 jours">${grid}${bars}${labels}</svg>`;
    bindTooltips(container);
  }

  /* ------------------ Anomaly & Nocturnal Baseload Diagnostics ------------------ */
  function renderAnomaliesTab(sim) {
    const anom = sim.anomaly_analysis;
    if (!anom) return;

    const pill = $("anomaly-status-pill");
    if (anom.has_active_alert) {
      pill.textContent = "Alerte détectée";
      pill.style.background = "#fdecec";
      pill.style.color = "#c42424";
    } else {
      pill.textContent = "Veille maîtrisée";
      pill.style.background = "#e7f5f0";
      pill.style.color = "#0d7a5f";
    }

    $("anom-kpi-current").textContent = `${fmtNum(anom.current_baseload_watts, 0)} W`;
    $("anom-kpi-ref").textContent = `Référence historique : ${fmtNum(anom.reference_baseload_watts, 0)} W`;

    const driftEl = $("anom-kpi-drift");
    driftEl.textContent = `${anom.baseload_drift_pct > 0 ? "+" : ""}${fmtNum(anom.baseload_drift_pct, 1)} %`;
    driftEl.className = `kpi-value mono ${anom.baseload_drift_detected ? "text-crimson" : "text-emerald"}`;
    $("anom-kpi-drift-cost").textContent = anom.baseload_drift_detected
      ? `Surcoût estimé : +${fmtEurExact(anom.extra_drift_cost_eur_per_year)} / an`
      : "Sous le seuil d'alerte (+15 %)";

    $("anom-kpi-annual").textContent = `${fmtEur(anom.estimated_annual_baseload_cost_eur)} / an`;
    $("anom-kpi-annual-kwh").textContent = `${fmtNum(anom.estimated_annual_baseload_kwh, 0)} kWh/an de consommation de fond`;

    $("anom-kpi-count").textContent = `${anom.total_anomalies_count}`;
    $("anom-kpi-recent").textContent =
      anom.recent_anomalies_count > 0
        ? `Dont ${anom.recent_anomalies_count} sur les 14 derniers jours`
        : "Aucune anomalie sur les 14 derniers jours";

    renderBaseloadChart(anom);

    const tbody = $("anomalies-tbody");
    if (!anom.appliance_anomalies.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="text-muted">Aucune dérive appareil significative (&gt; moyenne 30 j + 2,5σ) détectée sur la période.</td></tr>`;
    } else {
      tbody.innerHTML = anom.appliance_anomalies
        .map((a) => {
          const sevCls = a.severity === "critical" ? "badge-red" : "badge-white";
          const sevTxt = a.severity === "critical" ? "Critique" : "Attention";
          return `
            <tr>
              <td class="mono">${a.date}</td>
              <td><strong>${escapeHtml(a.appliance_label)}</strong></td>
              <td class="num">${fmtNum(a.daily_kwh, 2)} / ${fmtNum(a.rolling_mean_kwh, 2)} kWh</td>
              <td class="num text-crimson">+${fmtNum(a.excess_kwh, 2)} kWh</td>
              <td class="num">${fmtNum(a.z_score, 1)}σ</td>
              <td><span class="badge ${sevCls}">${sevTxt}</span></td>
            </tr>
          `;
        })
        .join("");
    }
  }

  function renderBaseloadChart(anom) {
    const container = $("chart-baseload");
    const pts = anom.monthly_baseload;
    if (!pts.length) {
      container.innerHTML = "";
      return;
    }

    const W = 500;
    const H = 220;
    const pad = { top: 18, right: 16, bottom: 30, left: 48 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const maxW = Math.max(
      100,
      Math.ceil(Math.max(...pts.map((p) => p.p10_watts), anom.reference_baseload_watts * 1.25) / 50) * 50
    );
    const yS = (w) => pad.top + plotH - (w / maxW) * plotH;
    const stepW = plotW / pts.length;
    const barW = Math.min(26, stepW * 0.58);

    let grid = "";
    for (let i = 0; i <= 4; i++) {
      const val = (maxW * i) / 4;
      const y = yS(val);
      grid += `
        <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="#ecece5" stroke-width="1"/>
        <text x="${pad.left - 6}" y="${y + 4}" text-anchor="end" fill="#788291" font-size="10.5" font-family="JetBrains Mono, monospace">${Math.round(val)} W</text>
      `;
    }

    // Reference & +15% threshold lines
    const refY = yS(anom.reference_baseload_watts);
    const alertY = yS(anom.reference_baseload_watts * 1.15);
    let refLines = `
      <line x1="${pad.left}" y1="${refY.toFixed(1)}" x2="${W - pad.right}" y2="${refY.toFixed(1)}" stroke="#475569" stroke-width="1.2" stroke-dasharray="4 3"/>
      <line x1="${pad.left}" y1="${alertY.toFixed(1)}" x2="${W - pad.right}" y2="${alertY.toFixed(1)}" stroke="#c42424" stroke-width="1" stroke-dasharray="3 3" opacity="0.7"/>
    `;

    let bars = "";
    let labels = "";
    pts.forEach((p, idx) => {
      const cx = pad.left + idx * stepW + stepW / 2;
      const x = cx - barW / 2;
      const y = yS(p.p10_watts);
      const h = Math.max(1, pad.top + plotH - y);
      const col = p.is_drift ? "#c42424" : "#0d7a5f";
      const tip = [
        `<strong>${formatMonth(p.month)}</strong>`,
        `Talon P10 : <strong>${fmtNum(p.p10_watts, 0)} W</strong>`,
        `Médiane nuit P50 : ${fmtNum(p.p50_watts, 0)} W`,
        p.is_drift ? `<span style="color:#fca5a5">Dérive &gt; +15 % vs réf. (${fmtNum(anom.reference_baseload_watts, 0)} W)</span>` : "Dans la normale",
      ].join("<br/>");
      bars += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="2.5" fill="${col}" opacity="0.88" data-tip="${escapeAttr(tip)}"/>`;
      labels += `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#64748b" font-size="10.5">${formatMonthShort(p.month)}</text>`;
    });

    container.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Talon nocturne mensuel en Watts">${grid}${bars}${refLines}${labels}</svg>`;
    bindTooltips(container);
  }

  /* ------------------ Tooltips ------------------ */
  function bindTooltips(container) {
    const tipEl = $("chart-tooltip");
    container.querySelectorAll("[data-tip]").forEach((el) => {
      el.addEventListener("mouseenter", (e) => {
        tipEl.innerHTML = el.dataset.tip;
        tipEl.classList.remove("hidden");
        positionTooltip(e, tipEl);
      });
      el.addEventListener("mousemove", (e) => positionTooltip(e, tipEl));
      el.addEventListener("mouseleave", () => tipEl.classList.add("hidden"));
    });
  }

  function positionTooltip(e, tipEl) {
    const offset = 14;
    let x = e.clientX + offset;
    let y = e.clientY + offset;
    if (x + 250 > window.innerWidth) x = e.clientX - 240;
    if (y + 90 > window.innerHeight) y = e.clientY - 80;
    tipEl.style.left = `${x}px`;
    tipEl.style.top = `${y}px`;
  }

  /* ------------------ Settings & YAML ------------------ */
  async function loadTariffsAndPopulateSelectors() {
    const data = await api("/tariffs");
    state.tariffsList = data.tariffs;
    $("yaml-editor").value = data.yaml_text;

    const selCur = $("sel-current-tariff");
    const prev = selCur.value || "edf_bleu_base";
    selCur.innerHTML = data.tariffs
      .map((t) => `<option value="${escapeAttr(t.id)}">${escapeHtml(t.name)}</option>`)
      .join("");
    if (data.tariffs.some((t) => t.id === prev)) {
      selCur.value = prev;
    }
  }

  const ENERGY_SELECT_SPECS = [
    { id: "cfg-import", cfgKey: "grid_import_entity", placeholder: "-- Sélectionner un capteur énergie --" },
    { id: "cfg-export", cfgKey: "grid_export_entity", placeholder: "-- Aucun (désactivé) --" },
    { id: "cfg-solar-prod", cfgKey: "solar_production_entity", placeholder: "-- Aucun (injection seule ou estimation) --" },
    { id: "cfg-ev", cfgKey: "ev_entity", placeholder: "-- Aucun (désactivé) --" },
    { id: "cfg-heating", cfgKey: "heating_entity", placeholder: "-- Aucun (désactivé) --" },
    { id: "cfg-freezer", cfgKey: "freezer_entity", placeholder: "-- Aucun (désactivé) --" },
  ];

  const POWER_SELECT_SPECS = [
    { id: "cfg-peak", cfgKey: "power_peak_entity", placeholder: "-- Aucun (estimation via kWh) --" },
  ];

  function formatEntityOptionLabel(ent) {
    const stateVal =
      ent.state && ent.state !== "unknown" && ent.state !== "unavailable"
        ? ` · ${ent.state}${ent.unit ? " " + ent.unit : ""}`
        : ent.unit
        ? ` · ${ent.unit}`
        : "";
    let kindTag = "";
    if (ent.state_class === "total_increasing") kindTag = " [cumul]";
    else if (ent.state_class === "total") kindTag = " [total]";
    else if (ent.state_class === "measurement") kindTag = " [instantané]";
    return `${ent.name} — ${ent.entity_id}${stateVal}${kindTag}`;
  }

  function populateSingleEntitySelect(selectId, entities, placeholder, query, ltsOnly) {
    const sel = $(selectId);
    const currentVal = state.selectedEntities[selectId] || sel.value || "";
    const q = query.trim().toLowerCase();

    const matchesQuery = (e) =>
      !q ||
      e.entity_id.toLowerCase().includes(q) ||
      (e.name || "").toLowerCase().includes(q);

    const ltsList = entities.filter((e) => e.lts_compatible && matchesQuery(e));
    const otherList = ltsOnly ? [] : entities.filter((e) => !e.lts_compatible && matchesQuery(e));

    let html = `<option value="">${escapeHtml(placeholder)}</option>`;

    const currentInList =
      currentVal &&
      (ltsList.some((e) => e.entity_id === currentVal) ||
        otherList.some((e) => e.entity_id === currentVal));

    if (currentVal && !currentInList) {
      const known = entities.find((e) => e.entity_id === currentVal);
      const lbl = known
        ? `${formatEntityOptionLabel(known)} (sélection actuelle)`
        : `${currentVal} (configuré)`;
      html += `<option value="${escapeAttr(currentVal)}">${escapeHtml(lbl)}</option>`;
    }

    if (ltsList.length) {
      html += `<optgroup label="Compatibles Long-Term Statistics (${ltsList.length})">`;
      html += ltsList
        .map((e) => `<option value="${escapeAttr(e.entity_id)}">${escapeHtml(formatEntityOptionLabel(e))}</option>`)
        .join("");
      html += `</optgroup>`;
    }

    if (otherList.length) {
      html += `<optgroup label="Autres capteurs (${otherList.length})">`;
      html += otherList
        .map((e) => `<option value="${escapeAttr(e.entity_id)}">${escapeHtml(formatEntityOptionLabel(e))}</option>`)
        .join("");
      html += `</optgroup>`;
    }

    sel.innerHTML = html;
    sel.value = currentVal;
  }

  function renderEntityDropdowns() {
    const query = ($("entity-search-filter")?.value || "").trim();
    const ltsOnly = Boolean($("chk-lts-only")?.checked);

    ENERGY_SELECT_SPECS.forEach((spec) => {
      populateSingleEntitySelect(spec.id, state.energyEntities, spec.placeholder, query, ltsOnly);
    });
    POWER_SELECT_SPECS.forEach((spec) => {
      populateSingleEntitySelect(spec.id, state.powerEntities, spec.placeholder, query, ltsOnly);
    });
  }

  async function fetchAndPopulateHaEntities(useFormCredentials = false, silent = false) {
    const badge = $("ha-conn-badge");
    if (!silent) setFeedback("ha-feedback", "Chargement des capteurs compatibles depuis Home Assistant...");
    try {
      const res = useFormCredentials
        ? await api("/ha/test", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(readConfigForm()),
          })
        : await api("/ha/entities");

      if (res.connected) {
        state.energyEntities = res.energy_entities || [];
        state.powerEntities = res.power_entities || [];
        renderEntityDropdowns();
        const ltsEnergy = state.energyEntities.filter((e) => e.lts_compatible).length;
        badge.textContent = `${ltsEnergy} capteurs énergie`;
        badge.style.background = "#e7f5f0";
        badge.style.color = "#0d7a5f";
        if (!silent) setFeedback("ha-feedback", res.message);
      } else {
        badge.textContent = "Hors ligne";
        badge.style.background = "#eceef2";
        badge.style.color = "#4c5563";
        if (!silent) setFeedback("ha-feedback", res.message, true);
      }
    } catch (err) {
      badge.textContent = "Erreur";
      badge.style.background = "#fdecec";
      badge.style.color = "#c42424";
      if (!silent) setFeedback("ha-feedback", err.message, true);
    }
  }

  async function loadConfigForm() {
    const [status, cfg] = await Promise.all([api("/status"), api("/config")]);
    state.inHaAddon = Boolean(status.in_ha_addon);

    if (state.inHaAddon) {
      $("ha-advanced-conn").open = false;
      $("ha-conn-summary").textContent =
        "Connexion automatique via Supervisor HA (cliquer pour URL / Jeton manuel)";
    }

    $("cfg-ha-url").value = cfg.ha_url || "";
    $("cfg-ha-token").value = cfg.ha_token || "";
    state.selectedEntities["cfg-import"] = cfg.grid_import_entity || "";
    state.selectedEntities["cfg-export"] = cfg.grid_export_entity || "";
    state.selectedEntities["cfg-solar-prod"] = cfg.solar_production_entity || "";
    state.selectedEntities["cfg-ev"] = cfg.ev_entity || "";
    state.selectedEntities["cfg-heating"] = cfg.heating_entity || "";
    state.selectedEntities["cfg-freezer"] = cfg.freezer_entity || "";
    state.selectedEntities["cfg-peak"] = cfg.power_peak_entity || "";

    renderEntityDropdowns();

    $("cfg-days").value = cfg.days_history || 365;
    $("cfg-med-prm").value = cfg.med_prm || "";
    $("cfg-med-token").value = cfg.med_token || "";
    $("cfg-med-cache").checked = cfg.med_use_gateway_cache !== false;
    $("cfg-med-prod").checked = cfg.med_include_production !== false;
    $("cfg-med-merge").checked = cfg.med_merge_ha_submeters !== false;

    if (cfg.subscribed_kva) $("sel-kva").value = String(cfg.subscribed_kva);
    if (cfg.current_tariff_id && state.tariffsList.some((t) => t.id === cfg.current_tariff_id)) {
      $("sel-current-tariff").value = cfg.current_tariff_id;
    }
    if (typeof cfg.solar_export_price_eur === "number") {
      $("inp-oa-price").value = String(cfg.solar_export_price_eur);
    }
    if (typeof cfg.existing_solar_south_kwp === "number") {
      $("inp-ex-south").value = String(cfg.existing_solar_south_kwp);
    }
    if (typeof cfg.existing_solar_east_kwp === "number") {
      $("inp-ex-east").value = String(cfg.existing_solar_east_kwp);
    }
    if (typeof cfg.existing_solar_west_kwp === "number") {
      $("inp-ex-west").value = String(cfg.existing_solar_west_kwp);
    }
    if (typeof cfg.existing_solar_tilt_deg === "number") {
      $("inp-ex-tilt").value = String(cfg.existing_solar_tilt_deg);
    }
    updateSliderLabels();

    // Auto-discover compatible entities immediately when running inside HA or with saved token
    if (status.has_token) {
      await fetchAndPopulateHaEntities(false, true);
    }
  }

  function readConfigForm() {
    return {
      ha_url: $("cfg-ha-url").value.trim(),
      ha_token: $("cfg-ha-token").value.trim(),
      grid_import_entity: $("cfg-import").value.trim(),
      grid_export_entity: $("cfg-export").value.trim(),
      solar_production_entity: $("cfg-solar-prod").value.trim(),
      ev_entity: $("cfg-ev").value.trim(),
      heating_entity: $("cfg-heating").value.trim(),
      freezer_entity: $("cfg-freezer").value.trim(),
      power_peak_entity: $("cfg-peak").value.trim(),
      days_history: parseInt($("cfg-days").value, 10) || 365,
      current_tariff_id: $("sel-current-tariff").value || "edf_bleu_base",
      subscribed_kva: parseInt($("sel-kva").value, 10) || 9,
      solar_export_price_eur: parseFloat($("inp-oa-price").value) || 0.1,
      existing_solar_south_kwp: parseFloat($("inp-ex-south").value) || 0,
      existing_solar_east_kwp: parseFloat($("inp-ex-east").value) || 0,
      existing_solar_west_kwp: parseFloat($("inp-ex-west").value) || 0,
      existing_solar_tilt_deg: parseInt($("inp-ex-tilt").value, 10) || 30,
      publish_ha_sensors: false,
      med_prm: $("cfg-med-prm").value.trim(),
      med_token: $("cfg-med-token").value.trim(),
      med_use_gateway_cache: Boolean($("cfg-med-cache").checked),
      med_include_production: Boolean($("cfg-med-prod").checked),
      med_merge_ha_submeters: Boolean($("cfg-med-merge").checked),
    };
  }

  function setFeedback(elId, msg, isErr = false) {
    const el = $(elId);
    el.textContent = msg;
    el.className = `feedback-line ${isErr ? "feedback-err" : "feedback-ok"}`;
  }

  function bindEvents() {
    const reactiveIds = [
      "sel-current-tariff",
      "sel-kva",
      "sel-solar-mode",
      "inp-oa-price",
      "inp-vb-monthly",
      "inp-vb-turpe",
      "inp-ev-hc",
      "inp-ev-solar",
      "inp-heat-red",
      "inp-gen-hc",
      "inp-battery",
      "inp-battery-price",
      "inp-battery-power",
      "inp-battery-life",
      "inp-battery-arb",
      "inp-ex-south",
      "inp-ex-east",
      "inp-ex-west",
      "inp-ex-tilt",
      "inp-sol-south",
      "inp-sol-east",
      "inp-sol-west",
      "inp-sol-price",
      "inp-sol-tilt",
      "inp-sol-life",
      "inp-sol-lat",
    ];
    reactiveIds.forEach((id) => {
      $(id).addEventListener("input", scheduleSimulate);
      $(id).addEventListener("change", scheduleSimulate);
    });

    $("btn-goto-solar").addEventListener("click", () => switchTab("solar"));
    $("btn-goto-solar-cta").addEventListener("click", () => switchTab("solar"));
    $("btn-solar-setup-sensor").addEventListener("click", () => switchTab("settings"));
    $("btn-banner-setup").addEventListener("click", () => switchTab("settings"));

    // Keep selected entity IDs tracked across live search filtering
    [...ENERGY_SELECT_SPECS, ...POWER_SELECT_SPECS].forEach((spec) => {
      $(spec.id).addEventListener("change", (e) => {
        state.selectedEntities[spec.id] = e.target.value;
      });
    });

    $("entity-search-filter").addEventListener("input", renderEntityDropdowns);
    $("chk-lts-only").addEventListener("change", renderEntityDropdowns);

    document.querySelectorAll(".bat-preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("inp-battery").value = btn.dataset.cap;
        $("inp-battery-price").value = btn.dataset.price;
        if (btn.dataset.power) $("inp-battery-power").value = btn.dataset.power;
        scheduleSimulate();
      });
    });

    document.querySelectorAll(".sol-ex-preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("inp-ex-south").value = btn.dataset.s;
        $("inp-ex-east").value = btn.dataset.e;
        $("inp-ex-west").value = btn.dataset.w;
        if (btn.dataset.tilt) $("inp-ex-tilt").value = btn.dataset.tilt;
        scheduleSimulate();
      });
    });

    $("btn-save-existing-solar").addEventListener("click", async () => {
      try {
        await api("/config", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(readConfigForm()),
        });
        setFeedback("sol-ex-save-feedback", "Installation enregistrée.");
      } catch (err) {
        setFeedback("sol-ex-save-feedback", err.message, true);
      }
    });

    document.querySelectorAll(".sol-preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("inp-sol-south").value = btn.dataset.s;
        $("inp-sol-east").value = btn.dataset.e;
        $("inp-sol-west").value = btn.dataset.w;
        if (btn.dataset.price) $("inp-sol-price").value = btn.dataset.price;
        scheduleSimulate();
      });
    });

    $("solar-duel-tbody").addEventListener("click", (e) => {
      const btn = e.target.closest(".sol-apply-duel-btn");
      if (!btn) return;
      $("inp-sol-south").value = btn.dataset.s;
      $("inp-sol-east").value = btn.dataset.e;
      $("inp-sol-west").value = btn.dataset.w;
      scheduleSimulate();
    });

    $("btn-reset-whatif").addEventListener("click", () => {
      $("inp-ev-hc").value = "0";
      $("inp-ev-solar").value = "0";
      $("inp-heat-red").value = "0";
      $("inp-gen-hc").value = "0";
      $("inp-battery").value = "0";
      $("inp-battery-price").value = "2800";
      $("inp-battery-power").value = "3.0";
      $("inp-battery-life").value = "12";
      $("inp-battery-arb").checked = false;
      $("sel-solar-mode").value = "oa_sell";
      $("inp-oa-price").value = "0.10";
      $("inp-sol-south").value = "0";
      $("inp-sol-east").value = "0";
      $("inp-sol-west").value = "0";
      $("inp-sol-price").value = "1800";
      $("inp-sol-tilt").value = "30";
      $("inp-sol-life").value = "25";
      $("inp-sol-lat").value = "46.5";
      scheduleSimulate();
    });

    $("sel-breakdown-tariff").addEventListener("change", (e) => {
      state.selectedBreakdownTariffId = e.target.value;
      if (state.simulation) renderAppliancesTab(state.simulation);
    });

    // HA Config actions
    $("ha-config-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/config", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(readConfigForm()),
        });
        setFeedback("ha-feedback", "Configuration enregistrée.");
      } catch (err) {
        setFeedback("ha-feedback", err.message, true);
      }
    });

    $("btn-ha-test").addEventListener("click", async () => {
      await fetchAndPopulateHaEntities(true, false);
    });

    $("btn-ha-sync").addEventListener("click", async () => {
      const cfg = readConfigForm();
      if (!cfg.grid_import_entity) {
        setFeedback("ha-feedback", "Sélectionnez d'abord votre capteur de soutirage réseau global.", true);
        return;
      }
      setFeedback("ha-feedback", "Enregistrement et lecture des Long-Term Statistics Home Assistant...");
      try {
        await api("/config", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(cfg),
        });
        const res = await api("/ha/sync", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(cfg),
        });
        setFeedback("ha-feedback", `Synchronisé : ${res.hours_loaded} heures importées depuis HA.`);
        await runSimulationNow();
      } catch (err) {
        setFeedback("ha-feedback", err.message, true);
      }
    });

    $("btn-ha-publish").addEventListener("click", async () => {
      setFeedback("ha-feedback", "Publication des capteurs synthèse dans HA...");
      try {
        const res = await api("/ha/publish-sensors", { method: "POST" });
        setFeedback("ha-feedback", `${res.count} capteurs publiés : ${res.published.join(", ")}`);
      } catch (err) {
        setFeedback("ha-feedback", err.message, true);
      }
    });

    $("btn-load-demo").addEventListener("click", async () => {
      await api("/data/demo", { method: "POST" });
      setFeedback("ha-feedback", "Jeu de données réaliste (Démo 6 kWc + VE + Chauffage) rechargé.");
      await runSimulationNow();
    });

    // MyElectricalData / Linky 30-min Test & Sync
    $("btn-med-test").addEventListener("click", async () => {
      setFeedback("med-feedback", "Vérification du PRM et du token auprès de MyElectricalData...");
      try {
        const cfg = readConfigForm();
        const res = await api("/med/test", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(cfg),
        });
        setFeedback("med-feedback", res.message, !res.valid);
      } catch (err) {
        setFeedback("med-feedback", err.message, true);
      }
    });

    $("btn-med-sync").addEventListener("click", async () => {
      setFeedback("med-feedback", "Synchronisation Linky 30 min (par blocs de 7 jours + cache incrémental)...");
      try {
        const cfg = readConfigForm();
        await api("/config", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(cfg),
        });
        const res = await api("/med/sync", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(cfg),
        });
        const mergeTxt = res.merged_ha_submeters ? " · sous-compteurs HA fusionnés" : "";
        setFeedback(
          "med-feedback",
          `Synchronisé : ${res.intervals_loaded} pas de 30 min (${res.days_fetched} j téléchargés, ${res.days_cached} j depuis le cache, ${res.api_calls} appels API)${mergeTxt}.`
        );
        await runSimulationNow();
      } catch (err) {
        setFeedback("med-feedback", err.message, true);
      }
    });

    $("btn-med-clear").addEventListener("click", async () => {
      try {
        await api("/med/cache", { method: "DELETE" });
        setFeedback("med-feedback", "Cache local MyElectricalData vidé.");
      } catch (err) {
        setFeedback("med-feedback", err.message, true);
      }
    });

    // Enedis CSV Upload
    $("btn-upload-csv").addEventListener("click", async () => {
      const file = $("inp-enedis-csv").files[0];
      if (!file) {
        setFeedback("csv-feedback", "Sélectionnez d'abord un fichier CSV Enedis.", true);
        return;
      }
      setFeedback("csv-feedback", "Import en cours...");
      const fd = new FormData();
      fd.append("file", file);
      try {
        const res = await api("/data/import-enedis", { method: "POST", body: fd });
        setFeedback(
          "csv-feedback",
          `Import réussi : ${res.hours_loaded} intervalles (pas ${res.step_minutes || 60} min) chargés.`
        );
        await runSimulationNow();
      } catch (err) {
        setFeedback("csv-feedback", err.message, true);
      }
    });

    // YAML Editor
    $("btn-save-yaml").addEventListener("click", async () => {
      try {
        const res = await api("/tariffs", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ yaml_text: $("yaml-editor").value }),
        });
        await loadTariffsAndPopulateSelectors();
        setFeedback("yaml-feedback", `${res.count} offres validées et sauvegardées.`);
        await runSimulationNow();
      } catch (err) {
        setFeedback("yaml-feedback", err.message, true);
      }
    });

    $("btn-reset-yaml").addEventListener("click", async () => {
      await api("/tariffs/reset", { method: "POST" });
      await loadTariffsAndPopulateSelectors();
      setFeedback("yaml-feedback", "Catalogue tarifaire par défaut rétabli.");
      await runSimulationNow();
    });

    // Smart Advisor & Market Benchmarks
    $("btn-run-advisor").addEventListener("click", () => runAdvisorNow());
    const advisorReactiveIds = [
      "chk-adv-tariff",
      "chk-adv-solar",
      "chk-adv-battery",
      "chk-adv-arbitrage",
      "sel-adv-tier",
      "sel-adv-max-solar",
      "inp-adv-budget",
      "sel-adv-horizon",
      "inp-adv-discount",
    ];
    advisorReactiveIds.forEach((id) => {
      $(id).addEventListener("change", () => runAdvisorNow());
    });

    const handleApplyAdvisorClick = (e) => {
      const btn = e.target.closest(".adv-apply-btn");
      if (!btn) return;
      const sc = state.advisorScenariosById[btn.dataset.scId];
      if (!sc) return;
      applyAdvisorScenario(sc);
    };
    $("adv-recommendations-grid").addEventListener("click", handleApplyAdvisorClick);
    $("adv-pareto-tbody").addEventListener("click", handleApplyAdvisorClick);
  }

  /* ------------------ Smart Advisor & Market Catalog ------------------ */
  function getAdvisorRequest() {
    const baseParams = getWhatIfParams();
    // Always evaluate baseline without pre-selected added solar/battery so advisor explores cleanly from current setup
    baseParams.solar_add_south_kwp = 0;
    baseParams.solar_add_east_kwp = 0;
    baseParams.solar_add_west_kwp = 0;
    baseParams.solar_add_price_eur = 0;
    baseParams.battery_capacity_kwh = 0;
    baseParams.battery_price_eur = 0;
    baseParams.battery_grid_arbitrage = false;

    return {
      allow_tariff_change: Boolean($("chk-adv-tariff").checked),
      allow_solar_addition: Boolean($("chk-adv-solar").checked),
      allow_battery_purchase: Boolean($("chk-adv-battery").checked),
      allow_battery_grid_arbitrage: Boolean($("chk-adv-arbitrage").checked),
      max_solar_kwp: parseFloat($("sel-adv-max-solar").value) || 3.0,
      max_budget_eur: Math.max(0, parseFloat($("inp-adv-budget").value) || 0),
      price_tier: $("sel-adv-tier").value || "bons_plans",
      horizon_years: parseInt($("sel-adv-horizon").value, 10) || 10,
      discount_rate_pct: Math.max(0, parseFloat($("inp-adv-discount").value) || 3.0),
      elec_inflation_pct: 2.0,
      base_params: baseParams,
    };
  }

  async function ensureMarketCatalogLoaded() {
    if (state.marketCatalog) return;
    try {
      const cat = await api("/market-catalog");
      state.marketCatalog = cat;
      renderMarketCatalog(cat);
    } catch (err) {
      console.error("Failed to load market catalog:", err);
    }
  }

  async function runAdvisorNow() {
    setFeedback("adv-feedback", "Optimisation mathématique en cours...");
    $("btn-run-advisor").disabled = true;
    try {
      const res = await api("/advisor", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(getAdvisorRequest()),
      });
      state.advisor = res;
      state.advisorScenariosById = {};
      (res.recommendations || []).forEach((r) => {
        state.advisorScenariosById[r.scenario.id] = r.scenario;
      });
      (res.pareto_frontier || []).forEach((s) => {
        state.advisorScenariosById[s.id] = s;
      });
      renderAdvisorResults(res);
      setFeedback(
        "adv-feedback",
        `${fmtNum(res.evaluated_combinations)} combinaisons simulées · ${res.pareto_count} compromis Pareto-optimaux`
      );
    } catch (err) {
      setFeedback("adv-feedback", err.message || "Erreur lors de l'optimisation.", true);
    } finally {
      $("btn-run-advisor").disabled = false;
    }
  }

  async function applyAdvisorScenario(sc) {
    $("inp-sol-south").value = String(sc.solar_south_kwp || 0);
    $("inp-sol-east").value = String(sc.solar_east_kwp || 0);
    $("inp-sol-west").value = String(sc.solar_west_kwp || 0);
    $("inp-sol-price").value = String(sc.solar_price_eur || 0);
    $("inp-battery").value = String(sc.battery_kwh || 0);
    $("inp-battery-price").value = String(sc.battery_price_eur || 0);
    if (sc.battery_max_power_kw > 0) {
      $("inp-battery-power").value = String(sc.battery_max_power_kw);
    }
    $("inp-battery-arb").checked = Boolean(sc.battery_grid_arbitrage);
    updateSliderLabels();
    await runSimulationNow();
    const targetTab = sc.solar_total_kwp > 0 || sc.battery_kwh > 0 ? "solar" : "compare";
    switchTab(targetTab);
  }

  function renderAdvisorResults(res) {
    $("adv-summary-line").textContent =
      `Référence actuelle : ${res.baseline_tariff_name} (${fmtEurExact(res.baseline_annual_bill_eur)}/an · autoproduction ${fmtNum(res.baseline_autoproduction_pct, 1)} %) · Horizon ${res.horizon_years} ans · Actualisation ${fmtNum(res.discount_rate_pct, 1)} %`;

    // 1. Recommendation cards
    const grid = $("adv-recommendations-grid");
    grid.innerHTML = (res.recommendations || [])
      .map((rec, idx) => {
        const sc = rec.scenario;
        const d = sc.decomposition;
        const isBest = rec.strategy_key === "best_npv" || idx === 0;
        const roiTxt =
          sc.capex_eur === 0
            ? "Immédiat (0 €)"
            : sc.hardware_payback_years != null
              ? `${fmtNum(sc.hardware_payback_years, 1)} ans`
              : "Non amorti";
        const irrTxt =
          sc.capex_eur === 0
            ? "∞ (0 €)"
            : sc.irr_pct != null
              ? `${fmtNum(sc.irr_pct, 1)} %/an`
              : "Négatif";
        const npvCls = sc.npv_eur >= 0 ? "text-emerald" : "text-crimson";

        const wfChips = [];
        if (Math.abs(d.tariff_effect_eur) >= 1) {
          wfChips.push(`<span class="advisor-wf-chip">Forfait : <strong>${fmtSignedEur(d.tariff_effect_eur)}</strong></span>`);
        }
        if (Math.abs(d.solar_effect_eur) >= 1) {
          wfChips.push(`<span class="advisor-wf-chip">Panneaux : <strong>${fmtSignedEur(d.solar_effect_eur)}</strong></span>`);
        }
        if (Math.abs(d.battery_effect_eur) >= 1) {
          wfChips.push(`<span class="advisor-wf-chip">Batterie : <strong>${fmtSignedEur(d.battery_effect_eur)}</strong></span>`);
        }
        if (Math.abs(d.synergy_effect_eur) >= 1) {
          wfChips.push(`<span class="advisor-wf-chip">Synergie PV×Bat : <strong>${fmtSignedEur(d.synergy_effect_eur)}</strong></span>`);
        }

        const proofItems = (sc.math_proof || [])
          .map((line) => `<li>${escapeHtml(line)}</li>`)
          .join("");

        return `
          <article class="advisor-rec-card ${isBest ? "is-best" : ""}">
            <div class="advisor-rec-head">
              <div>
                <span class="advisor-rec-badge">${escapeHtml(rec.badge)}</span>
                <h3 class="advisor-rec-title">${escapeHtml(rec.title)}</h3>
                <p class="advisor-rec-subtitle">${escapeHtml(rec.subtitle)}</p>
              </div>
              <button type="button" class="btn btn-secondary adv-apply-btn" data-sc-id="${escapeAttr(sc.id)}" style="height:30px;font-size:12px;white-space:nowrap;">Appliquer →</button>
            </div>
            <p class="advisor-rec-why">${escapeHtml(rec.why_chosen)}</p>
            <div class="advisor-kpi-grid">
              <div class="advisor-kpi-item">
                <span>Investissement</span>
                <strong class="mono">${fmtEur(sc.capex_eur)}</strong>
              </div>
              <div class="advisor-kpi-item">
                <span>Gain An 1</span>
                <strong class="mono text-emerald">${fmtSignedEur(sc.annual_savings_eur)}/an</strong>
              </div>
              <div class="advisor-kpi-item">
                <span>VAN (${res.horizon_years} ans)</span>
                <strong class="mono ${npvCls}">${fmtSignedEur(sc.npv_eur)}</strong>
              </div>
              <div class="advisor-kpi-item">
                <span>ROI matériel</span>
                <strong class="mono">${roiTxt}</strong>
              </div>
              <div class="advisor-kpi-item">
                <span>TRI matériel</span>
                <strong class="mono">${irrTxt}</strong>
              </div>
              <div class="advisor-kpi-item">
                <span>Autoproduction</span>
                <strong class="mono">${fmtNum(sc.autoproduction_pct, 1)} %</strong>
              </div>
            </div>
            ${wfChips.length ? `<div class="advisor-waterfall">${wfChips.join("")}</div>` : ""}
            <details class="advisor-proof-details">
              <summary>Démonstration mathématique (${sc.math_proof.length} points)</summary>
              <ul class="advisor-proof-list">${proofItems}</ul>
            </details>
          </article>
        `;
      })
      .join("");

    // 2. Rejected insights
    const insightsPanel = $("adv-insights-panel");
    const insights = res.rejected_insights || [];
    insightsPanel.classList.toggle("hidden", insights.length === 0);
    $("adv-insights-list").innerHTML = insights.map((t) => `<li>${escapeHtml(t)}</li>`).join("");

    // 3. Scientific assumptions
    $("adv-assumptions-list").innerHTML = (res.assumptions || [])
      .map((t) => `<li>${escapeHtml(t)}</li>`)
      .join("");

    // 4. Pareto chart
    renderAdvisorParetoChart(res);

    // 5. Pareto table
    $("adv-pareto-tbody").innerHTML = (res.pareto_frontier || [])
      .map((sc) => {
        const d = sc.decomposition;
        const roiTxt =
          sc.capex_eur === 0
            ? "0 €"
            : sc.hardware_payback_years != null
              ? `${fmtNum(sc.hardware_payback_years, 1)} ans`
              : "—";
        const irrTxt =
          sc.capex_eur === 0 ? "∞" : sc.irr_pct != null ? `${fmtNum(sc.irr_pct, 1)} %` : "—";
        const npvCls = sc.npv_eur >= 0 ? "text-emerald" : "text-crimson";
        const batTot = d.battery_effect_eur + d.synergy_effect_eur;
        return `
          <tr>
            <td><strong>${escapeHtml(sc.label)}</strong></td>
            <td class="num mono">${fmtEur(sc.capex_eur)}</td>
            <td class="num mono">${fmtEurExact(sc.annual_bill_eur)}</td>
            <td class="num mono text-emerald"><strong>${fmtSignedEur(sc.annual_savings_eur)}</strong></td>
            <td class="num mono" style="font-size:11.5px;">${fmtNum(d.tariff_effect_eur, 0)} / ${fmtNum(d.solar_effect_eur, 0)} / ${fmtNum(batTot, 0)} €</td>
            <td class="num mono">${roiTxt}</td>
            <td class="num mono">${irrTxt}</td>
            <td class="num mono ${npvCls}"><strong>${fmtSignedEur(sc.npv_eur)}</strong></td>
            <td class="num mono">${fmtNum(sc.autoproduction_pct, 1)} %</td>
            <td class="num">
              <button type="button" class="btn-text adv-apply-btn" data-sc-id="${escapeAttr(sc.id)}">Appliquer</button>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  function renderAdvisorParetoChart(res) {
    const container = $("chart-adv-pareto");
    const pts = res.all_plot_points || [];
    if (!pts.length) {
      container.innerHTML = `<p class="field-hint">Aucun point à afficher.</p>`;
      return;
    }

    $("adv-pareto-legend").innerHTML = `
      <span class="legend-item"><span class="legend-swatch" style="background:#0d7a5f"></span>Frontière de Pareto</span>
      <span class="legend-item"><span class="legend-swatch" style="background:#f59e0b"></span>Solaire seul</span>
      <span class="legend-item"><span class="legend-swatch" style="background:#0284c7"></span>Batterie seule</span>
      <span class="legend-item"><span class="legend-swatch" style="background:#7c3aed"></span>Solaire + Batterie</span>
    `;

    const W = 520;
    const H = 265;
    const pad = { top: 20, right: 20, bottom: 36, left: 56 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    let maxX = 1000;
    let minY = 0;
    let maxY = 500;
    pts.forEach((p) => {
      if (p.capex_eur > maxX) maxX = p.capex_eur;
      if (p.npv_eur < minY) minY = p.npv_eur;
      if (p.npv_eur > maxY) maxY = p.npv_eur;
    });
    maxX = Math.ceil((maxX * 1.08) / 500) * 500;
    maxY = Math.ceil((maxY * 1.12) / 250) * 250;
    minY = Math.min(0, Math.floor((minY * 1.1) / 250) * 250);
    const spanY = Math.max(250, maxY - minY);

    const xPos = (x) => pad.left + (x / maxX) * plotW;
    const yPos = (y) => pad.top + ((maxY - y) / spanY) * plotH;

    const catColor = {
      baseline: "#64748b",
      tariff_only: "#0d7a5f",
      solar_only: "#f59e0b",
      battery_only: "#0284c7",
      solar_battery: "#7c3aed",
    };

    let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Frontière de Pareto Investissement vs VAN">`;

    // Horizontal Y grid
    const yTicks = 4;
    for (let i = 0; i <= yTicks; i++) {
      const v = minY + (spanY * i) / yTicks;
      const y = yPos(v);
      svg += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="#e4e4dc" />`;
      svg += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="#788291" font-family="JetBrains Mono, monospace">${fmtNum(v, 0)} €</text>`;
    }

    // Zero NPV reference line
    if (minY < 0 && maxY > 0) {
      const zY = yPos(0);
      svg += `<line x1="${pad.left}" y1="${zY.toFixed(1)}" x2="${W - pad.right}" y2="${zY.toFixed(1)}" stroke="#94a3b8" stroke-dasharray="4 3" stroke-width="1.2" />`;
    }

    // X ticks
    const xTicks = 4;
    for (let i = 0; i <= xTicks; i++) {
      const vx = (maxX * i) / xTicks;
      const x = xPos(vx);
      svg += `<line x1="${x.toFixed(1)}" y1="${pad.top}" x2="${x.toFixed(1)}" y2="${H - pad.bottom}" stroke="#f0efe9" />`;
      svg += `<text x="${x.toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="10" fill="#788291" font-family="JetBrains Mono, monospace">${fmtNum(vx, 0)} €</text>`;
    }
    svg += `<text x="${pad.left}" y="${pad.top - 6}" font-size="10" fill="#788291">VAN ${res.horizon_years} ans (€)</text>`;

    // Pareto frontier polyline
    const paretoPts = pts
      .filter((p) => p.is_pareto)
      .sort((a, b) => a.capex_eur - b.capex_eur);
    if (paretoPts.length >= 2) {
      const poly = paretoPts.map((p) => `${xPos(p.capex_eur).toFixed(1)},${yPos(p.npv_eur).toFixed(1)}`).join(" ");
      svg += `<polyline points="${poly}" fill="none" stroke="#0d7a5f" stroke-width="2.2" stroke-linejoin="round" />`;
    }

    // Scatter points (non-pareto first, pareto & recommended on top)
    const orderedPts = [...pts].sort((a, b) => Number(a.is_pareto) - Number(b.is_pareto));
    orderedPts.forEach((p) => {
      const cx = xPos(p.capex_eur);
      const cy = yPos(p.npv_eur);
      const col = catColor[p.category] || "#64748b";
      const r = p.strategy_key ? 5.6 : p.is_pareto ? 4.4 : 3.1;
      const opacity = p.is_pareto || p.strategy_key ? "0.95" : "0.45";
      const stroke = p.strategy_key ? "#141920" : p.is_pareto ? "#ffffff" : "none";
      const sw = p.strategy_key ? "1.8" : p.is_pareto ? "1.2" : "0";
      const tip = escapeAttr(
        `<strong>${p.label}</strong><br>` +
          `Investissement : <strong>${fmtEur(p.capex_eur)}</strong><br>` +
          `Gain An 1 : ${fmtSignedEur(p.annual_savings_eur)}/an<br>` +
          `VAN (${res.horizon_years} ans) : <strong>${fmtSignedEur(p.npv_eur)}</strong><br>` +
          (p.irr_pct != null ? `TRI matériel : ${fmtNum(p.irr_pct, 1)} %/an<br>` : "") +
          `Autoproduction : ${fmtNum(p.autoproduction_pct, 1)} %` +
          (p.is_pareto ? `<br><span style="color:#34d399">★ Pareto-optimal</span>` : "")
      );
      svg += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r}" fill="${col}" fill-opacity="${opacity}" stroke="${stroke}" stroke-width="${sw}" class="tip-target" data-tip="${tip}" />`;
    });

    svg += `</svg>`;
    container.innerHTML = svg;
    bindTooltips(container);
  }

  function renderMarketCatalog(cat) {
    $("adv-catalog-subtitle").textContent =
      `Base relevée (${cat.updated_at}) sur Dealabs, Solarchoc, MaterFrance, UpWatt, Marstek et Zendure — cliquez sur un lien pour vérifier les promos du jour.`;

    $("adv-watch-links").innerHTML = (cat.watch_links || [])
      .map(
        (lnk) =>
          `<a class="advisor-watch-link" href="${escapeAttr(lnk.url)}" target="_blank" rel="noopener noreferrer" title="${escapeAttr(lnk.description)}"><span>${escapeHtml(lnk.name)}</span><span aria-hidden="true">↗</span></a>`
      )
      .join("");

    $("adv-catalog-solar-tbody").innerHTML = (cat.solar_offers || [])
      .map(
        (o) => `
          <tr>
            <td>
              <a href="${escapeAttr(o.source_url)}" target="_blank" rel="noopener noreferrer" style="font-weight:600;color:var(--ink-primary);text-decoration:none;">${escapeHtml(o.label)} ↗</a>
              <div style="font-size:11px;color:var(--ink-muted);margin-top:2px;">${escapeHtml(o.reference_products)}</div>
            </td>
            <td class="num mono text-emerald"><strong>${fmtEur(o.deal_price_eur)}</strong><div style="font-size:10.5px;color:var(--ink-muted);">${fmtNum(o.deal_price_eur / o.kwp, 0)} €/kWc</div></td>
            <td class="num mono">${fmtEur(o.market_price_eur)}</td>
            <td class="num mono">${fmtEur(o.pro_price_eur)}</td>
          </tr>
        `
      )
      .join("");

    $("adv-catalog-battery-tbody").innerHTML = (cat.battery_offers || [])
      .map(
        (b) => `
          <tr>
            <td>
              <a href="${escapeAttr(b.source_url)}" target="_blank" rel="noopener noreferrer" style="font-weight:600;color:var(--ink-primary);text-decoration:none;">${escapeHtml(b.label)} ↗</a>
              <div style="font-size:11px;color:var(--ink-muted);margin-top:2px;">${escapeHtml(b.reference_products)}</div>
            </td>
            <td class="num mono text-emerald"><strong>${fmtEur(b.deal_price_eur)}</strong><div style="font-size:10.5px;color:var(--ink-muted);">${fmtNum(b.deal_price_eur / b.capacity_kwh, 0)} €/kWh</div></td>
            <td class="num mono">${fmtEur(b.market_price_eur)}</td>
            <td class="num mono">${fmtEur(b.pro_price_eur)}</td>
          </tr>
        `
      )
      .join("");
  }

  /* ------------------ Helpers ------------------ */
  function shortName(name) {
    return name.replace("EDF Tarif Bleu — ", "").replace("EDF ", "");
  }

  function formatMonth(ym) {
    const [y, m] = ym.split("-");
    const names = ["Jan", "Fév", "Mar", "Avr", "Mai", "Juin", "Juil", "Août", "Sep", "Oct", "Nov", "Déc"];
    return `${names[parseInt(m, 10) - 1] || m} ${y}`;
  }

  function formatMonthShort(ym) {
    const [, m] = ym.split("-");
    const names = ["Jan", "Fév", "Mar", "Avr", "Mai", "Juin", "Juil", "Août", "Sep", "Oct", "Nov", "Déc"];
    return names[parseInt(m, 10) - 1] || m;
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function escapeAttr(s) {
    return escapeHtml(s).replace(/'/g, "&#39;");
  }

  /* ------------------ Bootstrap ------------------ */
  async function init() {
    initTabs();
    bindEvents();
    await loadTariffsAndPopulateSelectors();
    await loadConfigForm();
    await runSimulationNow();
  }

  init().catch((err) => {
    console.error("Initialization failed:", err);
    $("dataset-subtitle").textContent = `Erreur d'initialisation : ${err.message}`;
  });
})();
