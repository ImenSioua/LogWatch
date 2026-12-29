/* Page des resultats : tableau pagine (50/page), tri, total, export CSV, detail d'un log en fenetre modale. */
(function () {
  "use strict";

  var root = document.getElementById("results-root");
  var MAX_PAGE = Number(root.dataset.maxPage);
  var EXPORT_MAX = Number(root.dataset.exportMax);
  var FILTER_KEYS = ["q", "level", "service", "date_from", "date_to"];
  var numberFormat = new Intl.NumberFormat("fr-FR");
  var params = new URLSearchParams(window.location.search);
  var state = {
    page: Math.max(1, Number.parseInt(params.get("page"), 10) || 1),
    sort: params.get("sort") || "date",
    order: params.get("order") || "desc"
  };
  var modal = null;

  function byId(id) {
    return document.getElementById(id);
  }

  function filterParams() {
    var out = new URLSearchParams();
    FILTER_KEYS.forEach(function (key) {
      params.getAll(key).forEach(function (value) { if (value !== "") { out.append(key, value); } });
    });
    return out;
  }

  function show(id, message) {
    var box = byId(id);
    box.textContent = message || "";
    box.classList.toggle("d-none", !message);
  }

  // ---------- tableau ----------
  function renderRows(results) {
    var body = byId("results-body");
    body.textContent = "";
    if (results.length === 0) {
      var tr = document.createElement("tr");
      var td = LW.cell("Aucun log ne correspond \u00e0 cette recherche.", "text-muted text-center");
      td.colSpan = 5;
      tr.appendChild(td);
      body.appendChild(tr);
      return;
    }
    results.forEach(function (item) {
      var row = document.createElement("tr");
      row.appendChild(LW.cell(LW.formatDateTime(item.timestamp)));
      row.appendChild(LW.cell(item.level || "", "lw-level lw-level-" + item.level));
      row.appendChild(LW.cell(item.service || ""));
      row.appendChild(LW.cell(item.message || "", "lw-msg"));
      var actions = document.createElement("td");
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm btn-outline-primary";
      btn.textContent = "D\u00e9tails";
      btn.dataset.id = item.id;
      actions.appendChild(btn);
      row.appendChild(actions);
      body.appendChild(row);
    });
  }

  // ---------- chargement ----------
  function syncUrl() {
    var url = filterParams();
    url.set("page", String(state.page));
    url.set("sort", state.sort);
    url.set("order", state.order);
    window.history.replaceState(null, "", window.location.pathname + "?" + url.toString());
  }

  function updateLinks(total) {
    var filters = filterParams().toString();
    byId("export-csv").href = "/search/export" + (filters ? "?" + filters : "");
    byId("export-csv").classList.toggle("d-none", total === 0);
    byId("edit-search").href = "/recherche" + (filters ? "?" + filters : "");
    byId("back-link").href = byId("edit-search").href;
  }

  function load() {
    var query = filterParams();
    query.set("page", String(state.page));
    query.set("sort", state.sort);
    query.set("order", state.order);
    show("results-error", "");
    LW.getJson("/search?" + query.toString()).then(function (data) {
      var last = data.pages;
      byId("results-title").textContent = numberFormat.format(data.total) + " r\u00e9sultat" + (data.total > 1 ? "s" : "") +
        (last > 0 ? " \u2014 page " + data.page + "/" + numberFormat.format(last) : "");
      byId("page-info").textContent = "Affichage " + data.page_size + " logs / page";
      renderRows(data.results);
      LW.renderSortIndicators(state.sort, state.order);
      LW.renderPager(byId("pager"), data.page, Math.min(last, MAX_PAGE));
      updateLinks(data.total);
      var notices = [];
      if (last > MAX_PAGE) {
        notices.push("Seuls les " + numberFormat.format(MAX_PAGE * data.page_size) + " premiers logs sont consultables : affinez la recherche avec des filtres.");
      }
      if (data.total > EXPORT_MAX) {
        notices.push("L'export CSV est limit\u00e9 \u00e0 " + numberFormat.format(EXPORT_MAX) + " lignes.");
      }
      show("results-notice", notices.join(" "));
      syncUrl();
    }).catch(function (err) {
      byId("results-title").textContent = "R\u00e9sultats indisponibles";
      byId("results-body").textContent = "";
      show("results-error", err.message);
    });
  }

  // ---------- detail d'un log ----------
  function openDetail(id) {
    var body = byId("detail-body");
    body.textContent = "";
    show("detail-error", "");
    modal = modal || new window.bootstrap.Modal(byId("detail-modal"));
    modal.show();
    LW.getJson("/api/v1/logs/" + encodeURIComponent(id)).then(function (data) {
      var rows = [["id", data.id], ["index", data.index]];
      Object.keys(data.log).forEach(function (key) { rows.push([key, data.log[key]]); });
      rows.forEach(function (pair) {
        var tr = document.createElement("tr");
        var th = document.createElement("th");
        th.scope = "row";
        th.className = "w-25";
        th.textContent = pair[0];
        tr.appendChild(th);
        tr.appendChild(LW.cell(typeof pair[1] === "object" ? JSON.stringify(pair[1]) : String(pair[1])));
        body.appendChild(tr);
      });
    }).catch(function (err) {
      show("detail-error", err.message);
    });
  }

  // ---------- evenements ----------
  byId("results-body").addEventListener("click", function (e) {
    var btn = e.target.closest("button[data-id]");
    if (btn) { openDetail(btn.dataset.id); }
  });
  LW.onPageClick(byId("pager"), function (page) {
    state.page = page;
    load();
    window.scrollTo(0, 0);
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
