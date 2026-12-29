/* Page d'accueil : statistiques et graphiques via l'API /api/v1 (aucune donnee n'est inseree en HTML). */
(function () {
  "use strict";

  var REFRESH_MS = 30000;
  var LATEST_COUNT = 10;
  var LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];
  var LEVEL_COLORS = { DEBUG: "#6b7785", INFO: "#2e6fba", WARNING: "#e8833a", ERROR: "#d32f2f", CRITICAL: "#8b0000" };
  var numberFormat = new Intl.NumberFormat("fr-FR");
  var daysChart = null;
  var levelsChart = null;

  function byId(id) {
    return document.getElementById(id);
  }

  function getJson(url) {
    return fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (resp) {
      if (resp.status === 401) {
        window.location.href = "/login?next=/";
        throw new Error("session expiree");
      }
      if (!resp.ok) {
        throw new Error("Erreur " + resp.status);
      }
      return resp.json();
    });
  }

  function showError(message) {
    var box = byId("dash-error");
    box.textContent = message;
    box.classList.toggle("d-none", !message);
  }

  function renderKpis(stats) {
    byId("kpi-total").textContent = numberFormat.format(stats.total_logs);
    byId("kpi-today").textContent = numberFormat.format(stats.logs_today);
    byId("kpi-errors").textContent = numberFormat.format(stats.error_logs);
    byId("kpi-files").textContent = numberFormat.format(stats.files_uploaded);
  }

  function renderDaysChart(perDay) {
    var labels = perDay.map(function (d) { return d.date; });
    var values = perDay.map(function (d) { return d.count; });
    if (daysChart) {
      daysChart.data.labels = labels;
      daysChart.data.datasets[0].data = values;
      daysChart.update();
      return;
    }
    daysChart = new Chart(byId("chart-days"), {
      type: "line",
      data: { labels: labels, datasets: [{ label: "Logs", data: values, borderColor: "#2e6fba",
        backgroundColor: "rgba(46, 111, 186, 0.15)", fill: true, tension: 0.3, pointRadius: 3 }] },
      options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },
        scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } }
    });
  }

  function renderLevelsChart(byLevel) {
    var values = LEVELS.map(function (level) { return byLevel[level] || 0; });
    if (levelsChart) {
      levelsChart.data.datasets[0].data = values;
      levelsChart.update();
      return;
    }
    levelsChart = new Chart(byId("chart-levels"), {
      type: "doughnut",
      data: { labels: LEVELS, datasets: [{ data: values, backgroundColor: LEVELS.map(function (l) { return LEVEL_COLORS[l]; }) }] },
      options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: "bottom" } } }
    });
  }

  function cell(text, className) {
    var td = document.createElement("td");
    td.textContent = text;
    if (className) {
      td.className = className;
    }
    return td;
  }

  function renderLatest(results) {
    var body = byId("latest-logs");
    body.replaceChildren();
    if (!results.length) {
      var empty = document.createElement("tr");
      var td = cell("Aucun log pour le moment.", "text-muted text-center");
      td.colSpan = 4;
      empty.appendChild(td);
      body.appendChild(empty);
      return;
    }
    results.slice(0, LATEST_COUNT).forEach(function (log) {
      var tr = document.createElement("tr");
      tr.appendChild(cell(new Date(log.timestamp).toLocaleString("fr-FR")));
      tr.appendChild(cell(log.level, "lw-level lw-level-" + (LEVEL_COLORS[log.level] ? log.level : "DEBUG")));
      tr.appendChild(cell(log.service));
      tr.appendChild(cell(log.message, "text-break"));
      body.appendChild(tr);
    });
  }

  function refresh() {
    return Promise.all([getJson("/api/v1/stats"), getJson("/api/v1/logs?sort=date&order=desc")])
      .then(function (data) {
        renderKpis(data[0]);
        renderDaysChart(data[0].logs_per_day);
        renderLevelsChart(data[0].logs_by_level);
        renderLatest(data[1].results);
        byId("last-update").textContent = new Date().toLocaleTimeString("fr-FR");
        showError("");
      })
      .catch(function (err) {
        if (err.message !== "session expiree") {
          showError("Impossible de charger les statistiques. Nouvelle tentative automatique dans 30 secondes.");
        }
      });
  }

  refresh();
  window.setInterval(refresh, REFRESH_MS);
})();
