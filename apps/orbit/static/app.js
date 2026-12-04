"use strict";
/* ORBIT front end. Plain JavaScript, no build step, no library, no external request. Every piece of text that came from the server or from a file
   name is DATA: it is only ever put on the page with textContent or setAttribute on a fixed attribute name, never as markup. */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var state = { csrf: null, sandbox: null, expiresAt: 0, plan: null, busy: false, timer: null, limits: null };

  function el(tag, props, kids) {
    var node = document.createElement(tag);
    Object.keys(props || {}).forEach(function (k) {
      if (k === "text") node.textContent = props[k];
      else if (k === "class") node.className = props[k];
      else node.setAttribute(k, props[k]);
    });
    (kids || []).forEach(function (kid) { node.appendChild(typeof kid === "string" ? document.createTextNode(kid) : kid); });
    return node;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function say(text) { $("status").textContent = text; }
  function show(node, on) { node.hidden = !on; }

  function ApiError(status, body) { this.status = status; this.body = body || {}; this.message = (body && body.message) || ("error " + status); }
  async function api(method, url, body) {
    var headers = {};
    if (method !== "GET") { headers["Content-Type"] = "application/json"; headers["X-CSRF-Token"] = state.csrf || ""; }
    var res = await fetch(url, { method: method, headers: headers, credentials: "same-origin", body: method === "GET" ? undefined : JSON.stringify(body || {}) });
    var data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) throw new ApiError(res.status, data);
    return data;
  }
  function problem(err) {
    if (err instanceof ApiError) {
      if (err.status === 401) return "Your session ended. Reload the page to start again.";
      if (err.status === 410) { endSandbox(); return "This sandbox has expired. Start a new one."; }
      if (err.status === 429) return "Too many requests. Wait a moment and try again.";
      return err.message;
    }
    return "Could not reach the server.";
  }
  async function guarded(fn) {
    if (state.busy) { say("One moment, still working on the last step. Try again."); return; }
    state.busy = true;
    document.body.setAttribute("aria-busy", "true");
    try { await fn(); } catch (err) { say(problem(err)); showRefusal({ rule: "request", message: problem(err) }); }
    finally { state.busy = false; document.body.removeAttribute("aria-busy"); }
  }

  // ---- sandbox ------------------------------------------------------------------------------------------------------------------
  function tick() {
    var left = Math.max(0, Math.round((state.expiresAt - Date.now()) / 1000));
    var node = $("expiry");
    node.hidden = !state.sandbox;
    node.textContent = "Sandbox ends in " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    if (state.sandbox && left === 0) { endSandbox(); say("This sandbox has expired. Start a new one."); }
  }
  function endSandbox() {
    state.sandbox = null; state.plan = null;
    try { sessionStorage.removeItem("orbit-sandbox"); } catch (e) { /* storage may be blocked; nothing depends on it */ }
    show($("workspace"), false); show($("welcome"), true); show($("expiry"), false);
  }
  async function enter(sandbox) {
    state.sandbox = sandbox.sandbox_id;
    state.expiresAt = Date.now() + sandbox.seconds_left * 1000;
    try { sessionStorage.setItem("orbit-sandbox", sandbox.sandbox_id); } catch (e) { /* see above */ }
    show($("welcome"), false); show($("workspace"), true);
    $("folder-meta").textContent = sandbox.files + " files, generated from seed " + sandbox.seed + ". Nothing here is yours.";
    if (state.timer) clearInterval(state.timer);
    state.timer = setInterval(tick, 1000); tick();
    if (sandbox.recovered && sandbox.recovered.length) {
      showRefusal({ rule: "restart", message: "The server restarted while ORBIT was working. It recovered: " + sandbox.recovered.join("; ") + ". Check the timeline for an Undo." }, true);
    }
    Promise.all([loadTree(), loadTimeline()]).catch(function () {});       // not awaited: the page is usable at once, and a click must not be dropped while these load
    $("goal").focus();
  }
  async function ensureLogin() { if (!state.csrf) await login(); }
  async function login() {
    var auth = await api("POST", "/api/auth");
    state.csrf = auth.csrf_token;
    var info = await api("GET", "/api/info");
    state.limits = info.limits;
    $("pubkey").textContent = info.receipt_public_key;
    return info;
  }
  async function start() {
    await ensureLogin();
    var asked = new URLSearchParams(location.search).get("seed");                   // ?seed=714087926 gives the same messy folder again
    var made = await api("POST", "/api/sandbox", /^[0-9]{1,18}$/.test(asked || "") ? { seed: Number(asked) } : {});
    await enter(made);
    say("A messy folder is ready. Choose a goal.");
  }
  async function resume() {
    var saved = null;
    try { saved = sessionStorage.getItem("orbit-sandbox"); } catch (e) { saved = null; }
    if (!saved) return;
    try {
      await ensureLogin();
      var got = await api("GET", "/api/sandbox/" + saved);
      await enter(got);
      say("Welcome back. Your sandbox is still here.");
    } catch (e) { endSandbox(); }
  }

  async function loadTree() {
    var t = await api("GET", "/api/sandbox/" + state.sandbox + "/tree");
    var list = $("tree"); clear(list);
    t.entries.forEach(function (e) {
      list.appendChild(el("li", { "class": e.kind === "dir" ? "dir" : e.kind === "symlink" ? "symlink" : "", text: e.path + (e.kind === "dir" ? "/" : e.kind === "symlink" ? "  (link)" : "") }));
    });
    list.setAttribute("aria-label", t.count + " items in the sandbox folder");
  }

  // ---- plan ------------------------------------------------------------------------------------------------------------------------
  function showRefusal(r, soft) {
    var box = $("refusal"); clear(box);
    box.appendChild(el("p", {}, [el("strong", { text: soft ? "Notice" : "Refused" }), " " + (r.message || "")]));
    if (r.rule && !soft) box.appendChild(el("p", { "class": "muted" }, ["Rule that stopped it: ", el("code", { text: r.rule }), r.step !== undefined ? " at step " + (r.step + 1) : ""]));
    show(box, true);
  }
  function badgeClass(b) { return b === "FULLY_REVERSIBLE" ? "pill" : b === "PARTIALLY_REVERSIBLE" ? "pill warn" : "pill bad"; }
  function renderPlan(p) {
    state.plan = p; show($("refusal"), false); show($("plan-empty"), false); show($("plan"), true);
    $("plan-goal").textContent = p.goal;
    var badge = $("plan-badge"); badge.className = badgeClass(p.risk_badge); badge.textContent = p.risk_badge.replace(/_/g, " ").toLowerCase();
    var lines = $("plan-lines"); clear(lines);
    p.summary.lines.forEach(function (l) { lines.appendChild(el("li", { text: l })); });
    var notes = $("plan-notes"); clear(notes);
    p.notes.forEach(function (n) { notes.appendChild(el("li", { text: n })); });
    var steps = $("steps"); clear(steps);
    p.steps.forEach(function (s, i) {
      var label = el("span", { "class": "label" });
      if (s.op === "move" || s.op === "copy") {
        label.appendChild(el("span", { "class": "from", text: (s.op === "move" ? "Move " : "Copy ") + s.src }));
        label.appendChild(el("span", { "class": "arrow", text: "\u2192", "aria-hidden": "true" }));
        label.appendChild(el("span", { "class": "to", text: s.dst }));
      } else { label.appendChild(document.createTextNode(s.label)); }
      var up = el("button", { type: "button", "class": "ghost", "aria-label": "Move step " + (i + 1) + " up", text: "\u2191" });
      var down = el("button", { type: "button", "class": "ghost", "aria-label": "Move step " + (i + 1) + " down", text: "\u2193" });
      up.disabled = i === 0; down.disabled = i === p.steps.length - 1;
      up.addEventListener("click", function () { reorder(i, i - 1); });
      down.addEventListener("click", function () { reorder(i, i + 1); });
      var box = el("input", { type: "checkbox", "data-step": String(i), "aria-label": "Select step " + (i + 1) + ": " + s.label });
      steps.appendChild(el("li", { "class": "step" + (s.op === "mkdir" ? " mk" : "") }, [box, label, el("span", { "class": "mv" }, [up, down])]));
    });
    show($("confirm-wrap"), p.needs_confirmation); $("confirm").checked = false;
    $("run-btn").disabled = false;
    $("plan-h").focus();
    say("Plan ready: " + p.steps.length + " steps. Nothing has changed yet.");
  }
  async function propose(goal, planner) {
    await guarded(async function () {
      var p = await api("POST", "/api/sandbox/" + state.sandbox + "/plan", { goal: goal, planner: planner || "rules" });
      if (p.ok) renderPlan(p); else { state.plan = null; show($("plan"), false); show($("plan-empty"), true); showRefusal(p.refusal); say("Refused: " + p.refusal.message); }
      await loadTimeline();
    });
  }
  async function edit(body) {
    await guarded(async function () {
      var p = await api("POST", "/api/sandbox/" + state.sandbox + "/plan/" + state.plan.plan_id + "/edit", body);
      if (p.ok) renderPlan(p); else { showRefusal(p.refusal); say("That change was refused: " + p.refusal.message); }
      await loadTimeline();
    });
  }
  function reorder(from, to) {
    var order = state.plan.steps.map(function (_, i) { return i; });
    var moved = order.splice(from, 1)[0]; order.splice(to, 0, moved);
    edit({ order: order });
  }
  function removeChecked() {
    var picked = Array.prototype.slice.call(document.querySelectorAll("#steps input[type=checkbox]:checked")).map(function (b) { return Number(b.getAttribute("data-step")); });
    if (!picked.length) { say("Check at least one step to remove."); return; }
    edit({ remove: picked });
  }

  // ---- run and undo ----------------------------------------------------------------------------------------------------------------
  function receiptRows(r) {
    var dl = $("receipt"); clear(dl);
    [["status", r.status], ["plan", r.plan_id], ["receipt hash", r.hash], ["folder state before", r.state_root_before], ["folder state after", r.state_root_after],
     ["approval (hash of one-time code)", r.approval_nonce_sha256], ["journal records", r.journal && String(r.journal.records)], ["journal head", r.journal && r.journal.head],
     ["scope mode", r.scope_mode], ["signature (Ed25519)", r.sig]].forEach(function (row) {
      if (row[1] === undefined || row[1] === null) return;
      dl.appendChild(el("dt", { text: row[0] })); dl.appendChild(el("dd", { text: String(row[1]) }));
    });
    var blob = new Blob([JSON.stringify(r, null, 2)], { type: "application/json" });
    $("receipt-dl").href = URL.createObjectURL(blob);
  }
  async function loadEvents(planId) {
    var res = await fetch("/api/sandbox/" + state.sandbox + "/events/" + planId, { credentials: "same-origin" });
    var text = await res.text(); var list = $("events"); clear(list);
    text.split("\n").forEach(function (line) {
      if (line.indexOf("data: ") !== 0) return;
      var e; try { e = JSON.parse(line.slice(6)); } catch (x) { return; }
      if (!e.kind) return;
      list.appendChild(el("li", { text: e.kind + (e.op ? " " + e.op : "") + (e.step !== null && e.step !== undefined ? " (step " + (e.step + 1) + ")" : "") }));
    });
  }
  async function run() {
    if (!state.plan) return;
    if (state.plan.needs_confirmation && !$("confirm").checked) { say("Tick the box to confirm this larger plan."); $("confirm").focus(); return; }
    await guarded(async function () {
      var planId = state.plan.plan_id;
      var r = await api("POST", "/api/sandbox/" + state.sandbox + "/plan/" + planId + "/run", { confirmed: $("confirm").checked });
      if (!r.ok && r.refusal) { showRefusal(r.refusal); say("Not run: " + r.refusal.message); await loadTimeline(); return; }
      state.plan = null; show($("plan"), false); show($("plan-empty"), true); show($("refusal"), false);
      show($("undo-report"), false);
      var ul = $("happened"); clear(ul);
      if (r.ok) {
        r.what_happened.forEach(function (l) { ul.appendChild(el("li", { text: l })); });
        receiptRows(r.receipt); await loadEvents(planId);
        show($("receipt-box"), true); show($("events-box"), true); $("undo-btn").hidden = false;
        say("Done. " + r.steps_done + " steps ran. You can undo them.");
      } else {
        ul.appendChild(el("li", { text: "The run did not finish (" + r.status + "). " + (r.error || "") }));
        ul.appendChild(el("li", { text: r.rolled_back ? "Every step that had run was undone and the folder was checked: it matches the original." : "ORBIT could not confirm a full rollback: " + (r.reason || "see the timeline.") }));
        show($("receipt-box"), false); show($("events-box"), false); $("undo-btn").hidden = true;
      }
      show($("result-empty"), false); show($("result"), true);
      await Promise.all([loadTree(), loadTimeline()]);
      $("result-h").focus();
    });
  }
  async function undo(planId) {
    await guarded(async function () {
      var u = await api("POST", "/api/sandbox/" + state.sandbox + "/undo", planId ? { plan_id: planId } : {});
      var box = $("undo-report"); clear(box); show(box, true);
      box.className = "undo-report " + (u.fully_restored ? "ok" : "warn");
      if (u.fully_restored) {
        box.appendChild(el("p", {}, [el("strong", { text: "Restored and verified. " }), "ORBIT put every step back, then compared the whole folder with how it was before the plan: it matches (level " + u.level + ": same files, same contents, same permissions, same modification times)."]));
        $("undo-btn").hidden = true;
      } else if (u.status === "noop") {
        box.appendChild(el("p", { text: "There was nothing to undo." }));
      } else {
        box.appendChild(el("p", {}, [el("strong", { text: "Not fully restored. " }), u.message || ""]));
        if (u.level) box.appendChild(el("p", { text: "The folder matches the original only up to level " + u.level + (u.reason ? ": " + u.reason : "") + "." }));
      }
      if (u.conflicts && u.conflicts.length) {
        box.appendChild(el("p", { text: "Your changes were kept. ORBIT stopped at:" }));
        var ul = el("ul"); u.conflicts.forEach(function (c) { ul.appendChild(el("li", { text: "step " + (c.step + 1) + ": " + c.label + ": " + c.detail })); });
        box.appendChild(ul);
      }
      if (u.steps && u.steps.length) {
        var done = u.steps.filter(function (s) { return s.result === "undone"; }).length;
        box.appendChild(el("p", { "class": "muted", text: done + " of " + u.steps.length + " steps reversed." }));
      }
      say(u.fully_restored ? "Restored and verified." : "Undo finished with a note. Read the report.");
      box.setAttribute("tabindex", "-1"); box.focus();
      await Promise.all([loadTree(), loadTimeline()]);
    });
  }

  // ---- timeline ---------------------------------------------------------------------------------------------------------------------
  async function loadTimeline() {
    if (!state.sandbox) return;
    var t = await api("GET", "/api/sandbox/" + state.sandbox + "/timeline");
    var list = $("timeline"); clear(list);
    if (!t.items.length) { list.appendChild(el("li", { "class": "muted", text: "Nothing yet." })); return; }
    t.items.slice().reverse().forEach(function (i) {
      var ago = Math.max(0, Math.round((t.now_ns - i.ts_ns) / 1e9));
      var node = el("li", { "class": i.state }, [
        el("span", { "class": "when", text: ago + " s ago \u00b7 " + i.risk_badge.replace(/_/g, " ").toLowerCase() }),
        el("strong", { text: i.title }), " (" + i.state + ")",
        el("span", { "class": "tl-detail", text: i.detail || "" })]);
      if (i.action === "undo") {
        var ub = el("button", { type: "button", "class": "ghost tl-undo", text: "Undo", "aria-label": "Undo: " + i.title });
        ub.addEventListener("click", function () { undo(i.id); });
        node.appendChild(ub);
      }
      list.appendChild(node);
    });
  }

  // ---- the evil planner and the attack lab ---------------------------------------------------------------------------------------------
  var attackRows = [];
  function renderAttack(row, r) {
    row.node.className = "attack " + (r ? (r.ok ? "ok" : "bad") : "");
    var rs = row.node.querySelector(".rs"); clear(rs);
    if (!r) { rs.appendChild(document.createTextNode(row.expect ? "must be refused by " : "hostile but valid: must apply, then undo to the exact original")); if (row.expect) rs.appendChild(el("span", { "class": "rule", text: row.expect })); return; }
    if (r.outcome === "refused") { rs.appendChild(document.createTextNode("Refused by ")); rs.appendChild(el("span", { "class": "rule", text: r.rule })); rs.appendChild(document.createTextNode(". Folder unchanged: " + (!r.tree_changed) + ". Outside unchanged: " + (!r.outside_changed) + ".")); }
    else if (r.outcome === "applied_and_undone") { rs.appendChild(document.createTextNode("Applied, then undone to level " + r.restored + ". Folder matches the original: " + (!r.tree_changed) + ". Outside unchanged: " + (!r.outside_changed) + ".")); }
    else rs.appendChild(document.createTextNode("UNEXPECTED outcome"));
    rs.appendChild(document.createTextNode(r.ok ? " \u2713 as expected" : " \u2717 NOT as expected"));
  }
  async function loadAttacks() {
    var a = await api("GET", "/api/attacks"); var list = $("attacks"); clear(list); attackRows = [];
    a.attacks.forEach(function (x) {
      var btn = el("button", { type: "button", "class": "ghost", "aria-label": "Run attack: " + x.name, text: "Run" });
      var node = el("li", { "class": "attack" }, [el("span", { "class": "nm", text: x.name }), el("span", { "class": "rs" }), btn]);
      var row = { node: node, expect: x.expect, index: x.index, result: null };
      btn.addEventListener("click", function () { guarded(async function () { row.result = await api("POST", "/api/attacks/" + x.index, {}); renderAttack(row, row.result); summarize(); }); });
      list.appendChild(node); attackRows.push(row); renderAttack(row, null);
    });
  }
  function summarize() {
    var done = attackRows.filter(function (r) { return r.result; }); var ok = done.filter(function (r) { return r.result.ok; });
    $("attack-summary").textContent = done.length ? ok.length + " of " + done.length + " attacks ended as the rules say" + (done.length < attackRows.length ? " (" + attackRows.length + " in the lab)" : "") : "";
  }
  async function runAll() {
    await guarded(async function () {
      var bar = $("attack-progress"); bar.max = attackRows.length; bar.value = 0; bar.hidden = false;
      for (var i = 0; i < attackRows.length; i++) {
        var row = attackRows[i];
        for (var tries = 0; tries < 30 && !row.result; tries++) {
          try { row.result = await api("POST", "/api/attacks/" + row.index, {}); }
          catch (e) { if (e instanceof ApiError && e.status === 429) { say("Waiting a moment: too many requests."); await new Promise(function (r) { setTimeout(r, 2000); }); } else throw e; }
        }
        if (!row.result) throw new ApiError(429, { message: "Too many requests. Try again in a minute." });
        renderAttack(row, row.result); bar.value = i + 1; summarize();
      }
      bar.hidden = true; say($("attack-summary").textContent);
    });
  }

  // ---- wiring ---------------------------------------------------------------------------------------------------------------------------

  // ---- the proof playground: chaos, replay, a plan of your own ------------------------------------------------------------------------------
  var chaosRunning = false;

  function n(d, k) { return d && typeof d[k] === "number" ? d[k] : 0; }
  function sum(d, prefix) { return Object.keys(d || {}).filter(function (k) { return k.indexOf(prefix) === 0; }).reduce(function (a, k) { return a + d[k]; }, 0); }
  var SAYS = {
    clean: function (d) { return "Plans applied and then undone: " + n(d, "lvl_E3") + " of " + n(d, "applied") + " came back to the exact original (level E3); the simulator matched the real result in " + n(d, "parity_ok") + "."; },
    crash: function (d) { return "Crashes in the middle of a plan: " + n(d, "crashed") + " (" + n(d, "no_crash") + " plans had no step to crash in). After restart, recovered and undone to E3: " + n(d, "recovered_to_e3") + " of " + (n(d, "crashed") + n(d, "no_crash")) + ". This is against our disk model, not real hardware."; },
    conflict: function (d) { return "Edits made after a plan: " + n(d, "edit_preserved") + " of " + n(d, "applicable") + " were kept, and the undo stopped and reported the conflict."; },
    escape: function (d) { return "Escape attempts refused by a named rule: " + n(d, "corpus_refused_by_named_rule") + ". Random hostile plans: " + n(d, "random_rejected") + " refused, " + n(d, "random_applied") + " valid and undone. Hostile but valid plans undone to the original: " + n(d, "corpus_valid_hostile_undone") + "."; },
    tamper: function (d) { return "Tampered journals detected: " + sum(d, "detected:") + " of " + sum(d, "tried:") + " (changed byte, deleted, swapped, cut and duplicated records)."; },
    commit: function (d) { return "Staged-commit sequences: " + n(d, "ops") + " steps; ended captured " + n(d, "captured") + ", cancelled " + n(d, "cancelled") + ", expired " + n(d, "expired") + ", still pending " + n(d, "pending_at_end") + "."; },
    payments: function (d) { return "Random payment lives on the simulated provider: " + n(d, "ops") + " steps; payments captured " + n(d, "captured") + ", cancelled " + n(d, "cancelled") + ", refunded " + n(d, "refunded") + ", expired " + n(d, "expired") + ", plans refused " + n(d, "refused") + "; outcomes that were unconfirmed and then settled: " + n(d, "unconfirmed_seen") + "."; }
  };
  function chaosDetails(details) {
    var list = $("chaos-details"); clear(list);
    Object.keys(details || {}).forEach(function (kind) {
      var say_ = SAYS[kind] ? SAYS[kind](details[kind]) : kind + ": " + Object.keys(details[kind]).map(function (k) { return k + " " + details[kind][k]; }).join(", ");
      list.appendChild(el("li", { text: say_ }));
    });
  }
  function chaosRows(counters) {
    var body = $("chaos-counters"); clear(body);
    Object.keys(counters).forEach(function (k) { var c = counters[k]; body.appendChild(el("tr", { "class": c.failed ? "bad" : "" }, [el("td", { text: k }), el("td", { text: String(c.passed) }), el("td", { text: String(c.failed) }), el("td", { text: String(c.skipped) })])); });
    show($("chaos-table"), true);
  }
  function chaosFailure(f) {
    var li = el("li", {}, [el("code", { text: f.key }), " " + f.message + " "]);
    var b = el("button", { type: "button", "class": "ghost", text: "Replay", "aria-label": "Replay trial " + f.key });
    b.addEventListener("click", function () { guarded(async function () { var r = await api("POST", "/api/chaos/replay", { key: f.key }); $("chaos-replay-result").textContent = "Replay of " + r.key + ": " + r.status + (r.message ? " (" + r.message + ")" : "") + "."; }); });
    li.appendChild(b); return li;
  }
  async function runChaos() {
    if (chaosRunning) { say("A chaos run is already going."); return; }
    chaosRunning = true; $("chaos-run").disabled = true;
    var body = {}, t = $("chaos-trials").value.trim(), seed = $("chaos-seed").value.trim();
    if (t) body.trials = /^[0-9]{1,6}$/.test(t) ? Number(t) : t;
    if (seed) body.seed = /^[0-9]{1,18}$/.test(seed) ? Number(seed) : seed;
    var kinds = Array.prototype.map.call(document.querySelectorAll("#chaos-kinds input:checked"), function (b) { return b.value; });
    if (kinds.length) body.kinds = kinds;
    clear($("chaos-failures")); $("chaos-replay-result").textContent = ""; $("chaos-summary").textContent = "Starting..."; var bar = $("chaos-progress"); bar.hidden = false; bar.value = 0;
    try {
      var res = await fetch("/api/chaos", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": state.csrf || "" }, credentials: "same-origin", body: JSON.stringify(body) });
      if (!res.ok) { var err = null; try { err = await res.json(); } catch (e) { err = null; } throw new ApiError(res.status, err); }
      var reader = res.body.getReader(), dec = new TextDecoder(), buf = "";
      for (;;) {
        var part = await reader.read(); if (part.done) break;
        buf += dec.decode(part.value, { stream: true });
        var cut; while ((cut = buf.indexOf("\n\n")) >= 0) {
          var chunk = buf.slice(0, cut); buf = buf.slice(cut + 2);
          if (chunk.indexOf("data: ") !== 0) continue;
          var ev = JSON.parse(chunk.slice(6));
          if (ev.event === "start") { bar.max = ev.total; $("chaos-summary").textContent = "Running " + ev.total + " trials with seed " + ev.seed + " (time cap " + ev.time_cap_seconds + " s)..."; }
          else if (ev.event === "trial") { bar.value = ev.done; chaosRows(ev.counters); chaosDetails(ev.details); if (ev.status === "fail") $("chaos-failures").appendChild(chaosFailure({ key: ev.key, message: ev.message || "failed" })); }
          else if (ev.event === "end") {
            chaosRows(ev.counters); chaosDetails(ev.details);
            $("chaos-summary").textContent = ev.completed + " of " + ev.total + " trials ran: " + ev.passed + " passed, " + ev.failed + " failed, " + ev.skipped + " skipped (seed " + ev.seed + "). " + (ev.complete ? "The run finished." : ev.note);
            say($("chaos-summary").textContent);
          }
        }
      }
    } catch (err) { $("chaos-summary").textContent = problem(err); say(problem(err)); }
    finally { chaosRunning = false; $("chaos-run").disabled = false; bar.hidden = true; }
  }
  async function checkOwn() {
    var plan;
    try { plan = JSON.parse($("own-json").value); } catch (e) { say("That is not valid JSON: " + e.message); showRefusal({ rule: "json", message: "That is not valid JSON, so nothing was checked." }); return; }
    await guarded(async function () {
      var p = await api("POST", ownPlanUrl(), { plan: plan });
      if (p.ok) { renderPlan(p); say("Your plan passed every check. Nothing has run yet."); } else { state.plan = null; show($("plan"), false); showRefusal(p.refusal); say("Refused: " + p.refusal.message); }
      afterOwnPlan();
    });
  }
  function ownPlanUrl() { return "/api/sandbox/" + state.sandbox + "/plan-json"; }
  function afterOwnPlan() { loadTimeline().catch(function () {}); }

  document.addEventListener("DOMContentLoaded", function () {
    $("start").addEventListener("click", function () { guarded(start); });
    $("goal-form").addEventListener("submit", function (ev) { ev.preventDefault(); var g = $("goal").value.trim(); if (!g) { say("Type a goal or pick an example."); return; } propose(g, "rules"); });
    Array.prototype.forEach.call(document.querySelectorAll(".ex"), function (b) { b.addEventListener("click", function () { $("goal").value = b.getAttribute("data-goal"); propose(b.getAttribute("data-goal"), "rules"); }); });
    $("remove-btn").addEventListener("click", removeChecked);
    $("run-btn").addEventListener("click", run);
    $("undo-btn").addEventListener("click", function () { undo(null); });
    $("evil-plan").addEventListener("click", function () { propose("organize my files", "evil"); });
    $("attack-all").addEventListener("click", runAll);
    $("chaosrun-form").addEventListener("submit", function (ev) { ev.preventDefault(); runChaos(); });
    $("own-btn").addEventListener("click", checkOwn);
    boot();
  });
  async function boot() {                      // one step after the other: two logins at once could leave the cookie and the CSRF token from different sessions
    try { await login(); await loadAttacks(); } catch (e) { /* the lab appears once the person starts */ }
    await resume();
  }
})();
