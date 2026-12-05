/* 비용 원장 화면 (WP4) — Tabulator 그리드 + 입력/수정 모달(Alpine 'ledgerPage').
 * 이 파일은 defer 없이 body 끝에서 로드된다 → Alpine 등록은 alpine:init, 그리드는 DOMContentLoaded.
 */
(function () {
  "use strict";

  const MONEY = ["fee", "vat", "official_fee", "remit_fee", "total"];
  const EMPTY = {
    id: null, version: null, ledger: "APP", written_date: "", no: "", kind: "특허", agent_text: "",
    status_at: "", content: "", fee: "", vat: "", official_fee: "", remit_fee: "", total: "",
    total_only: false, paid_date: "", invoice_date: "", receipt_date: "", note: "",
  };
  let grid = null;

  function todayIso() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  }
  // XSS 방지: 사용자 입력(내용·비고·대리인·표식 등)은 HTML 문자열로 만들지 않고
  // textContent 로만 넣은 DOM 노드를 formatter 에서 돌려준다 (Tabulator 는 노드를 그대로 붙인다).
  function span(cls, text, title) {
    const el = document.createElement("span");
    if (cls) el.className = cls;
    el.textContent = text == null ? "" : String(text);
    if (title) el.title = title;
    return el;
  }
  // 상태 칩 클래스: 코드값만 허용 (임의 문자열이 class 로 들어가지 않게)
  const STATUS_OK = /^[가-힣]{1,4}$/;

  function columns() {
    const won = (cell) => App.fmtWon(cell.getValue());
    const sumWon = (v) => App.fmtWon(v);
    const text = { formatter: "plaintext" };   // Tabulator 기본 plaintext = HTML 이스케이프
    const money = (field, title, extra) => Object.assign({
      title, field, hozAlign: "right", formatter: won, bottomCalc: "sum", bottomCalcFormatter: (c) => sumWon(c.getValue()),
      cssClass: "num", sorter: "number",
    }, extra || {});
    return [
      Object.assign({ title: "원장", field: "ledger_label", width: 60, hozAlign: "center", frozen: true }, text),
      Object.assign({ title: "작성일", field: "written_date", width: 100, frozen: true, bottomCalc: () => "합계" }, text),
      Object.assign({ title: "NO", field: "no", width: 62, hozAlign: "right", sorter: "number", frozen: true }, text),
      Object.assign({ title: "권리", field: "kind", width: 72 }, text),
      Object.assign({ title: "명칭", field: "title", width: 240, tooltip: true }, text),
      Object.assign({ title: "대리인", field: "agent_text", width: 96 }, text),
      { title: "상태", field: "status_at", width: 70, formatter: (c) => {
          const v = c.getValue();
          if (!v) return "";
          return span("chip chip-sm" + (STATUS_OK.test(v) ? " st-" + v : ""), v);
        } },
      { title: "내용", field: "content", width: 240, tooltip: true,
        formatter: (c) => {
          const d = c.getRow().getData();
          const box = document.createElement("span");
          if (d.total_only) { box.appendChild(span("tag tag-info", "합계만")); box.append(" "); }
          if (d.markers) { box.appendChild(span("tag tag-warn", d.markers, "원본 표식")); box.append(" "); }
          box.append(c.getValue() == null ? "" : String(c.getValue()));   // 텍스트 노드 (이스케이프됨)
          return box;
        } },
      money("fee", "수임료", { width: 100 }),
      money("vat", "부가세", { width: 90 }),
      money("official_fee", "관납·연차료", { width: 108 }),
      money("remit_fee", "송금수수료", { width: 92 }),
      money("total", "합계", { width: 110, cssClass: "num col-total" }),
      { title: "입금일", field: "paid_date", width: 100,
        formatter: (c) => c.getValue() ? span("", c.getValue()) : span("tag tag-danger", "미입금") },
      Object.assign({ title: "계산서일", field: "invoice_date", width: 100 }, text),
      Object.assign({ title: "영수증일", field: "receipt_date", width: 100 }, text),
      Object.assign({ title: "비고", field: "note", width: 160, tooltip: true }, text),
    ];
  }

  function initGrid(page) {
    const el = document.getElementById("ledger-grid");
    if (!el || !window.Tabulator) return;
    grid = new Tabulator(el, Object.assign({}, App.tabulatorDefaults, {
      height: "calc(100vh - 330px)",
      layout: "fitColumns",
      columns: columns(),
      data: [],
      index: "id",
      selectableRows: 1,
      initialSort: [{ column: "written_date", dir: "asc" }],
    }));
    grid.on("rowDblClick", (_e, row) => page.openEdit(row.getData()));
    grid.on("dataFiltered", () => page.updateCount());
    page.reload();
  }

  document.addEventListener("alpine:init", () => {
    Alpine.data("ledgerPage", () => ({
      tab: "APP",
      urls: {},
      annuityAgent: "지로",
      filters: { year: "", agent: "", kind: "", unpaid: false, q: "" },
      countText: "",
      form: { open: false, title: "", data: Object.assign({}, EMPTY), error: "", busy: false, vatTouched: false, patentTitle: "", annuity: false },
      picker: { q: "", items: [], open: false },

      init() {
        const el = this.$el;
        this.tab = el.dataset.tab || "APP";
        this.urls = JSON.parse(el.dataset.urls || "{}");
        this.annuityAgent = el.dataset.annuityAgent || "지로";
        const qs = new URLSearchParams(location.search);
        ["year", "agent", "kind", "q"].forEach((k) => { if (qs.get(k)) this.filters[k] = qs.get(k); });
        this.filters.unpaid = ["1", "true", "on"].includes(qs.get("unpaid") || "");
        if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => initGrid(this));
        else initGrid(this);
      },

      params() {
        const p = new URLSearchParams();
        p.set("ledger", this.tab);   // 출원/등록 원장은 항상 따로 조회 (합산 없음)
        if (this.filters.year) p.set("year", this.filters.year);
        if (this.filters.agent) p.set("agent", this.filters.agent);
        if (this.filters.kind) p.set("kind", this.filters.kind);
        if (this.filters.unpaid) p.set("unpaid", "1");
        if (this.filters.q) p.set("q", this.filters.q);
        return p;
      },
      exportUrl() { return this.urls.export + "?" + this.params().toString(); },

      async reload() {
        if (!grid) return;
        const res = await App.api(this.urls.data + "?" + this.params().toString());
        if (!res.ok) return;
        await grid.replaceData(res.data.rows || []);
        this.updateCount();
        // 주소창에 필터 유지 (새로고침·공유용)
        const p = this.params(); p.delete("ledger"); p.set("tab", this.tab);
        history.replaceState(null, "", location.pathname + "?" + p.toString());
      },
      updateCount() {
        if (!grid) return;
        const rows = grid.getData("active");
        const total = rows.reduce((s, r) => s + (Number(r.total) || 0), 0);
        this.countText = `${rows.length.toLocaleString("ko-KR")}건 · 합계 ${App.fmtWon(total)}원`;
      },

      // ───── 폼 ─────
      fmt(v) { return App.fmtWon(v); },
      num(v) { return App.parseWon(v); },
      autoTotal() {
        const d = this.form.data;
        return (this.num(d.fee) || 0) + (this.num(d.official_fee) || 0) + (this.num(d.remit_fee) || 0);
      },
      onFee() {
        if (this.form.vatTouched) return;
        const fee = this.num(this.form.data.fee);
        this.form.data.vat = fee === null ? "" : String(Math.round(fee * 0.1));
      },
      reset(title, data) {
        this.form.data = Object.assign({}, EMPTY, data || {});
        MONEY.forEach((k) => { const v = this.form.data[k]; this.form.data[k] = v === null || v === undefined ? "" : App.fmtWon(v); });
        ["written_date", "paid_date", "invoice_date", "receipt_date", "no", "agent_text", "status_at", "content", "note", "kind"]
          .forEach((k) => { if (this.form.data[k] === null || this.form.data[k] === undefined) this.form.data[k] = ""; });
        this.form.title = title;
        this.form.error = "";
        this.form.vatTouched = !!(data && data.id);
        this.form.patentTitle = (data && data.title) || "";
        this.form.annuity = false;
        this.picker = { q: "", items: [], open: false };
        this.form.open = true;
      },
      openNew() {
        this.reset("원장 추가", { ledger: this.tab === "REG" ? "REG" : "APP", written_date: todayIso(), status_at: this.tab === "REG" ? "등록" : "출원" });
      },
      openAnnuity() {
        this.reset("연차료 입력", { ledger: "REG", written_date: todayIso(), agent_text: this.annuityAgent, status_at: "등록", kind: "특허" });
        this.form.annuity = true;
      },
      openEdit(row) { this.reset(`원장 수정 · ${row.ledger_label} #${row.id}`, row); },

      async searchPatents() {
        const q = (this.picker.q || "").trim();
        if (!q) { this.picker.items = []; this.picker.open = false; return; }
        const res = await App.api(this.urls.search + "?q=" + encodeURIComponent(q));
        this.picker.items = (res.ok && res.data.items) || [];
        this.picker.open = this.picker.items.length > 0;
      },
      pick(p) {
        this.form.data.no = p.no;
        this.form.data.kind = p.kind;
        this.form.patentTitle = p.title || "";
        if (!this.form.data.agent_text && p.agent_name && !this.form.annuity) this.form.data.agent_text = p.agent_name;
        if (this.form.annuity) {
          this.form.data.content = `${p.no}번 ${p.kind} 연차료(${p.annuity_year || ""}년차)`;
          this.form.data.fee = ""; this.form.data.vat = ""; this.form.data.remit_fee = "";
        }
        this.picker.q = `${p.kind} #${p.no} ${p.title || ""}`;
        this.picker.open = false;
      },

      payload() {
        const d = Object.assign({}, this.form.data);
        MONEY.forEach((k) => { d[k] = this.num(d[k]); });
        if (!d.total_only) delete d.total;
        d.no = d.no === "" ? null : Number(d.no);
        delete d.title; delete d.ledger_label; delete d.patent_ref_id;
        return d;
      },
      async save() {
        this.form.busy = true; this.form.error = "";
        try {
          const d = this.payload();
          const isNew = !d.id;
          const url = isNew ? this.urls.entries : `${this.urls.entries}/${d.id}`;
          const res = await App.api(url, { method: isNew ? "POST" : "PUT", body: d });
          if (res.ok) {
            App.toast(isNew ? "원장에 추가했습니다." : "저장했습니다.", "success");
            this.form.open = false;
            await this.reload();
          } else if (res.data && res.data.message) {
            this.form.error = res.data.message;
          }
        } finally { this.form.busy = false; }
      },
      async remove() {
        const d = this.form.data;
        if (!d.id) return;
        if (!confirm(`이 원장 행을 삭제할까요?\n${d.kind || ""} #${d.no || ""} ${d.content || ""}\n(삭제 기록은 변경 이력에 남습니다)`)) return;
        const res = await App.api(`${this.urls.entries}/${d.id}`, { method: "DELETE", body: { version: d.version } });
        if (res.ok) {
          App.toast("삭제했습니다.", "success");
          this.form.open = false;
          await this.reload();
        }
      },
    }));
  });
})();
