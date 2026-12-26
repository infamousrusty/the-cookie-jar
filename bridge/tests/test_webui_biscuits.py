"""The words for what a Biscuit is doing, run as shipped (biscuits.js)."""

from __future__ import annotations

from test_webui_confirm_button import run_js


def test_what_is_not_known_is_not_called_idle(tmp_path):
    run_js(
        tmp_path,
        """
        const states = ["idle", "scan_all", "", undefined, null];
        assert.deepEqual(states.map((s) => [scanLabel(s), isScanning(s)]), [
          ["idle", false], ["running scan_all", true],
          ["not known", false], ["not known", false], ["not known", false],
        ]);
        """,
        'import { isScanning, scanLabel } from "./biscuits.js";',
    )
