"""Turn public multi-agent coding benchmarks into ShareWave projects.

A loader reads a local checkout of the benchmark and yields `Instance` objects; `create` turns one into a
project that any agent adapter can work on, and `gold_replay` runs it with the benchmark's own reference
patches instead of agents.  Add a benchmark by writing one loader and registering it in LOADERS.

Only Django pairs from STALE-bench can be graded without Docker.  The other loaders give agents the task text,
and grading has to go through the benchmark's own images and scripts.
"""
from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ..core.coordinator import Coordinator


@dataclass
class Part:
    id: str
    title: str
    brief: str
    files: list[str] = field(default_factory=list)
    gold: str = ""           # reference patch; never shown to an agent
    tests: str = ""          # hidden tests as a patch
    check: str = ""          # command run at the merge gate, "" when only the official grader can judge


@dataclass
class Instance:
    id: str
    source: str
    repo_url: str
    base_commit: str
    parts: list[Part]
    grader: str              # "local" or what the official grader needs


def stale_bench(root: Path) -> Iterator[Instance]:
    """STALE-bench Django pairs (arXiv 2609.25396).  Reference patches and Django's own test runner."""
    for line in (root / "instances" / "django.jsonl").read_text().splitlines():
        d = json.loads(line)
        parts = []
        for pr in d["prs"]:
            p = root / "patches" / "django" / f"pr{pr}"
            m = json.loads((p / "meta.json").read_text())
            parts.append(Part(f"pr{pr}", m["title"], m.get("body") or m["title"], [f for f in m["code_files"] if f.endswith(".py")],
                              (p / "code.patch").read_text(), (p / "test.patch").read_text(),
                              "{python} tests/runtests.py --parallel=1 " + " ".join(m["labels"])))
        yield Instance(d["id"], "STALE-bench", "https://github.com/django/django", d["base_commit"], parts, "local")


def cooperbench(root: Path) -> Iterator[Instance]:
    """CooperBench (arXiv 2601.13295).  Two features of one pull request; graded in its Docker images."""
    for t in json.loads((root / "dataset" / "subsets" / "all.json").read_text())["tasks"]:
        d = root / "dataset" / t["repo"] / f"task{t['task_id']}"
        setup = (d / "setup.sh").read_text()
        url = re.search(r"https://github\.com/[\w.-]+/[\w.-]+", setup)
        base = re.search(r"BASE_COMMIT=\"?([0-9a-f]{7,40})", setup)
        if not url or not base:
            continue
        for a, b in t["pairs"]:
            parts = []
            for n in (a, b):
                f = d / f"feature{n}"
                gold = (f / "feature.patch").read_text(errors="replace")
                parts.append(Part(f"feature{n}", f"Feature {n}", (f / "feature.md").read_text(errors="replace"),
                                  re.findall(r"^\+\+\+ b/(.+)$", gold, re.M), gold, (f / "tests.patch").read_text(errors="replace")))
            yield Instance(f"{t['repo']}-{t['task_id']}-{a}-{b}", "CooperBench", url[0].removesuffix(".git"), base[1], parts,
                           "Docker image akhatua/cooperbench-*")


def parallact(root: Path) -> Iterator[Instance]:
    """ParallACT code-editing instances (arXiv 2611.00314).  Built on SWE-bench Pro images."""
    for f in sorted((root / "dataset").glob("v2/generated/*/*.json")):
        d = json.loads(f.read_text())
        parts = [Part(f"agent-{x.lower()}", f"Agent {x} task", d[f"agent{x}_problem_statement"],
                      re.findall(r"^\+\+\+ b/(.+)$", d[f"agent{x}_solution"], re.M), d[f"agent{x}_solution"],
                      d[f"agent{x}_test_patch"]) for x in "AB" if f"agent{x}_problem_statement" in d]
        if len(parts) == 2:
            yield Instance(d["instance_id"], f"ParallACT {d['family']}", f"https://github.com/{d['repo']}",
                           d["base_commit"], parts, "SWE-bench Pro Docker images")


LOADERS = {"stale-bench": stale_bench, "cooperbench": cooperbench, "parallact": parallact}


def checkout(inst: Instance, into: Path) -> Path:
    """Fetch only the base commit and commit it as the root of a fresh repository."""
    into.mkdir(parents=True)
    g = lambda *a: subprocess.run(["git", "-C", str(into), *a], check=True, capture_output=True, text=True)
    g("init", "-q", "-b", "main")
    g("fetch", "-q", "--depth", "1", inst.repo_url, inst.base_commit)
    g("checkout", "-q", "-B", "main", "FETCH_HEAD")
    return into


def create(co: Coordinator, project: str, inst: Instance, source: Path) -> list[str]:
    co.create_project(project, f"{inst.source}: {inst.id}", "Finish both tasks so that they work together", str(source))
    for i, p in enumerate(inst.parts):
        co.add_agent(project, f"agent{i + 1}", "unassigned", [])
        co.add_task(project, p.id, p.title[:200], p.brief, p.check, components=p.files)
    return [p.id for p in inst.parts]


def _apply(tree: Path, patch: str) -> None:
    subprocess.run(["git", "-C", str(tree), "apply", "--whitespace=nowarn", "-C1", "-"], input=patch, text=True, check=True,
                   capture_output=True)


def gold_replay(co: Coordinator, project: str, inst: Instance, source: Path) -> dict:
    """Both reference patches are written at the same base; the second lands without having seen the first.

    This measures the runtime and the benchmark, not any agent: a failure means two correct changes do not
    work together, or do not merge.
    """
    create(co, project, inst, source)
    cl = [co.claim(project, f"agent{i + 1}", p.id) for i, p in enumerate(inst.parts)]
    for c, p in zip(cl, inst.parts):
        _apply(Path(c["worktree"]), p.gold)
        _apply(Path(c["worktree"]), p.tests)
    first = co.submit(project, "agent1", inst.parts[0].id, cl[0]["fence"], "reference patch")
    d = co.check_in(project, "agent2", inst.parts[1].id, cl[1]["fence"], 1.0, 20_000, at_gate=True)
    alone = co._test(Path(cl[1]["worktree"]), inst.parts[1].check)[0]
    second = co.submit(project, "agent2", inst.parts[1].id, cl[1]["fence"], "reference patch")
    text = "merge conflict" in second["log"]
    return {"id": inst.id, "first_passes": first["passed"], "second_passes_alone": alone, "second_passes_merged": second["passed"],
            "text_conflict": text, "decision": d["action"], "p_harm": d["p_harm"], "stale_changes": second["stale_changes"],
            "log": "" if second["passed"] else second["log"][-600:]}
