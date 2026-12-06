// One shared shape check for every page that reads board.json (#3447 fix C).
// The accepted fields and value shapes live only in board_fields.json; this
// file loads that table and judges a response against it before a page draws.
(function (global) {
  "use strict";
  var TABLE_URL = "board_fields.json";
  var ENTRY_KEY = "_entry";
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
  // A nested object or list element is judged against the section its field
  // names, so every section of the table is traversed rather than a fixed set.
  function nestedErrors(value, spec, path) {
    if (isObject(value)) {
      if (!spec.section) return [path + ": nested object has no section in board_fields.json"];
      return sectionErrors(value, spec.section, path, false);
    }
    if (Array.isArray(value)) {
      var errors = [];
      value.forEach(function (element, index) {
        var where = path + "[" + index + "]";
        if (spec.section) errors = errors.concat(sectionErrors(element, spec.section, where, false));
        else errors.push(where + ": list element has no section in board_fields.json");
      });
      return errors;
    }
    return [];
  }
  function sectionErrors(value, sectionName, path, isLoading) {
    var sections = table.sections;
    if (!Object.prototype.hasOwnProperty.call(sections, sectionName)) {
      return [path + ": section " + sectionName + " is not in board_fields.json"];
    }
    var spec = sections[sectionName];
    var keys = Object.keys(spec);
    // A section whose only field is _entry describes a bare list element.
    if (keys.length === 1 && keys[0] === ENTRY_KEY) {
      var entryError = fieldError(value, spec[ENTRY_KEY]);
      if (entryError) return [path + ": " + entryError];
      if (isObject(value) || Array.isArray(value)) {
        return [path + ": nested value has no section in board_fields.json"];
      }
      return [];
    }
    if (!isObject(value)) return [path + ": expected object, got " + typeof value];
    var errors = [];
    Object.keys(value).forEach(function (key) {
      if (!Object.prototype.hasOwnProperty.call(spec, key)) {
        errors.push(path + "." + key + ": unexpected field not in board_fields.json");
      }
    });
    Object.keys(spec).forEach(function (key) {
      var field = spec[key];
      if (!Object.prototype.hasOwnProperty.call(value, key)) {
        var required = !field.optional || (!isLoading && field.required_when_loaded);
        if (required) errors.push(path + "." + key + ": missing required field");
        return;
      }
      var error = fieldError(value[key], field);
      if (error) {
        errors.push(path + "." + key + ": " + error);
        return;
      }
      errors = errors.concat(nestedErrors(value[key], field, path + "." + key));
    });
    return errors;
  }
  // The only place a response's shape is judged. Returns [] when accepted.
  function check(payload) {
    if (!table) throw new Error("board_fields.json is not loaded");
    if (!isObject(payload)) return ["payload: expected object"];
    return sectionErrors(payload, "top_level", "top_level", payload.loading === true);
  }
  // What one poll attempt means for the view: "unreachable" when the server
  // could not be reached or answered badly, "rejected" when check(payload)
  // rejects the shape, "loading" when loading is true, else "current".
  function outcome(payload, unreachable) {
    if (unreachable) return "unreachable";
    if (check(payload).length) return "rejected";
    if (payload.loading === true) return "loading";
    return "current";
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
    outcome: outcome,
    loaded: function () { return !!table; },
    unavailable: unavailable,
    shown: shown
  };
})(typeof window !== "undefined" ? window : this);
