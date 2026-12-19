// Runs before the page draws so a saved theme doesn't flash the default colors first.
// The real preference lives on the server (it follows you between devices); this is a cache.
// Two themes: bank (dark) and paper (light); "system" picks one from the device setting,
// and names from before the other themes were retired map onto the two (same as app.js).
(function () {
  try {
    var t = JSON.parse(localStorage.getItem("budget-theme") || "{}");
    var d = document.documentElement;
    var theme = { light: "paper", dark: "bank", noir: "bank" }[t.theme] || t.theme;
    if (theme === "system") theme = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "bank" : "paper";
    if (theme) d.setAttribute("data-theme", theme);
    if (t.accent) d.setAttribute("data-accent", t.accent);
    if (t.style === "stone") d.classList.add("stone");
  } catch (e) { /* private mode etc: defaults are fine */ }
})();
