/* 특허 목록·상세 화면 (WP3)
 * - Alpine.data('patentList')    : 목록(Tabulator) — 구분 탭, 상태 칩, 빠른 검색, 헤더 필터, 열 선택, 저장 필터, URL 동기화, 드로어
 * - Alpine.data('patentDetail')  : 상세 탭 (#hash 유지)
 * - Alpine.data('attachUploader'): 첨부 드래그앤드롭 다중 업로드
 * 필터 의미는 서버 app/views/patents_lib.py match_row 와 같게 유지할 것 (내보내기·인쇄가 서버에서 같은 필터를 다시 적용).
 * 이 파일은 alpine.min.js(defer) 보다 먼저 실행된다.
 */
(function () {
  "use strict";
  const G = window.Grid;
  const LS_COLS = "patents.hiddenCols.v1";
  const EMPTY = "-";

  function parseJSON(s, dflt) { try { return JSON.parse(s); } catch (_) { return dflt; } }
  function s(v) { return v === null || v === undefined ? "" : String(v); }

  document.addEventListener("alpine:init", () => {
    // ───────────────────────── 목록 ─────────────────────────
    Alpine.data("patentList", () => {
      // Tabulator 인스턴스·원본 행은 반응형 프록시 밖에 둔다 (성능·호환)
      let table = null;
      let allRows = [];
      let selectedId = null;
      let filterKinds = {};    // field → 'select' | 'text' | null
      const prefs = G.columnPrefs(LS_COLS);

      return {
        role: "viewer",
        urls: {},
        kinds: [],
        statusList: [],
        searchFields: [],
        bands: {},
        kind: "",
        statuses: [],
        q: "",
        deleted: false,
        loaded: false,
        loadError: "",
        total: 0,
        visibleCount: 0,
        kindCounts: {},
        statusCounts: {},
        colList: [],
        stateQs: "",
        visibleCols: "",
        savedFilters: [],
        newFilter: { name: "", shared: false },

        fmt(n) { return (n || 0).toLocaleString("ko-KR"); },

        // ── 시작 ──
        async boot() {
          const ds = this.$root.dataset;
          this.urls = { api: ds.api, export: ds.export, print: ds.print, drawer: ds.drawer, detail: ds.detail, filters: ds.filters };
          this.role = ds.role;
          this.kinds = parseJSON(ds.kinds, []);
          this.statusList = parseJSON(ds.statuses, []);
          this.searchFields = parseJSON(ds.searchFields, []);
          this.bands = parseJSON(ds.bands, {});
          const cols = parseJSON(ds.columns, []);
          filterKinds = {};
          cols.forEach(([f, , k]) => { filterKinds[f] = k; });

          const p = G.qs();
          this.kind = p.kind || "";
          this.statuses = (p.status || "").split(",").filter(Boolean);
          this.q = p.q || "";
          this.deleted = p.deleted === "1" && this.role === "admin";
          // 다른 화면 링크의 짧은 이름 (?agent=…) — 서버 patents_lib.FIELD_ALIASES 와 같게
          const ALIASES = { agent: "agent_name", country: "country", bu: "business_unit", business_unit: "business_unit" };
          const initialHeader = [];
          const seen = new Set();
          Object.keys(p).forEach((k) => {
            const f = k.startsWith("f_") ? k.slice(2) : ALIASES[k];
            if (f && p[k] !== "" && filterKinds[f] !== undefined && !seen.has(f)) { seen.add(f); initialHeader.push({ field: f, value: p[k] }); }
          });

          this.bindTopbarSearch();
          this.bindKeys();

          this.loadError = "";
          let data;
          try {
            data = await this.fetchRows();
          } catch (e) {
            this.loadError = "목록을 불러오지 못했습니다. (" + (e.message || e) + ")";
            return;
          }
          allRows = data.rows || [];
          this.total = allRows.length;
          if (allRows.some((r) => !r.status) && !this.statusList.includes(EMPTY)) this.statusList.push(EMPTY);
          this.buildTable(cols, initialHeader);
        },

        async fetchRows() {
          const url = this.urls.api + (this.deleted ? "?deleted=1" : "");
          const res = await fetch(url, { headers: { Accept: "application/json", "X-Requested-With": "fetch" } });
          if (!res.ok) throw new Error("HTTP " + res.status);
          return res.json();
        },

        uniq(field) {
          const set = new Set();
          allRows.forEach((r) => { if (r[field]) set.add(r[field]); });
          return Array.from(set).sort((a, b) => String(a).localeCompare(String(b), "ko"));
        },

        listParams(values) {
          return { values: [{ label: "(전체)", value: "" }].concat(values.map((v) => (typeof v === "object" ? v : { label: v, value: v }))), clearable: false };
        },

        columnDef([field, title, filter]) {
          const self = this;
          const d = { field, title, headerFilter: filter === "text" ? "input" : false, headerFilterFunc: G.containsFilter,
                      headerFilterPlaceholder: "", formatter: G.fmt.text, minWidth: 70 };
          if (filter === "select") {
            const values = field === "kind" ? this.kinds.filter((k) => allRows.some((r) => r.kind === k))
              : field === "status" ? this.statusList.filter((x) => x !== EMPTY)
              : this.uniq(field);
            Object.assign(d, { headerFilter: "list", headerFilterParams: this.listParams(values), headerFilterFunc: G.equalsFilter });
          }
          switch (field) {
            case "no":
              Object.assign(d, { frozen: true, width: 72, minWidth: 60, hozAlign: "right", sorter: "number",
                formatter: (c) => G.esc(c.getRow().getData().no_label),
                headerFilterFunc: (hv, rv, rd) => G.containsFilter(hv, rd.no_label) });
              break;
            case "title":
              Object.assign(d, { frozen: true, width: 320, minWidth: 160,
                formatter: (c) => '<span class="pl-title">' + G.esc(c.getValue() || "(명칭 없음)") + "</span>",
                tooltip: (e, c) => c.getValue() || "" });
              break;
            case "kind": d.width = 84; break;
            case "status": Object.assign(d, { formatter: G.fmt.chip, width: 84, hozAlign: "center" }); break;
            case "filed_date": case "reg_date": case "next_due":
              Object.assign(d, { width: 104, cssClass: "num" }); break;
            case "app_no": case "reg_no": Object.assign(d, { width: 138, cssClass: "num" }); break;
            case "inventors": Object.assign(d, { width: 170, tooltip: (e, c) => c.getValue() || "",
              formatter: (c) => G.esc(c.getValue()).replace(/\(실\)/g, '<b class="pl-real">(실)</b>') }); break;
            case "remark": case "equipment": case "applicants":
              Object.assign(d, { width: 140, tooltip: (e, c) => c.getValue() || "" }); break;
            case "app_cost": case "reg_cost":
              Object.assign(d, { hozAlign: "right", sorter: "number", width: 116, cssClass: "num",
                formatter: (c) => {
                  const r = c.getRow().getData();
                  const v = G.won(c.getValue());
                  return field === "reg_cost" && r.reg_overridden && v ? v + '<sup class="pl-ov" title="직접 입력값">*</sup>' : v;
                },
                bottomCalc: "sum", bottomCalcFormatter: (c) => G.won(c.getValue()) });
              break;
            case "band":
              Object.assign(d, { title: "D-day", width: 110, hozAlign: "center", formatter: G.fmt.dday,
                sorter: (a, b, ar, br) => {
                  const x = ar.getData().dday, y = br.getData().dday;
                  return (x === null || x === undefined ? 1e9 : x) - (y === null || y === undefined ? 1e9 : y);
                },
                headerFilter: "list",
                headerFilterParams: self.listParams(["overdue", "d30", "d90", "later", "none"].map((b) => ({ label: self.bands[b] || b, value: b }))),
                headerFilterFunc: (hv, rv, rd) => !hv || (rd.band || "none") === hv });
              break;
          }
          return d;
        },

        buildTable(cols, initialHeader) {
          const self = this;
          const hidden = prefs.load() || [];
          const columns = cols.map((c) => {
            const d = this.columnDef(c);
            if (hidden.includes(c[0]) && !["no", "title"].includes(c[0])) d.visible = false;
            return d;
          });
          if (table) { table.destroy(); table = null; }
          const opts = Object.assign({}, window.App ? App.tabulatorDefaults : {}, {
            data: allRows,
            index: "id",
            columns,
            height: "calc(100vh - 292px)",
            layout: "fitData",
            columnHeaderVertAlign: "bottom",
            initialHeaderFilter: initialHeader,
            placeholder: "조건에 맞는 특허가 없습니다",
            rowFormatter(row) {
              const el = row.getElement();
              el.classList.toggle("pl-selected", row.getData().id === selectedId);
            },
          });
          table = new Tabulator(this.$refs.grid, opts);
          table.on("tableBuilt", () => {
            table.setFilter((data) => self.matchRow(data, null));
            self.loaded = true;
            self.refreshColList();
            self.afterFilter();
          });
          table.on("dataFiltered", () => { if (self.loaded) self.$nextTick(() => self.afterFilter()); });
          table.on("rowClick", (e, row) => {
            const id = row.getData().id;
            if (e.ctrlKey || e.metaKey) { window.open(self.detailUrl(id), "_blank"); return; }
            self.openDrawer(id);
          });
          table.on("rowDblClick", (e, row) => { location.href = self.detailUrl(row.getData().id); });
        },

        // ── 필터 ──
        // hf: 헤더 필터 [{field, value}] (null = Tabulator 가 따로 적용) / ignore: 'kind'|'status'
        matchRow(r, hf, ignore) {
          if (this.kind && ignore !== "kind" && r.kind !== this.kind) return false;
          if (this.statuses.length && ignore !== "status" && !this.statuses.includes(r.status || EMPTY)) return false;
          if (this.q) {
            const terms = this.q.toLowerCase().split(/\s+/).filter(Boolean);
            for (const t of terms) {
              let hit = t === s(r.no) || t === s(r.no_label);
              if (!hit) for (const f of this.searchFields) { if (s(r[f]).toLowerCase().includes(t)) { hit = true; break; } }
              if (!hit) return false;
            }
          }
          if (hf) {
            for (const h of hf) {
              if (h.value === null || h.value === undefined || h.value === "") continue;
              if (h.field === "no") { if (!G.containsFilter(h.value, r.no_label)) return false; continue; }
              if (h.field === "band") { if ((r.band || "none") !== h.value) return false; continue; }
              const k = filterKinds[h.field];
              if (k === "select" ? !G.equalsFilter(h.value, r[h.field]) : !G.containsFilter(h.value, r[h.field])) return false;
            }
          }
          return true;
        },

        headerFilters() {
          return table ? table.getHeaderFilters().map((h) => ({ field: h.field, value: h.value })) : [];
        },

        afterFilter() {
          if (!table) return;
          const hf = this.headerFilters();
          const kc = { "": 0 }, sc = {};
          for (const r of allRows) {
            if (this.matchRow(r, hf, "kind")) { kc[""]++; kc[r.kind] = (kc[r.kind] || 0) + 1; }
            if (this.matchRow(r, hf, "status")) { const k = r.status || EMPTY; sc[k] = (sc[k] || 0) + 1; }
          }
          this.kindCounts = kc;
          this.statusCounts = sc;
          this.visibleCount = table.getDataCount("active");
          this.syncUrl(hf);
        },

        apply() {
          if (!table) return;
          table.refreshFilter();
          this.afterFilter();
        },
        setKind(k) { this.kind = k; this.apply(); },
        toggleStatus(st, ev) {
          if (ev && ev.shiftKey) this.statuses = this.statuses.length === 1 && this.statuses[0] === st ? [] : [st];
          else this.statuses = this.statuses.includes(st) ? this.statuses.filter((x) => x !== st) : this.statuses.concat([st]);
          this.apply();
        },
        onSearch() {
          const gs = document.getElementById("global-search");
          if (gs && gs.value !== this.q) gs.value = this.q;
          this.apply();
        },
        resetAll() {
          this.kind = ""; this.statuses = []; this.q = "";
          const gs = document.getElementById("global-search");
          if (gs) gs.value = "";
          if (table) table.clearHeaderFilter();
          this.apply();
        },
        hasFilters() { return !!this.stateQs.replace(/(^|&)deleted=1/, ""); },

        stateObj(hf) {
          const o = { kind: this.kind, status: this.statuses.join(","), q: this.q.trim() };
          (hf || this.headerFilters()).forEach((h) => { if (h.value !== "" && h.value !== null) o["f_" + h.field] = h.value; });
          if (this.deleted) o.deleted = "1";
          return o;
        },
        syncUrl(hf) { this.stateQs = G.setQs(this.stateObj(hf)); },

        exportUrl() { return this.urls.export + "?" + this.stateQs + (this.visibleCols ? "&cols=" + this.visibleCols : ""); },
        printUrl() { return this.urls.print + "?" + this.stateQs + (this.visibleCols ? "&cols=" + this.visibleCols : ""); },
        detailUrl(id) { return this.urls.detail.replace(/\/0$/, "/" + id); },

        async copyLink() {
          try { await navigator.clipboard.writeText(location.href); App.toast("현재 필터가 담긴 주소를 복사했습니다.", "success"); }
          catch (_) { window.prompt("아래 주소를 복사하세요", location.href); }
        },

        async toggleDeleted() {
          this.deleted = !this.deleted;
          this.loaded = false;
          const data = await this.fetchRows();
          allRows = data.rows || [];
          this.total = allRows.length;
          table.replaceData(allRows).then(() => { this.loaded = true; this.afterFilter(); });
        },

        // ── 열 선택 ──
        refreshColList() {
          this.colList = table.getColumns().map((c) => {
            const def = c.getDefinition();
            return { field: def.field, title: def.title, visible: c.isVisible(), locked: ["no", "title"].includes(def.field) };
          });
          this.visibleCols = this.colList.filter((c) => c.visible).map((c) => c.field).join(",");
        },
        toggleColumn(c) {
          const col = table.getColumn(c.field);
          if (!col) return;
          col.toggle();
          this.refreshColList();
          prefs.save(this.colList.filter((x) => !x.visible).map((x) => x.field));
        },
        resetColumns() {
          prefs.clear();
          table.getColumns().forEach((c) => c.show());
          this.refreshColList();
        },

        // ── 저장 필터 ──
        async loadFilters() {
          const r = await App.api(this.urls.filters);
          if (r.ok) this.savedFilters = r.data.items || [];
        },
        async saveFilter() {
          const name = this.newFilter.name.trim();
          if (!name) return;
          const r = await App.api(this.urls.filters, { method: "POST", body: { name, shared: this.newFilter.shared, qs: this.stateQs } });
          if (r.ok) {
            App.toast("'" + name + "' 필터를 저장했습니다.", "success");
            this.newFilter = { name: "", shared: false };
            this.loadFilters();
          }
        },
        async deleteFilter(f) {
          if (!confirm("'" + f.name + "' 필터를 삭제할까요?")) return;
          const r = await App.api(this.urls.filters + "/" + f.id, { method: "DELETE" });
          if (r.ok) this.loadFilters();
        },

        // ── 드로어 ──
        openDrawer(id) {
          const prev = selectedId;
          selectedId = id;
          [prev, id].forEach((x) => { const row = x != null && table.getRow(x); if (row) row.reformat(); });
          const url = this.urls.drawer.replace("/0/", "/" + id + "/");
          htmx.ajax("GET", url, { target: "#drawer-slot", swap: "innerHTML" });
        },
        closeDrawer() {
          const slot = document.getElementById("drawer-slot");
          if (slot) slot.innerHTML = "";
          const prev = selectedId;
          selectedId = null;
          if (prev != null && table) { const row = table.getRow(prev); if (row) row.reformat(); }
        },
        moveDrawer(step) {
          if (selectedId == null || !table) return;
          const rows = table.getRows("active");
          const i = rows.findIndex((r) => r.getData().id === selectedId);
          const next = rows[i + step];
          if (!next) return;
          table.scrollToRow(next, "nearest", false);
          this.openDrawer(next.getData().id);
        },

        bindKeys() {
          if (this._keysBound) return;
          this._keysBound = true;
          window.addEventListener("keydown", (e) => {
            if (selectedId == null) return;
            const t = e.target;
            if (t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
            if (e.key === "ArrowDown") { e.preventDefault(); this.moveDrawer(1); }
            else if (e.key === "ArrowUp") { e.preventDefault(); this.moveDrawer(-1); }
            else if (e.key === "Enter") { location.href = this.detailUrl(selectedId); }
          });
        },

        // 상단바 전역검색을 이 화면의 빠른 검색으로 사용
        bindTopbarSearch() {
          const gs = document.getElementById("global-search");
          if (!gs || gs.dataset.plBound) return;
          gs.dataset.plBound = "1";
          if (this.q) gs.value = this.q;
          gs.addEventListener("input", () => { this.q = gs.value; clearTimeout(this._gsT); this._gsT = setTimeout(() => this.apply(), 200); });
          const form = gs.closest("form");
          if (form) form.addEventListener("submit", (e) => { e.preventDefault(); this.q = gs.value; this.apply(); });
        },
      };
    });

    // ───────────────────────── 상세 탭 ─────────────────────────
    Alpine.data("patentDetail", (tabs) => ({
      tabs: tabs || ["basic"],
      tab: "basic",
      init() {
        const h = location.hash.slice(1);
        this.tab = this.tabs.includes(h) ? h : this.tabs[0];
        window.addEventListener("hashchange", () => {
          const x = location.hash.slice(1);
          if (this.tabs.includes(x)) this.tab = x;
        });
      },
      go(t) {
        this.tab = t;
        history.replaceState(null, "", location.pathname + location.search + "#" + t);
      },
    }));

    // ───────────────────────── 첨부 업로드 ─────────────────────────
    Alpine.data("attachUploader", (uploadUrl, listUrl, maxMb, exts) => ({
      over: false,
      busy: false,
      category: "기타",
      preview: null,      // {url, name, kind:'pdf'|'image'}
      queue: [],
      pick() { this.$refs.file.click(); },
      onDrop(e) { this.over = false; this.send(e.dataTransfer.files); },
      onPick(e) { this.send(e.target.files); e.target.value = ""; },
      async send(fileList) {
        const files = Array.from(fileList || []);
        if (!files.length) return;
        const fd = new FormData();
        const bad = [];
        files.forEach((f) => {
          const ext = (f.name.split(".").pop() || "").toLowerCase();
          if (!exts.includes(ext)) bad.push(f.name + ": 허용되지 않는 형식");
          else if (f.size > maxMb * 1024 * 1024) bad.push(f.name + ": " + maxMb + "MB 초과");
          else fd.append("files", f, f.name);
        });
        bad.forEach((m) => App.toast(m, "error", 6000));
        if (!fd.has("files")) return;
        fd.append("category", this.category);
        this.busy = true;
        try {
          const r = await App.api(uploadUrl, { method: "POST", body: fd });
          const d = r.data || {};
          if (d.added && d.added.length) App.toast(d.added.length + "개 파일을 올렸습니다.", "success");
          (d.duplicates || []).forEach((m) => App.toast("중복으로 건너뜀: " + m, "warning", 6000));
          (d.errors || []).forEach((m) => App.toast(m, "error", 6000));
          htmx.ajax("GET", listUrl, { target: "#attach-list", swap: "outerHTML" });
        } finally {
          this.busy = false;
        }
      },
      show(url, name, kind) { this.preview = { url, name, kind }; },
    }));
  });
})();
