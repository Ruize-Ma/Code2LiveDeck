"""Workspace audit guard for helper Python invocations under local sandbox.

Activated ONLY when CODE2LIVEDECK_PY_GUARD_WS is set in the child environment.
Blocks network access, subprocess/signal escapes, symlinks, out-of-workspace
reads/writes, writes to read-only runtime/, and access to internal _trace/
or dependency paths (skills/references).
"""
import errno
import os
import sys
import threading

_WS_ENV = os.environ.get("CODE2LIVEDECK_PY_GUARD_WS")
if _WS_ENV:
    _WS = os.path.realpath(_WS_ENV)
    _WS_RUNTIME = os.path.realpath(os.path.join(_WS, "runtime"))
    _WS_TRACE = os.path.realpath(os.path.join(_WS, "_trace"))
    _WS_SCRATCH = os.path.realpath(os.path.join(_WS, "_scratch"))
    _RUNTIME_RO = os.path.realpath(os.environ["CODE2LIVEDECK_PY_GUARD_RUNTIME"]) if os.environ.get("CODE2LIVEDECK_PY_GUARD_RUNTIME") else ""
    _TMP_RW = os.path.realpath(os.environ["TMPDIR"]) if os.environ.get("TMPDIR") else ""
    _GUARD_DIR = os.path.realpath(os.path.dirname(__file__))

    # Standard read-only locations needed by Python interpreter / stdlib / site-packages.
    _RO_SYSTEM_PREFIXES = tuple(dict.fromkeys(
        os.path.realpath(p) for p in (
            sys.prefix,
            sys.base_prefix,
            sys.exec_prefix,
            sys.base_exec_prefix,
            os.path.dirname(os.path.dirname(os.path.realpath(sys.executable))),
            _GUARD_DIR,
            "/usr/lib",
            "/usr/lib64",
            "/lib",
            "/lib64",
            "/usr/share/zoneinfo",
            "/usr/share/locale",
            "/etc/ld.so.cache",
            "/etc/localtime",
            "/proc/self",
            "/proc/cpuinfo",
            "/proc/meminfo",
        ) if p
    ))
    _DEV_RO = {"/dev/null", "/dev/zero", "/dev/urandom", "/dev/random", "/dev/stdout", "/dev/stderr"}
    _DEV_RW = {"/dev/null", "/dev/zero", "/dev/stdout", "/dev/stderr"}
    _WRITE_O_FLAGS = (
        getattr(os, "O_WRONLY", 1)
        | getattr(os, "O_RDWR", 2)
        | getattr(os, "O_CREAT", 64)
        | getattr(os, "O_TRUNC", 512)
        | getattr(os, "O_APPEND", 1024)
    )
    _LOCAL = threading.local()

    def _under(path: str, root: str) -> bool:
        return bool(root) and (path == root or path.startswith(root + os.sep))

    def _norm(raw) -> str | None:
        if raw is None or isinstance(raw, int):
            return None
        if isinstance(raw, bytes):
            s = os.fsdecode(raw)
        elif hasattr(raw, "__fspath__"):
            s = os.fsdecode(os.fspath(raw))
        else:
            s = str(raw)
        if not s:
            return None
        return os.path.realpath(s)

    def _has_forbidden_segment(raw) -> bool:
        if raw is None or isinstance(raw, int):
            return False
        s = os.fsdecode(raw) if isinstance(raw, (bytes, os.PathLike)) else str(raw)
        parts = [p for p in s.replace("\\", "/").split("/") if p]
        return any(p in {"skills", "references", "_trace"} for p in parts)

    def _is_writable(raw) -> bool:
        if _has_forbidden_segment(raw):
            return False
        rp = _norm(raw)
        if rp is None:
            return True
        if rp in _DEV_RW:
            return True
        if _under(rp, _WS_RUNTIME) or _under(rp, _WS_TRACE) or _under(rp, _WS_SCRATCH):
            return False
        if _under(rp, _WS):
            return True
        if _TMP_RW and _under(rp, _TMP_RW):
            return True
        return False

    def _is_readable(raw) -> bool:
        if _has_forbidden_segment(raw):
            return False
        rp = _norm(raw)
        if rp is None:
            return True
        if rp in _DEV_RO:
            return True
        if _under(rp, _WS_TRACE) or _under(rp, _WS_SCRATCH):
            return False
        if _under(rp, _WS):
            return True
        if _RUNTIME_RO and _under(rp, _RUNTIME_RO):
            return True
        if _TMP_RW and _under(rp, _TMP_RW):
            return True
        for prefix in _RO_SYSTEM_PREFIXES:
            if _under(rp, prefix):
                return True
        return False

    _DENY_NETWORK = frozenset({
        "socket.connect",
        "socket.getaddrinfo",
        "socket.getnameinfo",
        "socket.gethostbyname",
        "socket.gethostbyname_ex",
        "socket.gethostbyaddr",
        "socket.bind",
        "socket.sendmsg",
        "socket.sendto",
        "urllib.Request",
        "http.client.connect",
        "ftplib.connect",
        "smtplib.connect",
        "poplib.connect",
        "imaplib.open",
        "telnetlib.open",
        "webbrowser.open",
    })
    _DENY_PROCESS = frozenset({
        "subprocess.Popen",
        "os.system",
        "os.posix_spawn",
        "os.exec",
        "os.fork",
        "os.forkpty",
        "os.kill",
        "os.killpg",
        "pty.spawn",
        "ctypes.dlopen",
        "ctypes.dlsym",
    })

    def _audit_hook(event: str, args: tuple) -> None:
        if getattr(_LOCAL, "busy", False):
            return
        _LOCAL.busy = True
        try:
            if event in _DENY_NETWORK:
                raise PermissionError(errno.EACCES, f"network access is disabled in workspace python ({event})")
            if event in _DENY_PROCESS:
                raise PermissionError(errno.EACCES, f"process/system control is disabled in workspace python ({event})")
            if event in {"os.symlink", "os.link", "os.chown"}:
                raise PermissionError(errno.EACCES, f"operation is disabled in workspace python ({event})")

            if event == "open":
                path, mode, flags = args[0], args[1], args[2]
                is_write = False
                if isinstance(mode, str) and any(c in mode for c in "wax+"):
                    is_write = True
                if isinstance(flags, int) and (flags & _WRITE_O_FLAGS):
                    is_write = True
                if is_write:
                    if not _is_writable(path):
                        raise PermissionError(errno.EACCES, f"write outside workspace or to read-only path: {path}")
                else:
                    if not _is_readable(path):
                        raise PermissionError(errno.EACCES, f"read outside workspace is not permitted: {path}")
            elif event in {"os.listdir", "os.scandir"}:
                path = args[0] if args else "."
                if path is not None and not _is_readable(path):
                    raise PermissionError(errno.EACCES, f"directory access outside workspace is not permitted: {path}")
            elif event == "os.chdir":
                path = args[0]
                if not _is_writable(path) and not _under(_norm(path) or "", _WS):
                    raise PermissionError(errno.EACCES, f"chdir outside workspace is not permitted: {path}")
            elif event in {"os.remove", "os.unlink", "os.rmdir", "os.mkdir", "os.chmod", "os.truncate", "shutil.rmtree"}:
                path = args[0]
                if not _is_writable(path):
                    raise PermissionError(errno.EACCES, f"modify outside workspace or read-only path: {path}")
            elif event in {"os.rename", "os.replace", "shutil.move"}:
                src, dst = args[0], args[1]
                if not _is_writable(src) or not _is_writable(dst):
                    raise PermissionError(errno.EACCES, f"move/rename outside workspace or read-only path: {src} -> {dst}")
            elif event == "shutil.copyfile":
                src, dst = args[0], args[1]
                if not _is_readable(src) or not _is_writable(dst):
                    raise PermissionError(errno.EACCES, f"copy outside workspace or to read-only path: {src} -> {dst}")
        finally:
            _LOCAL.busy = False

    sys.addaudithook(_audit_hook)
