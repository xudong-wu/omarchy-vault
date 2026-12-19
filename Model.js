// Public status schema v1. Keep identifiers, numeric values and labels bounded.
var options = {
    hours: [1, 3, 6, 12, 24, 168],
    alert: [0, 25, 50, 100, 250, 500, 1000],
    limit: [0, 1024, 2048, 5120, 10240]
};
var phases = ["preparing", "connecting", "capturing", "scanning", "uploading", "verifying", "checking", "measuring", "reconnecting",
              "cleaning", "stopping"];
var waiting = ["offline", "metered", "mobile", "power", "battery", "maintenance", "switching", "nas"];
var issues = waiting.concat(["cancelled", "paused", "interrupted", "layout", "credentials", "space", "transfer", "config", "integrity", "restore",
                             "disconnect", "busy", "timeout", "cleanup", "incomplete", "unknown", "stats", "reconnect"]);
function num(n, max) {
    return typeof n === "number" && isFinite(n) && n >= 0 && n <= (max || 9007199254740991) ? Math.floor(n) : 0;
}
function stamp(n) {
    return typeof n === "number" && n >= 1577836800 ? num(n, 4102444800) : 0;
}
function allowed(v, list, fallback) {
    return list.indexOf(v) >= 0 ? v : fallback;
}
function safe(text) {
    if (typeof text !== "string")
        return "";
    return text.slice(0, 180).replace(/[<>&\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]/g, " ");
}
function item(x) {
    if (!x || typeof x.id !== "string" || !/^[a-f0-9]{64}$/.test(x.id) || !stamp(x.start) || !stamp(x.end) || x.end
            < x.start || !num(x.files) || !num(x.size))
        return null;
    return {
        id: x.id.slice(0, 8),
        start: stamp(x.start),
        end: stamp(x.end),
        files: num(x.files),
        size: num(x.size),
        added: num(x.added),
        changed: num(x.changed),
        fresh: num(x.new),
        samples: num(x.samples),
        unchanged: num(x.unchanged)
    };
}
function parse(raw) {
    if (typeof raw !== "string" || raw.length > 32000)
        return null;
    try {
        var src = JSON.parse(raw);
        if (!src || src.version !== 1 || !src.settings || !Array.isArray(src.recent) || src.recent.length > 10)
            return null;
        var s = src.settings;
        if (typeof s.enabled !== "boolean" || typeof s.cellular !== "boolean" || typeof s.acOnly !== "boolean"
                || typeof src.running !== "boolean" || options.hours.indexOf(s.hours) < 0 || options.limit.indexOf(s.limit)
                < 0 || options.alert.indexOf(s.alert) < 0)
            return null;
        var last = item(src.last);
        if (!last && (src.last !== null || src.count !== 0 || src.recent.length !== 0))
            return null;
        if (last && src.count !== undefined && !num(src.count, 10000000))
            return null;
        var list = [];
        for (var i = 0; i < src.recent.length; i++) {
            var row = item(src.recent[i]);
            if (row && !list.some(function (previous) {
                return previous.id === row.id;
            }))
                list.push(row);
        }
        var p = src.progress || {};
        var reason = src.reason ? allowed(src.reason, issues, "unknown") : "";
        var warning = src.warning ? allowed(src.warning, issues, "unknown") : "";
        var phase = src.running ? allowed(src.phase, phases, "preparing") : "";
        var measured = stamp(src.measured);
        var stored = num(src.stored);
        var alert = s.alert > 0 && stored >= s.alert * 1073741824;
        var wait = waiting.indexOf(reason) >= 0;
        var fail = !src.running && !!reason && !wait && reason !== "paused" && reason !== "cancelled";
        return {
            settings: {
                hours: s.hours,
                enabled: s.enabled,
                cellular: s.cellular,
                acOnly: s.acOnly,
                limit: s.limit,
                alert: s.alert
            },
            running: src.running,
            phase: phase,
            via: allowed(src.via, ["lan", "wifi", "mobile", "mixed"], ""),
            mobilePaused: src.mobilePaused === true,
            reason: reason,
            waiting: wait,
            failed: fail,
            warning: warning,
            next: stamp(src.next),
            retry: stamp(src.retry),
            attempt: stamp(src.attempt),
            updated: stamp(src.updated),
            source: safe(src.source).trim().slice(0, 24),
            destination: safe(src.destination).trim().slice(0, 24),
            last: last || {},
            hasBackup: !!last,
            recent: list,
            count: num(src.count, 10000000),
            stored: stored,
            measured: measured,
            checked: stamp(src.checked),
            over: alert,
            progress: {
                percent: num(p.percent, 100),
                done: num(p.done),
                total: num(p.total),
                files: num(p.files),
                fileTotal: num(p.fileTotal),
                seconds: num(p.seconds, 86400),
                added: num(p.added)
            }
        };
    } catch (e) {
        return null;
    }
}
function args(op, key, value) {
    if (op === "start" || op === "cancel" || op === "status")
        return [op];
    if (op !== "set" || typeof key !== "string")
        return [];
    if (["enabled", "cellular", "acOnly"].indexOf(key) >= 0 && typeof value === "boolean")
        return ["set", key, String(value)];
    if (["hours", "alert", "limit"].indexOf(key) >= 0 && options[key].indexOf(value) >= 0)
        return ["set", key, String(value)];
    return [];
}
function stateKey(d) {
    if (!d)
        return "unavailable";
    if (d.running)
        return d.phase;
    if (d.failed)
        return "failed";
    if (d.warning)
        return "attention";
    if (!d.settings.enabled)
        return "disabled";
    if (d.waiting)
        return "waiting";
    if (d.reason === "cancelled")
        return "cancelled";
    if (d.over)
        return "over";
    if (!d.hasBackup)
        return "empty";
    return d.last.samples ? "verified" : "recorded";
}
function glyph(d) {
    if (!d || d.failed || d.warning || d.over)
        return "󱘺";
    if (d.running)
        return "󰳿";
    if (!d.settings.enabled)
        return "󰏥";
    if (!d.hasBackup || !d.last.samples || d.waiting || d.reason === "cancelled")
        return "󱘿";
    return "󰪩";
}
function tooltip(d, title, detail, extra) {
    var percent = d && d.running && d.phase === "uploading" ? " " + d.progress.percent + "%" : "";
    return safe(safe(title) + " · " + safe(detail) + percent + (extra ? " · " + safe(extra) : ""));
}
