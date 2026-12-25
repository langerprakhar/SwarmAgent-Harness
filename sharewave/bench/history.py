"""Mine naturally occurring staleness from public Git histories.

For a real commit A with parent P we build the tree "P plus A's library changes".
Every test module at P is a real consumer written against P's interfaces, i.e. a
consumer whose view is one change stale.  Running it on the mixed tree gives an
executable label: did acting on the stale view break the consumer?  No model, no
planted fault and no hand labelling is involved.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from ..sandbox import run
from .astdiff import KINDS, describe_change, identifiers


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, errors="replace").stdout


def show(repo: Path, rev: str, path: str) -> str | None:
    p = subprocess.run(["git", "-C", str(repo), "show", f"{rev}:{path}"], capture_output=True,
                       text=True, errors="replace")
    return p.stdout if p.returncode == 0 else None


def run_tests(tree: Path, tests: str, py: str, src: str, timeout: int) -> dict[str, dict[str, bool]] | None:
    """test file -> {test id: passed}; None when pytest itself could not finish."""
    with tempfile.NamedTemporaryFile(suffix=".xml") as f:
        r = run([py, "-m", "pytest", "-q", "-x", "--maxfail=100000", "-p", "no:cacheprovider", "-p", "no:randomly",
                 "-o", "addopts=", "-o", "asyncio_default_fixture_loop_scope=function", "-o", "junit_family=xunit1", f"--junitxml={f.name}",
                 "--continue-on-collection-errors", *tests.split()], tree, timeout,
                env={"PYTHONPATH": str(tree / src)}, require_isolation=True)
        if r.timed_out:
            return None
        try:
            root = ET.parse(f.name).getroot()
        except ET.ParseError:
            return None
    out: dict[str, dict[str, bool]] = defaultdict(dict)
    for c in root.iter("testcase"):
        if c.find("skipped") is not None:
            continue
        ok = c.find("failure") is None and c.find("error") is None
        file = c.get("file")
        if not file:  # collection error: classname/name hold the dotted module path
            file = (c.get("classname") or c.get("name") or "").replace(".", "/") + ".py"
            out[file]["<collection>"] = ok
        else:
            out[file][f"{c.get('classname')}::{c.get('name')}"] = ok
    return dict(out)


def broken_tests(before: dict[str, bool], after: dict[str, bool]) -> set[str]:
    """Tests that passed before and fail after.

    A test that is merely absent counts only when the module no longer collects.  Some suites
    build parameter ids from the clock or an object address, so an id can vanish between two
    runs of identical code; counting those would invent harm.
    """
    collected = bool(after) and "<collection>" not in after
    return {t for t, ok in before.items() if ok and not after.get(t, collected)}


def mine_commit(job: tuple) -> list[dict]:
    repo, name, sha, parent, pkg, tests, src, py, timeout = job
    repo = Path(repo)
    changed = [l for l in git(repo, "diff", "--name-only", "--no-renames", parent, sha).splitlines()
               if l.endswith(".py") and l.startswith(pkg) and not l.startswith(tests)]
    if not changed:
        return []
    tmp = Path(tempfile.mkdtemp(prefix="hist-"))
    try:
        tree = tmp / "t"
        tree.mkdir()
        tar = subprocess.Popen(["git", "-C", str(repo), "archive", parent], stdout=subprocess.PIPE)
        subprocess.run(["tar", "-x", "-C", str(tree)], stdin=tar.stdout, check=True)
        tar.wait()
        before = run_tests(tree, tests, py, src, timeout)
        if not before:
            return []
        kinds: dict[str, str] = {}
        parse_err = False
        for f in changed:
            new = show(repo, sha, f)
            mc = describe_change(show(repo, parent, f), new)
            parse_err |= mc.parse_error
            for s, k in mc.kinds.items():
                key = f"{f}:{s}"
                kinds[key] = k
            dst = tree / f
            if new is None:
                dst.unlink(missing_ok=True)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(new)
        diff_chars = len(git(repo, "diff", parent, sha, "--", *changed))
        after = run_tests(tree, tests, py, src, timeout)
        if after is None:
            return []
        suspects = {tf: broken_tests(res, after.get(tf, {})) for tf, res in before.items()}
        files = " ".join(tf for tf, b in suspects.items() if b and (tree / tf).exists())
        if files:  # a break counts only if it reproduces, which removes flaky tests
            again = run_tests(tree, files, py, src, timeout) or {}
            for tf in files.split():
                for t in suspects[tf]:
                    if again.get(tf, {}).get(t, False):
                        after.setdefault(tf, {})[t] = True
        rows = []
        date = int(git(repo, "show", "-s", "--format=%ct", sha))
        for tf, res in before.items():
            passing = [t for t, ok in res.items() if ok]
            if not passing or "<collection>" in res:
                continue
            now = after.get(tf, {})
            broken = broken_tests(res, now)
            text = show(repo, parent, tf) or ""
            ids = identifiers(text)
            row = {"repo": name, "commit": sha, "time": date, "consumer": tf, "n_pass": len(passing),
                   "n_broken": len(broken), "harm": bool(broken), "diff_chars": diff_chars,
                   "consumer_chars": len(text), "n_files": len(changed), "parse_error": parse_err}
            stem_hit = False
            for f in changed:
                stem = Path(f).stem.lstrip("_")
                if stem in Path(tf).stem or stem in ids:
                    stem_hit = True
            row["module_named"] = stem_hit
            for k in KINDS:
                syms = [s.split(":")[1].split(".")[-1] for s, kk in kinds.items() if kk == k]
                row[f"n_{k}"] = len(syms)
                row[f"ref_{k}"] = sum(s in ids for s in set(syms))
            rows.append(row)
        return rows
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class Blobs:
    """One long-lived `git cat-file` per repository; a process per file is far too slow here."""

    def __init__(self, repo: Path):
        self.p = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE)
        self.memo: dict[str, str | None] = {}

    def get(self, rev: str, path: str) -> str | None:
        k = f"{rev}:{path}"
        if k not in self.memo:
            self.p.stdin.write(k.encode() + b"\n")
            self.p.stdin.flush()
            head = self.p.stdout.readline().split()
            if head[-1] == b"missing":
                self.memo[k] = None
            else:
                self.memo[k] = self.p.stdout.read(int(head[2]) + 1)[:-1].decode(errors="replace")
        return self.memo[k]

    def close(self) -> None:
        self.p.stdin.close()
        self.p.wait()


def refeature(rows: list[dict], cfg: dict[str, dict], clones: Path) -> list[dict]:
    """Recompute the static features of labelled rows.  Labels come from execution and stay as they are."""
    by = defaultdict(list)
    for r in rows:
        by[(r["repo"], r["commit"])].append(r)
    out = []
    for name in sorted({n for n, _ in by}):
        c, repo, blobs = cfg[name], clones / name, Blobs(clones / name)
        for (n, sha), rs in by.items():
            if n != name:
                continue
            raw = git(repo, "diff-tree", "-r", "--name-only", "--no-renames", "--no-commit-id", "-m", "--first-parent",
                      sha).splitlines()
            files = [f for f in raw if f.endswith(".py") and f.startswith(c["pkg"]) and not f.startswith(c["tests"])]
            parent = sha + "^1"
            kinds = {f"{f}:{s}": k for f in files
                     for s, k in describe_change(blobs.get(parent, f), blobs.get(sha, f)).kinds.items()}
            for r in rs:
                ids = identifiers(blobs.get(parent, r["consumer"]) or "")
                r = {k: v for k, v in r.items() if not k.startswith("ref_") and k[2:] not in KINDS}
                for k in KINDS:
                    syms = {s.split(":")[1].split(".")[-1] for s, kk in kinds.items() if kk == k}
                    r[f"n_{k}"], r[f"ref_{k}"] = len(syms), len(syms & ids)
                out.append(r)
        blobs.close()
    return out


def recheck(rows: list[dict], cfg: dict[str, dict], clones: Path, jobs: int, timeout: int = 90) -> list[dict]:
    """Label again every commit that has a harmful row; harmless rows cannot become harmful."""
    todo = sorted({(r["repo"], r["commit"]) for r in rows if r["harm"]}, key=lambda x: x[1])
    work = [(str(clones / n), n, sha, sha + "^1", cfg[n]["pkg"], cfg[n]["tests"], cfg[n].get("src", "."),
             cfg[n].get("python", sys.executable), timeout) for n, sha in todo]
    fresh = {}
    with ProcessPoolExecutor(jobs) as ex:
        for rs in ex.map(mine_commit, work):
            fresh.update({(r["repo"], r["commit"], r["consumer"]): r for r in rs})
    out = []
    for r in rows:
        if r["harm"]:
            new = fresh.get((r["repo"], r["commit"], r["consumer"]))
            r = {**r, "harm": bool(new and new["harm"]), "n_broken": new["n_broken"] if new else 0}
        out.append(r)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("config", help="JSON list of repositories")
    ap.add_argument("--clones", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--commits", type=int, default=120)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=90)
    ap.add_argument("--only")
    a = ap.parse_args()
    jobs = []
    for r in json.loads(Path(a.config).read_text()):
        if a.only and r["name"] not in a.only.split(","):
            continue
        repo = Path(a.clones) / r["name"]
        log = git(repo, "log", "--first-parent", "--format=%H %P", r["head"], "--", r["pkg"]).splitlines()
        picked = 0
        for line in log:
            sha, *parents = line.split()
            if not parents:
                continue
            files = [f for f in git(repo, "diff", "--name-only", "--no-renames", parents[0], sha).splitlines()
                     if f.endswith(".py") and f.startswith(r["pkg"]) and not f.startswith(r["tests"])]
            if not files or len(files) > 25:
                continue
            jobs.append((str(repo), r["name"], sha, parents[0], r["pkg"], r["tests"], r.get("src", "."),
                         r.get("python", sys.executable), a.timeout))
            picked += 1
            if picked >= min(a.commits, r.get("max_commits", a.commits)):
                break
    # interleave repositories so an interrupted run still covers all of them
    jobs.sort(key=lambda j: hashlib.sha256(j[2].encode()).hexdigest())
    done = 0
    out = Path(a.out)
    have = {json.loads(l)["commit"] for l in out.read_text().splitlines()} if out.exists() else set()
    jobs = [j for j in jobs if j[2] not in have]  # resumable
    with open(out, "a") as f, ProcessPoolExecutor(a.jobs) as ex:
        for rows in ex.map(mine_commit, jobs):
            done += 1
            for row in rows:
                f.write(json.dumps(row) + "\n")
            f.flush()
            if done % 25 == 0:
                print(f"{done}/{len(jobs)} commits", flush=True)


if __name__ == "__main__":
    main()
