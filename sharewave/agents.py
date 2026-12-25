"""Provider adapters and the fleet runner.

Adapters only use documented command-line flags.  They never enable permission bypass modes.
A live adapter that is missing or signed out raises `Unavailable`; it is never replaced by the
simulated agent.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .core.coordinator import Coordinator
from .core.store import StoreError


class Unavailable(RuntimeError):
    pass


@dataclass
class Result:
    ok: bool
    text: str
    tokens: float = 0.0
    raw: dict = field(default_factory=dict)


def mcp_command(home: Path, project: str, agent: str) -> tuple[str, list[str]]:
    return sys.executable, ["-m", "sharewave", "--home", str(Path(home).resolve()), "mcp", project, agent]


PROMPT = """You are agent {agent} on a shared repository. Your worktree is {worktree}. Task {task} (fence {fence}): {title}

{brief}

Current requirements:
{requirements}

Use the sharewave tools: check_in before each major step (task={task!r}, fence={fence}), refresh when told to,
check_in with at_gate=true when finished, then submit. Your own check command is: {check}
Do not push, merge, publish or touch anything outside the worktree."""


def prompt_for(agent: str, c: dict) -> str:
    return PROMPT.format(agent=agent, requirements="\n".join(f"- {q['key']} (rev {q['rev']}): {q['text']}"
                                                            for q in c["requirements"]) or "- none",
                         **{k: c[k] for k in ("worktree", "task", "fence", "title", "brief", "check")})


class CliAdapter:
    """Run a command-line coding agent once, inside one worktree."""
    provider, binary = "command", ""

    def __init__(self, binary: str | None = None, model: str | None = None, timeout: float = 1800):
        self.binary, self.model, self.timeout = binary or self.binary, model, timeout

    def available(self) -> bool:
        return shutil.which(self.binary) is not None

    def command(self, prompt: str, tree: Path, home: Path, project: str, agent: str) -> list[str]:
        raise NotImplementedError

    def environment(self, home: Path, project: str, agent: str) -> dict[str, str]:
        root = str(Path(__file__).resolve().parent.parent)
        return {**os.environ, "PYTHONPATH": root + os.pathsep + os.environ.get("PYTHONPATH", "")}

    def parse(self, out: str, code: int) -> Result:
        return Result(code == 0, out[-4000:])

    def run(self, co: Coordinator, project: str, agent: str, claim: dict) -> Result:
        if not self.available():
            raise Unavailable(f"{self.binary} is not installed")
        tree = Path(claim["worktree"])
        cmd = self.command(prompt_for(agent, claim), tree, co.home, project, agent)
        try:
            p = subprocess.run(cmd, cwd=tree, env=self.environment(co.home, project, agent), stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, errors="replace", timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return Result(False, f"{self.provider} timed out after {self.timeout:.0f} s")
        r = self.parse(p.stdout, p.returncode)
        low = (r.text + p.stderr).lower()
        if not r.ok and any(s in low for s in ("not logged in", "authentication error", "isn't signed in",
                                               "invalid api key", "please run /login", "401 unauthorized")):
            raise Unavailable(f"{self.provider} is not signed in here")
        return r


class ClaudeCode(CliAdapter):
    provider, binary = "claude-code", "claude"

    def command(self, prompt, tree, home, project, agent):
        cmd, args = mcp_command(home, project, agent)
        cfg = json.dumps({"mcpServers": {"sharewave": {"command": cmd, "args": args}}})
        full = [self.binary, "-p", prompt, "--output-format", "json", "--mcp-config", cfg, "--strict-mcp-config",
                "--permission-mode", "acceptEdits", "--allowedTools",
                "Read,Edit,Write,Glob,Grep,mcp__sharewave,Bash(python -m pytest:*)"]
        return full + (["--model", self.model] if self.model else [])

    def parse(self, out, code):
        try:
            d = json.loads(out)
        except ValueError:
            return Result(False, out[-4000:])
        u = d.get("usage", {})
        n = sum(u.get(k, 0) or 0 for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens"))
        return Result(code == 0 and not d.get("is_error"), str(d.get("result", "")), n, d)


class CodexCli(CliAdapter):
    provider, binary = "codex", "codex"

    def environment(self, home, project, agent):
        """A private CODEX_HOME carries the MCP entry, so the user's own configuration is never edited."""
        env = super().environment(home, project, agent)
        src = Path(env.get("CODEX_HOME", Path.home() / ".codex"))
        dst = Path(home) / "codex" / f"{project}-{agent}"
        dst.mkdir(parents=True, exist_ok=True)
        if (src / "auth.json").exists() and not (dst / "auth.json").exists():
            (dst / "auth.json").symlink_to(src / "auth.json")
        cmd, args = mcp_command(home, project, agent)
        (dst / "config.toml").write_text(
            f"[mcp_servers.sharewave]\ncommand = {json.dumps(cmd)}\nargs = {json.dumps(args)}\n"
            f"env = {{ PYTHONPATH = {json.dumps(env['PYTHONPATH'])} }}\n")
        return {**env, "CODEX_HOME": str(dst)}

    def command(self, prompt, tree, home, project, agent):
        return [self.binary, "exec", "--json", "--sandbox", "workspace-write", "--cd", str(tree),
                *(["--model", self.model] if self.model else []), prompt]

    def parse(self, out, code):
        text, tokens = "", 0.0
        for line in out.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "item.completed" and e.get("item", {}).get("type") == "agent_message":
                text = e["item"].get("text", "")
            elif e.get("type") == "turn.completed":
                u = e.get("usage", {})
                tokens += u.get("input_tokens", 0) - u.get("cached_input_tokens", 0) + u.get("output_tokens", 0)
            elif e.get("type") in ("error", "turn.failed"):
                text = json.dumps(e)
        return Result(code == 0, text or out[-2000:], tokens)


class Simulated:
    """Deterministic agent.  `script(task, tree, refreshed)` edits files; no model is involved."""
    provider = "simulated"

    def __init__(self, script: Callable[[str, Path, bool], None], steps: int = 3,
                 pause: Callable[[str, int], None] | None = None):
        self.script, self.steps, self.pause = script, steps, pause

    def available(self) -> bool:
        return True

    def run(self, co, project, agent, claim) -> Result:
        t, f, tree = claim["task"], claim["fence"], Path(claim["worktree"])
        self.script(t, tree, False)
        for i in range(1, self.steps + 1):
            if self.pause:
                self.pause(t, i)
            d = co.check_in(project, agent, t, f, i / self.steps, 1000, at_gate=i == self.steps)
            if d["action"] == "refresh":
                co.refresh(project, agent, t, f)
                self.script(t, tree, True)
        for _ in range(3):
            if co.submit(project, agent, t, f, "simulated work")["passed"]:
                return Result(True, "done")
            co.refresh(project, agent, t, f)
            self.script(t, tree, True)
        return Result(False, "gate kept failing")


ADAPTERS = {"claude-code": ClaudeCode, "codex": CodexCli}


def run_fleet(co: Coordinator, project: str, fleet: dict[str, object], max_tasks: int = 100) -> list[dict]:
    """Drive every agent in its own thread until nothing is ready and nothing is running."""
    log: list[dict] = []
    stop = threading.Event()

    def work(agent, adapter):
        n = 0
        while n < max_tasks and not stop.is_set():
            try:
                c = co.claim(project, agent)
            except StoreError as e:
                if e.code != "nothing_ready":
                    raise
                busy = co.store.one("SELECT COUNT(*) n FROM tasks WHERE project=? AND state IN ('running','submitted')",
                                    project)["n"]
                if not busy:
                    return
                stop.wait(0.2)
                continue
            n += 1
            try:
                r = adapter.run(co, project, agent, c)
                if r.ok and co.task(project, c["task"])["state"] == "running":
                    r.ok = co.submit(project, agent, c["task"], c["fence"], r.text[:200])["passed"]
                log.append({"agent": agent, "task": c["task"], "ok": r.ok, "tokens": r.tokens, "text": r.text[-500:]})
                if not r.ok and co.task(project, c["task"])["state"] != "done":
                    co.release(project, agent, c["task"], c["fence"])
                    return
            except Unavailable as e:
                log.append({"agent": agent, "task": c["task"], "ok": False, "unavailable": str(e)})
                co.release(project, agent, c["task"], c["fence"])
                return
            except StoreError as e:
                log.append({"agent": agent, "task": c["task"], "ok": False, "text": f"{e.code}: {e}"})
                if e.code != "lease_lost":
                    return

    ts = [threading.Thread(target=work, args=x) for x in fleet.items()]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return log
