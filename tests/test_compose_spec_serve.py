from __future__ import annotations

import base64
import io
import json
import re
import threading
import time

import pytest

from conftest import read, write

from idofig import spec as S
from idofig.build import build, edit_lock, status
from idofig.compose import compose
from idofig.fsutil import sha256_file
from idofig.serve import Server

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def test_compose_namespaces_ids_places_letters_and_is_fast(project):
    build(project)
    t0 = time.perf_counter()
    res = compose(project, "fig-1", write=False)
    assert (time.perf_counter() - t0) < 0.2
    svg = res.svg
    assert 'id="a::main.xlabel"' in svg and 'id="b::main.xlabel"' in svg
    assert 'id="a.letter"' in svg and ">a</text>" in svg
    assert 'transform="translate(260.787 0)"' in svg  # 92 mm → pt
    ids = re.findall(r'\bid="([^"]+)"', svg)
    assert len(ids) == len(set(ids)), "ids must be unique across panels"
    for ref in re.findall(r"url\(#([^)]+)\)", svg):
        assert ref in ids
    assert res.width_mm == 180  # fitted: b ends at 92 + 88 mm, inside Nature's 183 mm column


def test_annotations_anchor_to_parts_and_data_and_detach(project):
    build(project)
    S.update_figure(project.figure_json("fig-1"), [
        {"op": "annotation.add", "annotation": {
            "id": "sig", "type": "bracket", "label": "*",
            "from": {"panel": "a", "part": "main.series.control.0", "at": "top"},
            "to": {"panel": "a", "part": "main.series.control.2", "at": "top"}}},
        {"op": "annotation.add", "annotation": {
            "id": "note", "type": "text", "text": "peak", "at": {"panel": "b", "axes": "main", "data": [1, 1.8]}}},
        {"op": "annotation.add", "annotation": {
            "id": "lost", "type": "arrow", "from": {"x": 1, "y": 1},
            "to": {"panel": "a", "part": "main.series.missing"}}},
    ])
    res = compose(project, "fig-1")
    assert 'id="sig" data-idofig-annotation="bracket"' in res.svg
    # equal short legs: both leg ends sit at the same height, whatever the two bars' heights
    d = re.search(r'id="sig" data-idofig-annotation="bracket"><path d="([^"]+)"', res.svg).group(1)
    ys = [float(v) for v in re.findall(r"[ML] [-\d.]+ ([-\d.]+)", d)]
    assert ys[0] == ys[3] and ys[1] == ys[2] and ys[0] > ys[1]
    assert ">peak</text>" in res.svg
    assert res.detached == [{"id": "lost", "reason": "part 'main.series.missing' is not in panel 'a' any more"}]


def test_image_panels(project, tmp_path):
    (project.root / "figures/fig-1/scheme.png").write_bytes(PNG_1PX)
    write(project.root / "figures/fig-1/scheme.svg",
          '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 5"><rect id="r" width="10" height="5"/></svg>')
    S.update_figure(project.figure_json("fig-1"), [
        {"op": "panel.add", "id": "png", "image": "figures/fig-1/scheme.png", "place": {"x": 0, "y": 64, "w": 40, "h": 20}},
        {"op": "panel.add", "id": "vec", "image": "figures/fig-1/scheme.svg", "place": {"x": 50, "y": 64, "w": 40, "h": 20}},
    ])
    build(project)
    svg = read(project.figure_dir("fig-1") / "figure.svg")
    assert 'data-idofig-image="raster"' in svg and "data:image/png;base64," in svg
    assert 'id="vec::r"' in svg


def test_spec_rejects_conflicts():
    doc = S.new_figure("f")
    doc["panels"] = [{"id": "a", "place": {"x": 0, "y": 0, "w": 10, "h": 10}}]
    doc["producers"] = [{"id": "p", "run": ["python", "x.py"], "panels": ["a"]},
                        {"id": "q", "run": ["python", "y.py"], "panels": ["a", "zz"]}]
    problems = S.validate_figure(doc, expected_id="f")
    assert any("drawn by two producers" in p for p in problems)
    assert any("'zz', which is not in panels" in p for p in problems)


def test_app_keys_are_preserved_and_owned_keys_protected(project):
    S.update_figure(project.figure_json("fig-1"), [{"op": "app.set", "key": "label", "value": "Graphical abstract"}])
    doc = json.loads(read(project.figure_json("fig-1")))
    assert doc["label"] == "Graphical abstract" and doc["caption"]["title"] == "A test figure."
    try:
        S.update_figure(project.figure_json("fig-1"), [{"op": "app.set", "key": "panels", "value": []}])
    except Exception as exc:  # noqa: BLE001
        assert "owned by idofig" in str(exc)
    else:
        raise AssertionError("expected refusal")


def _rpc(server, method, **params):
    out = io.StringIO()
    server.out = out
    server.dispatch({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    server.wait_idle(timeout=120)
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    replies = [m for m in lines if m.get("id") == 1]
    events = [m["params"] for m in lines if m.get("method") == "event"]
    return replies[-1], events


def test_serve_workspace_style_validation_undo_and_build(project):
    build(project)
    srv = Server(project, out=io.StringIO())
    reply, _ = _rpc(srv, "workspace")
    fig = reply["result"]["figures"][0]
    assert fig["id"] == "fig-1" and "main.xlabel" in fig["manifests"]["a"]["parts"]

    reply, _ = _rpc(srv, "update_style", figure="fig-1", panel="a", part="main.nope", props={"fontsize": 8})
    assert "has no part 'main.nope'" in reply["error"]["message"]
    reply, _ = _rpc(srv, "update_style", figure="fig-1", panel="a", part="main.xlabel", props={"fontsize": "big"})
    assert reply["error"]["data"]["problems"]

    reply, _ = _rpc(srv, "update_style", figure="fig-1", panel="a", part="main.xlabel", props={"fontsize": 9})
    res = reply["result"]
    assert res["before"] is None
    reply, events = _rpc(srv, "build", figures=["fig-1"])
    assert reply["result"]["ok"] and any(e["event"] == "producer.done" for e in events)

    # undo the style edit: only allowed while the file is what we wrote
    reply, _ = _rpc(srv, "restore", path=res["path"], text=None, expect_sha=res["after_sha"])
    assert "result" in reply
    assert not (project.panel_dir("fig-1", "a") / "style.json").exists()

    reply, _ = _rpc(srv, "update_figure", figure="fig-1", ops=[{"op": "place", "panel": "a", "x": 1}])
    after_sha = reply["result"]["after_sha"]
    (project.figure_json("fig-1")).write_text(read(project.figure_json("fig-1")).replace('"x": 1', '"x": 2'))
    reply, _ = _rpc(srv, "restore", path="figures/fig-1/figure.json", text=reply["result"]["before"],
                    expect_sha=after_sha)
    assert "changed since this edit" in reply["error"]["message"]
    assert sha256_file(project.figure_json("fig-1")) != after_sha


def test_an_edit_waits_for_another_writer_instead_of_dropping_its_entry(project):
    # Two processes (the app's serve, an agent's `idofig rpc`) read-merge-write one style.json;
    # without the lock the later write dropped the earlier one's entry. Holding the lock here
    # stands in for the other process: the edit must wait, then merge onto what it finds.
    build(project)
    srv = Server(project, out=io.StringIO())
    style = project.panel_dir("fig-1", "a") / "style.json"
    done = threading.Event()

    def edit():
        _rpc(srv, "update_style", figure="fig-1", panel="a", part="main.xlabel", props={"fontsize": 9})
        done.set()

    with edit_lock(project):
        worker = threading.Thread(target=edit)
        worker.start()
        assert not done.wait(0.5), "update_style wrote while another writer held the edit lock"
        S.update_style(style, "main.ylabel", {"fontsize": 7})  # the other writer's entry
    worker.join(30)
    assert done.is_set()
    parts = json.loads(read(style))["parts"]
    assert parts["main.ylabel"] == {"fontsize": 7} and parts["main.xlabel"] == {"fontsize": 9}


def test_update_styles_writes_many_parts_over_panels_as_one_edit_and_one_undo(project):
    # 0.28.0: a style popup's recolour wrote 182 parts over 8 panels one update_style at a time (2.3 s,
    # files through partial states). Expectations are the props asked, read back as JSON.
    build(project)
    srv = Server(project, out=io.StringIO())
    a, b = (project.panel_dir("fig-1", p) / "style.json" for p in ("a", "b"))
    S.update_style(b, "main.ylabel", {"fontsize": 7})
    b_before = read(b)
    edits = [{"panel": "a", "part": "main.xlabel", "props": {"fontsize": 9}},
             {"panel": "a", "part": "main.ylabel", "props": {"color": "#2a9d8f"}},
             {"panel": "b", "part": "main.xlabel", "props": {"fontsize": 8}},
             {"panel": "b", "part": "main.ylabel", "props": {"fontsize": None}}]
    reply, _ = _rpc(srv, "update_styles", figure="fig-1", edits=edits, origin="canvas")
    res = reply["result"]
    assert res["panels"] == ["a", "b"] and [f["panel"] for f in res["files"]] == ["a", "b"]
    assert json.loads(read(a))["parts"] == {"main.xlabel": {"fontsize": 9}, "main.ylabel": {"color": "#2a9d8f"}}
    assert json.loads(read(b))["parts"] == {"main.xlabel": {"fontsize": 8}}
    assert [f["after_sha"] for f in res["files"]] == [sha256_file(a), sha256_file(b)]
    # one engine undo over both files: a did not exist, b held its one override
    assert {u["path"]: u["text"] for u in res["undo"]} == {"figures/fig-1/panels/a/style.json": None,
                                                          "figures/fig-1/panels/b/style.json": b_before}
    reply, _ = _rpc(srv, "undo_list", figure="fig-1")
    assert [(r["kind"], r["origin"]) for r in reply["result"]["undos"]][:1] == [("styles", "canvas")]
    reply, _ = _rpc(srv, "restore", files=res["undo"])
    assert "result" in reply, reply
    assert not a.exists() and read(b) == b_before


def test_update_styles_refuses_whole_naming_every_part_and_writes_nothing(project):
    build(project)
    srv = Server(project, out=io.StringIO())
    a, b = (project.panel_dir("fig-1", p) / "style.json" for p in ("a", "b"))
    S.update_style(a, "main.ylabel", {"fontsize": 7})
    before = (read(a), b.exists())
    reply, _ = _rpc(srv, "update_styles", figure="fig-1", edits=[
        {"panel": "a", "part": "main.xlabel", "props": {"fontsize": 9}},
        {"panel": "b", "part": "main.nope", "props": {"fontsize": 9}},
        {"panel": "a", "part": "main.ylabel", "props": {"fontsize": "big"}}])
    problems = reply["error"]["data"]["problems"]
    assert any(p.startswith("b/main.nope:") for p in problems) and any(p.startswith("a/main.ylabel:") for p in problems)
    assert (read(a), b.exists()) == before
    reply, _ = _rpc(srv, "undo_list", figure="fig-1")
    assert not any(r["kind"] == "styles" for r in reply["result"]["undos"])


def test_update_styles_going_back_and_forth_issue_an_undo_per_step(project):
    # 0.28.1 keyed a record by the hash of its files alone: a fontsize going 9, 10, 9, 10 issued byte-identical
    # undos for steps 1 and 3, one record; undoing step 3 marked it used and step 1 was refused "used" while the
    # file still held step 1's value. Expected values are the fontsizes each step asked for.
    build(project)
    srv = Server(project, out=io.StringIO())
    a = project.panel_dir("fig-1", "a") / "style.json"

    def edit(size):
        reply, _ = _rpc(srv, "update_styles", figure="fig-1",
                        edits=[{"panel": "a", "part": "main.xlabel", "props": {"fontsize": size}}])
        return reply["result"]["undo"]

    edit(9)
    steps = [edit(10), edit(9), edit(10)]
    assert steps[0] != steps[2]  # two steps, two undos, though their files are the same bytes
    for undo, back_to in zip(reversed(steps), (9, 10, 9)):
        reply, _ = _rpc(srv, "restore", files=undo)
        assert "result" in reply, reply
        assert json.loads(read(a))["parts"]["main.xlabel"] == {"fontsize": back_to}
    reply, _ = _rpc(srv, "restore", files=steps[0])
    assert reply["error"]["data"]["reason"] == "used"


def test_a_batch_killed_between_its_files_can_still_be_undone(project):
    # A hard kill between the files of a multi-file batch leaves some written, some not: an unwritten file holds
    # what the undo puts back, which is no change (SPEC, *An undo killed while it writes*), so the undo still
    # restores the written ones. The record and the written file are made here as `update_styles` makes them.
    from idofig.fsutil import dump_json, sha256_bytes
    from idofig.transfer import _issue

    build(project)
    srv = Server(project, out=io.StringIO())
    a, b = (project.panel_dir("fig-1", p) / "style.json" for p in ("a", "b"))
    S.update_style(b, "main.ylabel", {"fontsize": 7})
    b_before = read(b)
    new_a = dump_json({"schema": 2, "parts": {"main.xlabel": {"fontsize": 9}}})
    new_b = dump_json({"schema": 2, "parts": {"main.ylabel": {"fontsize": 8}}})
    undo = _issue(project, [{"path": "figures/fig-1/panels/a/style.json", "text": None,
                             "expect_sha": sha256_bytes(new_a.encode())},
                            {"path": "figures/fig-1/panels/b/style.json", "text": b_before,
                             "expect_sha": sha256_bytes(new_b.encode())}], kind="styles", figures=["fig-1"])[1]
    a.write_text(new_a)  # killed before b was written
    reply, _ = _rpc(srv, "restore", files=undo)
    assert "result" in reply, reply
    assert not a.exists() and read(b) == b_before


def test_update_styles_that_change_nothing_write_nothing_and_issue_no_undo(project):
    build(project)
    srv = Server(project, out=io.StringIO())
    a = project.panel_dir("fig-1", "a") / "style.json"
    S.update_style(a, "main.xlabel", {"fontsize": 9})
    mtime = a.stat().st_mtime_ns
    reply, _ = _rpc(srv, "update_styles", figure="fig-1", edits=[
        {"panel": "a", "part": "main.xlabel", "props": {"fontsize": 9}},
        {"panel": "b", "part": "main.xlabel", "props": None}])
    assert reply["result"] == {"panels": [], "files": [], "undo": []}
    assert a.stat().st_mtime_ns == mtime and not (project.panel_dir("fig-1", "b") / "style.json").exists()


def test_locate_finds_the_line_that_makes_a_part(project):
    from idofig.locate import locate

    build(project)
    hits = locate(project, "fig-1", "a", "main.xlabel")
    assert hits and hits[0]["file"] == "figures/fig-1/make.py" and "set_xlabel" in hits[0]["text"]
    hits = locate(project, "fig-1", "a", "main.series.trend")
    assert hits and 'label="trend"' in hits[0]["text"]


def test_a_misspelt_operation_field_is_refused_not_ignored(project):
    before = read(project.figure_json("fig-1"))
    for op in ({"op": "annotation.update", "id": "x", "set": {"text": "y"}},
               {"op": "place", "panel": "a", "width": 50},
               {"op": "no.such.op"}):
        try:
            S.update_figure(project.figure_json("fig-1"), [op])
        except S.SpecError as exc:
            assert "does not take" in str(exc) or "unknown operation" in str(exc)
        else:
            raise AssertionError(f"expected refusal of {op}")
    assert read(project.figure_json("fig-1")) == before


def test_a_narrower_figure_keeps_its_layout(project):
    build(project)
    srv = Server(project, out=io.StringIO())
    doc = json.loads(read(project.figure_json("fig-1")))
    width_before = doc["width"]
    reply, _ = _rpc(srv, "update_figure", figure="fig-1", ops=[{"op": "width", "preset": "single"}])
    after = reply["result"]["doc"]
    places = [p["place"] for p in after["panels"]]
    single = 89.0  # the default journal's single column
    assert all(p["x"] + p["w"] <= single + 1e-6 for p in places), places
    assert not any("past the figure's" in w for w in reply["result"]["compose"]["warnings"])
    # a resized panel is stale until it is redrawn at its new size
    st = status(project)[0].to_json()
    assert all(p["state"] == "stale" for p in st["panels"])
    # scale_panels: false leaves the layout to the caller
    reply, _ = _rpc(srv, "update_figure", figure="fig-1", ops=[{"op": "width", "scale_panels": False, **width_before}])
    assert [p["place"] for p in reply["result"]["doc"]["panels"]] == places


def test_a_figure_entry_carries_the_journals_findings(project):
    build(project)
    S.update_style(project.panel_dir("fig-1", "a") / "style.json", "main.xlabel", {"fontsize": 3})
    build(project)
    srv = Server(project, out=io.StringIO())
    reply, _ = _rpc(srv, "figure", figure="fig-1")
    rules = reply["result"]["rules"]
    assert any("main.xlabel is 3 pt" in e for e in rules["errors"]), rules


def test_an_image_panel_is_placed_at_its_own_aspect(project):
    from idofig.images import natural_size
    from idofig import scaffold

    png = project.root / "figures/fig-1/scan.png"
    png.write_bytes(PNG_1PX)
    write(project.root / "figures/fig-1/wide.svg", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 100"><rect width="400" height="100"/></svg>')
    assert natural_size(png) == (1.0, 1.0)
    res = scaffold.add_image_panel(project, "fig-1", "scheme", "figures/fig-1/wide.svg")
    doc = json.loads(read(project.figure_json("fig-1")))
    place = next(p for p in doc["panels"] if p["id"] == "scheme")["place"]
    assert res["image"] == "figures/fig-1/wide.svg" and abs(place["w"] / place["h"] - 4) < 0.05
    try:
        scaffold.add_image_panel(project, "fig-1", "outside", "../elsewhere.png")
    except Exception as exc:  # noqa: BLE001
        assert "outside the project" in str(exc)
    else:
        raise AssertionError("an image outside the project must be refused")


def test_compose_reuses_a_panels_namespaced_markup_until_its_bytes_change(project, monkeypatch):
    """``status`` composes every figure, so the per-panel regex work is cached — by the
    panel's own bytes, never by a timestamp: a same-size rewrite in the same mtime tick
    must still show."""
    import os

    from idofig import compose as C

    build(project)
    calls = []
    real = C.namespace_ids
    monkeypatch.setattr(C, "namespace_ids", lambda inner, prefix: calls.append(prefix) or real(inner, prefix))
    C._PANEL_CACHE.clear()
    first = compose(project, "fig-1", write=False).svg
    assert sorted(calls) == ["a", "b"]
    assert compose(project, "fig-1", write=False).svg == first
    assert status(project)[0].figure_svg == "fresh"
    assert sorted(calls) == ["a", "b"], "an unchanged panel is not namespaced again"

    panel = project.panel_dir("fig-1", "a") / "panel.svg"
    before = panel.read_bytes()
    st = os.stat(panel)
    after = before.replace(b"condition", b"CONDITION")
    assert len(after) == len(before) and after != before
    panel.write_bytes(after)
    os.utime(panel, ns=(st.st_atime_ns, st.st_mtime_ns))
    changed = compose(project, "fig-1", write=False).svg
    assert ">CONDITION</text>" in changed and changed != first
    assert sorted(calls) == ["a", "a", "b"]
    # the same bytes under another panel id are namespaced for that id, not served from a's entry
    assert C._namespaced(after, "z")[1] != C._namespaced(after, "a")[1]


def test_a_refused_scaffold_edit_writes_nothing(project):
    # add-panel wrote its producer's script, then figure.json without resolving the journal (8bfbf5c
    # mended only the server's path): a refused panel left a script behind, or a figure no compose read.
    from idofig.errors import IdofigError
    from idofig.scaffold import add_image_panel, add_panel

    path = project.figure_json("fig-1")
    for doc_patch, kw in (({}, {"letter": "toolong"}), ({"journal": "no-such-journal"}, {})):
        doc = json.loads(read(path))
        doc.update(doc_patch)
        path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        before = sorted(p.name for p in path.parent.iterdir()), read(path)
        with pytest.raises(IdofigError):
            add_panel(project, "fig-1", "c", place={"x": 0, "y": 70, "w": 40, "h": 30}, **kw)
        assert (sorted(p.name for p in path.parent.iterdir()), read(path)) == before, doc_patch
    write(project.root / "figures" / "fig-1" / "pic.svg", '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    with pytest.raises(IdofigError):
        add_image_panel(project, "fig-1", "pic", "figures/fig-1/pic.svg", place={"x": 0, "y": 70, "w": 10, "h": 10})
    assert read(path) == before[1]


def test_a_refused_journal_or_width_writes_nothing(project):
    # update_figure wrote figure.json, then failed composing it with the unknown journal: the
    # edit answered an error, yet the file kept the journal and every later compose failed.
    build(project)
    srv = Server(project, out=io.StringIO())
    before = read(project.figure_json("fig-1"))
    for ops in ([{"op": "journal", "journal": "no-such-journal"}],
                [{"op": "place", "panel": "a", "x": 3}, {"op": "journal", "journal": "no-such-journal"}],
                [{"op": "width", "preset": "onehalf", "scale_panels": False}]):  # Nature: no 1.5 column
        reply, _ = _rpc(srv, "update_figure", figure="fig-1", ops=ops)
        assert "error" in reply, ops
        assert read(project.figure_json("fig-1")) == before, ops
    reply, _ = _rpc(srv, "compose", figure="fig-1")
    assert "result" in reply
