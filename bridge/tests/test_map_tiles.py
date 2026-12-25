"""The map's tile server setting (``map_tiles.py``) and what it changes in the UI.

No tiles unless the operator names a server; a named one is checked strictly,
because its origin goes into the Content-Security-Policy and its template is
the base of every tile URL; one that fails is not used and the map says why.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from biscuit_bridge.config import load
from biscuit_bridge.map_tiles import (
    MapSettings,
    TileServerError,
    map_settings,
    parse_tile_server,
)

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import biscuit_bridge.webui_app as webui_app  # noqa: E402
from biscuit_bridge.access import REMOTE_USER_GROUPS_HEADER  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402

_MAP_JS = Path(webui_app.__file__).parent / "static" / "map.js"


@pytest.mark.parametrize(
    ("template", "origin"),
    [
        ("https://tiles.example.org/{z}/{x}/{y}.png", "https://tiles.example.org"),
        ("https://Tiles.Example.org:8443/a/{z}/{x}/{y}@2x.png", "https://tiles.example.org:8443"),
        ("https://t.example/tile?z={z}&x={x}&y={y}&key=abc", "https://t.example"),
        ("http://192.168.1.5:8080/styles/basic/{z}/{x}/{y}.png", "http://192.168.1.5:8080"),
        ("http://127.0.0.1/{z}/{x}/{y}.png", "http://127.0.0.1"),
        ("http://[::1]:8080/{z}/{x}/{y}.png", "http://[::1]:8080"),
        ("http://10.0.0.2/{y}/{x}/{z}", "http://10.0.0.2"),
        ("https://t.example/{z}/{x}/{y}{r}.png", "https://t.example"),
        ("https://t.example/tile?z={z}&x={x}&y={y}&scale={r}", "https://t.example"),
    ],
)
def test_a_usable_template_gives_one_origin(template, origin):
    server = parse_tile_server(template, "  © Someone  ")
    assert server.origin == origin
    assert server.template == template
    assert server.attribution == "© Someone"


@pytest.mark.parametrize(
    ("template", "code"),
    [
        ("", "tile_url_length"),
        ("https://t.example/" + "a" * 512 + "/{z}/{x}/{y}", "tile_url_length"),
        (5, "tile_url_length"),
        ("https://t.example/{z}/{x}/{y} ", "tile_url_characters"),
        ("https://t.example/{z}/{x}/{y}\n", "tile_url_characters"),
        ("https://tïles.example/{z}/{x}/{y}", "tile_url_characters"),
        ("https://t.example/{z}/{x}/{y};script-src *", "tile_url_characters"),
        ("https://t.example/{z}/{x}", "tile_url_placeholders"),
        ("https://t.example/{z}/{z}/{x}/{y}", "tile_url_placeholders"),
        ("https://t.example/{z}/{x}/{y}/{s}", "tile_url_placeholders"),
        ("https://t.example/{z}/{x}/{y}{r}{r}.png", "tile_url_placeholders"),
        ("https://t{r}.example/{z}/{x}/{y}.png", "tile_url_placeholders"),
        ("https://t.example:8443{r}/{z}/{x}/{y}.png", "tile_url_placeholders"),
        ("https://t.example/{z}/{x}/{y}{{r}}.png", "tile_url_placeholders"),
        ("https://{z}.t.example/{x}/{y}", "tile_url_placeholders"),
        ("https://t.example:99999/{z}/{x}/{y}", "tile_url_invalid"),
        ("https://user:pw@t.example/{z}/{x}/{y}", "tile_url_credentials"),
        ("https://t.example/{z}/{x}/{y}#top", "tile_url_fragment"),
        ("https://t_example/{z}/{x}/{y}", "tile_url_host"),
        ("https:///{z}/{x}/{y}", "tile_url_host"),
        ("http://[::1%25lo]/{z}/{x}/{y}", "tile_url_host"),
        ("http://[::1%;sandbox;]/{z}/{x}/{y}", "tile_url_host"),
        ("http://tiles.example.org/{z}/{x}/{y}", "tile_url_plain_http"),
        ("http://8.8.8.8/{z}/{x}/{y}", "tile_url_plain_http"),
        ("http://169.254.169.254/{z}/{x}/{y}", "tile_url_plain_http"),
        ("ftp://t.example/{z}/{x}/{y}", "tile_url_scheme"),
        ("javascript://t.example/{z}/{x}/{y}", "tile_url_scheme"),
        ("data://t.example/{z}/{x}/{y}", "tile_url_scheme"),
    ],
)
def test_an_unusable_template_is_refused_with_a_reason(template, code):
    with pytest.raises(TileServerError) as raised:
        parse_tile_server(template)
    assert raised.value.code == code


@pytest.mark.parametrize("attribution", [5, "x" * 201, "line\nbreak"])
def test_an_unusable_attribution_is_refused(attribution):
    with pytest.raises(TileServerError) as raised:
        parse_tile_server("https://t.example/{z}/{x}/{y}", attribution)
    assert raised.value.code == "tile_attribution"


def test_settings_are_off_by_default_and_a_refusal_is_kept_not_raised():
    assert map_settings(None) == MapSettings() == map_settings("")
    refused = map_settings("http://tiles.example.org/{z}/{x}/{y}")
    assert refused.tiles is None and refused.refused == "tile_url_plain_http"


def test_the_configuration_file_names_the_server_and_a_bad_one_does_not_stop_the_bridge(
    tmp_path, caplog, monkeypatch
):
    monkeypatch.setenv("MAC_HASH_KEY", "00" * 32)
    path = tmp_path / "bridge.toml"
    path.write_text('[webui]\nmap_tile_url = "https://tiles.example.org/{z}/{x}/{y}.png"\n')
    assert load(str(path)).webui.map.tiles.origin == "https://tiles.example.org"
    path.write_text('[webui]\nmap_tile_url = "https://tiles.example.org/{z}/{x}"\n')
    settings = load(str(path)).webui.map
    assert settings == MapSettings(refused="tile_url_placeholders")
    assert "map_tile_url not used (tile_url_placeholders)" in caplog.text
    path.write_text("[webui]\n")
    assert load(str(path)).webui.map == MapSettings()


class StubRunner:
    def state_snapshot(self) -> dict:
        return {"name": "Node", "transport": "ble", "counts": {}}


def _get(settings: MapSettings | None, path: str, headers: dict | None = None):
    async def main():
        client = TestClient(TestServer(build_app(StubRunner(), (), None, map_settings=settings)))
        await client.start_server()
        try:
            async with client.get(path, headers=headers or {}) as resp:
                return resp.status, dict(resp.headers), await resp.read()
        finally:
            await client.close()

    return asyncio.run(main())


def _directives(headers: dict) -> dict[str, str]:
    policy = headers["Content-Security-Policy"]
    return {part.split(" ", 1)[0]: part for part in policy.split("; ")}


def test_without_a_tile_server_images_come_from_this_origin_only():
    for settings in (None, MapSettings(), map_settings("http://tiles.example.org/{z}/{x}/{y}")):
        _status, headers, _body = _get(settings, "/app/")
        assert _directives(headers)["img-src"] == "img-src 'self'"


def test_a_tile_server_adds_its_origin_to_img_src_and_nothing_else():
    settings = map_settings("https://tiles.example.org/{z}/{x}/{y}.png", "© Tiles")
    plain = _directives(_get(None, "/app/")[1])
    for path in ("/app/", "/app/assets/map.js", "/app/api/overview", "/app/missing"):
        _status, headers, _body = _get(settings, path)
        directives = _directives(headers)
        assert directives["img-src"] == "img-src 'self' https://tiles.example.org"
        # Every other directive is exactly as it is without tiles.
        assert {k: v for k, v in directives.items() if k != "img-src"} == {
            k: v for k, v in plain.items() if k != "img-src"
        }


def test_the_map_is_told_what_it_may_fetch_and_why_not():
    on = map_settings("https://tiles.example.org/{z}/{x}/{y}.png", "© Tiles")
    status, headers, body = _get(on, "/app/api/data/map/config")
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert json.loads(body) == {
        "tiles": {
            "url": "https://tiles.example.org/{z}/{x}/{y}.png",
            "attribution": "© Tiles",
            "origin": "https://tiles.example.org",
        },
        "refused": None,
    }
    refused = map_settings("http://tiles.example.org/{z}/{x}/{y}")
    assert json.loads(_get(refused, "/app/api/data/map/config")[2]) == {
        "tiles": None,
        "refused": "tile_url_plain_http",
    }
    status, _headers, body = _get(on, "/app/api/data/map/config", {REMOTE_USER_GROUPS_HEADER: "x"})
    assert (status, json.loads(body)) == (403, {"error": "admin_required"})


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_tile_urls_take_whole_numbers_and_the_projection_round_trips():
    script = f"""
    import {{ tileUrl, project, unproject }} from {json.dumps(_MAP_JS.as_uri())};
    const out = {{
      url: tileUrl("https://t.example/{{z}}/{{x}}/{{y}}.png?k=v", 5, 17, 9),
      // A template the server accepted holds each placeholder once.
      swapped: tileUrl("https://t.example/{{y}}/{{x}}/{{z}}", 1, 2, 3),
      plain: tileUrl("https://t.example/{{z}}/{{x}}/{{y}}{{r}}.png", 5, 17, 9),
      dense: tileUrl("https://t.example/{{z}}/{{x}}/{{y}}{{r}}.png", 5, 17, 9, true),
      noDensity: tileUrl("https://t.example/{{z}}/{{x}}/{{y}}.png", 5, 17, 9, true),
      origin: project(0, 0, 0),
      corner: project(85.05112878, -180, 1),
      round: unproject(project(51.5, -0.12, 12).x, project(51.5, -0.12, 12).y, 12),
      clamped: project(89.9, 10, 3).y === project(85.05112878, 10, 3).y,
    }};
    console.log(JSON.stringify(out));
    """
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["url"] == "https://t.example/5/17/9.png?k=v"
    assert out["swapped"] == "https://t.example/3/2/1"
    assert out["plain"] == out["noDensity"] == "https://t.example/5/17/9.png"
    assert out["dense"] == "https://t.example/5/17/9@2x.png"
    assert out["origin"] == {"x": 128, "y": 128}
    assert out["corner"]["x"] == 0 and abs(out["corner"]["y"]) < 1e-6
    assert abs(out["round"]["lat"] - 51.5) < 1e-9 and abs(out["round"]["lon"] + 0.12) < 1e-9
    assert out["clamped"] is True
