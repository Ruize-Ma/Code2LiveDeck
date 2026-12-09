"""Standalone six-tool runtime; files stay in the task workspace."""
from __future__ import annotations

import base64
import inspect
import io
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import uuid
from pathlib import Path

from PIL import Image
import httpx

_DEP_RE = re.compile(r"(?:^|/)(?:skills|references)(?:/|$)")
_INTERNAL_RE = re.compile(r"(?:^|/)(?:_trace|_scratch)(?:/|$)")
_VISION_PNG_MAX_BYTES = 80_000


class ToolRuntime:
    def __init__(
        self,
        workspace,
        runtime,
        image_endpoint=None,
        image_model=None,
        image_key=None,
        sandbox_image=None,
        sandbox_backend="local",
        sandbox_python=None,
    ):
        self.ws = Path(workspace).resolve()
        self.runtime = Path(runtime).resolve()
        self.ws.mkdir(parents=True, exist_ok=True)
        self.sandbox_image = sandbox_image or os.getenv("CODE2LIVEDECK_SANDBOX_IMAGE", "code2livedeck-sandbox:local")
        if sandbox_backend not in {"docker", "local"}:
            raise ValueError("unknown sandbox backend")
        self.sandbox_backend = sandbox_backend
        # Keep a virtual environment's executable path: resolving its symlink
        # would switch to the base interpreter and lose the installed packages.
        self.sandbox_python = os.path.abspath(os.path.expanduser(sandbox_python or sys.executable))
        self.image_endpoint = image_endpoint
        self.image_model = image_model
        self.image_key = image_key
        self.images = 0
        self.audit = []
        self._runtime_hashes: dict[str, bytes] = {}
        self._sync_runtime()

    def _sync_runtime(self) -> None:
        """Mirror read-only runtime scripts into ws/runtime so bash and read_file see identical files."""
        import hashlib
        target_dir = self.ws / "runtime"
        target_dir.mkdir(exist_ok=True)
        if not self.runtime.is_dir():
            return
        expected = set()
        for src in sorted(self.runtime.iterdir()):
            if src.name.startswith(".") or src.name == "__pycache__" or src.is_symlink() or not src.is_file():
                continue
            expected.add(src.name)
            data = src.read_bytes()
            self._runtime_hashes[src.name] = hashlib.sha256(data).digest()
            dst = target_dir / src.name
            if dst.is_symlink():
                dst.unlink()
            if dst.exists():
                dst.chmod(0o644)
            dst.write_bytes(data)
            dst.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)  # 0o444 read-only
        for existing in list(target_dir.iterdir()):
            if existing.name not in expected:
                if existing.is_symlink() or existing.is_file():
                    try:
                        existing.chmod(0o644)
                    except OSError:
                        pass
                    existing.unlink()

    def path(self, path, write=False) -> Path:
        p = Path(path)
        if self.sandbox_backend == "local" and (p.is_absolute() or ".." in p.parts):
            raise PermissionError("relative paths only")
        if p.is_absolute() and p.is_relative_to("/workspace"):
            p = p.relative_to("/workspace")
        norm_s = p.as_posix()
        if _DEP_RE.search(norm_s):
            self.audit.append({"event": "dependency_read_attempt", "path": str(p)})
            raise FileNotFoundError(path)
        if _INTERNAL_RE.search(norm_s):
            raise PermissionError("internal path is not accessible")
        if not p.is_absolute() and p.parts[:1] == ("runtime",):
            if write:
                raise PermissionError("runtime is read-only")
            dest = (self.runtime / Path(*p.parts[1:])).resolve()
            if not dest.is_relative_to(self.runtime):
                raise PermissionError("path outside runtime")
            return dest
        # Reject any symlink escape along the path
        cur = self.ws
        for part in p.parts:
            if part in ("", "."):
                continue
            cur = cur / part
            if cur.is_symlink():
                raise PermissionError("symlinks are not permitted")
        dest = (self.ws / p).resolve()
        if (
            not dest.is_relative_to(self.ws)
            or dest.is_relative_to(self.ws / "runtime")
            or dest.is_relative_to(self.ws / "_trace")
            or dest.is_relative_to(self.ws / "_scratch")
        ):
            raise PermissionError("path outside workspace")
        return dest

    def read_file(self, path, offset=1, limit=500):
        p = self.path(path)
        if p.is_dir():
            entries = [
                x.name + ("/" if x.is_dir() else "")
                for x in sorted(p.iterdir())
                if x.name not in {"_trace", "_scratch"}
            ]
            if not entries:
                return f"{path}/ (empty directory)"
            return f"Entries in {path}/:\n" + "\n".join(entries)
        if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            return f"read_file error: '{path}' is an image file and cannot be read as text. Use vision_analyze to inspect it."
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            return f"read_file error: '{path}' is not a UTF-8 text file and cannot be read as text."
        start = max(1, int(offset or 1))
        lim = int(limit or 500)
        selected = lines[start - 1 : start - 1 + lim]
        if not selected:
            if not lines:
                return f"{path} is empty (0 lines)."
            return f"{path} has {len(lines)} lines; offset={start} is past the end of the file. Read again with a smaller offset."
        text = "\n".join(f"{start + i}|{line}" for i, line in enumerate(selected))
        if len(text) > 7800:
            text = text[:7800].rsplit("\n", 1)[0]
            last = start + text.count("\n")
            text += f"\n\n[… truncated: showing lines {start}-{last} of {len(lines)}; continue with offset={last + 1} / 续读 offset={last + 1}]"
        return text

    def write_file(self, path, content):
        p = self.path(path, True)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"Wrote {len(content.encode('utf-8'))} bytes to {path}"

    def edit(self, path, old_string, new_string, replace_all=False):
        p = self.path(path, True)
        if p.is_dir():
            return f"edit error: '{path}' is a directory, not a file."
        try:
            s = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            return f"edit error: {path} does not exist. Use write_file to create it."
        except UnicodeDecodeError:
            return f"edit error: '{path}' is not a UTF-8 text file and cannot be edited."
        n = s.count(old_string)
        if n == 0:
            return f"edit error: old_string was not found in {path}; the file was not modified. Re-read the file to get its current exact text, then retry."
        if n > 1 and not replace_all:
            return f"edit error: old_string occurs {n} times in {path}; the file was not modified. Include more surrounding context to make it unique, or pass replace_all=true to replace all {n} occurrences."
        p.write_text(s.replace(old_string, new_string), encoding="utf-8")
        return f"Edited {path}"

    def bash(self, command):
        if self.sandbox_backend == "local":
            from .local_process import run
            return run(self, command)
        if re.search(r"(?:^|[\s/])(?:skills|references)(?:/|\b)", command):
            self.audit.append({"event": "dependency_shell_attempt", "command": command})
            return "bash error: requested path does not exist."
        if re.search(
            r"(?:^|[;&|\s])(?:curl|wget|pip|pip3|apt|apt-get|sudo|ssh|scp|rsync|kill|pkill|killall|mount|umount|unshare|chroot)(?:\s|$)",
            command,
        ):
            return "bash error: program is not permitted in this workspace."
        container = "code2livedeck-" + uuid.uuid4().hex
        cmd = [
            "docker", "run", "--rm", "--name", container, "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=256", "--memory=4g", "--cpus=4", "--shm-size=1g",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=2g", "--workdir", "/workspace",
            "--mount", f"type=bind,source={self.ws},target=/workspace",
            "--mount", f"type=bind,source={self.runtime},target=/workspace/runtime,readonly",
            "--env", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "/bin/bash",
            self.sandbox_image, "--noprofile", "--norc", "-c", command,
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)

        def stop():
            subprocess.run(["docker", "rm", "--force", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        try:
            out, err = proc.communicate(timeout=400)
        except subprocess.TimeoutExpired:
            stop()
            proc.communicate()
            return "bash error: command exceeded the 400s timeout."
        except BaseException:
            stop()
            proc.wait()
            raise
        text = out + ("\n[stderr]\n" + err if err else "")
        if not text:
            text = f"Exit code: {proc.returncode}"
        if len(text) > 7800:
            text = text[:7800] + "\n[output truncated]"
        self.audit.append({"event": "bash_exit", "code": proc.returncode})
        return text

    def vision_analyze(self, path, prompt=None):
        p = self.path(path)
        if not p.exists() or p.is_dir():
            return f"vision_analyze error: no image file at '{path}'."
        try:
            with Image.open(p) as image:
                image = image.convert("RGB")
                image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
                png_buf = io.BytesIO()
                image.save(png_buf, format="PNG", optimize=True)
                raw = png_buf.getvalue()
                mime = "image/png"
                # Large photographic images (e.g. image_generate outputs) can reach 1.5-2.0 MB
                # as lossless PNG. Switch to high-quality JPEG only when it dramatically cuts size,
                # keeping crisp UI/diagram screenshots as lossless PNG.
                if len(raw) > _VISION_PNG_MAX_BYTES:
                    jpg_buf = io.BytesIO()
                    image.save(jpg_buf, format="JPEG", quality=85, optimize=True)
                    jpg_raw = jpg_buf.getvalue()
                    if len(jpg_raw) < len(raw) * 0.75:
                        raw = jpg_raw
                        mime = "image/jpeg"
        except Exception as e:
            return (
                f"vision_analyze error: '{path}' could not be decoded as an image ({type(e).__name__}). "
                f"Raster images only; render a deck page first with `python runtime/render_deck.py deck.html shots/ --page N`."
            )
        return [
            {"type": "text", "text": f"Viewing {path}.\n"},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64," + base64.b64encode(raw).decode()}},
        ]

    def image_generate(self, prompt, aspect_ratio="16:9", out_path=None):
        if not self.image_endpoint:
            return "image_generate error: backend is not configured."
        size = {"1:1": "1024x1024", "9:16": "1024x1536", "3:4": "1024x1536"}.get(aspect_ratio, "1536x1024")
        if out_path and (Path(out_path).is_absolute() or ".." in Path(out_path).parts):
            raise PermissionError("out_path must be relative inside assets/")
        from .client import request_json
        try:
            resp = request_json(
                self.image_endpoint,
                {"model": self.image_model, "prompt": prompt, "size": size, "n": 1},
                self.image_key,
                attempts=4,
                read_timeout=360.0,
            )
        except Exception as e:
            return f"image_generate error: {type(e).__name__}: {str(e)[:400]}"
        items = resp.get("data") or []
        if not items:
            return "image_generate error: upstream response contained no image data."
        data = items[0]
        if data.get("b64_json"):
            raw = base64.b64decode(data["b64_json"])
        elif data.get("url"):
            try:
                with httpx.Client(timeout=httpx.Timeout(connect=30.0, write=30.0, read=180.0, pool=30.0)) as dl:
                    downloaded = dl.get(data["url"])
                    downloaded.raise_for_status()
                    raw = downloaded.content
            except Exception as e:
                return f"image_generate error: failed to download image ({type(e).__name__})."
        else:
            return "image_generate error: upstream returned neither inline image data nor a URL."
        self.images += 1
        name = Path(out_path).name if out_path else f"img_{self.images:02}.png"
        if not name.lower().endswith(".png"):
            name += ".png"
        p = self.path("assets/" + name, True)
        p.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(io.BytesIO(raw)) as im:
            im.save(p, "PNG")
        return f"Saved image to assets/{name} ({size})"

    def dispatch(self, name, args):
        if name not in {"read_file", "write_file", "edit", "bash", "vision_analyze", "image_generate"}:
            return f"tool error: unknown tool '{name}'"
        if not isinstance(args, dict):
            return f"{name} error: arguments must be a JSON object"
        fn = getattr(self, name)
        params = list(inspect.signature(fn).parameters.values())
        valid = {p.name for p in params}
        required = [p.name for p in params if p.default is inspect.Parameter.empty]
        missing = [r for r in required if r not in args]
        if missing:
            return f"{name} error: missing required parameter(s): {', '.join(missing)}."
        clean = {k: v for k, v in args.items() if k in valid}
        try:
            return fn(**clean)
        except FileNotFoundError:
            return f"{name} error: {args.get('path', 'file')} does not exist."
        except PermissionError as e:
            detail = str(e) or "path is outside the allowed workspace or read-only"
            return f"{name} error: {detail}."
        except Exception as e:
            return f"{name} error: {type(e).__name__}"
