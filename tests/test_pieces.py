"""Pieces and hidden panels (0.17.0, SPEC.md *Pieces*): a panel entry that shows one named part of
another panel's drawing, `explode`/`implode`, letters and anchors through a piece, checks read where a
part prints, detach and re-attach, and a piece carried to another figure with its source.

Where the expected values come from, never compose agreeing with itself:
* "looks the same" is read from figure.svg by a transform walker written here (it follows <use> and
  clip paths as SVG does): the exploded figure must paint the same primitives, with the same matrices
  and clips, in the same order, as the whole panel did (`_paint`, no external binary, so the claim is
  always tested); against the part boxes the producer's own save measured (manifest.json); and,
  where `rsvg-convert` is installed, from rendered pixels: an independent renderer;
* "a piece shows its own ink and nothing else" (0.19.0) is the same walker listing which part ids
  each piece renders, against the part groups panel.svg nests in the piece's part, read with
  ElementTree here (0.21.0: not with idofig's own nesting), and those against the members the
  checks read for it;
* the walker resolves inherited presentation (fill, stroke, font, visibility from attributes and
  `style`), group opacity/mask/filter as what they composite together, and clip paths by geometry
  (0.21.0), on a drawing written by hand (SYNTH_SVG) with what matplotlib never writes; its boxes
  are typed from its shapes;
* explode then implode must give back figure.json and figure.svg byte for byte;
* a moved piece must move an anchored annotation by exactly the distance the edit asked;
* a transferred figure built by `idofig build` must equal a direct `python <script>` run of it.

Reproduce: `.venv/bin/python -m pytest tests/test_pieces.py`. Written 2026-12-09; cut by group 2026-12-09 (0.19.0);
second review 2026-12-10 (0.21.0).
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
    # implode re-anchors a part or data anchor of a piece to the same part of the source (asked to
    # drop the moved places and the letter explode did not give)
    doc = _edit(grid, {"op": "implode", "panel": "grid", "discard": True})["doc"]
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


# ----------------------------------------------------------------------------- 0.19.0: cut by group

# A translucent band and translucent dots, a figure legend drawn over the axes and a label 0.2 mm
# above it: every way a rectangle of the drawing showed a neighbour's ink or drew shared ink twice.
# And a gid'd annotation: a part with no parent that the axes' group draws (it must not be a piece too).
OVER = '''
import idofig as idf

p = idf.panels("over")
f = p["over"]
ax = f.add_axes([0.15, 0.2, 0.75, 0.6])
idf.name(ax, "main")
ax.fill_between([0, 1, 2], [0, 1, 0], [1, 2, 1], color="#0072B2", alpha=0.4, label="band")
ax.scatter([0.5, 1, 1.5], [1, 1.5, 1], color="#D55E00", alpha=0.5, s=40, label="dots")
ax.annotate("peak", (1, 1.6), gid="peak")
f.text(0.5, 0.805, "view", ha="center", va="bottom")
f.legend(loc="center")
idf.save(p)
'''
SVG_NS = "{http://www.w3.org/2000/svg}"
_PAINTED = {"path", "text", "image", "rect", "circle", "ellipse", "line", "polyline", "polygon"}


@pytest.fixture
def over(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    write(root / "idofig.toml", 'journal = "nature"\n')
    fig = {"schema": 2, "id": "fig-1", "width": {"preset": "double"},
           "producers": [{"id": "make", "run": ["python", "figures/fig-1/make.py"], "panels": ["over"]}],
           "panels": [{"id": "over", "letter": "a", "place": {"x": 10, "y": 5, "w": 80, "h": 50}}],
           "annotations": []}
    write(root / "figures" / "fig-1" / "figure.json", json.dumps(fig, indent=2) + "\n")
    write(root / "figures" / "fig-1" / "make.py", OVER)
    monkeypatch.chdir(root)
    project = find_project(root)
    assert build(project).ok
    return project


_INHERITED = ("fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity", "stroke-dasharray",
              "font-family", "font-size", "font-weight", "font-style", "visibility")
_EFFECTS = ("opacity", "mask", "filter")


def _declared(el):
    """An element's presentation as it declares it: attributes, then its ``style`` over them."""
    got = {k: el.get(k) for k in _INHERITED + _EFFECTS + ("display",) if el.get(k) is not None}
    for decl in (el.get("style") or "").split(";"):
        if ":" in decl:
            k, v = decl.split(":", 1)
            got[k.strip()] = v.strip()
    return got


def _paint(svg_text, prefix, skip=()):
    """What figure.svg paints from panel ``prefix``'s drawing, in paint order: one entry per primitive
    (path, text, image …) as (tag, its geometry or text, its matrix to the figure, the clips it is
    drawn under, the presentation it inherits, the group effects it is composited in). Read by the
    walker here as a renderer reads SVG — following <use> (which inherits from where it stands, not
    from the referenced element's ancestors), inheriting fill, stroke, font and visibility from
    attributes and ``style`` alike, hiding ``display: none`` — never from the code under test; the
    parts under ids in ``skip`` (the panel's own background) are left out. A clip is its rectangle
    in the figure, or a clip path's geometry and matrix. A group effect (opacity, mask, filter) is
    (its value, the primitives it composites together): an effect applied to each of two primitives
    alone composites otherwise than one over both. Two figures that paint the same list look alike."""
    root = ET.fromstring(svg_text.encode("utf-8"))
    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    out = []

    def clip_of(el, m):
        ref = el.get("clip-path")
        if not ref:
            return []
        clip = by_id[ref[5:-1]]
        child = next(iter(clip))
        cm = _mul(m, _parse_transform(child.get("transform")))
        if child.tag == f"{SVG_NS}rect":
            x, y, w, h = (float(child.get(k, 0)) for k in ("x", "y", "width", "height"))
            (x0, y0), (x1, y1) = _apply(cm, x, y), _apply(cm, x + w, y + h)
            return [(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))]
        return [(child.get("d") or child.tag, tuple(cm))]

    def walk(el, m, clips, inherited, active, inside):
        tag = el.tag.split("}")[-1]
        if tag in {"defs", "clipPath", "style"} or el.get("id") in skip:
            return
        own = _declared(el)
        if own.get("display") == "none":
            return
        inherited = {**inherited, **{k: v for k, v in own.items() if k in _INHERITED}}
        effect = tuple((k, own[k]) for k in _EFFECTS if k in own and own[k] not in ("1", "none"))
        if effect:
            active = active + [(effect, [])]
        m = _mul(m, _parse_transform(el.get("transform")))
        if tag == "use":
            m = _mul(m, [1, 0, 0, 1, float(el.get("x", 0)), float(el.get("y", 0))])
        clips = clips + clip_of(el, m)
        # a piece's group paints only its source's drawing: a rectangle-cut piece's copy has no ids
        inside = inside or (el.get("id") or "").startswith(prefix + "::") or el.get("data-idofig-piece") == prefix
        if inside and tag in _PAINTED:
            what = el.get("d") or "".join(el.itertext()) or el.get(XLINK, "")[:64]
            for _, record in active:
                record.append(len(out))
            out.append([tag, what, tuple(m), tuple(clips), tuple(sorted(inherited.items())), active])
        if tag == "use":
            walk(by_id[el.get(XLINK)[1:]], m, clips, inherited, active, inside)
        for child in el:
            walk(child, m, clips, inherited, active, inside)

    walk(root, [1, 0, 0, 1, 0, 0], [], {}, [], False)
    for entry in out:  # an effect as what it composites: its value and its primitives
        entry[5] = tuple((value, tuple(record)) for value, record in entry[5])
    return [tuple(e) for e in out]


def _same_paint(a, b, tol=0.01):
    """Two `_paint` lists agree: the same primitives in the same order, inheriting the same
    presentation in the same group effects, every matrix entry and clip edge within ``tol`` pt —
    the µm rounding of a piece's place moves it by at most 0.003 pt."""
    assert len(a) == len(b), (len(a), len(b))

    def close(x, y):
        return len(x) == len(y) and all(abs(u - v) < tol for u, v in zip(x, y))

    for i, ((ta, wa, ma, ca, pa, ea), (tb, wb, mb, cb, pb, eb)) in enumerate(zip(a, b)):
        assert (ta, wa, pa, ea) == (tb, wb, pb, eb) and len(ca) == len(cb), (i, a[i], b[i])
        assert close(ma, mb), (i, a[i], b[i])
        for x, y in zip(ca, cb):
            same = close(x, y) if not isinstance(x[0], str) else x[0] == y[0] and close(x[1], y[1])
            assert same, (i, a[i], b[i])
    return len(a)


def _ids_by_piece(svg_text, prefix):
    """{piece id: [every id of panel ``prefix``'s drawing the piece renders]}, following <use>."""
    root = ET.fromstring(svg_text.encode("utf-8"))
    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    out: dict[str, list[str]] = {}

    def walk(el, got):
        if el.tag.split("}")[-1] in {"defs", "clipPath"}:
            return
        if (el.get("id") or "").startswith(prefix + "::"):
            got.append(el.get("id")[len(prefix) + 2:])
        if el.tag.endswith("use"):
            walk(by_id[el.get(XLINK)[1:]], got)
        for child in el:
            walk(child, got)

    for g in root.iter(f"{SVG_NS}g"):
        if g.get("data-idofig-piece") == prefix:
            walk(g, out.setdefault(g.get("id"), []))
    return out


def _drawn_parts(project, prefix):
    """{part: every part whose group lies in that part's group (itself included)} for each part with
    a drawn group in the panel's drawing, read with ElementTree here — not with idofig's own nesting."""
    parts = _manifest(project, prefix)["parts"]
    root = ET.fromstring(read(project.panel_dir("fig-1", prefix) / "panel.svg").encode("utf-8"))
    out = {}
    for el in root.iter():
        if el.get("id") in parts and el.tag.split("}")[-1] not in {"defs", "clipPath"}:
            out[el.get("id")] = {d.get("id") for d in el.iter() if d.get("id") in parts}
    return out


def _check_pieces_show_only_their_parts(project, svg, prefix):
    """Every piece prints its part's group and what the drawing nests in it, and nothing else; no
    part is printed twice; every drawn part (but the figure's background) is printed; and what a
    piece prints is what the checks read for it (`pieces.members`, the code under test, compared with
    the drawing read here)."""
    from idofig import pieces as PC

    doc, parts = _doc(project), _manifest(project, prefix)["parts"]
    subtree = _drawn_parts(project, prefix)
    inside = PC.nesting(read(project.panel_dir("fig-1", prefix) / "panel.svg"), "", parts)
    seen: list[str] = []
    for pid, ids in _ids_by_piece(svg, prefix).items():
        part = S.panel_entry(doc, pid)["piece"]["part"]
        printed = {i for i in ids if i in parts}
        assert printed == subtree[part], (pid, sorted(printed ^ subtree[part]))
        read_ = {n for n in PC.members(parts, part, inside) if n in subtree}
        assert read_ == printed, (pid, sorted(read_ ^ printed))
        seen += [i for i in ids if i in parts]
    twice = sorted({i for i in seen if seen.count(i) > 1})
    assert not twice and seen, twice
    drawn = {n for n, p in parts.items() if p.get("bbox") and n in subtree and n != "figure.background"}
    assert drawn <= set(seen), sorted(drawn - set(seen))


def test_overlapping_pieces_show_their_own_ink_once_and_explode_paints_the_same(over):
    svg_path = over.figure_dir("fig-1") / "figure.svg"
    before_svg, before_doc = read(svg_path), read(over.figure_json("fig-1"))
    res = _edit(over, {"op": "explode", "panel": "over"})
    assert all(p["cut"] == "parts" for p in res["compose"]["pieces"]), res["compose"]["pieces"]
    order = [pn["piece"]["part"] for pn in res["doc"]["panels"] if "piece" in pn]
    assert order.index("legend") > order.index("main")  # stacked as drawn: the legend over the axes
    # the annotation has no parent, but the axes' group draws it: the axes' piece shows it, once
    assert "peak" not in order and _manifest(over, "over")["parts"]["peak"].get("parent") is None
    after_svg = read(svg_path)
    # The same primitives, matrices, clips and stacking order as the whole panel painted: the exploded
    # figure looks the same, read without a renderer. The panel's own white background is the figure's.
    assert _same_paint(_paint(after_svg, "over"), _paint(before_svg, "over", skip={"over::figure.background"})) > 30
    _check_pieces_show_only_their_parts(over, after_svg, "over")
    # Rectangles overlapped here (0.17/0.18): the legend's and the label's showed the band, the dots and
    # the spine under them a second time, and moved, left copies behind.
    boxes = {p["part"]: p["box_mm"] for p in res["compose"]["pieces"]}
    lx, ly, lw, lh = boxes["legend"]
    mx, my, mw, mh = boxes["main"]
    assert mx < lx and lx + lw < mx + mw and my < ly and ly + lh < my + mh  # the legend lies on the axes
    legend = S.panel_entry(_doc(over), "over.legend")["place"]
    _edit(over, {"op": "place", "panel": "over.legend", "x": legend["x"] + 60})
    moved = read(svg_path)
    _check_pieces_show_only_their_parts(over, moved, "over")
    shown = _ids_by_piece(moved, "over")
    assert not any(i.startswith("legend") for i in shown["over.main"])  # nothing of it stays behind
    assert any(i.startswith("legend") for i in shown["over.legend"])
    # implode puts the panel back together (0.21.0): the move is undone and said, and both files are
    # as before explode, byte for byte
    res = _edit(over, {"op": "implode", "panel": "over"})
    assert res["notes"] == ["implode 'over' dropped over.legend: placed +60, +0 mm from where the panel draws it"]
    assert read(over.figure_json("fig-1")) == before_doc and read(svg_path) == before_svg


def test_a_trimmed_panel_explodes_painting_the_same(grid):
    S.update_panel_style(grid.panel_dir("fig-1", "grid") / "style.json", {"trim": True})
    assert build(grid).ok
    before = read(grid.figure_dir("fig-1") / "figure.svg")
    _edit(grid, {"op": "explode", "panel": "grid"})
    after = read(grid.figure_dir("fig-1") / "figure.svg")
    assert _same_paint(_paint(after, "grid"), _paint(before, "grid", skip={"grid::figure.background"})) > 50
    _check_pieces_show_only_their_parts(grid, after, "grid")


def test_implode_lists_what_it_drops_and_refuses_only_a_detached_piece(grid):
    _edit(grid, {"op": "explode", "panel": "grid"},
          {"op": "letter", "panel": "grid.right", "letter": "b"},
          {"op": "panel.add", "id": "extra", "piece": {"of": "grid", "part": "right.title"}, "place": {"x": 0, "y": 90}},
          {"op": "annotation.add", "annotation": {"id": "pt", "type": "text", "text": "t",
                                                  "at": {"panel": "grid.legend", "x": 1, "y": 1}}})
    write(grid.root / "data" / "names.json", json.dumps({"left": "first"}))  # the script renames a part
    assert build(grid).ok
    path = grid.figure_json("fig-1")
    before = read(path)
    reply = _rpc(Server(grid, out=io.StringIO()), "update_figure", figure="fig-1", ops=[{"op": "implode", "panel": "grid"}])
    message = json.dumps(reply["error"])
    assert "grid.left (part 'left' is not in panel 'grid' any more)" in message, message
    assert "grid.right" not in message and "extra" not in message and read(path) == before  # nothing written
    reply = _rpc(Server(grid, out=io.StringIO()), "update_figure", figure="fig-1",
                 ops=[{"op": "implode", "panel": "grid", "discard": "yes"}])
    assert "discard must be true or false" in json.dumps(reply["error"])
    res = _edit(grid, {"op": "implode", "panel": "grid", "discard": True})
    assert [p["id"] for p in res["doc"]["panels"]] == ["grid"] and "hidden" not in res["doc"]["panels"][0]
    assert res["notes"] == [
        "implode 'grid' dropped grid.left: detached (part 'left' is not in panel 'grid' any more)",
        "implode 'grid' dropped grid.right: letter 'b'",
        "implode 'grid' dropped extra: a piece explode does not make (of 'right.title')",
        "implode 'grid' detached annotation 'pt': it is anchored to a point of piece 'grid.legend'"], res["notes"]


def test_implode_after_an_ordinary_rebuild_puts_untouched_pieces_back_without_asking(grid):
    """0.19 compared each piece with explode's of the moment: after a rebuild that moved any part's
    ink, every untouched piece read as moved and implode was refused until discard: true."""
    before = read(grid.figure_json("fig-1"))
    _edit(grid, {"op": "explode", "panel": "grid"})
    S.update_style(grid.panel_dir("fig-1", "grid") / "style.json", "left.ylabel", {"fontsize": 12})
    assert build(grid).ok
    res = _edit(grid, {"op": "implode", "panel": "grid"})
    assert any("placed" in n for n in res["notes"]), res["notes"]  # the rebuild did move ink: the case 0.19 refused
    assert read(grid.figure_json("fig-1")) == before


def test_explode_keeps_the_letter_on_a_piece_that_can_print_it_where_it_was():
    """Synthetic manifest: two parts, the nearer one too far from where the letter prints."""
    mm = PT_PER_MM
    man = {"render": 8, "size": {"w_pt": 60 * mm, "h_pt": 60 * mm}, "parts": {
        "near": {"role": "axes", "bbox": [5 * mm, 1 * mm, 20 * mm, 20 * mm]},
        "far": {"role": "axes", "bbox": [0.5 * mm, 40 * mm, 20 * mm, 55 * mm]}}}
    svg = '<g id="figure_1"><g id="near"></g><g id="far"></g></g>'
    doc = S.new_figure("f")
    doc["producers"] = [{"id": "p", "run": ["python", "x.py"], "panels": ["src"]}]
    doc["panels"] = [{"id": "src", "letter": "a", "letter_offset_mm": [-99, 0],
                      "place": {"x": 0, "y": 0, "w": 60, "h": 60}}]
    out = S.apply_ops(doc, [{"op": "explode", "panel": "src"}], built_of=lambda pid: (man, svg))
    far = S.panel_entry(out, "src.far")
    # 0.17 tried only the nearest piece: -104 mm is past ±100, and no piece printed the letter
    assert "letter" not in S.panel_entry(out, "src.near") and far["letter"] == "a"
    # where it prints: the piece's place plus its offset is the source's place plus the source's offset
    assert [far["place"]["x"] + far["letter_offset_mm"][0], far["place"]["y"] + far["letter_offset_mm"][1]] == [-99, 0]
    doc["panels"][0]["letter_offset_mm"] = [-99, -99]
    with pytest.raises(SpecError, match="no piece can keep it where it is"):
        S.apply_ops(doc, [{"op": "explode", "panel": "src"}], built_of=lambda pid: (man, svg))


def test_every_drawn_part_is_in_exactly_one_piece_and_names_do_not_overreach():
    from idofig import pieces as PC

    box = [0, 0, 10, 10]
    parts = {"left": {"role": "axes", "bbox": box}, "left2": {"role": "axes", "bbox": box},
             "left.title": {"parent": "left", "bbox": box}, "left2.title": {"parent": "left2", "bbox": box},
             "left.x": {"parent": "left2", "bbox": box},  # named under left, drawn in left2: its parent wins
             "orphan": {"parent": "gone", "bbox": box},   # a parent the manifest lacks: a part of its own
             "figure.background": {"role": "background", "bbox": box}}
    man = {"size": {"w_pt": 100, "h_pt": 100}, "parts": parts}
    assert PC.members(parts, "left") == {"left", "left.title"}
    assert PC.members(parts, "left2") == {"left2", "left2.title", "left.x"}
    tops = PC.explode_parts(man)
    assert tops == ["left", "left2", "orphan"] and PC.unowned(man, tops) == []
    # the drawing's order is the stacking order
    assert PC.explode_parts(man, '<g id="orphan"/><g id="left2"/><g id="left"/>') == ["orphan", "left2", "left"]
    # a parentless part the drawing nests in an axes' group is that axes': one piece draws it, not two
    nested = '<g id="left2"/><g id="left"><g id="orphan"/></g>'
    assert PC.explode_parts(man, nested) == ["left2", "left"]
    assert "orphan" in PC.members(parts, "left", PC.nesting(nested, "", parts))


def test_ids_figure_svg_gives_its_own_are_reserved(grid):
    from idofig import pieces as PC

    assert PC.piece_id("grid", "drawing", set()) == "grid.drawing-2"
    assert PC.piece_id("grid", "Letter", set()) == "grid.letter-2"
    reply = _rpc(Server(grid, out=io.StringIO()), "update_figure", figure="fig-1",
                 ops=[{"op": "panel.add", "id": "grid.drawing", "piece": {"of": "grid", "part": "left"},
                       "place": {"x": 0, "y": 0}}])
    assert "is an id figure.svg gives something else" in json.dumps(reply["error"])


def _rendered_as(project, render):
    path = project.panel_dir("fig-1", "grid") / "manifest.json"
    man = json.loads(read(path))
    man["render"] = render
    path.write_text(json.dumps(man), encoding="utf-8")
    return compose(project, "fig-1", write=False)


def test_a_piece_is_cut_from_a_drawing_of_a_render_that_names_every_artist(grid):
    """Build keeps a panel fresh, with a warning, when its producer's own idofig of another render
    drew it (a rebuild changes nothing): 0.19 drew no piece of it, so such a figure lost every piece
    for good. Render 7 (0.14.0) on names every drawn artist, and a piece is cut by those names."""
    _edit(grid, {"op": "explode", "panel": "grid"})
    now = compose(grid, "fig-1", write=False)
    for render in (7, 8, 9):
        res = _rendered_as(grid, render)
        assert {p["state"] for p in res.pieces} == {"placed"} and res.svg == now.svg, render
        assert sum(f"render {render} (this one draws" in w for w in res.warnings) == 1, res.warnings  # once
    # Before 7 a figure-level text, an arrow or an inset was in no part: a piece of it cannot print
    # them. Not drawn, said in words, and still in the fit, so the figure's size does not change.
    res = _rendered_as(grid, 6)
    assert {p["state"] for p in res.pieces} == {"stale"} and 'data-idofig-piece' not in res.svg
    assert "upgrade idofig where its producer runs, then rebuild the figure with --force" in res.pieces[0]["reason"]
    assert (res.width_mm, res.height_mm, res.top_mm, res.left_mm) == (now.width_mm, now.height_mm, now.top_mm, now.left_mm)
    st = figure_status(grid, "fig-1")
    assert next(p for p in st.panels if p.id == "grid.left").state == "stale" and st.stale
    res = _rendered_as(grid, 99)
    assert "upgrade the idofig that composes" in res.pieces[0]["reason"]


def test_a_shown_source_with_a_piece_draws_both_and_is_checked_once(grid):
    S.update_style(grid.panel_dir("fig-1", "grid") / "style.json", "left.xlabel", {"fontsize": 3})
    assert build(grid).ok
    # the whole panel and a second copy of its left axes beside it: stated, not refused (SPEC *Pieces*)
    _edit(grid, {"op": "panel.add", "id": "lhs", "piece": {"of": "grid", "part": "left"}, "place": {"x": 0, "y": 80}})
    svg = read(grid.figure_dir("fig-1") / "figure.svg")
    assert 'id="grid" data-idofig-panel="grid"' in svg and 'id="lhs"' in svg
    small = [e for e in check(grid, run=False).errors if "is 3 pt" in e]
    assert small == [e for e in small if e.startswith("fig-1/grid: left.xlabel")] and len(small) == 1, small


def test_a_hidden_source_no_piece_shows_is_reported_for_removal(grid):
    _edit(grid, {"op": "explode", "panel": "grid"})
    st = figure_status(grid, "fig-1")
    assert not next(p for p in st.panels if p.id == "grid").to_json().get("unused")
    ops = [{"op": "panel.remove", "id": pid} for pid in S.has_pieces(_doc(grid), "grid")]
    _edit(grid, *ops)
    entry = next(p for p in figure_status(grid, "fig-1").panels if p.id == "grid").to_json()
    assert entry["unused"] is True and any("shown by no piece" in w for w in entry["warnings"])
    assert S.panel_entry(_doc(grid), "grid")["hidden"] is True  # reported, never removed


# ----------------------------------------------------------------------------- 0.21.0: second review

# A drawing written here, not by matplotlib, for what matplotlib never writes and a piece must still
# print right: an ancestor carrying fill, stroke and font as attributes (and one in `style`), one
# translucent group over two overlapping parts that one piece shows, part names with `(`, `)`, `/`
# (referable) and `%` (not), and a text drawn with no group of its own over another part's ink.
SYNTH_SVG = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="80pt" height="40pt" viewBox="0 0 80 40">
<g id="figure_1" fill="#cc0000" stroke="#0000cc" stroke-width="2" font-size="9px" data-style="fill: #00ff00">
<g id="figure.background"><rect x="0" y="0" width="80" height="40" style="fill: #ffffff; stroke: none"/></g>
<g opacity="0.5" transform="translate(2 0)">
<g id="pair.a"><rect x="5" y="5" width="16" height="16"/></g>
<g id="pair.b"><rect x="13" y="11" width="16" height="16"/></g>
</g>
<g style="fill: #00aa00"><g id="solo(1)/x"><circle cx="50" cy="20" r="8"/></g></g>
<g id="odd%20name"><rect x="64" y="4" width="10" height="10"/></g>
<text x="44" y="22" style="stroke: none">loose</text>
</g>
</svg>
"""
_MM = PT_PER_MM


def _synth_manifest():
    box = lambda x0, y0, x1, y1: [x0, y0, x1, y1]  # noqa: E731 — the pt boxes of SYNTH_SVG's shapes, by hand
    return {"schema": 1, "render": 10, "size": {"w_pt": 80, "h_pt": 40}, "parts": {
        "figure.background": {"kind": "patch", "role": "background", "bbox": box(0, 0, 80, 40)},
        "pair": {"kind": "group", "group": True, "members": ["pair.a", "pair.b"], "bbox": box(6, 4, 32, 28)},
        "pair.a": {"kind": "patch", "bbox": box(6, 4, 24, 22)},
        "pair.b": {"kind": "patch", "bbox": box(14, 10, 32, 28)},
        "solo(1)/x": {"kind": "patch", "bbox": box(41, 11, 59, 29)},
        "odd%20name": {"kind": "patch", "bbox": box(63, 3, 75, 15)},
        "loose": {"kind": "text", "bbox": box(44, 15, 66, 23)}}}


@pytest.fixture
def synth(tmp_path, monkeypatch):
    """A figure whose panel ``src`` is SYNTH_SVG with its manifest: composed, never built."""
    root = tmp_path / "proj"
    write(root / "idofig.toml", 'journal = "nature"\n')
    write(root / "figures" / "fig-1" / "figure.json", json.dumps({
        "schema": 6, "id": "fig-1", "width": {"preset": "double"},
        "panels": [{"id": "src", "place": {"x": 10, "y": 10, "w": 80 / _MM, "h": 40 / _MM}}], "annotations": []}))
    write(root / "figures" / "fig-1" / "panels" / "src" / "panel.svg", SYNTH_SVG)
    write(root / "figures" / "fig-1" / "panels" / "src" / "manifest.json", json.dumps(_synth_manifest()))
    monkeypatch.chdir(root)
    return find_project(root)


def _as_pieces(project, parts):
    """Hide ``src`` and show each of ``parts`` as a piece exactly where the panel draws it."""
    doc = _doc(project)
    src, man = doc["panels"][0], _synth_manifest()
    src["hidden"] = True
    for n in parts:
        bs = [man["parts"][m]["bbox"] for m in ([n] + man["parts"][n].get("members", []))]
        doc["panels"].append({"id": f"src.p{len(doc['panels'])}", "piece": {"of": "src", "part": n},
                              "place": {"x": round(src["place"]["x"] + min(b[0] for b in bs) / _MM, 6),
                                        "y": round(src["place"]["y"] + min(b[1] for b in bs) / _MM, 6)}})
    write(project.figure_json("fig-1"), json.dumps(doc))
    return compose(project, "fig-1")


def _render(svg_text, path):
    import numpy as np
    from PIL import Image

    path.write_text(svg_text, encoding="utf-8")
    subprocess.run(["rsvg-convert", "-d", "300", "-p", "300", "-o", str(path.with_suffix(".png")), str(path)], check=True)
    img = Image.open(path.with_suffix(".png")).convert("RGBA")
    return np.asarray(Image.alpha_composite(Image.new("RGBA", img.size, "white"), img).convert("RGB"), dtype=int)


def test_a_piece_carries_what_its_ancestors_draw_with_and_composites_a_shared_group_once(synth, tmp_path):
    whole = compose(synth, "fig-1").svg
    res = _as_pieces(synth, ["pair", "solo(1)/x"])
    cut = {p["part"]: p["cut"] for p in res.pieces}
    assert cut == {"pair": "parts", "solo(1)/x": "parts"}, res.pieces
    # The walker resolves fill, stroke, font and opacity as a renderer does: the same primitives with
    # the same inherited presentation, and the translucent group compositing both squares together.
    # 0.19 carried no attribute-level fill or stroke (the squares printed black) and gave each square
    # its own opacity (their overlap printed darker).
    after = _paint(res.svg, "src")
    keep = {"src::pair.a", "src::pair.b", "src::solo(1)/x"}
    before = [e for e in _paint(whole, "src", skip={"src::figure.background", "src::odd%20name"})
              if e[0] != "text"]
    assert _same_paint(after, before) == 3
    assert after[0][4] == (("fill", "#cc0000"), ("font-size", "9px"), ("stroke", "#0000cc"), ("stroke-width", "2"))
    assert after[0][5] == after[1][5] == (((("opacity", "0.5"),), (0, 1)),)
    assert keep  # the ids the pieces print, by name with ( ) and /: referable as written
    if shutil.which("rsvg-convert") is None:
        pytest.skip("skipping the pixel half: rsvg-convert is not installed")
    head = re.compile(r'width="[^"]+" height="[^"]+" viewBox="[^"]+"')
    a = _render(whole, tmp_path / "whole.svg")
    b = _render(head.sub(head.search(whole).group(0), res.svg, count=1), tmp_path / "cut.svg")
    # Only the two pieces' ink is compared: the rest of the whole panel (the % name, the loose text) is
    # masked where it printed, by the pixels that differ between the whole and the panel without it.
    region = lambda x0, y0, x1, y1: (slice(round((10 * _MM + y0) * 300 / 72), round((10 * _MM + y1) * 300 / 72)),  # noqa: E731
                                     slice(round((10 * _MM + x0) * 300 / 72), round((10 * _MM + x1) * 300 / 72)))
    for box in [(6, 4, 32, 28), (41, 11, 59, 29)]:
        d = abs(a[region(*box)] - b[region(*box)])
        if box[0] == 41:  # the loose text prints over the circle in the whole panel: leave its rows out
            d = d[: round(3 * 300 / 72)]
        # rsvg 300 dpi: a lost fill is 204 levels off, a doubled 50 % overlap 64; antialiasing of a
        # µm-rounded place moves an edge by under 32
        assert d.max() <= 32, (box, d.max())


def test_a_part_drawn_without_a_group_is_cut_as_a_box_said_and_prints_no_neighbour_twice(synth):
    res = _as_pieces(synth, ["solo(1)/x", "loose", "odd%20name"])
    cut = {p["part"]: p["cut"] for p in res.pieces}
    assert cut == {"solo(1)/x": "parts", "loose": "box", "odd%20name": "box"}, cut
    said = [w for w in res.warnings if "is cut as a rectangle" in w]
    assert any("part 'loose' has no group of its own" in w for w in said), res.warnings
    assert any("'odd%20name' has an id no renderer can be relied on" in w for w in said), res.warnings
    # the loose text's rectangle lies over the circle: the circle is printed once, by its own piece
    circles = [e for e in _paint(res.svg, "src") if e[0] == "circle"]
    texts = [e for e in _paint(res.svg, "src") if e[0] == "text"]
    assert len(circles) == 1 and len(texts) == 1, (circles, texts)
    ids = _ids_by_piece(res.svg, "src")
    assert all("solo(1)/x" not in v for k, v in ids.items() if k != "src.p1")


def test_each_part_has_one_owner_read_from_the_drawing_and_explode_refuses_to_lose_one():
    """Synthetic manifests and drawings, each a way 0.19 printed a part twice, printed it with no
    check reading it, stacked it wrong or lost it."""
    from idofig import pieces as PC

    box = [0, 0, 10, 10]
    parts = {"a": {"role": "axes", "bbox": box}, "b": {"role": "axes", "bbox": box},
             "a.x": {"parent": "a", "bbox": box},            # parented to a, drawn in b's group
             "ticks": {"group": True, "parent": "a", "members": ["b.t"], "bbox": box},
             "b.t": {"parent": "b", "bbox": box},            # listed by a's group, drawn in b's group
             "a.legend": {"role": "legend", "bbox": box},    # named under a, drawn last, outside a
             "figure.background": {"role": "background", "bbox": box}}
    svg = ('<g id="figure.background"/><g id="a"/><g id="b"><g id="a.x"/><g id="b.t"/></g><g id="a.legend"/>')
    man = {"size": {"w_pt": 100, "h_pt": 100}, "parts": parts}
    inside = PC.nesting(svg, "", parts)
    # a <use> of b's group prints a.x and b.t: they are b's, so b's piece prints and the checks read them
    assert PC.members(parts, "b", inside) == {"b", "a.x", "b.t"}
    assert PC.members(parts, "a", inside) == {"a", "ticks"}
    markup, why = PC.cut(svg, "", {}, set())  # nothing to cut: a reason, never an empty piece
    assert markup is None and why
    # the legend drawn after b is its own piece, stacked after b (0.19: with a, under b)
    assert PC.explode_parts(man, svg) == ["a", "b", "a.legend"]
    assert PC.unowned(man, PC.explode_parts(man, svg), inside) == []
    # a part drawn in a box-less part's group that the figure's background holds: 0.19 made neither a
    # piece (one was nested, the background is never one) and its ink was lost
    lone = {"figure.background": {"role": "background", "bbox": box}, "holder": {"role": "axes"},
            "holder.ink": {"bbox": box}}
    deep = '<g id="figure.background"><g id="holder"><g id="holder.ink"/></g></g>'
    assert PC.explode_parts({"parts": lone}, deep) == ["holder"]
    # owners that loop: explode refuses, naming them
    loop = {"p": {"parent": "q", "bbox": box}, "q": {"parent": "p", "bbox": box}}
    with pytest.raises(ValueError, match=r"'p', 'q' would be in no piece"):
        PC.explode_parts({"parts": loop}, '<g id="r"/>')


def test_a_figure_with_a_reserved_piece_id_from_0_18_still_works_and_its_next_edit_renames_it(grid):
    _edit(grid, {"op": "explode", "panel": "grid"},
          {"op": "annotation.add", "annotation": {"id": "on", "type": "text", "text": "t",
                                                  "at": {"panel": "grid.legend", "part": "legend", "at": "top"}}})
    # what 0.17–0.18 wrote for a part named `letter`: the id 0.19 refused on read, so every op failed
    doc = _doc(grid)
    S.panel_entry(doc, "grid.legend")["id"] = "grid.letter"
    doc["annotations"][0]["at"]["panel"] = "grid.letter"
    write(grid.figure_json("fig-1"), json.dumps(doc, indent=2) + "\n")
    res = compose(grid, "fig-1")
    assert "grid.letter" in {p["id"] for p in res.pieces if p["state"] == "placed"}
    assert any("panel id 'grid.letter' is an id figure.svg gives something else" in w for w in res.warnings)
    out = _edit(grid, {"op": "letter", "panel": "grid.letter", "letter": "c"})  # an op on the old id still works
    assert out["notes"] == ["piece 'grid.letter' renamed 'grid.letter-2': figure.svg gives 'grid.letter' to "
                            "something of panel 'grid'"]
    entry = S.panel_entry(out["doc"], "grid.letter-2")
    assert entry["letter"] == "c" and out["doc"]["annotations"][0]["at"]["panel"] == "grid.letter-2"
    reply = _rpc(Server(grid, out=io.StringIO()), "update_figure", figure="fig-1",
                 ops=[{"op": "panel.add", "id": "grid.clip", "piece": {"of": "grid", "part": "left"},
                       "place": {"x": 0, "y": 0}}])
    assert "is an id figure.svg gives something else" in json.dumps(reply["error"])  # a new one: refused


def test_an_arrow_only_annotation_is_no_piece_of_its_own():
    """``ax.annotate("", xy, xytext, arrowprops=…)``: the text draws nothing and has no group, its box
    is its arrow's, and the arrow is drawn in the axes' group. Seen on a real figure in 0.21.0's
    review: explode made it a rectangle piece over the arrow."""
    from idofig import pieces as PC

    box = [0, 0, 10, 10]
    parts = {"main": {"role": "axes", "bbox": box}, "note": {"kind": "text", "props": {"text": ""}, "bbox": box},
             "note.arrow": {"role": "arrow", "parent": "main", "bbox": box}}
    assert PC.explode_parts({"parts": parts}, '<g id="main"><g id="note.arrow"/></g>') == ["main"]


# ----------------------------------------------------------------------------- 0.23.0: review of 13c1a9e
# Each test below failed on 0.22.0 (7131bd2); the comment says how.


def test_a_box_cut_piece_keeps_its_part_drawn_inside_another_parts_group():
    """A legend drawn inside its axes' group, cut as a rectangle: 0.22 dropped the axes' whole group,
    the legend with it, and the piece printed nothing (its only warning: cut as a rectangle)."""
    from idofig import pieces as PC

    box = [0, 0, 10, 10]
    parts = {"main": {"role": "axes", "bbox": box}, "main.legend": {"kind": "legend", "bbox": box},
             "main.xlabel": {"kind": "text", "bbox": box}}
    inner = ('<g id="p::main"><path d="M0 0H9"/><g id="p::main.legend"><text>KEY</text></g>'
             '<g id="p::main.xlabel"><text>TIME</text></g></g>')
    kept = PC.prune(inner, "p", parts, {"main.legend"})
    root = ET.fromstring(f"<svg>{kept}</svg>")  # read back by ElementTree, not by idofig's own scanner
    assert [t.text for t in root.iter("text")] == ["KEY"], kept  # its ink, and not its neighbour's
    assert not list(root.iter("path")), kept  # nor the holding axes' own ink, which its piece prints


def test_explode_refuses_a_drawing_no_piece_can_be_cut_from_naming_the_rebuild(grid):
    """0.22 exploded a panel drawn under render 6: the source hidden, every piece `stale` and not drawn,
    so the panel vanished from the figure although explode promises it looks as it did."""
    path = grid.panel_dir("fig-1", "grid") / "manifest.json"
    man = json.loads(read(path))
    man["render"] = 6
    path.write_text(json.dumps(man), encoding="utf-8")
    before = read(grid.figure_json("fig-1"))
    reply = _rpc(Server(grid, out=io.StringIO()), "update_figure", figure="fig-1", ops=[{"op": "explode", "panel": "grid"}])
    message = json.dumps(reply["error"])
    assert "render 6" in message and "idofig build --force" in message, message
    assert read(grid.figure_json("fig-1")) == before


def test_implode_of_an_unbuilt_source_never_drops_a_piece_it_cannot_check(grid):
    """0.22 computed `lost` only with a build: with the source's panel.svg gone, a detached piece was
    dropped without discard: true."""
    _edit(grid, {"op": "explode", "panel": "grid"})
    (grid.panel_dir("fig-1", "grid") / "panel.svg").unlink()
    path = grid.figure_json("fig-1")
    before = read(path)
    reply = _rpc(Server(grid, out=io.StringIO()), "update_figure", figure="fig-1", ops=[{"op": "implode", "panel": "grid"}])
    assert "not built" in json.dumps(reply["error"]) and "discard" in json.dumps(reply["error"]), reply
    assert read(path) == before
    res = _edit(grid, {"op": "implode", "panel": "grid", "discard": True})
    assert [p["id"] for p in res["doc"]["panels"]] == ["grid"]
