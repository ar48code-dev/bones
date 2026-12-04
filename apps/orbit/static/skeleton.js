"use strict";
/* The skeleton page. It shows what /api/skeleton returns, which is docs/skeleton.json: a report written by reading the code (bones/skeleton.py). It computes no
   result of its own and builds no markup: every value goes on the page as text. */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  function el(tag, props, kids) { var n = document.createElement(tag); Object.keys(props || {}).forEach(function (k) { if (k === "text") n.textContent = props[k]; else if (k === "class") n.className = props[k]; else n.setAttribute(k, props[k]); }); (kids || []).forEach(function (kid) { n.appendChild(typeof kid === "string" ? document.createTextNode(kid) : kid); }); return n; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function n(v) { return Number(v).toLocaleString("en-US"); }
  function names(list) { return list.map(function (m) { return m.replace(/^bones\./, ""); }).join(", "); }
  async function main() {
    var res = await fetch("/api/skeleton", { credentials: "same-origin" });
    if (res.status === 401) { await fetch("/api/auth", { method: "POST", credentials: "same-origin" }); res = await fetch("/api/skeleton", { credentials: "same-origin" }); }
    var d = await res.json();
    if (!res.ok) { $("error").textContent = "No skeleton report in this build: " + (d.message || res.status); $("error").hidden = false; return; }
    var s = d.skeleton;
    $("sk-line").textContent = "bones/ holds " + n(s.python_files) + " Python files, " + n(s.modules.length) + " modules and " + n(s.lines) + " lines. Neither app copies any of it: both import it.";
    $("sk-unused").textContent = s.unused_by_both.length ? "Not needed by either app (the proof tools and the MCP verifier use them): " + names(s.unused_by_both) + "." : "Every skeleton module is needed by at least one app.";
    var body = $("apps"); clear(body);
    d.apps.forEach(function (a) {
      body.appendChild(el("tr", {}, [a.name, a.folder, n(a.lines) + " lines in " + n(a.python_files) + " files", n(a.bones_modules_direct.length) + " modules", n(a.bones_modules.length) + " modules", n(a.skeleton_lines_used) + " lines", a.controls.length ? a.controls.join(", ") : "none"].map(function (x) { return el("td", { text: x }); })));
    });
    $("shared-line").textContent = d.shared_direct.length + " modules are imported by the own code of BOTH apps:";
    var sh = $("shared"); clear(sh); sh.appendChild(el("li", { text: names(d.shared_direct) }));
    var only = $("only"); clear(only);
    d.apps.forEach(function (a) { only.appendChild(el("p", { text: a.name + " alone imports " + d.only_direct[a.folder].length + ": " + (d.only_direct[a.folder].length ? names(d.only_direct[a.folder]) : "nothing") + "." })); });
    var r = $("rules"); clear(r);
    r.appendChild(el("li", { text: "bones/ imports no app: " + (d.rules.bones_imports_no_app ? "true" : "FALSE, this is a defect") }));
    r.appendChild(el("li", { text: "the apps import each other: " + (d.rules.apps_import_each_other ? "TRUE, this is a defect" : "false") }));
    $("method").textContent = d.method; $("cmd").textContent = d.command;
    $("body").hidden = false; $("status").textContent = "Skeleton report loaded.";
  }
  document.addEventListener("DOMContentLoaded", function () { main().catch(function () { $("error").textContent = "Could not load the skeleton report."; $("error").hidden = false; }); });
})();
