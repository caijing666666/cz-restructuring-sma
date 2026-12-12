(function () {
  function fmtPct(v, digits = 1) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    const n = Number(v) * 100;
    return `${n >= 0 ? "+" : ""}${n.toFixed(digits)}%`;
  }

  function renderEquityChart(containerId, dates, seriesList) {
    const wrap = document.getElementById(containerId);
    if (!wrap || !dates.length) return;
    const W = 960, H = 290, padL = 54, padR = 20, padT = 16, padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const allVals = seriesList.flatMap(s => s.values).filter(v => v !== null && !Number.isNaN(v));
    const minV = Math.min(...allVals, 0.65) * 0.96;
    const maxV = Math.max(...allVals, 1.2) * 1.04;
    const xAt = i => padL + (i / Math.max(1, dates.length - 1)) * plotW;
    const yAt = v => padT + plotH - ((v - minV) / Math.max(1e-6, maxV - minV)) * plotH;

    // Grid lines
    const yTicks = 5;
    let gridSvg = "";
    for (let t = 0; t <= yTicks; t++) {
      const val = minV + ((maxV - minV) * t) / yTicks;
      const y = yAt(val).toFixed(1);
      gridSvg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#e2e8f0" stroke-dasharray="3,3"/>`;
      gridSvg += `<text x="${padL - 8}" y="${Number(y) + 4}" text-anchor="end" fill="#64748b" font-size="11" font-family="ui-monospace,monospace">${val.toFixed(2)}</text>`;
    }
    // Baseline 1.00
    const y1 = yAt(1.0);
    if (y1 >= padT && y1 <= padT + plotH) {
      gridSvg += `<line x1="${padL}" y1="${y1.toFixed(1)}" x2="${W - padR}" y2="${y1.toFixed(1)}" stroke="#94a3b8" stroke-width="1"/>`;
    }

    // X year labels
    const seenYears = new Set();
    let xSvg = "";
    dates.forEach((d, i) => {
      const yr = d.slice(0, 4);
      if (!seenYears.has(yr)) {
        seenYears.add(yr);
        const x = xAt(i).toFixed(1);
        xSvg += `<text x="${x}" y="${H - 8}" text-anchor="middle" fill="#64748b" font-size="11" font-family="ui-monospace,monospace">${yr}</text>`;
      }
    });

    // Series paths
    let pathsSvg = "";
    seriesList.forEach(s => {
      const pts = s.values.map((v, i) => `${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(" ");
      pathsSvg += `<polyline fill="none" stroke="${s.color}" stroke-width="${s.width || 2}" stroke-dasharray="${s.dash || ''}" points="${pts}"/>`;
    });

    wrap.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;overflow:visible">
        ${gridSvg}
        ${xSvg}
        ${pathsSvg}
        <line id="${containerId}_cursor" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="#0f172a" stroke-width="1" stroke-dasharray="3,3" style="display:none"/>
        <rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="transparent" id="${containerId}_hit" style="cursor:crosshair"/>
      </svg>
      <div class="chart-tooltip" id="${containerId}_tip"></div>
    `;

    const hit = document.getElementById(`${containerId}_hit`);
    const cursor = document.getElementById(`${containerId}_cursor`);
    const tip = document.getElementById(`${containerId}_tip`);

    hit.addEventListener("mousemove", e => {
      const rect = hit.getBoundingClientRect();
      const relX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
      const idx = Math.round(relX * (dates.length - 1));
      const xSvgCoord = xAt(idx);
      cursor.setAttribute("x1", xSvgCoord.toFixed(1));
      cursor.setAttribute("x2", xSvgCoord.toFixed(1));
      cursor.style.display = "block";

      const rows = seriesList.map(s => {
        const v = s.values[idx];
        return `<div class="tt-row"><span style="color:${s.color}">● ${s.label}</span><strong>${v !== undefined ? v.toFixed(3) : "--"} (${fmtPct(v - 1, 1)})</strong></div>`;
      }).join("");
      tip.innerHTML = `<div class="tt-date">${dates[idx]}</div>${rows}`;
      tip.style.display = "block";
      const wrapRect = wrap.getBoundingClientRect();
      const leftPx = e.clientX - wrapRect.left + 16;
      tip.style.left = `${leftPx + 210 > wrapRect.width ? Math.max(8, e.clientX - wrapRect.left - 215) : leftPx}px`;
      tip.style.top = "14px";
    });

    hit.addEventListener("mouseleave", () => {
      cursor.style.display = "none";
      tip.style.display = "none";
    });
  }

  function renderDrawdownChart(containerId, dates, ddValues) {
    const wrap = document.getElementById(containerId);
    if (!wrap || !dates.length) return;
    const W = 960, H = 115, padL = 54, padR = 20, padT = 8, padB = 22;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const minDd = Math.min(...ddValues, -0.10) * 1.1;
    const xAt = i => padL + (i / Math.max(1, dates.length - 1)) * plotW;
    const yAt = v => padT + ((0 - v) / Math.max(1e-6, 0 - minDd)) * plotH;

    const pts = ddValues.map((v, i) => `${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(" ");
    const areaPts = `${padL},${padT} ${pts} ${W - padR},${padT}`;
    const midDd = minDd / 2;
    wrap.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">
        <line x1="${padL}" y1="${padT}" x2="${W - padR}" y2="${padT}" stroke="#cbd5e1"/>
        <line x1="${padL}" y1="${yAt(midDd).toFixed(1)}" x2="${W - padR}" y2="${yAt(midDd).toFixed(1)}" stroke="#e2e8f0" stroke-dasharray="3,3"/>
        <line x1="${padL}" y1="${(padT + plotH).toFixed(1)}" x2="${W - padR}" y2="${(padT + plotH).toFixed(1)}" stroke="#e2e8f0" stroke-dasharray="3,3"/>
        <text x="${padL - 8}" y="${padT + 4}" text-anchor="end" fill="#64748b" font-size="10.5" font-family="ui-monospace,monospace">0%</text>
        <text x="${padL - 8}" y="${yAt(midDd) + 4}" text-anchor="end" fill="#64748b" font-size="10.5" font-family="ui-monospace,monospace">${(midDd * 100).toFixed(0)}%</text>
        <text x="${padL - 8}" y="${padT + plotH + 4}" text-anchor="end" fill="#64748b" font-size="10.5" font-family="ui-monospace,monospace">${(minDd * 100).toFixed(0)}%</text>
        <polygon points="${areaPts}" fill="rgba(220, 38, 38, 0.14)"/>
        <polyline points="${pts}" fill="none" stroke="#dc2626" stroke-width="1.6"/>
      </svg>
    `;
  }

  window.SMACharts = { renderEquityChart, renderDrawdownChart };
})();
