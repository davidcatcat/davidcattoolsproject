// One shared shape check for every page that reads board.json (#3447 fix C).
// The accepted fields and value shapes live only in board_fields.json; this
// file loads that table and judges a response against it before a page draws.
(function (global) {
  "use strict";
  var TABLE_URL = "board_fields.json";
  var table = null;
  var loading = null;

  function isObject(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }
  function matchesShape(value, shape) {
    if (shape === "string") return typeof value === "string";
    if (shape === "integer") return typeof value === "number" && isFinite(value) && Math.floor(value) === value;
    if (shape === "number") return typeof value === "number" && isFinite(value);
    if (shape === "boolean") return typeof value === "boolean";
    if (shape === "array") return Array.isArray(value);
    if (shape === "object") return isObject(value);
    return false;
  }
  function fieldError(value, spec) {
    if (value === null) return spec.nullable ? null : "null is not accepted";
    if (value === table.unknown_marker) {
      if (!spec.unknown) return table.unknown_marker + " is not accepted";
      if ((spec.shapes || []).indexOf("string") < 0) return table.unknown_marker + " requires string shape";
      return null;
    }
    var shapes = spec.shapes || [];
    for (var i = 0; i < shapes.length; i++) if (matchesShape(value, shapes[i])) return null;
    return "got " + typeof value + ", expected " + shapes.join("|");
  }
  function sectionErrors(obj, spec, path, isLoading) {
    var errors = [];
    if (!isObject(obj)) return [path + ": expected object, got " + typeof obj];
    Object.keys(obj).forEach(function (key) {
      if (!Object.prototype.hasOwnProperty.call(spec, key)) {
        errors.push(path + "." + key + ": unexpected field not in board_fields.json");
      }
    });
    Object.keys(spec).forEach(function (key) {
      var field = spec[key];
      if (!Object.prototype.hasOwnProperty.call(obj, key)) {
        var required = !field.optional || (!isLoading && field.required_when_loaded);
        if (required) errors.push(path + "." + key + ": missing required field");
        return;
      }
      var err = fieldError(obj[key], field);
      if (err) errors.push(path + "." + key + ": " + err);
    });
    return errors;
  }
  // The only place a response's shape is judged. Returns [] when accepted.
  function check(payload) {
    if (!table) throw new Error("board_fields.json is not loaded");
    if (!isObject(payload)) return ["payload: expected object"];
    var sections = table.sections;
    var isLoading = payload.loading === true;
    var errors = sectionErrors(payload, sections.top_level, "top_level", isLoading);
    var cards = Array.isArray(payload.cards) ? payload.cards : [];
    cards.forEach(function (card, index) {
      errors = errors.concat(sectionErrors(card, sections.card, "cards[" + index + "]"));
      if (!isObject(card)) return;
      var events = Array.isArray(card.events) ? card.events : [];
      events.forEach(function (event, eventIndex) {
        errors = errors.concat(sectionErrors(
          event, sections.event, "cards[" + index + "].events[" + eventIndex + "]"));
      });
      if (isObject(card.ci)) {
        errors = errors.concat(sectionErrors(card.ci, sections.ci, "cards[" + index + "].ci"));
      }
    });
    if (isObject(payload.stats)) {
      var days = Array.isArray(payload.stats.days) ? payload.stats.days : [];
      days.forEach(function (row, index) {
        errors = errors.concat(sectionErrors(row, sections.stats_row, "stats.days[" + index + "]"));
      });
    }
    var asks = Array.isArray(payload.asks) ? payload.asks : [];
    asks.forEach(function (ask, index) {
      errors = errors.concat(sectionErrors(ask, sections.ask, "asks[" + index + "]"));
    });
    return errors;
  }
  function load() {
    if (table) return Promise.resolve(table);
    if (!loading) {
      loading = fetch(TABLE_URL, { cache: "no-store" }).then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      }).then(function (value) {
        table = value;
        return value;
      });
    }
    return loading;
  }
  // A value the server reports as unavailable (null/absent) is shown as the
  // table's unknown marker, never as a number or as an empty success.
  function unavailable(value) {
    return value === null || value === undefined;
  }
  function shown(value) {
    return unavailable(value) ? (table ? table.unknown_marker : "UNKNOWN") : value;
  }
  global.BoardCheck = {
    load: load,
    check: check,
    loaded: function () { return !!table; },
    unavailable: unavailable,
    shown: shown
  };
})(typeof window !== "undefined" ? window : this);
