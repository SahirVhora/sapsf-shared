(function () {
  var meta = document.querySelector('meta[name="color-scheme"]');
  if (!meta) return;
  var serverTheme = document.documentElement.getAttribute("data-sapsf-theme") || "system";
  var stored = null;
  try {
    stored = window.localStorage.getItem("sapsf-color-scheme");
  } catch (err) {
    stored = null;
  }
  var chosen = serverTheme;
  if (stored === "light" || stored === "dark") {
    chosen = stored;
  }
  if (chosen === "light" || chosen === "dark") {
    meta.setAttribute("content", chosen);
  } else {
    meta.setAttribute("content", "light dark");
  }
})();
