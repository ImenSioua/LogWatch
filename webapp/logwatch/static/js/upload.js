/* Page d'upload : verifications cote navigateur, apercu, envoi avec progression, uploads recents. */
(function () {
  "use strict";

  var CSV_COLUMNS = ["timestamp", "level", "service", "message", "ip", "user", "response_time_ms"];
  var EXTENSIONS = ["csv", "json", "txt"];
  var PREVIEW_LINES = 10;
  var PREVIEW_BYTES = 262144;
  var STATUS_LABELS = { pending: "En attente", ingesting: "Ingestion en cours", indexed: "Index\u00e9", failed: "\u00c9chec" };
  var root = document.getElementById("upload-root");
  var maxBytes = Number(root.dataset.maxMb) * 1024 * 1024;
  var csrf = root.dataset.csrf;
  var input = document.getElementById("file-input");
  var current = null;
  var refreshTimer = null;

  function byId(id) {
    return document.getElementById(id);
  }

  function extensionOf(name) {
    var i = name.lastIndexOf(".");
    return i < 0 ? "" : name.slice(i + 1).toLowerCase();
  }

  function formatSize(bytes) {
    if (bytes < 1024) { return bytes + " o"; }
    if (bytes < 1048576) { return (bytes / 1024).toFixed(1).replace(".", ",") + " Ko"; }
    return (bytes / 1048576).toFixed(1).replace(".", ",") + " Mo";
  }

  function formatDate(iso) {
    var d = new Date(iso);
    return d.toLocaleDateString("fr-FR") + " " + d.toLocaleTimeString("fr-FR");
  }

  function cell(tag, text, className) {
    var el = document.createElement(tag);
    el.textContent = text;
    if (className) { el.className = className; }
    return el;
  }

  // ---------- analyse d'une ligne CSV (guillemets pris en charge) ----------
  function parseCsvLine(line) {
    var out = [];
    var value = "";
    var quoted = false;
    for (var i = 0; i < line.length; i++) {
      var c = line.charAt(i);
      if (quoted) {
        if (c === '"' && line.charAt(i + 1) === '"') { value += '"'; i++; }
        else if (c === '"') { quoted = false; }
        else { value += c; }
      } else if (c === '"') { quoted = true; }
      else if (c === ",") { out.push(value); value = ""; }
      else { value += c; }
    }
    out.push(value);
    return out;
  }

  // ---------- verifications ----------
  function setChecks(items) {
    var list = byId("checks");
    list.textContent = "";
    items.forEach(function (item) {
      var li = document.createElement("li");
      li.appendChild(cell("span", item.ok ? "\u2713 " : "\u2717 ", item.ok ? "lw-check-ok" : "lw-check-ko"));
      li.appendChild(document.createTextNode(item.text));
      list.appendChild(li);
    });
    byId("checks-box").classList.toggle("d-none", items.length === 0);
  }

  function setBanner(id, message) {
    var box = byId(id);
    box.textContent = message || "";
    box.classList.toggle("d-none", !message);
  }

  function clearPreview() {
    var table = byId("preview-table");
    table.querySelector("thead").textContent = "";
    table.querySelector("tbody").textContent = "";
    table.classList.add("d-none");
    byId("preview-hint").classList.remove("d-none");
  }

  function renderPreview(header, rows) {
    var table = byId("preview-table");
    var head = table.querySelector("thead");
    var body = table.querySelector("tbody");
    head.textContent = "";
    body.textContent = "";
    var tr = document.createElement("tr");
    header.forEach(function (h) { tr.appendChild(cell("th", h)); });
    head.appendChild(tr);
    rows.forEach(function (row) {
      var r = document.createElement("tr");
      header.forEach(function (_, i) { r.appendChild(cell("td", row[i] === undefined ? "" : String(row[i]))); });
      body.appendChild(r);
    });
    table.classList.remove("d-none");
    byId("preview-hint").classList.add("d-none");
  }

  function analyse(type, text) {
    var lines = text.replace(/^\uFEFF/, "").split(/\r?\n/).filter(function (l) { return l.trim() !== ""; });
    var problems = [];
    var header = [];
    var rows = [];
    if (lines.length === 0) {
      return { problems: ["Le fichier est vide."], header: header, rows: rows };
    }
    if (type === "csv") {
      var head = parseCsvLine(lines[0]).map(function (h) { return h.trim(); });
      if (head.join(",") !== CSV_COLUMNS.join(",")) {
        problems.push("En-t\u00eate invalide : attendu " + CSV_COLUMNS.join(",") + ".");
      }
      header = CSV_COLUMNS;
      lines.slice(1, PREVIEW_LINES + 1).forEach(function (line, i) {
        var values = parseCsvLine(line);
        if (values.length !== CSV_COLUMNS.length && problems.length < 3) {
          problems.push("Ligne " + (i + 2) + " : " + values.length + " colonne(s) au lieu de " + CSV_COLUMNS.length + ".");
        }
        rows.push(values);
      });
      if (lines.length < 2) { problems.push("Le fichier ne contient aucune ligne de donn\u00e9es."); }
    } else if (type === "json") {
      var keys = [];
      lines.slice(0, PREVIEW_LINES).forEach(function (line, i) {
        if (i === 0 && line.charAt(0) === "[") {
          problems.push("Tableau JSON non support\u00e9 : un objet JSON par ligne est attendu.");
          return;
        }
        try {
          var obj = JSON.parse(line);
          if (obj === null || typeof obj !== "object" || Array.isArray(obj)) { throw new Error("objet attendu"); }
          Object.keys(obj).forEach(function (k) { if (keys.indexOf(k) < 0) { keys.push(k); } });
          rows.push(obj);
        } catch (e) {
          if (problems.length < 3) { problems.push("Ligne " + (i + 1) + " : JSON invalide."); }
        }
      });
      header = keys;
    } else {
      header = ["date", "niveau", "service", "message"];
      lines.slice(0, PREVIEW_LINES).forEach(function (line, i) {
        var parts = line.trim().split(/\s+/);
        if (parts.length < 4) {
          if (problems.length < 3) { problems.push("Ligne " + (i + 1) + " : 4 \u00e9l\u00e9ments s\u00e9par\u00e9s par des espaces attendus."); }
          return;
        }
        rows.push([parts[0], parts[1], parts[2], parts.slice(3).join(" ")]);
      });
    }
    return { problems: problems, header: header, rows: rows };
  }

  function evaluate(file) {
    var type = byId("file-type").value;
    var ext = extensionOf(file.name);
    var checks = [];
    var ok = true;

    var extOk = EXTENSIONS.indexOf(ext) >= 0;
    checks.push({ ok: extOk, text: extOk ? "Format .{ext} autoris\u00e9".replace("{ext}", ext) : "Extension non autoris\u00e9e : .csv, .json ou .txt uniquement" });
    ok = ok && extOk;

    var typeOk = extOk && ext === type;
    if (extOk) { checks.push({ ok: typeOk, text: typeOk ? "Le type choisi correspond \u00e0 l'extension" : "Le type choisi (" + type.toUpperCase() + ") ne correspond pas \u00e0 l'extension (." + ext + ")" }); }
    ok = ok && typeOk;

    var sizeOk = file.size > 0 && file.size <= maxBytes;
    checks.push({ ok: sizeOk, text: file.size === 0 ? "Le fichier est vide" : (sizeOk ? "Taille " + formatSize(file.size) + " (maximum " + (maxBytes / 1048576) + " Mo)" : "Fichier trop volumineux : " + formatSize(file.size) + " (maximum " + (maxBytes / 1048576) + " Mo)") });
    ok = ok && sizeOk;

    if (!ok || !typeOk) {
      setChecks(checks);
      clearPreview();
      return Promise.resolve(false);
    }
    return file.slice(0, PREVIEW_BYTES).text().then(function (text) {
      var result = analyse(type, text);
      if (result.problems.length === 0) {
        checks.push({ ok: true, text: "Contenu valide (aper\u00e7u des " + PREVIEW_LINES + " premi\u00e8res lignes)" });
      } else {
        result.problems.forEach(function (p) { checks.push({ ok: false, text: p }); });
      }
      setChecks(checks);
      renderPreview(result.header, result.rows);
      return result.problems.length === 0;
    });
  }

  function onFileChosen(file) {
    current = file;
    setBanner("upload-error", "");
    setBanner("upload-success", "");
    byId("progress-wrap").classList.add("d-none");
    var ext = extensionOf(file.name);
    if (EXTENSIONS.indexOf(ext) >= 0) { byId("file-type").value = ext; }
    byId("btn-send").disabled = true;
    evaluate(file).then(function (valid) { byId("btn-send").disabled = !valid; });
  }

  function reset() {
    current = null;
    input.value = "";
    setChecks([]);
    clearPreview();
    setBanner("upload-error", "");
    setBanner("upload-success", "");
    byId("progress-wrap").classList.add("d-none");
    byId("btn-send").disabled = true;
  }

  // ---------- envoi avec barre de progression ----------
  function send() {
    if (!current) { return; }
    var btn = byId("btn-send");
    var wrap = byId("progress-wrap");
    var bar = byId("progress-bar");
    var form = new FormData();
    form.append("file", current);
    var xhr = new XMLHttpRequest();
    xhr.open("POST", "/upload");
    xhr.setRequestHeader("X-CSRFToken", csrf);
    xhr.setRequestHeader("Accept", "application/json");
    btn.disabled = true;
    setBanner("upload-error", "");
    setBanner("upload-success", "");
    wrap.classList.remove("d-none");
    bar.style.width = "0%";
    bar.textContent = "0 %";
    xhr.upload.addEventListener("progress", function (e) {
      if (e.lengthComputable) {
        var pct = Math.round((e.loaded / e.total) * 100);
        bar.style.width = pct + "%";
        bar.textContent = pct + " %";
      }
    });
    xhr.addEventListener("load", function () {
      var data = {};
      try { data = JSON.parse(xhr.responseText); } catch (e) { data = {}; }
      if (xhr.status === 202) {
        bar.style.width = "100%";
        bar.textContent = "100 %";
        setBanner("upload-success", "Fichier \u00ab " + data.original_name + " \u00bb accept\u00e9 (" + data.rows + " ligne(s)) : ingestion en cours.");
        current = null;
        input.value = "";
        loadRecent();
      } else if (xhr.status === 401) {
        window.location.href = "/login?next=/upload";
      } else {
        wrap.classList.add("d-none");
        setBanner("upload-error", data.message || "Erreur " + xhr.status + " pendant l'envoi.");
        btn.disabled = false;
      }
    });
    xhr.addEventListener("error", function () {
      wrap.classList.add("d-none");
      setBanner("upload-error", "Impossible de joindre le serveur. R\u00e9essayez.");
      btn.disabled = false;
    });
    xhr.send(form);
  }

  // ---------- uploads recents ----------
  function renderRecent(files) {
    var body = byId("recent-files");
    body.textContent = "";
    if (files.length === 0) {
      var empty = document.createElement("tr");
      var td = cell("td", "Aucun fichier envoy\u00e9 pour le moment.", "text-muted text-center");
      td.colSpan = 5;
      empty.appendChild(td);
      body.appendChild(empty);
      return;
    }
    files.forEach(function (f) {
      var tr = document.createElement("tr");
      tr.appendChild(cell("td", f.original_name));
      tr.appendChild(cell("td", formatDate(f.uploaded_at)));
      tr.appendChild(cell("td", formatSize(f.size_bytes)));
      var status = cell("td", STATUS_LABELS[f.status] || f.status, "lw-status-" + f.status);
      if (f.error_message) { status.title = f.error_message; }
      tr.appendChild(status);
      tr.appendChild(cell("td", f.logs_count === null || f.logs_count === undefined ? "-" : new Intl.NumberFormat("fr-FR").format(f.logs_count)));
      body.appendChild(tr);
    });
  }

  function loadRecent() {
    window.clearTimeout(refreshTimer);
    fetch("/api/v1/files?page_size=5&sort=date&order=desc", { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp.ok) { throw new Error("Erreur " + resp.status); }
        return resp.json();
      })
      .then(function (data) {
        renderRecent(data.files);
        var busy = data.files.some(function (f) { return f.status === "pending" || f.status === "ingesting"; });
        refreshTimer = window.setTimeout(loadRecent, busy ? 3000 : 30000);
      })
      .catch(function () {
        refreshTimer = window.setTimeout(loadRecent, 30000);
      });
  }

  // ---------- branchements ----------
  var zone = byId("dropzone");
  if (zone) {
    input.addEventListener("change", function () { if (input.files.length) { onFileChosen(input.files[0]); } });
    ["dragenter", "dragover"].forEach(function (name) {
      zone.addEventListener(name, function (e) { e.preventDefault(); zone.classList.add("is-over"); });
    });
    ["dragleave", "drop"].forEach(function (name) {
      zone.addEventListener(name, function (e) { e.preventDefault(); zone.classList.remove("is-over"); });
    });
    zone.addEventListener("drop", function (e) {
      if (e.dataTransfer.files.length) { onFileChosen(e.dataTransfer.files[0]); }
    });
    byId("file-type").addEventListener("change", function () {
      if (!current) { return; }
      byId("btn-send").disabled = true;
      evaluate(current).then(function (valid) { byId("btn-send").disabled = !valid; });
    });
    byId("btn-send").addEventListener("click", send);
    byId("btn-cancel").addEventListener("click", reset);
  }
  loadRecent();
})();
