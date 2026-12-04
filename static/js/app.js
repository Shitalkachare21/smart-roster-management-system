(function () {
  "use strict";

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : "";
  }

  function esc(value) {
    var div = document.createElement("div");
    div.textContent = value == null ? "" : String(value);
    return div.innerHTML;
  }

  function badge(severity) {
    var cls = severity === "ERROR" ? "danger" : severity === "WARNING" ? "warning" : "info";
    return '<span class="badge text-bg-' + cls + '">' + esc(severity) + "</span>";
  }

  document.addEventListener("DOMContentLoaded", function () {
    var modalEl = document.getElementById("editModal");
    if (!modalEl || typeof bootstrap === "undefined") { return; }

    var modal = bootstrap.Modal.getOrCreateInstance(modalEl);
    var bodyEl = document.getElementById("editBody");
    var titleEl = document.getElementById("editTitle");
    var resultEl = document.getElementById("editResult");
    var previewBtn = document.getElementById("editPreview");
    var saveBtn = document.getElementById("editSave");
    var urls = {
      cell: modalEl.dataset.cellUrl,
      preview: modalEl.dataset.previewUrl,
      apply: modalEl.dataset.applyUrl
    };

    var cell = null;            // details of the cell that is open
    var needsConfirm = false;   // true after the server warned about new errors

    function resetSaveButton() {
      needsConfirm = false;
      saveBtn.textContent = "Save";
      saveBtn.className = "btn btn-primary";
    }

    function setButtonsEnabled(enabled) {
      previewBtn.disabled = !enabled;
      saveBtn.disabled = !enabled;
    }

    function postJson(url, data) {
      return fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
        body: JSON.stringify(data)
      }).then(function (response) {
        return response.json().then(function (json) {
          return { status: response.status, json: json };
        });
      });
    }

    function buildPayload(force) {
      var status = document.getElementById("editStatus").value;
      var assignments = [];
      if (status === "WORK") {
        document.querySelectorAll(".assign-check").forEach(function (box) {
          if (!box.checked) { return; }
          var select = document.querySelector('.assign-shift[data-bp="' + box.dataset.bp + '"]');
          assignments.push({ bp_id: Number(box.dataset.bp), shift_id: Number(select.value) });
        });
      }
      return {
        employee: cell.employee.id,
        date: cell.date,
        status: status,
        assignments: assignments,
        lock: document.getElementById("editLock").checked,
        force: !!force
      };
    }

    function issueList(items, empty) {
      if (!items.length) { return '<div class="text-muted small">' + esc(empty) + "</div>"; }
      return '<ul class="list-group list-group-flush small">' + items.map(function (i) {
        return '<li class="list-group-item">' + badge(i.severity) + " " + esc(i.message) +
          (i.suggestion ? '<div class="text-muted">Suggestion: ' + esc(i.suggestion) + "</div>" : "") + "</li>";
      }).join("") + "</ul>";
    }

    function showImpact(r) {
      var html = '<div class="card"><div class="card-header py-2 fw-semibold">Impact of this change</div><div class="card-body">';
      html += '<p class="mb-2 small">Before: <strong>' + r.before.ERROR + "</strong> errors, <strong>" + r.before.WARNING +
        "</strong> warnings. After: <strong>" + r.after.ERROR + "</strong> errors, <strong>" + r.after.WARNING +
        "</strong> warnings.</p>";
      if (r.assignments && r.assignments.length) {
        html += '<p class="small mb-2">Will cover: ' + r.assignments.map(function (a) { return esc(a.label); }).join(", ") + "</p>";
      }
      html += '<h6 class="small fw-bold text-danger">New issues (' + r.new_issues.length + ")</h6>" +
        issueList(r.new_issues, "This change introduces no new issues.");
      html += '<h6 class="small fw-bold text-success mt-3">Resolved issues (' + r.resolved_issues.length + ")</h6>" +
        issueList(r.resolved_issues, "No existing issues are resolved.");
      html += "</div></div>";
      resultEl.innerHTML = html;
    }

    function showError(message) {
      resultEl.innerHTML = '<div class="alert alert-danger py-2 small mb-0">' + esc(message) + "</div>";
    }

    function render(data) {
      cell = data;
      titleEl.textContent = data.employee.name + " - " + data.date_label;
      resultEl.innerHTML = "";
      resetSaveButton();

      var html = "";
      if (data.notes.length) {
        html += '<div class="alert alert-info py-2 small">' + data.notes.map(esc).join("<br>") + "</div>";
      }
      if (!data.editable) {
        html += '<div class="alert alert-warning py-2 small">This roster is published, so it cannot be edited.</div>';
      }

      html += '<div class="mb-3"><label class="form-label fw-semibold" for="editStatus">Status</label>' +
        '<select id="editStatus" class="form-select">' +
        data.statuses.map(function (s) {
          return '<option value="' + s.code + '"' + (s.code === data.status ? " selected" : "") + ">" + esc(s.label) + "</option>";
        }).join("") + "</select></div>";

      var shiftOptions = function (selectedId) {
        return data.shifts.map(function (s) {
          return '<option value="' + s.id + '"' + (s.id === selectedId ? " selected" : "") + ">" + esc(s.label) + "</option>";
        }).join("");
      };

      html += '<div id="editAssignments" class="mb-3"' + (data.status === "WORK" ? "" : ' style="display:none"') + ">" +
        '<label class="form-label fw-semibold">Work assignments</label>' +
        '<div class="form-text mb-1">Tick the brand-processes this person covers on this day. Allocated processes are listed first.</div>' +
        '<div class="assign-list">' +
        data.options.map(function (o) {
          var checked = data.status === "WORK" ? o.selected : o.suggested;
          var role = o.role ? ' <span class="badge text-bg-' + (o.role === "BACKUP" ? "secondary" : "primary") + '">' + esc(o.role.toLowerCase()) + "</span>" : "";
          var closed = o.operates ? ' <span class="text-muted">needs ' + o.required + "</span>" : ' <span class="badge text-bg-light border">closed this day</span>';
          return '<div class="assign-row' + (o.operates ? "" : " closed") + '">' +
            '<label class="form-check-label"><input type="checkbox" class="form-check-input me-2 assign-check" data-bp="' + o.bp_id + '"' + (checked ? " checked" : "") + ">" +
            esc(o.label) + role + closed + "</label>" +
            '<select class="form-select form-select-sm assign-shift" data-bp="' + o.bp_id + '">' + shiftOptions(o.shift_id) + "</select></div>";
        }).join("") + "</div></div>";

      html += '<div class="form-check"><input class="form-check-input" type="checkbox" id="editLock"' + (data.is_locked ? " checked" : "") + ">" +
        '<label class="form-check-label" for="editLock">Lock this day so regenerating the roster keeps it</label></div>';

      bodyEl.innerHTML = html;
      setButtonsEnabled(data.editable);

      document.getElementById("editStatus").addEventListener("change", function () {
        document.getElementById("editAssignments").style.display = this.value === "WORK" ? "" : "none";
        resultEl.innerHTML = "";
        resetSaveButton();
      });
      bodyEl.querySelectorAll("input, select").forEach(function (el) {
        el.addEventListener("change", function () { resultEl.innerHTML = ""; resetSaveButton(); });
      });
    }

    function openCell(employeeId, isoDate) {
      cell = null;
      titleEl.textContent = "Edit";
      bodyEl.textContent = "Loading...";
      resultEl.innerHTML = "";
      resetSaveButton();
      setButtonsEnabled(false);
      modal.show();

      var query = "?employee=" + encodeURIComponent(employeeId) + "&date=" + encodeURIComponent(isoDate);
      fetch(urls.cell + query, { headers: { "Accept": "application/json" } })
        .then(function (response) { return response.json(); })
        .then(function (data) {
          if (!data.ok) { bodyEl.innerHTML = ""; showError(data.error || "Could not load this day."); return; }
          render(data);
        })
        .catch(function () { bodyEl.innerHTML = ""; showError("Could not reach the server."); });
    }

    document.addEventListener("click", function (event) {
      var target = event.target.closest(".editable-cell");
      if (!target) { return; }
      openCell(target.dataset.employee, target.dataset.date);
    });

    previewBtn.addEventListener("click", function () {
      if (!cell) { return; }
      resultEl.innerHTML = '<div class="text-muted small">Checking the impact...</div>';
      postJson(urls.preview, buildPayload(false)).then(function (res) {
        if (!res.json.ok) { showError(res.json.error || "Preview failed."); return; }
        showImpact(res.json);
        if (res.json.new_errors > 0) {
          needsConfirm = true;
          saveBtn.textContent = "Save anyway";
          saveBtn.className = "btn btn-danger";
        } else {
          resetSaveButton();
        }
      }).catch(function () { showError("Could not reach the server."); });
    });

    saveBtn.addEventListener("click", function () {
      if (!cell) { return; }
      var force = needsConfirm;
      saveBtn.disabled = true;
      postJson(urls.apply, buildPayload(force)).then(function (res) {
        saveBtn.disabled = false;
        if (res.status === 409 && res.json.needs_confirmation) {
          showImpact(res.json);
          needsConfirm = true;
          saveBtn.textContent = "Save anyway";
          saveBtn.className = "btn btn-danger";
          return;
        }
        if (!res.json.ok) { showError(res.json.error || "Save failed."); return; }
        window.location.reload();
      }).catch(function () { saveBtn.disabled = false; showError("Could not reach the server."); });
    });
  });
})();