(function () {
  "use strict";

  var STORAGE_KEY = "sapsf-color-scheme";

  function getMeta() {
    return document.querySelector('meta[name="color-scheme"]');
  }

  function osPrefersDark() {
    return Boolean(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  }

  function currentStoredScheme() {
    try {
      var val = window.localStorage.getItem(STORAGE_KEY);
      return val === "light" || val === "dark" ? val : null;
    } catch (err) {
      return null;
    }
  }

  function renderedScheme() {
    var meta = getMeta();
    var content = meta ? meta.getAttribute("content") : "light dark";
    if (content === "dark" || content === "light") return content;
    return osPrefersDark() ? "dark" : "light";
  }

  function applyScheme(theme) {
    var meta = getMeta();
    if (!meta) return;
    if (theme === "light" || theme === "dark") {
      meta.setAttribute("content", theme);
      document.documentElement.setAttribute("data-sapsf-theme", theme);
      try {
        window.localStorage.setItem(STORAGE_KEY, theme);
      } catch (err) {}
    } else {
      meta.setAttribute("content", "light dark");
      document.documentElement.setAttribute("data-sapsf-theme", "system");
      try {
        window.localStorage.removeItem(STORAGE_KEY);
      } catch (err) {}
    }
  }

  function getCsrfToken() {
    var bar = document.querySelector(".sapsf-bar");
    if (bar && bar.getAttribute("data-csrf")) return bar.getAttribute("data-csrf");
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.getAttribute("content")) return meta.getAttribute("content");
    var input = document.querySelector('input[name="csrf_token"]');
    return input ? input.value : "";
  }

  function persistContext(fields) {
    var body = new URLSearchParams();
    var csrf = getCsrfToken();
    if (csrf) {
      body.set("csrf_token", csrf);
      body.set("csrf", csrf);
    }
    Object.keys(fields).forEach(function (key) {
      if (fields[key] !== undefined && fields[key] !== null) {
        body.set(key, String(fields[key]));
      }
    });
    var headers = { "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" };
    if (csrf) headers["X-CSRF-Token"] = csrf;
    return fetch("/_sapsf_ui/context", {
      method: "POST",
      headers: headers,
      body: body.toString(),
      credentials: "same-origin",
    }).then(function (resp) {
      return resp.ok ? resp.json() : null;
    }).catch(function () {
      return null;
    });
  }

  function updateContextChips(ctx) {
    if (!ctx) return;
    var parts = [ctx.client_name, ctx.engagement_name].filter(function (v) { return v && v.trim(); });
    var label = parts.length ? parts.join(" — ") : "Set engagement";
    document.querySelectorAll("[data-sapsf-ctx-label]").forEach(function (el) {
      el.textContent = label;
    });
    var clientEl = document.getElementById("sapsf-ctx-client");
    var engEl = document.getElementById("sapsf-ctx-engagement");
    var tenantEl = document.getElementById("sapsf-ctx-tenant");
    if (clientEl) clientEl.value = ctx.client_name || "";
    if (engEl) engEl.value = ctx.engagement_name || "";
    if (tenantEl) tenantEl.value = ctx.active_tenant_alias || "";
    document.querySelectorAll('input[name="sapsf_theme_choice"]').forEach(function (radio) {
      radio.checked = radio.value === (ctx.theme || "system");
    });
  }

  function installLightDismissFallback(dialog) {
    if (!dialog || "closedBy" in HTMLDialogElement.prototype) return;
    function outside(e) {
      var r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    }
    var pressedOutside = false;
    dialog.addEventListener("pointerdown", function (e) { pressedOutside = outside(e); });
    dialog.addEventListener("pointerup", function (e) {
      if (pressedOutside && outside(e)) dialog.close();
    });
  }

  function setupThemeToggle() {
    var btn = document.getElementById("sapsf-theme-toggle");
    if (btn) {
      btn.addEventListener("click", function () {
        var target = renderedScheme() === "dark" ? "light" : "dark";
        var osDark = osPrefersDark();
        var matchesOs = (target === "dark" && osDark) || (target === "light" && !osDark);
        var nextStored = matchesOs ? "system" : target;
        applyScheme(nextStored);
        persistContext({ theme: nextStored }).then(function (data) {
          if (data && data.context) updateContextChips(data.context);
        });
      });
    }

    window.addEventListener("storage", function (e) {
      if (e.key === STORAGE_KEY) {
        var val = currentStoredScheme();
        var meta = getMeta();
        if (meta) meta.setAttribute("content", val || "light dark");
      }
    });
  }

  function setupCommandPalette() {
    var dialog = document.getElementById("sapsf-cmd-palette");
    var openBtn = document.getElementById("sapsf-cmd-open");
    var input = document.getElementById("sapsf-cmd-input");
    var list = document.getElementById("sapsf-cmd-list");
    var empty = document.getElementById("sapsf-cmd-empty");
    if (!dialog || !list) return;

    installLightDismissFallback(dialog);

    function visibleItems() {
      return Array.prototype.slice.call(list.querySelectorAll(".sapsf-cmd-item:not([hidden]) a"));
    }

    function selectIndex(idx) {
      var items = visibleItems();
      items.forEach(function (a, i) { a.classList.toggle("is-selected", i === idx); });
    }

    function filterItems() {
      var q = (input ? input.value : "").trim().toLowerCase();
      var shown = 0;
      list.querySelectorAll(".sapsf-cmd-item").forEach(function (li) {
        var hay = (li.getAttribute("data-search") || "").toLowerCase();
        var match = !q || hay.indexOf(q) !== -1;
        li.hidden = !match;
        if (match) shown += 1;
      });
      if (empty) empty.hidden = shown > 0;
      selectIndex(0);
    }

    function openPalette() {
      if (!dialog.open) {
        if (input) input.value = "";
        filterItems();
        dialog.showModal();
        if (input) input.focus();
      }
    }

    dialog.addEventListener("close", function () {
      dialog.returnValue = "";
    });

    if (openBtn) openBtn.addEventListener("click", openPalette);

    document.querySelectorAll("[data-sapsf-cmd-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { dialog.close(); });
    });

    if (input) {
      input.addEventListener("input", filterItems);
      input.addEventListener("keydown", function (e) {
        var items = visibleItems();
        if (!items.length) return;
        var current = items.findIndex(function (a) { return a.classList.contains("is-selected"); });
        if (e.key === "ArrowDown") {
          e.preventDefault();
          selectIndex((current + 1) % items.length);
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          selectIndex((current - 1 + items.length) % items.length);
        } else if (e.key === "Enter" && current >= 0) {
          e.preventDefault();
          items[current].click();
        }
      });
    }

    document.addEventListener("keydown", function (e) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (dialog.open) dialog.close();
        else openPalette();
      }
    });
  }

  function setupContextDialog() {
    var dialog = document.getElementById("sapsf-ctx-dialog");
    var openBtn = document.getElementById("sapsf-ctx-open");
    var form = document.getElementById("sapsf-ctx-form");
    var status = document.getElementById("sapsf-ctx-status");
    if (!dialog || !form) return;

    installLightDismissFallback(dialog);

    if (openBtn) {
      openBtn.addEventListener("click", function () {
        if (status) {
          status.hidden = true;
          status.textContent = "";
        }
        if (!dialog.open) dialog.showModal();
      });
    }

    dialog.addEventListener("close", function () {
      dialog.returnValue = "";
    });

    document.querySelectorAll("[data-sapsf-ctx-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { dialog.close(); });
    });

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var fd = new FormData(form);
      var themeVal = fd.get("sapsf_theme_choice") || "system";
      var fields = {
        client_name: fd.get("client_name") || "",
        engagement_name: fd.get("engagement_name") || "",
        active_tenant_alias: fd.get("active_tenant_alias") || "",
        theme: themeVal,
      };
      persistContext(fields).then(function (data) {
        if (data && data.context) {
          applyScheme(data.context.theme || "system");
          updateContextChips(data.context);
          dialog.close();
        } else if (status) {
          status.textContent = "Could not save Studio context. Please retry.";
          status.hidden = false;
        }
      });
    });
  }

  function setupStudioHub() {
    var grid = document.getElementById("sapsf-studio-grid");
    if (!grid) return;

    var activePhase = "All";
    var searchInput = document.getElementById("sapsf-studio-search");

    function filterCards() {
      var q = (searchInput ? searchInput.value : "").trim().toLowerCase();
      document.querySelectorAll(".sapsf-phase-section").forEach(function (sec) {
        var secPhase = sec.getAttribute("data-phase");
        var visibleInSec = 0;
        sec.querySelectorAll("[data-tool-card]").forEach(function (card) {
          var hay = (card.getAttribute("data-search") || "").toLowerCase();
          var phaseOk = activePhase === "All" || secPhase === activePhase;
          var searchOk = !q || hay.indexOf(q) !== -1;
          card.hidden = !(phaseOk && searchOk);
          if (!card.hidden) visibleInSec += 1;
        });
        sec.hidden = visibleInSec === 0;
      });
    }

    document.querySelectorAll("[data-phase-filter]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        activePhase = btn.getAttribute("data-phase-filter") || "All";
        document.querySelectorAll("[data-phase-filter]").forEach(function (b) {
          b.setAttribute("aria-pressed", b === btn ? "true" : "false");
        });
        filterCards();
      });
    });

    if (searchInput) searchInput.addEventListener("input", filterCards);

    function applyToolStatuses(tools) {
      tools.forEach(function (t) {
        var badge = document.querySelector('[data-tool-status="' + t.id + '"]');
        var stopBtn = document.querySelector('[data-tool-stop="' + t.id + '"]');
        if (badge) {
          badge.textContent = t.running ? "Running" : "Stopped";
          badge.className = "sapsf-badge " + (t.running ? "sapsf-badge-ok" : "");
        }
        if (stopBtn) stopBtn.hidden = !t.managed;
      });
    }

    function refreshStatuses() {
      fetch("/api/studio/tools", { cache: "no-store" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) { if (data && data.tools) applyToolStatuses(data.tools); })
        .catch(function () {});
    }

    document.querySelectorAll("[data-tool-stop]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var id = btn.getAttribute("data-tool-stop");
        var csrf = getCsrfToken();
        var body = new URLSearchParams();
        if (csrf) {
      body.set("csrf_token", csrf);
      body.set("csrf", csrf);
    }
        var headers = { "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" };
        if (csrf) headers["X-CSRF-Token"] = csrf;
        btn.disabled = true;
        fetch("/api/studio/tools/" + encodeURIComponent(id) + "/stop", {
          method: "POST",
          headers: headers,
          body: body.toString(),
          credentials: "same-origin",
        }).finally(function () {
          btn.disabled = false;
          refreshStatuses();
        });
      });
    });

    var refreshBtn = document.getElementById("sapsf-studio-refresh");
    if (refreshBtn) refreshBtn.addEventListener("click", refreshStatuses);
  }

  function init() {
    setupThemeToggle();
    setupCommandPalette();
    setupContextDialog();
    setupStudioHub();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
