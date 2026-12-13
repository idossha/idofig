"""Edits land warm (0.22.0, SPEC.md *Edits land warm*): a style or size change is re-saved from the
producer's live figures, delivered unconfirmed, and a run of the script confirms or replaces it."""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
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
    """The server's output, waking a waiting test on every line (0.23.0: the tests wait on conditions,
    never on sleeps that a slow machine outruns)."""

    def __init__(self):
        super().__init__()
        self.cond = threading.Condition()

    def write(self, text):
        with self.cond:
            n = super().write(text)
            self.cond.notify_all()
        return n

    def messages(self):
        with self.cond:
            return [json.loads(line) for line in self.getvalue().splitlines()]


DEADLINE = 120  # generous: each wait ends as soon as its condition holds


class Client:
    def __init__(self, project):
        self.out = _Out()
        self.srv = Server(project, out=self.out)
        self.next = 0

    def send(self, method, **params):
        self.next += 1
        self.srv.dispatch({"jsonrpc": "2.0", "id": self.next, "method": method, "params": params})
        return self.next

    def call(self, method, timeout=DEADLINE, **params):
        rid = self.send(method, **params)
        return self.wait(lambda m: m.get("id") == rid, timeout)

    def wait(self, pred, timeout=DEADLINE):
        deadline = time.monotonic() + timeout
        with self.out.cond:
            while True:
                for m in self.out.messages():
                    if pred(m):
                        return m
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"timed out; got {self.out.messages()[-5:]}")
                self.out.cond.wait(min(left, 1.0))

    def event(self, name, timeout=DEADLINE, **match):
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


def _ended(proc, timeout=DEADLINE):
    """Whether ``proc`` has ended, waiting for it: a stopped worker is terminated at once and reaped on a
    thread of its own (0.24.0), never waited for under the manager's lock."""
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return False
    return True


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
        # (0.31.0: the save waits for that new worker rather than answering `starting`)
        S.update_style(project.panel_dir("fig-1", "b") / "style.json", "main.title", {"fontsize": 6})
        assert c.call("warm_save", figure="fig-1", panels=["b"])["result"]["panels"]["b"]["state"] == "warm"
        assert len(c.events("warm.ready")) == 2
        c.wait(lambda m: len(c.events("warm.confirmed")) == 1)
        assert len(c.events("warm.diverged")) == 1
    finally:
        c.close()


def test_a_crash_between_warm_and_confirm_leaves_the_panel_stale_never_fresh(client, project):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    client.srv.warm.schedule_confirm = lambda fid: None  # the engine dies before its confirmation
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.xlabel", {"fontsize": 9})
    reply = client.call("warm_save", figure="fig-1", panels=["a"])
    assert reply["result"]["panels"]["a"]["state"] == "warm"
    pid = client.srv.warm.workers[("fig-1", "make")].proc.pid
    os.kill(pid, 9)  # and its worker with it
    from idofig.project import find_project

    fresh = find_project(project.root)  # a new engine reads only the files
    st = figure_status(fresh, "fig-1")
    assert st.panels[0].state == "stale"  # the warm drawing is nowhere a build or status reads
    assert sha256_file(project.panel_dir("fig-1", "a") / "panel.svg") != sha256_file(
        project.root / reply["result"]["panels"]["a"]["svg"])
    # a new server removes a dead server's previews
    dead = project.state_dir / "warm" / "999999"  # 0.22 named it by the pid alone
    (dead / "fig-1").mkdir(parents=True)
    gone = project.state_dir / "warm" / "4242-0badc0de"  # 0.23: its owner lock is free
    gone.mkdir()
    (gone / ".owner").write_text("")
    left = project.state_dir / "warm" / f"{os.getpid()}-00000000"  # left by a boot thread after its server closed
    (left / "birth").mkdir(parents=True)
    live = client.srv.warm.dir  # held by a server that runs: kept
    other = Server(fresh, out=io.StringIO()).warm
    assert other.dir != live and other.dir.name.startswith(f"{os.getpid()}-")  # a pid is reused; the nonce is not
    other.close()
    assert not dead.exists() and not gone.exists() and not left.exists() and live.is_dir()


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
    assert w.state == "stopped" and "used least recently" in w.reason and _ended(w.proc)
    ev = client.event("warm.stopped")
    assert ev["producer"] == "make"

    # idle: a worker nobody uses exits by itself (its timeout is on its command line)
    monkeypatch.setattr(W, "IDLE_S", 0.5)
    monkeypatch.setattr(W, "MAX_WORKERS", 3)
    client.call("warm_start", figure="fig-1")
    client.wait(lambda m: len(client.events("warm.ready")) == 2, 60)
    w2 = client.srv.warm.workers[("fig-1", "make")]
    assert w2.proc.wait(DEADLINE) == 0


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
        while time.monotonic() - t0 < DEADLINE and any(_alive(k) for k in kids):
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
    # each warm result ends in exactly one event naming its seq: the replaced ones are dropped, the last confirmed
    seqs = {r["result"]["panels"]["a"]["seq"] for r in replies}
    last = max(seqs)
    ev = client.event("warm.confirmed")
    assert ev["seq"] == {"a": last}
    ended = [s["seq"]["a"] for s in client.events("warm.dropped")] + [last]
    assert sorted(ended) == sorted(seqs)


def test_removing_a_sticky_override_is_not_previewed_and_the_worker_runs_its_script_again(client, project, tmp_path):
    # rotation is not one a worker puts back (styling.REVERSIBLE; a 3D axis label's turn goes with it)
    style = project.panel_dir("fig-1", "a") / "style.json"
    S.update_style(style, "main.xlabel", {"rotation": 10})
    build(project)
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    S.update_style(style, "main.xlabel", {"rotation": None})
    r = client.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
    assert r["state"] == "refused" and r["code"] == "removed-override" and "main.xlabel.rotation" in r["reason"]
    # 0.22 refused every later edit of the panel until its script changed: the worker now restarts
    client.wait(lambda m: len(client.events("warm.ready")) == 2)
    S.update_style(style, "main.xlabel", {"fontsize": 9})
    reply = client.call("warm_save", figure="fig-1", panels=["a"])
    assert reply["result"]["panels"]["a"]["state"] == "warm"
    assert _warm_bytes(project, reply, "a") == _cold(project, tmp_path, "cold")["a"]


REVERSIBLE_SCRIPT = '''
import numpy as np
import idofig as idf

p = idf.panels("a")
f = p["a"]
ax = f.subplots()
idf.name(ax, "main")
ax.plot([0, 1, 2], [1, 3, 2], marker="o", label="one")
ax.bar([0, 1, 2], [1, 2, 1.5], color="#1f77b4", label="bars")
sc = ax.scatter([0.2, 1.2, 1.8], [2, 1, 2.5], c=[0, 1, 2], cmap="viridis")
ax.scatter([0.5, 1.5], [0.5, 2.5], facecolor="#888888", edgecolor="#222222")
im = ax.imshow([[0, 1], [2, 3]], cmap="viridis", extent=(0, 2, 0, 3), alpha=0.9)
cb = idf.colorbar(sc, ax=ax, name="level")
cb.set_ticks([0, 1, 2], labels=["0", "1", "2"])
ax.set_title("title")
ax.set_xlabel("x")
ax.legend()
idf.save(p)
'''


def test_an_override_removed_is_previewed_warm_as_its_script_draws_it(project, monkeypatch, tmp_path):
    """0.28.0: removing an override of a property a worker puts back (styling.REVERSIBLE) is previewed, equal
    to a cold build, not refused (`removed-override` made the worker run its script again, ~30 s for a heavy
    one, after every undo); and set again afterwards it still equals cold. The expected bytes are a fresh
    build of a copy of the same files (`_cold_one`)."""
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 30)  # never confirmed here: each save is compared cold
    write(project.root / "figures/fig-1/make.py", REVERSIBLE_SCRIPT)
    doc = json.loads(read(project.figure_json("fig-1")))
    doc["producers"][0]["panels"] = ["a"]
    doc["panels"] = [p for p in doc["panels"] if p["id"] == "a"]
    project.figure_json("fig-1").write_text(json.dumps(doc))
    build(project)
    parts = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))["parts"]
    of = lambda kind, role=None: next(n for n, p in parts.items()  # noqa: E731
                                      if p.get("kind") == kind and not p.get("group") and (role is None or p.get("role") == role))
    line, patch, image = of("line", "series"), of("patch"), of("image")
    colls = [n for n, p in parts.items() if p.get("kind") == "collection" and "level" not in n and not p.get("group")]
    coll = next(n for n in colls if parts[n].get("props", {}).get("cmap"))
    plain = next(n for n in colls if not parts[n].get("props", {}).get("cmap"))
    edits = {"main.title": {"color": "#cc0000", "fontsize": 9, "fontweight": "bold", "fontstyle": "italic",
                            "alpha": 0.5, "text": "edited"},
             "main.xlabel": {"visible": False},
             line: {"color": "#2a9d8f", "linewidth": 2.5, "markersize": 7, "alpha": 0.6, "markerfacecolor": "#e9c46a",
                    "markeredgecolor": "#264653"},
             plain: {"facecolor": "#f4a261", "edgecolor": "#e76f51", "alpha": 0.5},
             patch: {"facecolor": "#e76f51", "edgecolor": "#264653", "linewidth": 1.5, "hatch": "//", "alpha": 0.7},
             image: {"cmap": "gray_r", "alpha": 0.8},
             "main.yaxis": {"visible": False}}
    style = project.panel_dir("fig-1", "a") / "style.json"
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        c.event("warm.ready")
        for i, todo in enumerate([edits, None, {line: {"color": "#111111"}, image: {"cmap": "magma"}}]):
            style.unlink(missing_ok=True)
            for part, props in (todo or {}).items():
                S.update_style(style, part, props)
            if todo is None:
                write(style, json.dumps({"schema": 2, "parts": {}}))
            reply = c.call("warm_save", figure="fig-1", panels=["a"])
            assert reply["result"]["panels"]["a"]["state"] == "warm", (i, reply)
            assert _warm_bytes(project, reply, "a") == _cold_one(project, tmp_path, f"r{i}"), i
        # a mappable a colorbar follows is put back too (0.31.0; refused before): its colorbar keeps the labels
        # the script set by hand through the colormap set again ("0" was drawn "0.00")
        S.update_style(style, coll, {"cmap": "magma"})
        assert c.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]["state"] == "warm"
        S.update_style(style, coll, {"cmap": None})
        reply = c.call("warm_save", figure="fig-1", panels=["a"])
        assert reply["result"]["panels"]["a"]["state"] == "warm", reply
        assert _warm_bytes(project, reply, "a") == _cold_one(project, tmp_path, "followed")
    finally:
        c.close()


def test_an_override_the_worker_was_born_with_is_previewed_when_removed(client, project, tmp_path):
    """The first edit of a panel is often cold (its worker `starting`); the worker then boots on a style.json
    that holds the edit, and its undo removes an override no warm save of this worker set. Measured 2026-12-11:
    refused `removed-override` because the part's kind was read from a save not made yet."""
    style = project.panel_dir("fig-1", "a") / "style.json"
    S.update_style(style, "main.xlabel", {"color": "#cc0000"})
    build(project)
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    S.update_style(style, "main.xlabel", {"color": None})
    reply = client.call("warm_save", figure="fig-1", panels=["a"])
    assert reply["result"]["panels"]["a"]["state"] == "warm", reply
    assert _warm_bytes(project, reply, "a") == _cold(project, tmp_path, "cold")["a"]


SURFACE_SCRIPT = '''
import numpy as np
import idofig as idf

p = idf.panels("a")
f = p["a"]
ax = f.add_subplot(projection="3d")
idf.name(ax, "main")
t = np.linspace(0, 2 * np.pi, 24)
x, y = np.meshgrid(t, t)
surf = ax.plot_trisurf(x.ravel(), y.ravel(), (np.sin(x) * np.cos(y)).ravel(), cmap="viridis")
idf.save(p)
'''


def test_a_shaded_surfaces_colormap_removed_is_previewed_as_drawn(project, monkeypatch, tmp_path):
    """Only what an override set is put back (measured 2026-12-11: a cortex panel's colormap undo diverged,
    because putting back a face colour nobody set recomputes a 3D collection's shaded colours flat)."""
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 30)
    write(project.root / "figures/fig-1/make.py", SURFACE_SCRIPT)
    doc = json.loads(read(project.figure_json("fig-1")))
    doc["producers"][0]["panels"] = ["a"]
    doc["panels"] = [p for p in doc["panels"] if p["id"] == "a"]
    project.figure_json("fig-1").write_text(json.dumps(doc))
    build(project)
    parts = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))["parts"]
    surf = next(n for n, p in parts.items() if p.get("kind") == "collection" and p.get("props", {}).get("cmap"))
    style = project.panel_dir("fig-1", "a") / "style.json"
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        c.event("warm.ready")
        for i, props in enumerate([{"cmap": "magma", "alpha": 0.6}, {"cmap": None, "alpha": None}]):
            S.update_style(style, surf, props)
            reply = c.call("warm_save", figure="fig-1", panels=["a"])
            assert reply["result"]["panels"]["a"]["state"] == "warm", (i, reply)
            assert _warm_bytes(project, reply, "a") == _cold_one(project, tmp_path, f"s{i}"), i
    finally:
        c.close()


PER_SAVE_SCRIPT = '''
import idofig as idf

p = idf.panels("a")
f = p["a"]
ax = f.subplots()
idf.name(ax, "main")
ax.plot([0, 1, 2], [1, 3, 2], label="one")
ax.plot([0, 1, 2], [2, 1, 3], label="two")
ax.plot([0, 1, 2], [3, 2, 1], label="three")
ax.set_title("title")
ax.legend()
idf.save(p)
'''


def test_every_key_a_save_applies_starts_from_the_scripts_artists_on_each_warm_save(project, monkeypatch, tmp_path):
    """Two warm saves of the same overrides, and a third after changing them, each equal a cold build:
    a nudge, a scale or a turn applied twice moves twice, a legend reordered twice is reordered back."""
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 30)  # never confirmed here: each save is compared cold
    write(project.root / "figures/fig-1/make.py", PER_SAVE_SCRIPT)
    doc = json.loads(read(project.figure_json("fig-1")))
    doc["producers"][0]["panels"] = ["a"]
    doc["panels"] = [p for p in doc["panels"] if p["id"] == "a"]
    project.figure_json("fig-1").write_text(json.dumps(doc))
    build(project)
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        c.event("warm.ready")
        style = project.panel_dir("fig-1", "a") / "style.json"
        parts = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))["parts"]
        LINE = next(n for n, p in parts.items() if p.get("kind") == "line")
        edits = [{"main": {"dx_mm": 1.5, "dy_mm": -1, "scale": 0.9, "rotate": 3},
                  "main.legend": {"ncols": 2, "order": "2,0,1"}, "main.title": {"fontsize": 6, "text": "edited"},
                  "main.xaxis": {"labelsize": 5}, LINE: {"vertices": {"0": [0.5, 1], "1.5": [0, 2]}}},
                 None,  # the same again
                 {"main": {"dx_mm": -1, "scale": 1.1}, "main.legend": {"ncols": 3, "order": "1,2,0"},
                  "main.title": {"fontsize": 6, "text": "edited"}, "main.xaxis": {"labelsize": 5},
                  LINE: {"vertices": {"-1": [1, 0]}}}]  # only what a save re-applies changed: still warm
        for i, edit in enumerate(edits):
            if edit is not None:
                style.unlink(missing_ok=True)
                for part, props in edit.items():
                    S.update_style(style, part, props)
            else:
                style.write_text(style.read_text() + " ")  # the same keys, the file touched
            reply = c.call("warm_save", figure="fig-1", panels=["a"])
            assert reply["result"]["panels"]["a"]["state"] == "warm", reply
            cold = _cold_one(project, tmp_path, f"c{i}")
            assert _warm_bytes(project, reply, "a") == cold, i
    finally:
        c.close()


KEY_AND_COLORBAR_SCRIPT = '''
import idofig as idf

p = idf.panels("a")
f = p["a"]
ax = f.subplots()
idf.name(ax, "main")
ax.bar([0, 1, 2], [1, 2, 3], label="before", color="#1f77b4")
ax.legend()
im = ax.imshow([[0, 1], [2, 3]], cmap="viridis", extent=(0, 2, 0, 3))
idf.colorbar(im, ax=ax, name="level")
idf.save(p)
'''


def test_a_legend_key_and_a_colorbar_follow_alike_warm_and_cold(project, monkeypatch, tmp_path):
    """0.26.0: a bar series' key following its group's override, and a colorbar's solids redrawn by its
    image's cmap with the colorbar's own cmap set again on them, draw the same bytes warm (twice: the live
    figure keeps the first save's overrides and solids) as cold."""
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 30)
    write(project.root / "figures/fig-1/make.py", KEY_AND_COLORBAR_SCRIPT)
    doc = json.loads(read(project.figure_json("fig-1")))
    doc["producers"][0]["panels"] = ["a"]
    doc["panels"] = [p for p in doc["panels"] if p["id"] == "a"]
    project.figure_json("fig-1").write_text(json.dumps(doc))
    build(project)
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        c.event("warm.ready")
        style = project.panel_dir("fig-1", "a") / "style.json"
        S.update_style(style, "main.series.before", {"facecolor": "#2a9d8f"})
        S.update_style(style, "main.image0", {"cmap": "magma_r"})
        S.update_style(style, "cbar.level.solids", {"cmap": "Greys"})
        for i in range(2):
            if i:
                style.write_text(style.read_text() + " ")  # the same keys, the file touched
            reply = c.call("warm_save", figure="fig-1", panels=["a"])
            assert reply["result"]["panels"]["a"]["state"] == "warm", reply
            warm = _warm_bytes(project, reply, "a")
            assert b'id="cbar.level.solids"' in warm and warm.count(b"fill: #2a9d8f") == 4  # 3 bars, 1 key
            assert warm == _cold_one(project, tmp_path, f"c{i}"), i
    finally:
        c.close()


def _warm_panel(project, script):
    write(project.root / "figures/fig-1/make.py", script)
    doc = json.loads(read(project.figure_json("fig-1")))
    doc["producers"][0]["panels"] = ["a"]
    doc["panels"] = [p for p in doc["panels"] if p["id"] == "a"]
    project.figure_json("fig-1").write_text(json.dumps(doc))
    build(project)
    c = Client(project)
    c.call("warm_start", figure="fig-1")
    c.event("warm.ready")
    return c, project.panel_dir("fig-1", "a") / "style.json"


TWO_SERIES_SCRIPT = '''
import idofig as idf

p = idf.panels("a")
ax = p["a"].subplots()
idf.name(ax, "main")
ax.bar([0, 1], [1, 2], label="A", color="#1f77b4")
ax.bar([0, 1], [1, 2], label="B", color="#00aa00")
ax.legend()
idf.save(p)
'''


def test_a_key_follows_its_series_warm_as_cold_whatever_its_entry_text_reads(project, monkeypatch, tmp_path):
    """0.26.1: the reviewer's sequence. Cold applies the series' group before the entry's text; warm, the
    live entry already read "Q", and a key found by its text was never found (the bars turned blue, the key
    stayed red). The key is the one made from the series, so each warm save equals a cold build."""
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 30)
    c, style = _warm_panel(project, TWO_SERIES_SCRIPT)
    try:
        steps = [("#ff0000", "Q"), ("#0000ff", "Q"), ("#0000ff", "R"), ("#1f77b4", "R")]  # the last: the script's
        for i, (colour, text) in enumerate(steps):
            style.unlink(missing_ok=True)
            S.update_style(style, "main.series.a", {"facecolor": colour})
            S.update_style(style, "main.legend.a", {"text": text})
            reply = c.call("warm_save", figure="fig-1", panels=["a"])
            assert reply["result"]["panels"]["a"]["state"] == "warm", reply
            warm = _warm_bytes(project, reply, "a")
            assert warm.count(f"fill: {colour}".encode()) == 3, i  # two bars and the key
            assert warm == _cold_one(project, tmp_path, f"c{i}"), i
    finally:
        c.close()


EXTEND_SCRIPT = '''
import numpy as np
import idofig as idf

p = idf.panels("a")
ax = p["a"].subplots()
idf.name(ax, "main")
im = ax.imshow(np.arange(16.0).reshape(4, 4), label="v")
idf.colorbar(im, ax=ax, name="v", extend="both")
idf.save(p)
'''


def test_an_extend_triangles_override_holds_through_a_cmap_redraw_warm_as_cold(project, monkeypatch, tmp_path):
    """0.28.1: the colorbar draws its extend triangles anew on a cmap override; the triangle's own override
    is set again on the new one, warm (twice, and after the override is removed) as cold."""
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 30)
    c, style = _warm_panel(project, EXTEND_SCRIPT)
    try:
        S.update_style(style, "cbar.v.extend.lower", {"facecolor": "#ff0000"})
        S.update_style(style, "main.series.v", {"cmap": "magma"})
        for i in range(2):
            if i:
                style.write_text(style.read_text() + " ")
            reply = c.call("warm_save", figure="fig-1", panels=["a"])
            assert reply["result"]["panels"]["a"]["state"] == "warm", reply
            warm = _warm_bytes(project, reply, "a")
            assert b"fill: #ff0000" in warm, i
            assert warm == _cold_one(project, tmp_path, f"c{i}"), i
        S.update_style(style, "cbar.v.extend.lower", None)
        reply = c.call("warm_save", figure="fig-1", panels=["a"])
        if reply["result"]["panels"]["a"]["state"] == "warm":
            warm = _warm_bytes(project, reply, "a")
            assert b"fill: #ff0000" not in warm
            assert warm == _cold_one(project, tmp_path, "c-removed")
    finally:
        c.close()


EMPTIED_TEXTS_SCRIPT = '''
import idofig as idf

p = idf.panels("a")
ax = p["a"].subplots()
idf.name(ax, "main")
ax.plot([0, 1], [0, 1], label="Foo")
ax.set_title("T"); ax.set_xlabel("X")
ax.legend(title="LT")
p["a"].suptitle("S")
idf.save(p)
'''


def test_a_text_emptied_by_an_override_is_still_a_part_warm_as_cold(project, monkeypatch, tmp_path):
    '''0.26.2 (review of 0.26.1): a `text` override of "" emptied the live title, x label, legend title
    and figure title; the next warm save asked the LIVE text whether there was a part, found none, and its
    manifest called those overrides detached, where a cold build names the parts and applies them. The
    SVGs were equal, so a test comparing bytes alone could not see it: this one compares the manifests.'''
    import shutil

    from idofig.project import find_project

    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 30)
    c, style = _warm_panel(project, EMPTIED_TEXTS_SCRIPT)
    emptied = ("main.title", "main.xlabel", "main.legend.title", "suptitle")
    try:
        for part in emptied:
            S.update_style(style, part, {"text": ""})
        for i in range(2):
            if i:  # the save that went wrong: the live texts are already empty
                S.update_style(style, "main.spine.top", {"linewidth": 2})
            reply = c.call("warm_save", figure="fig-1", panels=["a"])
            res = reply["result"]["panels"]["a"]
            assert res["state"] == "warm", reply
            warm = json.loads((project.root / res["manifest"]).read_text())
            copy = tmp_path / f"c{i}"
            shutil.copytree(project.root, copy, ignore=shutil.ignore_patterns(".idofig"))
            p = find_project(copy)
            build(p, force=True)
            cold = json.loads((p.panel_dir("fig-1", "a") / "manifest.json").read_text())
            assert set(emptied) <= set(cold["parts"]) and not cold["style"].get("detached"), i  # what cold says
            assert set(warm["parts"]) == set(cold["parts"]), i
            assert warm["style"] == cold["style"], i
            assert _warm_bytes(project, reply, "a") == (p.panel_dir("fig-1", "a") / "panel.svg").read_bytes(), i
    finally:
        c.close()


IDENTITY_SCRIPT = '''
import idofig as idf
from matplotlib.patches import Patch

p = idf.panels("a")
main, px, rn = p["a"].subplots(1, 3)
idf.name(main, "main"); idf.name(px, "px"); idf.name(rn, "rn")
main.bar([0, 1], [1, 2], label="A", color="#1f77b4")
tw = main.twinx(); idf.name(tw, "tw")
tw.bar([0, 1], [2, 1], label="A", color="#00aa00")
h1, l1 = main.get_legend_handles_labels(); h2, l2 = tw.get_legend_handles_labels()
main.legend(h1 + h2, l1 + l2)
px.bar([0, 1], [1, 2], label="A", color="#1f77b4")
px.legend(handles=[Patch(color="#00ff00", label="A")])
b = rn.bar([0, 1], [1, 2], label="A", color="#1f77b4")
rn.legend([b], ["Renamed"])
idf.save(p)
'''


def test_twin_proxy_and_renamed_keys_warm_as_cold(project, monkeypatch, tmp_path):
    """0.26.1: a twin's key sharing the label and a proxy's stay as drawn, a renamed entry follows — warm
    (twice: the live figure keeps the first save's overrides) as cold."""
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 30)
    c, style = _warm_panel(project, IDENTITY_SCRIPT)
    try:
        for part in ("main.series.a", "px.series.a", "rn.series.a"):
            S.update_style(style, part, {"facecolor": "#ff0000"})
        for i in range(2):
            if i:
                style.write_text(style.read_text() + " ")
            reply = c.call("warm_save", figure="fig-1", panels=["a"])
            assert reply["result"]["panels"]["a"]["state"] == "warm", reply
            warm = _warm_bytes(project, reply, "a")
            # 6 bars; main's key and the renamed key, not the twin's nor the proxy
            assert warm.count(b"fill: #ff0000") == 8, i
            assert b"fill: #00ff00" in warm and warm.count(b"fill: #00aa00") == 3, i
            assert warm == _cold_one(project, tmp_path, f"c{i}"), i
    finally:
        c.close()


def _cold_one(project, tmp_path, name):
    import shutil

    from idofig.project import find_project

    copy = tmp_path / name
    shutil.copytree(project.root, copy, ignore=shutil.ignore_patterns(".idofig"))
    p = find_project(copy)
    build(p, force=True)
    return (p.panel_dir("fig-1", "a") / "panel.svg").read_bytes()


def test_python_make_py_equals_idofig_build(project, tmp_path):
    build(project)
    built = {pid: (project.panel_dir("fig-1", pid) / "panel.svg").read_bytes() for pid in ("a", "b")}
    env = {k: v for k, v in os.environ.items() if not k.startswith("IDOFIG_") and k != "MPLBACKEND"}
    subprocess.run([sys.executable, "figures/fig-1/make.py"], cwd=project.root, check=True, env=env)
    assert {pid: (project.panel_dir("fig-1", pid) / "panel.svg").read_bytes() for pid in ("a", "b")} == built


def test_a_worker_too_large_is_refused_remembered_and_not_run_again_by_a_new_server(client, project, monkeypatch):
    monkeypatch.setenv("IDOFIG_WARM_MB", "1")
    client.call("warm_start", figure="fig-1")
    ev = client.event("warm.failed")
    assert ev["code"] == "memory" and "more than the 1 MB" in ev["reason"]
    again = client.call("warm_start", figure="fig-1")["result"]
    assert again["producers"]["make"].startswith("not warm:") and again["refused"]["make"]["code"] == "memory"
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.xlabel", {"fontsize": 9})
    r = client.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
    assert r["state"] == "refused" and r["code"] == "memory" and "1 MB" in r["reason"]
    cost = json.loads(read(project.state_dir / "warm.json"))["costs"]["fig-1/make"]
    assert cost["rss_mb"] > 1 and cost["seconds"] > 0 and cost["versions"]["idofig"]
    # a new server knows without running the script (0.22 ran it in full to learn it again)
    other = Client(project)
    try:
        res = other.call("warm_start", figure="fig-1")["result"]
        assert res["refused"]["make"]["code"] == "memory" and "when last measured" in res["refused"]["make"]["reason"]
        assert ("fig-1", "make") not in other.srv.warm.workers
        monkeypatch.setenv("IDOFIG_WARM_MB", "100000")  # a larger budget runs it
        assert other.call("warm_start", figure="fig-1")["result"]["producers"]["make"] == "starting"
        other.event("warm.ready")
    finally:
        other.close()


def test_the_memory_budget_is_shared_by_all_workers_and_read_from_the_machine():
    assert W.budget_mb() > 0
    os.environ["IDOFIG_WARM_MB"] = "1234"
    try:
        assert W.budget_mb() == 1234
        os.environ["IDOFIG_WARM_MB"] = "nonsense"
        assert W.budget_mb() == round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**20 * 0.25)
    finally:
        del os.environ["IDOFIG_WARM_MB"]


SLOW = '''
import os, signal, time
import idofig as idf
from matplotlib.artist import Artist

if os.environ.get("DEAF"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

class Slow(Artist):
    def draw(self, renderer):
        time.sleep(float(os.environ.get("SLOW_DRAW", "0")))

time.sleep(float(os.environ.get("SLOW_BOOT", "0")))
p = idf.panels("a", "b")
for pid, f in p.items():
    ax = f.subplots()
    idf.name(ax, "main")
    ax.plot([0, 1, 2], [1, 3, 2])
    f.add_artist(Slow())
idf.save(p)
'''


@pytest.fixture
def slow(project, monkeypatch):
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 0.3)
    write(project.root / "figures/fig-1/make.py", SLOW)
    build(project)
    c = Client(project)
    yield c
    c.close()


def test_a_worker_stopped_while_it_starts_stays_stopped(slow, project, monkeypatch):
    monkeypatch.setenv("SLOW_BOOT", "3")
    slow.call("warm_start", figure="fig-1")
    w = slow.srv.warm.workers[("fig-1", "make")]
    assert slow.call("warm_stop", figure="fig-1")["result"]["stopped"] == ["make"]
    for boot in [t for t in threading.enumerate() if t.name == "warm-fig-1-make"]:
        boot.join(DEADLINE)  # its boot thread is done: nothing more can be said of it (0.24.0: a 0.5 s sleep)
        assert not boot.is_alive()
    # Either order is right: stopped before its process was made (none is made), or after (it is ended).
    # Asserting only the second made this test depend on which thread ran first.
    assert (w.proc is None or _ended(w.proc)) and w.state == "stopped" and not w.failed
    assert not slow.events("warm.ready") and not slow.events("warm.failed")
    assert ("fig-1", "make") not in slow.srv.warm.workers


def test_a_worker_stopped_mid_save_answers_and_is_no_failure(slow, project, monkeypatch):
    monkeypatch.setenv("SLOW_DRAW", "1.5")
    slow.call("warm_start", figure="fig-1")
    slow.event("warm.ready")
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.title", {"fontsize": 6})
    rid = slow.send("warm_save", figure="fig-1", panels=["a"])
    w = slow.srv.warm.workers[("fig-1", "make")]
    deadline = time.monotonic() + DEADLINE
    while not w.lock.locked() and time.monotonic() < deadline:  # the save is under way
        time.sleep(0.01)
    slow.srv.warm._stop(w, "stopped")  # as warm_stop or an eviction does
    r = slow.wait(lambda m: m.get("id") == rid)["result"]["panels"]["a"]
    assert r["state"] == "refused" and r["code"] == "stopped"
    assert not slow.events("warm.failed") and not w.failed
    assert slow.call("warm_start", figure="fig-1")["result"]["producers"]["make"] == "starting"  # not "not warm"


def test_a_save_that_hangs_is_answered_and_its_worker_given_up(slow, project, monkeypatch):
    slow.call("warm_start", figure="fig-1")
    slow.event("warm.ready")
    w = slow.srv.warm.workers[("fig-1", "make")]
    monkeypatch.setattr(W, "SAVE_TIMEOUT_S", 0.5)
    os.kill(w.proc.pid, signal.SIGSTOP)  #: it reads nothing and answers nothing
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.title", {"fontsize": 6})
    r = slow.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
    assert r["state"] == "refused" and r["code"] == "timeout"
    ev = slow.event("warm.failed")
    assert ev["code"] == "timeout" and _ended(w.proc)


def test_a_script_that_never_finishes_is_given_up_by_its_timeout(slow, project, monkeypatch):
    doc = json.loads(read(project.figure_json("fig-1")))
    doc["producers"][0]["timeout_s"] = 1  # a producer's own timeout, as for a cold run
    project.figure_json("fig-1").write_text(json.dumps(doc))
    build(project)
    monkeypatch.setenv("SLOW_BOOT", "60")
    slow.call("warm_start", figure="fig-1")
    ev = slow.event("warm.failed")
    assert ev["code"] == "timeout" and "within 1 s" in ev["reason"]
    assert _ended(slow.srv.warm.workers[("fig-1", "make")].proc)


def test_a_reply_that_cannot_be_composed_is_still_answered(client, project, monkeypatch):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")

    def broken(fid):
        raise RuntimeError("no preview")
    monkeypatch.setattr(client.srv.warm, "_preview", broken)
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.title", {"fontsize": 6})
    r = client.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
    assert r["state"] == "refused" and r["code"] == "error" and "no preview" in r["reason"]


def test_a_build_decides_only_the_results_it_drew_from_their_files(client, project):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    warm = client.srv.warm
    warm.schedule_confirm = lambda fid: None
    style = project.panel_dir("fig-1", "a") / "style.json"
    S.update_style(style, "main.title", {"fontsize": 6})
    seq = client.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]["seq"]
    # a build that did not draw it (another panel's) leaves it waiting, its timer armed again
    S.update_style(project.panel_dir("fig-1", "b") / "style.json", "main.title", {"fontsize": 7})
    build(project, only=["b"])
    warm.after_build("fig-1")
    assert warm.unconfirmed("fig-1")["a"]["seq"] == seq and not client.events("warm.dropped")
    assert warm.timers["fig-1"].is_alive()
    # the panel edited again and built from the newer file: this result is never decided, and says so
    S.update_style(style, "main.title", {"fontsize": 8})
    build(project)
    warm.after_build("fig-1")
    ev = client.event("warm.dropped")
    assert ev["seq"] == {"a": seq} and ev["code"] == "superseded" and not warm.pending()
    assert not client.events("warm.confirmed") and not client.events("warm.diverged")


UNDONE_MID_RUN_SCRIPT = '''
import json, os
from pathlib import Path
import idofig as idf

p = idf.panels("a")
ax = p["a"].subplots()
idf.name(ax, "main")
ax.bar([0, 1, 2], [1, 3, 2], color="#1f77b4", edgecolor="white")
ax.set_title("t")
# The undo landing while a build runs this script: after the build fingerprinted style.json, before this save reads it.
undo = Path(os.environ.get("UNDO_MID_RUN", "/nonexistent"))
if undo.is_file():
    style = Path(__file__).parent / "panels" / "a" / "style.json"
    text = json.loads(undo.read_text())["style"]
    style.unlink(missing_ok=True) if text is None else style.write_text(text)
    undo.unlink()
idf.save(p)
'''


def test_an_override_undone_while_the_confirming_build_runs_is_dropped_never_diverged(project, monkeypatch, tmp_path):
    """0.26.3: a build fingerprinted style.json before running the script, and the script read it at its save.
    An undo between the two drew the panel without the override while the lock said with it — equal to the
    warm result's — so the confirmation compared a preview of the override with a drawing of its undo and
    remembered a divergence that switched the panel's previews off. The lock records what the run read."""
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 0.3)
    undo = tmp_path / "undo.json"
    monkeypatch.setenv("UNDO_MID_RUN", str(undo))
    c, style = _warm_panel(project, UNDONE_MID_RUN_SCRIPT)
    try:
        c.srv.warm.schedule_confirm = lambda fid: None  # the build below is the confirming one
        before = style.read_text() if style.is_file() else None
        S.update_style(style, "main.title", {"color": "#cc0000"})
        reply = c.call("warm_save", figure="fig-1", panels=["a"])
        seq = reply["result"]["panels"]["a"]["seq"]
        undo.write_text(json.dumps({"style": before}))
        build(project)
        assert not undo.exists(), "the script did not undo mid-run"
        c.srv.warm.after_build("fig-1")
        ev = c.event("warm.dropped")
        assert ev["seq"] == {"a": seq} and ev["code"] == "superseded"
        assert not c.events("warm.diverged") and not c.events("warm.confirmed")
        assert W._read_record(project)["diverged"] == {}
        # the build drew the undone file and says so: fresh, and the next edit is previewed warm
        assert figure_status(project, "fig-1").panels[0].state == "fresh"
        assert b"#cc0000" not in (project.panel_dir("fig-1", "a") / "panel.svg").read_bytes()
        S.update_style(style, "main.title", {"color": "#00aa00"})
        assert c.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]["state"] == "warm"
    finally:
        c.close()


SAVED_ONE_BY_ONE_SCRIPT = UNDONE_MID_RUN_SCRIPT.replace('p = idf.panels("a")', 'p = idf.panels("a", "b")').replace(
    'ax = p["a"].subplots()\nidf.name(ax, "main")\nax.bar([0, 1, 2], [1, 3, 2], color="#1f77b4", edgecolor="white")\nax.set_title("t")',
    'for k in "ab":\n    ax = p[k].subplots()\n    idf.name(ax, "main")\n    ax.bar([0, 1, 2], [1, 3, 2], color="#1f77b4", edgecolor="white")\n    ax.set_title("t")',
).replace("idf.save(p)", 'idf.save(p["a"])\nidf.save(p["b"])')


def test_a_script_that_saves_panel_by_panel_records_what_every_save_read(project, monkeypatch, tmp_path):
    """0.26.3 (its review): each `idf.save` call wrote the run's report anew, so a script saving its panels
    one call at a time reported only the LAST panel's style; every earlier panel fell back to the fingerprint
    taken before the run, and the undo-during-the-build race still remembered a divergence for it."""
    assert 'idf.save(p["a"])\nidf.save(p["b"])' in SAVED_ONE_BY_ONE_SCRIPT and 'for k in "ab":' in SAVED_ONE_BY_ONE_SCRIPT
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 0.3)
    undo = tmp_path / "undo.json"
    monkeypatch.setenv("UNDO_MID_RUN", str(undo))
    write(project.root / "figures/fig-1/make.py", SAVED_ONE_BY_ONE_SCRIPT)
    build(project)
    c = Client(project)
    c.call("warm_start", figure="fig-1")
    c.event("warm.ready")
    style = project.panel_dir("fig-1", "a") / "style.json"
    try:
        c.srv.warm.schedule_confirm = lambda fid: None  # the build below is the confirming one
        before = style.read_text() if style.is_file() else None
        S.update_style(style, "main.title", {"color": "#cc0000"})
        reply = c.call("warm_save", figure="fig-1", panels=["a"])
        seq = reply["result"]["panels"]["a"]["seq"]
        undo.write_text(json.dumps({"style": before}))
        build(project)
        assert not undo.exists(), "the script did not undo mid-run"
        c.srv.warm.after_build("fig-1")
        ev = c.event("warm.dropped")
        assert ev["seq"] == {"a": seq} and ev["code"] == "superseded"
        assert not c.events("warm.diverged") and W._read_record(project)["diverged"] == {}
        assert {p.id: p.state for p in figure_status(project, "fig-1").panels} == {"a": "fresh", "b": "fresh"}
    finally:
        c.close()


def test_what_is_remembered_holds_for_its_versions_survives_a_corrupt_file_and_is_bounded(project):
    build(project)
    fp = "f" * 64
    W._update_record(project, lambda d: d["diverged"].update({"fig-1/make/a/size": {
        "fingerprint": fp, "versions": W.built_versions(project, "fig-1", "make"), "panel": "a", "at": "x",
        "reason": "r"}}))
    assert W.diverged(project, "fig-1", "make", fp) == {("a", "size"): {
        "fingerprint": fp, "versions": W.built_versions(project, "fig-1", "make"), "panel": "a", "at": "x",
        "reason": "r"}}
    assert W.diverged(project, "fig-1", "make", fp, versions={"idofig": "9.9", "matplotlib": "9.9"}) == {}
    (project.state_dir / "warm.json").write_text("{not json")
    assert W.diverged(project, "fig-1", "make", fp) == {}
    W._update_record(project, lambda d: d["costs"].update(
        {f"fig-1/p{i}": {"at": f"{i:04d}", "fingerprint": fp} for i in range(W.KEPT_RECORDS + 40)}))
    W._update_record(project, lambda d: d["costs"].update({"fig-9/gone": {"at": "9999"}}))  # no such figure
    costs = json.loads(read(project.state_dir / "warm.json"))["costs"]
    assert len(costs) == W.KEPT_RECORDS and "fig-1/p0" not in costs and "fig-9/gone" not in costs


# ----------------------------------------------------------------------------- 0.24.0: review of a5e6d20
# Each test below failed on 0.23.0 (a5e6d20); the comment says how.

ENDS = ("warm.confirmed", "warm.diverged", "warm.dropped")


def test_each_warm_result_ends_in_exactly_one_event_under_interleaved_saves_and_builds(project):
    # 0.23 decided outside the lock: a save landing between after_build's snapshot and its events dropped
    # the old seq as superseded, and after_build then confirmed the same seq; two builds both confirmed it.
    from collections import Counter

    from idofig.build import read_lock

    build(project)
    events = []
    warm = W.Warm(project, events.append, lambda *a, **k: None, lambda fid: None)
    try:
        entry = read_lock(project, "fig-1")["panels"]["a"]
        w = W._Worker("fig-1", "make", entry["shared"])
        saved = {"a": {"seconds": 0, "svg_sha": sha256_file(project.panel_dir("fig-1", "a") / "panel.svg"),
                       "style": entry["style"], "size": entry["size"], "raced": False}}  # what a build confirms
        issued = []
        # Deterministically first: a save lands while a build's decision is read off disk.
        import idofig.build as B

        real = B.figure_status
        out, dropped = warm._results(w, {"saved": saved})
        issued.append(out["a"]["seq"])

        def save_meanwhile(*a, **k):
            B.figure_status = real
            o, d = warm._results(w, {"saved": saved})
            issued.append(o["a"]["seq"])
            warm._drop("fig-1", d)
            return real(*a, **k)
        B.figure_status = save_meanwhile
        try:
            warm.after_build("fig-1")
        finally:
            B.figure_status = real

        def saver():
            for _ in range(40):
                out, dropped = warm._results(w, {"saved": saved})
                issued.append(out["a"]["seq"])
                warm._drop("fig-1", dropped)

        def builder():
            for _ in range(40):
                warm.after_build("fig-1")
        threads = [threading.Thread(target=f) for f in (saver, saver, builder, builder)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        warm.after_build("fig-1")  # the last result is decided too
        ended = Counter(seq for e in events if e["event"] in ENDS for seq in e["seq"].values())
        assert len(issued) == 82 and sorted(ended) == sorted(issued) and set(ended.values()) == {1}, \
            [s for s, n in ended.items() if n > 1][:5]
    finally:
        warm.close()


def test_seq_increases_across_servers(project):
    # 0.23 started every server at 0: a GUI holding seq 5 from the last server read the new one's 1 as old.
    first = W.Warm(project, lambda e: None, lambda *a, **k: None, lambda fid: None)
    first.seq += 50  # results it made
    first.close()
    second = W.Warm(project, lambda e: None, lambda *a, **k: None, lambda fid: None)
    try:
        assert second.seq > first.seq and second.seq < 2**53  # and exact in a JavaScript number
    finally:
        second.close()


def test_a_server_whose_warm_directory_cannot_be_made_starts_and_refuses_warm_by_a_code(project):
    # 0.23 raised in Warm.__init__ (a read-only .idofig, no lock), and the whole server failed to start.
    build(project)
    shutil.rmtree(project.state_dir / "warm", ignore_errors=True)
    (project.state_dir / "warm").write_text("not a directory")
    c = Client(project)
    try:
        r = c.call("warm_start", figure="fig-1")["result"]
        assert r["refused"]["make"]["code"] == "unavailable" and "cannot be made" in r["refused"]["make"]["reason"]
        a = c.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
        assert a["state"] == "fresh"
        S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.title", {"fontsize": 6})
        a = c.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
        assert a["state"] == "refused" and a["code"] == "unavailable"
        assert c.call("status", figures=["fig-1"])["result"][0]["id"] == "fig-1"  # the rest of the server works
    finally:
        c.close()


def test_a_starting_servers_directory_is_never_taken_for_a_dead_one(project, monkeypatch):
    # 0.23 made <pid>-<nonce>, then locked its .owner: a server scanning between saw no lock and removed it.
    base = project.state_dir / "warm"
    real = W.fcntl.flock

    def another_server_scans(fh, op):
        if op & W.fcntl.LOCK_EX and getattr(fh, "name", "").endswith(".owner") and base.is_dir():
            for d in base.iterdir():
                if d.is_dir() and W._dead(d):
                    shutil.rmtree(d, ignore_errors=True)
        return real(fh, op)
    monkeypatch.setattr(W.fcntl, "flock", another_server_scans)
    warm = W.Warm(project, lambda e: None, lambda *a, **k: None, lambda fid: None)
    monkeypatch.setattr(W.fcntl, "flock", real)
    try:
        assert warm.dir.parent == base and (warm.dir / ".owner").is_file() and not W._dead(warm.dir)
    finally:
        warm.close()


def test_an_error_on_the_boot_thread_ends_in_warm_failed_with_the_worker_stopped(client, project, monkeypatch):
    # 0.23 raised inside the daemon thread: the worker stayed `starting` for ever, its process alive.
    import idofig.build as B

    def broken(*a, **k):
        raise OSError("no lock: ENOLCK")
    monkeypatch.setattr(B, "figure_status", broken)  # what the boot gate reads once the script has drawn
    client.call("warm_start", figure="fig-1")
    ev = client.event("warm.failed")
    monkeypatch.undo()
    w = client.srv.warm.workers[("fig-1", "make")]
    assert ev["code"] == "error" and "ENOLCK" in ev["reason"] and w.state == "stopped" and _ended(w.proc)


def test_records_that_cannot_be_written_are_kept_in_memory_and_said_once(client, project, monkeypatch):
    # 0.23 raised from the boot thread when .idofig/warm.json could not be written (read-only, a full disk).
    def read_only(*a, **k):
        raise OSError("read-only file system")
    monkeypatch.setattr(W, "_update_record", read_only)
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    warm = client.srv.warm
    w = warm.workers[("fig-1", "make")]
    assert W.remembered_cost(project, "fig-1", "make", w.shared, extra=warm.mem)["rss_mb"] > 0
    warm._record_divergence("fig-1", "make", "a", "size", w.shared, "a", "r")
    assert ("a", "size") in W.diverged(project, "fig-1", "make", w.shared, extra=warm.mem)
    assert len(client.events("warm.unpersisted")) == 1 and "memory only" in client.events("warm.unpersisted")[0]["reason"]


def test_warm_bookkeeping_that_fails_never_turns_a_good_build_into_an_error(client, project):
    # 0.23 ran after_build inside the build's try: build.done ok:false for a build that succeeded, the other
    # figures skipped, and after_build called again from the except branch.
    warm = client.srv.warm
    with warm.lock:
        warm.results["fig-1"] = {"a": {"seq": 7, "builds": 0}}  # a result its bookkeeping cannot read
    reply = client.call("build", figures=["fig-1"])
    assert reply["result"]["ok"] and client.event("build.done")["ok"] is True
    ev = client.event("warm.dropped")
    assert ev["seq"] == {"a": 7} and ev["code"] == "failed" and not warm.pending()


def test_a_script_that_fails_at_boot_is_not_run_again_by_a_new_server(client, project):
    # 0.23 remembered only costs: every new server ran a failing script once more to learn it again.
    write(project.root / "figures/fig-1/make.py", "raise SystemExit('no data today')\n")
    client.call("warm_start", figure="fig-1")
    assert client.event("warm.failed")["code"] == "failed"
    c2 = Client(project)
    try:
        r = c2.call("warm_start", figure="fig-1")["result"]
        assert r["producers"]["make"].startswith("not warm") and r["refused"]["make"]["code"] == "failed"
        assert "when last run" in r["refused"]["make"]["reason"] and ("fig-1", "make") not in c2.srv.warm.workers
    finally:
        c2.close()


def test_starting_workers_count_their_remembered_memory_against_the_budget(project, monkeypatch):
    # 0.23 counted only ready workers: several starting ones, each known to be large, overshot the budget.
    monkeypatch.setenv("IDOFIG_WARM_MB", "1000")
    events = []
    warm = W.Warm(project, events.append, lambda *a, **k: None, lambda fid: None)
    try:
        old, new = W._Worker("fig-1", "old", "x"), W._Worker("fig-1", "new", "y")
        old.state, old.rss_mb, old.used = "ready", 600.0, 1.0
        new.known_mb, new.used = 600.0, 2.0  # starting
        warm.workers.update({("fig-1", "old"): old, ("fig-1", "new"): new})
        warm._fit_budget(keep=new)
        assert old.state == "stopped" and new.state == "starting"
        assert [e["code"] for e in events if e["event"] == "warm.stopped"] == ["evicted"]
    finally:
        warm.close()


def test_stopping_a_worker_that_does_not_end_does_not_hold_the_manager(slow, project, monkeypatch):
    # 0.23 waited up to 5 s for the process under the manager's lock, stalling every save and status.
    monkeypatch.setenv("DEAF", "1")  # its script ignores SIGTERM: only the kill after 5 s ends it
    slow.call("warm_start", figure="fig-1")
    slow.event("warm.ready")
    w = slow.srv.warm.workers[("fig-1", "make")]
    t0 = time.monotonic()
    slow.srv.warm._stop(w, "stopped")
    assert time.monotonic() - t0 < 1.0 and _ended(w.proc)


def test_a_warm_save_reports_the_scripts_own_limits_though_the_live_figure_keeps_an_override(client, project):
    # A limit stays set on the live figure after a save: read after the first warm save, the script's xlim
    # was the override's (0.24.0 keeps what the script left, as `base` does for a property).
    script = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))["axes"]["main"]["script"]
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    client.srv.warm.schedule_confirm = lambda fid: None
    style = project.panel_dir("fig-1", "a") / "style.json"
    for xmin in (0.1, 0.2):
        S.update_style(style, "main", {"xmin": xmin})
        reply = client.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
        man = json.loads((project.root / reply["manifest"]).read_text())["axes"]["main"]
        assert man["xlim"][0] == xmin and man["script"] == script


# Each test below failed on 0.24.0 (9bb6c8c); the comment says how.

FAILABLE = 'import os\nif os.environ.get("FAIL_BOOT"):\n    raise SystemExit("no data today")\n' + SLOW


@pytest.fixture
def failable(project, monkeypatch):
    """A producer whose script fails at boot while FAIL_BOOT is set: a cause outside its fingerprint."""
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 0.3)
    write(project.root / "figures/fig-1/make.py", FAILABLE)
    build(project)
    monkeypatch.setenv("FAIL_BOOT", "1")
    c = Client(project)
    c.call("warm_start", figure="fig-1")
    assert c.event("warm.failed")["code"] == "failed"
    monkeypatch.delenv("FAIL_BOOT")  # the cause is gone; script, inputs and versions are unchanged
    yield c
    c.close()


def test_a_remembered_boot_failure_expires_and_is_tried_again(failable, project, monkeypatch):
    # 0.24.0 refused the producer for good, in this server and every later one, until its files changed.
    c2 = Client(project)
    try:
        r = c2.call("warm_start", figure="fig-1")["result"]["refused"]["make"]
        assert r["code"] == "failed" and r["retryable"] is True and "retry: true" in r["reason"]
        path = project.state_dir / "warm.json"
        doc = json.loads(read(path))
        doc["costs"]["fig-1/make"]["failed"]["at_s"] -= W.FAILURE_MEMORY_S + 1  # recorded longer ago than it holds
        write(path, json.dumps(doc))
        assert c2.call("warm_start", figure="fig-1")["result"]["producers"]["make"] == "starting"
        c2.event("warm.ready")
        assert "failed" not in json.loads(read(path))["costs"]["fig-1/make"]  # a good run forgets the failure
    finally:
        c2.close()
    # the server that saw it fail (its worker and its memory of the record) forgets it too, once it is as old
    assert failable.call("warm_start", figure="fig-1")["result"]["refused"]["make"]["retryable"] is True
    monkeypatch.setattr(W, "FAILURE_MEMORY_S", 0)
    assert failable.call("warm_start", figure="fig-1")["result"]["producers"]["make"] == "starting"
    failable.event("warm.ready")


def test_retry_tries_a_remembered_failure_at_once(failable, project):
    # 0.24.0 had no way to ask: a timeout under load disabled warm previews for that producer indefinitely.
    c2 = Client(project)
    try:
        r = c2.call("warm_start", figure="fig-1", retry=True)["result"]
        assert r["producers"]["make"] == "starting" and r["refused"] == {}
        c2.event("warm.ready")
    finally:
        c2.close()
    r = failable.call("warm_start", figure="fig-1", retry=True)["result"]  # the server that saw it fail
    assert r["producers"]["make"] == "starting"
    failable.event("warm.ready")


def test_retry_does_not_override_the_memory_budget(client, project, monkeypatch):
    monkeypatch.setenv("IDOFIG_WARM_MB", "1")
    client.call("warm_start", figure="fig-1")
    assert client.event("warm.failed")["code"] == "memory"
    for c in (client, Client(project)):  # its own failed worker, and a new server's remembered cost
        try:
            r = c.call("warm_start", figure="fig-1", retry=True)["result"]["refused"]["make"]
            assert r["code"] == "memory" and "retryable" not in r
            assert c is client or ("fig-1", "make") not in c.srv.warm.workers
        finally:
            if c is not client:
                c.close()


def test_a_stale_boot_thread_never_removes_a_new_workers_birth_output(client, project, monkeypatch):
    # 0.24.0: every worker of a producer was born in one directory, and a boot thread stopped by a restart
    # between its read and its cleanup removed it while the new worker's script had written into it.
    import idofig.build as B

    real, warm = B.figure_status, client.srv.warm
    seen: dict = {}
    b_in_gap = threading.Event()

    def figure_status_in_gap(project_, fid):
        if "a" not in seen:  # the first worker, after its script ran: a restart lands here
            seen["a"] = threading.current_thread()
            warm.stop("fig-1")
            assert warm.start("fig-1", "make") == ("starting", None)
            assert b_in_gap.wait(DEADLINE)
        else:  # the new worker, its script done and its birth output written: let the old thread end first
            b_in_gap.set()
            seen["a"].join(DEADLINE)
            seen["b"] = sorted(p.parent.name for p in (warm.dir / "birth").rglob("panel.svg"))
        return real(project_, fid)

    monkeypatch.setattr(B, "figure_status", figure_status_in_gap)
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    assert seen["b"] == ["a", "b"]


SLOW_ONE = '''
import time
import idofig as idf

t0 = time.time()
p = idf.panels("{pid}")
ax = p["{pid}"].subplots()
idf.name(ax, "main")
time.sleep(0.8)
with open("data/boots.txt", "a") as fh:
    fh.write(f"{pid} {{t0}} {{time.time()}}\\n")
idf.save(p)
'''


def _producers(project, n):
    """fig-1 with ``n`` one-panel producers p0…, each taking 0.8 s to boot and logging when it ran."""
    ids = [f"p{i}" for i in range(n)]
    doc = json.loads(read(project.figure_json("fig-1")))
    doc["producers"] = [{"id": i, "run": ["python", f"figures/fig-1/{i}.py"], "panels": [i]} for i in ids]
    doc["panels"] = [{"id": i, "letter": chr(97 + k), "place": {"x": k * 30.0, "y": 0, "w": 28, "h": 28}}
                     for k, i in enumerate(ids)]
    project.figure_json("fig-1").write_text(json.dumps(doc))
    for i in ids:
        write(project.root / f"figures/fig-1/{i}.py", SLOW_ONE.format(pid=i))
    build(project)
    (project.root / "data" / "boots.txt").unlink()
    return ids


def _boots(project):
    """``[(producer, start, end)]`` of every warm boot, in the order they started."""
    rows = [line.split() for line in read(project.root / "data" / "boots.txt").splitlines()]
    return sorted(((p, float(a), float(b)) for p, a, b in rows), key=lambda r: r[1])


def _most_at_once(boots):
    return max(sum(1 for _, a, b in boots if a <= t < b) for _, t, _ in boots)


def test_prewarm_boots_two_at_a_time_and_a_never_measured_producer_alone(project, monkeypatch):
    # 0.29.0: a prewarm booted every producer at once (a cortex figure: eight scripts, ~30 s of CPU and >1 GB
    # each, before the budget had measured one). The overlap is read from what each script logged.
    ids = _producers(project, 4)
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        c.wait(lambda m: len(c.events("warm.ready")) == 4)
    finally:
        c.close()
    assert _most_at_once(_boots(project)) == 1  # never measured: each alone
    (project.root / "data" / "boots.txt").unlink()
    monkeypatch.setattr(W, "remembered_cost", lambda *a, **k: {"rss_mb": 50.0, "seconds": 1.0, "at": "then"})
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        c.wait(lambda m: len(c.events("warm.ready")) == 4)
    finally:
        c.close()
    assert _most_at_once(_boots(project)) == 2 and len(_boots(project)) == len(ids)


def test_the_selected_producer_boots_first_and_an_edit_jumps_the_queue(project, monkeypatch):
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 60)  # its confirming build would log a fifth run
    _producers(project, 4)
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1", producers=["p0", "p1"])  # p0 boots, p1 waits (never measured)
        c.call("warm_start", figure="fig-1", producers=["p2"], priority=5)  # the selection's: before p1
        c.call("warm_start", figure="fig-1", producers=["p3"])
        S.update_style(project.panel_dir("fig-1", "p3") / "style.json", "main.xlabel", {"fontsize": 9})
        assert c.call("warm_save", figure="fig-1", panels=["p3"])["result"]["panels"]["p3"]["state"] == "warm"  # waited
        c.wait(lambda m: len(c.events("warm.ready")) == 4)
        assert "error" in c.call("warm_start", figure="fig-1", priority=101)
    finally:
        c.close()
    assert [p for p, _, _ in _boots(project)] == ["p0", "p3", "p2", "p1"]


def test_the_producer_being_edited_is_never_evicted_for_a_prewarm(project, monkeypatch):
    monkeypatch.setattr(W, "MAX_WORKERS", 1)
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 30)
    _producers(project, 3)
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1", producers=["p0"])
        c.event("warm.ready", producer="p0")
        S.update_style(project.panel_dir("fig-1", "p0") / "style.json", "main.xlabel", {"fontsize": 9})
        assert c.call("warm_save", figure="fig-1", panels=["p0"])["result"]["panels"]["p0"]["state"] == "warm"
        c.call("warm_start", figure="fig-1", producers=["p1", "p2"])
        stopped = [e["producer"] for e in c.events("warm.stopped")]
        assert "p0" not in stopped and set(stopped) >= {"p1"}
    finally:
        c.close()


def test_an_idle_exit_is_a_stop_and_the_next_edit_restarts_its_worker(client, project, monkeypatch):
    # 0.31.0: a worker that exited idle was read as one that died (`failed`, remembered for an hour), so every later
    # edit of its producer waited for its script. It now says goodbye; the next save starts a new worker and waits.
    monkeypatch.setattr(W, "IDLE_S", 0.5)
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready")
    w = client.srv.warm.workers[("fig-1", "make")]
    assert w.proc.wait(DEADLINE) == 0  # gone idle
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.xlabel", {"fontsize": 9})
    r = client.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
    assert r["state"] == "warm", r
    assert not client.events("warm.failed")
    assert w.state == "stopped" and w.code == "stopped" and not w.failed
    assert len(client.events("warm.ready")) == 2
    assert client.call("warm_start", figure="fig-1")["result"]["producers"]["make"] in {"ready", "starting"}


def test_an_edit_during_boot_waits_for_the_worker_and_the_script_runs_once(project, monkeypatch):
    # 0.31.0: a save asked while its worker booted answered `starting`, and a client ran the script cold beside
    # it — twice for one edit. It now waits for the worker; the script's runs are read from what it logged.
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 0.3)
    _producers(project, 1)
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        S.update_style(project.panel_dir("fig-1", "p0") / "style.json", "main.xlabel", {"fontsize": 9})
        r = c.call("warm_save", figure="fig-1", panels=["p0"])["result"]["panels"]["p0"]
        assert r["state"] == "warm", r
        assert len(_boots(project)) == 1  # the worker's run alone
        assert c.event("warm.confirmed")["seq"] == {"p0": r["seq"]}
    finally:
        c.close()


def test_an_edit_waits_for_a_booting_worker_a_bounded_time(project, monkeypatch):
    monkeypatch.setattr(W, "BOOT_WAIT_S", 0.05)
    _producers(project, 1)
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        S.update_style(project.panel_dir("fig-1", "p0") / "style.json", "main.xlabel", {"fontsize": 9})
        assert c.call("warm_save", figure="fig-1", panels=["p0"])["result"]["panels"]["p0"] == {"state": "starting"}
        c.event("warm.ready")
    finally:
        c.close()


# ---------------------------------------------------------------------------- warm_render (0.31.0)


def test_warm_render_draws_what_the_committed_edit_draws_and_writes_nothing_else(client, project, tmp_path):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready", producer="make")
    style = project.panel_dir("fig-1", "a") / "style.json"
    files = {p: p.read_bytes() for p in (project.figure_json("fig-1"), *project.figure_dir("fig-1").rglob("*.json"))}
    edit = {"fontsize": 9, "color": "#cc0000"}
    r = client.call("warm_render", figure="fig-1", panel="a", props=[{"part": "main.xlabel", "props": edit}])["result"]
    assert r["state"] == "rendered" and r["svg"].startswith(".idofig/warm/") and "seq" not in r, r
    rendered = (project.root / r["svg"]).read_bytes()
    # nothing a build or an undo reads was touched, and nothing waits for a confirmation
    assert {p: p.read_bytes() for p in files} == files
    assert client.srv.warm.pending() == []
    # the same edit, committed: a warm save of it and a cold build both draw the rendered bytes
    S.update_style(style, "main.xlabel", edit)
    saved = client.call("warm_save", figure="fig-1", panels=["a"])
    assert _warm_bytes(project, saved, "a") == rendered == _cold(project, tmp_path, "cold")["a"]


def test_warm_render_draws_a_size_as_a_resize_would(client, project, tmp_path):
    client.call("warm_start", figure="fig-1")
    client.event("warm.ready", producer="make")
    place = next(p for p in json.loads(read(project.figure_json("fig-1")))["panels"] if p["id"] == "a")["place"]
    size = {"w": place["w"] + 12, "h": place["h"] - 4}
    r = client.call("warm_render", figure="fig-1", panel="a", size=size)["result"]
    assert r["state"] == "rendered" and r["size"] == [size["w"], size["h"]], r
    rendered = (project.root / r["svg"]).read_bytes()
    S.update_figure(project.figure_json("fig-1"), [{"op": "place", "panel": "a", **size}])
    assert rendered == _cold(project, tmp_path, "cold")["a"]


def test_warm_render_refuses_what_it_cannot_draw_truly(project, monkeypatch, tmp_path):
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 0.3)
    write(project.root / "figures/fig-1/make.py", SIZE_BRANCHING)
    build(project)
    c = Client(project)
    try:
        c.call("warm_start", figure="fig-1")
        c.event("warm.ready")
        # a script that reads its size: once it diverged on a size, a render of a size is refused by name
        S.update_figure(project.figure_json("fig-1"), [{"op": "place", "panel": "a", "w": 60}])
        c.call("warm_save", figure="fig-1", panels=["a"])
        c.event("warm.diverged")
        r = c.call("warm_render", figure="fig-1", panel="a", size={"w": 40, "h": 30})["result"]
        assert r["state"] == "refused" and r["code"] == "diverged", r
        # a key a live figure cannot put back is refused, never left set
        r = c.call("warm_render", figure="fig-1", panel="b",
                   props=[{"part": "main.title", "props": {"rotation": 30}}])["result"]
        assert r["state"] == "refused" and r["code"] == "not-reversible" and "main.title.rotation" in r["reason"], r
        # a bad request is an error, not a refusal
        bad = c.call("warm_render", figure="fig-1", panel="a", size={"w": 0, "h": 30})
        assert "error" in bad
    finally:
        c.close()
