"""What the interface says is left to set up in Home Assistant, run as shipped.

``ha_setup.py`` names one step; ``setup.js`` has the words and the button for
it. These tests run the real module in Node: every step and every reason the
server can name has words, a restart is asked for once and only on a second
press, and the way into Home Assistant's own dialog leaves the app's frame.
"""

import json

import pytest
from test_webui_confirm_button import run_js

from biscuit_bridge import ha_setup

_IMPORTS = """
import { restarting, setupHint, setupStep } from "./setup.js";
import { ERRORS } from "./ui.js";
"""
# Steps with something to press, and what it says.
_BUTTONS = {
    "restart": "Restart Home Assistant",
    "unload": "Restart Home Assistant",
    "idle": "Show it in Home Assistant",
    "add": "Add your Biscuit",
    "renew": "Take over your Biscuit",
}
_HELPERS = """
const all = (el) => [el, ...(el.children || []).flatMap(all)];
const text = (el) => all(el).map((e) => e.textContent || "").join(" ");
const pressable = (el) => all(el).find((e) => e.tag === "a" || e.tag === "button");
const asked = [];
let answer = { status: 200, body: { restarting: true } };
globalThis.fetch = async (url, options) => {
  asked.push([options.method, url, JSON.parse(options.body)]);
  return new Response(JSON.stringify(answer.body), {
    status: answer.status, headers: { "Content-Type": "application/json" },
  });
};
let refreshed = 0;
const refresh = () => { refreshed += 1; };
const waiting = { step: "restart", loaded: "", installer: "installed", reason: "" };
"""


def _run(tmp_path, script: str) -> None:
    run_js(tmp_path, _HELPERS + script, _IMPORTS)


@pytest.mark.parametrize("installer", ["installed", "updated", "elsewhere", "left", "removed", ""])
@pytest.mark.parametrize(
    "step", ["restart", "unload", "add", "idle", "renew", "differs", "absent", "failed"]
)
def test_every_step_has_words_and_the_way_to_take_it(tmp_path, step, installer):
    setup = {"step": step, "loaded": "1.0.0", "installer": installer, "reason": "no_space"}
    _run(
        tmp_path,
        f"""
        const setup = {json.dumps(setup)};
        const el = setupStep(setup, "1.1.0", refresh);
        const said = text(el);
        assert.ok(said.length > 40, said);
        assert.doesNotMatch(said, /undefined|null|NaN/);
        const button = pressable(el);
        assert.equal(button ? button.textContent : null, {json.dumps(_BUTTONS.get(step))});
        // Elsewhere in the app: the same words, and where the button is.
        const hint = setupHint(setup, "1.1.0");
        assert.ok(said.startsWith(" ") && said.includes(hint.split(" The button for it")[0]));
        assert.equal(hint.includes("under Devices"), Boolean(button));
        """,
    )


def test_two_versions_are_told_apart_by_whether_they_work_together(tmp_path):
    _run(
        tmp_path,
        """
        const said = (step, fits) => setupHint(
          { step, fits, loaded: "1.0.0", installer: "elsewhere", reason: "" }, "1.1.0");
        const theirs = (fits) => said("differs", fits).includes("updated where you installed it.");
        assert.match(said("differs", "older"), /needs a newer one and does not use this one/);
        assert.match(said("differs", "newer"), /still works with this app. Update the app/);
        assert.match(said("differs", "behind"), /not work with an app this old. Update the app/);
        assert.match(said("differs", "yes"), /They work together/);
        const fits = ["older", "yes", "newer", "behind"];
        assert.deepEqual(fits.map(theirs), [true, true, false, false]);
        // Without a list of Biscuits there is no Stop on this page, so it says where one is.
        const stop = /can be stopped in Home Assistant, with the Stop scan button/;
        const stoppable = fits.map((f) => stop.test(said("differs", f)));
        assert.deepEqual(stoppable, [true, false, false, true]);
        for (const step of ["restart", "unload", "failed"]) {
          assert.match(said(step, "older"), /Until then the app does not use the integration/);
          assert.match(said(step, "older"), stop);
          assert.doesNotMatch(said(step, "yes"), /Until then|stopped/);
        }
        """,
    )


def test_every_reason_for_a_failed_installation_has_its_own_words(tmp_path):
    _run(
        tmp_path,
        f"""
        const said = {json.dumps(sorted(ha_setup._REASONS))}.map((reason) =>
          setupHint({{ step: "failed", loaded: "", installer: "failed", reason }}, "1.1.0"));
        assert.equal(new Set(said).size, said.length, said.join("\\n"));
        """,
    )


def test_with_nothing_left_to_do_nothing_is_said(tmp_path):
    _run(
        tmp_path,
        """
        for (const setup of [undefined, null, { step: "ready", loaded: "1.1.0" }, { step: "x" }]) {
          assert.equal(setupStep(setup, "1.1.0", refresh), null);
          assert.equal(setupHint(setup, "1.1.0"), "");
        }
        """,
    )


@pytest.mark.parametrize("step", ["restart", "ready", "differs", "renew"])
def test_a_changed_copy_that_was_kept_is_named_whatever_comes_next(tmp_path, step):
    setup = {"step": step, "loaded": "1.0.0", "installer": "updated", "reason": ""}
    kept = {**setup, "changed": ".the_cookie_jar/changed-2-0a1b2c"}
    _run(
        tmp_path,
        f"""
        const el = setupStep({json.dumps(kept)}, "1.1.0", refresh);
        const said = text(el);
        assert.match(said, /under \\.the_cookie_jar\\/changed-2-0a1b2c\\./);
        assert.match(said, /set the option "Home Assistant integration" to "leave"/);
        assert.match(said, /If Home Assistant has not been restarted since then, it may still run/);
        assert.doesNotMatch(said, /undefined|null/);
        // The step and its button are there as without it.
        const without = setupStep({json.dumps({**setup, "changed": ""})}, "1.1.0", refresh);
        const button = (e) => (e && pressable(e) ? pressable(e).textContent : null);
        assert.equal(button(el), button(without));
        assert.equal(without === null, {json.dumps(step == "ready")});
        """,
    )


def test_a_changed_copy_that_was_taken_away_is_not_called_replaced(tmp_path):
    changed = ".the_cookie_jar/changed-1-0a1b2c"
    setup = {"loaded": "1.0.0", "installer": "removed", "changed": changed}
    _run(
        tmp_path,
        f"""
        for (const step of ["unload", "absent"]) {{
          const said = text(setupStep({{ ...{json.dumps(setup)}, step }}, "1.1.0", refresh));
          assert.match(said, /The changed copy is kept in/);
          assert.doesNotMatch(said, /back in its place|restarted since/);
        }}
        """,
    )


def test_the_restart_is_asked_for_once_on_the_second_press(tmp_path):
    _run(
        tmp_path,
        """
        const button = pressable(setupStep(waiting, "1.1.0", refresh));
        button.click();
        await settle();
        assert.deepEqual(asked, [], "one press restarted Home Assistant");
        button.click(); button.click();
        for (let i = 0; i < 20; i += 1) await settle();
        const [[method, url, body]] = asked;
        assert.equal(method + " " + url, "POST api/control/homeassistant/restart");
        assert.deepEqual(body, { confirm: "restart" });
        assert.equal(asked.length, 1);
        assert.equal(refreshed, 1);
        // Home Assistant has not gone down yet: the step is on its way, not open again.
        assert.ok(restarting());
        const el = setupStep(waiting, "1.1.0", refresh);
        assert.equal(el.children.length, 1);
        assert.equal(pressable(el), undefined);
        assert.equal(setupHint(waiting, "1.1.0"), ERRORS.ha_restarting);
        // It never did: offered again.
        mock.timers.tick(5 * 60 * 1000);
        assert.ok(pressable(setupStep(waiting, "1.1.0", refresh)));
        """,
    )


def test_a_restart_that_worked_is_over_when_the_next_step_comes(tmp_path):
    _run(
        tmp_path,
        """
        const button = pressable(setupStep(waiting, "1.1.0", refresh));
        button.click(); button.click();
        for (let i = 0; i < 20; i += 1) await settle();
        setupHint({ step: "add", loaded: "1.1.0" }, "1.1.0");
        assert.ok(!restarting());
        """,
    )


def test_a_refused_restart_says_why_and_can_be_tried_again(tmp_path):
    _run(
        tmp_path,
        """
        answer = { status: 409, body: { error: "restart_refused" } };
        const el = setupStep(waiting, "1.1.0", refresh);
        const button = pressable(el);
        button.click(); button.click();
        for (let i = 0; i < 20; i += 1) await settle();
        assert.ok(text(el).includes(ERRORS.restart_refused));
        assert.ok(!restarting());
        assert.equal(button.getAttribute("aria-disabled"), null);
        """,
    )


def test_a_lost_answer_is_not_called_a_failure(tmp_path):
    """The restart can take the way back with it: Home Assistant passes it on."""
    _run(
        tmp_path,
        """
        globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
        const el = setupStep(waiting, "1.1.0", refresh);
        const button = pressable(el);
        button.click(); button.click();
        for (let i = 0; i < 20; i += 1) await settle();
        assert.match(text(el), /If Home Assistant is restarting, this page carries on/);
        assert.ok(!restarting());
        """,
    )


def test_home_assistants_dialog_opens_outside_the_apps_frame(tmp_path):
    _run(
        tmp_path,
        """
        for (const step of ["add", "renew"]) {
          const link = pressable(setupStep({ step, loaded: "1.1.0" }, "1.1.0", refresh));
          const to = new URL(link.getAttribute("href"), "https://ha.example/api/ingress/x/");
          assert.equal(to.origin + to.pathname, "https://ha.example/_my_redirect/config_flow_start");
          assert.equal(to.search, "?domain=the_cookie_jar");
          assert.equal(link.getAttribute("target"), "_top");
        }
        const link = pressable(setupStep({ step: "idle", loaded: "1.1.0" }, "1.1.0", refresh));
        assert.equal(link.getAttribute("href"), "/config/integrations/integration/the_cookie_jar");
        assert.equal(link.getAttribute("target"), "_top");
        """,
    )
