/* Page des fichiers uploades : tri, pagination, filtres par statut et par date (API /api/v1/files). */
(function () {
  "use strict";

  var STATUS_LABELS = { pending: "En attente", ingesting: "Ingestion en cours", indexed: "Index\u00e9", failed: "\u00c9chec" };
  var numberFormat = new Intl.NumberFormat("fr-FR");
  var state = { page: 1, sort: "date", order: "desc" };
  var timer = null;

  function byId(id) {
    return document.getElementById(id);
  }

  function formatSize(bytes) {
    if (bytes < 1024) { return bytes + " o"; }
    if (bytes < 1048576) { return (bytes / 1024).toFixed(1).replace(".", ",") + " Ko"; }
    return (bytes / 1048576).toFixed(1).replace(".", ",") + " Mo";
  }

  function query() {
    var q = new URLSearchParams();
    q.set("page", String(state.page));
    q.set("sort", state.sort);
    q.set("order", state.order);
    if (byId("f-status").value) { q.set("status", byId("f-status").value); }
    if (byId("f-from").value) { q.set("date_from", byId("f-from").value); }
    if (byId("f-to").value) { q.set("date_to", byId("f-to").value); }
    return q.toString();
  }

  function render(files) {
    var body = byId("files-body");
    if (files.length === 0) {
      LW.emptyRow(body, 5, "Aucun fichier ne correspond aux filtres.");
      return;
    }
    body.textContent = "";
    files.forEach(function (f) {
      var tr = document.createElement("tr");
      tr.appendChild(LW.cell(f.original_name));
      tr.appendChild(LW.cell(LW.formatDateTime(f.uploaded_at)));
      tr.appendChild(LW.cell(formatSize(f.size_bytes)));
      var status = LW.cell(STATUS_LABELS[f.status] || f.status, "lw-status-" + f.status);
      if (f.error_message) { status.title = f.error_message; }
      tr.appendChild(status);
      tr.appendChild(LW.cell(f.logs_count === null || f.logs_count === undefined ? "-" : numberFormat.format(f.logs_count)));
      body.appendChild(tr);
    });
  }

  function load() {
    window.clearTimeout(timer);
    LW.getJson("/api/v1/files?" + query()).then(function (data) {
      byId("files-error").classList.add("d-none");
      byId("files-title").textContent = numberFormat.format(data.total) + " fichier" + (data.total > 1 ? "s" : "") +
        (data.pages > 0 ? " \u2014 page " + data.page + "/" + data.pages : "");
      render(data.files);
      LW.renderSortIndicators(state.sort, state.order);
      LW.renderPager(byId("pager"), data.page, data.pages);
      var busy = data.files.some(function (f) { return f.status === "pending" || f.status === "ingesting"; });
      timer = window.setTimeout(load, busy ? 3000 : 30000);
    }).catch(function (err) {
      var box = byId("files-error");
      box.textContent = err.message;
      box.classList.remove("d-none");
    });
  }

  byId("files-filter").addEventListener("submit", function (e) {
    e.preventDefault();
    var from = byId("f-from").value;
    var to = byId("f-to").value;
    if (from && to && from > to) {
      var box = byId("files-error");
      box.textContent = "La date de d\u00e9but doit \u00eatre ant\u00e9rieure ou \u00e9gale \u00e0 la date de fin.";
      box.classList.remove("d-none");
      return;
    }
    state.page = 1;
    load();
  });
  byId("files-filter").addEventListener("reset", function () {
    window.setTimeout(function () { state.page = 1; load(); }, 0);
  });
  LW.onPageClick(byId("pager"), function (page) {
    state.page = page;
    load();
  });
  Array.prototype.forEach.call(document.querySelectorAll("button.lw-sort"), function (btn) {
    btn.addEventListener("click", function () {
      var key = btn.dataset.key;
      state.order = LW.nextOrder(state, key, "date");
      state.sort = key;
      state.page = 1;
      load();
    });
  });
  LW.renderSortIndicators(state.sort, state.order);
  load();
})();
