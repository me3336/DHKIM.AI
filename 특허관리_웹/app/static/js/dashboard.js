/* 홈 대시보드 (WP8, 재경·관리자) — 월별 납기 막대, 연도별 비용 추이. */
(function () {
  "use strict";
  const short = (v) => {
    const n = Number(v) || 0;
    if (Math.abs(n) >= 1e8) return (n / 1e8).toFixed(1).replace(/\.0$/, "") + "억";
    if (Math.abs(n) >= 1e4) return Math.round(n / 1e4).toLocaleString("ko-KR") + "만";
    return n.toLocaleString("ko-KR");
  };

  document.addEventListener("DOMContentLoaded", () => {
    const el = document.getElementById("dash-data");
    if (!el || !window.Chart) return;
    let d;
    try { d = JSON.parse(el.textContent); } catch (_) { return; }
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;

    // 월별 납기 (올해 + 내년, 이번 달 강조)
    const m = d.monthly;
    const mc = document.getElementById("monthly-chart");
    if (mc && m) {
      const labels = Array.from({ length: 12 }, (_, i) => i + 1 + "월");
      const pad = (n) => String(n).padStart(2, "0");
      new Chart(mc, {
        type: "bar",
        data: {
          labels,
          datasets: [
            { label: m.year + "년", data: m.counts, borderRadius: 3,
              backgroundColor: m.counts.map((_, i) => (i + 1 === m.cur_month ? "#f97316" : "#3b82f6")) },
            { label: m.year + 1 + "년", data: m.next_counts, borderRadius: 3, backgroundColor: "#cbd5e1" },
          ],
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          plugins: { legend: { position: "top", align: "end", labels: { boxWidth: 12 } },
            tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${c.raw}건` } } },
          scales: { x: { grid: { display: false } }, y: { beginAtZero: true, ticks: { precision: 0 } } },
          onClick: (_e, els) => {
            if (!els.length) return;
            const e0 = els[0];
            const y = m.year + e0.datasetIndex;
            location.href = `/deadlines/?month=${y}-${pad(e0.index + 1)}`;
          },
          onHover: (e, els) => { e.native.target.style.cursor = els.length ? "pointer" : "default"; },
        },
      });
    }

    // 연도별 비용 추이 (출원/등록 누적 막대 + 합계 선)
    const t = d.trend;
    const tc = document.getElementById("trend-chart");
    if (tc && t) {
      const total = t.labels.map((_, i) => (t.APP[i] || 0) + (t.REG[i] || 0));
      new Chart(tc, {
        data: {
          labels: t.labels,
          datasets: [
            { type: "bar", label: "출원", data: t.APP, backgroundColor: "#60a5fa", stack: "c", borderRadius: 2 },
            { type: "bar", label: "등록", data: t.REG, backgroundColor: "#34d399", stack: "c", borderRadius: 2 },
            { type: "line", label: "합계", data: total, borderColor: "#334155", backgroundColor: "#334155",
              pointRadius: 2.5, tension: .25 },
          ],
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          plugins: { legend: { position: "top", align: "end", labels: { boxWidth: 12 } },
            tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${App.fmtWon(c.raw)}원` } } },
          scales: { x: { stacked: true, grid: { display: false } },
            y: { stacked: true, beginAtZero: true, ticks: { callback: short } } },
          onClick: (_e, els) => {
            if (els.length) location.href = `/stats/?axis=month&year_from=${t.labels[els[0].index]}&year_to=${t.labels[els[0].index]}`;
          },
        },
      });
    }
  });
})();
