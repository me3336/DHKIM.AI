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

    // 연도별 비용 추이 — 출원 투자(자산)와 등록 지급수수료(비용)는 계정이 달라 차트를 따로 그린다 (합계 없음).
    const t = d.trend;
    const trendChart = (canvasId, key, label, color) => {
      const el = document.getElementById(canvasId);
      if (!el || !t) return;
      new Chart(el, {
        type: "bar",
        data: { labels: t.labels, datasets: [{ label, data: t[key], backgroundColor: color, borderRadius: 2 }] },
        options: {
          responsive: true, maintainAspectRatio: false,
          plugins: { legend: { display: false },
            tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${App.fmtWon(c.raw)}원` } } },
          scales: { x: { grid: { display: false } }, y: { beginAtZero: true, ticks: { callback: short } } },
          onClick: (_e, els) => {
            if (els.length) location.href = `/stats/?axis=month&ledger=${key}&year_from=${t.labels[els[0].index]}&year_to=${t.labels[els[0].index]}`;
          },
        },
      });
    };
    trendChart("trend-app-chart", "APP", "출원 투자(자산)", "#60a5fa");
    trendChart("trend-reg-chart", "REG", "등록 지급수수료", "#34d399");
  });
})();
