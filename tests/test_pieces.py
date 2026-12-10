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
  each piece renders, against the members the checks read for it;
* explode then implode must give back figure.json and figure.svg byte for byte;
* a moved piece must move an anchored annotation by exactly the distance the edit asked;
* a transferred figure built by `idofig build` must equal a direct `python <script>` run of it.

Reproduce: `.venv/bin/python -m pytest tests/test_pieces.py`. Written 2026-12-09; cut by group 2026-12-09 (0.19.0).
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


def _paint(svg_text, prefix, skip=()):
    """What figure.svg paints from panel ``prefix``'s drawing, in paint order: one entry per primitive
    (path, text, image …) as (tag, its geometry or text, its matrix to the figure, the clip rects it is
    drawn under). Read by the walker here,
    following <use> as SVG does; the parts under ids in ``skip`` (the panel's own background) are
    left out. Two figures that paint the same list draw the same ink in the same stacking order."""
    root = ET.fromstring(svg_text.encode("utf-8"))
    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    out = []

    def clip_rect(el, m):
        ref = el.get("clip-path")
        if not ref:
            return []
        rect = by_id[ref[5:-1]].find(f"{SVG_NS}rect")
        if rect is None:
            return [ref]  # a path clip: compared by its id
        x, y, w, h = (float(rect.get(k, 0)) for k in ("x", "y", "width", "height"))
        (x0, y0), (x1, y1) = _apply(m, x, y), _apply(m, x + w, y + h)
        return [(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))]

    def walk(el, m, clips, inside):
        tag = el.tag.split("}")[-1]
        if tag in {"defs", "clipPath", "style"} or el.get("id") in skip:
            return
        m = _mul(m, _parse_transform(el.get("transform")))
        if tag == "use":
            m = _mul(m, [1, 0, 0, 1, float(el.get("x", 0)), float(el.get("y", 0))])
        clips = clips + clip_rect(el, m)
        inside = inside or (el.get("id") or "").startswith(prefix + "::")
        if inside and tag in _PAINTED:
            what = el.get("d") or "".join(el.itertext()) or el.get(XLINK, "")[:64]
            out.append((tag, what, tuple(m), tuple(clips)))
        if tag == "use":
            walk(by_id[el.get(XLINK)[1:]], m, clips, inside)
        for child in el:
            walk(child, m, clips, inside)

    walk(root, [1, 0, 0, 1, 0, 0], [], False)
    return out


def _same_paint(a, b, tol=0.01):
    """Two `_paint` lists agree: the same primitives in the same order, every matrix entry and clip
    edge within ``tol`` pt — the µm rounding of a piece's place moves it by at most 0.003 pt."""
    assert len(a) == len(b), (len(a), len(b))
    for i, ((ta, wa, ma, ca), (tb, wb, mb, cb)) in enumerate(zip(a, b)):
        ca, cb = [c for c in ca if not isinstance(c, str)], [c for c in cb if not isinstance(c, str)]
        assert (ta, wa) == (tb, wb) and len(ca) == len(cb), (i, a[i], b[i])
        assert max(abs(u - v) for u, v in zip(ma, mb)) < tol, (i, a[i], b[i])
        assert all(max(abs(u - v) for u, v in zip(x, y)) < tol for x, y in zip(ca, cb)), (i, a[i], b[i])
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


def _check_pieces_show_only_their_parts(project, svg, prefix):
    """Every piece renders its own parts and nothing else, and no part is rendered twice: what a
    piece prints is exactly what the checks read for it (its part's members)."""
    from idofig import pieces as PC

    doc, parts = _doc(project), _manifest(project, prefix)["parts"]
    inside = PC.nesting(read(project.panel_dir("fig-1", prefix) / "panel.svg"), "", parts)
    seen: list[str] = []
    for pid, ids in _ids_by_piece(svg, prefix).items():
        names = PC.members(parts, S.panel_entry(doc, pid)["piece"]["part"], inside)
        stray = [i for i in ids if i in parts and i not in names]
        assert not stray, (pid, stray)
        seen += [i for i in ids if i in parts]
    twice = sorted({i for i in seen if seen.count(i) > 1})
    assert not twice and seen, twice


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
    # implode refuses to drop the move unasked; put back, it gives back both files byte for byte
    with pytest.raises(AssertionError, match=r"over\.legend \(moved\)"):
        _edit(over, {"op": "implode", "panel": "over"})
    _edit(over, {"op": "place", "panel": "over.legend", "x": legend["x"]})
    _edit(over, {"op": "implode", "panel": "over"})
    assert read(over.figure_json("fig-1")) == before_doc and read(svg_path) == before_svg


def test_a_trimmed_panel_explodes_painting_the_same(grid):
    S.update_panel_style(grid.panel_dir("fig-1", "grid") / "style.json", {"trim": True})
    assert build(grid).ok
    before = read(grid.figure_dir("fig-1") / "figure.svg")
    _edit(grid, {"op": "explode", "panel": "grid"})
    after = read(grid.figure_dir("fig-1") / "figure.svg")
    assert _same_paint(_paint(after, "grid"), _paint(before, "grid", skip={"grid::figure.background"})) > 50
    _check_pieces_show_only_their_parts(grid, after, "grid")


def test_implode_refuses_to_drop_letters_and_detached_pieces_unless_asked(grid):
    _edit(grid, {"op": "explode", "panel": "grid"},
          {"op": "letter", "panel": "grid.right", "letter": "b"},
          {"op": "panel.add", "id": "extra", "piece": {"of": "grid", "part": "right.title"}, "place": {"x": 0, "y": 90}})
    write(grid.root / "data" / "names.json", json.dumps({"left": "first"}))  # the script renames a part
    assert build(grid).ok
    path = grid.figure_json("fig-1")
    before = read(path)
    reply = _rpc(Server(grid, out=io.StringIO()), "update_figure", figure="fig-1", ops=[{"op": "implode", "panel": "grid"}])
    message = json.dumps(reply["error"])
    for said in ("grid.right (lettered)", "grid.left (detached: part 'left' is not drawn)", "extra (not one explode makes)"):
        assert said in message, message
    assert "grid.legend" not in message and read(path) == before  # nothing written
    reply = _rpc(Server(grid, out=io.StringIO()), "update_figure", figure="fig-1",
                 ops=[{"op": "implode", "panel": "grid", "discard": "yes"}])
    assert "discard must be true or false" in json.dumps(reply["error"])
    doc = _edit(grid, {"op": "implode", "panel": "grid", "discard": True})["doc"]
    assert [p["id"] for p in doc["panels"]] == ["grid"] and "hidden" not in doc["panels"][0]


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


def test_a_piece_over_a_manifest_another_render_wrote_is_stale_not_drawn(grid):
    _edit(grid, {"op": "explode", "panel": "grid"})
    path = grid.panel_dir("fig-1", "grid") / "manifest.json"
    man = json.loads(read(path))
    man["render"] = 7
    path.write_text(json.dumps(man), encoding="utf-8")
    res = compose(grid, "fig-1", write=False)
    assert {p["state"] for p in res.pieces} == {"stale"} and 'data-idofig-piece' not in res.svg
    assert "another render (7" in res.pieces[0]["reason"]
    st = figure_status(grid, "fig-1")
    assert next(p for p in st.panels if p.id == "grid.left").state == "stale" and st.stale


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
