// Owner 2026-12-04: the terminal has its own browser tab, apart from the other
// pages. A click on a 終端機 link opens that tab, or goes back to it when it is
// already open; it never loads the terminal again, because a reload would end
// the terminals in it. The page this script runs on stays where it is.
(function () {
  "use strict";
  var NAME = "llmtool-terminal";
  document.addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest('a[href="terminal"]') : null;
    if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    var tab = window.open("", NAME);
    if (!tab) return;                      // the browser refused a new tab: stay here
    var fresh = false;
    // A tab just made is still blank. One that already shows the terminal is
    // on another origin (its own port), so reading its address is refused.
    try { fresh = tab.location.href === "about:blank"; } catch (err) { fresh = false; }
    if (fresh) tab.location.replace(a.href);
    tab.focus();
  });
})();
