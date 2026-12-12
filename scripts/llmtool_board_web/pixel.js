// Pixel art shared by the office (#3286) and the office-style board (#3867):
// one set of figures, robots and furniture, drawn on a canvas (the pages' CSP
// allows no inline style or script). Read-only drawing helpers, no state.
(function () {
  "use strict";
  var INK = "#3b2f3a";
  var ROUTES = [["claude", "Claude Dev", "#ff9a5a"], ["agy", "AGY", "#5aa9ff"],
    ["opencode", "OpenCode", "#5fcf9a"], ["gw-agent", "家用 LLM", "#a98bff"],
    ["codex", "Codex Dev", "#8b93a6"]];
  var OTHER = "#b9aec0";
  function el(tag, cls) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    return node;
  }
  function shade(hex, f) {
    var out = "#";
    for (var i = 1; i < 7; i += 2) {
      var v = parseInt(hex.substr(i, 2), 16);
      v = Math.max(0, Math.min(255, Math.round(f <= 1 ? v * f : v + (255 - v) * (f - 1))));
      out += (v < 16 ? "0" : "") + v.toString(16);
    }
    return out;
  }
  function sprite(rows, pal, px, cls) {
    var w = 0, y, x;
    for (y = 0; y < rows.length; y++) w = Math.max(w, rows[y].length);
    var c = el("canvas", "spr" + (cls ? " " + cls : ""));
    c.width = w; c.height = rows.length;
    c.style.width = w * px + "px"; c.style.height = rows.length * px + "px";
    c.setAttribute("aria-hidden", "true");
    var g = c.getContext("2d");
    for (y = 0; y < rows.length; y++) for (x = 0; x < rows[y].length; x++) {
      var ch = rows[y][x];
      if (ch === ".") continue;
      g.fillStyle = ch === "o" ? INK : pal[ch] || INK;
      g.fillRect(x, y, 1, 1);
    }
    return c;
  }
  function body(color) {
    return { b: color, h: shade(color, 1.55), s: shade(color, 0.82), e: INK, c: "#ff8fa3", w: "#ffffff", l: "#ffffff",
      k: "#ff6b81", d: "#8fd3ff" };
  }
  var ROBOT = ["..oooooooooo..", ".obbbbbbbbbbo.", ".obwwwwwwwwbo.", ".obwkwwwwkwbo.", ".obwwwwwwwwbo.", ".obbbbbbbbbbo.",
    ".obbllllllbbo.", ".obbbbbbbbbbo.", ".obssssssssbo.", ".obbbbbbbbbbo.", "..oooooooooo..", "...oo....oo..."];
  var ART = {
    desk: [["oooooooooooooooooo", "owwwwwwwwwwwwwwwwo", "oooooooooooooooooo", ".o..............o."], { w: "#f1c98f" }],
    bench: [["oooooooooooooo", "owwwwwwwwwwwwo", "oooooooooooooo", ".o..........o."], { w: "#e0b36a" }],
    monitor: [["oooooooo", "osssssso", "osssssso", "oooooooo", "...oo...", "..oooo.."], { s: "#7fb7ff" }],
    bed: [["o............o", "oooooooooooooo", "owwwwwPPPPPPPo", "oooooooooooooo", "o............o"], { w: "#ffffff", P: "#c9b8f2" }],
    sofa: [["..oooooooooo..", ".oSSSSSSSSSSo.", "ooSSSSSSSSSSoo", "osooooooooooso", "osssssssssssso", "oooooooooooooo", ".oo........oo."],
      { s: "#ffb3c7", S: "#ffd0dc" }],
    armchair: [["..oooooo..", ".oSSSSSSo.", "ooSSSSSSoo", "osooooooso", "osssssssso", "oooooooooo", ".oo....oo."],
      { s: "#ffb3c7", S: "#ffd0dc" }],
    truck: [["......oooooo..", "......owwwbbo.", "ooooooowwwbbbo", "occccccwwwwwwo", "occccccwwwwwwo", "oooooooooooooo", ".okko....okko.", "..oo......oo.."],
      { c: "#ffd76b", w: "#ffffff", b: "#8fd3ff", k: "#8b93a6" }],
    mailbox: [["oooooooo..", "owwwwwwo..", "orrrrrrooo", "orrrrrrokk", "orrrrrrooo", "oooooooo..", "...oo.....", "...oo.....", "..oooo...."],
      { w: "#ffffff", r: "#ff8fa3", k: "#ffd76b" }],
    table: [["..oooooooo..", ".owwwwwwwwo.", "owwwwwwwwwwo", ".owwwwwwwwo.", "..oooooooo..", ".....oo.....", "....oooo...."], { w: "#c9b8f2" }],
    shelf: [["oooooooooooo", "owwwwwwwwwwo", "orrbyygbbrro", "orrbyygbbrro", "owwwwwwwwwwo", "obbgrryyggbo", "obbgrryyggbo", "owwwwwwwwwwo", "oooooooooooo"],
      { w: "#c9955e", r: "#ff8fa3", b: "#7fb7ff", y: "#ffd76b", g: "#8ddba0" }],
    books: [["oooooooooooo", "orrbyygbbrro", "orrbyygbbrro", "owwwwwwwwwwo", "obbgrryyggbo", "obbgrryyggbo", "oooooooooooo"],
      { w: "#c9955e", r: "#ff8fa3", b: "#7fb7ff", y: "#ffd76b", g: "#8ddba0" }],
    sign: [["oooooooooo", "oyyyyyyyyo", "oyyyyyyyyo", "oooooooooo", "....oo....", "....oo....", "...oooo..."], { y: "#ffe08a" }],
    plant: [["..gg.g..", ".gGgggG.", "gggGgggg", ".gGgggG.", "..gggg..", "...tt...", ".oooooo.", ".oPPPPo.", "..oPPo..", "..oooo.."],
      { g: "#7ad68c", G: "#3f9d57", t: "#8a5a3b", P: "#f0c6d0" }],
    tall: [["...g....", "..gGg.g.", ".gGggGg.", "..gGgg..", ".ggGgGg.", "..gggg..", "...tt...", "...tt...", ".oooooo.", ".oPPPPo.", ".oPPPPo.", "..oooo.."],
      { g: "#7ad68c", G: "#3f9d57", t: "#8a5a3b", P: "#c9b8f2" }],
    cooler: [[".oooo.", "oBBBBo", "oBbBBo", "oBBBBo", "oooooo", "owwwwo", "owkwwo", "owwwwo", "owwwwo", "oooooo", "o....o"],
      { B: "#8fd3ff", b: "#e3f5ff", w: "#ffffff", k: "#ff6b81" }],
    coffee: [["oooooo", "owwwwo", "ookkoo", "o....o", "o.cc.o", "oooooo"], { w: "#c98f5a", k: "#3b2f3a", c: "#ffffff" }],
    cabinet: [["ooooooo", "ogggggo", "oggdggo", "ooooooo", "ogggggo", "oggdggo", "ooooooo", "ogggggo", "oggdggo", "ooooooo"],
      { g: "#b9c4d6", d: "#6b7890" }],
    lamp: [["..oooo..", ".oyyyyo.", "oyyyyyyo", "oooooooo", "...oo...", "...oo...", "...oo...", "..oooo.."], { y: "#ffe08a" }],
    rack: [["oooooooo", "osgsrsso", "oooooooo", "osgsssso", "oooooooo", "ossgsrso", "oooooooo", "osssgsso", "oooooooo", ".o....o."],
      { s: "#55606f", g: "#55d98a", r: "#ff6b81" }],
    boxes: [["..oooooo..", "..obbbbo..", "..obddbo..", "oooooooooo", "obbbbobbbo", "obddbobddo", "oooooooooo"], { b: "#e0b36a", d: "#c48d43" }],
    toolbox: [["..oooo..", ".o....o.", "oooooooo", "orrrrrro", "orrkkrro", "oooooooo"], { r: "#ff6b81", k: "#ffd76b" }],
    medbox: [["oooooooo", "owwwwwwo", "owwrrwwo", "owrrrrwo", "owwrrwwo", "owwwwwwo", "oooooooo"], { w: "#ffffff", r: "#ff6b81" }],
    stamp: [["..oo..", ".oooo.", "..oo..", "oooooo", "orrrro", "oooooo"], { r: "#8a55e0" }],
    bench2: [["oooooooooooooo", "owwwwwwwwwwwwo", "oooooooooooooo", ".o..........o."], { w: "#9aa3b5" }]
  };
  var BODY16 = ["....oooooooo....", "..oobbbbbbbboo..", ".obhhhbbbbbbbbo.", ".obhhbbbbbbbbbo.", "obhbbbbbbbbbbbbo", "obbbbbbbbbbbbbbo",
    "obbbbbbbbbbbbbbo", "obbbbbbbbbbbbbbo", "obbbbbbbbbbbbbso", "obbbbbbbbbbbbsso", ".obbbbbbbbbbsso.", "..oosssssssoo...", "....ooooooo....."];
  var FACES = {
    normal: { 5: "....we....we....", 6: "....ee....ee....", 7: "....ee....ee....", 8: "..cc........cc.." },
    happy: { 5: "....ee....ee....", 6: "...e..e..e..e...", 8: ".ccc........ccc.", 9: "..c..........c.." },
    focus: { 3: "...e........e...", 4: "....ee....ee....", 6: "....we....we....", 7: "....ee....ee....", 8: "..cc........cc.." },
    worry: { 2: ".............d..", 3: ".....e....e.dd..", 4: "...ee......ee...", 6: "....we....we....", 7: "....ee....ee....", 8: "..cc........cc.." },
    sleep: { 6: "...e..e..e..e...", 7: "....ee....ee....", 8: "..cc........cc.." },
    wow: { 4: "....ee....ee....", 5: "...ewwe..ewwe...", 6: "...ewee..ewee...", 7: "...eeee..eeee...", 8: "....ee....ee....", 9: "..cc........cc.." }
  };
  var BLINK16 = { 5: "....bb....bb....", 6: "....bb....bb....", 7: "....ee....ee...." };
  function faceRows(spec) { var out = []; for (var i = 0; i < 13; i++) out.push(spec[i] || "................"); return out; }

  window.Pixel = { INK: INK, ROUTES: ROUTES, OTHER: OTHER, shade: shade, sprite: sprite, body: body,
    ROBOT: ROBOT, ART: ART, BODY16: BODY16, FACES: FACES, BLINK16: BLINK16, faceRows: faceRows };
})();
