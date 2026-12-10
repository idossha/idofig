"""Shape inside a panel (0.18.0, SPEC.md *Shape inside a panel*): an axes' `w_mm`/`h_mm`, its
`xmin`/`xmax`/`ymin`/`ymax`, a legend's `ncols`/`order`, a grid's `width_ratios`/`height_ratios`,
and the `ellipse` annotation — each a named override in a plain file, never a script edit.

Where the expected values come from: matplotlib itself, never idofig reading back what it set. A
style override must draw exactly what the same matplotlib draws when the script says it — a panel
whose script passes `gridspec_kw={"width_ratios": …}`, `ax.set_xlim(…)` or `legend(ncols=…)` is the
reference, built beside the styled one in the same figure, and the two are compared part by part.
A re-box is read from panel.svg's own axes background rectangle (not the manifest), and its size
from millimetres by `units.PT_PER_MM`. Built by `idofig build` and by a direct `python make.py` run,
a styled figure is byte-identical.

Reproduce: `.venv/bin/python -m pytest tests/test_shape.py`. Written 2026-12-09.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys

import pytest

from idofig import props as P
from idofig import spec as S
from idofig.build import build, figure_status
from idofig.compose import compose
from idofig.errors import SpecError
from idofig.project import find_project
from idofig.serve import Server
from idofig.units import PT_PER_MM

from conftest import read, write

# Each panel draws the same two axes and legend; a `ref-*` panel says in the script what the
# styled panel `sty` is told in style.json, so matplotlib's own result is the expectation.
SHAPES = '''
import idofig as idf

names = ("sty", "ref-ratio", "ref-lim", "ref-legend", "solo")
p = idf.panels(*names)
for name, f in p.items():
    if name == "solo":
        ax = f.subplots()
        idf.name(ax, "main")
        ax.plot([0, 1, 2], [1, 3, 2], label="one", color="#0072B2")
        ax.set_xlabel("time")
        ax.set_ylabel("value")
        ax.set_title("solo")
        continue
    kw = {"gridspec_kw": {"width_ratios": [3, 1]}} if name == "ref-ratio" else {}
    left, right = f.subplots(1, 2, **kw)
    idf.name(left, "left")
    idf.name(right, "right")
    for ax in (left, right):
        ax.plot([0, 1, 2], [1, 3, 2], label="one", color="#0072B2")
        ax.plot([0, 1, 2], [2, 1, 3], label="two", color="#D55E00")
        ax.plot([0, 1, 2], [3, 2, 1], label="three", color="#009E73")
        ax.set_xlabel("time")
        ax.set_ylabel("value")
    if name == "ref-lim":
        left.set_xlim(0.5, 1.5)
        left.set_ylim(top=4)
    if name == "ref-legend":
        h, lab = left.get_legend_handles_labels()
        left.legend([h[i] for i in (2, 0, 1)], [lab[i] for i in (2, 0, 1)], ncols=2, loc="upper left")
    else:
        left.legend(loc="upper left")
idf.save(p)
'''


@pytest.fixture
def shapes(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    write(root / "idofig.toml", 'journal = "nature"\n')
    names = ("sty", "ref-ratio", "ref-lim", "ref-legend", "solo")
    fig = {"schema": 2, "id": "fig-1", "width": {"preset": "double"},
           "producers": [{"id": "make", "run": ["python", "figures/fig-1/make.py"], "panels": list(names)}],
           "panels": [{"id": n, "place": {"x": 0, "y": 70 * i, "w": 150, "h": 60}} for i, n in enumerate(names)],
           "annotations": []}
    write(root / "figures" / "fig-1" / "figure.json", json.dumps(fig, indent=2) + "\n")
    write(root / "figures" / "fig-1" / "make.py", SHAPES)
    monkeypatch.chdir(root)
    return find_project(root)


def _style(project, pid, **parts):
    path = project.panel_dir("fig-1", pid) / "style.json"
    for part, props in parts.items():
        S.update_style(path, part.replace("__", "."), props)
    return path


def _man(project, pid):
    return json.loads(read(project.panel_dir("fig-1", pid) / "manifest.json"))


def _frames(project, pid, names=("left", "right", "main")):
    """Each named axes' background rectangle in panel.svg, (x0, y0, x1, y1) in pt: read from the
    drawing, not from the manifest idofig writes."""
    svg = read(project.panel_dir("fig-1", pid) / "panel.svg")
    out = {}
    for name in names:
        m = re.search(rf'<g id="{re.escape(name)}"[^>]*>\s*<g id="[^"]*"[^>]*>\s*<path d="M ([\d.]+) ([\d.]+) \s*L ([\d.]+) '
                      rf'([\d.]+) \s*L ([\d.]+) ([\d.]+) \s*L ([\d.]+) ([\d.]+)', svg)
        if m:
            xs, ys = [float(v) for v in m.groups()[0::2]], [float(v) for v in m.groups()[1::2]]
            out[name] = (min(xs), min(ys), max(xs), max(ys))
    return out


def _texts(man, prefix):
    """Each text part under ``prefix`` by its text: its box as drawn."""
    return {p["props"]["text"]: p["bbox"] for n, p in man["parts"].items()
            if n.startswith(prefix) and p.get("kind") == "text" and p.get("props", {}).get("text")}


# ----------------------------------------------------------------------------- the property table


def test_every_new_key_is_in_the_property_table_with_a_type_the_inspector_knows():
    known = {"number", "color", "bool", "text", "enum", "vertices"}
    kinds = P.describe()["kinds"]
    for kind, keys in (("axes", P.AXES_SIZE + P.LIMITS), ("legend", P.LEGEND_SHAPE)):
        for k in keys:
            assert kinds[kind][k]["type"] in known, (kind, k)
    assert kinds["axes"]["w_mm"] == {"type": "number", "min": 1, "max": 1000, "unit": "mm"}
    assert kinds["legend"]["ncols"] == {"type": "number", "min": 1, "max": 50, "integer": True}
    assert kinds["legend"]["order"] == {"type": "text", "format": "indices"}
    layout = P.describe()["panel"]["layout"]
    assert layout["width_ratios"]["type"] == "numbers"  # the one new type: a list, one per column
    assert set(layout) == set(S.LAYOUT_KEYS)
    assert "xmin" in P.describe()["refused_by_role"]["colorbar"]


@pytest.mark.parametrize("kind, props, why", [
    ("axes", {"w_mm": 0}, "w_mm must be ≥ 1"),
    ("axes", {"h_mm": 2000}, "h_mm must be ≤ 1000"),
    ("axes", {"xmin": float("nan")}, "xmin must be a finite number"),
    ("legend", {"ncols": 1.5}, "ncols must be a whole number"),
    ("legend", {"ncols": 0}, "ncols must be ≥ 1"),
    ("legend", {"order": "2, 0"}, "order must be the entries' indices"),
])
def test_out_of_range_values_are_refused(kind, props, why):
    assert any(why in p for p in P.validate(kind, props))


def test_style_json_is_schema_3_only_while_it_shapes_and_refuses_bad_ratios(tmp_path):
    path = tmp_path / "style.json"
    S.update_style(path, "main", {"w_mm": 40})
    assert json.loads(read(path))["schema"] == 3  # 0.4–0.17 report w_mm invalid and draw unshaped: refused
    S.update_style(path, "main", {"w_mm": None, "facecolor": "#eeeeee"})
    assert json.loads(read(path))["schema"] == 1
    S.update_panel_style(path, {"layout": {"width_ratios": [2, 1]}})
    assert json.loads(read(path))["schema"] == 3
    S.update_panel_style(path, {"layout": {"width_ratios": None, "pad_mm": 1}})
    assert json.loads(read(path))["schema"] == 2
    for bad in ([], [1, 0], [1, float("inf")], "2,1", [1] * 65):
        with pytest.raises(SpecError, match="width_ratios"):
            S.update_panel_style(path, {"layout": {"width_ratios": bad}})


# ----------------------------------------------------------------------------- w_mm / h_mm


def test_an_axes_is_re_boxed_from_its_top_left_and_nothing_in_it_is_scaled(shapes):
    assert build(shapes).ok
    before = _frames(shapes, "solo")["main"]
    texts_before = {n: p["props"]["fontsize"] for n, p in _man(shapes, "solo")["parts"].items()
                    if p.get("kind") == "text" and p.get("props", {}).get("fontsize")}
    _style(shapes, "solo", main={"w_mm": 60, "h_mm": 25})
    assert figure_status(shapes, "fig-1").panels[-1].state == "stale"  # style.json is in the fingerprint
    assert build(shapes).ok
    x0, y0, x1, y1 = _frames(shapes, "solo")["main"]
    assert (x0, y0) == pytest.approx(before[:2], abs=0.01)  # the top-left corner stays
    assert (x1 - x0, y1 - y0) == pytest.approx((60 * PT_PER_MM, 25 * PT_PER_MM), abs=0.01)
    man = _man(shapes, "solo")
    assert {n: man["parts"][n]["props"]["fontsize"] for n in texts_before} == texts_before
    xlabel = man["parts"]["main.xlabel"]["bbox"]
    assert xlabel[1] > y1  # the axis label follows the new bottom edge
    assert man["style"] == {"applied": ["main"], "detached": [], "invalid": []}


def test_a_re_box_combines_with_a_move_and_a_scale_about_the_new_frame(shapes):
    assert build(shapes).ok
    before = _frames(shapes, "solo")["main"]
    _style(shapes, "solo", main={"w_mm": 60, "dx_mm": 3, "dy_mm": -2, "scale": 0.5})
    assert build(shapes).ok
    m = _man(shapes, "solo")["parts"]["main"]
    frame = m["frame"]  # before the matrix: moved and re-boxed
    assert frame[0] == pytest.approx(before[0] + 3 * PT_PER_MM, abs=0.05)
    assert frame[1] == pytest.approx(before[1] - 2 * PT_PER_MM, abs=0.05)
    assert frame[2] - frame[0] == pytest.approx(60 * PT_PER_MM, abs=0.05)
    cx, cy = (frame[0] + frame[2]) / 2, (frame[1] + frame[3]) / 2
    a, b, c, d, e, f = m["own_matrix"]  # scaled about the re-boxed frame's centre: it stays put
    assert (a * cx + c * cy + e, b * cx + d * cy + f) == pytest.approx((cx, cy), abs=0.05)


# ----------------------------------------------------------------------------- ratios, limits, legend


def test_grid_ratios_lay_the_panel_out_as_the_script_passing_them_does(shapes):
    S.update_panel_style(shapes.panel_dir("fig-1", "sty") / "style.json", {"layout": {"width_ratios": [3, 1]}})
    assert build(shapes).ok
    assert set(_frames(shapes, "sty")) == {"left", "right"}  # found in the drawing: not equal by being empty
    assert _frames(shapes, "sty") == _frames(shapes, "ref-ratio")
    assert _frames(shapes, "sty") != _frames(shapes, "ref-lim")  # and a 1:1 grid draws otherwise
    assert _man(shapes, "sty")["axes"] == _man(shapes, "ref-ratio")["axes"]


def test_ratios_that_do_not_fit_one_grid_are_said_and_move_nothing(shapes):
    assert build(shapes).ok
    before = _frames(shapes, "sty")
    S.update_panel_style(shapes.panel_dir("fig-1", "sty") / "style.json", {"layout": {"width_ratios": [1, 2, 3],
                                                                                      "height_ratios": [1]}})
    assert build(shapes).ok
    warnings = _man(shapes, "sty")["warnings"]
    assert "style.json layout width_ratios had no effect: its grid has 2 columns; width_ratios lists 3" in warnings
    assert _frames(shapes, "sty") == before  # height_ratios [1] on one row is that row: no change


def test_limits_are_the_view_the_script_setting_them_draws(shapes):
    _style(shapes, "sty", left={"xmin": 0.5, "xmax": 1.5, "ymax": 4})
    assert build(shapes).ok
    sty, ref = _man(shapes, "sty"), _man(shapes, "ref-lim")
    drawn = lambda a: {k: v for k, v in a.items() if k != "script"}  # noqa: E731 — what the script set differs
    assert drawn(sty["axes"]["left"]) == drawn(ref["axes"]["left"])
    assert _texts(sty, "left.") == _texts(ref, "left.")
    # 0.24.0: the limits the script itself left, read before the override — the ones a run without it draws
    assert sty["axes"]["left"]["script"]["xlim"] == _man(shapes, "ref-ratio")["axes"]["right"]["xlim"]
    assert ref["axes"]["left"]["script"]["xlim"] == [0.5, 1.5]


def test_a_log_axis_refuses_a_limit_at_or_below_zero_and_keeps_it(shapes):
    write(shapes.figure_dir("fig-1") / "make.py", SHAPES.replace('ax.set_title("solo")', 'ax.set_yscale("log")'))
    path = _style(shapes, "solo", main={"ymin": 0})
    assert build(shapes).ok
    assert _man(shapes, "solo")["style"]["invalid"] == [
        {"part": "main", "prop": "ymin", "reason": "ymin must be positive on a log axis (got 0)"}]
    assert json.loads(read(path))["parts"]["main"] == {"ymin": 0}  # kept, never dropped


def test_shared_axes_given_two_limits_say_which_prints(shapes):
    write(shapes.figure_dir("fig-1") / "make.py", SHAPES.replace("f.subplots(1, 2, **kw)",
                                                                 "f.subplots(1, 2, sharex=True, **kw)"))
    _style(shapes, "sty", left={"xmax": 1.5}, right={"xmax": 1.8})
    assert build(shapes).ok
    man = _man(shapes, "sty")
    assert "left and right share their x axis and set xmax to 1.5 and 1.8: one limit prints for both (1.8, the one " \
           "applied last)" in man["warnings"]
    assert man["axes"]["left"]["xlim"][1] == man["axes"]["right"]["xlim"][1] == 1.8


def test_a_legend_reordered_in_columns_packs_as_matplotlib_packs_those_entries(shapes):
    _style(shapes, "sty", left__legend={"ncols": 2, "order": "2,0,1"})
    assert build(shapes).ok
    sty, ref = _man(shapes, "sty"), _man(shapes, "ref-legend")
    labels = {"one", "two", "three"}
    got, want = _texts(sty, "left.legend"), _texts(ref, "left.legend")
    assert labels <= set(got) and {k: got[k] for k in labels} == {k: want[k] for k in labels}
    assert sty["parts"]["left.legend"]["bbox"] == ref["parts"]["left.legend"]["bbox"]


def test_a_legend_order_that_no_longer_fits_its_entries_is_reported_and_kept(shapes):
    assert build(shapes).ok
    script_order = _texts(_man(shapes, "sty"), "left.legend")
    path = _style(shapes, "sty", left__legend={"order": "1,0"})
    assert build(shapes).ok
    man = _man(shapes, "sty")
    assert man["style"]["invalid"] == [
        {"part": "left.legend", "prop": "order",
         "reason": "order must list each of the legend's 3 entries once, 0 to 2 (got '1,0')"}]
    assert json.loads(read(path))["parts"]["left.legend"] == {"order": "1,0"}
    assert _texts(man, "left.legend") == script_order  # drawn in the script's order, never part-applied
    # 0.24.0: the script's own entries, in its order, by label: a GUI sees there are 3, not the 2 it ordered
    assert man["parts"]["left.legend"]["script"] == {"entries": [
        {"label": "one", "part": "left.legend.one"}, {"label": "two", "part": "left.legend.two"},
        {"label": "three", "part": "left.legend.three"}]}


def test_a_reordered_relabelled_legend_reports_the_scripts_entries_in_the_scripts_order(shapes):
    _style(shapes, "sty", left__legend={"order": "2,0,1"}, left__legend__two={"text": "deux"})
    assert build(shapes).ok
    entries = _man(shapes, "sty")["parts"]["left.legend"]["script"]["entries"]
    assert [e["label"] for e in entries] == ["one", "two", "three"]  # the script's labels, as it made them
    assert [e["part"] for e in entries] == ["left.legend.one", "left.legend.two", "left.legend.three"]


def test_a_styled_panel_built_by_idofig_equals_a_direct_run_byte_for_byte(shapes):
    _style(shapes, "sty", left={"w_mm": 70, "xmin": 0.2}, left__legend={"ncols": 3, "order": "1,2,0"})
    S.update_panel_style(shapes.panel_dir("fig-1", "sty") / "style.json", {"layout": {"width_ratios": [2, 1]}})
    assert build(shapes).ok
    d = shapes.figure_dir("fig-1")
    built = {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}
    env = {k: v for k, v in os.environ.items() if k != "MPLBACKEND"}
    subprocess.run([sys.executable, "figures/fig-1/make.py"], cwd=shapes.root, check=True, env=env)
    assert {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()} == built


def test_a_resized_axes_grows_its_piece_from_the_piece_corner(shapes):
    assert build(shapes).ok
    srv = Server(shapes, out=io.StringIO())
    srv.dispatch({"jsonrpc": "2.0", "id": 1, "method": "update_figure",
                  "params": {"figure": "fig-1", "ops": [{"op": "explode", "panel": "solo"}]}})
    box = lambda: {p["id"]: p["box_mm"] for p in compose(shapes, "fig-1", write=False).pieces}["solo.main"]  # noqa: E731
    before = box()
    w0 = (_frames(shapes, "solo")["main"][2] - _frames(shapes, "solo")["main"][0]) / PT_PER_MM
    # A canvas resizing the piece writes its part's w_mm (narrower: wider would pass the panel's edge,
    # where a piece's margin is cut, SPEC.md Pieces)
    _style(shapes, "solo", main={"w_mm": w0 - 10})
    assert build(shapes).ok
    after = box()
    assert after[:2] == pytest.approx(before[:2], abs=0.01)  # its corner stays: the piece does not jump
    assert after[2] - before[2] == pytest.approx(-10, abs=0.3)  # 0.3 mm: the last tick label may move its edge


# ----------------------------------------------------------------------------- the ellipse annotation


def test_an_ellipse_is_inscribed_in_the_box_its_anchors_span(shapes):
    S.update_figure(shapes.figure_json("fig-1"), [{"op": "annotation.add", "annotation": {
        "id": "ring", "type": "ellipse", "from": {"x": 30, "y": 20}, "to": {"x": 10, "y": 10},
        "style": {"color": "#cc0000", "width_pt": 1, "fill": "none"}}}])
    svg = compose(shapes, "fig-1", write=False).svg
    m = re.search(r'<ellipse id="ring" data-idofig-annotation="ellipse" cx="([\d.]+)" cy="([\d.]+)" '
                  r'rx="([\d.]+)" ry="([\d.]+)"', svg)
    assert [float(v) for v in m.groups()] == pytest.approx([20 * PT_PER_MM, 15 * PT_PER_MM, 10 * PT_PER_MM,
                                                            5 * PT_PER_MM], abs=0.01)
    with pytest.raises(SpecError, match="via is only for an arrow or a line"):
        S.update_figure(shapes.figure_json("fig-1"), [{"op": "annotation.update", "id": "ring",
                                                       "patch": {"via": [{"x": 1, "y": 1}]}}])


def test_columns_on_an_empty_legend_change_nothing_and_fail_nothing(shapes):
    write(shapes.figure_dir("fig-1") / "make.py", SHAPES.replace('ax.set_title("solo")', 'ax.legend(handles=[])'))
    _style(shapes, "solo", main__legend={"ncols": 2})
    assert build(shapes).ok
    assert _man(shapes, "solo")["style"]["invalid"] == []


# ----------------------------------------------------------------------------- 0.20.0: review of E3
# What follows a re-box, an aspect-locked re-box, and limits that do not fit. Each failed on 0.19.0.

BOXES = '''
import numpy as np
import idofig as idf

p = idf.panels("img", "ins", "cb", "lim")
ax = p["img"].subplots()
idf.name(ax, "main")
ax.imshow(np.arange(16).reshape(4, 4))
ax = p["ins"].subplots()
idf.name(ax, "main")
ax.plot([0, 1], [0, 1])
inset = ax.inset_axes([0.6, 0.1, 0.3, 0.3])
idf.name(inset, "inset")
inset.plot([0, 1], [1, 0])
ax = p["cb"].subplots()
idf.name(ax, "main")
idf.colorbar(ax.pcolormesh(np.arange(16).reshape(4, 4)), ax=ax, name="bar")
ax = p["lim"].subplots()
idf.name(ax, "main")
ax.plot([0, 1, 2], [1, 3, 2])
ax.invert_xaxis()
idf.save(p)
'''


@pytest.fixture
def boxes(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    write(root / "idofig.toml", 'journal = "nature"\n')
    names = ("img", "ins", "cb", "lim")
    fig = {"schema": 2, "id": "fig-1", "width": {"preset": "double"},
           "producers": [{"id": "make", "run": ["python", "figures/fig-1/make.py"], "panels": list(names)}],
           "panels": [{"id": n, "place": {"x": 0, "y": 70 * i, "w": 80, "h": 60}} for i, n in enumerate(names)],
           "annotations": []}
    write(root / "figures" / "fig-1" / "figure.json", json.dumps(fig, indent=2) + "\n")
    write(root / "figures" / "fig-1" / "make.py", BOXES)
    monkeypatch.chdir(root)
    return find_project(root)


def test_an_image_axes_re_boxed_fits_its_aspect_from_its_top_left_and_says_so(boxes):
    assert build(boxes).ok
    x0, y0, _, _ = _frames(boxes, "img")["main"]
    _style(boxes, "img", main={"w_mm": 60, "h_mm": 20})
    assert build(boxes).ok
    got = _frames(boxes, "img")["main"]
    # The image is 4 × 4 at an equal aspect: the largest such box inside 60 × 20 mm is 20 × 20. 0.19
    # asked for 60 × 20 and matplotlib drew 20 × 20 centred, 20 mm right of the corner.
    assert got == pytest.approx((x0, y0, x0 + 20 * PT_PER_MM, y0 + 20 * PT_PER_MM), abs=0.01)
    assert any(w.startswith("main: w_mm × h_mm 60.00 × 20.00 drawn 20.00 × 20.00 mm") for w in _man(boxes, "img")["warnings"])
    _style(boxes, "img", main={"w_mm": 30, "h_mm": None})  # one alone: the other follows the aspect
    assert build(boxes).ok
    assert _frames(boxes, "img")["main"] == pytest.approx((x0, y0, x0 + 30 * PT_PER_MM, y0 + 30 * PT_PER_MM), abs=0.01)
    assert not any("drawn" in w for w in _man(boxes, "img")["warnings"])


def test_a_moved_inset_keeps_its_place_and_proportion_in_its_re_boxed_host(boxes):
    _style(boxes, "ins", main={"w_mm": 40, "h_mm": 30})
    assert build(boxes).ok
    ref = _frames(boxes, "ins", ("inset",))["inset"]  # unmoved: matplotlib's own locator places it
    _style(boxes, "ins", inset={"dx_mm": 1})  # moved: off its locator, 0.19 left it at its old place
    assert build(boxes).ok
    got = _frames(boxes, "ins", ("inset",))["inset"]
    assert got == pytest.approx((ref[0] + PT_PER_MM, ref[1], ref[2] + PT_PER_MM, ref[3]), abs=0.01)


def test_a_colorbar_follows_its_re_boxed_axes_with_its_gap_and_length(boxes):
    assert build(boxes).ok
    names = ("main", "cbar.bar")
    m0, c0 = (_frames(boxes, "cb", names)[n] for n in names)
    _style(boxes, "cb", main={"w_mm": 40, "h_mm": 30})
    assert build(boxes).ok
    m1, c1 = (_frames(boxes, "cb", names)[n] for n in names)
    assert (m1[2] - m1[0], m1[3] - m1[1]) == pytest.approx((40 * PT_PER_MM, 30 * PT_PER_MM), abs=0.01)
    assert c1[0] - m1[2] == pytest.approx(c0[0] - m0[2], abs=0.01)  # its gap (0.19: overlapped, or left behind)
    assert (c1[1], c1[3]) == pytest.approx((m1[1], m1[3]), abs=0.01)  # as long as the axes' side, as it was
    assert (c0[1], c0[3]) == pytest.approx((m0[1], m0[3]), abs=0.01)
    # matplotlib draws a colorbar `aspect` (20, Figure.colorbar's default) times as long as thick
    for c in (c0, c1):
        assert (c[3] - c[1]) / (c[2] - c[0]) == pytest.approx(20, abs=0.01)


def test_limits_that_cross_are_refused_or_reported_and_an_inverted_axis_keeps_its_direction(boxes):
    import matplotlib.pyplot as plt

    path = boxes.panel_dir("fig-1", "lim") / "style.json"
    with pytest.raises(SpecError, match=r"xmin \(2\) must be below xmax \(1\)"):
        S.update_style(path, "main", {"xmin": 2, "xmax": 1})  # 0.19 inverted the axis without a word
    _style(boxes, "lim", main={"ymin": 5})  # past the script's ymax (3.1): reported, not applied
    assert build(boxes).ok
    man = _man(boxes, "lim")
    assert [i["prop"] for i in man["style"]["invalid"]] == ["ymin"] and "set ymax too" in man["style"]["invalid"][0]["reason"]
    ylim = man["axes"]["main"]["ylim"]
    assert ylim[0] < ylim[1] < 5
    # xmin is the lowest value shown, on the side the script's inverted axis puts it (the right);
    # the expectation is matplotlib's own `set_xlim(right=…)` on the same drawing.
    _style(boxes, "lim", main={"ymin": None, "xmin": 0.5})
    assert build(boxes).ok
    f, ax = plt.subplots()
    ax.plot([0, 1, 2], [1, 3, 2])
    ax.invert_xaxis()
    ax.set_xlim(right=0.5)
    want = ax.get_xlim()
    plt.close(f)
    assert _man(boxes, "lim")["axes"]["main"]["xlim"] == pytest.approx(want, abs=1e-3)


def test_the_scripts_own_limits_and_frame_are_reported_before_the_overrides(boxes):
    """0.24.0: a GUI's placeholder for an unset key is the script's value; 0.23 reported only what was drawn
    after the overrides, so once xmin was set the script's xmin was lost. The expectations are matplotlib's
    own limits for the same drawing, and the frame panel.svg drew without the override."""
    import matplotlib.pyplot as plt

    assert build(boxes).ok
    f, ax = plt.subplots()
    ax.plot([0, 1, 2], [1, 3, 2])
    ax.invert_xaxis()
    want = [list(ax.get_xlim()), list(ax.get_ylim())]
    plt.close(f)
    x0, y0, x1, y1 = _frames(boxes, "ins")["main"]
    _style(boxes, "lim", main={"xmin": 0.5, "ymax": 2.5})
    _style(boxes, "ins", main={"w_mm": 40, "h_mm": 30})
    assert build(boxes).ok
    lim = _man(boxes, "lim")["axes"]["main"]
    assert [lim["script"]["xlim"], lim["script"]["ylim"]] == [pytest.approx(v, abs=1e-9) for v in want]
    assert lim["script"]["xlim"][0] > lim["script"]["xlim"][1]  # inverted, as the script left it
    assert lim["xlim"][1] == 0.5 and lim["ylim"][1] == 2.5  # xmin on the inverted axis' right end
    ins = _man(boxes, "ins")["axes"]["main"]
    assert ins["script"]["frame_mm"] == pytest.approx([(x1 - x0) / PT_PER_MM, (y1 - y0) / PT_PER_MM], abs=0.002)
    assert "frame" not in ins and [ins["bbox"][2] - ins["bbox"][0], ins["bbox"][3] - ins["bbox"][1]] == \
        pytest.approx([40 * PT_PER_MM, 30 * PT_PER_MM], abs=0.01)
    inset = _man(boxes, "ins")["axes"]["inset"]  # no w_mm of its own: its frame as drawn
    assert inset["script"]["frame_mm"] == pytest.approx(
        [(inset["bbox"][2] - inset["bbox"][0]) / PT_PER_MM, (inset["bbox"][3] - inset["bbox"][1]) / PT_PER_MM], abs=0.002)


GRIDS = '''
import numpy as np
import idofig as idf

p = idf.panels("mix", "nest")
left, right = p["mix"].subplots(1, 2)
idf.name(left, "left")
idf.name(right, "right")
idf.colorbar(left.pcolormesh(np.arange(4).reshape(2, 2)), ax=left, name="bar")
idf.name(left.twinx(), "twin")
idf.name(right.inset_axes([0.6, 0.6, 0.3, 0.3]), "zoom")
right.plot([0, 1], [0, 1])
outer = p["nest"].add_gridspec(1, 2)
idf.name(p["nest"].add_subplot(outer[0]), "a")
for i, spec in enumerate(outer[1].subgridspec(2, 1)):
    idf.name(p["nest"].add_subplot(spec), f"b{i}")
hand = idf.panel("hand", layout=None)
idf.name(idf.axes_mm(hand, 12, 10, 50, 40), "main")
idf.save(p, hand)
'''


@pytest.fixture
def grids(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    write(root / "idofig.toml", 'journal = "nature"\n')
    names = ("mix", "nest", "hand")
    fig = {"schema": 2, "id": "fig-1", "width": {"preset": "double"},
           "producers": [{"id": "make", "run": ["python", "figures/fig-1/make.py"], "panels": list(names)}],
           "panels": [{"id": n, "place": {"x": 0, "y": 70 * i, "w": 120, "h": 60}} for i, n in enumerate(names)],
           "annotations": []}
    write(root / "figures" / "fig-1" / "figure.json", json.dumps(fig, indent=2) + "\n")
    write(root / "figures" / "fig-1" / "make.py", GRIDS)
    monkeypatch.chdir(root)
    return find_project(root)


def test_the_manifest_says_whether_the_grid_keys_apply_and_reads_the_grid_never_infers_it(grids):
    """0.24.0: a GUI inferred columns from axes boxes — a colorbar, an inset or a twin counted as a column
    wrote the wrong number of ratios — and learnt only after writing a ratio that a panel had no one grid.
    The expectations are the script's: subplots(1, 2) beside a colorbar, a twin and an inset; a nested
    subgridspec; an axes placed in millimetres with no layout engine."""
    S.update_panel_style(grids.panel_dir("fig-1", "mix") / "style.json", {"layout": {"width_ratios": [2, 1]}})
    S.update_panel_style(grids.panel_dir("fig-1", "hand") / "style.json", {"layout": {"width_ratios": [2, 1]}})
    assert build(grids).ok
    mix = _man(grids, "mix")
    assert mix["grid"] == {"applies": True, "nrows": 1, "ncols": 2, "width_ratios": [2.0, 1.0], "height_ratios": [1.0],
                           "cells": {"left": {"rows": [0, 1], "cols": [0, 1]}, "right": {"rows": [0, 1], "cols": [1, 2]}},
                           "outside": {"cbar.bar": "colorbar", "twin": "twin", "zoom": "inset"}}
    assert not any("width_ratios" in w for w in mix["warnings"])
    assert _man(grids, "nest")["grid"]["applies"] is False and _man(grids, "nest")["grid"]["code"] == "nested"
    hand = _man(grids, "hand")
    assert hand["grid"]["applies"] is False and hand["grid"]["code"] == "no-layout-engine"
    # a key written where it does not apply is still said, as before, and kept
    assert any(w.startswith("style.json layout had no effect: this panel has no constrained layout engine")
               for w in hand["warnings"])


def test_reshaped_boxes_built_by_idofig_equal_a_direct_run_byte_for_byte(boxes):
    _style(boxes, "img", main={"w_mm": 60, "h_mm": 20})
    _style(boxes, "ins", main={"w_mm": 40, "h_mm": 30}, inset={"dx_mm": 1})
    _style(boxes, "cb", main={"w_mm": 40})
    _style(boxes, "lim", main={"xmin": 0.5, "ymin": 9})
    assert build(boxes).ok
    d = boxes.figure_dir("fig-1")
    built = {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}
    env = {k: v for k, v in os.environ.items() if k != "MPLBACKEND"}
    subprocess.run([sys.executable, "figures/fig-1/make.py"], cwd=boxes.root, check=True, env=env)
    assert {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()} == built


def test_a_style_json_using_a_newer_key_under_an_older_schema_is_refused_naming_the_fix(tmp_path):
    path = tmp_path / "style.json"
    path.write_text(json.dumps({"schema": 1, "parts": {"main": {"w_mm": 40}, "main.legend": {"ncols": 2}}}))
    with pytest.raises(SpecError, match=r'schema is 1, but the file uses a key of schema 3 \(main.legend.ncols, '
                                        r'main.w_mm\): set "schema": 3'):
        S.load_style(path)  # 0.19 read it, and 0.4–0.17 drew it unshaped, fresh
    path.write_text(json.dumps({"schema": 1, "trim": True, "parts": {}}))
    assert any('set "schema": 2' in x for x in S.validate_style(json.loads(read(path))))


PICTURE = '''
import numpy as np
import idofig as idf

p = idf.panels("pic")
idf.image(p["pic"], np.linspace(0, 1, 200).reshape(10, 20), 5, 5, 40, 40, name="brain", cmap="gray")
idf.save(p)
'''


def _picture(project):
    """The <image> as panel.svg draws it: (x, y, w, h) in pt, from its pixel size and its matrix."""
    svg = read(project.panel_dir("fig-1", "pic") / "panel.svg")
    m = re.search(r'<image\b[^>]*?width="([\d.]+)" height="([\d.]+)" transform="matrix\(([^)]*)\)"', svg)
    a, _, _, d, e, f = (float(v) for v in m.group(3).split())
    return e, f, float(m.group(1)) * a, float(m.group(2)) * d


def test_a_picture_re_boxed_keeps_its_aspect_from_its_top_left(tmp_path, monkeypatch):
    """`idofig.image` draws with aspect="auto" to fill its box: re-boxed to 30 × 30 mm, 0.20 drew the
    20 × 10 px picture 30 × 30 mm, stretched. The expectation is the array's own 2:1 shape."""
    root = tmp_path / "proj"
    write(root / "idofig.toml", 'journal = "nature"\n')
    write(root / "figures" / "fig-1" / "figure.json", json.dumps({
        "schema": 2, "id": "fig-1", "width": {"preset": "double"},
        "producers": [{"id": "make", "run": ["python", "figures/fig-1/make.py"], "panels": ["pic"]}],
        "panels": [{"id": "pic", "place": {"x": 0, "y": 0, "w": 50, "h": 50}}], "annotations": []}))
    write(root / "figures" / "fig-1" / "make.py", PICTURE)
    monkeypatch.chdir(root)
    project = find_project(root)
    assert build(project).ok
    x0, y0, w0, h0 = _picture(project)
    assert w0 == pytest.approx(2 * h0, abs=0.01)
    _style(project, "pic", brain={"w_mm": 30, "h_mm": 30})
    assert build(project).ok
    assert _picture(project) == pytest.approx((x0, y0, 30 * PT_PER_MM, 15 * PT_PER_MM), abs=0.01)
    assert any(w.startswith("brain: w_mm × h_mm 30.00 × 30.00 drawn 30.00 × 15.00 mm") for w in _man(project, "pic")["warnings"])


# ----------------------------------------------------------------------------- 0.22.0: review of 45196ae
# What does not follow a re-box is said; twins re-box as one frame. Each failed on 0.21.0 (13c1a9e).

FOLLOW = '''
import numpy as np
import idofig as idf
from mpl_toolkits.axes_grid1.inset_locator import inset_axes

p = idf.panels("twin", "shared", "nest")
ax = p["twin"].subplots()
idf.name(ax, "main")
ax.plot([0, 1], [0, 1])
idf.name(ax.twinx(), "right").plot([0, 1], [5, 3], color="#D55E00")
a, b = p["shared"].subplots(1, 2)
idf.name(a, "left")
idf.name(b, "other")
m = a.pcolormesh(np.arange(16).reshape(4, 4))
b.pcolormesh(np.arange(16).reshape(4, 4))
idf.colorbar(m, ax=[a, b], name="both")
ax = p["nest"].subplots()
idf.name(ax, "main")
ax.plot([0, 1], [0, 1])
mid = inset_axes(ax, width=1.0, height=0.7, loc="upper right")  # inches: a size of its own
idf.name(mid, "mid")
inner = mid.inset_axes([0.1, 0.1, 0.4, 0.4])
idf.name(inner, "inner")
idf.save(p)
'''


@pytest.fixture
def follow(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    write(root / "idofig.toml", 'journal = "nature"\n')
    names = ("twin", "shared", "nest")
    write(root / "figures" / "fig-1" / "figure.json", json.dumps({
        "schema": 2, "id": "fig-1", "width": {"preset": "double"},
        "producers": [{"id": "make", "run": ["python", "figures/fig-1/make.py"], "panels": list(names)}],
        "panels": [{"id": n, "place": {"x": 0, "y": 70 * i, "w": 90, "h": 60}} for i, n in enumerate(names)],
        "annotations": []}))
    write(root / "figures" / "fig-1" / "make.py", FOLLOW)
    monkeypatch.chdir(root)
    return find_project(root)


def test_a_re_box_of_either_twin_re_boxes_their_one_frame_and_a_conflict_is_said(follow):
    assert build(follow).ok
    x0, y0, x1, y1 = _frames(follow, "twin")["main"]
    # w_mm on the second twin only: 0.21 moved the group with the first and dropped it without a word
    _style(follow, "twin", main={"dx_mm": 2}, right={"w_mm": 40})
    assert build(follow).ok
    got = _frames(follow, "twin")["main"]
    assert got == pytest.approx((x0 + 2 * PT_PER_MM, y0, x0 + 2 * PT_PER_MM + 40 * PT_PER_MM, y1), abs=0.01)
    assert not any("twins" in w for w in _man(follow, "twin")["warnings"])
    _style(follow, "twin", main={"w_mm": 30})  # both set it: the first twin's applies, and it is said
    assert build(follow).ok
    assert _frames(follow, "twin")["main"][2] - _frames(follow, "twin")["main"][0] == pytest.approx(30 * PT_PER_MM, abs=0.01)
    assert any(w.startswith("main and right are twins and share one frame, but set w_mm to 30 and 40: 30 (main's)")
               for w in _man(follow, "twin")["warnings"])


def test_a_colorbar_shared_by_a_re_boxed_axes_is_said_not_to_follow(follow):
    _style(follow, "shared", left={"w_mm": 20})
    assert build(follow).ok
    assert any(w.startswith("cbar.both is shared by left, other, so it does not follow left's w_mm/h_mm")
               for w in _man(follow, "shared")["warnings"])


def test_an_inset_in_an_inset_of_its_own_size_is_said_to_be_placed_against_a_frame_that_may_move(follow):
    _style(follow, "nest", main={"w_mm": 40}, inner={"dx_mm": 1})
    assert build(follow).ok
    assert any(w.startswith("inner is placed in mid's frame") and "keeps its own locator" in w
               for w in _man(follow, "nest")["warnings"])
    _style(follow, "nest", main={"w_mm": None})  # nothing around it changed: nothing to say
    assert build(follow).ok
    assert not any("keeps its own locator" in w for w in _man(follow, "nest")["warnings"])


def test_an_explicit_zero_on_one_twin_is_a_value_and_a_disagreement_is_said(follow):
    """0.23.0 (review of d009495): `dx_mm: 0` on main and 5 on its twin merged to 5 with no warning —
    zeros were filtered out. An explicit 0 says "this frame stays": the twins disagree, the first twin's
    value applies (as for any disagreement), and it is said."""
    assert build(follow).ok
    x0 = _frames(follow, "twin")["main"][0]
    _style(follow, "twin", main={"dx_mm": 0}, right={"dx_mm": 5})
    assert build(follow).ok
    assert _frames(follow, "twin")["main"][0] == pytest.approx(x0, abs=0.01)
    assert any(w.startswith("main and right are twins and share one frame, but set dx_mm to 0 and 5: 0 (main's)")
               for w in _man(follow, "twin")["warnings"]), _man(follow, "twin")["warnings"]
