"""The editability advisory and the manifest facts it reads (idofig 0.27.0, 2026-12-11; SPEC.md *Checks*,
docs/producers.md *Build for the canvas*).

What is pinned: each advisory code fires on a producer built the way the guide says not to, and stays
silent on the same content built the way it says to; every bundled template yields no finding; an
advisory is a warning, never an error, of `check`. And the manifest facts a canvas popup relies on: an
RGB(A) picture records no colormap, a colorbar's dividers and extend triangles have names (a style.json
entry on the old positional name is detached and said, never moved), an axes drawn with axis("off") lists
no tick label, a colormap the script made carries its drawn stops.

Where the expected values come from: the scripts below are the inputs; a stop's colour is the colour the
script itself gave its colormap's ends. Reproduce: `.venv/bin/python -m pytest tests/test_advise.py`.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from conftest import read, write

from idofig import spec as S
from idofig.build import build, check, status
from idofig.scaffold import add_panel

HEAD = '''
import numpy as np
import matplotlib as mpl
import matplotlib.patches as mpatches
import idofig as idf
p = idf.panels("a")
f = p["a"]
ax = f.subplots()
idf.name(ax, "main")
rng = np.random.default_rng(0)
'''


def _draw(project, body: str, style: dict | None = None):
    doc = json.loads(read(project.figure_json("fig-1")))
    doc["producers"][0]["panels"] = ["a"]
    doc["panels"] = [p for p in doc["panels"] if p["id"] == "a"]
    project.figure_json("fig-1").write_text(json.dumps(doc))
    write(project.root / "figures/fig-1/make.py", HEAD + body + "\nidf.save(p)\n")
    path = project.panel_dir("fig-1", "a") / "style.json"
    path.unlink(missing_ok=True)
    for part, props in (style or {}).items():
        S.update_style(path, part, props)
    rep = build(project, force=True)
    assert rep.ok, rep.runs[0].error
    manifest = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))
    panel = next(p for p in status(project, ["fig-1"])[0].panels if p.id == "a")
    return manifest, panel.advisory


def _codes(advisory) -> list[str]:
    return [a["code"] for a in advisory]


# code → (built as the guide says not to, the same content built as it says)
CASES = {
    "positional-marks": (
        'for i, v in enumerate([1, 3, 2]):\n    ax.bar(i, v, color="#0072B2")',
        'ax.bar([0, 1, 2], [1, 3, 2], color="#0072B2", label="stage")'),
    "per-mark-colours": (
        'ax.scatter(rng.normal(size=9), rng.normal(size=9), c=mpl.colormaps["viridis"](np.linspace(0, 1, 9)), label="t")',
        'ax.scatter(rng.normal(size=9), rng.normal(size=9), c=np.linspace(0, 1, 9), cmap="viridis", label="t")'),
    "colorbar-follows-nothing": (
        'ax.imshow(rng.random((4, 4)), label="v")\n'
        'idf.colorbar(mpl.cm.ScalarMappable(cmap="viridis"), name="v", ax=ax)',
        'im = ax.imshow(rng.random((4, 4)), label="v")\nidf.colorbar(im, name="v", ax=ax)'),
    "legend-proxies": (
        'ax.plot([0, 1], [0, 1], color="#0072B2")\n'
        'ax.legend(handles=[mpatches.Patch(color="#0072B2", label="control")])',
        'ax.plot([0, 1], [0, 1], color="#0072B2", label="control")\nax.legend()'),
    "picture-with-colorbar": (
        'ax.imshow(rng.random((4, 4, 3)), label="render")\n'
        'ins = idf.name(ax.inset_axes([0.7, 0.7, 0.2, 0.2]), "key")\n'
        'im = ins.imshow(rng.random((2, 2)), label="v")\nidf.colorbar(im, name="v", ax=ins)',
        'ax.imshow(rng.random((4, 4, 3)), label="render")'),
}


@pytest.mark.parametrize("code", sorted(CASES))
def test_each_finding_fires_on_the_fault_and_not_on_the_construction_the_guide_asks_for(project, code):
    bad, good = CASES[code]
    _, advisory = _draw(project, bad)
    assert code in _codes(advisory), advisory
    hit = next(a for a in advisory if a["code"] == code)
    assert hit["part"] and ":" in hit["text"], "names a part and says the fix"
    _, advisory = _draw(project, good)
    assert advisory == [], advisory


def test_a_handle_tuple_is_a_proxy_too(project):
    body = ('a, = ax.plot([0, 1], [0, 1], label="a")\nb = ax.scatter([0, 1], [0, 1], label="b")\n'
            'ax.legend([(a, b)], ["both"])')
    manifest, advisory = _draw(project, body)
    assert manifest["parts"]["main.legend"]["script"]["entries"] == [
        {"label": "both", "part": "main.legend.both", "proxy": True}]
    assert _codes(advisory) == ["legend-proxies"]


def test_an_advisory_is_a_warning_of_check_never_an_error(project):
    _draw(project, CASES["positional-marks"][0])
    rep = check(project, run=False)
    assert rep.ok, rep.errors
    assert any("editability: 3 patches in main" in w for w in rep.warnings), rep.warnings


def test_every_bundled_template_yields_no_finding(project):
    (project.root / "data/t.obj").write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\nf 1 3 4\nf 2 3 4\n")
    templates = sorted(p.stem for p in (Path(S.__file__).parent / "templates").glob("*.py"))
    assert len(templates) >= 7, "has templates to check"
    for t in templates:
        add_panel(project, "fig-1", f"t-{t}", template=t, mesh="data/t.obj" if t == "mesh" else None)
    assert build(project).ok
    panels = {p.id: p for p in status(project, ["fig-1"])[0].panels}
    for t in templates:
        assert panels[f"t-{t}"].state == "fresh", t
        assert panels[f"t-{t}"].advisory == [], (t, panels[f"t-{t}"].advisory)


# ---------------------------------------------------------------------------- what the manifest says


def test_an_rgb_picture_records_no_colormap_and_a_mapped_image_does(project):
    manifest, _ = _draw(project, 'ax.imshow(rng.random((4, 4, 4)), label="pic")\n'
                                 'ins = ax.inset_axes([0.6, 0.6, 0.3, 0.3])\nins.imshow(rng.random((3, 3)), label="v")')
    assert "cmap" not in manifest["parts"]["main.series.pic"]["props"]
    assert manifest["parts"]["main.inset0.series.v"]["props"]["cmap"] == "viridis"


def test_a_colorbars_dividers_and_extends_are_named_and_follow_a_redraw(project):
    body = 'im = ax.imshow(rng.random((4, 4)), label="v")\nidf.colorbar(im, name="v", ax=ax, extend="both")'
    manifest, _ = _draw(project, body, {"main.series.v": {"cmap": "magma"}})
    parts = manifest["parts"]
    assert {"cbar.v.dividers", "cbar.v.extend.lower", "cbar.v.extend.upper"} <= set(parts)
    assert not [n for n in parts if n.startswith("cbar.v.") and parts[n]["stability"] == "positional"]
    assert parts["cbar.v"]["follows"] == "main.series.v"
    root = ET.fromstring(read(project.panel_dir("fig-1", "a") / "panel.svg"))
    ids = {e.get("id") for e in root.iter()}
    assert {"cbar.v.extend.lower", "cbar.v.extend.upper"} <= ids, "redrawn by the cmap override, still named"


def test_an_override_on_an_old_positional_colorbar_name_is_detached_and_its_new_name_said(project):
    body = 'im = ax.imshow(rng.random((4, 4)), label="v")\nidf.colorbar(im, name="v", ax=ax, extend="min")'
    manifest, _ = _draw(project, body, {"cbar.v.patch0": {"facecolor": "#ff0000"}})
    assert manifest["style"]["detached"] == ["cbar.v.patch0"]
    assert any("'cbar.v.patch0'" in w and "'cbar.v.extend.lower'" in w for w in manifest["warnings"])
    assert json.loads(read(project.panel_dir("fig-1", "a") / "style.json"))["parts"]["cbar.v.patch0"], "kept"


def test_an_axes_drawn_with_axis_off_lists_no_tick_label(project):
    manifest, _ = _draw(project, 'ax.plot([0, 1], [0, 1], label="l")\nax.axis("off")')
    assert not [n for n in manifest["parts"] if ".xtick." in n or ".ytick." in n or "grid." in n]
    assert manifest["parts"]["main.xaxis"]["drawn"] is False


def test_a_script_colormap_carries_its_drawn_stops_and_a_registered_one_none(project):
    body = ('from matplotlib.colors import LinearSegmentedColormap\n'
            'mine = LinearSegmentedColormap.from_list("lab_heat", ["#000000", "#ff0000", "#ffff00"])\n'
            'im = ax.imshow(rng.random((4, 4)), cmap=mine, label="v")\nidf.colorbar(im, name="v", ax=ax)')
    manifest, _ = _draw(project, body)
    stops = manifest["parts"]["main.series.v"]["cmap_stops"]
    assert len(stops) == 16 and stops[0] == "#000000" and stops[-1] == "#ffff00", stops
    assert manifest["parts"]["cbar.v.solids"]["cmap_stops"] == stops
    manifest, _ = _draw(project, body, {"main.series.v": {"cmap": "viridis"}})
    assert "cmap_stops" not in manifest["parts"]["main.series.v"]
