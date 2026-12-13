"""The editability advisory and the manifest facts it reads (idofig 0.27.0, 2026-12-11; SPEC.md *Checks*,
docs/producers.md *Build for the canvas*).

What is pinned: each advisory code fires on a producer built the way the guide says not to, and stays
silent on the same content built the way it says to; every bundled template yields no finding; an
advisory is a warning, never an error, of `check`. And the manifest facts a canvas popup relies on: an
RGB(A) picture records no colormap, a colorbar's dividers and extend triangles have names (a style.json
entry on the old positional name is detached and said, never moved), an axes drawn with axis("off") lists
no tick label, a colormap the script made carries its drawn stops.

Added 0.28.1 (review of 0eedc1c, 2026-12-11; each failed on 0.28.0): an extend triangle's override survives
a cmap redraw; a registered, builtin-named or translucent script colormap carries its stops; a labelled
hist is one series and its old `bars<n>` entry is detached and said; a box/violin plot is one finding its
advice clears; an unlabelled errorbar one finding; a legend of drawn twin series no proxy; entries on parts
not drawn (an axis("off") tick label, a colorbar's dividers without edges) detached and said.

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
    # 0.30.0: a picture beside a colorbar that follows a drawn mappable is the good construction
    # (a render plus a value-drawn key); 0.27.0–0.29.0 flagged it.
    "picture-with-colorbar": (
        'ax.imshow(rng.random((4, 4, 3)), label="render")\n'
        'idf.colorbar(mpl.cm.ScalarMappable(cmap="viridis"), name="v", ax=ax)',
        'ax.imshow(rng.random((4, 4, 3)), label="render")\n'
        'ins = idf.name(ax.inset_axes([0.7, 0.7, 0.2, 0.2]), "key")\n'
        'im = ins.imshow(rng.random((2, 2)), label="v")\nidf.colorbar(im, name="v", ax=ins)'),
}


def test_a_loose_colorbar_beside_mapped_data_is_e3_alone_never_a_picture_finding(project):
    body = ('ax.imshow(rng.random((4, 4, 3)), label="render")\n'
            'ins = idf.name(ax.inset_axes([0.7, 0.7, 0.2, 0.2]), "key")\n'
            'ins.imshow(rng.random((2, 2)), label="v")\n'
            'idf.colorbar(mpl.cm.ScalarMappable(cmap="viridis"), name="v", ax=ins)')
    _, advisory = _draw(project, body)
    assert _codes(advisory) == ["colorbar-follows-nothing"], advisory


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
        add_panel(project, "fig-1", f"t-{t}", template=t, mesh="data/t.obj" if t in ("mesh", "surface") else None)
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
    body = ('im = ax.imshow(rng.random((4, 4)), label="v")\n'
            'idf.colorbar(im, name="v", ax=ax, extend="both", drawedges=True)')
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


def test_an_extend_triangles_override_survives_the_cmap_override_that_redraws_it(project):
    """Review of 0.27.0: an override on an extend triangle was listed as applied, yet the triangle the
    colorbar drew anew for a ``cmap`` override took the new colormap's end colour (the override was never
    recorded to be set again)."""
    body = 'im = ax.imshow(rng.random((4, 4)), label="v")\nidf.colorbar(im, name="v", ax=ax, extend="both")'
    manifest, _ = _draw(project, body, {"cbar.v.extend.lower": {"facecolor": "#ff0000"},
                                        "main.series.v": {"cmap": "magma"}})
    assert "cbar.v.extend.lower" in manifest["style"]["applied"]
    assert manifest["parts"]["cbar.v.extend.lower"]["props"]["facecolor"] == "#ff0000"
    root = ET.fromstring(read(project.panel_dir("fig-1", "a") / "panel.svg"))
    lower = next(e for e in root.iter() if e.get("id") == "cbar.v.extend.lower")
    assert "fill: #ff0000" in ET.tostring(lower, encoding="unicode"), "drawn red, not magma's low end"


@pytest.mark.parametrize("make", [
    # registered by the script: in the producer's registry, still not matplotlib's own
    'mine = LinearSegmentedColormap.from_list("lab_heat", ["#000000", "#ff0000", "#ffff00"])\n'
    'mpl.colormaps.register(mine)\nim = ax.imshow(rng.random((4, 4)), cmap="lab_heat", label="v")',
    # a builtin's name on the script's own colours
    'mine = LinearSegmentedColormap.from_list("viridis", ["#000000", "#ff0000", "#ffff00"])\n'
    'im = ax.imshow(rng.random((4, 4)), cmap=mine, label="v")',
])
def test_a_registered_or_builtin_named_script_colormap_carries_its_stops(project, make):
    """Review of 0.27.0: both were listed without stops (the check was `name in matplotlib.colormaps`, run in
    the producer), and a canvas drew the builtin — or nothing — for a map drawn black → red → yellow."""
    body = 'from matplotlib.colors import LinearSegmentedColormap\n' + make + '\nidf.colorbar(im, name="v", ax=ax)'
    manifest, _ = _draw(project, body)
    stops = manifest["parts"]["main.series.v"]["cmap_stops"]
    assert len(stops) == 16 and stops[0] == "#000000" and stops[-1] == "#ffff00", stops


def test_a_builtin_colormap_drawn_by_name_or_object_carries_no_stops(project):
    manifest, _ = _draw(project, 'ax.imshow(rng.random((4, 4)), cmap=mpl.colormaps["magma_r"], label="v")')
    assert manifest["parts"]["main.series.v"]["props"]["cmap"] == "magma_r"
    assert "cmap_stops" not in manifest["parts"]["main.series.v"]


def test_a_translucent_script_colormap_keeps_its_alpha_in_its_stops(project):
    body = ('from matplotlib.colors import LinearSegmentedColormap\n'
            'mine = LinearSegmentedColormap.from_list("fade", [(1, 0, 0, 0), (1, 0, 0, 1)])\n'
            'ax.imshow(rng.random((4, 4)), cmap=mine, label="v")')
    stops = _draw(project, body)[0]["parts"]["main.series.v"]["cmap_stops"]
    assert stops[0] == "#ff000000" and stops[-1] == "#ff0000ff", stops


def test_a_labelled_histogram_is_one_series_and_its_override_reaches_every_bar(project):
    """Review of 0.27.0: `ax.hist(x, label=…)` labels its first bar only (matplotlib gives the rest
    `_nolegend_`), so the series was that bar and the others were named by drawing order — E1 fired, and
    its advice (label=) was already followed. The histogram's bars are one series named by its label."""
    body = 'ax.hist(rng.normal(size=200), bins=6, label="ctrl", color="#0072B2")\nax.legend()'
    manifest, advisory = _draw(project, body, {"main.series.ctrl": {"facecolor": "#ff0000"}})
    assert advisory == [], advisory
    parts = manifest["parts"]
    assert parts["main.series.ctrl"]["group"] and len(parts["main.series.ctrl"]["members"]) == 6
    assert manifest["style"]["applied"] == ["main.series.ctrl"]
    svg = read(project.panel_dir("fig-1", "a") / "panel.svg")
    assert svg.count("fill: #ff0000") == 7, "six bars and the key"


BOX = 'bp = ax.boxplot([rng.normal(size=20), rng.normal(size=20)])\n'
VIOLIN = 'bp = ax.violinplot([rng.normal(size=20), rng.normal(size=20)])\n'
GIDS = ('for key, arts in bp.items():\n'
        '    for i, a in enumerate(arts if isinstance(arts, list) else [arts]):\n'
        '        a.set_gid(f"ctrl-{key}-{i}")\n')


@pytest.mark.parametrize("draw", [BOX, VIOLIN])
def test_a_box_or_violin_plot_is_one_finding_and_its_advice_silences_it(project, draw):
    _, advisory = _draw(project, draw)
    assert _codes(advisory) == ["positional-marks"], advisory
    assert "set_gid" in advisory[0]["text"]
    manifest, advisory = _draw(project, draw + GIDS, {"ctrl-*": {"color": "#ff0000"}})
    assert advisory == [], advisory
    assert manifest["style"]["applied"] == ["ctrl-*"]


def test_an_unlabelled_errorbar_is_one_finding(project):
    _, advisory = _draw(project, 'ax.errorbar([0, 1, 2], [1, 2, 3], yerr=[0.1, 0.2, 0.1])')
    assert _codes(advisory) == ["positional-marks"], advisory
    assert advisory[0]["part"] == "main" and "1 line and 1 collection" in advisory[0]["text"], advisory


def test_a_legend_of_drawn_series_from_twin_axes_is_no_proxy(project):
    """docs/producers.md rule 4: `legend(handles=[a, b])` with drawn artists is the way to one legend over
    twin axes; only a handle never drawn, or a tuple, is a proxy."""
    body = ('a, = ax.plot([0, 1], [0, 1], color="#0072B2", label="power")\n'
            'tw = idf.name(ax.twinx(), "right")\nb, = tw.plot([0, 1], [1, 0], color="#D55E00", label="phase")\n'
            'ax.legend(handles=[a, b])')
    manifest, advisory = _draw(project, body)
    assert advisory == [], advisory
    assert not [e for e in manifest["parts"]["main.legend"]["script"]["entries"] if e.get("proxy")]


def test_an_entry_on_a_tick_label_of_an_axes_turned_off_is_detached_and_said(project):
    manifest, _ = _draw(project, 'ax.plot([0, 1], [0, 1], label="l")\nax.axis("off")',
                        {"main.xtick.0-5": {"color": "#ff0000"}, "main.xtick.*": {"fontsize": 9}})
    assert sorted(manifest["style"]["detached"]) == ["main.xtick.*", "main.xtick.0-5"]
    said = [w for w in manifest["warnings"] if "the axes 'main' is off" in w]
    assert len(said) == 2 and any("'main.xtick.0-5'" in w for w in said), manifest["warnings"]


def test_a_colorbar_without_edges_lists_no_dividers_and_an_entry_on_them_is_said(project):
    body = 'im = ax.imshow(rng.random((4, 4)), label="v")\nidf.colorbar(im, name="v", ax=ax)'
    manifest, _ = _draw(project, body, {"cbar.v.dividers": {"color": "#ff0000"}})
    assert "cbar.v.dividers" not in manifest["parts"]
    assert manifest["style"]["detached"] == ["cbar.v.dividers"]
    assert any("'cbar.v.dividers': not drawn" in w for w in manifest["warnings"]), manifest["warnings"]


def test_an_entry_on_a_labelled_histograms_old_name_is_detached_said_and_never_moved(project):
    """0.28.1 renames a labelled hist from `main.bars0` to `main.series.<label>`; the bars<n> index stays taken,
    so the unlabelled bar container after it is still `main.bars1` and an entry on `bars0` lands nowhere."""
    body = ('ax.hist(rng.normal(size=50), bins=4, label="h", color="#0072B2")\n'
            'ax.bar([5, 6], [3, 4], color="#009E73")')
    manifest, _ = _draw(project, body, {"main.bars0": {"facecolor": "#ff0000"}, "main.bars1": {"facecolor": "#000000"}})
    assert "main.bars0" not in manifest["parts"] and manifest["parts"]["main.bars1"]["group"]
    assert manifest["style"]["detached"] == ["main.bars0"] and "main.bars1" in manifest["style"]["applied"]
    assert any("'main.bars0' names a part renamed in idofig 0.28.1; it is 'main.series.h' now" in w
               for w in manifest["warnings"]), manifest["warnings"]
    assert "fill: #ff0000" not in read(project.panel_dir("fig-1", "a") / "panel.svg")


# ---------------------------------------------------------------------------- 0.30.0: whole series, drawn colours


def test_an_errorbar_series_takes_a_colour_on_its_group_caps_and_key_included(project):
    """agents.md says "recolour a series on its group"; an errorbar series (kind `mixed`) was refused by the
    server ("parts of kind 'mixed' cannot be styled"), and a pattern left its caps' marker edge in the old colour.
    The script's only use of #0072b2 is the series: after the recolour no pixel of panel.svg may carry it."""
    from idofig import props as P

    body = ('ax.errorbar([0, 1, 2], [1, 2, 3], yerr=[.1, .2, .3], capsize=3, fmt="o-", label="m", color="#0072B2")\n'
            'ax.legend()')
    manifest, _ = _draw(project, body)
    assert manifest["parts"]["main.series.m"]["kind"] == "mixed"
    assert P.validate_part(manifest["parts"], "main.series.m", {"color": "#cc0000", "alpha": 0.5, "visible": True,
                                                                 "linewidth": 2}) == []
    assert P.validate_part(manifest["parts"], "main.series.m", {"markersize": 3}), "not a collection property"
    manifest, _ = _draw(project, body, {"main.series.m": {"color": "#cc0000"}})
    assert manifest["style"] == {"applied": ["main.series.m"], "detached": [], "invalid": []}
    svg = read(project.panel_dir("fig-1", "a") / "panel.svg").lower()
    assert "#0072b2" not in svg and "#cc0000" in svg
    for m in manifest["parts"]["main.series.m"]["members"]:
        props = manifest["parts"][m]["props"]
        assert {props.get(k) for k in ("color", "edgecolor", "markeredgecolor") if k in props} == {"#cc0000"}, m


def test_a_hollow_markers_own_face_stays_when_its_line_is_recoloured(project):
    manifest, _ = _draw(project, 'ax.plot([0, 1], [0, 1], "o-", color="#0072B2", mfc="#ffffff", label="l")',
                        {"main.series.l": {"color": "#cc0000"}})
    props = manifest["parts"]["main.series.l"]["props"]
    assert (props["color"], props["markeredgecolor"], props["markerfacecolor"]) == ("#cc0000", "#cc0000", "#ffffff")


def test_the_error_bars_of_a_bar_series_are_named_under_it_and_an_old_name_is_detached_and_said(project):
    """bar(yerr=…, label=…) kept its error bars in an ErrorbarContainer of their own, named by drawing order
    (main.line0, main.coll0). 0.30.0 names them `<series>.errorbar`, recoloured as one (caps' marker edge too)."""
    body = ('ax.bar([0, 1], [1, 2], yerr=[.1, .2], capsize=2, label="b", color="#E69F00")\n'
            'ax.plot([0, 1], [2, 1], color="#009E73")')
    manifest, _ = _draw(project, body, {"main.line0": {"color": "#ff0000"},
                                        "main.series.b.errorbar": {"color": "#56b4e9"}})
    parts = manifest["parts"]
    group = parts["main.series.b.errorbar"]
    assert group["group"] and group["parent"] == "main.series.b" and len(group["members"]) == 3
    assert parts["main.line2"]["props"]["color"] == "#009e73", "the plot's positional name kept its index"
    assert manifest["style"]["detached"] == ["main.line0"]
    assert any("'main.line0' names a part renamed in idofig 0.30.0; it is 'main.series.b.errorbar.0' now" in w
               for w in manifest["warnings"]), manifest["warnings"]
    svg = read(project.panel_dir("fig-1", "a") / "panel.svg").lower()
    assert "#ff0000" not in svg and "#56b4e9" in svg
    for m in group["members"]:
        props = parts[m]["props"]
        assert {props.get(k) for k in ("edgecolor", "markeredgecolor") if k in props} == {"#56b4e9"}, m


@pytest.mark.parametrize("body, part, undrawn", [
    ('ax.plot([0, 1], [0, 1], "o", label="l")', "main.series.l", ["color"]),  # markers only
    ('ax.plot([0, 1], [0, 1], marker="o", linewidth=0, mec="#000000", label="l")', "main.series.l", ["color"]),
    ('ax.plot([], [], "o", label="l")', "main.series.l", ["color", "markerfacecolor", "markeredgecolor"]),
    ('ax.plot([0, 1], [0, 1], "x-", label="l")', "main.series.l", ["markerfacecolor"]),  # an unfilled marker
    ('ax.scatter([], [], color="#0072B2", label="s")', "main.series.s", ["facecolor", "edgecolor"]),
    ('ax.plot([0, 1], [0, 1], "o-", label="l")', "main.series.l", None),
])
def test_a_manifest_lists_the_colours_no_pixel_shows(project, body, part, undrawn):
    """0.30.0 `undrawn`: an editor listed matplotlib's #1f77b4 as a data colour for a markers-only line's `color`
    and for a topomap's mask markers when nothing was masked. Expected from the scripts' constructions."""
    manifest, _ = _draw(project, body)
    assert manifest["parts"][part].get("undrawn") == undrawn, manifest["parts"][part]


def test_a_topomap_without_a_mask_lists_its_mask_colours_as_undrawn(project):
    pytest.importorskip("mne")
    body = ('import mne\nfrom idofig import neuro\n'
            'chs = ["Fpz", "Fz", "Cz", "Pz", "T7", "T8", "Oz"]\n'
            'info = mne.create_info(chs, 250.0, "eeg")\n'
            'info.set_montage(mne.channels.make_standard_montage("easycap-M1"))\n'
            'neuro.topomap(ax, np.linspace(-1, 1, 7), info, mask=np.zeros(7, bool), sphere="eeglab")')
    manifest, _ = _draw(project, body)
    mask = manifest["parts"].get("main.mask")
    assert mask is not None and set(mask.get("undrawn", [])) >= {k for k in ("color", "markerfacecolor", "markeredgecolor")
                                                             if isinstance(mask["props"].get(k), str)
                                                             and mask["props"][k] != "none"}, mask


def test_a_line_contours_colour_is_its_lines_and_it_records_no_colormap(project):
    body = ('x, y = np.meshgrid(np.linspace(-1, 1, 20), np.linspace(-1, 1, 20))\n'
            'ax.contour(x, y, x * y, levels=4, colors="k", label="iso")\n'
            'ax.contour(x, y, x + y, levels=3, label="mapped")')
    manifest, _ = _draw(project, body, {"main.series.iso": {"color": "#ff0000"}})
    parts = manifest["parts"]
    assert "cmap" not in parts["main.series.iso"]["props"], "drawn with colors=: no colormap reaches it"
    assert parts["main.series.mapped"]["props"]["cmap"] == "viridis"
    svg = ET.fromstring(read(project.panel_dir("fig-1", "a") / "panel.svg"))
    group = next(el for el in svg.iter() if el.get("id") == "main.series.iso")
    paths = [el for el in group.iter("{http://www.w3.org/2000/svg}path")]
    assert paths and all("fill: none" in el.get("style", "") and "#ff0000" in el.get("style", "") for el in paths)


def test_an_unknown_suna_profile_is_said_not_silently_replaced(tmp_path):
    """0.31.0: suna.json naming a journal profile idofig has no preset for checked figures against `suna` without
    a word. status and check now say which id and which preset."""
    from idofig.project import find_project
    from idofig.scaffold import new_figure

    root = tmp_path / "proj"
    root.mkdir()
    (root / "suna.json").write_text(json.dumps({"activeProfileId": "journal-of-nowhere"}))
    p = find_project(root)
    assert p.journal == "suna"
    new_figure(p, "fig-1")
    add_panel(p, "fig-1", "a", template="line")
    assert build(p).ok
    note = next(w for w in status(p, ["fig-1"])[0].warnings if "journal-of-nowhere" in w)
    assert "'suna'" in note
    assert any("journal-of-nowhere" in w for w in check(p, run=False).warnings)


def test_add_panel_takes_a_freesurfer_surface_and_draws_its_values_with_a_colorbar(project):
    pytest.importorskip("nibabel")
    trimesh = pytest.importorskip("trimesh")
    import nibabel as nib
    import numpy as np

    s = trimesh.creation.icosphere(subdivisions=2)
    (project.root / "data").mkdir(exist_ok=True)
    nib.freesurfer.write_geometry(str(project.root / "data/lh.inflated"), (s.vertices * 40).astype(np.float32),
                                  s.faces.astype(np.int32))
    res = add_panel(project, "fig-1", "cortex", mesh="data/lh.inflated")  # the mesh template, given a surface
    assert "neuro.surface(" in read(project.root / res["created"])
    assert build(project).ok
    parts = json.loads(read(project.panel_dir("fig-1", "cortex") / "manifest.json"))["parts"]
    assert parts["main.mesh.left"]["props"]["cmap"] == "RdBu_r"
    assert parts["cbar.value"]["follows"] == "main.mesh.left"
