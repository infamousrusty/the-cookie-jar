// SDR console: sign-in, navigation, and which page is shown.
//
// The rules of the app's interface hold here too. Pages are built with h() of ui.js, from
// text and never from markup, and the Content-Security-Policy would stop anything else.
// Nothing is loaded from anywhere but this platform.

"use strict";

import { button, field, h, menuOpen, once, render, setText, viewHeader } from "./ui.js";
import { activity } from "./activity.js";
import { bands } from "./bands.js";
import { bookmarks } from "./bookmarks.js";
import { hardware } from "./hardware.js";
import { live } from "./live.js";
import { Controls } from "./radio.js";
import { receivers } from "./receivers.js";
import { scanner } from "./scanner.js";
import { Sound } from "./sound.js";
import { errorText } from "./errors.js";
import { Refused, ask } from "./server.js";
import { Stream } from "./stream.js";

const PAGES = [
  { route: "receivers", label: "Receivers", view: receivers },
  { route: "scanner", label: "Scanner", view: scanner },
  { route: "activity", label: "Activity", view: activity },
  { route: "bookmarks", label: "Bookmarks", view: bookmarks },
  { route: "bands", label: "Band plans", view: bands },
  { route: "hardware", label: "Hardware", view: hardware },
  { route: "account", label: "My account", view: account },
];
const ROLES = { viewer: "can look", operator: "can use the radios", administrator: "administrator" };

const nav = document.getElementById("nav");
const menu = document.getElementById("nav-toggle");
const main = document.getElementById("view");
const line = document.getElementById("line");

let me = null;
let nodes = new Map();
let leave = () => {};
let shown = "";
/** So many sign-ins have ended on this page. */
let ended = 0;
let controls = null;
let sound = null;
/** The question for the password, while it is open. */
let proof = null;

/** Whether the person of this page is still signed in. In doubt they are. */
async function stillSignedIn() {
  let now;
  try {
    now = await ask("GET", "/me");
  } catch (refusal) {
    return refusal.code !== "not_signed_in";
  }
  // Somebody has signed in as another person in another tab, or got another role. What is
  // on this page is not theirs.
  if (me && (now.user.user_id !== me.user.user_id || now.role !== me.role)) location.reload();
  return true;
}

const stream = new Stream(location.origin.replace(/^http/, "ws") + "/api/v1/stream", stillSignedIn);

/** What each page gets. */
const app = {
  stream,
  get me() {
    return me;
  },
  /** What this tab does with a radio. */
  control: (id) => controls.of(id),
  /** What is heard, whatever page is open. */
  get sound() {
    return sound;
  },
  /** Every request of a page goes through here, so that the end of a sign-in is noticed at once.
   * What is left of a page after that does nothing more: in another tab somebody else may have
   * signed in, and it would be done in their name. */
  async ask(method, path, body, patience) {
    const before = ended;
    if (!me) throw new Refused("not_signed_in");
    try {
      const answer = await ask(method, path, body, patience);
      if (ended !== before) throw new Refused("not_signed_in");
      return answer;
    } catch (refusal) {
      if (refusal.code === "not_signed_in" && ended === before) signedOut("Your sign-in has ended.");
      throw refusal;
    }
  },
  /** The name of a machine. */
  node: (id) => nodes.get(id) || "",
  setNodes(list) {
    nodes = new Map(list.map((node) => [node.node_id, node.name]));
  },
  /** Do something that needs the password again, and ask for it only if it does. */
  async prove(work) {
    try {
      return await work();
    } catch (refusal) {
      if (refusal.code !== "password_needed") throw refusal;
    }
    await passwordAgain();
    return work();
  },
};

/** Ask for the password. Ends once it was right, and throws if the person thinks better of it. */
function passwordAgain() {
  return new Promise((resolve, reject) => {
    const input = h("input", { attrs: { type: "password", autocomplete: "current-password", required: true } });
    const trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    const ok = button("Go on", () => once(ok, send));
    const dialog = h("dialog", { class: "card proof", attrs: { "aria-labelledby": "proof-title" } }, [
      h("h2", { class: "card-title", id: "proof-title", text: "Your password again" }),
      h("p", { class: "muted", text: "This needs it, because it can let others in. It then holds for five minutes." }),
      field("Password", input),
      trouble,
      h("div", { class: "row" }, [ok, button("Cancel", () => dialog.close(), "secondary")]),
    ]);
    let done = false;
    const send = async () => {
      try {
        const known = await ask("POST", "/me/proof", { password: input.value });
        if (!me) return;
        me = known;
        done = true;
        dialog.close();
      } catch (refusal) {
        setText(trouble, refusal.message);
        input.select();
      }
    };
    input.addEventListener("keydown", (event) => event.key === "Enter" && once(ok, send));
    dialog.addEventListener("close", () => {
      proof = null;
      dialog.remove();
      if (done) resolve();
      else reject(new Refused("password_needed"));
    });
    proof = dialog;
    document.body.append(dialog);
    dialog.showModal();
  });
}

// --- pages ---

function route() {
  const [name = "", id = "", more = ""] = location.hash.replace(/^#\/?/, "").split("/");
  if (name === "console" && /^d_[0-9A-Z]{26}$/.test(id)) {
    // A bookmark, or a frequency in hertz.
    const wanted = /^(b_[0-9A-Z]{26}|\d{1,12})$/.test(more) ? more : "";
    return { route: "console/" + id + "/" + wanted, name, view: (root) => live(root, app, id, wanted) };
  }
  if (name === "activity" && /^j_[0-9A-Z]{26}$/.test(id)) {
    return { route: "activity/" + id, name, view: (root) => activity(root, app, id) };
  }
  const page = PAGES.find((one) => one.route === name) || PAGES[0];
  return { route: page.route, name: page.route, view: (root) => page.view(root, app) };
}

function show() {
  if (!me) return;
  const wanted = route();
  if (wanted.route === shown) return;
  const first = shown === "";
  shown = wanted.route;
  leave();
  const root = h("div");
  render(main, root);
  leave = wanted.view(root) || (() => {});
  navigation(wanted.name);
  closeMenu();
  // A new page is read from its beginning. The first one leaves the focus where the browser has it.
  if (!first && !menuOpen()) main.focus();
  window.scrollTo(0, 0);
}

function navigation(present) {
  const link = ({ route: to, label }) =>
    h("a", { class: "nav-link", text: label, href: "#/" + to, attrs: { "aria-current": to === present ? "page" : null } });
  render(nav, h("div", { class: "nav-group" }, PAGES.map(link)));
  // The console belongs to a radio, and is reached from there.
  if (present === "console") nav.querySelector(".nav-link").setAttribute("aria-current", "true");
}

function closeMenu() {
  nav.classList.remove("open");
  menu.setAttribute("aria-expanded", "false");
}

// --- signing in and out ---

async function signedIn() {
  menu.hidden = false;
  setText(line, "Connecting…");
  try {
    app.setNodes((await app.ask("GET", "/nodes")).nodes);
  } catch {
    // The names are missing then, and nothing else.
  }
  if (!me) return;
  controls = new Controls({ read: (id) => stream.radios.get(id), me: () => me, ask: app.ask });
  sound = new Sound(app, document.getElementById("sound"));
  stream.start();
  shown = "";
  show();
}

function signedOut(why = "") {
  me = null;
  ended += 1;
  proof?.close();
  stream.stop();
  leave();
  leave = () => {};
  controls?.end();
  controls = null;
  sound?.end();
  sound = null;
  shown = "";
  menu.hidden = true;
  closeMenu();
  render(nav, []);
  setText(line, "");
  signIn(why);
}

function signIn(why) {
  const name = h("input", { attrs: { type: "text", name: "username", autocomplete: "username", autocapitalize: "none", spellcheck: "false", maxlength: 80 } });
  const password = h("input", { attrs: { type: "password", name: "password", autocomplete: "current-password", maxlength: 256 } });
  const trouble = h("p", { class: "form-message", attrs: { role: "alert" }, text: why });
  const send = async () => {
    setText(trouble, "");
    try {
      const known = await ask("POST", "/login", { name: name.value.trim(), password: password.value });
      // Some browsers throw the cookie away without a word (docs/sdr/README.md).
      await ask("GET", "/me").catch((refusal) => {
        if (refusal.code === "not_signed_in") refusal.message = "This browser did not keep the sign-in. Allow cookies for this page, or use another browser.";
        throw refusal;
      });
      me = known;
    } catch (refusal) {
      setText(trouble, refusal.message);
      password.select();
      return;
    }
    await signedIn();
  };
  const go = h("button", { class: "btn", text: "Sign in", attrs: { type: "submit" } });
  const form = h("form", { class: "card sign-in", attrs: { "aria-labelledby": "sign-in-title" } }, [
    h("h1", { class: "card-title", id: "sign-in-title", text: "Sign in" }),
    field("Name", name),
    field("Password", password),
    trouble,
    h("div", { class: "row" }, [go]),
    h("p", { class: "muted", text: "The first administrator is made on the machine itself, with: sdrctl administrator NAME" }),
  ]);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    once(go, send);
  });
  render(main, form);
  name.focus();
}

function account(root) {
  const input = (autocomplete) => h("input", { attrs: { type: "password", autocomplete, maxlength: 256 } });
  const [current, fresh, again] = [input("current-password"), input("new-password"), input("new-password")];
  const trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
  const good = h("p", { class: "muted", attrs: { role: "status" } });
  const change = button("Change the password", () => once(change, async () => {
    setText(trouble, "");
    setText(good, "");
    if (fresh.value !== again.value) return void setText(trouble, "The two new passwords are not the same.");
    try {
      await app.ask("POST", "/me/password", { current: current.value, new: fresh.value });
      for (const each of [current, fresh, again]) each.value = "";
      setText(good, "Changed. Your other sign-ins have ended.");
    } catch (refusal) {
      setText(trouble, refusal.message);
    }
  }));
  const out = button("Sign out", () => once(out, async () => {
    // Otherwise the radios would go on for half a minute, and nobody could have them.
    await controls.stopAll();
    try {
      await ask("POST", "/logout");
    } catch (refusal) {
      // Without an answer the sign-in still holds, and it would be wrong to say otherwise.
      if (refusal.code !== "not_signed_in") return void setText(trouble, refusal.message);
    }
    signedOut();
  }), "secondary");
  render(root, [
    ...viewHeader("My account", me.user.name + ", " + ROLES[me.role]),
    h("section", { class: "card account" }, [
      h("h2", { class: "card-title", text: "Password" }),
      field("Present password", current),
      field("New password, 15 characters or more", fresh),
      field("New password again", again),
      trouble,
      good,
      h("div", { class: "row" }, [change]),
    ]),
    h("div", { class: "row" }, [out]),
  ]);
}

// --- the start ---

stream.on.line = (code) => {
  setText(line, stream.up ? "Connected" : code === "too_many" ? "Too many open pages. Close one" : "Offline, trying again");
  line.classList.toggle("line-lost", !stream.up);
  line.title = !stream.up && code ? errorText(code) : "";
  sound?.follow();
};
stream.on.sound = (frame) => sound?.heard(frame);
stream.on.silent = (message) => sound?.told(message);
stream.on.unheard = (message) => sound?.refused(message);
stream.on.out = () => signedOut("Your sign-in has ended.");
// A browser lets a page behind others run its timers once a minute only. What comes over
// the line wakes it all the same.
stream.on.beat = () => {
  controls?.keep();
  sound?.follow();
};
setInterval(() => controls?.keep(), 2000);
// Whoever comes back to this page can be somebody else by now.
window.addEventListener("focus", () => me && stillSignedIn().then((still) => still || !me || signedOut("Your sign-in has ended.")));
document.querySelector(".skip-link").addEventListener("click", (event) => {
  // The address belongs to the pages, and this is none.
  event.preventDefault();
  main.focus();
  main.scrollIntoView();
});
nav.addEventListener("click", (event) => event.target.closest("a") && closeMenu());
window.addEventListener("hashchange", show);
menu.addEventListener("click", () => {
  const open = nav.classList.toggle("open");
  menu.setAttribute("aria-expanded", String(open));
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && menuOpen()) {
    closeMenu();
    menu.focus();
  }
});

try {
  me = await ask("GET", "/me");
  await signedIn();
} catch (refusal) {
  signIn(refusal.code === "not_signed_in" ? "" : refusal.message);
}
