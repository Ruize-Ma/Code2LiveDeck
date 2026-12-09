import io
import json
from pathlib import Path

from PIL import Image
import pytest

from code2livedeck.runtime import probe_deck, render_deck


def test_probe_actions_preserve_selectors_and_order():
    assert probe_deck._parse_actions("hover:.item:nth-child(2); drag:#globe:120,-30; key:ArrowRight; wait:500") == [
        ("hover", ".item:nth-child(2)"), ("drag", "#globe", 120, -30),
        ("key", "ArrowRight"), ("wait", 500),
    ]


@pytest.mark.parametrize("actions", ["", "hover:", "drag:#globe:wrong", "wait:-1", "execute:code"])
def test_invalid_probe_actions_fail_before_browser_launch(actions):
    with pytest.raises(ValueError):
        probe_deck._parse_actions(actions)


def test_motion_measurements_distinguish_static_frames():
    def frame(color):
        image = Image.new("RGB", (128, 72), color)
        output = io.BytesIO()
        image.save(output, "PNG")
        return output.getvalue()

    for module in (render_deck, probe_deck):
        dark = module._motion_blocks(frame("black"))
        bright = module._motion_blocks(frame("white"))
        assert module._moving_cells(dark, dark) == 0
        assert module._moving_cells(dark, bright) > 0


def test_single_page_metadata_merges_without_losing_other_pages(tmp_path):
    manifest = tmp_path / "render.json"
    manifest.write_text(json.dumps({
        "n_pages": 2, "console_errors": ["previous error"],
        "pages": [{"page": 1, "blank": False, "static": True}, {"page": 2, "blank": True, "static": True}],
    }))
    renderer = render_deck.DeckRenderer(Path("deck.html"), tmp_path)
    renderer.meta.update(mode="page:2", n_pages=2, pages=[{"page": 2, "blank": False, "static": False}])
    renderer.finalize()
    result = json.loads(manifest.read_text())
    assert [p["page"] for p in result["pages"]] == [1, 2]
    assert result["blank_pages"] == []
    assert result["static_pages"] == [1]
    assert result["console_errors"] == ["previous error"]


def test_renderer_failure_is_recorded_separately_from_no_pages(tmp_path):
    renderer = render_deck.DeckRenderer(Path("deck.html"), tmp_path)
    renderer.finalize(failed="Browser unavailable")
    result = json.loads((tmp_path / "render.json").read_text())
    assert result["n_pages"] == 0
    assert result["failed"] == "Browser unavailable"


@pytest.mark.parametrize("module", [render_deck, probe_deck])
def test_library_setup_respects_normal_macos_environment(module, monkeypatch):
    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    module.ensure_browser_libs()
    assert "LD_LIBRARY_PATH" not in module.os.environ


@pytest.mark.parametrize("module", [render_deck, probe_deck])
@pytest.mark.parametrize("shared_prefix", [False, True])
def test_linux_browser_libraries_and_fonts_include_base_environment(module, monkeypatch, tmp_path, shared_prefix):
    venv = tmp_path / "venv"
    base = venv if shared_prefix else tmp_path / "base"
    for root in {venv, base}:
        (root / "lib").mkdir(parents=True)
    fonts = base / "etc/fonts/fonts.conf"
    fonts.parent.mkdir(parents=True)
    fonts.write_text("<fontconfig/>")
    monkeypatch.setattr(module.sys, "platform", "linux")
    monkeypatch.setattr(module.sys, "prefix", str(venv))
    monkeypatch.setattr(module.sys, "base_prefix", str(base))
    for name in ("CONDA_PREFIX", "CODE2LIVEDECK_BROWSER_LIB", "FONTCONFIG_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", str(base / "lib"))
    original_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda path: False if path == Path("/etc/fonts/fonts.conf") else original_exists(path))

    module.ensure_browser_libs()

    expected = [str(venv / "lib")]
    if not shared_prefix:
        expected.append(str(base / "lib"))
    assert module.os.environ["LD_LIBRARY_PATH"].split(module.os.pathsep) == expected
    assert module.os.environ["FONTCONFIG_FILE"] == str(fonts)
