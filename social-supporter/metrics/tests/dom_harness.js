// Runs the dashboard's inline script against a tiny fake DOM and prints what it rendered as JSON.
//   node dom_harness.js SCRIPT.js WWW_DIR [HASH] [NAME_THAT_ANSWERS_500,...] [NAME_THAT_NEVER_ANSWERS,...]
// fetch() serves the files of WWW_DIR (404 when missing). A name that never answers only settles when
// its request is aborted; the script's timeouts fire after 10 ms at most, and a "visibilitychange"
// after 50 ms asks for a second refresh. "fetches" in the output counts the fetch() calls. There is no innerHTML in this DOM, so
// anything the script shows must have gone in as text nodes or elements.
"use strict";
const fs = require("fs"), path = require("path"), vm = require("vm");
const [scriptFile, wwwDir, hash = "", broken = "", stalled = ""] = process.argv.slice(2);
let fetches = 0;
const listeners = {};

class FakeNode {
  constructor(tag, text) {
    Object.assign(this, {tag, text, kids: [], className: "", hidden: false, attrs: {}});
  }
  appendChild(kid) { this.kids.push(kid); return kid; }
  replaceChildren(...kids) { this.kids = kids; }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  get textContent() { return this.tag === "#text" ? this.text : this.kids.map(kid => kid.textContent).join(""); }
  set textContent(value) { this.kids = [new FakeNode("#text", String(value))]; }
}

const ids = {};
for (const id of ["updated", "age", "note", "tabs", "tab-metrics", "tab-projects", "metrics", "projects"]) ids[id] = new FakeNode("div");
ids.updated.attrs["data-utc"] = "2027-01-02T10:05:00Z";
ids.metrics.textContent = "server-rendered metrics";
ids.tabs.hidden = true;

const sandbox = {
  document: {
    hidden: false,
    createElement: tag => new FakeNode(tag),
    createTextNode: text => new FakeNode("#text", text),
    getElementById: id => ids[id],
    addEventListener(type, listener) { listeners[type] = listener; },
  },
  window: {addEventListener() {}},
  location: {hash},
  setInterval: () => 1,
  clearInterval() {},
  AbortController,
  setTimeout: (callback, ms) => setTimeout(callback, Math.min(ms, 10)),
  clearTimeout,
  fetch: (name, options = {}) => {
    fetches++;
    const file = path.join(wwwDir, name);
    if (stalled.split(",").includes(name)) {
      return new Promise((resolve, reject) => {
        if (options.signal) options.signal.addEventListener("abort", () => reject(new Error("The operation was aborted")));
      });
    }
    if (broken.split(",").includes(name)) return Promise.resolve({status: 500, ok: false});
    if (!fs.existsSync(file)) return Promise.resolve({status: 404, ok: false});
    const body = fs.readFileSync(file, "utf8");
    return Promise.resolve({status: 200, ok: true, json: async () => JSON.parse(body), text: async () => body});
  },
};
vm.runInNewContext(fs.readFileSync(scriptFile, "utf8"), sandbox);
setTimeout(() => listeners.visibilitychange(), 50);  // the tab is shown again: refresh at once

function walk(node, visit) {
  visit(node);
  node.kids.forEach(kid => walk(kid, visit));
}
setTimeout(() => {
  const out = {};
  for (const [id, node] of Object.entries(ids)) {
    const tags = new Set(), links = [], classes = new Set();
    walk(node, item => {
      if (item.tag !== "#text") tags.add(item.tag);
      if (item.href) links.push([item.textContent, item.href]);
      item.className.split(" ").filter(Boolean).forEach(name => classes.add(name));
    });
    out[id] = {text: node.textContent, hidden: node.hidden, tags: [...tags].sort(), links, classes: [...classes].sort()};
  }
  out.fetches = fetches;
  console.log(JSON.stringify(out));
}, 150);
