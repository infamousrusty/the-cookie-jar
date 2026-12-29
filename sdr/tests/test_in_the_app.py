"""What the app of Home Assistant and the platform say twice, and have to say alike."""

from __future__ import annotations

import re

from bench import CONSOLE

from biscuit_bridge import radio_sticks
from cookie_jar_sdr.hardware import rtl2832u


def test_the_app_offers_the_sticks_that_the_platform_can_open():
    assert radio_sticks.PRODUCTS == rtl2832u.USB_IDS


def test_the_names_of_the_pages_are_the_radio_s_own():
    listed = (CONSOLE[1] / "radio.js").read_text("utf-8")
    desk = (CONSOLE[0] / "desk.js").read_text("utf-8")
    start = desk.index("export const PAGES = [")
    pages = re.findall(r'route: "(\w+)", label: "([^"]+)"', desk[start : desk.index("];", start)])
    assert len(pages) > 5
    mine = listed[listed.index("export const RADIO_PAGES = [") :]
    assert re.findall(r'\["(\w+)", "([^"]+)"\],', mine[: mine.index("];")]) == pages
