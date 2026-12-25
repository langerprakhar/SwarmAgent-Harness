import subprocess
import sys

import pytest

from sharewave.core.coordinator import Coordinator

PY = sys.executable


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        self.t += 0.001
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def source(tmp_path):
    d = tmp_path / "src"
    d.mkdir()
    (d / "price.py").write_text("def total(items):\n    return sum(items)\n")
    (d / "cart.py").write_text("from price import total\n\n\ndef checkout(items):\n    return total(items)\n")
    (d / "test_cart.py").write_text("from cart import checkout\n\n\ndef test_checkout():\n    assert checkout([1, 2]) == 3\n")
    for c in (["init", "-q", "-b", "main"], ["add", "-A"],
              ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(d), *c], check=True)
    return d


@pytest.fixture
def co(tmp_path, clock, source):
    c = Coordinator(tmp_path / "home", clock=clock, lease=100)
    c.create_project("p", "Shop", source=str(source))
    for a in ("ann", "bob", "cyd"):
        c.add_agent("p", a, "simulated")
    c.set_requirement("p", "R1", "totals are integers")
    return c
