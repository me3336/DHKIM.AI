/* 특허관리 웹 — 공통 스크립트
 * - window.App: toast(), fmtWon(), api() 등 공통 헬퍼
 * - Alpine store 'ui' + 권한 전환 모달(unlockModal)
 * - HTMX 오류 처리(403/409/5xx → 토스트), 단축키('/' 검색)
 * - Tabulator 한국어 로케일(App.tabulatorDefaults)
 * 이 파일은 alpine.min.js 보다 먼저 로드된다(둘 다 defer, 순서 유지).
 */
(function () {
  "use strict";

  const LS_ACTOR = "patent.actor_name";

  // ───────────── CSRF 토큰 (app/csrf.py) ─────────────
  // base.html <meta name="csrf-token"> 값을 같은 출처의 POST/PUT/PATCH/DELETE 요청에 헤더로 붙인다.
  function csrfToken() {
    const m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.content : "";
  }
  const UNSAFE = /^(POST|PUT|PATCH|DELETE)$/i;
  const _fetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    init = init || {};
    const method = (init.method || (input && input.method) || "GET").toUpperCase();
    const url = typeof input === "string" ? input : (input && input.url) || "";
    let sameOrigin = true;
    try { sameOrigin = new URL(url, location.href).origin === location.origin; } catch (_) {}
    if (UNSAFE.test(method) && sameOrigin && csrfToken()) {
      const h = new Headers(init.headers || (input && input.headers) || {});
      if (!h.has("X-CSRFToken")) h.set("X-CSRFToken", csrfToken());
      init = Object.assign({}, init, { headers: h });
    }
    return _fetch(input, init);
  };
  // HTMX 요청
  document.addEventListener("htmx:configRequest", (e) => {
    if (UNSAFE.test(e.detail.verb || "") && csrfToken()) e.detail.headers["X-CSRFToken"] = csrfToken();
  });
  // 템플릿에 csrf_field() 가 빠진 POST 폼(동적 생성 등) 보충
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (!(f instanceof HTMLFormElement) || (f.method || "").toLowerCase() !== "post") return;
    if (!f.querySelector('input[name="csrf_token"]') && csrfToken()) {
      const h = document.createElement("input");
      h.type = "hidden"; h.name = "csrf_token"; h.value = csrfToken();
      f.appendChild(h);
    }
  }, true);

  // ───────────── 토스트 ─────────────
  function toast(message, type = "info", timeout = 3500) {
    const box = document.getElementById("toasts");
    if (!box || !message) return;
    const el = document.createElement("div");
    el.className = "toast toast-" + type;
    el.textContent = message;
    box.appendChild(el);
    if (timeout > 0) autohide(el, timeout);
    return el;
  }
  function autohide(el, timeout) {
    setTimeout(() => {
      el.classList.add("hide");
      setTimeout(() => el.remove(), 300);
    }, timeout);
  }

  // ───────────── 숫자/날짜 ─────────────
  const won = new Intl.NumberFormat("ko-KR");
  function fmtWon(v) {
    if (v === null || v === undefined || v === "") return "";
    const n = Number(v);
    return Number.isFinite(n) ? won.format(Math.round(n)) : String(v);
  }
  function parseWon(s) {
    if (s === null || s === undefined) return null;
    const t = String(s).replace(/[,\s원₩]/g, "");
    if (t === "") return null;
    const n = Number(t);
    return Number.isFinite(n) ? Math.round(n) : null;
  }

  // ───────────── fetch 래퍼 (JSON) ─────────────
  async function api(url, { method = "GET", body = null, headers = {} } = {}) {
    const opts = { method, headers: Object.assign({ "Accept": "application/json", "X-Requested-With": "fetch" }, headers) };
    if (body !== null) {
      if (body instanceof FormData) opts.body = body;
      else { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
    }
    const res = await fetch(url, opts);
    let data = null;
    try { data = await res.json(); } catch (_) { /* 비 JSON 응답 */ }
    if (!res.ok) handleHttpError(res.status, data);
    return { ok: res.ok, status: res.status, data };
  }

  function handleHttpError(status, data) {
    const msg = (data && data.message) || null;
    if (status === 403) {
      toast(msg || "권한이 필요합니다.", "warning");
      if (window.Alpine) Alpine.store("ui").openUnlock(data && data.required_role);
    } else if (status === 409) {
      toast(msg || "다른 사용자가 먼저 수정했습니다. 새로고침 후 다시 시도하세요.", "error", 6000);
    } else if (status === 501) {
      toast(msg || "아직 구현되지 않은 기능입니다.", "info");
    } else if (status >= 500) {
      toast(msg || "서버 오류가 발생했습니다.", "error", 6000);
    } else if (msg) {
      toast(msg, "error");
    }
  }

  // ───────────── Tabulator 한국어 ─────────────
  const tabulatorDefaults = {
    locale: "ko",
    langs: {
      ko: {
        data: { loading: "불러오는 중…", error: "오류" },
        groups: { item: "건", items: "건" },
        pagination: {
          page_size: "페이지 크기", page_title: "페이지", first: "처음", first_title: "처음",
          last: "끝", last_title: "끝", prev: "이전", prev_title: "이전", next: "다음", next_title: "다음",
          all: "전체", counter: { showing: "", of: "/", rows: "건", pages: "페이지" },
        },
        headerFilters: { default: "필터…" },
      },
    },
    placeholder: "표시할 데이터가 없습니다",
    layout: "fitDataStretch",
    height: "calc(100vh - 230px)",
  };
  // 금액 포매터: Tabulator column formatter 로 사용
  function tabulatorWon(cell) { return fmtWon(cell.getValue()); }

  window.App = { toast, fmtWon, parseWon, api, handleHttpError, tabulatorDefaults, tabulatorWon, LS_ACTOR };

  // ───────────── Alpine ─────────────
  document.addEventListener("alpine:init", () => {
    Alpine.store("ui", {
      unlockOpen: false,
      unlockRole: "finance",
      openUnlock(role) {
        if (role === "finance" || role === "admin") this.unlockRole = role;
        this.unlockOpen = true;
      },
      closeUnlock() { this.unlockOpen = false; },
    });

    // 보기 설정: html[data-fs|data-width] 로 CSS 변수를 바꾸고 localStorage 에 기억한다
    Alpine.data("viewMenu", () => ({
      open: false, fs: "md", width: "std",
      init() {
        try {
          const v = JSON.parse(localStorage.getItem("pm.view") || "{}");
          this.fs = v.fs || "md"; this.width = v.width || "std";
        } catch (_) {}
      },
      set(key, val) { this[key] = val; this.apply(); },
      reset() { this.fs = "md"; this.width = "std"; this.apply(); },
      apply() {
        const d = document.documentElement;
        const fs = this.fs === "md" ? "" : this.fs, w = this.width === "std" ? "" : this.width;
        fs ? d.dataset.fs = fs : delete d.dataset.fs;
        w ? d.dataset.width = w : delete d.dataset.width;
        try { localStorage.setItem("pm.view", JSON.stringify({ fs, width: w })); } catch (_) {}
        window.dispatchEvent(new Event("resize"));   // Tabulator 등이 폭을 다시 계산하도록
      },
    }));

    Alpine.data("unlockModal", () => ({
      form: { role: "finance", passcode: "", actor_name: "" },
      error: "",
      busy: false,
      init() {
        try { this.form.actor_name = localStorage.getItem(LS_ACTOR) || document.body.dataset.actor || ""; } catch (_) {}
        this.$watch("$store.ui.unlockOpen", (open) => {
          if (!open) return;
          this.form.role = this.$store.ui.unlockRole || "finance";
          this.form.passcode = "";
          this.error = "";
          this.$nextTick(() => this.$refs.pass && this.$refs.pass.focus());
        });
      },
      async submit() {
        this.busy = true; this.error = "";
        try {
          const res = await fetch("/auth/unlock", {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "fetch" },
            body: JSON.stringify(this.form),
          });
          const data = await res.json().catch(() => ({}));
          if (res.ok && data.ok) {
            try { localStorage.setItem(LS_ACTOR, this.form.actor_name || ""); } catch (_) {}
            location.reload();
            return;
          }
          this.error = data.message || "전환하지 못했습니다.";
          this.form.passcode = "";
          this.$refs.pass && this.$refs.pass.focus();
        } catch (e) {
          this.error = "서버에 연결할 수 없습니다.";
        } finally {
          this.busy = false;
        }
      },
      async lock() {
        await fetch("/auth/lock", { method: "POST", headers: { "Accept": "application/json", "X-Requested-With": "fetch" } });
        location.reload();
      },
    }));
  });

  // ───────────── HTMX ─────────────
  document.addEventListener("htmx:responseError", (e) => {
    const xhr = e.detail.xhr;
    let data = null;
    try { data = JSON.parse(xhr.responseText); } catch (_) {}
    // 알림 폴링 실패는 조용히 무시
    if (e.detail.elt && e.detail.elt.id === "alert-bell") return;
    handleHttpError(xhr.status, data);
  });
  document.addEventListener("htmx:sendError", (e) => {
    if (e.detail.elt && e.detail.elt.id === "alert-bell") return;
    toast("서버에 연결할 수 없습니다.", "error");
  });
  // 서버가 HX-Trigger: {"toast": {"message": "...", "type": "success"}} 를 보내면 토스트
  document.addEventListener("toast", (e) => {
    const d = e.detail || {};
    toast(d.message || d.value, d.type || "info");
  });

  // ───────────── 페이지 로드 ─────────────
  document.addEventListener("DOMContentLoaded", () => {
    // flash 메시지 자동 숨김
    document.querySelectorAll(".toast[data-autohide]").forEach((el, i) => autohide(el, 4000 + i * 400));

    // localStorage 의 이름을 세션과 동기화 (세션에 이름이 없을 때만)
    try {
      const saved = localStorage.getItem(LS_ACTOR);
      if (saved && !document.body.dataset.actor) {
        fetch("/auth/actor", {
          method: "POST",
          headers: { "Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "fetch" },
          body: JSON.stringify({ actor_name: saved }),
        }).catch(() => {});
      }
    } catch (_) {}

    // '/' 키 → 전역 검색
    document.addEventListener("keydown", (e) => {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
      const t = e.target;
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      const box = document.getElementById("global-search");
      if (box) { e.preventDefault(); box.focus(); box.select(); }
    });
  });
})();
