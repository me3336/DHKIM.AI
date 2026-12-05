/* 발명자·포상 화면 스크립트 (WP5)
 * - 사람 목록 빠른 필터 (#pp-filter)
 * - 사람 목록 병합 선택: 2명 미만이면 막기
 * - 포상 원장: 추가/수정 모달에 값 채우기, 삭제
 */
(function () {
  "use strict";

  function ready(fn) {
    if (document.readyState !== "loading") fn();
    else document.addEventListener("DOMContentLoaded", fn);
  }

  ready(function () {
    // ── 빠른 필터 ──
    var filter = document.getElementById("pp-filter");
    var table = document.getElementById("pp-people");
    if (filter && table) {
      filter.addEventListener("input", function () {
        var q = filter.value.trim().toLowerCase();
        table.querySelectorAll("tbody tr").forEach(function (tr) {
          var hay = (tr.getAttribute("data-search") || "").toLowerCase();
          tr.hidden = q !== "" && hay.indexOf(q) < 0;
        });
      });
    }

    // ── 병합 선택 ──
    var pick = document.getElementById("pp-merge-pick");
    if (pick) {
      pick.addEventListener("submit", function (e) {
        var n = pick.querySelectorAll("input[name=ids]:checked").length;
        if (n < 2) {
          e.preventDefault();
          if (window.App) App.toast("병합할 사람을 두 명 이상 선택하세요.", "warning");
        }
      });
    }

    // ── 포상 모달 ──
    var form = document.getElementById("pp-reward-form");
    if (!form) return;
    var delBtn = form.querySelector("[data-pp-reward-delete]");
    var title = document.getElementById("modal-reward-form-title");
    var currentId = null;

    function setVal(name, v) {
      var el = form.elements[name];
      if (el) el.value = v === null || v === undefined ? "" : String(v);
    }
    function open() { window.dispatchEvent(new CustomEvent("open-modal", { detail: "reward-form" })); }

    document.querySelectorAll("[data-pp-reward-new]").forEach(function (b) {
      b.addEventListener("click", function () {
        currentId = null;
        var keepPatent = form.elements.patent_id.value;
        form.reset();
        if (keepPatent) setVal("patent_id", keepPatent);
        form.action = form.dataset.newAction;
        if (delBtn) delBtn.hidden = true;
        if (title) title.textContent = "포상 추가";
        open();
      });
    });

    document.querySelectorAll("[data-pp-reward-edit]").forEach(function (b) {
      b.addEventListener("click", function () {
        var d = {};
        try { d = JSON.parse(b.getAttribute("data-reward")); } catch (_) { return; }
        currentId = d.id;
        ["patent_id", "type", "status", "paid_date", "paid_raw", "person_id", "note"].forEach(function (k) { setVal(k, d[k]); });
        setVal("amount", d.amount === null || d.amount === undefined ? "" : (window.App ? App.fmtWon(d.amount) : d.amount));
        form.action = form.dataset.editAction.replace(/\/0\/edit$/, "/" + d.id + "/edit");
        if (delBtn) delBtn.hidden = false;
        if (title) title.textContent = "포상 수정";
        open();
      });
    });

    if (delBtn) {
      delBtn.addEventListener("click", function () {
        if (!currentId || !confirm("이 포상 기록을 삭제할까요? (변경 이력에는 남습니다)")) return;
        var f = document.createElement("form");
        f.method = "post";
        f.action = form.dataset.deleteAction.replace(/\/0\/delete$/, "/" + currentId + "/delete");
        var tok = document.querySelector('meta[name="csrf-token"]');
        if (tok) {
          var h = document.createElement("input");
          h.type = "hidden"; h.name = "csrf_token"; h.value = tok.content;
          f.appendChild(h);
        }
        document.body.appendChild(f);
        f.submit();
      });
    }
  });
})();
