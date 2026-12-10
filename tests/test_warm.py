"""Edits land warm (0.22.0, SPEC.md *Edits land warm*): a style or size change is re-saved from the
producer's live figures, delivered unconfirmed, and a run of the script confirms or replaces it."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from conftest import read, write
from idofig import spec as S
from idofig import warm as W
from idofig.build import build, figure_status
from idofig.fsutil import sha256_file
from idofig.serve import Server


class _Out(io.StringIO):
    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()

    def messages(self):
        with self.lock:
            return [json.loads(line) for line in self.getvalue().splitlines()]


class Client:
    def __init__(self, project):
        self.out = _Out()
        self.srv = Server(project, out=self.out)
        self.next = 0

    def call(self, method, timeout=60, **params):
        self.next += 1
        rid = self.next
        self.srv.dispatch({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        return self.wait(lambda m: m.get("id") == rid, timeout)

    def wait(self, pred, timeout=60):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            for m in self.out.messages():
                if pred(m):
                    return m
            time.sleep(0.05)
        raise AssertionError(f"timed out; got {self.out.messages()[-5:]}")

    def event(self, name, timeout=60, **match):
        return self.wait(lambda m: m.get("method") == "event" and m["params"]["event"] == name
                         and all(m["params"].get(k) == v for k, v in match.items()), timeout)["params"]

    def events(self, name):
        return [m["params"] for m in self.out.messages() if m.get("method") == "event" and m["params"]["event"] == name]

    def close(self):
        self.srv.warm.close()


@pytest.fixture
def client(project, monkeypatch):
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 0.3)
    build(project)
    c = Client(project)
    yield c
    c.close()


def _cold(project, tmp_path, name):
    """What a build draws from these files: the panels of a fresh build of a copy of the project."""
    import shutil

    from idofig.project import find_project

    copy = tmp_path / name
    shutil.copytree(project.root, copy, ignore=shutil.ignore_patterns(".idofig"))
    p = find_project(copy)
    build(p, force=True)
    return {pid: (p.panel_dir("fig-1", pid) / "panel.svg").read_bytes() for pid in ("a", "b")}


def _warm_bytes(project, reply, pid):
    return (project.root / reply["result"]["panels"][pid]["svg"]).read_bytes()


def test_a_style_change_lands_warm_equal_to_a_cold_build_and_is_confirmed(client, project, tmp_path):
    assert client.call("warm_start", figure="fig-1")["result"]["producers"] == {"make": "starting"}
    client.event("warm.ready", producer="make")
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.xlabel", {"fontsize": 9, "color": "#cc0000"})
    reply = client.call("warm_save", figure="fig-1")
    res = reply["result"]["panels"]
    assert res["a"]["state"] == "warm" and res["a"]["kind"] == "style" and "b" not in res  # default: the stale ones
    assert reply["result"]["preview"].startswith(".idofig/warm/")
    # never written where a build's panels are: the panel stays stale, its warm result beside the state
    st = client.call("status", figures=["fig-1"])["result"][0]
    a = next(p for p in st["panels"] if p["id"] == "a")
    assert a["state"] == "stale" and a["warm"]["state"] == "unconfirmed"
    assert _warm_bytes(project, reply, "a") == _cold(project, tmp_path, "cold")["a"]

    ev = client.event("warm.confirmed", figure="fig-1")
    assert ev["panels"] == ["a"]
    assert figure_status(project, "fig-1").panels[0].state == "fresh"
    assert (project.panel_dir("fig-1", "a") / "panel.svg").read_bytes() == _warm_bytes(project, reply, "a")
    assert not client.events("warm.diverged")


def test_a_resize_lands_warm_equal_to_a_cold_build(client, project, tmp_path):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    S.update_figure(project.figure_json("fig-1"), [{"op": "place", "panel": "b", "w": 70, "h": 50}])
    reply = client.call("warm_save", figure="fig-1", panels=["b"])
    assert reply["result"]["panels"]["b"]["kind"] == "size"
    warm, cold = _warm_bytes(project, reply, "b"), _cold(project, tmp_path, "cold")["b"]
    if warm != cold:
        (tmp_path / "warm.svg").write_bytes(warm)
        (tmp_path / "cold.svg").write_bytes(cold)
        print("DIFFDIR", tmp_path)
    assert warm == cold
    assert client.event("warm.confirmed")["panels"] == ["b"]


SIZE_BRANCHING = '''
import idofig as idf

p = idf.panels("a", "b")
for pid, f in p.items():
    ax = f.subplots()
    idf.name(ax, "main")
    w_in = f.get_size_inches()[0]
    ax.plot([0, 1, 2], [1, 3, 2])
    ax.set_title("wide" if w_in > 3 else "narrow")  # read at draw time from the size it was made at
idf.save(p)
'''


def test_a_size_branching_script_diverges_and_the_cold_result_wins_remembered_and_said(project, monkeypatch):
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 0.3)
    write(project.root / "figures/fig-1/make.py", SIZE_BRANCHING)
    build(project)
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        c.event("warm.ready")
        S.update_figure(project.figure_json("fig-1"), [{"op": "place", "panel": "a", "w": 60}])
        reply = c.call("warm_save", figure="fig-1", panels=["a"])
        warm = _warm_bytes(project, reply, "a")
        assert b"wide" in warm  # the live figure kept the title of the size the script ran at
        ev = c.event("warm.diverged")
        assert ev["panels"] == ["a"] and ev["kind"] == "size" and "a size change" in ev["reason"]
        pub = (project.panel_dir("fig-1", "a") / "panel.svg").read_bytes()
        assert b"narrow" in pub and pub != warm  # the run of the script is the build
        st = figure_status(project, "fig-1")
        assert st.panels[0].state == "fresh"
        assert any("not previewed warm (size)" in w for w in st.panels[0].warnings)
        assert '"warm.diverged"' in read(project.state_dir / "journal.jsonl")
        # remembered: the next size change of this producer is not previewed; a style change still is
        S.update_figure(project.figure_json("fig-1"), [{"op": "place", "panel": "a", "w": 50}])
        r = c.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
        assert r["state"] == "refused" and "a size change" in r["reason"]
        # and its live figures, made at the old size, are not used again: the script runs at the new one
        S.update_style(project.panel_dir("fig-1", "b") / "style.json", "main.title", {"fontsize": 6})
        assert c.call("warm_save", figure="fig-1", panels=["b"])["result"]["panels"]["b"]["state"] == "starting"
        c.wait(lambda m: len(c.events("warm.ready")) == 2)
        assert c.call("warm_save", figure="fig-1", panels=["b"])["result"]["panels"]["b"]["state"] == "warm"
        c.wait(lambda m: len(c.events("warm.confirmed")) == 1)
        assert len(c.events("warm.diverged")) == 1
    finally:
        c.close()


def test_a_crash_between_warm_and_confirm_leaves_the_panel_stale_never_fresh(client, project):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    W_SAVE = W.CONFIRM_AFTER_S
    client.srv.warm.schedule_confirm = lambda fid: None  # the engine dies before its confirmation
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.xlabel", {"fontsize": 9})
    reply = client.call("warm_save", figure="fig-1", panels=["a"])
    assert reply["result"]["panels"]["a"]["state"] == "warm"
    time.sleep(W_SAVE + 0.3)
    pid = client.srv.warm.workers[("fig-1", "make")].proc.pid
    os.kill(pid, 9)  # and its worker with it
    from idofig.project import find_project

    fresh = find_project(project.root)  # a new engine reads only the files
    st = figure_status(fresh, "fig-1")
    assert st.panels[0].state == "stale"  # the warm drawing is nowhere a build or status reads
    assert sha256_file(project.panel_dir("fig-1", "a") / "panel.svg") != sha256_file(
        project.root / reply["result"]["panels"]["a"]["svg"])
    # a new server removes a dead server's previews
    dead = project.state_dir / "warm" / "999999"
    (dead / "fig-1").mkdir(parents=True)
    Server(fresh, out=io.StringIO()).warm.close()
    assert not dead.exists()


def test_a_changed_input_ends_warmth(client, project):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    first = client.srv.warm.workers[("fig-1", "make")]
    data = json.loads(read(project.root / "data/values.json"))
    data["control"][0] = 3.0
    (project.root / "data/values.json").write_text(json.dumps(data))
    assert client.call("warm_start", figure="fig-1")["result"]["producers"]["make"] == "starting"
    assert first.state == "stopped" and first.reason == "its script or inputs changed"
    assert first.proc.wait(10) is not None


def test_workers_are_bounded_and_end_when_idle_or_orphaned(client, project, monkeypatch):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    w = client.srv.warm.workers[("fig-1", "make")]
    monkeypatch.setattr(W, "MAX_WORKERS", 0)
    client.srv.warm._evict()
    assert w.state == "stopped" and "used least recently" in w.reason and w.proc.poll() is not None
    ev = client.event("warm.stopped")
    assert ev["producer"] == "make"

    # idle: a worker nobody uses exits by itself (its timeout is on its command line)
    monkeypatch.setattr(W, "IDLE_S", 0.5)
    monkeypatch.setattr(W, "MAX_WORKERS", 3)
    client.call("warm_start", figure="fig-1")
    client.wait(lambda m: len(client.events("warm.ready")) == 2, 60)
    w2 = client.srv.warm.workers[("fig-1", "make")]
    assert w2.proc.wait(30) == 0


def test_a_worker_exits_when_the_engine_does(project):
    """Run a real server process, start a worker, kill the server: the worker must go too."""
    build(project)
    env = {k: v for k, v in os.environ.items() if not k.startswith("IDOFIG_")}
    srv = subprocess.Popen([sys.executable, "-m", "idofig", "serve"], cwd=project.root, stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, text=True, env=env)
    try:
        srv.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "warm_start",
                                    "params": {"figure": "fig-1"}}) + "\n")
        srv.stdin.flush()
        for line in srv.stdout:
            assert '"warm.failed"' not in line, line
            if '"warm.ready"' in line:
                break
        ps = subprocess.run(["pgrep", "-f", "idofig.warm"], capture_output=True, text=True).stdout.split()
        kids = [int(p) for p in ps if _parent(int(p)) == srv.pid]
        assert kids
        srv.kill()
        srv.wait()
        t0 = time.monotonic()
        while time.monotonic() - t0 < 20 and any(_alive(k) for k in kids):
            time.sleep(0.2)
        assert not any(_alive(k) for k in kids)
    finally:
        if srv.poll() is None:
            srv.kill()


def _parent(pid):
    out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return int(out) if out else None


def _alive(pid):
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def test_rapid_edits_are_batched_and_the_latest_wins(client, project, tmp_path):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    style = project.panel_dir("fig-1", "a") / "style.json"
    rids = []
    for size in (7, 8, 9, 10, 11):
        S.update_style(style, "main.xlabel", {"fontsize": size})
        client.next += 1
        rids.append(client.next)
        client.srv.dispatch({"jsonrpc": "2.0", "id": client.next, "method": "warm_save",
                             "params": {"figure": "fig-1", "panels": ["a"]}})
    replies = [client.wait(lambda m, r=r: m.get("id") == r) for r in rids]
    assert all(r["result"]["panels"]["a"]["state"] == "warm" for r in replies)
    assert (project.root / replies[-1]["result"]["panels"]["a"]["svg"]).read_bytes() == _cold(project, tmp_path, "c")["a"]


def test_removing_a_sticky_override_is_not_previewed(client, project):
    style = project.panel_dir("fig-1", "a") / "style.json"
    S.update_style(style, "main.xlabel", {"color": "#cc0000"})
    build(project)
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    S.update_style(style, "main.xlabel", {"color": None})
    r = client.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
    assert r["state"] == "refused" and "main.xlabel.color" in r["reason"]


def test_python_make_py_equals_idofig_build(project, tmp_path):
    build(project)
    built = {pid: (project.panel_dir("fig-1", pid) / "panel.svg").read_bytes() for pid in ("a", "b")}
    env = {k: v for k, v in os.environ.items() if not k.startswith("IDOFIG_") and k != "MPLBACKEND"}
    subprocess.run([sys.executable, "figures/fig-1/make.py"], cwd=project.root, check=True, env=env)
    assert {pid: (project.panel_dir("fig-1", pid) / "panel.svg").read_bytes() for pid in ("a", "b")} == built


def test_a_worker_too_large_is_refused_and_not_started_again(client, project, monkeypatch):
    monkeypatch.setattr(W, "MAX_RSS_MB", 1)
    client.call("warm_start", figure="fig-1")
    ev = client.event("warm.failed")
    assert "more than the 1 MB" in ev["reason"]
    again = client.call("warm_start", figure="fig-1")["result"]["producers"]["make"]
    assert again.startswith("not warm:") and "1 MB" in again
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.xlabel", {"fontsize": 9})
    r = client.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
    assert r["state"] == "refused" and "1 MB" in r["reason"]
