"""Run commands with no network, bounded resources and a scrubbed environment.

Uses Linux namespaces when the host allows them.  `isolation()` reports what is
actually in force so callers can refuse to run untrusted code without it.  This
is defence in depth, not a virtual machine: the filesystem stays visible.
"""
from __future__ import annotations

import functools
import os
import resource
import shutil
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class RunResult:
    code: int
    out: str
    timed_out: bool = False


@functools.lru_cache(maxsize=1)
def isolation() -> str:
    if shutil.which("unshare"):
        for flags in (["-n"], ["-rn"]):
            try:
                if subprocess.run(["unshare", *flags, "true"], capture_output=True, timeout=10).returncode == 0:
                    return " ".join(["unshare", *flags])
            except (OSError, subprocess.SubprocessError):
                pass
    return "none"


def run(cmd: list[str], cwd: str | Path, timeout: float = 120, mem_mb: int = 4096,
        env: dict[str, str] | None = None, network: bool = False,
        require_isolation: bool = False) -> RunResult:
    iso = isolation()
    if require_isolation and iso == "none":
        raise RuntimeError("network isolation is unavailable on this host; refusing to run untrusted code")
    full = cmd if network or iso == "none" else iso.split() + cmd
    clean = {"PATH": os.environ.get("PATH", ""), "HOME": "/tmp", "LANG": "C.UTF-8",
             "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", **(env or {})}

    def limits() -> None:
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mem_mb << 20, mem_mb << 20))
        except (ValueError, OSError):
            pass  # macOS rejects this limit
        resource.setrlimit(resource.RLIMIT_FSIZE, (256 << 20, 256 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (int(timeout) + 5, int(timeout) + 5))

    p = subprocess.Popen(full, cwd=cwd, env=clean, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, errors="replace", start_new_session=True, preexec_fn=limits)
    try:
        out, _ = p.communicate(timeout=timeout)
        return RunResult(p.returncode, out)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
        return RunResult(-9, out, True)
