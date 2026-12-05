/* 비용 통계·예산 (WP8) — Chart.js 차트, 표 머리글 정렬, 필터 즉시 조회. */
(function () {
  "use strict";

  const COLORS = { APP: "#60a5fa", REG: "#34d399" };
  const won = (v) => (window.App ? App.fmtWon(v) : String(v));
  const short = (v) => {
    const n = Number(v) || 0;
    if (Math.abs(n) >= 1e8) return (n / 1e8).toFixed(1).replace(/\.0$/, "") + "억";
    if (Math.abs(n) >= 1e4) return Math.round(n / 1e4).toLocaleString("ko-KR") + "만";
    return n.toLocaleString("ko-KR");
  };
  function readJson(id) {
    const el = document.getElementById(id);
    if (!el) return null;
    try { return JSON.parse(el.textContent); } catch (_) { return null; }
  }

  function pivotChart() {
    const d = readJson("pivot-data");
    const cv = document.getElementById("pivot-chart");
    if (!d || !cv || !window.Chart) return;
    let labels = d.labels.slice();
    let sets = d.datasets.map((s) => ({ ...s, data: s.data.slice() }));
    if (d.limit && labels.length > d.limit) {
      // 대리인: 합계 상위 N 개만
      const tot = labels.map((_, i) => sets.reduce((a, s) => a + (s.data[i] || 0), 0));
      const idx = tot.map((t, i) => [t, i]).sort((a, b) => b[0] - a[0]).slice(0, d.limit).map((x) => x[1]);
      labels = idx.map((i) => labels[i]);
      sets = sets.map((s) => ({ ...s, data: idx.map((i) => s.data[i]) }));
    }
    new Chart(cv, {
      type: "bar",
      data: {
        labels,
        datasets: sets.map((s) => ({ label: s.label, data: s.data, backgroundColor: COLORS[s.key] || "#94a3b8",
          borderRadius: 3, maxBarThickness: 46 })),
      },
      options: {
        indexAxis: d.horizontal ? "y" : "x",
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { position: "top", align: "end", labels: { boxWidth: 12 } },
          tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${won(c.raw)}원` } },
        },
        scales: {
          x: { grid: { display: !!d.horizontal }, ticks: d.horizontal ? { callback: short } : {} },
          y: { grid: { display: !d.horizontal }, ticks: d.horizontal ? {} : { callback: short } },
        },
      },
    });
  }

  // 연도별 추이: 출원 투자 vs 등록 지급수수료 실적(합산 없음) + 올해 이후 예상 연차료
  function yearlyChart() {
    const d = readJson("yearly-data");
    const cv = document.getElementById("yearly-chart");
    if (!d || !cv || !window.Chart) return;
    new Chart(cv, {
      type: "bar",
      data: {
        labels: d.labels.map((y) => y + "년"),
        datasets: [
          { label: "출원 투자(자산) 실적", data: d.app, backgroundColor: "#1f4fd8", borderRadius: 3 },
          { label: "등록 지급수수료 실적", data: d.reg, backgroundColor: "#8a5200", borderRadius: 3 },
          { label: "예상 연차료(추정)", data: d.est, backgroundColor: "#ebcf9f", borderRadius: 3 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { position: "top", align: "end", labels: { boxWidth: 12 } },
          tooltip: { callbacks: { label: (c) => `${c.dataset.label} ${won(c.raw || 0)}원` } },
        },
        scales: { x: { grid: { display: false } }, y: { ticks: { callback: short } } },
      },
    });
  }

  // 분기별 예산: 예상 연차료(추정) vs 연차료 실적 vs 기타 등록 지출 (모두 등록 지급수수료, 출원 투자와 합산 안 함)
  function quarterChart() {
    const d = readJson("quarter-data");
    const cv = document.getElementById("quarter-chart");
    if (!d || !cv || !window.Chart) return;
    new Chart(cv, {
      type: "bar",
      data: {
        labels: d.labels,
        datasets: [
          { label: "예상 연차료(추정)", data: d.est, backgroundColor: "#ebcf9f", borderRadius: 3 },
          { label: "연차료 실적", data: d.act, backgroundColor: "#8a5200", borderRadius: 3 },
          { label: "기타 등록 지출", data: d.other, backgroundColor: "#aab4c4", borderRadius: 3 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { position: "top", align: "end", labels: { boxWidth: 12 } },
          tooltip: { callbacks: { label: (c) => `${c.dataset.label} ${won(c.raw)}원` } },
        },
        scales: { x: { grid: { display: false } }, y: { ticks: { callback: short } } },
      },
    });
  }

  function budgetChart() {
    const d = readJson("budget-data");
    const cv = document.getElementById("budget-chart");
    if (!d || !cv || !window.Chart) return;
    new Chart(cv, {
      data: {
        labels: d.labels.map((m) => m + "월"),
        datasets: [
          { type: "bar", label: "예상금액(추정)", data: d.amounts, yAxisID: "y",
            backgroundColor: "#93c5fd", borderRadius: 3 },
          { type: "line", label: "건수", data: d.counts, yAxisID: "y1", borderColor: "#475569", backgroundColor: "#475569",
            pointRadius: 3, tension: .25 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { position: "top", align: "end", labels: { boxWidth: 12 } },
          tooltip: { callbacks: { label: (c) => c.dataset.yAxisID === "y" ? `예상 ${won(c.raw)}원` : `${c.raw}건` } },
        },
        scales: {
          x: { grid: { display: false } },
          y: { position: "left", ticks: { callback: short } },
          y1: { position: "right", grid: { display: false }, ticks: { precision: 0 } },
        },
      },
    });
  }

  // 표 머리글 정렬 (th[data-sort=num|text], 셀 data-v 우선)
  function sortable(table) {
    const ths = table.querySelectorAll("thead th[data-sort]");
    ths.forEach((th) => {
      th.addEventListener("click", () => {
        const idx = Array.prototype.indexOf.call(th.parentNode.children, th);
        const asc = !th.classList.contains("sort-asc");
        ths.forEach((h) => h.classList.remove("sort-asc", "sort-desc"));
        th.classList.add(asc ? "sort-asc" : "sort-desc");
        const num = th.dataset.sort === "num";
        const tb = table.tBodies[0];
        const rows = Array.from(tb.rows);
        const val = (r) => {
          const c = r.cells[idx];
          const raw = c ? (c.dataset.v !== undefined ? c.dataset.v : c.textContent.trim()) : "";
          return num ? Number(String(raw).replace(/[,%원]/g, "")) || 0 : raw;
        };
        rows.sort((a, b) => {
          const x = val(a), y = val(b);
          const r = num ? x - y : String(x).localeCompare(String(y), "ko");
          return asc ? r : -r;
        });
        rows.forEach((r) => tb.appendChild(r));
      });
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    pivotChart();
    budgetChart();
    quarterChart();
    yearlyChart();
    document.querySelectorAll("table[data-sortable]").forEach(sortable);
    const f = document.getElementById("stats-filters");
    if (f) f.addEventListener("change", (e) => { if (e.target.tagName === "SELECT") f.submit(); });
  });
})();
