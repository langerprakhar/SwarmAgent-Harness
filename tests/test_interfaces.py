import asyncio
import json
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sharewave.agents import ClaudeCode, CodexCli, Simulated, Unavailable, run_fleet
from sharewave.api import Tokens, build
from sharewave.ops import OPS, call
from sharewave.core.store import StoreError
from tests.test_runtime import CHECK, break_contract, new_consumer, two_tasks


@pytest.fixture
def web(co):
    t = Tokens(co.home)
    c = TestClient(build(co))
    return c, {"Authorization": f"Bearer {t.issue('human')}"}, {"Authorization": f"Bearer {t.issue('agent', 'p', 'ann')}"}


def test_rest_authentication_and_roles(co, web):
    c, human, ann = web
    assert c.get("/").status_code == 200
    assert c.get("/api/p/status").status_code == 401
    assert c.get("/api/p/status", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/api/p/status", headers=ann).json()["project"]["name"] == "Shop"
    r = c.post("/api/p/set_requirement", headers=ann, json={"key": "R1", "text": "anything goes"})
    assert r.status_code == 403 and co.requirements("p")[0]["rev"] == 1
    assert c.post("/api/p/set_requirement", headers=human, json={"key": "R1", "text": "cents"}).json()["rev"] == 2
    assert c.get("/api/other/status", headers=ann).status_code == 403
    assert c.post("/api/p/claim", headers=ann, json={"agent": "bob"}).status_code == 400  # no identity choice
    assert c.get("/api/p/claim", headers=ann).status_code == 405
    assert "nope" not in (co.home / "tokens.json").read_text()


def test_rest_and_direct_calls_share_state(co, web):
    c, human, ann = web
    two_tasks(co)
    got = c.post("/api/p/claim", headers=ann, json={"task": "tax"}).json()
    assert co.task("p", "tax")["owner"] == "ann"
    break_contract(Path(got["worktree"]))
    assert c.post("/api/p/submit", headers=ann, json={"task": "tax", "fence": got["fence"]}).json()["passed"]


@pytest.mark.parametrize("args", [{"task": 1, "fence": 1}, {"task": "tax"}, {"task": "tax", "fence": True}])
def test_bad_arguments(co, args):
    with pytest.raises(StoreError) as e:
        call(co, "refresh", "p", args, agent="ann")
    assert e.value.code == "bad_request"


def test_mcp_over_stdio(co):
    """A real MCP client talks to a real server process."""
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    two_tasks(co)

    async def go():
        params = StdioServerParameters(command=sys.executable, cwd=str(Path(__file__).parent.parent),
                                       args=["-m", "sharewave", "--home", str(co.home), "mcp", "p", "ann"])
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            got = json.loads((await s.call_tool("claim", {"task": "tax"})).content[0].text)
            err = json.loads((await s.call_tool("submit", {"task": "tax", "fence": 99})).content[0].text)
            return names, got, err

    names, got, err = asyncio.run(go())
    assert names == {k for k, v in OPS.items() if v.who == "agent"}  # no human operation is reachable
    assert got["worktree"] and err["error"]["code"] == "lease_lost"
    assert co.task("p", "tax")["owner"] == "ann"


def fake(tmp_path, name, body):
    f = tmp_path / name
    f.write_text(f"#!{sys.executable}\n{body}")
    f.chmod(0o755)
    return str(f)


def test_claude_adapter_contract(co, tmp_path):
    two_tasks(co)
    c = co.claim("p", "ann", "tax")
    b = fake(tmp_path, "claude", "import sys, json\na = sys.argv\nassert '--strict-mcp-config' in a\n"
             "json.loads(a[a.index('--mcp-config') + 1])\nprint(json.dumps({'result': 'ok', 'is_error': False,"
             " 'usage': {'input_tokens': 5, 'output_tokens': 7}}))")
    r = ClaudeCode(binary=b).run(co, "p", "ann", c)
    assert r.ok and r.tokens == 12
    assert not any("dangerously" in x for x in ClaudeCode().command("x", Path("."), co.home, "p", "ann"))


def test_codex_adapter_contract(co, tmp_path):
    two_tasks(co)
    c = co.claim("p", "bob", "gift")
    b = fake(tmp_path, "codex", "import os, sys, json, tomllib, pathlib\nassert sys.argv[1:3] == ['exec', '--json']\n"
             "d = tomllib.loads((pathlib.Path(os.environ['CODEX_HOME']) / 'config.toml').read_text())\n"
             "assert d['mcp_servers']['sharewave']['args'][-1] == 'bob'\n"
             "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'fine'}}))\n"
             "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 9, 'output_tokens': 1}}))")
    r = CodexCli(binary=b).run(co, "p", "bob", c)
    assert r.ok and r.text == "fine" and r.tokens == 10


def test_signed_out_agent_is_reported_not_faked(co, tmp_path):
    two_tasks(co)
    b = fake(tmp_path, "claude", "import json, sys\nprint(json.dumps({'is_error': True, 'result': 'Not logged in'}))\nsys.exit(1)")
    log = run_fleet(co, "p", {"ann": ClaudeCode(binary=b)})
    assert log[0]["unavailable"] and co.task("p", log[0]["task"])["state"] == "todo"
    with pytest.raises(Unavailable):
        ClaudeCode(binary="/nonexistent/claude").run(co, "p", "ann", {})


def test_fleet_of_simulated_agents_finishes_in_parallel(co):
    two_tasks(co)
    co.add_task("p", "note", "Docs", check="true", prereqs=["tax", "gift"])

    def script(task, tree, refreshed):
        if task == "tax":
            break_contract(tree)
            if (tree / "gift.py").exists():  # gift landed first, so changing total() means updating it
                new_consumer(tree, "total(items, 0)")
        elif task == "gift":
            new = "rate" in (tree / "price.py").read_text()
            new_consumer(tree, "total(items, 0)" if new else "total(items)")

    log = run_fleet(co, "p", {a: Simulated(script) for a in ("ann", "bob", "cyd")})
    # which of tax and gift lands first is a race; the loser may need one retry, never more
    assert {x["task"] for x in log if x["ok"]} == {"tax", "gift", "note"} and len(log) <= 4, log
    assert {t["state"] for t in co.status("p")["tasks"]} == {"done"}


def test_example_config_loads(tmp_path, source, capsys):
    import re
    from sharewave.cli import main
    text = (Path(__file__).parent.parent / "examples" / "project.toml").read_text()
    f = tmp_path / "p.toml"
    f.write_text(re.sub(r'source = ".*"', f'source = "{source}"', text))
    assert main(["--home", str(tmp_path / "h"), "load", str(f)]) == 0
    assert '"tasks": 2' in capsys.readouterr().out


def test_benchmark_loader_builds_a_project_and_hides_the_reference_patch(co, source, tmp_path):
    import json
    from sharewave.bench.adapters import LOADERS, create
    root = tmp_path / "b"
    (root / "instances").mkdir(parents=True)
    (root / "instances" / "django.jsonl").write_text(json.dumps({"id": "x", "base_commit": "abc", "prs": [1, 2]}) + "\n")
    for n in (1, 2):
        d = root / "patches" / "django" / f"pr{n}"
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({"title": f"T{n}", "code_files": ["price.py", "a.txt"], "labels": ["l.tests"]}))
        (d / "code.patch").write_text("SECRET GOLD")
        (d / "test.patch").write_text("SECRET TEST")
    inst = next(LOADERS["stale-bench"](root))
    assert create(co, "bench", inst, source) == ["pr1", "pr2"]
    assert "SECRET" not in json.dumps(co.claim("bench", "agent1", "pr1"), default=str)
    assert "SECRET" not in json.dumps(co.status("bench"), default=str)
