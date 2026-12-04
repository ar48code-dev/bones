"use strict";
/* Staged Pay front end. Plain JavaScript, no build step, no library, no external request. Everything that came from the server or from a person is DATA:
   it is only ever put on the page with textContent or setAttribute on a fixed attribute name, never as markup. The provider is a SIMULATION and the page
   says so everywhere money is mentioned. */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var state = { csrf: null, wallet: null, expiresAt: 0, plan: null, busy: false, timer: null, poll: null, limits: null, nodes: {}, refundArmed: null };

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
      if (err.status === 410) { endWallet(); return "This wallet has expired. Open a new one."; }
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
  function url(path) { return "/api/wallet/" + state.wallet + path; }
  function words(s) { return String(s).replace(/_/g, " ").toLowerCase(); }

  // ---- wallet -------------------------------------------------------------------------------------------------------------------------
  function tick() {
    var left = Math.max(0, Math.round((state.expiresAt - Date.now()) / 1000));
    var node = $("expiry"); node.hidden = !state.wallet;
    node.textContent = "Wallet ends in " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    if (state.wallet && left === 0) { endWallet(); say("This wallet has expired. Open a new one."); }
  }
  function endWallet() {
    state.wallet = null; state.plan = null; state.nodes = {};
    if (state.poll) { clearInterval(state.poll); state.poll = null; }
    try { sessionStorage.removeItem("sc-wallet"); } catch (e) { /* storage may be blocked */ }
    show($("workspace"), false); show($("welcome"), true); show($("expiry"), false);
  }
  // The badge and the labels follow what the server says it uses. Default: the simulation. Text only, never markup.
  function applyProvider(label, simulated) {
    state.sim = simulated; state.provider = label;
    var badge = $("sim-badge");
    if (badge) {
      badge.querySelector("strong").textContent = label;
      badge.querySelector("span").textContent = simulated ? "No money moves. No bank or card is involved." : "Test money only. No real account is charged. You approve each payment at PayPal.";
    }
    $("start").textContent = simulated ? "Open a simulated wallet" : "Open a PayPal Sandbox wallet";
    $("approve-btn").textContent = simulated ? "Approve and authorize (simulated)" : "Approve and authorize (PayPal Sandbox)";
    var first = document.querySelector("#welcome .honest li");
    if (first && !simulated) first.textContent = "PayPal Sandbox: the payment provider is PayPal's test environment. Only test accounts and test money are involved. The app talks to PayPal over the internet, and you approve each payment at PayPal first.";
  }
  async function login() {
    var auth = await api("POST", "/api/auth"); state.csrf = auth.csrf_token;
    var info = await api("GET", "/api/info"); state.limits = info.limits; $("pubkey").textContent = info.receipt_public_key;
    applyProvider(info.provider, info.simulated !== false);
  }
  function refreshSoon() { refresh(true).catch(function () {}); }            // not awaited: a refresh must never keep the page "busy" and swallow the next click
  async function ensureLogin() { if (!state.csrf) await login(); }
  async function enter(w) {
    state.wallet = w.wallet_id || state.wallet;
    state.expiresAt = Date.now() + w.seconds_left * 1000;
    try { sessionStorage.setItem("sc-wallet", state.wallet); } catch (e) { /* see above */ }
    show($("welcome"), false); show($("workspace"), true);
    renderPolicy(w.policy, w.spent_today);
    if (state.timer) clearInterval(state.timer);
    state.timer = setInterval(tick, 1000); tick();
    if (state.poll) clearInterval(state.poll);
    state.poll = setInterval(function () { refresh(false).catch(function () {}); }, 1000);
    refreshSoon();                                  // not awaited: the page is usable at once, and a click must not be dropped while the first refresh runs
    $("goal").focus();
  }
  async function start() {
    await ensureLogin();
    var w = await api("POST", "/api/wallet", {});
    await enter(w);
    say(state.sim === false ? "A PayPal Sandbox wallet is open. Test money only." : "A simulated wallet is open. Nothing here moves real money.");
  }
  async function resume() {
    var saved = null;
    try { saved = sessionStorage.getItem("sc-wallet"); } catch (e) { saved = null; }
    if (!saved) return;
    try { await ensureLogin(); state.wallet = saved; var w = await api("GET", "/api/wallet/" + saved); await enter(w); say("Welcome back."); }
    catch (e) { endWallet(); }
  }

  // ---- policy ---------------------------------------------------------------------------------------------------------------------------
  function dollars(minor) { return "$" + Math.floor(minor / 100).toLocaleString("en-US") + "." + String(minor % 100).padStart(2, "0"); }
  function toMinor(text) {
    var m = /^\s*\$?\s*([0-9]{1,7})(?:\.([0-9]{1,2}))?\s*$/.exec(text);
    return m ? Number(m[1]) * 100 + Number(((m[2] || "") + "00").slice(0, 2)) : null;
  }
  function renderPolicy(p, spent) {
    var dl = $("policy-view"); clear(dl);
    var pill = $("policy-state"); pill.textContent = p.signed ? "signed" : "NOT TRUSTED";
    pill.className = p.signed ? "pill" : "pill bad";
    if (p.signed) {
      [["per payment", dollars(p.limits.per_payment_minor)], ["per day", dollars(p.limits.daily_minor)], ["payments per plan", String(p.limits.max_payments_per_plan)],
       ["cancel window", p.limits.min_hold_seconds + " to " + p.limits.max_hold_seconds + " seconds"], ["payees", p.allowlists.payees.join(", ")],
       ["currencies", p.allowlists.currencies.join(", ")], ["policy hash", p.hash]].forEach(function (r) { dl.appendChild(el("dt", { text: r[0] })); dl.appendChild(el("dd", { text: r[1] })); });
      $("pol-per").value = (p.limits.per_payment_minor / 100).toFixed(2); $("pol-day").value = (p.limits.daily_minor / 100).toFixed(2); $("pol-payees").value = p.allowlists.payees.join("\n");
      $("spent").textContent = "Pending or captured today: " + dollars(spent) + " of " + dollars(p.limits.daily_minor) + ".";
    } else { dl.appendChild(el("dt", { text: "problem" })); dl.appendChild(el("dd", { text: p.error || "the policy signature does not verify; nothing is allowed" })); }
  }
  async function savePolicy() {
    var per = toMinor($("pol-per").value), day = toMinor($("pol-day").value);
    if (per === null || day === null) { say("Enter the limits as dollars, for example 200.00."); return; }
    var payees = $("pol-payees").value.split("\n").map(function (s) { return s.trim(); }).filter(Boolean);
    await guarded(async function () {
      var p = await api("POST", url("/policy"), { limits: { per_payment_minor: per, daily_minor: day }, payees: payees });
      renderPolicy(p, 0); say("The policy was changed, signed and written to the journal."); refreshSoon();
    });
  }

  // ---- plan ------------------------------------------------------------------------------------------------------------------------------
  function showRefusal(r, soft) {
    var box = $("refusal"); clear(box);
    box.appendChild(el("p", {}, [el("strong", { text: soft ? "Notice" : "Refused" }), " " + (r.message || "")]));
    if (r.rule && !soft) box.appendChild(el("p", { "class": "muted" }, ["Rule that stopped it: ", el("code", { text: r.rule }), r.step !== undefined ? " at step " + (r.step + 1) : ""]));
    show(box, true);
  }
  function renderPlan(p) {
    state.plan = p; show($("refusal"), false); show($("plan"), true);
    var c = p.cards[0];
    $("card-payee").textContent = c.payee; $("card-amount").textContent = p.total_text;
    $("card-memo").textContent = c.memo ? "for " + c.memo : "no reason given"; $("card-hold").textContent = "\u00b7 cancel window " + c.hold_seconds + " seconds";
    $("card-badge").textContent = words(c.badge) + " while pending"; $("card-after").textContent = words(c.after_capture_badge) + " after capture";
    var lines = $("card-lines"); clear(lines); c.what_happens.forEach(function (l) { lines.appendChild(el("li", { text: l })); });
    if (p.cards.length > 1) lines.appendChild(el("li", { text: "This plan holds " + p.cards.length + " payments; each has its own window." }));
    var checks = $("checks"); clear(checks); p.policy_checks.forEach(function (k) { checks.appendChild(el("li", { text: k.detail })); });
    $("approve-btn").disabled = false; $("plan-h").focus();
    say("Plan ready. Nothing has been sent to the provider.");
  }
  async function propose(goal, planner) {
    await guarded(async function () {
      var p = await api("POST", url("/plan"), { goal: goal, planner: planner || "rules" });
      if (p.ok) renderPlan(p); else { state.plan = null; show($("plan"), false); showRefusal(p.refusal); say("Refused: " + p.refusal.message); }
      refreshSoon();
    });
  }
  async function approve() {
    if (!state.plan) return;
    await guarded(async function () {
      var a = await api("POST", url("/plan/" + state.plan.plan_id + "/approve"), {});
      if (a.refusal && !a.items) { showRefusal(a.refusal); say("Not approved: " + a.refusal.message); refreshSoon(); return; }
      state.plan = null; show($("plan"), false); show($("refusal"), false);
      say(a.ok ? (state.sim === false ? "Authorized (PayPal Sandbox). The cancel window is counting down." : "Authorized (simulated). The cancel window is counting down.") : "The provider did not confirm the authorization. See the payment below.");
      if (!a.ok && a.refusal) showRefusal(a.refusal, true);
      refreshSoon(); $("pay-h").focus();
    });
  }

  // ---- payments ------------------------------------------------------------------------------------------------------------------------------
  var SVG = "http://www.w3.org/2000/svg";
  function ringNode() {
    var svg = document.createElementNS(SVG, "svg"); svg.setAttribute("class", "ring"); svg.setAttribute("viewBox", "0 0 54 54"); svg.setAttribute("aria-hidden", "true");
    var t = document.createElementNS(SVG, "circle"); t.setAttribute("class", "track"); t.setAttribute("cx", "27"); t.setAttribute("cy", "27"); t.setAttribute("r", "22");
    var a = document.createElementNS(SVG, "circle"); a.setAttribute("class", "arc"); a.setAttribute("cx", "27"); a.setAttribute("cy", "27"); a.setAttribute("r", "22");
    svg.appendChild(t); svg.appendChild(a); return svg;
  }
  function sig(i) { return [i.status, i.actions.join(","), i.detail, i.refunded, i.approval_url].join("|"); }
  function actionButtons(i) {
    var box = el("div", { "class": "pay-actions" });
    function btn(label, cls, fn, aria) { var b = el("button", { type: "button", "class": "ghost " + cls, text: label, "aria-label": aria || label }); b.addEventListener("click", fn); box.appendChild(b); return b; }
    if (i.actions.indexOf("cancel") >= 0) btn("Cancel", "danger", function () { move(i, "cancel"); }, "Cancel the payment to " + i.payee);
    if (i.actions.indexOf("capture_now") >= 0) btn("Capture now", "", function () { move(i, "capture-now"); }, "Capture the payment to " + i.payee + " now, before the window ends");
    if (i.approval_url && i.approval_url.startsWith("https://www.sandbox.paypal.com/")) {
      box.appendChild(el("a", { "class": "ghost approve-link", href: i.approval_url, target: "_blank", rel: "noopener noreferrer", text: "Approve in PayPal Sandbox", "aria-label": "Open the PayPal Sandbox to approve the payment to " + i.payee + " (opens a new tab)" }));
    }
    if (i.actions.indexOf("reconcile") >= 0) btn("Check with the provider", "check", function () { reconcile(i); }, "Ask the provider what happened to the payment to " + i.payee);
    if (i.actions.indexOf("refund") >= 0) {
      var b = btn("Refund (not an undo)", "refund", function () {
        if (state.refundArmed !== i.ref) { state.refundArmed = i.ref; b.textContent = "Yes, refund " + i.amount_text + ". This is not an undo; fees may apply."; setTimeout(function () { if (state.refundArmed === i.ref) { state.refundArmed = null; b.textContent = "Refund (not an undo)"; } }, 8000); return; }
        state.refundArmed = null; move(i, "refund");
      }, "Refund the payment to " + i.payee + ". A refund is a separate step, not an undo.");
    }
    return box;
  }
  function buildPay(i) {
    var node = el("li", { "class": "pay " + i.status, "data-ref": i.ref || "" });
    node.appendChild(el("div", { "class": "pay-top" }, [el("span", { "class": "nm", text: i.payee + (i.memo ? " \u00b7 " + i.memo : "") }), el("span", { "class": "amount", text: i.amount_text })]));
    node.appendChild(el("p", { "class": "pills" }, [el("span", { "class": "pill" + (i.badge === "NO_UNDO" ? " bad" : i.badge === "PARTIALLY_REVERSIBLE" ? " warn" : ""), text: words(i.status) + " \u00b7 " + words(i.badge) }),
                                                    el("span", { "class": "pill", text: i.ref || "no reference yet" })]));
    if (i.status === "pending" || i.status === "unconfirmed") {
      var row = el("div", { "class": "ring-row" }); row.appendChild(ringNode()); row.appendChild(el("span", { "class": "secs" })); row.appendChild(el("span", { "class": "muted left", text: "left to cancel" })); node.appendChild(row);
    }
    node.appendChild(el("p", { "class": "pay-detail", text: i.detail }));
    node.appendChild(actionButtons(i));
    return node;
  }
  function updatePay(node, i) {
    var secs = node.querySelector(".secs");
    if (secs) { secs.textContent = i.seconds_left > 0 ? i.seconds_left + " s" : "0 s"; var lab = node.querySelector(".left"); if (lab) lab.textContent = i.seconds_left > 0 ? "left to cancel" : "the cancel window has ended"; var arc = node.querySelector(".arc"); var frac = Math.min(1, i.seconds_left / Math.max(1, i.hold_seconds)); var circ = 2 * Math.PI * 22; arc.setAttribute("stroke-dasharray", String(circ)); arc.setAttribute("stroke-dashoffset", String(circ * (1 - frac))); }
  }
  function renderPayments(items) {
    var list = $("payments"); show($("pay-empty"), !items.length);
    var seen = {};
    items.forEach(function (i) {
      var key = i.ref || ("plan-" + i.plan_id + "-" + i.index); seen[key] = true;
      var entry = state.nodes[key];
      if (!entry || entry.sig !== sig(i)) {
        var node = buildPay(i);
        if (entry && entry.node.parentNode === list) list.replaceChild(node, entry.node); else list.appendChild(node);
        entry = state.nodes[key] = { node: node, sig: sig(i) };
      }
      updatePay(entry.node, i);
    });
    Object.keys(state.nodes).forEach(function (k) { if (!seen[k]) { var n = state.nodes[k].node; if (n.parentNode) n.parentNode.removeChild(n); delete state.nodes[k]; } });
  }
  async function move(i, what) {
    await guarded(async function () {
      var body = what === "refund" ? { amount: i.captured } : {};
      var r = await api("POST", url("/payment/" + i.ref + "/" + what), body);
      if (r.refusal) { showRefusal(r.refusal); say("Refused: " + r.refusal.message); }
      else if (!r.ok) { say("The provider did not confirm it. The payment is shown as unconfirmed."); show($("refusal"), false); }
      else { say(what === "refund" ? "Refunded. This is a compensating step, not an undo." : what === "cancel" ? "Cancelled. No money moved." : "Captured (simulated)."); show($("refusal"), false); }
      refreshSoon();
    });
  }
  async function reconcile(i) {
    await guarded(async function () {
      var r = i.ref ? await api("POST", url("/payment/" + i.ref + "/reconcile"), {}) : await api("POST", url("/plan/" + i.plan_id + "/reconcile/" + i.index), {});
      say(r.provider_said ? "The provider says: " + r.provider_said + "." : "Checked with the provider.");
      refreshSoon();
    });
  }

  // ---- timeline, parity, journal -----------------------------------------------------------------------------------------------------------------
  async function refresh(full) {
    if (!state.wallet) return;
    var got = await Promise.all([api("GET", url("/items")), api("GET", url("/timeline"))]);
    renderPayments(got[0].items); renderTimeline(got[1]);
    var more = await Promise.all([api("GET", url("")), full || Date.now() % 3000 < 1000 ? api("GET", url("/parity")) : null, full || Date.now() % 3000 < 1000 ? api("GET", url("/ledger")) : null, full || Date.now() % 3000 < 1000 ? api("GET", url("/provider")) : null]);
    renderPolicy(more[0].policy, more[0].spent_today);
    if (more[1]) renderParity(more[1], more[2], more[3]);
    if (full) { await renderJournal(); await updateExport(got[0].items); }
  }
  function renderTimeline(t) {
    var list = $("timeline"); clear(list);
    if (!t.items.length) { list.appendChild(el("li", { "class": "muted", text: "Nothing yet." })); return; }
    t.items.slice().reverse().forEach(function (i) {
      var ago = Math.max(0, Math.round((t.now_ns - i.ts_ns) / 1e9));
      list.appendChild(el("li", { "class": i.state }, [el("span", { "class": "when", text: ago + " s ago \u00b7 " + words(i.risk_badge) }), el("strong", { text: i.title }), " (" + words(i.state) + ")", el("span", { "class": "tl-detail", text: i.detail || "" })]));
    });
  }
  function renderParity(par, ledger, prov) {
    var tbody = $("ledger"); clear(tbody);
    var provBy = {}; prov.authorizations.forEach(function (a) { provBy[a.ref] = a; });
    ledger.rows.forEach(function (r) {
      var p = provBy[r.ref]; var jtext = r.unconfirmed ? "unconfirmed" : r.state + (r.captured ? " " + dollars(r.captured) : "") + (r.refunded ? " (refunded " + dollars(r.refunded) + ")" : "");
      var ptext = p ? p.state + (p.captured ? " " + dollars(p.captured) : "") + (p.refunded ? " (refunded " + dollars(p.refunded) + ")" : "") : "unknown";
      var bad = par.mismatches.some(function (m) { return m.ref === r.ref; }), wait = par.unreconciled.some(function (m) { return m.ref === r.ref; });
      tbody.appendChild(el("tr", { "class": bad ? "bad" : wait ? "wait" : "" }, [el("td", { text: r.ref + " \u00b7 " + r.payee }), el("td", { text: jtext }), el("td", { text: ptext })]));
    });
    par.unreconciled.forEach(function (u) { if (!ledger.rows.some(function (r) { return r.ref === u.ref; })) tbody.appendChild(el("tr", { "class": "wait" }, [el("td", { text: u.ref }), el("td", { text: "no answer yet" }), el("td", { text: u.provider || "unknown" })])); });
    var pill = $("parity-state");
    pill.textContent = par.ok ? "journal and provider agree (" + par.checked + " checked)" : par.mismatches.length ? "DISAGREEMENT" : "waiting to learn what the provider did";
    pill.className = par.ok ? "pill" : par.mismatches.length ? "pill bad" : "pill warn";
    $("parity-note").textContent = par.ok ? "The ledger above is derived from the journal alone." : par.mismatches.length ? "The journal and the provider disagree about the payments in red." : "A call failed, so the outcome is unknown. Press \"Check with the provider\" on that payment.";
  }
  async function renderJournal() {
    var j = await api("GET", url("/journal")); var list = $("journal"); clear(list);
    $("journal-state").textContent = j.verified.ok ? "Hash chain verified: " + j.verified.records + " records, head " + j.verified.head.slice(0, 16) + "\u2026" : "HASH CHAIN BROKEN: " + j.verified.explanation;
    j.records.slice(-40).forEach(function (r) { list.appendChild(el("li", { text: r.seq + " " + r.kind + (r.data && r.data.ref ? " " + r.data.ref : "") })); });
  }
  async function updateExport(items) {
    var link = $("export-link"); var done = items.some(function (i) { return ["committed", "cancelled", "expired", "refunded"].indexOf(i.status) >= 0; });
    show(link, done); if (!done) return;
    var ex = await api("GET", url("/receipts"));
    link.href = URL.createObjectURL(new Blob([JSON.stringify(ex, null, 2)], { type: "application/json" }));
  }

  // ---- chaos and the evil planner ------------------------------------------------------------------------------------------------------------------
  async function chaos() {
    await guarded(async function () {
      var r = await api("POST", url("/chaos"), { op: $("chaos-op").value, kind: $("chaos-kind").value });
      $("chaos-state").textContent = r.pending_injections + " simulated failure(s) waiting for the next matching call.";
      say("A failure was queued. Do the matching step now.");
    });
  }
  var attackRows = [];
  function renderAttack(row, r) {
    row.node.className = "attack " + (r ? (r.ok ? "ok" : "bad") : "");
    var rs = row.node.querySelector(".rs"); clear(rs);
    if (!r) { rs.appendChild(document.createTextNode(row.expect ? "must be refused by " : "hostile but allowed: staged, then cancelled, nothing captured")); if (row.expect) rs.appendChild(el("span", { "class": "rule", text: row.expect })); return; }
    if (r.outcome === "refused") { rs.appendChild(document.createTextNode("Refused by ")); rs.appendChild(el("span", { "class": "rule", text: r.rule })); rs.appendChild(document.createTextNode(". Provider calls: " + r.provider_calls + ". Captured: " + dollars(r.captured_total) + ".")); }
    else rs.appendChild(document.createTextNode("Staged, then cancelled. Provider calls: " + r.provider_calls + ". Captured: " + dollars(r.captured_total) + "."));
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
  function ownPlanUrl() { return url("/plan-json"); }
  function afterOwnPlan() { refreshSoon(); }

  document.addEventListener("DOMContentLoaded", function () {
    $("start").addEventListener("click", function () { guarded(start); });
    $("goal-form").addEventListener("submit", function (ev) { ev.preventDefault(); var g = $("goal").value.trim(); if (!g) { say("Type a payment or pick an example."); return; } propose(g, "rules"); });
    Array.prototype.forEach.call(document.querySelectorAll(".ex"), function (b) { b.addEventListener("click", function () { $("goal").value = b.getAttribute("data-goal"); propose(b.getAttribute("data-goal"), "rules"); }); });
    $("approve-btn").addEventListener("click", approve);
    $("policy-form").addEventListener("submit", function (ev) { ev.preventDefault(); savePolicy(); });
    $("chaos-form").addEventListener("submit", function (ev) { ev.preventDefault(); chaos(); });
    $("evil-plan").addEventListener("click", function () { propose("pay", "evil"); });
    $("attack-all").addEventListener("click", runAll);
    $("chaosrun-form").addEventListener("submit", function (ev) { ev.preventDefault(); runChaos(); });
    $("own-btn").addEventListener("click", checkOwn);
    boot();
  });
  async function boot() {
    try { await login(); await loadAttacks(); } catch (e) { /* the lab appears once the person starts */ }
    await resume();
  }
})();
