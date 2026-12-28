// SDR console: notices that an administrator reads and accepts for the whole platform. The
// texts come from the platform, so that what is accepted is what it says.

"use strict";

import { button, collapsible, confirmButton, h, once, render, setText } from "./ui.js";
import { sheet, why } from "./controls.js";
import { formatMoment } from "./scanning.js";

const paragraphs = ({ text }) => text.map((one) => h("p", { text: one }));

/** Read a notice, and accept it or not. `done` runs after it was accepted. */
export async function readNotice(app, name, done, back) {
  const { notices } = await app.ask("GET", "/notices");
  const notice = notices.find((one) => one.name === name);
  const dialog = sheet(notice.title, paragraphs(notice), "I accept this for the platform", async () => {
    await app.prove(() => app.ask("PUT", "/notices/" + name, { version: notice.version }));
    done();
  }, back);
  dialog.classList.add("wide");
  return dialog;
}

/** A card that says who has accepted what, for the page about band plans. */
export class Notices {
  constructor(app) {
    this.app = app;
    this.list = h("div");
    this.trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    this.card = h("section", { class: "card" }, [
      h("h2", { class: "card-title", text: "Notices", attrs: { tabindex: "-1" } }), this.trouble, this.list,
    ]);
    this.read();
  }

  /** Get them anew. `pressed` names the one whose button was pressed and is replaced. */
  async read(pressed = "") {
    try {
      const { notices } = await this.app.ask("GET", "/notices");
      render(this.list, notices.map((notice) => this.row(notice)));
    } catch (refusal) {
      setText(this.trouble, why(refusal));
    }
    if (pressed && document.activeElement === document.body) this.button(pressed)?.focus();
  }

  button(name) {
    return this.list.querySelector(`[data-notice="${name}"] button`);
  }

  row(notice) {
    const { name, title, accepted } = notice;
    const attempt = async (work) => {
      setText(this.trouble, "");
      try {
        await work();
      } catch (refusal) {
        setText(this.trouble, why(refusal));
      }
    };
    if (!accepted) {
      const read = button("Read and accept", () => once(read, () => attempt(async () => {
        this.dialog = await readNotice(this.app, name, () => this.read(), () => this.button(name));
      })));
      return h("div", { class: "row spread", attrs: { "data-notice": name } }, [
        h("p", { text: title + ": nobody has accepted this, so it is off." }), read,
      ]);
    }
    const back = confirmButton("Take it back", "Take it back and end it", () => attempt(async () => {
      try {
        await this.app.ask("DELETE", "/notices/" + name);
      } finally {
        await this.read(name);
      }
    }), "danger");
    return h("div", { attrs: { "data-notice": name } }, [
      h("div", { class: "row spread" }, [h("p", { text: title + ": accepted by " + accepted.user_name + ", " + formatMoment(accepted.at) }), back]),
      collapsible("What it says", h("div", {}, paragraphs(notice))),
    ]);
  }
}
