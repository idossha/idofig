"""A line's vertices (style.json `vertices`) and an annotation's bend points (`via`), idofig 0.15.0.

What it pins: a vertex offset lands exactly that far from where the vertex is drawn — under the
line's own `rotate` and `scale` too; a fractional key inserts a vertex on the script's segment;
"-1" is the last point; a key out of range is detached and kept; a style's `vertices` merge key
by key; an arrow's `via` bends its path and its heads follow the first and last segments.

Where the expected numbers come from: the drawn vertices are read back from panel.svg with
ElementTree — the line's `<path d>` mapped by its group's `transform` matrix, which is what a
browser paints — and compared with the offset asked for at 72/25.4 pt per mm. The manifest's
`vertices` is the thing under test where it is compared with those SVG points. Arrow geometry is
read from figure.svg's path and polygon.

Reproduce: `.venv/bin/python -m pytest tests/test_line_vertices.py` (2026-11-18).
"""

from __future__ import annotations

import json
import math
import re

import pytest
from test_group_moves import _build, _el, _project

from idofig import props as P
from idofig import spec as S
from idofig.compose import compose
from idofig.errors import SpecError

PT = 72 / 25.4
SVG = "{http://www.w3.org/2000/svg}"

LEAD = '''
import idofig as idf
p = idf.panels("a", layout=None)
ax = idf.name(idf.axes_mm(p["a"], 10, 10, 50, 30), "main")
ax.set_xlim(0, 10)
ax.set_ylim(0, 10)
ax.plot([1, 5, 9], [2, 8, 2], gid="lead")
ax.plot(range(100), [5] * 100, gid="long")
idf.save(p)
'''


def _drawn(root, ident):
    """The points `ident`'s path is painted at: its `d` through its group's matrix."""
    group = _el(root, ident)
    nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?(?:e-?\d+)?", next(group.iter(f"{SVG}path")).get("d"))]
    a, b, c, d, e, f = map(float, group.get("transform", "matrix(1 0 0 1 0 0)")[7:-1].split())
    return [(a * x + c * y + e, b * x + d * y + f) for x, y in zip(nums[0::2], nums[1::2])]


def _manifest(project):
    return json.loads((project.panel_dir("fig-1", "a") / "manifest.json").read_text())


def _style(project):
    return project.panel_dir("fig-1", "a") / "style.json"


def test_vertex_keys_and_plan():
    assert P.vertex_key("2") == (2, 0.0) and P.vertex_key("-1") == (-1, 0.0) and P.vertex_key("1.5") == (1, 0.5)
    for bad in ("1.0", "01", "-1.5", "x", "1.", ".5", 3):
        assert P.vertex_key(bad) is None, bad
    plan, detached = P.vertex_plan(3, {"-1": [1, 0], "0.75": [0, 0], "0.25": [0, 1], "5": [1, 1], "2.5": [0, 0]})
    assert [k for k, *_ in plan] == ["0", "0.25", "0.75", "1", "-1"]
    assert plan[-1] == ("-1", 2, 0.0, 1, 0) and plan[1] == ("0.25", 0, 0.25, 0, 1)
    assert detached == ["2.5", "5"]
    # "2" and "-1" of three points are one point: both apply, and the key shown is "2"
    plan, _ = P.vertex_plan(3, {"2": [1, 0], "-1": [0, 1]})
    assert plan[-1] == ("2", 2, 0.0, 1, 1)
    assert [k for k, *_ in P.vertex_plan(3, {})[0]] == ["0", "1", "-1"]


def test_vertices_are_validated():
    assert P.validate("line", {"vertices": {"0": [1, -2.5], "1.5": [0, 0]}}) == []
    assert P.validate("line", {"vertices": {"1": None}}) == []  # an edit's null removes a key
    for bad in ({"1.0": [0, 0]}, {"a": [0, 0]}, {"1": [0]}, {"1": [math.nan, 0]}, {"1": ["1", 0]}, [[0, 0]]):
        assert P.validate("line", {"vertices": bad}), bad
    assert P.validate("line", {"vertices": {"0": [1, 0]}}, group=True) == [
        "'vertices' can only be set on a single part, not a group"]
    assert P.validate("text", {"vertices": {"0": [1, 0]}})
    assert P.describe()["kinds"]["line"]["vertices"] == {"type": "vertices", "unit": "mm"}


def test_style_vertices_merge_key_by_key_and_refuse_junk(tmp_path):
    path = tmp_path / "style.json"
    S.update_style(path, "lead", {"vertices": {"1": [1, 0]}})
    S.update_style(path, "lead", {"vertices": {"-1": [0, 2]}, "color": "red"})
    assert S.load_style(path)["parts"]["lead"] == {"vertices": {"1": [1, 0], "-1": [0, 2]}, "color": "red"}
    S.update_style(path, "lead", {"vertices": {"1": None}})
    assert S.load_style(path)["parts"]["lead"]["vertices"] == {"-1": [0, 2]}
    S.update_style(path, "lead", {"vertices": {"-1": None}})
    assert S.load_style(path)["parts"]["lead"] == {"color": "red"}
    for junk in ({"x": [0, 0]}, {"1": [0, math.inf]}, "1,2"):
        with pytest.raises(SpecError):
            S.update_style(path, "lead", {"vertices": junk})
    assert S.load_style(path)["parts"]["lead"] == {"color": "red"}


def test_a_moved_vertex_lands_exactly_that_far_under_rotate_and_scale(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, LEAD)
    S.update_style(_style(project), "lead", {"rotate": 20, "scale": 1.3})
    before = _drawn(_build(project), "lead")
    assert len(before) == 3
    S.update_style(_style(project), "lead", {"vertices": {"-1": [2, -3]}})
    root = _build(project)
    after = _drawn(root, "lead")
    man = _manifest(project)
    assert man["style"]["invalid"] == [] and man["style"]["detached"] == []
    assert after[0] == pytest.approx(before[0], abs=0.002) and after[1] == pytest.approx(before[1], abs=0.002)
    assert after[2] == pytest.approx((before[2][0] + 2 * PT, before[2][1] - 3 * PT), abs=0.002)
    # the manifest's handles are where the SVG paints the vertices, keyed for the editor
    vertices = man["parts"]["lead"]["vertices"]
    assert [v["key"] for v in vertices] == ["0", "1", "-1"]
    assert [c for v in vertices for c in v["at"]] == pytest.approx([c for p in after for c in p], abs=0.002)
    assert man["parts"]["lead"]["props"]["vertices"] == {"-1": [2, -3]}
    # a long data line has no handles
    assert "vertices" not in man["parts"]["long"]


def test_a_fractional_key_inserts_a_vertex_on_the_segment(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, LEAD)
    before = _drawn(_build(project), "lead")
    S.update_style(_style(project), "lead", {"vertices": {"0.5": [0, 0], "1.25": [1, 1]}})
    after = _drawn(_build(project), "lead")
    assert len(after) == 5
    mid = ((before[0][0] + before[1][0]) / 2, (before[0][1] + before[1][1]) / 2)
    quarter = (before[1][0] + (before[2][0] - before[1][0]) / 4 + PT, before[1][1] + (before[2][1] - before[1][1]) / 4 + PT)
    assert after[1] == pytest.approx(mid, abs=0.002) and after[3] == pytest.approx(quarter, abs=0.002)
    assert [v["key"] for v in _manifest(project)["parts"]["lead"]["vertices"]] == ["0", "0.5", "1", "1.25", "-1"]


def test_a_key_out_of_range_is_detached_and_kept(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, LEAD)
    before = _drawn(_build(project), "lead")
    S.update_style(_style(project), "lead", {"vertices": {"7": [5, 5], "2.5": [1, 0], "1": [0, 1]}})
    after = _drawn(_build(project), "lead")
    man = _manifest(project)
    assert man["style"]["detached"] == ["lead vertices[2.5]", "lead vertices[7]"]
    assert "lead" in man["style"]["applied"]
    assert after[1] == pytest.approx((before[1][0], before[1][1] + PT), abs=0.002)
    assert S.load_style(_style(project))["parts"]["lead"]["vertices"] == {"7": [5, 5], "2.5": [1, 0], "1": [0, 1]}


def test_no_vertices_saves_the_line_as_the_script_drew_it_again(tmp_path, monkeypatch):
    """A bend lasts one save: removed from style.json, the line is the script's again."""
    project = _project(tmp_path, monkeypatch, LEAD)
    plain = _drawn(_build(project), "lead")
    S.update_style(_style(project), "lead", {"vertices": {"1": [3, 3]}})
    _build(project)
    S.update_style(_style(project), "lead", {"vertices": None})
    again = _drawn(_build(project), "lead")
    assert [c for p in again for c in p] == pytest.approx([c for p in plain for c in p], abs=0.002)


def _arrow_project(project, via):
    S.update_figure(project.figure_json("fig-1"), [{"op": "annotation.add", "annotation": {
        "id": "bend", "type": "arrow", "from": {"x": 10, "y": 10}, "to": {"x": 30, "y": 30}, "via": via,
        "style": {"width_pt": 1}}}])


def test_an_arrow_bends_through_its_via_points(project):
    _arrow_project(project, [{"x": 30, "y": 10}])
    doc = json.loads(project.figure_json("fig-1").read_text())
    assert doc["schema"] == 4
    res = compose(project, "fig-1", write=False)
    group = re.search(r'id="bend" data-idofig-annotation="arrow"><path d="([^"]+)"[^>]*/><polygon points="([^"]+)"', res.svg)
    pts = [tuple(map(float, p.split())) for p in group.group(1)[2:].split(" L ")]
    assert len(pts) == 3 and pts[0] == pytest.approx((10 * PT, 10 * PT), abs=0.01)
    assert pts[1] == pytest.approx((30 * PT, 10 * PT), abs=0.01)
    # the stroke stops short of the tip, along the last segment (straight down)
    assert pts[2][0] == pytest.approx(30 * PT, abs=0.01) and pts[2][1] < 30 * PT
    tip, *base = [tuple(map(float, p.split(","))) for p in group.group(2).split()]
    assert tip == pytest.approx((30 * PT, 30 * PT), abs=0.01)
    assert all(y < tip[1] for _, y in base) and base[0][1] == pytest.approx(base[1][1], abs=0.01)
    assert (base[0][0] + base[1][0]) / 2 == pytest.approx(tip[0], abs=0.01)
    assert not any("via" in w for w in res.warnings)


def test_via_is_validated_and_detaches_like_an_end(project):
    build_doc = json.loads(project.figure_json("fig-1").read_text())
    pids = {p["id"] for p in build_doc["panels"]}
    ok = {"id": "x", "type": "line", "from": {"x": 0, "y": 0}, "to": {"x": 1, "y": 1}}
    assert S.validate_annotation({**ok, "via": [{"panel": "a", "x": 1, "y": 2}]}, 0, pids) == []
    assert S.validate_annotation({**ok, "via": {"x": 1, "y": 2}}, 0, pids) == [
        "annotations[0].via must be a list of at most 64 anchors"]
    assert S.validate_annotation({**ok, "via": [{"x": 1}]}, 0, pids) == [
        "annotations[0].via[0] needs x and y in mm, or a panel reference"]
    assert S.validate_annotation({**ok, "type": "box", "via": []}, 0, pids) == [
        "annotations[0].via is only for an arrow or a line"]
    _arrow_project(project, [{"panel": "a", "part": "main.gone"}])
    res = compose(project, "fig-1", write=False)
    assert res.detached == [{"id": "bend", "reason": "panel 'a' has not been built"}]
    # a hand edit under an older schema is drawn, and told to say 4
    path = project.figure_json("fig-1")
    doc = json.loads(path.read_text())
    doc["schema"] = 2
    doc["annotations"][0]["via"] = [{"x": 20, "y": 5}]
    path.write_text(json.dumps(doc))
    assert any('set "schema": 4' in w for w in compose(project, "fig-1", write=False).warnings)


def test_a_line_with_a_gap_says_how_many_points_the_script_drew(tmp_path, monkeypatch):
    """A NaN point has no vertex, so the keys skip (0, 1, 3, -1): the manifest says 5 points, and
    "-1" is point 4. Regression: a canvas that counted the keys took "-1" for point 3 and crashed."""
    gap = LEAD.replace('ax.plot(range(100)', 'ax.plot([1, 3, float("nan"), 7, 9], [9, 6, float("nan"), 6, 9], gid="gap")\nax.plot(range(100)')
    project = _project(tmp_path, monkeypatch, gap)
    _build(project)
    part = _manifest(project)["parts"]["gap"]
    assert part["vertex_count"] == 5
    assert [v["key"] for v in part["vertices"]] == ["0", "1", "3", "-1"]
    assert _manifest(project)["parts"]["lead"]["vertex_count"] == 3


def test_one_bend_point_is_edited_by_index_on_the_fresh_read(project):
    """`annotation.via` edits one bend point of what is in the file now, so a bend another writer
    moved meanwhile is kept (a whole `via` from an editor's older read put it back)."""
    _arrow_project(project, [{"x": 30, "y": 10}])
    path = project.figure_json("fig-1")
    S.update_figure(path, [{"op": "annotation.via", "id": "bend", "index": 1, "anchor": {"x": 30, "y": 20}, "insert": True}])
    S.update_figure(path, [{"op": "annotation.via", "id": "bend", "index": 0, "anchor": {"x": 25, "y": 10}}])
    assert json.loads(path.read_text())["annotations"][0]["via"] == [{"x": 25, "y": 10}, {"x": 30, "y": 20}]
    with pytest.raises(SpecError, match="no bend point 2"):
        S.update_figure(path, [{"op": "annotation.via", "id": "bend", "index": 2, "anchor": {"x": 1, "y": 1}}])
    S.update_figure(path, [{"op": "annotation.via", "id": "bend", "index": 0, "anchor": None}])
    S.update_figure(path, [{"op": "annotation.via", "id": "bend", "index": 0, "anchor": None}])
    doc = json.loads(path.read_text())
    # the last bend gone: no `via` left, and the schema it needed goes with it
    assert "via" not in doc["annotations"][0] and doc["schema"] == 2


def test_an_empty_via_is_no_via(project):
    path = project.figure_json("fig-1")
    S.update_figure(path, [{"op": "annotation.add", "annotation": {
        "id": "flat", "type": "line", "from": {"x": 1, "y": 1}, "to": {"x": 5, "y": 5}, "via": []}}])
    doc = json.loads(path.read_text())
    assert "via" not in doc["annotations"][0] and doc["schema"] == 2
    assert S.figure_schema({**doc, "annotations": [{**doc["annotations"][0], "via": []}]}) == 2
