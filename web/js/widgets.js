function esc(str) {
  const d = document.createElement("div");
  d.textContent = str == null ? "" : String(str);
  return d.innerHTML;
}

export function fmtDuration(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) {
    return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }
  return `${m}:${String(r).padStart(2, "0")}`;
}

export function fmtGap(gapS) {
  if (Math.abs(gapS) < 0.05) return "0.0s";
  const sign = gapS < 0 ? "-" : "+";
  const abs = Math.abs(gapS);
  if (abs >= 60) {
    const m = Math.floor(abs / 60);
    const s = Math.round(abs % 60);
    return `${sign}${m}m${String(s).padStart(2, "0")}s`;
  }
  return `${sign}${abs.toFixed(1)}s`;
}

function powerupTag(pu) {
  if (!pu) return "";
  const map = {
    LIGHTNESS: "FEATHER",
    DRAFTBOOST: "DRAFT+",
    BONUS_XP_LIGHT: "+10XP",
    BONUS_XP: "+250XP",
    UNDRAFTABLE: "BURRITO",
    AERO: "AERO",
    STEAMROLLER: "STEAM",
    ANVIL: "ANVIL",
  };
  const label = map[pu] || pu;
  return `<span class="powerup-badge">${esc(label)}</span>`;
}

export function renderTelemetryWidget(root, state) {
  if (!root || !state) return;
  const m = state.metrics || {};
  const zone = m.zone || 1;
  const wbalPct = Math.max(0, Math.min(100, m.w_bal_pct ?? 100));
  const wbalKj = ((m.w_bal_j ?? 0) / 1000).toFixed(1);
  const zPcts = m.zone_pcts || [0, 0, 0, 0, 0, 0];
  const zoneSegs = zPcts
    .map((pct, idx) =>
      pct > 0.2 ? `<div class="zone-seg-${idx + 1}" style="width:${pct}%" title="Z${idx + 1}: ${pct}%"></div>` : ""
    )
    .join("");

  root.innerHTML = `
    <div class="telemetry-grid">
      <div class="power-hero">
        <div class="power-watts z-${zone}">${m.power_3s ?? 0}<span class="power-unit">W</span></div>
        <div class="power-sub">
          <span>${(m.wkg_3s ?? 0).toFixed(2)} W/kg</span>
          <span>Z${zone}</span>
          <span>${fmtDuration(m.ride_seconds)}</span>
        </div>
        <div class="power-sub">
          <span>👍 ${m.rideons ?? 0}</span>
          ${powerupTag(m.active_powerup)}
        </div>
      </div>

      <div class="telemetry-pills">
        <div class="stat-pill"><div class="stat-label">HR</div><div class="stat-val">${m.hr || "--"} <span style="font-size:10px;color:var(--text-muted)">bpm</span></div></div>
        <div class="stat-pill"><div class="stat-label">Cad</div><div class="stat-val">${m.cadence || "--"} <span style="font-size:10px;color:var(--text-muted)">rpm</span></div></div>
        <div class="stat-pill"><div class="stat-label">Speed</div><div class="stat-val">${(m.speed_kmh ?? 0).toFixed(1)} <span style="font-size:10px;color:var(--text-muted)">km/h</span></div></div>
        <div class="stat-pill"><div class="stat-label">Grade</div><div class="stat-val">${(m.grade_pct ?? 0).toFixed(1)}%</div></div>
        <div class="stat-pill"><div class="stat-label">NP / IF</div><div class="stat-val">${m.np ?? 0} / ${(m.if ?? 0).toFixed(2)}</div></div>
        <div class="stat-pill"><div class="stat-label">TSS / VI</div><div class="stat-val">${(m.tss ?? 0).toFixed(0)} / ${(m.vi ?? 1).toFixed(2)}</div></div>
        <div class="stat-pill"><div class="stat-label">Work</div><div class="stat-val">${(m.kj ?? 0).toFixed(0)} <span style="font-size:10px;color:var(--text-muted)">kJ</span></div></div>
        <div class="stat-pill"><div class="stat-label">EF</div><div class="stat-val">${(m.ef ?? 0).toFixed(2)}</div></div>
      </div>
    </div>
    <div class="wbal-wrap">
      <div class="stat-label" style="min-width:38px">W'bal</div>
      <div class="wbal-bar-bg"><div class="wbal-bar-fill" style="width:${wbalPct.toFixed(1)}%"></div></div>
      <div class="wbal-text">${wbalKj} kJ (${wbalPct.toFixed(0)}%)</div>
    </div>
    <div class="zone-dist-bar">${zoneSegs}</div>
  `;
}

export function renderGroupsWidget(root, state, headerBadgeEl = null) {
  if (!root || !state) return;
  const m = state.metrics || {};
  if (headerBadgeEl) {
    if (m.event_position > 0 && m.event_total_riders > 0) {
      const gapLead = m.gap_to_leader_s ? ` (${fmtGap(-Math.abs(m.gap_to_leader_s))})` : "";
      headerBadgeEl.textContent = `#${m.event_position}/${m.event_total_riders}${gapLead}`;
    } else {
      headerBadgeEl.textContent = "Δ Gap";
    }
  }

  const groups = state.groups || [];
  if (!groups.length) {
    root.innerHTML = `<div class="empty-msg">Waiting for nearby riders from Zwift Relay...</div>`;
    return;
  }

  const html = groups
    .map((g) => {
      let trendHtml = "";
      if (!g.is_self_group && Math.abs(g.gap_delta_s) >= 0.3) {
        if (g.gap_delta_s < 0) {
          trendHtml = `<span class="gap-trend-closing">▲ ${Math.abs(g.gap_delta_s).toFixed(1)}s</span>`;
        } else {
          trendHtml = `<span class="gap-trend-opening">▼ +${g.gap_delta_s.toFixed(1)}s</span>`;
        }
      }
      const gapDisplay = g.is_self_group ? "PACK" : fmtGap(g.gap_s);
      return `
        <div class="group-card ${g.is_self_group ? "self-group" : ""}">
          <div class="group-top">
            <span>${esc(g.label)}</span>
            <span class="group-size">${g.size}</span>
          </div>
          <div class="group-gap">${gapDisplay} ${trendHtml}</div>
          <div class="group-meta">
            <span>${g.avg_wkg.toFixed(1)} W/kg</span>
            <span>${g.avg_speed_kmh.toFixed(0)} km/h</span>
          </div>
        </div>
      `;
    })
    .join("");

  root.innerHTML = `<div class="groups-strip">${html}</div>`;
}

export function renderNearbyWidget(root, state) {
  if (!root || !state) return;
  const nearby = state.nearby || [];
  if (!nearby.length) {
    root.innerHTML = `<div class="empty-msg">No live Zwift pack data yet.<br>Use Demo mode or configure your Zwift Monitor account in Settings.</div>`;
    return;
  }

  const rows = nearby
    .map((r) => {
      const gapCls = r.is_self ? "gap-self" : r.gap_s < 0 ? "gap-ahead" : "gap-behind";
      const rowCls = ["nearby-row", r.is_self ? "self-row" : "", r.surging ? "surging-row" : ""]
        .filter(Boolean)
        .join(" ");
      const country = r.country ? `<span class="country-tag">${esc(r.country)}</span>` : "";
      const pu = powerupTag(r.active_powerup);
      return `
        <tr class="${rowCls}">
          <td class="rider-name-cell">${country}${esc(r.name)} ${pu}</td>
          <td class="num"><span class="wkg-pill zbg-${r.zone}">${r.wkg.toFixed(1)}</span></td>
          <td class="num">${r.watts}</td>
          <td class="num">${r.draft || "-"}</td>
          <td class="num">${r.hr || "-"}</td>
          <td class="num ${gapCls}">${r.is_self ? "YOU" : fmtGap(r.gap_s)}</td>
        </tr>
      `;
    })
    .join("");

  root.innerHTML = `
    <div class="nearby-scroll">
      <table class="nearby-table">
        <thead>
          <tr>
            <th>Rider</th>
            <th class="num">W/kg</th>
            <th class="num">W</th>
            <th class="num">Dft</th>
            <th class="num">HR</th>
            <th class="num">Gap</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
}

const graphSeries = { power: true, hr: true, cadence: true, draft: true, wbal: true };

export function renderLiveGraphWidget(root, state) {
  if (!root || !state) return;
  if (!root.querySelector(".live-graph-canvas")) {
    root.innerHTML = `
      <div class="graph-legend">
        <button class="legend-pill ${graphSeries.power ? "on" : ""}" data-series="power" style="border-color:#ff8a3d">PWR</button>
        <button class="legend-pill ${graphSeries.hr ? "on" : ""}" data-series="hr" style="border-color:#f43f5e">HR</button>
        <button class="legend-pill ${graphSeries.cadence ? "on" : ""}" data-series="cadence" style="border-color:#22d3ee">CAD</button>
        <button class="legend-pill ${graphSeries.draft ? "on" : ""}" data-series="draft" style="border-color:#60a5fa">DRAFT</button>
        <button class="legend-pill ${graphSeries.wbal ? "on" : ""}" data-series="wbal" style="border-color:#34d399">W'BAL</button>
      </div>
      <div class="graph-canvas-wrap"><canvas class="live-graph-canvas"></canvas></div>
    `;
    root.querySelectorAll("[data-series]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const s = btn.dataset.series;
        graphSeries[s] = !graphSeries[s];
        btn.classList.toggle("on", graphSeries[s]);
      });
    });
  }

  const canvas = root.querySelector(".live-graph-canvas");
  const wrap = root.querySelector(".graph-canvas-wrap");
  if (!canvas || !wrap) return;

  const w = Math.max(200, wrap.clientWidth);
  const h = Math.max(68, wrap.clientHeight);
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.clearRect(0, 0, w, h);

  const sp = state.metrics?.sparkline || {};
  const pw = sp.power || [];
  const hr = sp.hr || [];
  const cad = sp.cadence || [];
  const dft = sp.draft || [];
  const wbal = sp.w_bal_pct || [];
  if (pw.length < 2) return;

  const n = pw.length;
  const stepX = w / Math.max(1, n - 1);

  // Faint horizontal grid
  ctx.strokeStyle = "rgba(255,255,255,0.06)";
  ctx.lineWidth = 1;
  [0.25, 0.5, 0.75].forEach((f) => {
    const y = Math.round(h * f) + 0.5;
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(w, y);
    ctx.stroke();
  });

  if (graphSeries.draft && dft.some((v) => v > 0)) {
    const maxD = Math.max(40, ...dft);
    ctx.beginPath();
    dft.forEach((v, i) => {
      const x = i * stepX;
      const y = h - 2 - (v / maxD) * (h - 8);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();
    ctx.fillStyle = "rgba(96, 165, 250, 0.18)";
    ctx.fill();
  }

  if (graphSeries.power) {
    const maxP = Math.max(350, ...pw);
    ctx.beginPath();
    pw.forEach((v, i) => {
      const x = i * stepX;
      const y = h - 2 - (v / maxP) * (h - 8);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = "#ff8a3d";
    ctx.lineWidth = 1.8;
    ctx.stroke();
    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();
    ctx.fillStyle = "rgba(255, 138, 61, 0.14)";
    ctx.fill();
  }

  if (graphSeries.wbal && wbal.length >= 2) {
    ctx.beginPath();
    wbal.forEach((v, i) => {
      const x = i * stepX;
      const y = h - 2 - (Math.max(0, Math.min(100, v)) / 100) * (h - 8);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = "#34d399";
    ctx.lineWidth = 1.3;
    ctx.stroke();
  }

  if (graphSeries.cadence && cad.some((v) => v > 0)) {
    ctx.beginPath();
    cad.forEach((v, i) => {
      const x = i * stepX;
      const norm = Math.max(0, Math.min(1, v / 130));
      const y = h - 2 - norm * (h - 8);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = "#22d3ee";
    ctx.lineWidth = 1.2;
    ctx.stroke();
  }

  if (graphSeries.hr && hr.some((v) => v > 0)) {
    const maxH = Math.max(195, ...hr);
    const minH = 85;
    ctx.beginPath();
    hr.forEach((v, i) => {
      const x = i * stepX;
      const norm = Math.max(0, Math.min(1, (v - minH) / (maxH - minH)));
      const y = h - 2 - norm * (h - 8);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = "#f43f5e";
    ctx.lineWidth = 1.4;
    ctx.stroke();
  }
}

export function renderDraftElevationWidget(root, state) {
  if (!root || !state) return;
  const m = state.metrics || {};
  const draft = m.draft || 0;
  const draftPct = Math.min(100, Math.round((draft / 40) * 100));
  const grade = m.grade_pct ?? 0;
  const gradeColor = grade >= 6 ? "#ef4444" : grade >= 3 ? "#f59e0b" : grade <= -2 ? "#38bdf8" : "#e2e8f0";

  root.innerHTML = `
    <div class="draft-elev-top">
      <div class="stat-pill">
        <div class="stat-label">Draft Savings</div>
        <div class="stat-val">${draft} W <span style="font-size:10px;color:var(--text-muted)">avg ${m.avg_draft ?? 0} / max ${m.max_draft ?? 0}</span></div>
        <div class="draft-meter-bg"><div class="draft-meter-fill" style="width:${draftPct}%"></div></div>
      </div>
      <div class="stat-pill">
        <div class="stat-label">Grade &amp; VAM</div>
        <div class="stat-val" style="color:${gradeColor}">${grade.toFixed(1)}% <span style="font-size:11px;color:var(--text-muted)">| ${m.vam ?? 0} m/h</span></div>
        <div style="font-size:10.5px;color:var(--text-muted);margin-top:2px;">Alt ${Math.round(m.altitude_m ?? 0)}m · Climb ${m.climbing_m ?? 0}m</div>
      </div>
    </div>
    <div class="elev-canvas-wrap"><canvas class="elev-canvas"></canvas></div>
  `;

  const canvas = root.querySelector(".elev-canvas");
  const wrap = root.querySelector(".elev-canvas-wrap");
  const elev = m.sparkline?.elevation || [];
  if (!canvas || !wrap || elev.length < 2) return;

  const w = Math.max(160, wrap.clientWidth);
  const h = Math.max(40, wrap.clientHeight);
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const alts = elev.map((e) => e.a);
  const minA = Math.min(...alts);
  const maxA = Math.max(minA + 5, ...alts);
  const stepX = w / Math.max(1, elev.length - 1);

  for (let i = 0; i < elev.length - 1; i++) {
    const x0 = i * stepX;
    const x1 = (i + 1) * stepX;
    const y0 = h - 3 - ((elev[i].a - minA) / (maxA - minA)) * (h - 8);
    const y1 = h - 3 - ((elev[i + 1].a - minA) / (maxA - minA)) * (h - 8);
    const g = elev[i + 1].g || 0;
    ctx.fillStyle = g >= 6 ? "rgba(239,68,68,0.42)" : g >= 3 ? "rgba(245,158,11,0.38)" : g <= -2 ? "rgba(56,189,248,0.32)" : "rgba(148,163,184,0.28)";
    ctx.beginPath();
    ctx.moveTo(x0, h);
    ctx.lineTo(x0, y0);
    ctx.lineTo(x1, y1);
    ctx.lineTo(x1, h);
    ctx.closePath();
    ctx.fill();
  }

  ctx.beginPath();
  elev.forEach((pt, i) => {
    const x = i * stepX;
    const y = h - 3 - ((pt.a - minA) / (maxA - minA)) * (h - 8);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = "#e2e8f0";
  ctx.lineWidth = 1.6;
  ctx.stroke();
}

export function renderChatFeedWidget(root, state) {
  if (!root || !state) return;
  const feed = state.feed || [];
  if (!feed.length) {
    root.innerHTML = `<div class="empty-msg">No chat or Ride-Ons yet...</div>`;
    return;
  }

  const rows = feed
    .slice()
    .reverse()
    .map((ev) => {
      if (ev.type === "rideon") {
        const target = ev.is_to_self ? "gave YOU a Ride On!" : "gave a Ride On";
        return `<div class="chat-item ${ev.is_to_self ? "rideon-self" : ""}">👍 <span class="chat-author">${esc(ev.name)}</span>${target}</div>`;
      }
      return `<div class="chat-item"><span class="chat-author">${esc(ev.name)}</span>${esc(ev.message)}</div>`;
    })
    .join("");

  root.innerHTML = `<div class="chat-feed-list">${rows}</div>`;
}

export function renderLapsAndMmp(root, state) {
  if (!root || !state) return;
  const m = state.metrics || {};
  const weightKg = state.rider?.weight_kg || 75;
  const laps = m.laps || [];
  const mmp = m.mmp || {};
  const mmpItems = [
    ["5s", mmp["5"] || 0],
    ["15s", mmp["15"] || 0],
    ["1m", mmp["60"] || 0],
    ["5m", mmp["300"] || 0],
    ["20m", mmp["1200"] || 0],
  ]
    .map(([lbl, val]) => {
      const wkg = weightKg > 0 ? (val / weightKg).toFixed(1) : "0.0";
      return `<div class="stat-pill"><div class="stat-label">${lbl}</div><div class="stat-val">${val}W</div><div style="font-size:9.5px;color:var(--text-muted)">${wkg} W/kg</div></div>`;
    })
    .join("");

  const lapRows = laps
    .slice()
    .reverse()
    .map(
      (l) => `
      <tr>
        <td>Lap ${l.index}</td>
        <td class="num">${fmtDuration(l.duration_s)}</td>
        <td class="num">${l.avg_power}W</td>
        <td class="num">${l.np}W</td>
        <td class="num">${l.wkg.toFixed(2)}</td>
        <td class="num">${l.avg_hr || "-"}</td>
      </tr>
    `
    )
    .join("");

  root.innerHTML = `
    <div style="display:grid;grid-template-columns:repeat(5,1fr);gap:5px;margin-bottom:8px;">
      ${mmpItems}
    </div>
    <div class="nearby-scroll">
      <table class="nearby-table">
        <thead>
          <tr>
            <th>Lap</th>
            <th class="num">Time</th>
            <th class="num">Avg</th>
            <th class="num">NP</th>
            <th class="num">W/kg</th>
            <th class="num">HR</th>
          </tr>
        </thead>
        <tbody>${lapRows}</tbody>
      </table>
    </div>
  `;
}
