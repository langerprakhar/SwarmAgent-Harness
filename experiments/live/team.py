"""One project for three live agents at once: `python -m experiments.live.team HOME SOURCE`."""
import sys
from pathlib import Path

from sharewave.core.coordinator import Coordinator

from .setup import TEST
from .tasks import BRIEF

PID = "live-team"
CHANGE = ("In tinydb/utils.py, LRUCache.lru is a property. Turn it into an ordinary method, so callers write "
          "cache.lru(). Update every use of it in the library and in the existing tests.")


def main(home: Path, source: Path) -> None:
    co = Coordinator(home)
    co.create_project(PID, "Three live Claude agents on TinyDB", "Change the cache API while two features are being built", str(source))
    for a in ("ann", "bob", "cyd"):
        co.add_agent(PID, a, "claude-subagent")
    comp = {"memo": ["tinydb/utils.py"], "export": ["tinydb/database.py", "tinydb/table.py"]}
    co.add_task(PID, "cache-api", "Turn LRUCache.lru into a method", CHANGE, TEST + "tests", components=["tinydb/utils.py"])
    for t in comp:
        co.add_task(PID, t, f"Add {t}", BRIEF[t], TEST + f"tests/test_{t}.py", components=comp[t])
    print(co.status(PID)["project"])


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
