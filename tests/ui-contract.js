/* Cross-check the manifest, controller protocol, translation catalogs and QML data sinks. */
const assert = require("node:assert/strict")
const {execFileSync} = require("node:child_process")
const fs = require("node:fs")
const path = require("node:path")
const vm = require("node:vm")
const root = path.resolve(__dirname, "..")
const read = (file) => fs.readFileSync(path.join(root, file), "utf8")
const manifest = JSON.parse(read("manifest.json"))
const panel = read(manifest.entryPoints.barWidget)
const card = read("BackupCard.qml")
const watcher = read("StatusFile.qml")
const model = vm.createContext({})
vm.runInContext(read("Model.js"), model, {timeout: 1000})
const unbox = (value) => JSON.parse(JSON.stringify(value))
const contract = JSON.parse(execFileSync("python3", ["-I", "-B", "-c", [
    "import sys,json",
    "sys.path.insert(0, 'engine')",
    "import controller as c",
    "print(json.dumps(dict(values=c.VALUES, defaults=c.DEFAULTS, phases=sorted(c.PHASES),",
    "                      issues=sorted(c.REASONS),waiting=sorted(c.WAIT))))",
].join("\n")], {cwd: root, encoding: "utf8"}))

assert.equal(manifest.id, "xudong.vault")
assert.equal(manifest.name, "Omarchy Vault")
assert.equal(manifest.barWidget.allowMultiple, false)
assert.match(manifest.version, /^\d+\.\d+\.\d+$/)
for (const field of ["moduleName", "ipcTarget"]) {
    assert.ok(panel.includes(field + ': "' + manifest.id + '"'))
}
assert.ok(panel.includes("StatusFile {"))
assert.ok(!/Process\s*\{/.test(watcher))
assert.ok(watcher.includes("running: root.text.length === 0 && root.retriesLeft > 0"))
assert.ok(panel.includes('pluginVersion: "' + manifest.version + '"'))
assert.ok(panel.includes('path: "/run/omarchy-vault/status.json"'))
assert.ok(panel.includes('["/usr/local/lib/omarchy-vault/ctl"].concat(parts)'))
assert.ok(!/sh\s+-c|\.run\(|eval\(|createQmlObject/.test(panel + card))
assert.equal((card.match(/:\s*Text\s*\{/g) || []).length, 1)
assert.match(card, /component Label:\s*Text\s*\{\s*textFormat:\s*Text.PlainText/)
assert.equal((panel.match(/tooltipText:/g) || []).length, 1)
assert.match(panel, /tooltipText:\s*Model.tooltip\(/)
assert.deepEqual(unbox(model.waiting).sort(), contract.waiting)
assert.deepEqual(unbox(model.phases).sort(), [...contract.phases, "stopping"].sort())
assert.deepEqual(unbox(model.issues).sort(), [...new Set([...contract.issues, "stats"])].sort())
for (const [name, values] of Object.entries(contract.values)) {
    if (typeof values[0] === "number") assert.deepEqual(unbox(model.options[name]), values)
    for (const value of values) {
        assert.deepEqual(unbox(model.args("set", name, value)), ["set", name, String(value)])
    }
}

const sample = {
    id: "9876abcd".repeat(8), start: 1735789500, end: 1735789600,
    files: 40, size: 400000, samples: 5, added: 1800
}
const normal = {
    last: sample, recent: [sample], count: 1, running: false,
    version: 1, settings: contract.defaults, source: "Laptop", destination: "Home NAS"
}
const parse = (overrides={}) => model.parse(JSON.stringify({...normal, ...overrides}))
const status = (overrides) => model.stateKey(parse(overrides))
assert.equal(status(), "verified")
assert.equal(status({last: {...sample,samples:0}}), "recorded")
assert.equal(status({settings: {...normal.settings, enabled:false}}), "disabled")
assert.equal(status({reason:"cancelled"}), "cancelled")
assert.equal(status({warning:"stats"}), "attention")
assert.equal(status({reason:"restore",warning:"reconnect"}), "failed")
assert.equal(status({settings:{...normal.settings,alert:25},stored:25*2**30}), "over")
assert.equal(status({settings:{...normal.settings,alert:25},stored:25*2**30-1}), "verified")
assert.equal(status({settings:{...normal.settings,alert:0},stored:2000*2**30}), "verified")
assert.equal(status({count:0}), "unavailable")
assert.equal(status({last:null,recent:[],count:0}), "empty")
assert.equal(parse({recent:[sample,sample]}).recent.length, 1)
assert.equal(parse({running:true,phase:"uploading",progress:{seconds:2000000}}).progress.seconds, 0)
for (const phase of model.phases) {
    const d = parse({phase,running:true})
    assert.equal(model.stateKey(d), phase)
    assert.ok(model.glyph(d))
}
for (const reason of model.waiting) {
    assert.equal(status({reason}), "waiting")
}
const codes = ["verified","recorded","empty","unavailable","attention","disabled","cancelled",
               "failed","over","waiting",...model.phases]
for (const lang of ["en","ja","zh-CN"]) {
    const catalog = JSON.parse(read("i18n/" + lang + ".json"))
    for (const name of codes) assert.ok(catalog["status."+name], lang+" "+name)
    for (const name of model.options.hours) assert.ok(catalog["period."+name])
    for (const [key, value] of Object.entries(catalog)) {
        for (const form of typeof value === "string" ? [value] : Object.values(value)) {
            assert.ok(form.length > 0 && !/[<>\u0000]/.test(form),key)
        }
    }
}

const bad = [null, {}, [], false, -1, 1e30, "__proto__", "\u202e<img src='file:///etc/example'>",
             "\0\n&<>\u2066", " \u061c\u200e\u200f ", 1.75, "a".repeat(512)]
let attempts = 0
for (const value of bad) {
    for (const field of ["id","files","start","end","size","added","samples"]) {
        const row = {...sample,[field]:value}
        for (const warning of bad) {
            const d = parse({last:row,reason:warning,via:warning,warning,source:value,destination:warning,
                running:true,phase:value,progress:{percent:value,seconds:value,total:value}})
            attempts++
            if (!d) continue
            assert.ok(codes.includes(model.stateKey(d)))
            assert.ok(d.progress.percent>=0 && d.progress.percent<=100)
            assert.ok(d.source.length<=24 && d.destination.length<=24)
            const tooltip = model.tooltip(d,value,warning,value)
            assert.ok(tooltip.length<=180 && !/[<>&\x00-\x1f\u061c\u200e\u200f\u202e\u2066]/.test(tooltip))
        }
    }
}
console.log("Manifest, control protocol, UI states, translation keys and "+attempts+" malformed input combinations passed.")
