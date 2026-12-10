"""Pieces and hidden panels (0.17.0, SPEC.md *Pieces*): a panel entry that shows one named part of
another panel's drawing, `explode`/`implode`, letters and anchors through a piece, checks read where a
part prints, detach and re-attach, and a piece carried to another figure with its source.

Where the expected values come from, never compose agreeing with itself:
* "looks the same" is read from figure.svg by a transform walker written here (it follows <use> and
  clip paths as SVG does), against the part boxes the producer's own save measured (manifest.json),
  and, where `rsvg-convert` is installed, from rendered pixels: an independent renderer;
* explode then implode must give back figure.json and figure.svg byte for byte;
* a moved piece must move an anchored annotation by exactly the distance the edit asked;
* a transferred figure built by `idofig build` must equal a direct `python <script>` run of it.

Reproduce: `.venv/bin/python -m pytest tests/test_pieces.py`. Written 2026-12-09.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from idofig import spec as S
from idofig import transfer as T
from idofig.build import build, check, figure_status
from idofig.compose import compose
from idofig.errors import IdofigError, SpecError
from idofig.project import find_project
from idofig.serve import Server
from idofig.units import PT_PER_MM

from conftest import read, write

# Two axes, a colorbar and a figure legend and title in one panel: the multi-axes panel E2 pulls apart.
GRID = '''
import json
from pathlib import Path
import idofig as idf

names = json.loads(Path("data/names.json").read_text())
p = idf.panels("grid")
f = p["grid"]
ax1, ax2 = f.subplots(1, 2)
idf.name(ax1, names["left"])
idf.name(ax2, "right")
ax1.plot([0, 1, 2], [1, 2, 1.5], color="#0072B2", label="one")
ax1.set_xlabel("time")
ax1.set_ylabel("value")
ax1.set_title("left")
im = ax2.imshow([[0, 1], [2, 3]], cmap="viridis")
ax2.set_title("right")
ax2.set_xlabel("x")
idf.colorbar(im, ax=ax2, name="heat")
f.legend(loc="lower left")
f.suptitle("A grid")
idf.save(p)
'''
XLINK = "{http://www.w3.org/1999/xlink}href"


@pytest.fixture
def grid(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    write(root / "idofig.toml", 'journal = "nature"\n')
    write(root / "data" / "names.json", json.dumps({"left": "left"}))
    fig = {"schema": 2, "id": "fig-1", "width": {"preset": "double"},
           "producers": [{"id": "make", "run": ["python", "figures/fig-1/make.py"], "inputs": ["data/names.json"],
                          "panels": ["grid"]}],
           "panels": [{"id": "grid", "letter": "a", "place": {"x": 10, "y": 5, "w": 150, "h": 60}}],
           "annotations": []}
    write(root / "figures" / "fig-1" / "figure.json", json.dumps(fig, indent=2) + "\n")
    write(root / "figures" / "fig-1" / "make.py", GRID)
    monkeypatch.chdir(root)
    project = find_project(root)
    assert build(project).ok
    return project


def _doc(project, fid="fig-1"):
    return json.loads(read(project.figure_json(fid)))


def _manifest(project, pid="grid", fid="fig-1"):
    return json.loads(read(project.panel_dir(fid, pid) / "manifest.json"))


def _rpc(srv, method, **params):
    srv.out = io.StringIO()
    srv.dispatch({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    return json.loads(srv.out.getvalue().splitlines()[-1])


def _edit(project, *ops):
    """update_figure through the server, as an editor sends it (it reads manifests for explode)."""
    reply = _rpc(Server(project, out=io.StringIO()), "update_figure", figure="fig-1", ops=list(ops))
    if "error" in reply:
        raise AssertionError(reply["error"])
    return reply["result"]


# ----------------------------------------------------------------------------- an SVG reader


def _parse_transform(text):
    """The affine matrix [a, b, c, d, e, f] of an SVG transform attribute (translate, scale, matrix)."""
    m = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    for kind, args in re.findall(r"(\w+)\s*\(([^)]*)\)", text or ""):
        v = [float(x) for x in re.split(r"[\s,]+", args.strip()) if x]
        if kind == "translate":
            n = [1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0]
        elif kind == "scale":
            n = [v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0]
        elif kind == "matrix":
            n = v
        elif kind == "rotate":
            import math

            r = math.radians(v[0])
            cx, cy = (v[1], v[2]) if len(v) == 3 else (0, 0)
            n = _mul(_mul([1, 0, 0, 1, cx, cy], [math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0, 0]),
                     [1, 0, 0, 1, -cx, -cy])
        else:
            raise AssertionError(f"transform {kind} not read here")
        m = _mul(m, n)
    return m


def _mul(m, n):
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return [a * a2 + c * b2, b * a2 + d * b2, a * c2 + c * d2, b * c2 + d * d2, a * e2 + c * f2 + e, b * e2 + d * f2 + f]


def _apply(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def _rendered(svg_text):
    """Every element id as SVG renders it: {id: [(matrix to the figure, clip rects in the figure)]},
    one entry per place it is drawn (an element in <defs> is drawn only through each <use> of it)."""
    root = ET.fromstring(svg_text.encode("utf-8"))
    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    out: dict[str, list] = {}

    def clips_of(el, m):
        ref = el.get("clip-path")
        if not ref:
            return []
        rect = by_id[ref[5:-1]].find("{http://www.w3.org/2000/svg}rect")
        if rect is None:
            return []
        x, y, w, h = (float(rect.get(k, 0)) for k in ("x", "y", "width", "height"))
        (x0, y0), (x1, y1) = _apply(m, x, y), _apply(m, x + w, y + h)
        return [(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))]

    def walk(el, m, clips):
        tag = el.tag.split("}")[-1]
        if tag in {"defs", "clipPath", "style"}:
            return
        m = _mul(m, _parse_transform(el.get("transform")))
        clips = clips + clips_of(el, m)
        if el.get("id"):
            out.setdefault(el.get("id"), []).append((m, clips))
        if tag == "use":
            walk(by_id[el.get(XLINK)[1:]], m, clips)
        for child in el:
            walk(child, m, clips)

    walk(root, [1, 0, 0, 1, 0, 0], [])
    return out


def _inside(box, clips, tol=0.01):
    return all(box[0] >= c[0] - tol and box[1] >= c[1] - tol and box[2] <= c[2] + tol and box[3] <= c[3] + tol
               for c in clips)


def _ink_in_place(man, place, before_svg, after_svg):
    """Every part the producer measured as drawn is rendered by some piece with the very matrix it had
    before, and is not cut by that piece's clip: so its ink is where it was, whole. Returns how many
    parts it checked."""
    before, after = _rendered(before_svg), _rendered(after_svg)
    ox, oy = place["x"] * PT_PER_MM, place["y"] * PT_PER_MM
    checked = 0
    for name, part in man["parts"].items():
        key = f"grid::{name}"
        if not part.get("bbox") or key not in before or (part.get("role") == "background" and "parent" not in part):
            continue
        (m0, _), = before[key]
        b = part["bbox"]
        box = (b[0] + ox, b[1] + oy, b[2] + ox, b[3] + oy)
        assert any(max(abs(u - v) for u, v in zip(m0, m)) < 0.01 and _inside(box, clips)
                   for m, clips in after.get(key, [])), name  # 0.01 pt: µm rounding of each place
        checked += 1
    return checked


# ----------------------------------------------------------------------------- figure.json


def test_figure_json_refuses_a_malformed_piece_or_hidden():
    doc = S.new_figure("f")
    doc["producers"] = [{"id": "p", "run": ["python", "x.py"], "panels": ["src"]}]
    doc["panels"] = [{"id": "src", "place": {"x": 0, "y": 0, "w": 50, "h": 40}},
                     {"id": "img", "image": "x.png", "place": {"x": 0, "y": 0, "w": 5, "h": 5}},
                     {"id": "pc", "piece": {"of": "src", "part": "main"}, "place": {"x": 1, "y": 2}}]
    assert S.validate_figure(doc) == [] and S.figure_schema(doc) == 6
    gone = json.loads(json.dumps(doc))
    gone["panels"][2]["piece"]["of"] = "nope"  # a source removed by hand: detached at compose, not invalid
    assert S.validate_figure(gone) == []
    cases = [
        ({"place": {"x": 1, "y": 2, "w": 3, "h": 4}}, "a piece is as large as its part"),
        ({"piece": {"of": "src"}}, "piece must be {of, part, pad_mm?}"),
        ({"piece": {"of": "src", "part": "main", "pad_mm": 21}}, "pad_mm must be ≤ 20"),
        ({"piece": {"of": "img", "part": "main"}}, "which is an image panel"),
        ({"piece": {"of": "pc", "part": "main"}}, "shows a part of itself"),
        ({"hidden": True}, "hidden is for a drawn panel"),
        ({"draws": "x"}, "draws is not for a piece"),
    ]
    for patch, message in cases:
        bad = json.loads(json.dumps(doc))
        bad["panels"][2].update(patch)
        assert any(message in p for p in S.validate_figure(bad)), (patch, S.validate_figure(bad))
    bad = json.loads(json.dumps(doc))
    bad["producers"][0]["panels"].append("pc")
    assert any("which is a piece" in p for p in S.validate_figure(bad))
    bad = json.loads(json.dumps(doc))
    bad["panels"][0]["hidden"] = "yes"
    assert any("hidden must be true or false" in p for p in S.validate_figure(bad))


# ----------------------------------------------------------------------------- explode / implode


def test_explode_cuts_every_top_level_part_and_the_figure_looks_the_same(grid):
    before_svg = read(project_svg := grid.figure_dir("fig-1") / "figure.svg")
    before_doc = read(grid.figure_json("fig-1"))
    man = _manifest(grid)
    res = _edit(grid, {"op": "explode", "panel": "grid"})
    doc = res["doc"]
    assert doc["schema"] == 6 and S.panel_entry(doc, "grid")["hidden"] is True
    made = {pn["piece"]["part"]: pn for pn in doc["panels"] if "piece" in pn}
    # one per axes, the colorbar, the figure legend and the suptitle; the figure's background is not ink
    assert set(made) == {"left", "right", "cbar.heat", "legend", "suptitle"}, set(made)
    assert [pn["id"] for pn in made.values() if pn.get("letter")] == ["grid.left"]  # nearest the corner
    after_svg = read(project_svg)
    assert res["compose"]["pieces"] and all(p["state"] == "placed" for p in res["compose"]["pieces"])

    place = S.panel_entry(json.loads(before_doc), "grid")["place"]
    assert _ink_in_place(man, place, before_svg, after_svg) > 20  # has parts to check

    # Implode is the inverse: the same figure.json and figure.svg, byte for byte.
    _edit(grid, {"op": "implode", "panel": "grid"})
    assert read(grid.figure_json("fig-1")) == before_doc
    assert read(project_svg) == before_svg


def test_a_trimmed_panel_explodes_in_place_and_a_margin_never_moves_ink(grid):
    S.update_panel_style(grid.panel_dir("fig-1", "grid") / "style.json", {"trim": True})
    assert build(grid).ok
    man = _manifest(grid)
    assert man["trim"]["x_pt"] > 0  # the crop moves the drawing: the case a piece must undo
    before_svg = read(grid.figure_dir("fig-1") / "figure.svg")
    _edit(grid, {"op": "explode", "panel": "grid"})
    place = S.panel_entry(_doc(grid), "grid")["place"]
    after_svg = read(grid.figure_dir("fig-1") / "figure.svg")
    assert _ink_in_place(man, place, before_svg, after_svg) > 20
    # pad_mm only widens the clip: at 0 the label is drawn with the same matrix, and the piece's box
    # starts at its place, the part's own ink corner
    _edit(grid, {"op": "piece", "panel": "grid.left", "pad_mm": 0})
    tight = _rendered(read(grid.figure_dir("fig-1") / "figure.svg"))
    key = "grid::left.xlabel"
    assert sorted(m for m, _ in tight[key]) == sorted(m for m, _ in _rendered(after_svg)[key])
    box = {p["id"]: p for p in compose(grid, "fig-1").pieces}["grid.left"]["box_mm"]
    left = S.panel_entry(_doc(grid), "grid.left")["place"]
    assert (box[0], box[1]) == (left["x"], left["y"])


@pytest.mark.skipif(shutil.which("rsvg-convert") is None, reason="skipping: rsvg-convert is not installed")
def test_an_exploded_figure_renders_the_same_pixels(grid, tmp_path):
    import numpy as np
    from PIL import Image

    def render(svg_text, name):
        path = tmp_path / f"{name}.svg"
        path.write_text(svg_text, encoding="utf-8")
        subprocess.run(["rsvg-convert", "-d", "300", "-p", "300", "-o", str(tmp_path / f"{name}.png"), str(path)],
                       check=True)
        img = Image.open(tmp_path / f"{name}.png").convert("RGBA")
        # on white: past the exploded figure's smaller background rect the PNG is transparent
        return Image.alpha_composite(Image.new("RGBA", img.size, "white"), img).convert("L")

    before = read(grid.figure_dir("fig-1") / "figure.svg")
    _edit(grid, {"op": "explode", "panel": "grid"})
    after = read(grid.figure_dir("fig-1") / "figure.svg")
    # The fit measures what is drawn, so the exploded figure loses the panel's empty margin: render
    # both through the same view (figure.json's coordinates are the same in both).
    head = re.compile(r'width="[^"]+" height="[^"]+" viewBox="[^"]+"')
    after = head.sub(head.search(before).group(0), after, count=1)
    a, b = render(before, "before"), render(after, "after")
    assert a.size == b.size
    d = abs(np.asarray(a, dtype=int) - np.asarray(b, dtype=int))
    # Measured 2026-12-09 (rsvg-convert 300 dpi): mean 0.02 of 255, max 17, 1.6 % of pixels off by any
    # level: µm rounding of each piece's place moves antialiased edges by a hair. A piece cut short or
    # shifted by a point is a whole glyph or stroke off by > 64; none may be off by more than 32.
    assert d.mean() < 0.1, d.mean()
    assert d.max() <= 32, d.max()


def test_explode_and_implode_refuse_what_they_cannot_do(grid):
    path = grid.figure_json("fig-1")
    with pytest.raises(SpecError, match="has not been built"):
        S.update_figure(path, [{"op": "explode", "panel": "grid"}])  # no manifest reader: nothing to cut
    _edit(grid, {"op": "explode", "panel": "grid"})
    srv = Server(grid, out=io.StringIO())
    for op, message in [({"op": "explode", "panel": "grid"}, "implode it first"),
                        ({"op": "explode", "panel": "grid.left"}, "only a drawn panel explodes"),
                        ({"op": "panel.remove", "id": "grid"}, "is shown by pieces"),
                        ({"op": "implode", "panel": "grid.left"}, "nothing to implode"),
                        ({"op": "place", "panel": "grid.left", "w": 5}, "a piece is as large as its part"),
                        ({"op": "piece", "panel": "grid", "part": "x"}, "is not a piece"),
                        ({"op": "piece", "panel": "grid.left", "part": None}, "cannot be removed"),
                        ({"op": "hide", "panel": "grid", "hidden": "no"}, "must be true or false")]:
        before = read(path)
        reply = _rpc(srv, "update_figure", figure="fig-1", ops=[op])
        assert message in json.dumps(reply["error"]), (op, reply)
        assert read(path) == before


# ----------------------------------------------------------------------------- letters, anchors, checks


def _point(svg, aid):
    """The first point of annotation ``aid`` as figure.svg draws it."""
    m = re.search(rf'id="{re.escape(aid)}"[^>]*?(?: x="([-\d.]+)" y="([-\d.]+)"|><path d="M ([-\d.]+) ([-\d.]+))', svg)
    vals = [float(v) for v in m.groups() if v is not None]
    return vals[0], vals[1]


def test_a_piece_takes_a_letter_and_anchors_follow_it_when_it_moves(grid):
    _edit(grid, {"op": "explode", "panel": "grid"},
          {"op": "letter", "panel": "grid.right", "letter": "b"},
          {"op": "annotation.add", "annotation": {"id": "on-piece", "type": "text", "text": "t",
                                                  "at": {"panel": "grid.right", "part": "right.title", "at": "top"}}},
          {"op": "annotation.add", "annotation": {"id": "on-data", "type": "line", "from": {"x": 0, "y": 0},
                                                  "to": {"panel": "grid.left", "axes": "left", "data": [1, 2]}}},
          {"op": "annotation.add", "annotation": {"id": "via-src", "type": "arrow",
                                                  "from": {"panel": "grid", "part": "right.xlabel"}, "to": {"x": 0, "y": 0}}},
          {"op": "annotation.add", "annotation": {"id": "wrong", "type": "text", "text": "w",
                                                  "at": {"panel": "grid.left", "part": "right.title"}}})
    svg = read(grid.figure_dir("fig-1") / "figure.svg")
    assert 'id="grid.right.letter"' in svg and 'id="grid.letter"' not in svg  # a hidden panel draws no letter
    res = compose(grid, "fig-1")
    assert [d["id"] for d in res.detached] == ["wrong"] and "is not in piece 'grid.left'" in res.detached[0]["reason"]
    t0, a0 = _point(svg, "on-piece"), re.search(r'id="on-data".*?M [-\d.]+ [-\d.]+ L ([-\d.]+) ([-\d.]+)', svg)
    s0 = _point(svg, "via-src")
    right = S.panel_entry(_doc(grid), "grid.right")["place"]
    left = S.panel_entry(_doc(grid), "grid.left")["place"]
    _edit(grid, {"op": "place", "panel": "grid.right", "x": right["x"] + 7, "y": right["y"] + 3},
          {"op": "place", "panel": "grid.left", "y": left["y"] + 2})
    svg = read(grid.figure_dir("fig-1") / "figure.svg")
    t1, s1 = _point(svg, "on-piece"), _point(svg, "via-src")
    assert abs(t1[0] - t0[0] - 7 * PT_PER_MM) < 0.01 and abs(t1[1] - t0[1] - 3 * PT_PER_MM) < 0.01
    # an anchor to the hidden source's part follows the piece that shows it
    assert abs(s1[0] - s0[0] - 7 * PT_PER_MM) < 0.01 and abs(s1[1] - s0[1] - 3 * PT_PER_MM) < 0.01
    a1 = re.search(r'id="on-data".*?M [-\d.]+ [-\d.]+ L ([-\d.]+) ([-\d.]+)', svg)
    assert abs(float(a1.group(2)) - float(a0.group(2)) - 2 * PT_PER_MM) < 0.01
    # implode re-anchors a part or data anchor of a piece to the same part of the source
    doc = _edit(grid, {"op": "implode", "panel": "grid"})["doc"]
    ann = {a["id"]: a for a in doc["annotations"]}
    assert ann["on-piece"]["at"]["panel"] == "grid" and ann["on-data"]["to"]["panel"] == "grid"


def test_checks_read_a_hidden_panels_text_where_its_pieces_print_it(grid):
    S.update_style(grid.panel_dir("fig-1", "grid") / "style.json", "left.xlabel", {"fontsize": 3})
    S.update_style(grid.panel_dir("fig-1", "grid") / "style.json", "right.xlabel", {"fontsize": 3})
    assert build(grid).ok
    errors = check(grid, run=False).errors
    assert any(e.startswith("fig-1/grid: left.xlabel is 3 pt") for e in errors), errors
    # only the left axes is cut out, and the panel is hidden: right's label prints nowhere
    _edit(grid, {"op": "panel.add", "id": "lhs", "piece": {"of": "grid", "part": "left"}, "place": {"x": 0, "y": 80}},
          {"op": "hide", "panel": "grid", "hidden": True})
    errors = check(grid, run=False).errors
    small = [e for e in errors if "is 3 pt" in e]
    assert small == [e for e in small if e.startswith("fig-1/lhs: left.xlabel is 3 pt")] and len(small) == 1, errors


def test_status_and_the_figure_answer_describe_each_piece(grid):
    _edit(grid, {"op": "explode", "panel": "grid"})
    entry = _rpc(Server(grid, out=io.StringIO()), "figure", figure="fig-1")["result"]
    pieces = {p["id"]: p for p in entry["status"]["pieces"]}
    states = {p["id"]: p for p in entry["status"]["panels"]}
    assert states["grid.left"]["state"] == "piece" and states["grid.left"]["piece"] == {"of": "grid", "part": "left"}
    assert states["grid"]["state"] == "fresh"  # the hidden source is built and checked as any panel
    assert "grid.left" not in entry["manifests"] and "grid.left" not in entry["styles"]
    # a piece's part is its source's: styling, listing and locating it reach the source
    srv = Server(grid, out=io.StringIO())
    reply = _rpc(srv, "update_style", figure="fig-1", panel="grid.left", part="left.title", props={"color": "#cc0000"})
    assert reply["result"]["path"] == "figures/fig-1/panels/grid/style.json"
    assert not grid.panel_dir("fig-1", "grid.left").exists()
    assert "left.title" in _rpc(srv, "parts", figure="fig-1", panel="grid.left")["result"]
    man = _manifest(grid)
    place = S.panel_entry(entry["doc"], "grid")["place"]
    left = pieces["grid.left"]
    assert (left["of"], left["part"], left["state"]) == ("grid", "left", "placed")
    x, y, w, h = left["box_mm"]
    # the box holds the axes and its labels, and lies inside the source panel padded by 0.5 mm
    for name in ("left", "left.xlabel", "left.ylabel", "left.title"):
        b = [v / PT_PER_MM for v in man["parts"][name]["bbox"]]
        assert x - 1e-3 <= place["x"] + b[0] and place["x"] + b[2] <= x + w + 1e-3, name
        assert y - 1e-3 <= place["y"] + b[1] and place["y"] + b[3] <= y + h + 1e-3, name
    assert place["x"] - 0.5 - 1e-3 <= x and x + w <= place["x"] + place["w"] + 0.5 + 1e-3


# ----------------------------------------------------------------------------- nothing lost silently


def test_a_piece_whose_part_is_renamed_is_detached_kept_and_re_attached(grid):
    _edit(grid, {"op": "explode", "panel": "grid"})
    write(grid.root / "data" / "names.json", json.dumps({"left": "first"}))
    assert build(grid).ok
    doc = _doc(grid)
    assert S.panel_entry(doc, "grid.left")["piece"]["part"] == "left"  # kept
    st = figure_status(grid, "fig-1")
    left = next(p for p in st.pieces if p["id"] == "grid.left")
    assert left["state"] == "detached" and left["reason"] == "part 'left' is not in panel 'grid' any more"
    assert next(p for p in st.panels if p.id == "grid.left").state == "detached"
    svg = read(grid.figure_dir("fig-1") / "figure.svg")
    assert 'id="grid.left"' not in svg and 'id="grid.right"' in svg  # not drawn, nor drawn elsewhere
    assert any("piece 'grid.left' is detached" in w for w in check(grid, run=False).warnings)
    _edit(grid, {"op": "piece", "panel": "grid.left", "part": "first"})
    assert 'id="grid.left"' in read(grid.figure_dir("fig-1") / "figure.svg")
    assert next(p for p in figure_status(grid, "fig-1").pieces if p["id"] == "grid.left")["state"] == "placed"


# ----------------------------------------------------------------------------- with transfer (E1)


def _files(d):
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts}


def test_a_piece_moves_to_another_figure_with_its_source_and_builds_by_engine_and_by_direct_run(grid):
    _edit(grid, {"op": "explode", "panel": "grid"})
    S.update_style(grid.panel_dir("fig-1", "grid") / "style.json", "right.title", {"color": "#cc0000"})
    assert build(grid).ok
    src_svg = (grid.panel_dir("fig-1", "grid") / "panel.svg").read_bytes()
    write(grid.figure_json("fig-2"), json.dumps({"schema": 2, "id": "fig-2", "width": {"preset": "double"},
                                                 "panels": [], "annotations": []}))
    with pytest.raises(IdofigError, match="a piece is as large as its part"):
        T.transfer_panel(grid, "fig-1", "grid.right", mode="move", to="fig-2", place={"w": 3})
    with pytest.raises(SpecError, match="is shown by pieces"):  # E1's move of the source itself
        T.transfer_panel(grid, "fig-1", "grid", mode="move", to="fig-2")
    res = T.transfer_panel(grid, "fig-1", "grid.right", mode="move", to="fig-2", place={"y": 70})
    assert (res["id"], res["source"], res["script"]) == ("grid.right", "grid", "figures/fig-2/make.py")
    two, one = _doc(grid, "fig-2"), _doc(grid, "fig-1")
    assert S.panel_entry(two, "grid") == {"id": "grid", "place": {"x": 10, "y": 5, "w": 150, "h": 60}, "hidden": True}
    assert S.panel_entry(two, "grid.right")["piece"] == {"of": "grid", "part": "right"}
    assert S.panel_entry(two, "grid.right")["place"]["y"] == 70
    assert S.panel_entry(one, "grid.right") is None and S.panel_entry(one, "grid")["hidden"]  # A keeps its source
    assert (grid.panel_dir("fig-2", "grid") / "style.json").is_file()  # the drawing's style travels
    assert build(grid).ok
    assert (grid.panel_dir("fig-2", "grid") / "panel.svg").read_bytes() == src_svg
    assert 'id="grid.right"' in read(grid.figure_dir("fig-2") / "figure.svg")
    d = grid.figure_dir("fig-2")
    built = _files(d)
    env = {k: v for k, v in os.environ.items() if k != "MPLBACKEND"}
    subprocess.run([sys.executable, "figures/fig-2/make.py"], cwd=grid.root, check=True, env=env)
    assert _files(d) == built


def test_a_piece_transfer_is_undone_in_one_step_and_duplicates_within_its_figure(grid):
    _edit(grid, {"op": "explode", "panel": "grid"})
    write(grid.figure_json("fig-2"), json.dumps({"schema": 2, "id": "fig-2", "width": {"preset": "double"},
                                                 "panels": [], "annotations": []}))
    before = {f: _files(grid.figure_dir(f)) for f in ("fig-1", "fig-2")}
    res = T.transfer_panel(grid, "fig-1", "grid.legend", mode="copy", to="fig-2")
    assert S.panel_entry(_doc(grid), "grid.legend") is not None  # a copy leaves A alone
    T.restore_files(grid, res["undo"])
    assert {f: _files(grid.figure_dir(f)) for f in ("fig-1", "fig-2")} == before
    dup = T.transfer_panel(grid, "fig-1", "grid.legend", mode="copy")
    entry = S.panel_entry(_doc(grid), dup["id"])
    assert dup["script"] is None and dup["created"] == []  # a piece is a view: no script, no style
    assert entry["piece"]["of"] == "grid" and dup["id"] == "grid.legend-2"
    old = S.panel_entry(_doc(grid), "grid.legend")["place"]
    assert entry["place"] == {"x": old["x"] + 5, "y": old["y"] + 5}


def test_a_second_piece_of_one_panel_is_cut_from_the_source_already_in_the_figure(grid):
    _edit(grid, {"op": "explode", "panel": "grid"})
    write(grid.figure_json("fig-2"), json.dumps({"schema": 2, "id": "fig-2", "width": {"preset": "double"},
                                                 "panels": [], "annotations": []}))
    first = T.transfer_panel(grid, "fig-1", "grid.right", mode="copy", to="fig-2")
    second = T.transfer_panel(grid, "fig-1", "grid.left", mode="copy", to="fig-2")
    assert second["created"] == [] and second["source"] == first["source"] == "grid"
    two = _doc(grid, "fig-2")
    assert [p["id"] for p in two["panels"]] == ["grid", "grid.right", "grid.left"]
    assert S.panel_entry(two, "grid.left")["piece"]["of"] == "grid"
    # A source in B styled otherwise draws otherwise: the next piece brings its own copy.
    S.update_style(grid.panel_dir("fig-2", "grid") / "style.json", "right.title", {"color": "#00aa00"})
    third = T.transfer_panel(grid, "fig-1", "grid.legend", mode="copy", to="fig-2")
    assert third["source"] == "grid-2" and third["script"] == "figures/fig-2/make-2.py"
