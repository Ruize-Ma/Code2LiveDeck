"""Task-directory subprocess isolation with POSIX shell syntax support.

Runs validated commands via /bin/bash in the task workspace without Docker or
Linux namespaces, while enforcing:
- Denied network / package / privilege / remote / host-process programs
- Strict workspace boundary for both reads and writes (no '..', no host paths,
  no skills/references, no internal _trace/, no symlinks, read-only runtime/)
- Proper handling of pipes, &&/||/;, fd redirections (2>&1, 2>/dev/null),
  and --help on runtime scripts
- PEP 578 Python audit hook (py_guard/sitecustomize.py) on helper python runs
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

_PY_GUARD_DIR = str((Path(__file__).resolve().parent / "py_guard").resolve())

_WRITE_SINK_OK = frozenset({
    "/dev/null", "/dev/zero", "/dev/stdout", "/dev/stderr",
})

_BASH_DENY_FIRST = frozenset({
    # Network / package managers
    "curl", "wget", "pip", "pip3", "conda", "mamba", "npm", "npx", "yarn",
    "pnpm", "apt", "apt-get", "yum", "dnf", "brew", "nc", "ncat", "netcat",
    "telnet", "ftp", "sftp", "socat", "ping", "dig", "nslookup", "host",
    "traceroute", "whois", "openssl",
    # Privilege escalation / remote transfer / containers
    "sudo", "su", "ssh", "scp", "rsync", "chroot", "unshare", "nsenter",
    "setpriv", "docker", "podman",
    # Host process / system control
    "kill", "pkill", "killall", "reboot", "shutdown", "systemctl", "mount",
    "umount", "mkfs", "fdisk", "chown", "ps", "top", "htop", "lsof", "strace",
    "gdb", "dmesg",
    # Symlinks (disallowed in task workspaces)
    "ln",
    # Nested shells & unguarded interpreters / compilers
    "sh", "bash", "zsh", "dash", "ksh", "csh", "fish", "eval", "source", ".",
    "exec", "builtin", "enable", "trap",
    "perl", "ruby", "php", "lua", "gcc", "g++", "cc", "clang", "make", "go",
    "rustc", "java",
})

_BASH_WRITE_BY_ARG = frozenset({
    "mv", "cp", "rm", "touch", "mkdir", "rmdir", "tee", "install", "truncate",
    "shred", "dd", "gzip", "gunzip", "bzip2", "xz", "zip", "unzip", "tar",
    "chmod", "patch", "split", "cpio",
})

_WRAPPERS = frozenset({"env", "time", "nice", "ionice", "stdbuf", "command", "xargs"})
_TIMEOUT_VALUE_OPTS = frozenset({"-s", "--signal", "-k", "--kill-after"})
_DURATION_RE = re.compile(r"^\d+(?:\.\d+)?[smhd]?$")
_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z_0-9]*)=(.*)$", re.S)
_FORKBOMB_RE = re.compile(r":\(\)\s*\{")
_DEP_RE = re.compile(r"(?:^|[/\\])(?:skills|references)(?:$|[/\\])")
_INTERNAL_RE = re.compile(r"(?:^|[/\\])(?:_trace|_scratch)(?:$|[/\\])")
_FD_DUP_RE = re.compile(r"^[0-9]*[<>]&(?:[0-9]+|-)$")
_REDIR_PREFIX_RE = re.compile(r"^(?:&>>|&>|[0-9]*>>|[0-9]*>|[0-9]*<)(.*)$")

_FORBIDDEN_ASSIGN_VARS = frozenset({
    "PATH", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "PYTHONNOUSERSITE",
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "HOME", "TMPDIR", "BASH_ENV",
    "ENV", "PROMPT_COMMAND", "IFS", "SHELL", "PLAYWRIGHT_BROWSERS_PATH",
    "FONTCONFIG_FILE", "FONTCONFIG_PATH", "CODE2LIVEDECK_RENDER_PYTHON",
    "CODE2LIVEDECK_BROWSER_LIB", "CODE2LIVEDECK_BROWSER_EXECUTABLE",
    "CODE2LIVEDECK_RENDER_SLOTS", "CODE2LIVEDECK_PY_GUARD_WS",
    "CODE2LIVEDECK_PY_GUARD_RUNTIME", "CODE2LIVEDECK_RENDER_REEXEC",
})

_DENY_PY_MODULES = frozenset({
    "http", "http.server", "pip", "ensurepip", "venv", "webbrowser", "ftplib",
    "smtplib", "telnetlib", "poplib", "imaplib", "socketserver", "xmlrpc",
    "urllib", "urllib.request", "requests", "httpx", "aiohttp", "pdb", "code",
    "ctypes", "subprocess", "pty", "shutil", "pydoc", "antigravity",
})

_TRUSTED_RUNTIME_SCRIPTS = frozenset({
    "runtime/render_deck.py",
    "runtime/probe_deck.py",
})
_QUOTED_HEREDOC_RE = re.compile(r"<<\s*'([A-Za-z_][A-Za-z0-9_]*)'")
_HEREDOC_MARK_RE = re.compile(r"^__DYN_HEREDOC_(\d+)__$")


class DependencyPathError(PermissionError):
    """Raised when a command attempts to access forbidden dependency trees."""


def _scratch_dir(rt) -> Path:
    digest = hashlib.sha256(str(rt.ws).encode("utf-8")).hexdigest()[:16]
    tmp = Path(tempfile.gettempdir()) / f"code2livedeck-scratch-{digest}"
    tmp.mkdir(parents=True, exist_ok=True)
    return tmp


def environment(rt, for_browser: bool = False) -> dict[str, str]:
    root = Path(rt.sandbox_python).parent.parent
    tmp = _scratch_dir(rt)
    e = dict(
        PATH=str(root / "bin") + ":/usr/bin:/bin",
        HOME=str(tmp),
        TMPDIR=str(tmp),
        LANG="C.UTF-8",
        LC_ALL="C.UTF-8",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        CODE2LIVEDECK_RENDER_PYTHON=rt.sandbox_python,
        RENDER_GOTO_TIMEOUT_MS=os.getenv("RENDER_GOTO_TIMEOUT_MS", "180000"),
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
    )
    for k in ("PLAYWRIGHT_BROWSERS_PATH", "CODE2LIVEDECK_BROWSER_LIB",
              "CODE2LIVEDECK_BROWSER_EXECUTABLE", "FONTCONFIG_FILE",
              "FONTCONFIG_PATH", "CODE2LIVEDECK_RENDER_SLOTS"):
        if os.getenv(k):
            e[k] = os.environ[k]
    browser_path = e.get("PLAYWRIGHT_BROWSERS_PATH")
    if browser_path and browser_path != "0":
        e["PLAYWRIGHT_BROWSERS_PATH"] = os.path.abspath(os.path.expanduser(browser_path))
    elif not browser_path:
        # HOME is isolated for commands, so resolve Playwright's normal host
        # cache before launching the child. An explicit path (including "0"
        # for a hermetic Playwright installation) always takes precedence.
        if sys.platform == "darwin":
            cache = Path.home() / "Library" / "Caches"
        else:
            cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        e["PLAYWRIGHT_BROWSERS_PATH"] = str((cache / "ms-playwright").absolute())
    if not e.get("FONTCONFIG_FILE") and not Path("/etc/fonts/fonts.conf").exists():
        config = root / "etc/fonts/fonts.conf"
        if config.is_file():
            e["FONTCONFIG_FILE"] = str(config)
    # Do NOT prepend conda/lib to LD_LIBRARY_PATH for /bin/bash (it triggers
    # noisy `libtinfo.so.6: no version information available` warnings on every
    # command). render_deck.py and probe_deck.py set LD_LIBRARY_PATH inside
    # ensure_browser_libs() right before launching Chromium.
    if for_browser:
        libs = [str(root / "lib")]
        if e.get("CODE2LIVEDECK_BROWSER_LIB"):
            libs.append(e["CODE2LIVEDECK_BROWSER_LIB"])
        e["LD_LIBRARY_PATH"] = ":".join(libs)
    elif e.get("CODE2LIVEDECK_BROWSER_LIB"):
        e["LD_LIBRARY_PATH"] = e["CODE2LIVEDECK_BROWSER_LIB"]
    return e


def _is_write_sink(p: str) -> bool:
    if not p.startswith("/"):
        return False
    return os.path.normpath(p) in _WRITE_SINK_OK


def _check_ws_path(rt, raw: str, write: bool = False, allow_glob: bool = True) -> str:
    """Validate a path token against workspace/runtime boundaries."""
    if not raw:
        return raw
    if _DEP_RE.search(raw):
        raise DependencyPathError(f"requested path '{raw}' does not exist")
    if _INTERNAL_RE.search(raw):
        raise PermissionError(f"path '{raw}' is internal and not accessible")
    if _is_write_sink(raw):
        return raw
    if raw.startswith("~"):
        raise PermissionError(f"home-relative path '{raw}' is outside the working directory")
    if raw.startswith("/"):
        raise PermissionError(f"absolute path '{raw}' is outside the working directory")
    norm_parts = Path(raw).parts
    if ".." in norm_parts:
        raise PermissionError(f"parent directory traversal in '{raw}' is not permitted")
    # Strip trailing wildcard segments for boundary check if globs are present.
    probe = raw
    if allow_glob and any(ch in raw for ch in ("*", "?", "[")):
        prefix_parts = []
        for part in norm_parts:
            if any(ch in part for ch in ("*", "?", "[")):
                break
            prefix_parts.append(part)
        probe = str(Path(*prefix_parts)) if prefix_parts else "."
        if norm_parts[:1] == ("runtime",) and write:
            raise PermissionError("runtime is read-only")
    return str(rt.path(probe, write=write))


def _tokenize(command: str) -> list[tuple[str, str, str]]:
    """POSIX-aware shell tokenizer returning [(kind, raw, val), ...].

    kind in {'op', 'word'}. Rejects command/process substitution, backticks,
    null bytes, and unterminated quotes.
    """
    if "\x00" in command:
        raise PermissionError("null byte is not permitted in command")
    if _FORKBOMB_RE.search(command):
        raise PermissionError("command matches fork-bomb pattern")

    tokens: list[tuple[str, str, str]] = []
    n = len(command)
    i = 0

    def is_ws(ch: str) -> bool:
        return ch in " \t\r"

    while i < n:
        ch = command[i]
        if is_ws(ch):
            i += 1
            continue
        if ch == "\n":
            tokens.append(("op", "\n", "\n"))
            i += 1
            continue
        if ch == "#":
            # Comment until end of line
            while i < n and command[i] != "\n":
                i += 1
            continue
        if command.startswith("&&", i):
            tokens.append(("op", "&&", "&&"))
            i += 2
            continue
        if command.startswith("||", i):
            tokens.append(("op", "||", "||"))
            i += 2
            continue
        if ch in ";|":
            tokens.append(("op", ch, ch))
            i += 1
            continue
        if ch == "&":
            if command.startswith("&>>", i):
                tokens.append(("op", "&>>", "&>>"))
                i += 3
                continue
            if command.startswith("&>", i):
                tokens.append(("op", "&>", "&>"))
                i += 2
                continue
            raise PermissionError("background execution '&' is not permitted")
        if command.startswith("<<", i):
            raise PermissionError("here-doc/here-string ('<<') is not permitted; use python3 -c or write_file")
        if command.startswith("<(", i) or command.startswith(">(", i):
            raise PermissionError("process substitution is not permitted")

        # Read a word (possibly containing quotes, escapes, or attached redirections like 2>&1 / 2>/dev/null)
        raw_buf: list[str] = []
        val_buf: list[str] = []
        in_single = False
        in_double = False
        while i < n:
            c = command[i]
            if in_single:
                raw_buf.append(c)
                if c == "'":
                    in_single = False
                else:
                    val_buf.append(c)
                i += 1
                continue
            if in_double:
                if c == "\\":
                    if i + 1 >= n:
                        raise PermissionError("dangling escape inside double quotes")
                    nxt = command[i + 1]
                    raw_buf.append(c)
                    raw_buf.append(nxt)
                    if nxt in ('"', "\\", "$", "`", "\n"):
                        val_buf.append(nxt)
                    else:
                        val_buf.append(c)
                        val_buf.append(nxt)
                    i += 2
                    continue
                if c == "`":
                    raise PermissionError("backtick command substitution is not permitted")
                if c == "$":
                    if i + 1 < n and command[i + 1] == "(":
                        raise PermissionError("command substitution $(...) is not permitted")
                    if i + 1 < n and command[i + 1] == "{":
                        raise PermissionError("parameter expansion ${...} is not permitted")
                raw_buf.append(c)
                if c == '"':
                    in_double = False
                else:
                    val_buf.append(c)
                i += 1
                continue

            # Unquoted context
            if is_ws(c) or c in "\n;|":
                break
            if c == "&":
                # Allow 2>&1, >&2, <&0 inside word; otherwise break before && / &> / &
                if raw_buf and raw_buf[-1] in "<>":
                    raw_buf.append(c)
                    val_buf.append(c)
                    i += 1
                    continue
                break
            if c == "\\" and i + 1 < n:
                raw_buf.append(c)
                raw_buf.append(command[i + 1])
                val_buf.append(command[i + 1])
                i += 2
                continue
            if c == "'":
                in_single = True
                raw_buf.append(c)
                i += 1
                continue
            if c == '"':
                in_double = True
                raw_buf.append(c)
                i += 1
                continue
            if c == "`":
                raise PermissionError("backtick command substitution is not permitted")
            if c == "$":
                if i + 1 < n and command[i + 1] == "(":
                    raise PermissionError("command substitution $(...) is not permitted")
                if i + 1 < n and command[i + 1] == "{":
                    raise PermissionError("parameter expansion ${...} is not permitted")
            if command.startswith("<<", i):
                raise PermissionError("here-doc/here-string ('<<') is not permitted; use python3 -c or write_file")
            if command.startswith("<(", i) or command.startswith(">(", i):
                raise PermissionError("process substitution is not permitted")
            if c in "<>" and raw_buf and not all(x.isdigit() for x in raw_buf) and raw_buf[-1] not in "<>":
                # Break word before unquoted > / < unless preceded only by fd digits (e.g., 2>&1, 2>/dev/null)
                break
            raw_buf.append(c)
            val_buf.append(c)
            i += 1

        if in_single or in_double:
            raise PermissionError("unterminated quote in command")

        raw_s = "".join(raw_buf)
        val_s = "".join(val_buf)
        tokens.append(("word", raw_s, val_s))

    return tokens


def _check_unquoted_var_refs(raw: str, allowed_vars: set[str]) -> None:
    """Reject variable expansions ($VAR) outside single quotes unless explicitly allowed."""
    in_single = False
    in_double = False
    i = 0
    n = len(raw)
    while i < n:
        c = raw[i]
        if in_single:
            if c == "'":
                in_single = False
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            i += 2
            continue
        if c == "'" and not in_double:
            in_single = True
            i += 1
            continue
        if c == '"':
            in_double = not in_double
            i += 1
            continue
        if c == "$":
            if i + 1 < n and (raw[i + 1].isalpha() or raw[i + 1] == "_"):
                j = i + 1
                while j < n and (raw[j].isalnum() or raw[j] == "_"):
                    j += 1
                var = raw[i + 1:j]
                if var not in allowed_vars:
                    raise PermissionError(f"shell variable expansion '${var}' is not permitted")
                i = j
                continue
            if i + 1 < n and raw[i + 1] in ("(", "{", "*", "@", "#", "?", "$", "!", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"):
                raise PermissionError(f"shell expansion '${raw[i+1]}' is not permitted")
        i += 1


def _verify_runtime_file(rt, rel_script: str) -> None:
    """Ensure ws/runtime/<script> matches the immutable snapshot (or current repo/runtime)."""
    name = Path(rel_script).name
    src = (rt.runtime / name).resolve()
    dst = (rt.ws / "runtime" / name)
    if not src.is_file():
        raise PermissionError(f"runtime script '{rel_script}' does not exist")
    if not dst.is_file() or dst.is_symlink():
        raise PermissionError(f"runtime script '{rel_script}' is missing or tampered")
    dst_digest = hashlib.sha256(dst.read_bytes()).digest()
    snap = getattr(rt, "_runtime_hashes", {}).get(name)
    cur_digest = hashlib.sha256(src.read_bytes()).digest()
    if dst_digest != cur_digest and (snap is None or dst_digest != snap):
        raise PermissionError(f"runtime script '{rel_script}' failed integrity check")


def _validate_runtime_python(rt, script: str, rest: list[str]) -> None:
    norm = script[2:] if script.startswith("./") else script
    _verify_runtime_file(rt, norm)
    if not rest or any(a in ("-h", "--help") for a in rest):
        return
    if len(rest) < 3:
        raise PermissionError(f"'{norm}' requires <deck> <out_dir> and mode flags (or --help)")
    _check_ws_path(rt, rest[0], write=False, allow_glob=False)
    if Path(rest[0]).parts[:1] == ("runtime",):
        raise PermissionError("deck path cannot be inside runtime/")
    _check_ws_path(rt, rest[1], write=True, allow_glob=False)
    if norm == "runtime/render_deck.py":
        allowed = {"--all": 0, "--page": 1, "--no-motion-check": 0, "--motion-check": 0, "--motion-min-cells": 1}
    else:
        allowed = {"--page": 1, "--probe": 1}
    i = 2
    while i < len(rest):
        flag = rest[i]
        if flag not in allowed or i + allowed[flag] >= len(rest):
            raise PermissionError(f"unsupported option '{flag}' for {norm}")
        if flag in ("--page", "--motion-min-cells"):
            try:
                int(rest[i + 1])
            except ValueError as ex:
                raise PermissionError(f"option '{flag}' requires an integer") from ex
        i += 1 + allowed[flag]


def _validate_helper_python(rt, args: list[str]) -> None:
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--version", "-V", "--help", "-h"):
            return
        if a == "--":
            i += 1
            break
        if a == "-c":
            if i + 1 >= len(args):
                raise PermissionError("python -c requires a code string")
            code = args[i + 1]
            if _DEP_RE.search(code):
                raise DependencyPathError("requested dependency path does not exist")
            return
        if a == "-m":
            if i + 1 >= len(args):
                raise PermissionError("python -m requires a module name")
            mod = args[i + 1]
            if mod in _DENY_PY_MODULES or mod.split(".")[0] in _DENY_PY_MODULES:
                raise PermissionError(f"python module '{mod}' is not permitted in this workspace")
            return
        if a.startswith("-") and len(a) > 1:
            if a in ("-S", "-I", "-E") or (not a.startswith("--") and any(ch in a[1:] for ch in "SIE")):
                raise PermissionError(f"python flag '{a}' is not permitted in workspace sandbox")
            if a in ("-W", "-X"):
                i += 2
                continue
            i += 1
            continue
        # Script path
        _check_ws_path(rt, a, write=False, allow_glob=False)
        return


def _validate_sed(rt, args: list[str]) -> None:
    in_place = False
    scripts: list[str] = []
    files: list[str] = []
    has_e_or_f = any(a in ("-e", "-f") or a.startswith("--expression") or a.startswith("--file") for a in args)
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            files.extend(args[i + 1:])
            break
        if a == "-i" or a.startswith("-i") or a == "--in-place" or a.startswith("--in-place="):
            in_place = True
            i += 1
            continue
        if a == "-e" or a == "--expression":
            if i + 1 >= len(args):
                raise PermissionError("sed -e missing expression")
            scripts.append(args[i + 1])
            i += 2
            continue
        if a.startswith("--expression="):
            scripts.append(a.split("=", 1)[1])
            i += 1
            continue
        if a == "-f" or a == "--file":
            if i + 1 >= len(args):
                raise PermissionError("sed -f missing script file")
            _check_ws_path(rt, args[i + 1], write=False, allow_glob=False)
            i += 2
            continue
        if a.startswith("--file="):
            _check_ws_path(rt, a.split("=", 1)[1], write=False, allow_glob=False)
            i += 1
            continue
        if a.startswith("-") and a != "-":
            i += 1
            continue
        if not has_e_or_f and not scripts:
            scripts.append(a)
        else:
            files.append(a)
        i += 1

    for sc in scripts:
        if _DEP_RE.search(sc):
            raise DependencyPathError("requested dependency path does not exist")
        if re.search(r"(?:^|[;\n])\s*[rw]\s+", sc) or re.search(r"(?:^|[;\n])\s*e(?:\s|$)", sc) or re.search(r"/[a-zA-Z0-9]*e[a-zA-Z0-9]*(?:\s|;|$)", sc):
            raise PermissionError("sed r/w/e commands are not permitted")
    for f in files:
        if f != "-":
            _check_ws_path(rt, f, write=in_place)


def _validate_awk(rt, args: list[str]) -> None:
    prog_parts: list[str] = []
    files: list[str] = []
    has_f = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            files.extend(args[i + 1:])
            break
        if a in ("-F", "-v"):
            i += 2
            continue
        if a == "-f":
            if i + 1 >= len(args):
                raise PermissionError("awk -f missing file")
            _check_ws_path(rt, args[i + 1], write=False, allow_glob=False)
            has_f = True
            i += 2
            continue
        if a.startswith("-") and a != "-":
            i += 1
            continue
        if not has_f and not prog_parts:
            prog_parts.append(a)
        else:
            if _ASSIGN_RE.match(a):
                _, v = _ASSIGN_RE.match(a).groups()
                if ".." in v or v.startswith("/"):
                    raise PermissionError(f"awk assignment '{a}' references outside path")
            else:
                files.append(a)
        i += 1

    for prog in prog_parts:
        if _DEP_RE.search(prog):
            raise DependencyPathError("requested dependency path does not exist")
        if re.search(r"\b(?:system|getline)\b", prog) or "|" in prog or ">" in prog:
            raise PermissionError("awk system/getline/pipe/file-redirection is not permitted")
    for f in files:
        if f != "-":
            _check_ws_path(rt, f, write=False)


def _validate_grep(rt, args: list[str]) -> None:
    has_pat = any(a in ("-e", "-f", "--regexp", "--file") or a.startswith("--regexp=") or a.startswith("--file=") for a in args)
    seen_pat = has_pat
    val_opts = {"-A", "-B", "-C", "-m", "--max-count", "--include", "--exclude", "--exclude-dir", "--label", "--color", "--colour", "--binary-files", "-d", "-D"}
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            for f in args[i + 1:]:
                if f != "-":
                    _check_ws_path(rt, f, write=False)
            return
        if a in ("-e", "--regexp"):
            if i + 1 < len(args) and _DEP_RE.search(args[i + 1]):
                raise DependencyPathError("requested dependency path does not exist")
            i += 2
            continue
        if a in ("-f", "--file"):
            if i + 1 >= len(args):
                raise PermissionError("grep -f missing file")
            _check_ws_path(rt, args[i + 1], write=False, allow_glob=False)
            i += 2
            continue
        if a.startswith("--file="):
            _check_ws_path(rt, a.split("=", 1)[1], write=False, allow_glob=False)
            i += 1
            continue
        if a in val_opts:
            i += 2
            continue
        if a.startswith("-") and a != "-":
            i += 1
            continue
        if not seen_pat:
            seen_pat = True
            if _DEP_RE.search(a):
                raise DependencyPathError("requested dependency path does not exist")
        elif a != "-":
            _check_ws_path(rt, a, write=False)
        i += 1


def _validate_find(rt, args: list[str]) -> None:
    forbidden = {"-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
    for a in args:
        if a in forbidden:
            raise PermissionError(f"find option '{a}' is not permitted")
        if _DEP_RE.search(a):
            raise DependencyPathError("requested dependency path does not exist")
    is_delete = "-delete" in args
    # Leading non-option arguments before first predicate (-*, !, (, )) are search roots
    roots: list[str] = []
    for a in args:
        if a.startswith("-") or a in ("!", "(", ")"):
            break
        roots.append(a)
    for r in roots:
        _check_ws_path(rt, r, write=is_delete)


def _validate_generic_args(rt, cmd: str, args: list[str], is_write: bool) -> None:
    # Options taking a non-path value for common utilities
    non_path_val_opts = {
        "head": {"-n", "-c", "--lines", "--bytes"},
        "tail": {"-n", "-c", "--lines", "--bytes"},
        "cut": {"-d", "-f", "-b", "-c", "--delimiter", "--fields", "--bytes", "--characters"},
        "sort": {"-k", "-t", "--key", "--field-separator"},
        "uniq": {"-f", "-s", "-w"},
        "fold": {"-w", "--width"},
        "fmt": {"-w", "--width"},
        "mkdir": {"-m", "--mode"},
        "chmod": set(),
        "split": {"-l", "-b", "-C", "-a", "-d", "--lines", "--bytes"},
        "tar": set(),
    }
    skip_next = non_path_val_opts.get(cmd, set())
    i = 0
    saw_mode = False
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            while i < len(args):
                if args[i] != "-":
                    _check_ws_path(rt, args[i], write=is_write)
                i += 1
            return
        if cmd == "dd":
            if a.startswith("if="):
                _check_ws_path(rt, a[3:], write=False, allow_glob=False)
            elif a.startswith("of="):
                _check_ws_path(rt, a[3:], write=True, allow_glob=False)
            elif _DEP_RE.search(a):
                raise DependencyPathError("requested dependency path does not exist")
            i += 1
            continue
        if a in skip_next:
            i += 2
            continue
        if cmd == "sort" and a in ("-o", "--output"):
            if i + 1 >= len(args):
                raise PermissionError("sort -o missing output file")
            _check_ws_path(rt, args[i + 1], write=True, allow_glob=False)
            i += 2
            continue
        if a.startswith("-") and a != "-":
            # Check attached --file=/outside or -o/outside style paths
            if "=" in a:
                rhs = a.split("=", 1)[1]
                if _DEP_RE.search(rhs):
                    raise DependencyPathError("requested dependency path does not exist")
                if rhs.startswith("/") and not _is_write_sink(rhs):
                    raise PermissionError(f"option '{a}' references outside path")
                if ".." in Path(rhs).parts:
                    raise PermissionError(f"option '{a}' references parent directory")
            i += 1
            continue
        if cmd == "chmod" and not saw_mode:
            saw_mode = True
            i += 1
            continue
        if cmd == "tr":
            if _DEP_RE.search(a):
                raise DependencyPathError("requested dependency path does not exist")
            i += 1
            continue
        if cmd in ("head", "tail") and a.isdigit():
            i += 1
            continue
        if a != "-":
            _check_ws_path(rt, a, write=is_write)
        i += 1


def _extract_quoted_heredocs(command: str) -> tuple[str, dict[str, tuple[str, str]]]:
    """Extract single-quoted literal heredocs (<<'TAG' ... TAG) safely before tokenizing.

    Unquoted heredocs (<<TAG) and here-strings (<<<) remain rejected by _tokenize().
    """
    if "<<" not in command:
        return command, {}
    lines = command.split("\n")
    out_lines: list[str] = []
    heredocs: dict[str, tuple[str, str]] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        # Find a single-quoted heredoc operator outside quotes on this line
        in_s = False
        in_d = False
        found = None
        j = 0
        while j < len(line):
            c = line[j]
            if in_s:
                if c == "'":
                    in_s = False
                j += 1
                continue
            if in_d:
                if c == "\\" and j + 1 < len(line):
                    j += 2
                    continue
                if c == '"':
                    in_d = False
                j += 1
                continue
            if c == "\\" and j + 1 < len(line):
                j += 2
                continue
            if c == "'":
                in_s = True
                j += 1
                continue
            if c == '"':
                in_d = True
                j += 1
                continue
            if line.startswith("<<", j) and not line.startswith("<<<", j):
                m = _QUOTED_HEREDOC_RE.match(line, j)
                if m:
                    found = (j, m.end(), m.group(1))
                    break
            j += 1

        if not found:
            out_lines.append(line)
            i += 1
            continue

        start_pos, end_pos, tag = found
        # Ensure nothing dangerous like another heredoc on the same line
        if "<<" in line[end_pos:]:
            raise PermissionError("multiple heredocs on one line are not permitted")
        body_lines: list[str] = []
        i += 1
        closed = False
        while i < len(lines):
            if lines[i] == tag:
                closed = True
                i += 1
                break
            body_lines.append(lines[i])
            i += 1
        if not closed:
            raise PermissionError(f"unterminated heredoc '{tag}'")
        body = "\n".join(body_lines)
        if "\x00" in body:
            raise PermissionError("null byte is not permitted in heredoc")
        if _DEP_RE.search(body):
            raise DependencyPathError("requested dependency path does not exist")
        mark = f"__DYN_HEREDOC_{len(heredocs)}__"
        heredocs[mark] = (tag, body)
        out_lines.append(line[:start_pos] + " " + mark + " " + line[end_pos:])
    return "\n".join(out_lines), heredocs


def _validate_and_rewrite_segment(
    rt,
    seg_tokens: list[tuple[str, str, str]],
    allowed_vars: set[str],
    heredocs: dict[str, tuple[str, str]] | None = None,
) -> str:
    """Validate one simple command segment and return its safe rewritten shell string."""
    if not seg_tokens:
        return ""

    # 1. Validate variable references & extract redirections cleanly
    cmd_items: list[tuple[str, str]] = []  # (raw, val)
    redir_raws: list[str] = []
    seg_heredoc_marks: list[str] = []
    has_write_redir = False

    i = 0
    n = len(seg_tokens)
    while i < n:
        kind, raw, val = seg_tokens[i]
        _check_unquoted_var_refs(raw, allowed_vars)

        if kind == "word" and heredocs and val in heredocs and raw == val:
            seg_heredoc_marks.append(val)
            i += 1
            continue

        # Standalone fd duplication like 2>&1, 1>&2, >&2, 2>&-
        if kind == "word" and _FD_DUP_RE.match(val) and raw == val:
            redir_raws.append(raw)
            i += 1
            continue

        # Redirection operators (&>, &>>, >, >>, 2>, <) or attached (2>/dev/null, >out.txt)
        is_redir_op = (kind == "op" and val in ("&>", "&>>"))
        m = _REDIR_PREFIX_RE.match(val) if (kind == "word" and raw[:1] not in ("'", '"')) else None
        # Only treat as redirection if unquoted operator prefix appears in raw as well
        if m and not _REDIR_PREFIX_RE.match(raw):
            m = None
        if is_redir_op or m:
            if is_redir_op:
                op_part = val
                attached = ""
            else:
                op_part = val[:len(val) - len(m.group(1))]
                attached = m.group(1)
            is_input = "<" in op_part and ">" not in op_part
            if not is_input:
                has_write_redir = True
            if attached:
                target_val = attached
                target_raw = raw[len(op_part):]
                i += 1
            else:
                if i + 1 >= n:
                    raise PermissionError(f"missing target after redirection '{op_part}'")
                _, target_raw, target_val = seg_tokens[i + 1]
                _check_unquoted_var_refs(target_raw, allowed_vars)
                i += 2
            if not _is_write_sink(target_val):
                _check_ws_path(rt, target_val, write=not is_input, allow_glob=False)
            redir_raws.append(f"{op_part} {target_raw}")
            continue

        cmd_items.append((raw, val))
        i += 1

    if not cmd_items:
        if seg_heredoc_marks:
            raise PermissionError("heredoc requires python/python3 or cat")
        return " ".join(redir_raws)

    # 2. Handle leading shell keywords (if/then/else/fi/for/do/done/!) and env assignments
    idx = 0
    prefix_raws: list[str] = []
    shell_kw = {"if", "then", "else", "elif", "fi", "do", "done", "!", "for", "while", "until"}
    while idx < len(cmd_items):
        raw, val = cmd_items[idx]
        if val == "for":
            # Parse `for VAR in ITEMS...`
            if idx + 2 >= len(cmd_items) or cmd_items[idx + 2][1] != "in":
                raise PermissionError("unsupported 'for' loop syntax")
            var_name = cmd_items[idx + 1][1]
            if not re.match(r"^[A-Za-z_][A-Za-z_0-9]*$", var_name) or var_name in _FORBIDDEN_ASSIGN_VARS:
                raise PermissionError(f"invalid loop variable '{var_name}'")
            allowed_vars.add(var_name)
            for item_raw, item_val in cmd_items[idx + 3:]:
                _check_ws_path(rt, item_val, write=False)
            return " ".join(r for r, _ in cmd_items) + (" " + " ".join(redir_raws) if redir_raws else "")
        if val in shell_kw:
            prefix_raws.append(raw)
            idx += 1
            continue
        m_assign = _ASSIGN_RE.match(val)
        if m_assign and raw[:1] not in ("'", '"'):
            k, v = m_assign.groups()
            if k in _FORBIDDEN_ASSIGN_VARS:
                raise PermissionError(f"modifying environment variable '{k}' is not permitted")
            if _DEP_RE.search(v):
                raise DependencyPathError("requested dependency path does not exist")
            if ".." in Path(v).parts or (v.startswith("/") and not _is_write_sink(v)):
                raise PermissionError(f"variable assignment '{k}' cannot reference outside path")
            prefix_raws.append(raw)
            idx += 1
            continue
        break

    if idx >= len(cmd_items):
        return " ".join(prefix_raws + redir_raws)

    # 3. Unwrap safe command wrappers (timeout / env / time / nice / stdbuf / command / xargs)
    in_xargs = False
    while idx < len(cmd_items):
        raw, val = cmd_items[idx]
        base = os.path.basename(val)
        if base in _BASH_DENY_FIRST:
            raise PermissionError(f"program '{base}' is not permitted in this workspace")
        if base == "timeout":
            prefix_raws.append(raw)
            idx += 1
            while idx < len(cmd_items) and cmd_items[idx][1].startswith("-"):
                opt_raw, opt_val = cmd_items[idx]
                prefix_raws.append(opt_raw)
                idx += 1
                if opt_val in _TIMEOUT_VALUE_OPTS and idx < len(cmd_items):
                    prefix_raws.append(cmd_items[idx][0])
                    idx += 1
            if idx < len(cmd_items) and _DURATION_RE.match(cmd_items[idx][1]):
                prefix_raws.append(cmd_items[idx][0])
                idx += 1
            continue
        if base in _WRAPPERS:
            if base == "xargs":
                in_xargs = True
            prefix_raws.append(raw)
            idx += 1
            while idx < len(cmd_items):
                t_raw, t_val = cmd_items[idx]
                if t_val.startswith("-") or t_val.isdigit():
                    if base == "env" and t_val in ("-i", "--ignore-environment", "-u", "--unset"):
                        raise PermissionError(f"env option '{t_val}' is not permitted")
                    prefix_raws.append(t_raw)
                    idx += 1
                    continue
                m_a = _ASSIGN_RE.match(t_val)
                if base == "env" and m_a:
                    k, v = m_a.groups()
                    if k in _FORBIDDEN_ASSIGN_VARS:
                        raise PermissionError(f"modifying environment variable '{k}' is not permitted")
                    if ".." in Path(v).parts or (v.startswith("/") and not _is_write_sink(v)):
                        raise PermissionError(f"env assignment '{k}' references outside path")
                    prefix_raws.append(t_raw)
                    idx += 1
                    continue
                break
            continue
        break

    if idx >= len(cmd_items):
        # e.g., bare `env`
        return " ".join(prefix_raws + redir_raws)

    cmd_raw, cmd_val = cmd_items[idx]
    arg_items = cmd_items[idx + 1:]
    args = [v for _, v in arg_items]
    base = os.path.basename(cmd_val)

    # Only the selected Python interpreter may be invoked by an explicit path.
    if "/" in cmd_val:
        if cmd_val == rt.sandbox_python:
            base = "python"
        else:
            raise PermissionError(f"executing program by path '{cmd_val}' is not permitted; use bare command name")

    if base in _BASH_DENY_FIRST:
        raise PermissionError(f"program '{base}' is not permitted in this workspace")

    if in_xargs and (base in _BASH_WRITE_BY_ARG or base in ("python", "python3", "sed", "awk", "find", "node")):
        raise PermissionError(f"xargs with '{base}' is not permitted")

    # 4. Command-specific validation and safe rewriting
    rewritten_cmd = cmd_raw

    if base in ("python", "python3"):
        is_runtime = bool(args) and (args[0] in _TRUSTED_RUNTIME_SCRIPTS or (args[0].startswith("./") and args[0][2:] in _TRUSTED_RUNTIME_SCRIPTS))
        if is_runtime:
            _validate_runtime_python(rt, args[0], args[1:])
            rewritten_cmd = shlex.quote(rt.sandbox_python)
        else:
            _validate_helper_python(rt, args)
            rewritten_cmd = (
                f"env CODE2LIVEDECK_PY_GUARD_WS={shlex.quote(str(rt.ws))} "
                f"CODE2LIVEDECK_PY_GUARD_RUNTIME={shlex.quote(str(rt.runtime))} "
                f"PYTHONPATH={shlex.quote(_PY_GUARD_DIR)} "
                f"{shlex.quote(rt.sandbox_python)}"
            )
    elif base == "jq":
        seen_filter = any(a in ("-f", "--from-file") for a in args)
        i_jq = 0
        while i_jq < len(args):
            a = args[i_jq]
            if a in ("-f", "--from-file"):
                if i_jq + 1 >= len(args):
                    raise PermissionError("jq -f missing filter file")
                _check_ws_path(rt, args[i_jq + 1], write=False, allow_glob=False)
                i_jq += 2
                continue
            if a in ("--arg", "--argjson"):
                i_jq += 3
                continue
            if a in ("--slurpfile", "--rawfile"):
                if i_jq + 2 >= len(args):
                    raise PermissionError(f"jq {a} missing arguments")
                _check_ws_path(rt, args[i_jq + 2], write=False, allow_glob=False)
                i_jq += 3
                continue
            if a.startswith("-") and a != "-":
                i_jq += 1
                continue
            if not seen_filter:
                seen_filter = True
                if _DEP_RE.search(a):
                    raise DependencyPathError("requested dependency path does not exist")
            elif a != "-":
                _check_ws_path(rt, a, write=False)
            i_jq += 1
    elif base == "node":
        if args in (["-v"], ["--version"]):
            pass
        elif len(args) == 2 and args[0] == "--check":
            _check_ws_path(rt, args[1], write=False, allow_glob=False)
        else:
            raise PermissionError("node only supports --version and --check <file>; use python3 for workspace scripts")
    elif base == "cd":
        if len(args) != 1 or args[0] == "-":
            raise PermissionError("cd requires a single relative directory inside the working directory")
        _check_ws_path(rt, args[0], write=False, allow_glob=False)
    elif base == "sleep":
        if len(args) != 1:
            raise PermissionError("sleep requires a single duration in seconds")
        try:
            sec = float(args[0])
        except ValueError as ex:
            raise PermissionError("sleep requires a numeric duration") from ex
        if not 0 <= sec <= 30:
            raise PermissionError("sleep duration must be between 0 and 30 seconds")
    elif base in ("pwd", "true", "false"):
        if args:
            raise PermissionError(f"{base} takes no arguments")
    elif base == "date":
        for a in args:
            if _DEP_RE.search(a):
                raise DependencyPathError("requested dependency path does not exist")
            if a in ("-s", "--set", "-f", "--file"):
                raise PermissionError(f"date option '{a}' is not permitted")
    elif base in ("echo", "printf"):
        for a in args:
            if _DEP_RE.search(a):
                raise DependencyPathError("requested dependency path does not exist")
    elif base == "which":
        for a in args:
            if "/" in a or ".." in a or _DEP_RE.search(a):
                raise PermissionError(f"which argument '{a}' is not permitted")
    elif base == "sed":
        _validate_sed(rt, args)
    elif base in ("awk", "gawk", "mawk"):
        _validate_awk(rt, args)
    elif base in ("grep", "egrep", "fgrep"):
        _validate_grep(rt, args)
    elif base == "find":
        _validate_find(rt, args)
    else:
        _validate_generic_args(rt, base, args, is_write=(base in _BASH_WRITE_BY_ARG))

    tail = [r for r, _ in arg_items]
    if seg_heredoc_marks:
        if len(seg_heredoc_marks) > 1:
            raise PermissionError("multiple heredocs in one command are not permitted")
        if base not in ("python", "python3") and not (base == "cat" and has_write_redir and not args):
            raise PermissionError(f"heredoc is only permitted with python/python3 or 'cat > <workspace_file>', not '{base}'")
        tag, body = heredocs[seg_heredoc_marks[0]]
        line_cmd = " ".join(prefix_raws + [rewritten_cmd] + tail + redir_raws + [f"<<'{tag}'"])
        return f"{line_cmd}\n{body}\n{tag}"
    return " ".join(prefix_raws + [rewritten_cmd] + tail + redir_raws)


def parse(rt, command: str) -> str:
    """Validate command against all sandbox guards and return rewritten bash string."""
    if not isinstance(command, str) or not command.strip():
        raise PermissionError("command must be a non-empty string")
    stripped_cmd, heredocs = _extract_quoted_heredocs(command)
    tokens = _tokenize(stripped_cmd)
    if not tokens:
        raise PermissionError("command must be a non-empty string")

    allowed_vars: set[str] = set()
    segments: list[tuple[str | None, list[tuple[str, str, str]]]] = []
    cur: list[tuple[str, str, str]] = []
    join_op: str | None = None

    for tok in tokens:
        if tok[0] == "op" and tok[1] in ("&&", "||", ";", "|", "\n"):
            if cur:
                segments.append((join_op, cur))
                cur = []
                join_op = tok[1]
            elif tok[1] in (";", "\n"):
                continue
            else:
                raise PermissionError(f"unexpected operator '{tok[1]}'")
        else:
            cur.append(tok)
    if cur:
        segments.append((join_op, cur))
    if not segments:
        raise PermissionError("empty command")

    parts: list[str] = []
    for join, seg in segments:
        rewritten = _validate_and_rewrite_segment(rt, seg, allowed_vars, heredocs)
        if join is not None:
            if parts and "\n" in parts[-1]:
                if join in (";", "\n"):
                    parts.append("\n")
                else:
                    raise PermissionError(f"operator '{join}' cannot immediately follow a heredoc body; use a newline")
            else:
                parts.append(" " + join + " " if join != "\n" else "\n")
        parts.append(rewritten)
    return "".join(parts)


def _check_no_symlinks(ws: Path) -> None:
    for p in ws.rglob("*"):
        if p.is_symlink():
            raise PermissionError(f"symlinks are not permitted in workspace: {p.relative_to(ws)}")


def run(rt, command: str) -> str:
    try:
        _check_no_symlinks(rt.ws)
        rewritten = parse(rt, command)
    except DependencyPathError:
        rt.audit.append({"event": "dependency_shell_attempt", "command": command})
        return "bash error: requested path does not exist."
    except PermissionError as e:
        return f"bash error: {e}"

    proc = subprocess.Popen(
        ["/bin/bash", "--noprofile", "--norc", "-c", rewritten],
        cwd=rt.ws,
        env=environment(rt),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=400)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        return "bash error: command exceeded the 400s timeout."
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        raise

    # Post-check: ensure no command created a symlink inside ws
    try:
        _check_no_symlinks(rt.ws)
    except PermissionError as e:
        return f"bash error: {e}"

    rt.audit.append({"event": "bash_exit", "code": proc.returncode, "backend": "local"})
    text = (out or "") + ("\n[stderr]\n" + err if err else "")
    text = text.strip()
    if not text:
        text = f"Exit code: {proc.returncode}"
    if len(text) > 7800:
        text = text[:7800] + "\n[output truncated]"
    return text
