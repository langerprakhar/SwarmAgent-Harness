"""Replay reference patches from STALE-bench through the runtime.  No model is involved.

    python -m experiments.benchmarks /path/to/STALE-bench --n 12 --jobs 4
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from sharewave.bench.adapters import LOADERS, checkout, gold_replay
from sharewave.core.coordinator import Coordinator

OUT = Path(__file__).resolve().parent.parent / "results" / "stale_bench_replay.json"


def one(inst):
    tmp = Path(tempfile.mkdtemp(prefix="bench-"))
    try:
        return gold_replay(Coordinator(tmp / "home"), "pair", inst, checkout(inst, tmp / "src"))
    except Exception as e:  # recorded, not hidden
        return {"id": inst.id, "error": f"{type(e).__name__}: {str(e)[-300:]}"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path)
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()
    pairs = sorted(LOADERS["stale-bench"](a.root), key=lambda i: hashlib.sha256(i.id.encode()).hexdigest())[:a.n]
    with ProcessPoolExecutor(a.jobs) as ex:
        rows = list(ex.map(one, pairs))
    OUT.write_text(json.dumps(rows, indent=1))
    for r in rows:
        print({k: v for k, v in r.items() if k != "log"})


if __name__ == "__main__":
    main()
