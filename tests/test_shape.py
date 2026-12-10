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


def _frames(project, pid):
    """Each named axes' background rectangle in panel.svg, (x0, y0, x1, y1) in pt: read from the
    drawing, not from the manifest idofig writes."""
    svg = read(project.panel_dir("fig-1", pid) / "panel.svg")
    out = {}
    for name in ("left", "right", "main"):
        m = re.search(rf'<g id="{name}"[^>]*>\s*<g id="[^"]*"[^>]*>\s*<path d="M ([\d.]+) ([\d.]+) \s*L ([\d.]+) '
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
    assert sty["axes"]["left"] == ref["axes"]["left"]
    assert _texts(sty, "left.") == _texts(ref, "left.")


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
    path = _style(shapes, "sty", left__legend={"order": "1,0"})
    assert build(shapes).ok
    assert _man(shapes, "sty")["style"]["invalid"] == [
        {"part": "left.legend", "prop": "order",
         "reason": "order must list each of the legend's 3 entries once, 0 to 2 (got '1,0')"}]
    assert json.loads(read(path))["parts"]["left.legend"] == {"order": "1,0"}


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
