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

import io
import json
import os
import subprocess
import sys

import pytest

from idofig import spec as S
from idofig import transfer as T
from idofig.build import build, figure_status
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


def test_removing_the_last_panel_drops_the_producer_keeps_every_file_and_re_adding_re_attaches(project):
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.xlabel", {"fontsize": 9})
    S.update_figure(project.figure_json("fig-1"), [{"op": "panel.remove", "id": "b"},
                                                   {"op": "panel.remove", "id": "a"}])
    doc = _doc(project)
    assert doc["producers"] == [] and doc["panels"] == []
    assert (project.figure_dir("fig-1") / "make.py").is_file()
    assert (project.panel_dir("fig-1", "a") / "style.json").is_file()
    assert build(project).ok
    S.update_figure(project.figure_json("fig-1"), [
        {"op": "producer.set", "id": "make", "run": ["python", "figures/fig-1/make.py"],
         "inputs": ["data/values.json"], "panels": ["a"], "unplaced": {"b": {"w": 88, "h": 60}}},
        {"op": "panel.add", "id": "a", "place": {"x": 0, "y": 0, "w": 88, "h": 60}},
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
    with pytest.raises(IdofigError, match="figure.json changed since this edit"):
        T.restore_files(project, stale)
    assert (project.figure_dir("fig-2") / "make.py").is_file()  # refused whole: nothing undone
    fresh = [dict(u, expect_sha=sha256_file(project.root / u["path"])) for u in stale]  # the caller accepts the loss
    assert T.restore_files(project, fresh) == ["fig-1", "fig-2"]
    assert {f: _files(project.figure_dir(f)) for f in ("fig-1", "fig-2")} == before
    with pytest.raises(IdofigError, match="only deletes a file a transfer created"):
        T.restore_files(project, [{"path": "figures/fig-1/evil.py", "text": "x", "expect_sha": None}])


def test_serve_and_the_cli_reach_the_same_transfer_and_restore(project):
    _new_figure(project)
    srv = Server(project, out=io.StringIO())
    srv.dispatch({"jsonrpc": "2.0", "id": 1, "method": "transfer_panel",
                  "params": {"figure": "fig-1", "panel": "a", "mode": "copy", "to": "fig-2"}})
    reply = json.loads(srv.out.getvalue().splitlines()[-1])["result"]
    assert reply["id"] == "a" and set(reply["compose"]) == {"fig-1", "fig-2"}
    srv.out = io.StringIO()
    srv.dispatch({"jsonrpc": "2.0", "id": 2, "method": "restore", "params": {"files": reply["undo"]}})
    assert json.loads(srv.out.getvalue().splitlines()[-1])["result"]["restored"][0] == "figures/fig-2/figure.json"
    assert _doc(project, "fig-2")["panels"] == []
    assert cli(["transfer", "fig-1", "b", "--copy", "--to", "fig-2", "--id", "bee"]) == 0
    assert S.panel_entry(_doc(project, "fig-2"), "bee")["draws"] == "b"
