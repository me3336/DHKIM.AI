/* Tabulator 공용 헬퍼 (WP3) — 특허 목록 외 화면에서도 재사용 가능.
 *   Grid.esc(s)                 HTML 이스케이프
 *   Grid.fmt.*                  formatter (won, date, chip, dday, text)
 *   Grid.containsFilter         헤더 텍스트 필터 (대소문자 무시 부분일치, 서버 match_row 와 동일 규칙)
 *   Grid.columnPrefs(key)       숨긴 열 목록 localStorage 저장/복원
 *   Grid.qs / Grid.setQs        URL 쿼리 ↔ 객체
 */
(function () {
  "use strict";

  function esc(s) {
    if (s === null || s === undefined) return "";
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  const nf = new Intl.NumberFormat("ko-KR");
  function won(v) {
    if (v === null || v === undefined || v === "") return "";
    const n = Number(v);
    return Number.isFinite(n) ? nf.format(Math.round(n)) : esc(v);
  }

  function ddayText(d) {
    if (d === null || d === undefined) return "";
    return d < 0 ? "D+" + (-d) : d === 0 ? "D-DAY" : "D-" + d;
  }
  function bandOf(d) {
    if (d === null || d === undefined) return "none";
    return d < 0 ? "overdue" : d <= 30 ? "d30" : d <= 90 ? "d90" : "later";
  }

  const fmt = {
    text(cell) { return esc(cell.getValue()); },
    won(cell) { return won(cell.getValue()); },
    chip(cell) {
      const v = cell.getValue();
      if (!v) return '<span class="chip chip-sm chip-empty">미정</span>';
      return '<span class="chip chip-sm st-' + esc(v) + '">' + esc(v) + "</span>";
    },
    dday(cell) {
      const r = cell.getRow().getData();
      if (r.dday === null || r.dday === undefined) {
        return r.deadline_note ? '<span class="dday band-none" title="' + esc(r.deadline_note) + '">' + esc(r.deadline_note) + "</span>" : "";
      }
      return '<span class="dday band-' + bandOf(r.dday) + '">' + ddayText(r.dday) + "</span>";
    },
  };

  function norm(v) { return v === null || v === undefined ? "" : String(v).toLowerCase(); }
  // Tabulator headerFilterFunc(headerValue, rowValue, rowData, filterParams)
  function containsFilter(hv, rv) {
    if (hv === null || hv === undefined || hv === "") return true;
    return norm(rv).includes(norm(hv).trim());
  }
  function equalsFilter(hv, rv) {
    if (hv === null || hv === undefined || hv === "") return true;
    return String(rv === null || rv === undefined ? "" : rv) === String(hv);
  }

  // 숨긴 열 저장 (localStorage 접근 실패 시 조용히 무시)
  function columnPrefs(key) {
    return {
      load() {
        try { const v = JSON.parse(localStorage.getItem(key) || "null"); return Array.isArray(v) ? v : null; } catch (_) { return null; }
      },
      save(hidden) { try { localStorage.setItem(key, JSON.stringify(hidden)); } catch (_) {} },
      clear() { try { localStorage.removeItem(key); } catch (_) {} },
    };
  }

  function qs() {
    const out = {};
    new URLSearchParams(location.search).forEach((v, k) => { out[k] = v; });
    return out;
  }
  function buildQs(obj) {
    const p = new URLSearchParams();
    Object.keys(obj).forEach((k) => {
      const v = obj[k];
      if (v !== null && v !== undefined && v !== "") p.set(k, v);
    });
    return p.toString();
  }
  function setQs(obj) {
    const s = buildQs(obj);
    const url = location.pathname + (s ? "?" + s : "") + location.hash;
    history.replaceState(null, "", url);
    return s;
  }

  window.Grid = { esc, won, ddayText, bandOf, fmt, containsFilter, equalsFilter, columnPrefs, qs, buildQs, setQs };
})();
