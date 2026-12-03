/* 기한 관리 (WP8) — 처리상태 버튼을 새로고침 없이 기록한다.
 * JS 가 없으면 폼 POST → 서버가 redirect 하므로 그대로 동작한다.
 */
(function () {
  "use strict";
  const TONES = { "납부완료": "good", "포기예정": "danger", "검토중": "warn" };

  function setState(cell, state) {
    const box = cell.querySelector(".ack-state");
    if (box) {
      box.textContent = "";
      if (state) {
        const t = document.createElement("span");
        t.className = "tag tag-" + (TONES[state] || "info");
        t.textContent = state;
        box.appendChild(t);
      }
    }
    const form = cell.querySelector(".ack-form");
    if (!form) return;
    let clear = form.querySelector('button[value="해제"]');
    if (state && !clear) {
      clear = document.createElement("button");
      clear.className = "ack-btn";
      clear.name = "state";
      clear.value = "해제";
      clear.textContent = "해제";
      form.appendChild(clear);
    } else if (!state && clear) {
      clear.remove();
    }
  }

  document.addEventListener("submit", async (e) => {
    const form = e.target.closest && e.target.closest(".ack-form");
    if (!form) return;
    e.preventDefault();
    const btn = e.submitter;
    const state = btn ? btn.value : "";
    if (state === "포기예정" && !confirm("이 회차를 '포기예정'으로 표시할까요?")) return;
    const body = new FormData(form);
    body.set("state", state);
    form.querySelectorAll("button").forEach((b) => (b.disabled = true));
    try {
      const res = await App.api(form.action, { method: "POST", body });
      if (!res.ok) return;
      const row = form.closest("tr");
      const cell = form.closest(".ack-cell");
      setState(cell, res.data.state);
      App.toast(res.data.message, "success");
      if (res.data.moved && row) {
        row.classList.add("row-done");
        App.toast("새로고침하면 다음 회차가 표시됩니다.", "info");
      } else if (row) {
        row.classList.remove("row-done");
      }
    } finally {
      form.querySelectorAll("button").forEach((b) => (b.disabled = false));
    }
  });

  // 필터 select 를 바꾸면 바로 조회
  document.addEventListener("change", (e) => {
    const f = e.target.closest && e.target.closest("#dl-filters");
    if (f && e.target.tagName === "SELECT") f.submit();
  });
})();
