// Enough of a document for the interface's modules to run in Node as shipped.
//
// Only what those modules use, and only as far as they rely on it: elements in
// a tree, the properties that mirror attributes, a select that has the value of
// one of its options, events, and which element has the focus. It draws nothing.
// How the page looks is checked in a browser, by hand (docs/testing.md).

const MIRRORED = ["hidden", "disabled", "checked", "open"];

class Text {
  constructor(text) {
    this.own = text;
    this.parent = null;
  }
  get textContent() { return this.own; }
}

export class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.parent = null;
    this.childNodes = [];
    this.attributes = new Map();
    this.listeners = new Map();
    this.dataset = {};
    this.style = {};
    this.changes = []; // what its text was set to, one after another
    for (const name of MIRRORED) this[name] = false;
    const classes = () => this.className.split(" ").filter(Boolean);
    this.className = "";
    this.classList = {
      contains: (name) => classes().includes(name),
      add: (name) => this.classList.toggle(name, true),
      remove: (name) => this.classList.toggle(name, false),
      toggle: (name, on) => {
        this.className = [...classes().filter((each) => each !== name), ...(on ? [name] : [])].join(" ");
      },
    };
  }

  // -- the tree
  get children() { return this.childNodes.filter((node) => node instanceof Element); }
  get firstChild() { return this.childNodes[0] || null; }
  get isConnected() { return this === document.body || Boolean(this.parent && this.parent.isConnected); }
  get textContent() { return this.childNodes.map((node) => node.textContent).join(""); }
  set textContent(text) {
    this.changes.push(text);
    this.replaceChildren(...(text ? [new Text(text)] : []));
  }
  insertBefore(node, before) {
    if (node.parent) node.remove();
    const at = before ? this.childNodes.indexOf(before) : this.childNodes.length;
    this.childNodes.splice(at, 0, node);
    node.parent = this;
  }
  append(...nodes) {
    for (const node of nodes) this.insertBefore(typeof node === "string" ? new Text(node) : node, null);
  }
  replaceChildren(...nodes) {
    for (const node of [...this.childNodes]) node.parent = null;
    this.childNodes = [];
    this.append(...nodes);
  }
  remove() {
    // An element that leaves the page takes the focus with it.
    if (this.contains(document.activeElement)) document.activeElement = document.body;
    this.parent.childNodes = this.parent.childNodes.filter((node) => node !== this);
    this.parent = null;
  }
  contains(other) {
    return Boolean(other) && (other === this || this.contains(other.parent));
  }

  // -- attributes and values
  // Of the radio buttons with one name only one is on.
  get checked() { return Boolean(this.isOn); }
  set checked(on) {
    this.isOn = on;
    if (on && this.getAttribute("type") === "radio") {
      const name = this.getAttribute("name");
      for (const other of all(document.body, (el) => el !== this && el.getAttribute("name") === name)) other.isOn = false;
    }
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (MIRRORED.includes(name)) this[name] = true;
    if (name === "id") this.id = value;
  }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  removeAttribute(name) { this.attributes.delete(name); }
  get options() {
    return all(this, (el) => el.tagName === "OPTION").map((option) => option.getAttribute("value"));
  }
  get value() {
    if (this.tagName !== "SELECT") return this.typed || "";
    return this.options.includes(this.typed) ? this.typed : this.options[0] || "";
  }
  set value(value) { this.typed = String(value); }

  // -- events
  addEventListener(type, listener) {
    this.listeners.set(type, [...(this.listeners.get(type) || []), listener]);
  }
  removeEventListener(type, listener) {
    this.listeners.set(type, (this.listeners.get(type) || []).filter((one) => one !== listener));
  }
  // Nothing is drawn, so nothing has a size.
  getBoundingClientRect() { return { width: 0, height: 0 }; }
  /** True unless a listener has asked for the browser not to do what it does by itself. */
  fire(type, more = {}) {
    let goesOn = true;
    const preventDefault = () => { goesOn = false; };
    for (const listener of this.listeners.get(type) || []) {
      listener({ currentTarget: this, target: this, preventDefault, ...more });
    }
    return goesOn;
  }
  focus() {
    if (!this.isConnected || this.disabled) return;
    const before = document.activeElement;
    document.activeElement = this;
    if (before !== this) before.fire("blur");
  }

  // -- looking for elements, with the few kinds of selector the modules use
  matches(selector) {
    return selector.split(",").some((each) => {
      const [, cls, name, , value] = /^\s*(?:\.([\w-]+)|\[([\w-]+)(="([^"]*)")?\])\s*$/.exec(each);
      if (cls) return this.classList.contains(cls);
      const has = name.startsWith("data-")
        ? this.dataset[name.slice(5).replace(/-(.)/g, (_, letter) => letter.toUpperCase())] ?? null
        : this.getAttribute(name);
      return has !== null && (value === undefined || has === value);
    });
  }
  querySelectorAll(selector) { return all(this, (el) => el.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) { return this.matches(selector) ? this : this.parent && this.parent.closest(selector); }
}

/** Every element below `root` that passes. */
export function all(root, passes) {
  return root.children.flatMap((el) => [...(passes(el) ? [el] : []), ...all(el, passes)]);
}

/** Whether somebody at the page can see it: nothing around it is hidden, or folded. */
export function visible(el) {
  for (let node = el; node && node !== document.body; node = node.parent) {
    if (node.hidden) return false;
    const { parent } = node;
    if (parent && parent.tagName === "DETAILS" && !parent.open && node.tagName !== "SUMMARY") return false;
  }
  return el.isConnected;
}

/** Press a button as an operator does: one that can be seen and is not disabled. */
export function press(label, root = document.body) {
  const [el, ...more] = all(root, (each) => each.tagName === "BUTTON" && visible(each) && each.textContent === label);
  if (!el || more.length) throw new Error((el ? "more than one" : "no") + " button " + JSON.stringify(label));
  if (el.disabled) throw new Error(JSON.stringify(label) + " is disabled");
  el.focus();
  el.fire("click");
  return el;
}

/** Tick, or untick, the box with this id. */
export function tick(id, on = true) {
  const [box] = all(document.body, (el) => el.id === id);
  if (!box || !visible(box) || box.disabled) throw new Error("cannot tick " + id);
  box.focus();
  box.checked = on;
  box.fire("change");
}

/** Pick a radio button. */
export function pick(el) {
  if (!visible(el) || el.disabled) throw new Error("cannot pick " + el.id);
  el.focus();
  el.checked = true;
  el.fire("change");
}

/** Choose this value in a select. */
export function choose(el, value) {
  if (!el.options.includes(value)) throw new Error("no option " + value);
  el.focus();
  el.value = value;
  el.fire("change");
}

globalThis.Node = Element;
globalThis.document = {
  hidden: false,
  addEventListener: (type, listener) => document.body.addEventListener(type, listener),
  removeEventListener: (type, listener) => document.body.removeEventListener(type, listener),
  createElement: (tag) => new Element(tag),
  getElementById: (id) => all(document.body, (el) => el.id === id)[0] || null,
  querySelector: (selector) => document.body.querySelector(selector),
  createTextNode: (text) => new Text(text),
  getSelection: () => null,
  getElementById: (id) => all(document.body, (el) => el.id === id)[0] || null,
};
document.body = new Element("body");
document.activeElement = document.body;
globalThis.history = { replaceState: (_state, _title, url) => { history.url = url; } };
