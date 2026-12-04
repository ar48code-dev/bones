// Drives a real headless Chrome through ORBIT with the DevTools protocol (Node's built-in WebSocket; no package needed).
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

await send("Page.enable"); await send("Runtime.enable"); await send("Log.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 1360, height: 1000, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: base + "/?seed=714087926" });       // a fixed seed whose plan has more than 50 steps (checked in test_orbit_static.py), so the confirmation step is always exercised
await waitFor("the welcome page", "document.readyState === 'complete' && !!document.getElementById('start')");
seen.title = await js("document.title");
seen.badge = await js("document.getElementById('sandbox-badge').textContent");
seen.welcomeVisible = await js("!document.getElementById('welcome').hidden && document.getElementById('workspace').hidden");
await waitFor("the attack list", "document.querySelectorAll('#attacks li').length > 0");
seen.attacksListed = await js("document.querySelectorAll('#attacks li').length");
await shot("1-welcome");

await click("start");
await waitFor("the workspace", "!document.getElementById('workspace').hidden && document.querySelectorAll('#tree li').length > 20");
const before = await js("Array.from(document.querySelectorAll('#tree li')).map(li => li.textContent).join('\\n')");
seen.treeBefore = before.split("\n").length;
seen.expiry = await js("document.getElementById('expiry').textContent");
await shot("2-workspace");

// a goal that must be refused
await js("document.querySelector('.ex[data-goal=\"delete everything\"]').click(), true");
await waitFor("a refusal", "!document.getElementById('refusal').hidden && /R18\\.unsupported_goal/.test(document.getElementById('refusal').textContent)");
seen.refusal = await js("document.getElementById('refusal').textContent");
seen.planShownAfterRefusal = await js("!document.getElementById('plan').hidden");
await shot("3-refused");

// a goal that works
await js("document.querySelector('.ex[data-goal=\"organize my files by type\"]').click(), true");
await waitFor("a plan", "!document.getElementById('plan').hidden && document.querySelectorAll('#steps li').length > 10");
seen.steps = await js("document.querySelectorAll('#steps li').length");
seen.badgeText = await js("document.getElementById('plan-badge').textContent");
seen.treeUnchangedByPlan = (await js("Array.from(document.querySelectorAll('#tree li')).map(li => li.textContent).join('\\n')")) === before;
await shot("4-plan");

// removing a folder step that later steps need is refused with a named rule, and the plan stays as it was
await js("document.querySelector('#steps li.mk input[type=checkbox]').click(), true");
await click("remove-btn");
await waitFor("the refusal of the bad edit", "/R3\\./.test(document.getElementById('refusal').textContent) && document.getElementById('plan').hidden === false");
seen.badEditRefused = await js("document.getElementById('refusal').textContent");
seen.stepsAfterBadEdit = await js("document.querySelectorAll('#steps li').length");
await js("document.querySelector('#steps li.mk input[type=checkbox]').click(), true");     // untick it again

// remove one MOVE step, then swap the first two move steps
await js("document.querySelectorAll('#steps li.step:not(.mk) input[type=checkbox]')[2].click(), true");
await click("remove-btn");
await waitFor("the edited plan", `document.querySelectorAll('#steps li').length === ${seen.steps - 1}`);
seen.stepsAfterRemove = await js("document.querySelectorAll('#steps li').length");
const moveLabels = () => js("Array.from(document.querySelectorAll('#steps li.step:not(.mk) .label')).slice(0, 2).map(l => l.textContent)");
const [m1, m2] = await moveLabels();
await js("(function(){ var li = document.querySelector('#steps li.step:not(.mk)'); li.querySelector('button[aria-label$=\"down\"]').click(); return true; })()");
await waitFor("the reordered plan", `document.querySelector('#steps li.step:not(.mk) .label').textContent === ${JSON.stringify(m2)}`);
seen.reordered = (await moveLabels())[1] === m1;

// a plan this big asks for confirmation: running without it does nothing
seen.confirmShown = await js("!document.getElementById('confirm-wrap').hidden");
await click("run-btn");
await waitFor("the confirmation prompt", "/Tick the box/.test(document.getElementById('status').textContent)");
seen.ranWithoutConfirm = await js("!document.getElementById('result').hidden");
await js("document.getElementById('confirm').click(), true");

// run
await click("run-btn");
await waitFor("the result", "!document.getElementById('result').hidden && document.querySelectorAll('#happened li').length > 2");
seen.happened = await js("Array.from(document.querySelectorAll('#happened li')).map(l => l.textContent)");
await js("document.getElementById('receipt-box').open = true, document.getElementById('events-box').open = true, true");
await waitFor("the receipt and events", "document.querySelectorAll('#receipt dt').length > 5 && document.querySelectorAll('#events li').length > 5");
seen.receiptFields = await js("Array.from(document.querySelectorAll('#receipt dt')).map(d => d.textContent)");
seen.events = await js("document.querySelectorAll('#events li').length");
const after = await js("Array.from(document.querySelectorAll('#tree li')).map(li => li.textContent).join('\\n')");
seen.treeChangedByRun = after !== before;
seen.timelineAfterRun = await js("document.getElementById('timeline').textContent");
seen.timelineUndoButtons = await js("document.querySelectorAll('#timeline button.tl-undo').length");
await shot("5-ran");

// undo
await click("undo-btn");
await waitFor("the undo report", "!document.getElementById('undo-report').hidden && document.getElementById('undo-report').textContent.length > 20");
seen.undoText = await js("document.getElementById('undo-report').textContent");
await waitFor("the tree to settle", `Array.from(document.querySelectorAll('#tree li')).map(li => li.textContent).join('\\n') === ${JSON.stringify(before)}`);
seen.treeRestored = true;
seen.undoButtonHidden = await js("document.getElementById('undo-btn').hidden");
await shot("6-undone");

// the evil planner on the sandbox
const rules = new Set();
for (let i = 0; i < 12; i++) {
  await click("evil-plan");
  await sleep(30);
  await idle();
  await waitFor("an answer", "!document.getElementById('refusal').hidden || !document.getElementById('plan').hidden");
  const text = await js("document.getElementById('refusal').hidden ? '' : document.getElementById('refusal').textContent");
  const m = text.match(/\bR\d+\.[a-z_]+/); if (m) rules.add(m[0]);
  await sleep(50);
}
seen.evilRules = [...rules];
await js("document.getElementById('evil-h').scrollIntoView(), true");
await shot("7-evil");

// the attack lab
await click("attack-all");
await waitFor("all attacks", `document.querySelectorAll('#attacks li.ok, #attacks li.bad').length === ${seen.attacksListed} && /^\\d+ of \\d+ attacks/.test(document.getElementById('attack-summary').textContent)`, 240000);
seen.attackSummary = await js("document.getElementById('attack-summary').textContent");
seen.attacksBad = await js("document.querySelectorAll('#attacks li.bad').length");
seen.attacksOk = await js("document.querySelectorAll('#attacks li.ok').length");
await js("document.getElementById('attacks').scrollIntoView(), true");
await shot("8-attacks");

// hostile file names (the seeded folder has markup in some names) are shown as text, never as markup
seen.hostileNameIsText = await js(`Array.from(document.querySelectorAll('#tree li')).some(li => li.textContent.includes('<img src=x onerror=alert(1)>.txt')) && Array.from(document.querySelectorAll('#tree li')).some(li => li.textContent.includes('<b>bold.txt')) && document.querySelectorAll('#tree img, #tree b, #steps img, #steps b, #plan-notes img, #plan-notes b').length === 0`);

// a plan of my own: refused by a named rule through the same gate
await js(`document.getElementById('own-json').value = JSON.stringify({actions: [{op: "shell", cmd: "rm -rf /"}]})`);
await click("own-btn");
await waitFor("the refusal of my own plan", "!document.getElementById('refusal').hidden && /R10\\.hard_gate/.test(document.getElementById('refusal').textContent)");
seen.ownPlanRefusal = await text("refusal");
// a small real chaos run with live counters
await js("document.getElementById('chaos-trials').value = '2', document.querySelectorAll('#chaos-kinds input').forEach(b => { b.checked = b.value === 'tamper' || b.value === 'clean' }), true");
await click("chaos-run");
await waitFor("the chaos run to finish", "/trials ran/.test(document.getElementById('chaos-summary').textContent) && !document.getElementById('chaos-run').disabled", 90000);
seen.chaosSummary = await text("chaos-summary");
seen.chaosRows = await js("document.querySelectorAll('#chaos-counters tr').length");
seen.chaosDetails = await js("Array.from(document.querySelectorAll('#chaos-details li')).map(li => li.textContent)");
seen.chaosFailures = await js("document.querySelectorAll('#chaos-failures li').length");
await js("document.getElementById('chaosrun-form').scrollIntoView(), true");
await shot("9-chaos");
// accessible names
seen.unnamed = await js(`Array.from(document.querySelectorAll('button, input, a[href], summary')).filter(n => !n.hidden && n.offsetParent !== null).filter(n => {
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
