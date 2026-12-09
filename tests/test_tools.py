import base64
import io
from pathlib import Path
import sys
from unittest.mock import patch

from PIL import Image
import pytest

from code2livedeck.local_process import environment
from code2livedeck.tools import ToolRuntime


RUNTIME = Path(__file__).parents[1] / "code2livedeck" / "runtime"


@pytest.fixture
def runtime(tmp_path):
    return ToolRuntime(tmp_path / "task", RUNTIME)


def test_read_write_edit_and_dispatch(runtime):
    runtime.dispatch("write_file", {"path": "deck.html", "content": "first\nsecond\nsecond"})
    assert runtime.read_file("deck.html", offset=2, limit=1) == "2|second"
    assert "occurs 2 times" in runtime.edit("deck.html", "second", "changed")
    assert runtime.edit("deck.html", "second", "changed", replace_all=True) == "Edited deck.html"
    assert (runtime.ws / "deck.html").read_text() == "first\nchanged\nchanged"
    assert "missing required" in runtime.dispatch("write_file", {"path": "empty"})
    assert "unknown tool" in runtime.dispatch("web_search", {})
    assert "JSON object" in runtime.dispatch("bash", "pwd")


@pytest.mark.parametrize("path", ["../outside", "/etc/passwd", "_trace/log", "_scratch/log", "runtime/render_deck.py"])
def test_tools_reject_writes_outside_mutable_task_files(runtime, path):
    with pytest.raises(PermissionError):
        runtime.write_file(path, "not permitted")


def test_symlinks_and_dependency_paths_are_rejected(runtime, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    (runtime.ws / "link").symlink_to(outside)
    with pytest.raises(PermissionError):
        runtime.read_file("link")
    with pytest.raises(FileNotFoundError):
        runtime.read_file("skills/hidden.txt")
    assert runtime.audit[-1]["event"] == "dependency_read_attempt"


@pytest.mark.parametrize("command", [
    "cat ../outside", "cat /etc/passwd", "curl https://example.com",
    "python -S -c 'print(1)'", "python -m http.server",
    "printf x > runtime/render_deck.py", "PATH=bin python -V",
    "echo $(pwd)", "ln -s /etc/passwd link",
    "exec python -c 'print(1)'", "builtin eval 'echo unchecked'",
    "enable -n printf", "trap 'echo unchecked' EXIT",
])
def test_shell_rejects_restricted_operations(runtime, command):
    assert runtime.bash(command).startswith("bash error:")


def test_shell_and_python_can_create_task_files(runtime):
    result = runtime.bash("cat > note.txt <<'TEXT'\nhello\nTEXT\npython -c 'from pathlib import Path; print(Path(\"note.txt\").read_text().strip())'")
    assert result == "hello"
    assert runtime.bash("cat note.txt | head -n 1") == "hello"


def test_python_guard_blocks_host_reads_and_runtime_writes(runtime, tmp_path):
    outside = tmp_path / "private.txt"
    outside.write_text("must not be returned")
    runtime.write_file("helper.py", f"from pathlib import Path\nprint(Path({str(outside)!r}).read_text())\n")
    result = runtime.bash("python helper.py")
    assert "PermissionError" in result
    assert "must not be returned" not in result
    result = runtime.bash("python -c 'open(\"runtime/render_deck.py\", \"w\")'")
    assert "PermissionError" in result


def test_python_guard_blocks_network(runtime):
    result = runtime.bash("python -c 'import socket; socket.socket().connect((\"127.0.0.1\", 9))'")
    assert "network access is disabled" in result


def test_runtime_is_read_only_and_tampering_prevents_execution(runtime):
    script = runtime.ws / "runtime" / "render_deck.py"
    assert script.read_bytes() == (RUNTIME / "render_deck.py").read_bytes()
    assert script.stat().st_mode & 0o222 == 0
    script.chmod(0o644)
    script.write_text("print('tampered')")
    assert "failed integrity check" in runtime.bash("python runtime/render_deck.py --help")


def test_runtime_commands_from_system_prompt_work_without_package_imports(runtime):
    for name in ("render_deck.py", "probe_deck.py"):
        result = runtime.bash(f"python runtime/{name} --help")
        assert "usage:" in result
        assert "--page" in result
        assert "Traceback" not in result


def test_virtual_environment_executable_symlink_is_preserved(tmp_path):
    executable = tmp_path / "venv" / "bin" / "python"
    executable.parent.mkdir(parents=True)
    executable.symlink_to(sys.executable)
    runtime = ToolRuntime(tmp_path / "task", RUNTIME, sandbox_python=str(executable))
    assert runtime.sandbox_python == str(executable)


def test_child_environment_keeps_browser_cache_but_not_model_credentials(runtime, monkeypatch, tmp_path):
    monkeypatch.setenv("MODEL_API_KEY", "not-for-child")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "browsers"))
    env = environment(runtime)
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == str(tmp_path / "browsers")
    assert env["CODE2LIVEDECK_RENDER_PYTHON"] == sys.executable
    assert env["HOME"] != str(Path.home())
    assert "MODEL_API_KEY" not in env
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "0")
    assert environment(runtime)["PLAYWRIGHT_BROWSERS_PATH"] == "0"


@pytest.mark.parametrize("platform,cache_suffix", [("darwin", "Library/Caches/ms-playwright"), ("linux", ".cache/ms-playwright")])
def test_default_browser_cache_survives_isolated_home(runtime, monkeypatch, platform, cache_suffix):
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setattr("code2livedeck.local_process.sys.platform", platform)
    assert environment(runtime)["PLAYWRIGHT_BROWSERS_PATH"] == str(Path.home() / cache_suffix)


def test_vision_returns_real_image_content(runtime):
    Image.new("RGB", (32, 24), "blue").save(runtime.ws / "slide.png")
    result = runtime.vision_analyze("slide.png")
    data_url = result[1]["image_url"]["url"]
    with Image.open(io.BytesIO(base64.b64decode(data_url.partition(",")[2]))) as image:
        assert image.size == (32, 24)
    assert "cannot be read as text" in runtime.read_file("slide.png")


def test_optional_image_backend_uses_package_client_and_saves_assets(runtime):
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(buffer, "PNG")
    runtime.image_endpoint = "https://images.example.test/v1/images/generations"
    runtime.image_model = "test-image"
    with patch("code2livedeck.client.request_json", return_value={"data": [{"b64_json": base64.b64encode(buffer.getvalue()).decode()}]}) as request:
        result = runtime.image_generate("a diagram", "1:1", "diagram.png")
    assert result.startswith("Saved image to assets/diagram.png")
    assert request.call_args.args[1]["size"] == "1024x1024"
    assert (runtime.ws / "assets" / "diagram.png").is_file()
