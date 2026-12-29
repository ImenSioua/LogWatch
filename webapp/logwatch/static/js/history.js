/* Page Historique : recherches de l'utilisateur connecte (API /api/v1/history), avec relance en un clic. */
(function () {
  "use strict";

  var numberFormat = new Intl.NumberFormat("fr-FR");
  var page = 1;

  function byId(id) {
    return document.getElementById(id);
  }

  function render(entries) {
    var body = byId("history-body");
    if (entries.length === 0) {
      LW.emptyRow(body, 5, "Aucune recherche pour le moment.");
      return;
    }
    body.textContent = "";
    entries.forEach(function (entry) {
      var tr = document.createElement("tr");
      tr.appendChild(LW.cell(LW.formatDateTime(entry.executed_at)));
      tr.appendChild(LW.cell(LW.describeSearch(entry), "lw-msg"));
      tr.appendChild(LW.cell(numberFormat.format(entry.results_count)));
      tr.appendChild(LW.cell(numberFormat.format(entry.duration_ms) + " ms"));
      var actions = document.createElement("td");
      var link = document.createElement("a");
      link.className = "btn btn-sm btn-outline-primary";
      link.href = LW.searchLink(entry);
      link.textContent = "Relancer";
      actions.appendChild(link);
      tr.appendChild(actions);
      body.appendChild(tr);
    });
  }

  function load() {
    LW.getJson("/api/v1/history?page_size=20&page=" + page).then(function (data) {
      byId("history-error").classList.add("d-none");
      byId("history-title").textContent = numberFormat.format(data.total) + " recherche" + (data.total > 1 ? "s" : "") +
        (data.pages > 0 ? " \u2014 page " + data.page + "/" + data.pages : "");
      render(data.history);
      LW.renderPager(byId("pager"), data.page, data.pages);
    }).catch(function (err) {
      var box = byId("history-error");
      box.textContent = err.message;
      box.classList.remove("d-none");
    });
  }

  LW.onPageClick(byId("pager"), function (p) {
    page = p;
    load();
  });
  load();
})();
