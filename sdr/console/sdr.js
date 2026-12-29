// SDR console: sign-in, navigation, and which page is shown.
//
// The rules of the app's interface hold here too. Pages are built with h() of ui.js, from
// text and never from markup, and the Content-Security-Policy would stop anything else.
// Nothing is loaded from anywhere but this platform.

"use strict";

import { button, field, h, menuOpen, once, render, setText, viewHeader } from "./ui.js";
import { Desk, PAGES, askFirst, pageAt } from "./desk.js";
import { errorText } from "./errors.js";
import { toPage } from "./place.js";
import { ask } from "./server.js";

const ROLES = { viewer: "can look", operator: "can use the radios", administrator: "administrator" };
const ACCOUNT = { route: "account", name: "account", label: "My account", view: account };

const nav = document.getElementById("nav");
const menu = document.getElementById("nav-toggle");
const main = document.getElementById("view");
const line = document.getElementById("line");

/** While somebody is signed in. */
let desk = null;
let leave = () => {};
let shown = "";

/** Ask for the password. */
function passwordAgain(asking) {
  const input = h("input", { attrs: { type: "password", autocomplete: "current-password", required: true } });
  return askFirst(asking, {
    title: "Your password again",
    text: "This needs it, because it can let others in. It then holds for five minutes.",
    fields: [field("Password", input)],
    send: () => ask("POST", "/me/proof", { password: input.value }),
    failed: () => input.select(),
  });
}

/** The state of the connection. */
function connected(up, code) {
  setText(line, up ? "Connected" : code === "too_many" ? "Too many open pages. Close one" : "Offline, trying again");
  line.classList.toggle("line-lost", !up);
  line.title = !up && code ? errorText(code) : "";
}

// --- pages ---

function route() {
  const address = location.hash.replace(/^#\/?/, "");
  return address === ACCOUNT.route ? ACCOUNT : pageAt(address) ?? pageAt(PAGES[0].route);
}

function show() {
  if (!desk) return;
  const wanted = route();
  if (wanted.route === shown) return;
  const first = shown === "";
  shown = wanted.route;
  leave();
  const root = h("div");
  render(main, root);
  leave = wanted.view(root, desk) || (() => {});
  navigation(wanted.name);
  closeMenu();
  // A new page is read from its beginning. The first one leaves the focus where the browser has it.
  if (!first && !menuOpen()) main.focus();
  window.scrollTo(0, 0);
}

function navigation(present) {
  const link = ({ route: to, label }) =>
    h("a", { class: "nav-link", text: label, href: toPage(to), attrs: { "aria-current": to === present ? "page" : null } });
  render(nav, h("div", { class: "nav-group" }, [...PAGES, ACCOUNT].map(link)));
  // The console belongs to a radio, and is reached from there.
  if (present === "console") nav.querySelector(".nav-link").setAttribute("aria-current", "true");
}

function closeMenu() {
  nav.classList.remove("open");
  menu.setAttribute("aria-expanded", "false");
}

// --- signing in and out ---

async function signedIn(me) {
  menu.hidden = false;
  setText(line, "Connecting…");
  const mine = new Desk(me, document.getElementById("sound"), {
    line: connected,
    out: () => signedOut("Your sign-in has ended."),
    confirm: passwordAgain,
  });
  desk = mine;
  await mine.start();
  if (desk !== mine) return;
  shown = "";
  show();
}

function signedOut(why = "") {
  desk.end();
  desk = null;
  leave();
  leave = () => {};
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
    let known;
    try {
      known = await ask("POST", "/login", { name: name.value.trim(), password: password.value });
      // Some browsers throw the cookie away without a word (docs/sdr/README.md).
      await ask("GET", "/me").catch((refusal) => {
        if (refusal.code === "not_signed_in") refusal.message = "This browser did not keep the sign-in. Allow cookies for this page, or use another browser.";
        throw refusal;
      });
    } catch (refusal) {
      setText(trouble, refusal.message);
      password.select();
      return;
    }
    await signedIn(known);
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
      await desk.ask("POST", "/me/password", { current: current.value, new: fresh.value });
      for (const each of [current, fresh, again]) each.value = "";
      setText(good, "Changed. Your other sign-ins have ended.");
    } catch (refusal) {
      setText(trouble, refusal.message);
    }
  }));
  const out = button("Sign out", () => once(out, async () => {
    // Otherwise the radios would go on for half a minute, and nobody could have them.
    await desk.controls.stopAll();
    try {
      await ask("POST", "/logout");
    } catch (refusal) {
      // Without an answer the sign-in still holds, and it would be wrong to say otherwise.
      if (refusal.code !== "not_signed_in") return void setText(trouble, refusal.message);
    }
    signedOut();
  }), "secondary");
  render(root, [
    ...viewHeader("My account", desk.me.user.name + ", " + ROLES[desk.me.role]),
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
  await signedIn(await ask("GET", "/me"));
} catch (refusal) {
  signIn(refusal.code === "not_signed_in" ? "" : refusal.message);
}
