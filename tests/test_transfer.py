"""A panel is portable (0.16.0, SPEC.md *Unplaced panels*, *Moving and copying panels*,
`panel.order`): unplaced panels, a remove that never breaks a build, transfer and duplicate with
their refusals, all-or-nothing writes and the one-step undo, and stacking order.

Where the expected bytes come from: never from the code under test agreeing with itself. A panel
that stays, or a panel that travels, must draw exactly what the same script drew for it before the
edit (the conftest producer draws each panel on its own figure, so its bytes depend on nothing
else), read from that earlier build; a transferred figure built by `idofig build` must equal a
direct `python <script>` run of it byte for byte (SPEC.md, Running a producer).

Reproduce: `.venv/bin/python -m pytest tests/test_transfer.py`. Written 2026-12-09.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys

import pytest

from idofig import spec as S
from idofig import transfer as T
from idofig.build import build, check, figure_status
from idofig.cli import main as cli
from idofig.compose import compose
from idofig.errors import IdofigError, SpecError
from idofig.fsutil import sha256_file
from idofig.serve import Server

from conftest import PRODUCER, read, write


def _doc(project, fid="fig-1"):
    return json.loads(read(project.figure_json(fid)))


def _svg(project, fid, pid):
    return (project.panel_dir(fid, pid) / "panel.svg").read_bytes()


def _states(project, fid):
    return {p.id: p.state for p in figure_status(project, fid).panels}


def _new_figure(project, fid="fig-2", panels=()):
    """A second figure; with ``panels``, drawn by its own make.py (the conftest producer)."""
    doc = {"schema": 2, "id": fid, "width": {"preset": "double"},
           "producers": [{"id": "make", "run": ["python", f"figures/{fid}/make.py"], "inputs": ["data/values.json"],
                          "panels": list(panels)}] if panels else [],
           "panels": [{"id": p, "place": {"x": 0, "y": 70, "w": 88, "h": 60}} for p in panels],
           "annotations": []}
    write(project.figure_json(fid), json.dumps(doc, indent=2) + "\n")
    if panels:
        write(project.figure_dir(fid) / "make.py", PRODUCER.format(panels=tuple(panels)))


def _files(d):
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts}


# ----------------------------------------------------------------------------- unplaced panels


def test_an_unplaced_panel_is_drawn_and_discarded_and_the_placed_one_draws_as_before(project):
    build(project)
    a_before = _svg(project, "fig-1", "a")
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.remove", "id": "b"}])
    doc = _doc(project)
    assert doc["schema"] == 5
    assert doc["producers"][0]["panels"] == ["a"]
    assert doc["producers"][0]["unplaced"] == {"b": {"w": 88, "h": 60}}  # b's place size: the script still gets it
    rep = build(project, force=True)
    assert rep.ok, rep.to_json()
    assert _svg(project, "fig-1", "a") == a_before
    assert "panel b" not in read(project.figure_dir("fig-1") / "figure.svg")
    assert _states(project, "fig-1") == {"a": "fresh"}


def test_a_panel_the_script_asks_for_that_nobody_declared_still_fails(project):
    doc = _doc(project)
    doc["producers"][0]["panels"] = ["a"]
    doc["panels"] = doc["panels"][:1]
    write(project.figure_json("fig-1"), json.dumps(doc))
    rep = build(project)
    assert not rep.ok
    assert "'b' is not in figures/fig-1/figure.json" in rep.runs[0].error
    assert "unplaced" in rep.runs[0].error


def test_figure_json_refuses_a_malformed_unplaced_or_draws():
    base = {"schema": 5, "id": "f", "width": {"mm": 100},
            "panels": [{"id": "a", "place": {"x": 0, "y": 0, "w": 10, "h": 10}},
                       {"id": "c", "draws": "a", "place": {"x": 0, "y": 0, "w": 10, "h": 10}}],
            "producers": [{"id": "m", "run": ["python", "m.py"], "panels": ["a"], "unplaced": {"b": {"w": 0, "h": 5}}}]}
    problems = S.validate_figure(base, expected_id="f")
    assert any("unplaced['b'] must be {w, h}" in p for p in problems)
    base["producers"][0]["unplaced"] = {"a": {"w": 5, "h": 5}}
    assert any("unplaced 'a' is also drawn as panel 'a'" in p for p in S.validate_figure(base, expected_id="f"))
    base["producers"][0]["unplaced"] = {}
    base["producers"][0]["panels"] = ["a", "c"]
    assert any("both draw 'a'" in p for p in S.validate_figure(base, expected_id="f"))
    base["producers"][0]["panels"] = ["a"]
    base["panels"][1]["image"] = "x.png"
    assert any("draws is for a drawn panel" in p for p in S.validate_figure(base, expected_id="f"))


# ----------------------------------------------------------------------------- panel.remove


def test_removing_the_last_panel_keeps_the_producer_never_runs_it_and_re_adding_re_attaches(project):
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.xlabel", {"fontsize": 9})
    S.update_figure(project.figure_json("fig-1"), [{"op": "producer.set", "id": "make", "cost": "expensive",
                                                    "timeout_s": 50}])
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.remove", "id": "b"},
                                                   {"op": "panel.remove", "id": "a"}])
    doc = _doc(project)
    # 0.17 dropped the producer here, and its unplaced, inputs, cost and timeout with it: nothing to re-add to.
    assert doc["panels"] == [] and doc["producers"] == [
        {"id": "make", "run": ["python", "figures/fig-1/make.py"], "inputs": ["data/values.json"], "panels": [],
         "cost": "expensive", "timeout_s": 50, "unplaced": {"b": {"w": 88, "h": 60}, "a": {"w": 88, "h": 60}}}]
    assert (project.figure_dir("fig-1") / "make.py").is_file()
    assert (project.panel_dir("fig-1", "a") / "style.json").is_file()
    rep = build(project)
    assert rep.ok and rep.runs == []  # nothing placed: it runs for nothing never
    assert check(project).ok
    S.update_figure(project.figure_json("fig-1"), [
        {"op": "panel.add", "id": "a", "place": {"x": 0, "y": 0, "w": 88, "h": 60}, "producer": "make"},
        {"op": "panel.add", "id": "b", "place": {"x": 92, "y": 0, "w": 88, "h": 60}, "producer": "make"}])
    doc = _doc(project)
    assert doc["producers"][0]["panels"] == ["a", "b"] and "unplaced" not in doc["producers"][0]
    assert doc["schema"] == 2  # nothing of 0.16 is left in it
    assert build(project).ok
    man = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))
    assert man["parts"]["main.xlabel"]["props"]["fontsize"] == 9  # its kept style.json re-attached


def test_removing_a_panel_an_arrow_points_at_detaches_the_arrow_and_a_new_one_is_still_refused(project):
    S.update_figure(project.figure_json("fig-1"), [{"op": "annotation.add", "annotation": {
        "id": "p", "type": "arrow", "from": {"x": 0, "y": 0}, "to": {"panel": "b", "x": 5, "y": 5}}}])
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.remove", "id": "b"}])
    assert _doc(project)["annotations"][0]["id"] == "p"  # kept
    res = compose(project, "fig-1", write=False)
    assert res.detached == [{"id": "p", "reason": "panel 'b' no longer exists"}]
    with pytest.raises(SpecError, match="names panel 'b', which is not a panel"):
        S.update_figure(project.figure_json("fig-1"), [{"op": "annotation.add", "annotation": {
            "id": "q", "type": "arrow", "from": {"x": 0, "y": 0}, "to": {"panel": "b", "x": 1, "y": 1}}}])


# ----------------------------------------------------------------------------- panel.order


def test_panel_order_restacks_and_compose_draws_in_that_order(project):
    build(project)
    path = project.figure_json("fig-1")
    S.update_figure(path, [{"op": "panel.add", "id": "c", "place": {"x": 0, "y": 70, "w": 10, "h": 10}}])
    ids = lambda: [p["id"] for p in _doc(project)["panels"]]  # noqa: E731
    S.update_figure(path, [{"op": "panel.order", "panel": "c", "to": "back"}])
    assert ids() == ["c", "a", "b"]
    S.update_figure(path, [{"op": "panel.order", "panel": "c", "to": "forward"}])
    assert ids() == ["a", "c", "b"]
    S.update_figure(path, [{"op": "panel.order", "panel": "a", "to": "front"}])
    assert ids() == ["c", "b", "a"]
    S.update_figure(path, [{"op": "panel.order", "panel": "a", "to": "backward"}])
    assert ids() == ["c", "a", "b"]
    S.update_figure(path, [{"op": "panel.order", "panel": "b", "to": 0}])
    assert ids() == ["b", "c", "a"]
    svg = compose(project, "fig-1", write=False).svg
    assert svg.index('data-idofig-panel="b"') < svg.index('data-idofig-panel="a"')  # later is on top
    for bad in (3, -1, True, "top"):
        with pytest.raises(SpecError, match="panel.order to must be"):
            S.update_figure(path, [{"op": "panel.order", "panel": "b", "to": bad}])


# ----------------------------------------------------------------------------- transfer


def test_a_moved_panel_draws_the_same_bytes_and_its_figure_builds_by_engine_and_by_direct_run(project):
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.title", {"color": "#cc0000"})
    S.update_figure(project.figure_json("fig-1"), [{"op": "annotation.add", "annotation": {
        "id": "to-a", "type": "arrow", "from": {"x": 0, "y": 0}, "to": {"panel": "a", "x": 5, "y": 5}}}])
    build(project)
    a_before, b_before = _svg(project, "fig-1", "a"), _svg(project, "fig-1", "b")
    _new_figure(project)
    res = T.transfer_panel(project, "fig-1", "a", mode="move", to="fig-2")
    assert res["id"] == "a" and res["script"] == "figures/fig-2/make.py" and res["producer"] == "make"
    assert res["detached_annotations"] == ["to-a"]
    assert set(res["created"]) == {"figures/fig-2/make.py", "figures/fig-2/panels/a/style.json"}
    one, two = _doc(project, "fig-1"), _doc(project, "fig-2")
    assert one["producers"][0] == {**one["producers"][0], "panels": ["b"], "unplaced": {"a": {"w": 88, "h": 60}}}
    assert two["producers"][0]["panels"] == ["a"] and two["producers"][0]["unplaced"] == {"b": {"w": 88, "h": 60}}
    assert two["producers"][0]["run"] == ["python", "figures/fig-2/make.py"]
    assert (project.panel_dir("fig-1", "a") / "style.json").is_file()  # kept where it was
    assert build(project).ok
    assert _svg(project, "fig-2", "a") == a_before and _svg(project, "fig-1", "b") == b_before
    assert _states(project, "fig-1") == {"b": "fresh"} and _states(project, "fig-2") == {"a": "fresh"}
    d = project.figure_dir("fig-2")
    before = _files(d)
    env = {k: v for k, v in os.environ.items() if k != "MPLBACKEND"}
    subprocess.run([sys.executable, "figures/fig-2/make.py"], cwd=project.root, check=True, env=env)
    assert _files(d) == before


def test_a_copy_into_a_figure_that_has_the_id_and_the_script_name_is_drawn_under_an_alias(project):
    build(project)
    a_before = _svg(project, "fig-1", "a")
    _new_figure(project, panels=("a",))
    res = T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2", place={"y": 140})
    assert (res["id"], res["producer"], res["script"]) == ("a-2", "make-2", "figures/fig-2/make-2.py")
    two = _doc(project, "fig-2")
    entry = S.panel_entry(two, "a-2")
    assert entry["draws"] == "a" and entry["place"] == {"x": 0.0, "y": 140, "w": 88, "h": 60}
    assert two["schema"] == 5
    assert _doc(project, "fig-1")["producers"][0]["panels"] == ["a", "b"]  # a copy leaves the source alone
    assert build(project).ok
    # The same drawing; only the panel id its SVG is stamped with differs.
    assert _svg(project, "fig-2", "a-2") == a_before.replace(b'data-idofig-panel="a"', b'data-idofig-panel="a-2"')
    assert _states(project, "fig-2") == {"a": "fresh", "a-2": "fresh"}


def test_a_duplicate_is_a_second_independent_panel_with_its_own_script_and_style(project):
    S.update_style(project.panel_dir("fig-1", "b") / "style.json", "main.title", {"color": "#00aa00"})
    res = T.transfer_panel(project, "fig-1", "b", mode="copy")
    assert (res["id"], res["script"]) == ("b-2", "figures/fig-1/make-2.py")
    doc = _doc(project)
    dup = S.panel_entry(doc, "b-2")
    assert dup["draws"] == "b" and (dup["place"]["x"], dup["place"]["y"]) == (97.0, 5.0)
    assert dup["letter"] == "c"  # b is taken in its own figure
    assert doc["producers"][1]["unplaced"] == {"a": {"w": 88, "h": 60}}
    S.update_style(project.panel_dir("fig-1", "b-2") / "style.json", "main.title", {"color": "#0000aa"})
    assert build(project).ok
    titles = {p: json.loads(read(project.panel_dir("fig-1", p) / "manifest.json"))["parts"]["main.title"]["props"]["color"]
              for p in ("b", "b-2")}
    assert titles == {"b": "#00aa00", "b-2": "#0000aa"}


def test_an_image_panel_travels_with_its_file_and_duplicates_with_none(project):
    write(project.figure_dir("fig-1") / "scheme.svg",
          '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="10"><rect width="20" height="10"/></svg>')
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.add", "id": "img", "image": "figures/fig-1/scheme.svg",
                                                    "place": {"x": 0, "y": 70, "w": 20, "h": 10}}])
    dup = T.transfer_panel(project, "fig-1", "img", mode="copy")
    assert dup["created"] == [] and S.panel_entry(_doc(project), "img-2")["image"] == "figures/fig-1/scheme.svg"
    _new_figure(project)
    res = T.transfer_panel(project, "fig-1", "img", mode="move", to="fig-2")
    assert res["created"] == ["figures/fig-2/scheme.svg"]
    assert S.panel_entry(_doc(project, "fig-2"), "img")["image"] == "figures/fig-2/scheme.svg"
    assert (project.figure_dir("fig-1") / "scheme.svg").is_file()  # nothing is deleted


@pytest.mark.parametrize("change, message", [
    (lambda p: write(p.figure_dir("fig-1") / "make.py", PRODUCER.format(panels=("a", "b")).replace(
        "idf.panels(", 'idf.panels(figure="fig-1", *')), "names its figure"),
    (lambda p: S.update_figure(p.figure_json("fig-1"), [{"op": "producer.set", "id": "make",
                                                         "inputs": ["data/values.json", "figures/fig-1/*.csv"]}]),
     "beside it in figures/fig-1/"),
    (lambda p: S.update_figure(p.figure_json("fig-1"), [{"op": "producer.set", "id": "make",
                                                         "run": ["python", "code/make.py"]}]),
     "only a producer whose run names one script inside figures/fig-1/"),
])
def test_a_script_that_would_misbehave_as_a_copy_is_refused_and_nothing_is_written(project, change, message):
    write(project.root / "code" / "make.py", "")
    change(project)
    _new_figure(project)
    before = {f: read(project.figure_json(f)) for f in ("fig-1", "fig-2")}
    with pytest.raises(IdofigError, match=message):
        T.transfer_panel(project, "fig-1", "a", mode="move", to="fig-2")
    assert {f: read(project.figure_json(f)) for f in ("fig-1", "fig-2")} == before
    assert sorted(_files(project.figure_dir("fig-2"))) == ["figure.json"]
    if "only a producer" not in message:  # a duplicate stays beside what it reads, in the figure it names
        assert T.transfer_panel(project, "fig-1", "a", mode="copy")["id"] == "a-2"


def test_transfer_refuses_what_it_cannot_do(project):
    _new_figure(project, panels=("a",))
    for kw, message in [({"mode": "move"}, "moves within its figure with the place operation"),
                        ({"mode": "cut", "to": "fig-2"}, "mode must be move or copy"),
                        ({"mode": "copy", "to": "fig-9"}, "there is no figure 'fig-9'"),
                        ({"mode": "copy", "to": "fig-2", "new_id": "a"}, "already has a panel 'a'")]:
        with pytest.raises(IdofigError, match=message):
            T.transfer_panel(project, "fig-1", "a", **kw)
    with pytest.raises(IdofigError, match="has no panel 'zz'"):
        T.transfer_panel(project, "fig-1", "zz", mode="copy")


def test_a_write_that_fails_halfway_leaves_both_figures_as_they_were(project, monkeypatch):
    _new_figure(project)
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.title", {"color": "#cc0000"})
    before = {f: _files(project.figure_dir(f)) for f in ("fig-1", "fig-2")}
    real = T.write_atomic

    def flaky(path, data):
        if path == project.figure_json("fig-1"):  # the last write: the source figure
            raise OSError("disk full")
        real(path, data)

    monkeypatch.setattr(T, "write_atomic", flaky)
    with pytest.raises(OSError, match="disk full"):
        T.transfer_panel(project, "fig-1", "a", mode="move", to="fig-2")
    assert {f: _files(project.figure_dir(f)) for f in ("fig-1", "fig-2")} == before
    assert not project.panel_dir("fig-2", "a").exists()


def test_the_undo_puts_both_figures_back_in_one_step_and_refuses_after_another_write(project):
    _new_figure(project)
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.title", {"color": "#cc0000"})
    before = {f: _files(project.figure_dir(f)) for f in ("fig-1", "fig-2")}
    res = T.transfer_panel(project, "fig-1", "a", mode="move", to="fig-2")
    assert [u["path"] for u in res["undo"]] == ["figures/fig-1/figure.json", "figures/fig-2/figure.json",
                                               "figures/fig-2/panels/a/style.json", "figures/fig-2/make.py"]
    stale = [dict(u) for u in res["undo"]]
    S.update_figure(project.figure_json("fig-2"), [{"op": "place", "panel": "a", "x": 3}])
    with pytest.raises(T.UndoConflict, match="figures/fig-2/figure.json changed since this edit") as err:
        T.restore_files(project, stale)
    assert err.value.changed == ["figures/fig-2/figure.json"]
    assert (project.figure_dir("fig-2") / "make.py").is_file()  # refused whole: nothing undone
    # 0.18–0.19 took the old undo re-sent with each file's current sha and rolled the later edit back
    # silently: the engine compares the sha it recorded, so a changed sha makes it no undo it issued.
    fresh = [dict(u, expect_sha=sha256_file(project.root / u["path"])) for u in stale]
    with pytest.raises(IdofigError, match="not an undo this project's idofig issued"):
        T.restore_files(project, fresh)
    # Losing the later edit is the caller's explicit choice, and the answer names what it replaced.
    assert T.restore_files(project, stale, overwrite=True) == (["fig-1", "fig-2"], ["figures/fig-2/figure.json"], [])
    assert {f: _files(project.figure_dir(f)) for f in ("fig-1", "fig-2")} == before
    assert not project.panel_dir("fig-2", "a").exists()  # no empty panels/a/ is left behind
    with pytest.raises(IdofigError, match="was used already"):  # one undo, once
        T.restore_files(project, stale, overwrite=True)


def test_an_unchanged_undo_restores_and_records_neither_pile_up_nor_outlive_a_week(project):
    _new_figure(project)
    res = T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    assert T.restore_files(project, res["undo"]) == (["fig-2"], [], [])
    d = project.state_dir / "undo"
    assert list(d.glob("*.json")) == []  # used up
    undos = [T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2", new_id=f"c{i}")["undo"]
             for i in range(T.UNDO_KEPT + 2)]
    assert len(list(d.glob("*.json"))) == T.UNDO_KEPT
    with pytest.raises(T.UndoUnavailable, match="expired") as err:
        T.restore_files(project, undos[0], overwrite=True)
    assert err.value.reason == "expired"
    week = T.UNDO_MAX_AGE_S + 60
    for rec in d.glob("*.json"):
        os.utime(rec, (rec.stat().st_atime - week, rec.stat().st_mtime - week))
    with pytest.raises(T.UndoUnavailable, match="a week"):
        T.restore_files(project, undos[-1])
    assert list(d.glob("*.json")) == []  # an expired record is deleted when the store is next read


def test_serve_and_the_cli_reach_the_same_transfer_and_restore(project):
    _new_figure(project)
    srv = Server(project, out=io.StringIO())
    srv.dispatch({"jsonrpc": "2.0", "id": 1, "method": "transfer_panel",
                  "params": {"figure": "fig-1", "panel": "a", "mode": "copy", "to": "fig-2"}})
    reply = json.loads(srv.out.getvalue().splitlines()[-1])["result"]
    assert reply["id"] == "a" and set(reply["compose"]) == {"fig-1", "fig-2"}
    srv.out = io.StringIO()
    srv.dispatch({"jsonrpc": "2.0", "id": 2, "method": "restore", "params": {"files": reply["undo"]}})
    restored = json.loads(srv.out.getvalue().splitlines()[-1])["result"]
    assert restored["restored"][0] == "figures/fig-2/figure.json" and restored["overwritten"] == []
    assert _doc(project, "fig-2")["panels"] == []
    assert cli(["transfer", "fig-1", "b", "--copy", "--to", "fig-2", "--id", "bee"]) == 0
    assert S.panel_entry(_doc(project, "fig-2"), "bee")["draws"] == "b"


# ----------------------------------------------------------------------------- 0.18.0: review of E1
# Inputs come from a GUI and from agents: each attack below is a request a client can send. Each
# test failed before its fix (restore deleted figure.json; `..` wrote into the source figure; …).


def _undo_of_a_transfer(project):
    _new_figure(project)
    return T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")["undo"]


def test_restore_takes_only_an_undo_the_engine_issued(project):
    _undo_of_a_transfer(project)
    fig = project.figure_json("fig-1")
    sha = sha256_file(fig)
    attacks = [
        [{"path": "figures/fig-1/figure.json", "text": None, "expect_sha": sha}],  # unlink a figure
        [{"path": "figures/fig-1/panels/zz/style.json", "text": '{"schema": 1, "parts": {}}', "expect_sha": None}],
        [{"path": "figures/fig-1/make.py", "text": None, "expect_sha": sha256_file(project.figure_dir("fig-1") / "make.py")}],
    ]
    for files in attacks:
        with pytest.raises(IdofigError, match="not an undo this project's idofig issued"):
            T.restore_files(project, files)
    assert fig.is_file() and (project.figure_dir("fig-1") / "make.py").is_file()
    assert not project.panel_dir("fig-1", "zz").exists()
    # A record on disk is still checked: an undo never deletes a figure.json, whoever wrote the record.
    forged = T._issue(project, attacks[0])[1]
    with pytest.raises(IdofigError, match="never deletes a figure.json"):
        T.restore_files(project, forged)
    assert fig.is_file()


def test_with_figures_at_the_project_root_nothing_outside_a_figure_is_in_reach(tmp_path, monkeypatch):
    from conftest import make_project
    from idofig.project import find_project

    root = make_project(tmp_path / "p")
    (root / "idofig.toml").write_text('journal = "nature"\nfigures = "."\n', encoding="utf-8")
    (root / "figures").rename(root / "tmp")
    (root / "tmp" / "fig-1").rename(root / "fig-1")
    doc = json.loads(read(root / "fig-1" / "figure.json"))
    doc["producers"][0]["run"] = ["python", "fig-1/make.py"]
    write(root / "fig-1" / "figure.json", json.dumps(doc))
    monkeypatch.chdir(root)
    project = find_project(root)
    assert project.figures_dir == root.resolve()
    srv = Server(project, out=io.StringIO())
    for params in ({"files": [{"path": "idofig.toml", "text": None, "expect_sha": sha256_file(root / "idofig.toml")}]},
                   {"path": "idofig.toml", "text": None, "expect_sha": sha256_file(root / "idofig.toml")},
                   {"path": "data/figure.json", "text": "{}", "expect_sha": None},
                   {"path": "fig-1/figure.json", "text": None, "expect_sha": sha256_file(root / "fig-1" / "figure.json")}):
        srv.out = io.StringIO()
        srv.dispatch({"jsonrpc": "2.0", "id": 1, "method": "restore", "params": params})
        assert "error" in json.loads(srv.out.getvalue().splitlines()[-1]), params
    assert (root / "idofig.toml").is_file() and (root / "fig-1" / "figure.json").is_file()
    assert not (root / "data" / "figure.json").exists()


def test_a_run_path_with_dotdot_or_absolute_copies_into_the_destination_and_a_symlink_out_is_refused(project, tmp_path):
    build(project)
    _new_figure(project)
    S.update_figure(project.figure_json("fig-1"), [{"op": "producer.set", "id": "make",
                                                    "run": ["python", "figures/fig-1/../fig-1/make.py"]}])
    res = T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    assert res["script"] == "figures/fig-2/make.py"  # was figures/fig-1/make-2.py: written into the source
    assert not (project.figure_dir("fig-1") / "make-2.py").exists()
    S.update_figure(project.figure_json("fig-1"), [{"op": "producer.set", "id": "make",
                                                    "run": ["python", str(project.root / "figures/fig-1/make.py")]}])
    res = T.transfer_panel(project, "fig-1", "b", mode="copy", to="fig-2")  # was a bare ValueError
    assert res["script"].startswith("figures/fig-2/")
    # A script in a sub-folder, into a figure whose sub-folder of that name links outside the project.
    outside = tmp_path / "outside"
    outside.mkdir()
    write(project.figure_dir("fig-1") / "src" / "make.py", PRODUCER.format(panels=("a", "b")))
    S.update_figure(project.figure_json("fig-1"), [{"op": "producer.set", "id": "make",
                                                    "run": ["python", "figures/fig-1/src/make.py"]}])
    _new_figure(project, "fig-3")
    (project.figure_dir("fig-3") / "src").symlink_to(outside)
    with pytest.raises(IdofigError, match="writes nothing outside the figure"):
        T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-3")
    assert list(outside.iterdir()) == []


def test_an_image_path_that_climbs_out_of_its_figure_is_shared_never_copied_from_outside(project, tmp_path):
    (project.root / "results").mkdir()
    write(project.root / "results" / "s.svg", '<svg xmlns="http://www.w3.org/2000/svg" width="2" height="1"/>')
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.add", "id": "img", "image": "figures/fig-1/../../results/s.svg",
                                                    "place": {"x": 0, "y": 70, "w": 20, "h": 10}}])
    _new_figure(project)
    res = T.transfer_panel(project, "fig-1", "img", mode="copy", to="fig-2")
    assert res["created"] == []  # lexically "inside figures/fig-1/", really in results/: shared, as it was
    assert S.panel_entry(_doc(project, "fig-2"), "img")["image"] == "figures/fig-1/../../results/s.svg"


def test_staleness_sees_draws_and_unplaced(project):
    write(project.figure_dir("fig-1") / "make.py", PRODUCER.format(panels=("a", "b", "c")))
    S.update_figure(project.figure_json("fig-1"), [{"op": "producer.set", "id": "make", "unplaced": {"c": {"w": 88, "h": 60}}}])
    assert build(project).ok
    assert _states(project, "fig-1") == {"a": "fresh", "b": "fresh"}
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.remove", "id": "a"}])
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.add", "id": "a", "producer": "make", "draws": "c",
                                                    "place": {"x": 0, "y": 0, "w": 88, "h": 60}}])
    st = {p.id: p for p in figure_status(project, "fig-1").panels}
    assert st["a"].state == "stale"  # was fresh, showing the old drawing of "a"
    assert "now draws its script's 'c'" in st["a"].reasons
    assert "the producer's unplaced panels changed" in st["a"].reasons
    assert build(project).ok
    man = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))
    assert man["parts"]["main.title"]["props"]["text"] == "panel c"
    S.update_figure(project.figure_json("fig-1"), [{"op": "producer.set", "id": "make", "unplaced": {"a": {"w": 50, "h": 60}}}])
    assert _states(project, "fig-1") == {"a": "stale", "b": "stale"}


def test_a_width_change_scales_unplaced_sizes_with_the_placed_panels(project):
    from idofig import journals as J

    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.remove", "id": "b"}])
    journal = J.load("nature")
    r = J.width_mm(journal, {"preset": "single"}) / J.width_mm(journal, {"preset": "double"})
    S.update_figure(project.figure_json("fig-1"), [{"op": "width", "preset": "single"}],
                    width_of=lambda d: J.width_mm(journal, d["width"]))
    doc = _doc(project)
    assert doc["panels"][0]["place"]["w"] == round(88 * r, 3)
    assert doc["producers"][0]["unplaced"] == {"b": {"w": round(88 * r, 3), "h": 60}}  # was 88: stale


def test_a_direct_run_two_producers_share_says_which_to_name(project):
    S.update_figure(project.figure_json("fig-1"), [
        {"op": "panel.remove", "id": "b"},
        {"op": "panel.add", "id": "b2", "draws": "b", "place": {"x": 92, "y": 0, "w": 88, "h": 60}},
        {"op": "producer.set", "id": "other", "run": ["python", "figures/fig-1/make.py"], "panels": ["b2"],
         "unplaced": {"a": {"w": 88, "h": 60}}}])
    env = {k: v for k, v in os.environ.items() if k not in {"MPLBACKEND", "IDOFIG_PRODUCER"}}
    run = subprocess.run([sys.executable, "figures/fig-1/make.py"], cwd=project.root, env=env, capture_output=True, text=True)
    assert run.returncode != 0
    assert "producers make, other of fig-1 all run figures/fig-1/make.py" in run.stderr
    assert "IDOFIG_PRODUCER=<id>" in run.stderr
    assert build(project).ok  # build names each producer


GOOD_ROOT = "from pathlib import Path\nROOT = Path(__file__).resolve().parents[2]\n"


@pytest.mark.parametrize("prefix, message", [
    ('from pathlib import Path\nX = (Path(__file__).parent / "data.csv")\n', "line 2: reads a path in figures/fig-1/"),
    ('import os\nHERE = os.path.dirname(__file__)\nX = os.path.join(HERE, "data.csv")\n',
     "line 3: reads a path in figures/fig-1/"),
    ("import sys\nHERE = sys.argv[0]\n", r"reads sys\.argv\[0\]"),
    ('FID = "x"\nimport idofig\nidofig.save(None, figure=FID) if False else None\n', "names its figure"),
    ('KW = {}\nimport idofig\nidofig.panels(**KW) if False else None\n', "names its figure"),
    ('WHERE = "figures/fig-1/data.csv"\n', "reads a path in figures/fig-1/"),
    ("import helpers\n", "module helpers"),
    ("from . import helpers\n", r"reads module \. beside it"),
])
def test_a_script_reading_beside_itself_is_refused_without_a_build(project, prefix, message):
    write(project.figure_dir("fig-1") / "helpers.py", "X = 1\n")
    write(project.figure_dir("fig-1") / "make.py", prefix + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    assert not (project.figure_dir("fig-1") / "figure.lock.json").exists()  # never built: no lock to read
    with pytest.raises(IdofigError, match=message):
        T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    assert sorted(_files(project.figure_dir("fig-2"))) == ["figure.json"]


def test_a_script_that_reaches_the_project_root_from_its_file_travels(project):
    write(project.figure_dir("fig-1") / "make.py", GOOD_ROOT + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    assert T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")["script"] == "figures/fig-2/make.py"


def test_what_a_removed_panel_left_blocks_its_id(project):
    _new_figure(project, panels=("a",))
    assert build(project).ok
    S.update_figure(project.figure_json("fig-2"), [{"op": "panel.remove", "id": "a"}])
    assert (project.panel_dir("fig-2", "a") / "panel.svg").is_file()  # kept, and its lock entry
    res = T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    assert res["id"] == "a-2"  # was "a": it could read fresh with the old drawing
    with pytest.raises(IdofigError, match="keeps files of a removed one"):
        T.transfer_panel(project, "fig-1", "b", mode="copy", to="fig-2", new_id="a")


def test_a_compose_that_fails_after_the_files_are_written_still_answers_with_the_undo(project, monkeypatch):
    import idofig.serve as serve_mod

    _new_figure(project)
    real = serve_mod.compose

    def failing(proj, fid, write=True):
        if fid == "fig-2":
            raise IdofigError("cannot compose fig-2")
        return real(proj, fid, write=write)

    monkeypatch.setattr(serve_mod, "compose", failing)
    srv = Server(project, out=io.StringIO())
    srv.dispatch({"jsonrpc": "2.0", "id": 1, "method": "transfer_panel",
                  "params": {"figure": "fig-1", "panel": "a", "mode": "copy", "to": "fig-2"}})
    reply = json.loads(srv.out.getvalue().splitlines()[-1])["result"]
    assert reply["compose"]["fig-2"] == {"error": "cannot compose fig-2"} and reply["undo"]
    assert "svg" in reply["compose"]["fig-1"] or reply["compose"]["fig-1"]


def test_a_second_panel_of_one_script_joins_the_copy_already_there(project):
    build(project)
    a_svg, b_svg = _svg(project, "fig-1", "a"), _svg(project, "fig-1", "b")
    _new_figure(project)
    first = T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    second = T.transfer_panel(project, "fig-1", "b", mode="copy", to="fig-2", place={"x": 92})
    assert second["created"] == [] and (second["producer"], second["script"]) == (first["producer"], first["script"])
    two = _doc(project, "fig-2")
    assert len(two["producers"]) == 1 and two["producers"][0]["panels"] == ["a", "b"]
    assert "unplaced" not in two["producers"][0]
    rep = build(project)
    assert rep.ok and [r.panels for r in rep.runs] == [["a", "b"]]  # one run draws both
    assert (_svg(project, "fig-2", "a"), _svg(project, "fig-2", "b")) == (a_svg, b_svg)
    # A changed copy is no twin: the next carries its own script.
    S.update_figure(project.figure_json("fig-2"), [{"op": "panel.remove", "id": "b"}])
    with open(project.figure_dir("fig-2") / "make.py", "a", encoding="utf-8") as fh:
        fh.write("# edited\n")
    third = T.transfer_panel(project, "fig-1", "b", mode="copy", to="fig-2", new_id="b3")
    assert third["script"] == "figures/fig-2/make-2.py"


# ----------------------------------------------------------------------------- 0.20.0: review of E3
# Each test below failed on 0.19.0 (2f067a9); the comment says how.


def _rpc(srv, method, params):
    srv.out = io.StringIO()
    srv.dispatch({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    return json.loads(srv.out.getvalue().splitlines()[-1])


def test_a_stale_transfer_undo_through_the_server_names_the_changed_files_and_overwrite_is_reported(project):
    _new_figure(project)
    srv = Server(project, out=io.StringIO())
    undo = _rpc(srv, "transfer_panel", {"figure": "fig-1", "panel": "a", "mode": "copy", "to": "fig-2"})["result"]["undo"]
    S.update_figure(project.figure_json("fig-2"), [{"op": "place", "panel": "a", "y": 9}])
    err = _rpc(srv, "restore", {"files": undo})["error"]
    assert err["data"]["changed"] == ["figures/fig-2/figure.json"] and "overwrite: true" in err["message"]
    assert S.panel_entry(_doc(project, "fig-2"), "a")["place"]["y"] == 9  # nothing restored
    done = _rpc(srv, "restore", {"files": undo, "overwrite": True})["result"]
    assert done["overwritten"] == ["figures/fig-2/figure.json"] and _doc(project, "fig-2")["panels"] == []


def test_single_file_restore_reaches_only_real_figures_and_panels(project):
    srv = Server(project, out=io.StringIO())
    style = '{"schema": 1, "parts": {"main.title": {"color": "#cc0000"}}}'
    for path in ["figures/Zz/panels/!!/style.json", "figures/fig-9/panels/a/style.json",
                 "figures/fig-1/panels/zz/style.json", "figures/fig-9/figure.json"]:
        err = _rpc(srv, "restore", {"path": path, "text": style, "expect_sha": None})
        assert "error" in err, path  # 0.19 made each, parent directories and all
    assert sorted(p.name for p in project.figures_dir.iterdir()) == ["fig-1"]
    assert not project.panel_dir("fig-1", "zz").exists()
    # Undoing a panel's first style edit deletes its style.json: kept, for a panel the figure has.
    path = project.panel_dir("fig-1", "a") / "style.json"
    res = srv.m_update_style(1, "fig-1", "a", "main.title", {"color": "#cc0000"})
    assert _rpc(srv, "restore", {"path": res["path"], "text": None, "expect_sha": res["after_sha"]})["result"]
    assert not path.exists()
    # A removed panel's kept style.json: put back what it held, never deleted.
    srv.m_update_style(1, "fig-1", "b", "main.title", {"color": "#cc0000"})
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.remove", "id": "b"}])
    kept = project.panel_dir("fig-1", "b") / "style.json"
    sha = sha256_file(kept)
    assert "no panel 'b'" in _rpc(srv, "restore", {"path": "figures/fig-1/panels/b/style.json", "text": None,
                                                   "expect_sha": sha})["error"]["message"]
    assert kept.is_file()
    assert _rpc(srv, "restore", {"path": "figures/fig-1/panels/b/style.json", "text": style, "expect_sha": sha})["result"]


def test_a_figure_linked_outside_the_project_is_refused_before_anything_is_written(project, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (project.figures_dir / "fig-2").symlink_to(outside)
    _new_figure(project)  # written through the link
    before = _files(outside)
    with pytest.raises(IdofigError, match="outside this project's figures"):
        T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")  # 0.19 wrote, and its undo was refused
    assert _files(outside) == before


def _direct_run(project, fid="fig-1"):
    env = {k: v for k, v in os.environ.items() if k not in {"MPLBACKEND", "IDOFIG_PRODUCER"}}
    return subprocess.run([sys.executable, f"figures/{fid}/make.py"], cwd=project.root, env=env,
                          capture_output=True, text=True)


def test_a_kept_empty_producer_is_reused_by_add_panel_and_ignored_by_a_direct_run(project):
    from idofig.scaffold import add_panel

    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.remove", "id": "b"},
                                                   {"op": "panel.remove", "id": "a"}])
    add_panel(project, "fig-1", "a", script="figures/fig-1/make.py")
    pr = _doc(project)["producers"]
    # 0.19 joined it by producer.set: `a` was both placed and unplaced, drawn and discarded
    assert pr == [{**pr[0], "panels": ["a"], "unplaced": {"b": {"w": 88, "h": 60}}}] and len(pr) == 1
    # A second producer of the same script (an agent's producer.set) beside the kept empty one.
    S.update_figure(project.figure_json("fig-1"), [
        {"op": "panel.remove", "id": "a"},
        {"op": "panel.add", "id": "b", "place": {"x": 92, "y": 0, "w": 88, "h": 60}},
        {"op": "producer.set", "id": "again", "run": ["python", "figures/fig-1/make.py"], "panels": ["b"],
         "unplaced": {"a": {"w": 88, "h": 60}}}])
    assert build(project).ok
    built = _files(project.figure_dir("fig-1"))
    run = _direct_run(project)
    assert run.returncode == 0, run.stderr  # 0.19: "producers make, again … all run figures/fig-1/make.py"
    assert _files(project.figure_dir("fig-1")) == built


def test_add_panel_names_its_producer_or_joins_the_one_named(project, capsys):
    """0.30.0 `--producer`: a template's producer takes the name given (and its script that name), a second
    panel naming it joins it; a template or another script for a producer that exists is refused."""
    assert cli(["add-panel", "fig-1", "c", "--template", "line", "--producer", "trials"]) == 0
    pr = {p["id"]: p for p in _doc(project)["producers"]}
    assert pr["trials"]["panels"] == ["c"] and pr["trials"]["run"] == ["python", "figures/fig-1/trials.py"]
    assert (project.root / "figures/fig-1/trials.py").is_file() and not (project.root / "figures/fig-1/c.py").exists()
    assert cli(["add-panel", "fig-1", "d", "--producer", "trials"]) == 0
    pr = {p["id"]: p for p in _doc(project)["producers"]}
    assert pr["trials"]["panels"] == ["c", "d"] and "d" not in pr
    capsys.readouterr()
    assert cli(["add-panel", "fig-1", "e", "--template", "bar", "--producer", "trials"]) == 2
    assert "joins it" in capsys.readouterr().err
    assert cli(["add-panel", "fig-1", "f", "--script", "figures/fig-1/make.py", "--producer", "own"]) == 2
    assert "give --producer make or none" in capsys.readouterr().err


def test_joining_a_copy_says_what_size_it_replaced_and_a_copy_drawing_its_siblings_otherwise_is_no_twin(project):
    _new_figure(project)
    first = T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    assert first["joined"] is None
    S.update_figure(project.figure_json("fig-1"), [{"op": "place", "panel": "b", "w": 70}])
    second = T.transfer_panel(project, "fig-1", "b", mode="copy", to="fig-2", place={"x": 92})
    # 0.19 dropped the copy's record of b (88 × 60) without a word: b is drawn at its place now
    assert second["joined"] == {"producer": "make", "unplaced_was": {"w": 88, "h": 60}}
    assert S.panel_entry(_doc(project, "fig-2"), "b")["place"]["w"] == 70
    # A's a is resized: B's copy draws a at 88, so b drawn there is not what A's script draws for it.
    S.update_figure(project.figure_json("fig-2"), [{"op": "panel.remove", "id": "b"}])
    S.update_figure(project.figure_json("fig-1"), [{"op": "place", "panel": "a", "w": 60}])
    third = T.transfer_panel(project, "fig-1", "b", mode="copy", to="fig-2", new_id="b3")
    assert third["joined"] is None and third["script"] == "figures/fig-2/make-2.py"


TRAVELS = '''"""Reads nothing beside __file__ or sys.argv[0]; figure = fig-1 in a docstring."""
# figure = "fig-1", Path(__file__).parent / "x.csv"
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))
figure = 3  # a variable that is merely called figure
LABELS = ["fig-1", "a"]  # category labels equal to ids
'''


def test_comments_docstrings_and_plain_strings_never_refuse_a_copy(project):
    write(project.figure_dir("fig-1") / "make.py", TRAVELS + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    assert T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")["script"] == "figures/fig-2/make.py"


@pytest.mark.parametrize("line, message", [
    ('FID = "fig-1"\nX = f"figures/{FID}/x.csv"', "line 2: builds a path into figures/"),
    # 0.24.0: a named field filled by keyword, the ordinary style (0.23 read .format only without keywords)
    ('X = "figures/{fid}/x.csv".format(fid="fig-1")', "line 1: builds a path into figures/"),
    ('X = "figures/fig-1/" + "x.csv"', "line 1: reads a path in figures/fig-1/"),
    ('from pathlib import Path\nFID = "fig-1"\nX = Path("figures") / FID / "x.csv"', "line 3: builds a path into"),
    ('import importlib\nH = importlib.import_module("helpers")', "line 2: imports helpers by name beside it"),
    ('import runpy\nif False: runpy.run_path("x.py")', r"line 2: runs code from a file \(runpy.run_path\)"),
    ('import sys, os\nsys.path.insert(0, os.getcwd())', "line 2: adds to sys.path"),
    ('import idofig as idf\nKW = {}\nif False: idf.panels(sorted(["a"]), **KW)', "line 3: names its figure"),
    ('import os\nos.environ["IDOFIG_FIGURE"] = "fig-1"', "line 2: sets or reads IDOFIG_FIGURE"),
])
def test_paths_into_the_figure_dynamic_imports_and_splats_are_refused_by_line(project, line, message):
    write(project.figure_dir("fig-1") / "helpers.py", "X = 1\n")
    write(project.figure_dir("fig-1") / "make.py", line + "\n" + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    with pytest.raises(IdofigError, match=message):
        T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    assert sorted(_files(project.figure_dir("fig-2"))) == ["figure.json"]


# ----------------------------------------------------------------------------- 0.22.0: review of 45196ae
# Each test below failed on 0.21.0 (13c1a9e); the comment says how.

CHAINS = '''import sys
from pathlib import Path
ROOT: Path = Path(__file__).resolve().parents[2]
CODE = ROOT / "code"
HERE, N = Path(__file__).resolve().parents[2], 1
sys.path.insert(0, str(CODE))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "code" / "study"))
sys.path.append(str(HERE.parent / "lib"))
'''


def test_a_name_built_from_a_path_climbing_out_of_the_figure_travels(project):
    # 0.21 followed only a name assigned straight from Path(__file__): `CODE = ROOT / "code"`, an
    # annotated or tuple assignment, and the chain used inline all refused "adds to sys.path".
    write(project.figure_dir("fig-1") / "make.py", CHAINS + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    assert T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")["script"] == "figures/fig-2/make.py"


@pytest.mark.parametrize("line, message", [
    # a chain that climbs out, then back into the figure, is the figure
    ('from pathlib import Path\nUP = Path(__file__).resolve().parents[1]\nX = UP / "fig-1" / "x.csv"',
     "line 3: reads a path in figures/fig-1/"),
    # a name idofig cannot resolve is still refused, with its line
    ('import sys\nfrom pathlib import Path\nROOT = Path(__file__).resolve().parents[2]\nfor ROOT in [ROOT]: pass\n'
     'sys.path.insert(0, str(ROOT / "code"))', "line 5: adds to sys.path"),
    ('import sys\nfrom pathlib import Path\nA = Path(__file__).resolve().parents[2]\nA = Path(".")\n'
     'sys.path.insert(0, str(A))', "line 5: adds to sys.path"),
])
def test_a_name_chain_idofig_cannot_resolve_or_that_reaches_the_figure_is_refused(project, line, message):
    write(project.figure_dir("fig-1") / "make.py", line + "\n" + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    with pytest.raises(IdofigError, match=message):
        T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")


@pytest.mark.parametrize("line, message", [
    # 0.21 matched only idofig.<call>(...) and from-imports by name: an alias drew the copy into fig-1
    ('import idofig as idf\nfn = idf.panels\nif False: fn(figure="fig-1")', "line 3: names its figure"),
    ('import idofig as idf\nm = idf\nKW = {}\nif False: m.save(**KW)', "line 4: names its figure"),
    ('import idofig as idf\nKW = {}\nif False: getattr(idf, "panels")(**KW)', "line 3: reaches idofig by getattr"),
    ('from idofig import panels as p\nKW = {}\nif False: p(**KW)', "line 3: names its figure"),
    # 0.23.0: only where idofig's function is handed around as a value (see the test after)
    ('import idofig as idf\nKW = {}\ndef run(fn): fn(**KW)\nif False: run(idf.panels)',
     "line 3: passes figure= or \\*\\*kwargs to a call idofig cannot follow"),
])
def test_idofig_reached_under_an_alias_or_by_a_call_idofig_cannot_follow_is_refused(project, line, message):
    write(project.figure_dir("fig-1") / "make.py", line + "\n" + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    with pytest.raises(IdofigError, match=message):
        T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")


def test_ordinary_calls_with_keyword_splats_travel(project):
    ok = ('import matplotlib.pyplot as plt\nfrom json import dumps\nKW = {}\ndef style(**kw): return kw\n'
          'if False:\n    plt.figure(**KW)\n    dumps({}, **KW)\n    style(**KW)\n    dict(**KW)\n'
          '    plt.gca().plot([0], [0], **KW)\n')
    write(project.figure_dir("fig-1") / "make.py", ok + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    assert T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")["script"] == "figures/fig-2/make.py"


def test_a_long_chain_of_terms_travels_and_is_read_once(project):
    # 0.21 recursed past Python's limit on a 1000-term sum and answered a traceback; 0.22 refused the whole
    # script as "nested more than 100 deep" and re-read every link's chain (quadratic). A chain is long,
    # not deep: read in a loop, once.
    write(project.figure_dir("fig-1") / "make.py", "X = " + " + ".join(['"a"'] * 1000) + "\nN = "
          + " + ".join(["1"] * 1000) + "\n" + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    reply = _rpc(Server(project, out=io.StringIO()), "transfer_panel",
                 {"figure": "fig-1", "panel": "a", "mode": "copy", "to": "fig-2"})
    assert reply["result"]["script"] == "figures/fig-2/make.py", reply


def test_a_script_saved_with_a_byte_order_mark_travels(project):
    # Python runs it; 0.21 read it as UTF-8 and refused it as "not Python idofig can read"
    path = project.figure_dir("fig-1") / "make.py"
    path.write_bytes(b"\xef\xbb\xbf" + PRODUCER.format(panels=("a", "b")).encode())
    _new_figure(project)
    assert T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")["script"] == "figures/fig-2/make.py"


def test_pruning_survives_a_record_another_server_unlinked(project, monkeypatch):
    # 0.21 stat-ed each record in the sort key and again in the loop: one unlinked between raised
    _undo_of_a_transfer(project)
    d = project.state_dir / "undo"
    real = type(d).stat
    gone = next(d.glob("*.json"))

    def racing(self, *a, **kw):
        if self == gone:
            gone.unlink(missing_ok=True)
            raise FileNotFoundError(self)
        return real(self, *a, **kw)

    monkeypatch.setattr(type(d), "stat", racing)
    T._prune(d)  # raised FileNotFoundError


def test_an_undo_that_cannot_be_taken_says_why_and_an_overwrite_is_journalled(project):
    # 0.21 answered one error for an undo used, expired or never issued
    srv = Server(project, out=io.StringIO())
    undo = _undo_of_a_transfer(project)
    forged = [dict(undo[0], text="{}")]
    assert _rpc(srv, "restore", {"files": forged})["error"]["data"]["reason"] == "unknown"
    S.update_figure(project.figure_json("fig-2"), [{"op": "place", "panel": "a", "y": 9}])
    assert _rpc(srv, "restore", {"files": undo, "overwrite": True})["result"]["overwritten"]
    err = _rpc(srv, "restore", {"files": undo})["error"]
    assert err["data"]["reason"] == "used" and "used already" in err["message"]
    lines = [json.loads(x) for x in read(project.state_dir / "journal.jsonl").splitlines()]
    assert [(x["event"], [f["path"] for f in x["files"]]) for x in lines] == [("undo.overwrite", ["figures/fig-2/figure.json"])]
    assert all(len(f["sha256"]) == 64 for f in lines[0]["files"])  # what the overwrite replaced (0.23.0)
    undos = [T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2", new_id=f"c{i}")["undo"]
             for i in range(T.UNDO_KEPT + 1)]
    err = _rpc(srv, "restore", {"files": undos[0]})["error"]
    assert err["data"]["reason"] == "expired" and "expired" in err["message"]


def test_a_style_undo_works_while_the_figure_json_is_broken(project):
    # 0.21 validated figure.json to learn whether the panel exists, and refused the undo
    srv = Server(project, out=io.StringIO())
    res = srv.m_update_style(1, "fig-1", "a", "main.title", {"color": "#cc0000"})
    fig = project.figure_json("fig-1")
    write(fig, read(fig).replace('"schema": 2', '"schema": 99'))
    with pytest.raises(SpecError):
        S.load_figure(fig)
    assert _rpc(srv, "restore", {"path": res["path"], "text": None, "expect_sha": res["after_sha"]})["result"]
    assert not (project.panel_dir("fig-1", "a") / "style.json").exists()


# ----------------------------------------------------------------------------- 0.23.0: review of d009495
# Each case below was refused, or passed, wrongly on 0.22.0 (7131bd2); the comment says how.

@pytest.mark.parametrize("line", [
    # its own path, named and climbed out of through a name: 0.22 refused "climbs 0, not out of figures/fig-1/"
    'from pathlib import Path\nHERE = Path(__file__).resolve()\nROOT = HERE.parents[2]\nX = ROOT / "data" / "values.json"',
    'from pathlib import Path\nHERE = Path(__file__).resolve().parent\nROOT = HERE.parents[1]\nX = ROOT / "data"',
    'from pathlib import Path\nNAME = Path(__file__).stem\nOUT = Path(__file__).name\nX = f"results/{NAME}.csv"',
    'print(__file__)\nSRC = open(__file__).read()',
    # os.path: 0.22 refused "uses __file__ in a way idofig cannot follow"
    'import os\nHERE = os.path.dirname(os.path.abspath(__file__))\nROOT = os.path.join(HERE, "..", "..")\n'
    'X = os.path.join(ROOT, "data", "values.json")',
    'import os, sys\nsys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "code"))',
    # calls that cannot be idofig's, with **kwargs: 0.22 refused each
    'OPTS = {}\nclass Im:\n    def save(self, *a, **k): pass\nim = Im()\nif False: im.save("x.png", **OPTS)',
    'KW = {}\nfor fn in (print, len):\n    if False: fn(**KW)',
    'KW = {}\ndef run(fn): fn(**KW)',
    'from json import *\nKW = {}\nif False: dumps({}, **KW)',
])
def test_idioms_that_read_nothing_beside_the_script_travel(project, line):
    write(project.figure_dir("fig-1") / "make.py", line + "\n" + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    assert T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")["script"] == "figures/fig-2/make.py"


@pytest.mark.parametrize("line, message", [
    # a path built by % or format(): 0.22 saw neither
    ('FID = "fig-1"\nX = "figures/%s/x.csv" % FID', "line 2: builds a path into figures/"),
    ('FID = "fig-1"\nX = "figures/{}/x.csv".format(FID)', "line 2: builds a path into figures/"),
    # idofig's function handed to partial with figure=: 0.22 passed it
    ('import functools\nimport idofig as idf\nP = functools.partial(idf.panels, figure="fig-1")', "line 3: names its figure"),
    ('from idofig import *\nKW = {}\nif False: panels(**KW)', "line 3: names its figure"),
    # a file beside it, reached from its own path however spelled, is still refused
    ('from pathlib import Path\nD = Path(__file__).parent\nX = D / "data.csv"', "line 3: reads a path in figures/fig-1/"),
    ('from pathlib import Path\nX = open(Path(__file__).with_suffix(".csv"))', "line 2: reads a path in figures/fig-1/"),
    ('from pathlib import Path\nHERE = Path(__file__).resolve()\nX = HERE.parent / "x.csv"', "line 3: reads a path in"),
    ('def cfg(p): return p\nX = cfg(__file__)', r"line 2: passes its own path \(__file__\) to cfg"),
])
def test_paths_beside_the_script_and_figure_names_spelled_otherwise_are_refused(project, line, message):
    write(project.figure_dir("fig-1") / "make.py", line + "\n" + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    with pytest.raises(IdofigError, match=message):
        T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    assert sorted(_files(project.figure_dir("fig-2"))) == ["figure.json"]


def test_a_refusal_is_one_bounded_line_whatever_the_script_and_the_request_hold(project):
    """0.22 joined a script's problems with newlines and quoted the `run` argument as written."""
    many = "\n".join(f'X{i} = "figures/fig-1/x{i}.csv"' for i in range(20))
    write(project.figure_dir("fig-1") / "make.py", many + "\n" + PRODUCER.format(panels=("a", "b")))
    _new_figure(project)
    with pytest.raises(IdofigError) as err:
        T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    assert "\n" not in str(err.value) and "(and 14 more)" in str(err.value) and len(str(err.value)) < 3000
    doc = _doc(project)
    doc["producers"][0]["run"] = ["python", "figures/fig-1/make.py", "x\ny" * 200]
    write(project.figure_json("fig-1"), json.dumps(doc))
    S.update_figure(project.figure_json("fig-1"), [{"op": "producer.set", "id": "make", "run": ["python", "nowhere\n.py"]}])
    with pytest.raises(IdofigError) as err:
        T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")
    assert "\n" not in str(err.value) and len(str(err.value)) < 600, str(err.value)


def test_an_undo_is_claimed_before_a_byte_is_written_and_restored_files_are_never_reported_otherwise(project, monkeypatch):
    """0.22 marked the record used after writing: a second server passed the same check and wrote too
    (the loser raising after writing), a crash between left the record live, and a journal failure after
    the write answered an error although the files were restored."""
    undo = _undo_of_a_transfer(project)
    real = T.commit
    raced = []

    def second_server_meanwhile(changes):
        with pytest.raises(T.UndoUnavailable) as err:
            T.restore_files(project, undo)
        raced.append(err.value.reason)
        return real(changes)
    monkeypatch.setattr(T, "commit", second_server_meanwhile)
    assert T.restore_files(project, undo)[0] == ["fig-2"]
    assert raced == ["used"]  # the record was the first server's before it wrote

    monkeypatch.setattr(T, "commit", real)
    undo = _undo_of_a_transfer(project)

    def dies(changes):
        raise OSError("disk gone")
    monkeypatch.setattr(T, "commit", dies)
    with pytest.raises(OSError):
        T.restore_files(project, undo)
    monkeypatch.setattr(T, "commit", real)  # nothing was written: the undo is still there to take
    write(project.figure_json("fig-2"), read(project.figure_json("fig-2")).replace('"annotations"', '"annotations" '))

    def no_journal(*a, **kw):
        raise OSError("read-only journal")
    monkeypatch.setattr(T, "journal", no_journal)
    srv = Server(project, out=io.StringIO())
    reply = _rpc(srv, "restore", {"files": undo, "overwrite": True})
    assert reply["result"]["overwritten"] == ["figures/fig-2/figure.json"], reply
    assert any("could not be journalled" in w for w in reply["result"]["warnings"])
    assert S.panel_entry(_doc(project, "fig-2"), "a") is None  # restored, as the answer says


# ----------------------------------------------------------------------------- 0.23.0: machine-readable answers
# A GUI matched restore's words and parsed .idofig/undo/ itself; a wording change broke it silently.


def test_every_refusal_of_restore_carries_a_code_from_the_documented_list(project, monkeypatch):
    srv = Server(project, out=io.StringIO())
    style = '{"schema": 1, "parts": {"main.title": {"color": "#cc0000"}}}'
    fig1 = "figures/fig-1/figure.json"
    sha1 = sha256_file(project.figure_json("fig-1"))
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.add", "id": "img", "image": "figures/fig-1/make.py",
                                                    "place": {"x": 0, "y": 80, "w": 10, "h": 10}}])
    _new_figure(project)
    undo = _rpc(srv, "transfer_panel", {"figure": "fig-1", "panel": "a", "mode": "copy", "to": "fig-2"})["result"]["undo"]
    cases = [
        ("invalid", {"files": "x"}), ("invalid", {"files": undo, "path": fig1}), ("invalid", {"bogus": 1}),
        ("invalid", {"path": fig1, "text": None, "expect_sha": None, "overwrite": True}), ("invalid", {}),
        ("outside", {"path": "idofig.toml", "text": "x", "expect_sha": None}),
        ("outside", {"path": "figures/Zz/figure.json", "text": "{}", "expect_sha": None}),
        ("no-figure", {"path": "figures/fig-9/figure.json", "text": "{}", "expect_sha": None}),
        ("never-deletes", {"path": fig1, "text": None, "expect_sha": sha256_file(project.figure_json("fig-1"))}),
        ("no-panel", {"path": "figures/fig-1/panels/zz/style.json", "text": None, "expect_sha": None}),
        ("no-style", {"path": "figures/fig-1/panels/img/style.json", "text": style, "expect_sha": None}),
        ("changed", {"path": fig1, "text": read(project.figure_json("fig-1")), "expect_sha": sha1}),
        ("invalid-content", {"path": fig1, "text": "{not json", "expect_sha": sha256_file(project.figure_json("fig-1"))}),
        ("unknown", {"files": [{**undo[0], "text": "{}"}] + undo[1:]}),
    ]
    for code, params in cases:
        err = _rpc(srv, "restore", params).get("error")
        assert err and err["data"].get("reason") == code, (code, params, err)
        assert err["data"]["reason"] in T.RESTORE_REASONS
    assert _rpc(srv, "restore", cases[11][1])["error"]["data"]["changed"] == [fig1]
    S.update_figure(project.figure_json("fig-2"), [{"op": "place", "panel": "a", "y": 9}])
    err = _rpc(srv, "restore", {"files": undo})["error"]
    assert err["data"]["reason"] == "changed" and err["data"]["changed"] == ["figures/fig-2/figure.json"]

    def broken(changes):
        raise OSError("disk full")
    monkeypatch.setattr(T, "commit", broken)
    assert _rpc(srv, "restore", {"files": undo, "overwrite": True})["error"]["data"]["reason"] == "error"
    monkeypatch.undo()
    assert _rpc(srv, "restore", {"files": undo, "overwrite": True})["result"]  # a failed write kept the undo
    assert _rpc(srv, "restore", {"files": undo, "overwrite": True})["error"]["data"]["reason"] == "used"
    undos = [T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2", new_id=f"c{i}")["undo"]
             for i in range(T.UNDO_KEPT + 1)]
    assert _rpc(srv, "restore", {"files": undos[0]})["error"]["data"]["reason"] == "expired"
    assert set(code for code, _ in cases) | {"error", "used", "expired"} == set(T.RESTORE_REASONS)  # each driven


def test_the_undo_records_are_listed_with_their_origin_and_recorded_before_any_figure_file_changes(project, monkeypatch):
    _new_figure(project)
    srv = Server(project, out=io.StringIO())
    seen = []
    real = T.commit

    def watcher(changes):  # what a file watcher would find when the first figure file changes
        seen.append(T.undo_list(project))
        return real(changes)
    monkeypatch.setattr(T, "commit", watcher)
    res = _rpc(srv, "transfer_panel", {"figure": "fig-1", "panel": "a", "mode": "copy", "to": "fig-2",
                                       "origin": "canvas\n\x1b[31mdrag" + "x" * 500})["result"]
    assert len(seen[0]) == 1 and seen[0][0]["undo"] == res["undo"]
    listed = _rpc(srv, "undo_list", {})["result"]["undos"]
    assert len(listed) == 1
    entry = listed[0]
    assert entry["undo"] == res["undo"] and entry["kind"] == "transfer" and entry["mode"] == "copy"
    assert entry["figures"] == ["fig-1", "fig-2"] and entry["files"] == [f["path"] for f in res["undo"]]
    assert "\n" not in entry["origin"] and "\x1b" not in entry["origin"] and len(entry["origin"]) <= T.ORIGIN_MAX
    assert entry["origin"].startswith("canvas")
    T.transfer_panel(project, "fig-1", "b", mode="copy")  # a duplicate, no origin
    listed = _rpc(srv, "undo_list", {"figure": "fig-1"})["result"]["undos"]
    assert [u["mode"] for u in listed] == ["duplicate", "copy"] and "origin" not in listed[0]
    assert [u["mode"] for u in _rpc(srv, "undo_list", {"figure": "fig-2"})["result"]["undos"]] == ["copy"]
    assert _rpc(srv, "restore", {"files": res["undo"]})["result"]
    assert [u["mode"] for u in _rpc(srv, "undo_list", {})["result"]["undos"]] == ["duplicate"]  # used: gone
    # a record 0.22 wrote (the bare list) is listed too
    legacy = T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2")["undo"]
    rec = project.state_dir / "undo" / f"{T._undo_key(legacy)}.json"
    rec.write_text(json.dumps(legacy))
    found = [u for u in T.undo_list(project) if u["undo"] == legacy]
    assert found and found[0]["kind"] == "transfer" and found[0]["figures"] == ["fig-2"]  # read from its paths
    assert _rpc(srv, "transfer_panel", {"figure": "fig-1", "panel": "a", "mode": "copy", "origin": 5})["error"]


# ----------------------------------------------------------------------------- 0.24.0: review of a5e6d20
# Each test below failed on 0.23.0 (a5e6d20); the comment says how.


def _claimed(project, undo, apply):
    """The state a restore killed mid-commit leaves: its record renamed ``.claim``, the files of ``undo``
    at the indices in ``apply`` written to their target, the others as they were."""
    rec = project.state_dir / "undo" / f"{T._undo_key(undo)}.json"
    rec.rename(rec.with_suffix(".claim"))
    for i in apply:
        f = undo[i]
        path = project.root / f["path"]
        if f["text"] is None:
            path.unlink()
        else:
            path.write_text(f["text"], encoding="utf-8")
    return rec


def test_a_restore_killed_mid_commit_is_recovered_from_the_files_themselves(project):
    # 0.23 left only the `.claim`: undo_list read *.json alone, so the step vanished, and restore answered
    # `used` although the files were half restored.
    undo = _undo_of_a_transfer(project)
    assert len(undo) >= 2
    first = next(i for i, f in enumerate(undo) if f["text"] is not None)
    rec = _claimed(project, undo, [first])  # half applied: one file at its target, the rest not
    listed = [u for u in T.undo_list(project) if u["undo"] == undo]
    assert listed and listed[0]["interrupted"] is True
    assert T.restore_files(project, undo)[0] == ["fig-2"]  # completes it: a file at its target is not "changed"
    assert all(sha256_file(project.root / f["path"]) == (None if f["text"] is None else
               hashlib.sha256(f["text"].encode("utf-8")).hexdigest()) for f in undo)
    assert rec.with_suffix(".used").is_file() and not rec.with_suffix(".claim").exists()

    undo = T.transfer_panel(project, "fig-1", "b", mode="copy", to="fig-2")["undo"]
    rec = _claimed(project, undo, [])  # killed before a byte was written: put back as it was
    listed = [u for u in T.undo_list(project) if u["undo"] == undo]
    assert listed and "interrupted" not in listed[0]

    undo = T.transfer_panel(project, "fig-1", "a", mode="copy", to="fig-2", new_id="c9")["undo"]
    rec = _claimed(project, undo, range(len(undo)))  # killed after the last write: it was used
    assert not [u for u in T.undo_list(project) if u["undo"] == undo]
    assert rec.with_suffix(".used").is_file()
    with pytest.raises(T.UndoUnavailable) as err:
        T.restore_files(project, undo)
    assert err.value.reason == "used"


def test_a_claim_whose_restore_is_still_running_is_left_alone(project, monkeypatch):
    undo = _undo_of_a_transfer(project)
    real = T.commit
    seen = []

    def meanwhile(changes):  # another server lists and restores while this one writes
        seen.append([u for u in T.undo_list(project) if u["undo"] == undo])
        with pytest.raises(T.UndoUnavailable) as err:
            T.restore_files(project, undo)
        seen.append(err.value.reason)
        return real(changes)
    monkeypatch.setattr(T, "commit", meanwhile)
    T.restore_files(project, undo)
    assert seen == [[], "used"]


def test_a_failed_restore_whose_key_was_issued_again_meanwhile_raises_its_own_error(project, monkeypatch):
    # 0.23 put the claim back with os.replace, whose FileNotFoundError (the step issued again meanwhile
    # removes the claim) replaced the write's own error.
    undo = _undo_of_a_transfer(project)
    claim = project.state_dir / "undo" / f"{T._undo_key(undo)}.claim"

    def dies(changes):
        claim.unlink()
        raise RuntimeError("disk gone")
    monkeypatch.setattr(T, "commit", dies)
    with pytest.raises(RuntimeError, match="disk gone"):
        T.restore_files(project, undo)
