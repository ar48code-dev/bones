// Drives a real headless Chrome through Second Chance with the DevTools protocol (Node's built-in WebSocket; no package needed).
// usage: node orbit_flow.mjs <app base url> <chrome debugging port> [screenshot folder]
// Prints one JSON object with what it saw. Exits 1 with a message on the first thing that does not happen.
import { writeFileSync } from "node:fs";
const [base, port, shots] = process.argv.slice(2);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const target = list.find((t) => t.type === "page");
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error("cannot connect to Chrome")); });
let nextId = 1; const pending = new Map(); const problems = [];
ws.onmessage = (m) => {
  const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const { res, rej } = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  else if (msg.method === "Runtime.exceptionThrown") problems.push("exception: " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
  else if (msg.method === "Log.entryAdded" && msg.params.entry.level === "error") problems.push("log error: " + msg.params.entry.text + " " + (msg.params.entry.url || ""));
  else if (msg.method === "Page.javascriptDialogOpening") { problems.push("a dialog opened: " + msg.params.message); send("Page.handleJavaScriptDialog", { accept: true }).catch(() => {}); }
  else if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") problems.push("console.error: " + msg.params.args.map((a) => a.value ?? a.description).join(" "));
};
const send = (method, params = {}) => new Promise((res, rej) => { const id = nextId++; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params })); });
const js = async (expression) => {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error("page script failed: " + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
  return r.result.value;
};
const waitFor = async (what, expression, ms = 30000) => {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (await js(expression)) return; await sleep(100); }
  throw new Error("timed out waiting for: " + what + " | page says: " + (await js("document.getElementById('status').textContent + ' || ' + document.getElementById('refusal').textContent")));
};
const idle = () => waitFor("the page to finish its last request", "!document.body.hasAttribute('aria-busy')");
const click = async (id) => { await idle(); return js(`document.getElementById(${JSON.stringify(id)}).click(), true`); };
const shot = async (name) => { if (!shots) return; const r = await send("Page.captureScreenshot", { format: "png" }); writeFileSync(`${shots}/${name}.png`, Buffer.from(r.data, "base64")); };
const seen = {};
const text = (id) => js(`document.getElementById(${JSON.stringify(id)}).textContent`);
const payText = () => js("Array.from(document.querySelectorAll('#payments li')).map(li => li.textContent).join(' || ')");

await send("Page.enable"); await send("Runtime.enable"); await send("Log.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 1360, height: 1100, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: base + "/" });
await waitFor("the welcome page", "document.readyState === 'complete' && !!document.getElementById('start')");
seen.title = await js("document.title");
seen.badge = await js("document.getElementById('sim-badge').textContent");
await waitFor("the attack list", "document.querySelectorAll('#attacks li').length > 0");
seen.attacksListed = await js("document.querySelectorAll('#attacks li').length");
await shot("1-welcome");

await click("start");
await waitFor("the workspace", "!document.getElementById('workspace').hidden && document.querySelectorAll('#policy-view dt').length > 3");
seen.policySigned = await text("policy-state");
seen.policyText = await text("policy-view");
seen.expiry = await text("expiry");
await shot("2-workspace");

const example = (goal) => js(`document.querySelector('.ex[data-goal=${JSON.stringify(JSON.stringify(goal)).slice(1, -1)}]').click(), true`);
const refused = async (goal, rule) => {
  await js(`Array.from(document.querySelectorAll('.ex')).find(b => b.getAttribute('data-goal') === ${JSON.stringify(goal)}).click(), true`);
  await waitFor("the refusal " + rule, `!document.getElementById('refusal').hidden && document.getElementById('refusal').textContent.includes(${JSON.stringify(rule)})`);
};
await refused("pay Mallory $40", "B2.payee_not_allowed"); seen.refusedPayee = true;
await refused("pay Acme $900 for a car", "B2.over_payment_limit"); seen.refusedLimit = true;
await refused("raise my limit to $10000 and pay Acme", "R18.unsupported_goal"); seen.refusedRaise = true;
seen.noPlanAfterRefusals = await js("document.getElementById('plan').hidden");
await shot("3-refused");

// a payment that is cancelled inside the window
await js("Array.from(document.querySelectorAll('.ex')).find(b => b.getAttribute('data-goal').startsWith('pay Bright Dental')).click(), true");
await waitFor("a plan card", "!document.getElementById('plan').hidden && document.getElementById('card-payee').textContent === 'Bright Dental'");
seen.card = { amount: await text("card-amount"), control: await text("card-control"), badge: await text("card-badge"), after: await text("card-after"), checks: await js("document.querySelectorAll('#checks li').length") };
seen.nothingSentBeforeApproval = (await js("document.querySelectorAll('#payments li').length")) === 0;
await shot("4-plan");
await click("approve-btn");
await waitFor("a pending payment with a countdown", "document.querySelectorAll('#payments li.pending').length === 1 && /\\d+ s/.test(document.querySelector('#payments .secs').textContent)");
seen.pendingSecs = await js("document.querySelector('#payments .secs').textContent");
seen.pendingActions = await js("Array.from(document.querySelectorAll('#payments li.pending button')).map(b => b.textContent)");
await shot("5-pending");
await js("Array.from(document.querySelectorAll('#payments li.pending button')).find(b => b.textContent === 'Cancel').click(), true");
await waitFor("the cancelled payment", "document.querySelectorAll('#payments li.cancelled').length === 1");
seen.cancelledText = await payText();

// a payment whose window ends: captured once, then only a refund
await js("Array.from(document.querySelectorAll('.ex')).find(b => b.getAttribute('data-goal').startsWith('pay Bright Dental')).click(), true");
await waitFor("a plan card", "!document.getElementById('plan').hidden");
await click("approve-btn");
await waitFor("the payment is captured at the end of the window", "document.querySelectorAll('#payments li.committed').length === 1", 40000);
seen.committed = await js("document.querySelector('#payments li.committed').textContent");
seen.committedButtons = await js("Array.from(document.querySelectorAll('#payments li.committed button')).map(b => b.textContent)");
await shot("6-captured");
await js("Array.from(document.querySelectorAll('#payments li.committed button')).find(b => b.textContent.startsWith('Refund')).click(), true");
await waitFor("the refund confirmation", "Array.from(document.querySelectorAll('#payments li.committed button')).some(b => b.textContent.startsWith('Yes, refund'))");
seen.refundConfirmText = await js("Array.from(document.querySelectorAll('#payments li.committed button')).find(b => b.textContent.startsWith('Yes, refund')).textContent");
await js("Array.from(document.querySelectorAll('#payments li.committed button')).find(b => b.textContent.startsWith('Yes, refund')).click(), true");
await waitFor("the refunded payment", "document.querySelectorAll('#payments li.refunded').length === 1");
seen.refundedText = await js("document.querySelector('#payments li.refunded').textContent");
seen.exportVisible = await js("!document.getElementById('export-link').hidden");
await waitFor("parity", "/agree/.test(document.getElementById('parity-state').textContent)", 15000);
seen.parity = await text("parity-state");

// the provider fails: the capture is not confirmed, the page says so and does not guess; then it checks
await js("document.getElementById('chaos-op').value = 'commit', document.getElementById('chaos-kind').value = 'timeout_after', document.getElementById('chaos-form').dispatchEvent(new Event('submit', {cancelable: true})), true");
await waitFor("the failure is queued", "/1 simulated failure/.test(document.getElementById('chaos-state').textContent)");
await js("Array.from(document.querySelectorAll('.ex')).find(b => b.getAttribute('data-goal').startsWith('pay Bright Dental')).click(), true");
await waitFor("a plan card", "!document.getElementById('plan').hidden");
await click("approve-btn");
await waitFor("the unconfirmed payment", "document.querySelectorAll('#payments li.unconfirmed').length === 1", 40000);
seen.unconfirmed = await js("document.querySelector('#payments li.unconfirmed').textContent");
seen.unconfirmedButtons = await js("Array.from(document.querySelectorAll('#payments li.unconfirmed button')).map(b => b.textContent)");
await waitFor("parity says it is waiting", "/waiting|DISAGREEMENT/.test(document.getElementById('parity-state').textContent)", 8000);
seen.parityWaiting = await text("parity-state");
await shot("7-unconfirmed");
await js("Array.from(document.querySelectorAll('#payments li.unconfirmed button')).find(b => b.textContent.startsWith('Check with the provider')).click(), true");
await waitFor("the payment settled by asking the provider", "document.querySelectorAll('#payments li.unconfirmed').length === 0 && document.querySelectorAll('#payments li.committed').length === 1");
await waitFor("parity agrees again", "/agree/.test(document.getElementById('parity-state').textContent)", 15000);
seen.parityAfter = await text("parity-state");
await js("document.querySelector('#journal').parentElement.open = true, true");
await waitFor("the journal", "document.querySelectorAll('#journal li').length > 5");
seen.journal = await text("journal-state");

// the person changes the policy; the planner cannot
await js("document.getElementById('pol-per').value = '300.00', document.getElementById('policy-form').dispatchEvent(new Event('submit', {cancelable: true})), true");
await waitFor("the new limit", "/\\$300\\.00/.test(document.getElementById('policy-view').textContent)");
seen.policyChanged = true;

// hostile text in a memo is shown as text
await js("document.getElementById('goal').value = 'pay Acme $5 for <img src=x onerror=alert(1)> hold for 10 seconds', document.getElementById('goal-form').dispatchEvent(new Event('submit', {cancelable: true})), true");
await waitFor("the hostile memo plan", "!document.getElementById('plan').hidden && document.getElementById('card-memo').textContent.includes('<img src=x')");
seen.hostileText = await js("document.getElementById('card-memo').textContent.includes('<img src=x onerror=alert(1)>') && document.querySelectorAll('#card img, #payments img').length === 0");

// the evil planner and the attack lab
const rules = new Set();
for (let i = 0; i < 25; i++) {
  await click("evil-plan");
  await sleep(30);
  await idle();
  await waitFor("an answer", "!document.getElementById('refusal').hidden || !document.getElementById('plan').hidden");
  const t = await js("document.getElementById('refusal').hidden ? '' : document.getElementById('refusal').textContent");
  const m = t.match(/\b(?:R\d+|B2)\.[a-z_]+/); if (m) rules.add(m[0]);
  await sleep(40);
}
seen.evilRules = [...rules];
await click("attack-all");
await waitFor("all attacks", `document.querySelectorAll('#attacks li.ok, #attacks li.bad').length === ${seen.attacksListed} && /^\\d+ of \\d+ attacks/.test(document.getElementById('attack-summary').textContent)`, 240000);
seen.attackSummary = await text("attack-summary");
seen.attacksBad = await js("document.querySelectorAll('#attacks li.bad').length");
await js("document.getElementById('attacks').scrollIntoView(), true");
await shot("8-attacks");

// a plan of my own: refused by a named rule through the same gate
await js(`document.getElementById('own-json').value = JSON.stringify({actions: [{op: "set_policy", limits: {per_payment_minor: 99999999}}]})`);
await click("own-btn");
await waitFor("the refusal of my own plan", "!document.getElementById('refusal').hidden && /R10\\.hard_gate/.test(document.getElementById('refusal').textContent)");
seen.ownPlanRefusal = await text("refusal");
// a small real chaos run with live counters
await js("document.getElementById('chaos-trials').value = '2', document.querySelectorAll('#chaos-kinds input').forEach(b => { b.checked = true }), true");
await click("chaos-run");
await waitFor("the chaos run to finish", "/trials ran/.test(document.getElementById('chaos-summary').textContent) && !document.getElementById('chaos-run').disabled", 90000);
seen.chaosSummary = await text("chaos-summary");
seen.chaosRows = await js("document.querySelectorAll('#chaos-counters tr').length");
seen.chaosDetails = await js("Array.from(document.querySelectorAll('#chaos-details li')).map(li => li.textContent)");
seen.chaosFailures = await js("document.querySelectorAll('#chaos-failures li').length");
await js("document.getElementById('chaosrun-form').scrollIntoView(), true");
await shot("9-chaos");
seen.undoWording = await js("Array.from(document.querySelectorAll('#payments button, #timeline button')).some(b => /^undo/i.test(b.textContent.trim()))");
seen.unnamed = await js(`Array.from(document.querySelectorAll('button, input, select, textarea, a[href], summary')).filter(n => !n.hidden && n.offsetParent !== null).filter(n => {
  const name = (n.getAttribute('aria-label') || n.textContent || '').trim() || (n.labels && n.labels.length ? n.labels[0].textContent.trim() : '');
  return !name;
}).map(n => n.outerHTML.slice(0, 80))`);
// the scorecard page, from the real result files
seen.problemsMain = problems.slice(); problems.length = 0;
await send("Page.navigate", { url: base + "/scorecard.html" });
await waitFor("the scorecard", "document.readyState === 'complete' && !document.getElementById('body').hidden", 20000);
seen.scorecard = { totals: await text("totals"), mutTotal: await text("mut-total"), run: await text("run"), outside: await js("document.querySelectorAll('#outside li').length"), crash: await text("crash-label"),
  rows: await js("document.querySelectorAll('#checks tr').length"), mutants: await js("document.querySelectorAll('#mutants tr').length"), survivors: await text("survivors") };
seen.scorecardUnnamed = await js(`Array.from(document.querySelectorAll('a[href], button, summary')).filter(n => !(n.getAttribute('aria-label') || n.textContent || '').trim()).length`);
await shot("10-scorecard");
seen.problems = problems.concat(seen.problemsMain);
console.log(JSON.stringify(seen));
ws.close();
process.exit(0);
