"use strict";
/* The scorecard page. It shows what /api/scorecard returns, which is exactly what a real run wrote to docs/scorecard.json and docs/mutants.json, plus the list of
   what is outside the guarantee. It computes no result of its own; the only arithmetic is adding up the rows it shows. Text only, never markup. */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  function el(tag, props, kids) { var n = document.createElement(tag); Object.keys(props || {}).forEach(function (k) { if (k === "text") n.textContent = props[k]; else if (k === "class") n.className = props[k]; else n.setAttribute(k, props[k]); }); (kids || []).forEach(function (c) { n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); }); return n; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function kv(dl, rows) { clear(dl); rows.forEach(function (r) { if (r[1] === null || r[1] === undefined) return; dl.appendChild(el("dt", { text: r[0] })); dl.appendChild(el("dd", { text: String(r[1]) })); }); }
  function rows(card) {
    var out = [];
    Object.keys(card.checks).sort().forEach(function (kind) {
      var v = card.checks[kind], group = ("passed" in v) ? { any: v } : v;
      Object.keys(group).sort().forEach(function (mode) { var r = group[mode]; if (r && typeof r === "object" && "passed" in r) out.push([kind, mode, r.passed + r.failed + r.skipped, r.passed, r.failed, r.skipped]); });
    });
    return out;
  }
  async function main() {
    var res = await fetch("/api/scorecard", { credentials: "same-origin" });
    if (res.status === 401) { await fetch("/api/auth", { method: "POST", credentials: "same-origin" }); res = await fetch("/api/scorecard", { credentials: "same-origin" }); }
    var data = await res.json();
    if (!res.ok) { $("error").textContent = "No scorecard in this build: " + (data.message || res.status); $("error").hidden = false; return; }
    var card = data.scorecard, m = data.mutants, env = card.environment;
    kv($("run"), [["command", card.command], ["seed", card.seed], ["worlds per check and scope mode", card.trials_per_check], ["commit", card.commit.hash.slice(0, 12) + (card.commit.dirty ? " (UNCOMMITTED CHANGES in the source tree)" : " (clean tree)")],
                  ["run at", card.generated_at_utc], ["python / platform", env.python + " on " + env.platform + "/" + env.machine], ["scope modes", env.scope_modes.join(", ")], ["rename mode", env.rename_mode]]);
    var body = $("checks"); clear(body); var t = 0, p = 0, f = 0, s = 0;
    rows(card).forEach(function (r) { t += r[2]; p += r[3]; f += r[4]; s += r[5]; body.appendChild(el("tr", { "class": r[4] ? "bad" : "" }, r.map(function (x) { return el("td", { text: String(x) }); }))); });
    $("totals").textContent = "Total: " + t + " trials: " + p + " passed, " + f + " failed, " + s + " skipped. " + (card.ok ? "All checks passed." : card.failures_total + " failure(s)." ) + " A skipped trial had nothing the check could act on; it is not a pass.";
    $("crash-label").textContent = card.checks.crash && card.checks.crash.label ? "Crash results: " + card.checks.crash.label + "." : "";
    var fl = $("failures"); clear(fl); card.failures.forEach(function (x) { fl.appendChild(el("li", { text: x.key + ": " + x.message })); });
    var lim = $("limits"); clear(lim); card.limits.forEach(function (x) { lim.appendChild(el("li", { text: x })); });
    kv($("mut-run"), [["command", m.command], ["commit", m.commit.hash.slice(0, 12) + (m.commit.dirty ? " (UNCOMMITTED CHANGES)" : " (clean tree)")], ["run at", m.generated_at_utc]]);
    $("mut-total").textContent = "Killed " + m.killed + " of " + m.total + " planted bugs." + (m.other_planted ? " " + m.other_planted.total + " more planted bugs sit in other runners, each checked against its own tests." : "");
    var mb = $("mutants"); clear(mb); m.mutants.forEach(function (x) { mb.appendChild(el("tr", { "class": x.status === "killed" ? "" : "bad" }, [el("td", { text: x.id }), el("td", { text: x.name }), el("td", { text: x.status }), el("td", { text: x.fuzz_detects === true ? "yes" : x.fuzz_detects === false ? "no" : "not run" })])); });
    $("survivors").textContent = m.survivors.length ? "NOT KILLED: " + m.survivors.map(function (x) { return x.id + " (" + x.status + ")"; }).join(", ") + ". Each is a gap in the tests." : "No planted bug survived.";
    $("mut-note").textContent = m.note;
    var out = $("outside"); clear(out); data.outside_the_guarantee.forEach(function (x) { out.appendChild(el("li", { text: x })); });
    $("body").hidden = false; $("status").textContent = "Scorecard loaded.";
  }
  document.addEventListener("DOMContentLoaded", function () { main().catch(function () { $("error").textContent = "Could not load the scorecard."; $("error").hidden = false; }); });
})();
