"""A legend key follows its series, and a colorbar its mappable (0.26.0, SPEC.md *Style overrides*); the
key is the one made from that series, found by what the legend was built from, never by its text (0.26.1).

What is pinned: a style.json write that addresses a whole series (its group, or a `*` pattern over every
member) restyles that series' legend key, for each series kind whose label matplotlib keeps on a
container or on one member (bar/barh, hist, errorbar, stem) as for the ones it keeps on the artist itself
(scatter, fill_between, stackplot, step, a hist step outline); one member's override leaves the key alone.
A colorbar matplotlib ties to an image or collection follows its `cmap` override; the colorbar's own
`cmap` override wins on it; a colorbar of a separate ScalarMappable follows nothing.

Where the numbers come from: the override values are the test's own inputs; what was drawn is read back
from panel.svg as text (the legend group's `style` attributes) and, for a colorbar's rasterized solids,
by decoding the PNG matplotlib embedded and comparing its pixels with matplotlib's colormap table.
Reproduce: `.venv/bin/python -m pytest tests/test_legend_and_colorbar_follow.py`. Measured 2026-12-10,
matplotlib 3.11.2. Warm-equals-cold for both lives in tests/test_warm.py.
"""

from __future__ import annotations

import base64
import io
import json
import xml.etree.ElementTree as ET

import pytest
from conftest import read, write

from idofig import spec as S
from idofig.build import build

HEAD = '''
import numpy as np
import matplotlib
import idofig as idf
p = idf.panels("a")
f = p["a"]
ax = f.subplots()
idf.name(ax, "main")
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
    svg = read(project.panel_dir("fig-1", "a") / "panel.svg")
    manifest = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))
    return ET.fromstring(svg), manifest


def _group(root, gid):
    return next((e for e in root.iter() if e.get("id") == gid), None)


def _styles(root, gid) -> str:
    """Every inline style drawn inside the group ``gid``, joined."""
    group = _group(root, gid)
    assert group is not None, f"no <g id={gid!r}> in panel.svg"
    return " ".join(e.get("style", "") for e in group.iter())


# kind → (what the script draws, the part a whole-series write addresses, the override, what the key draws)
SERIES = {
    "bar": ('ax.bar([0, 1, 2], [1, 2, 3], label="Before", color="#1f77b4")\nax.legend()',
            "main.series.before",
            {"facecolor": "#2a9d8f", "edgecolor": "#e76f51", "alpha": 0.5, "linewidth": 1.5, "hatch": "//"},
            ["fill: url(#", "stroke: #e76f51", "stroke-width: 1.5", "opacity: 0.5"]),
    "barh": ('ax.barh([0, 1, 2], [1, 2, 3], label="Before", color="#1f77b4")\nax.legend()',
             "main.series.before", {"facecolor": "#2a9d8f"}, ["fill: #2a9d8f"]),
    # hist puts its label on the first bar only; its bars are the series all the same (0.28.1; `bars0` before)
    "hist": ('ax.hist([1, 2, 2, 3], bins=3, label="H", color="#1f77b4")\nax.legend()',
             "main.series.h", {"facecolor": "#2a9d8f"}, ["fill: #2a9d8f"]),
    "hist-step": ('ax.hist([1, 2, 2, 3], bins=3, histtype="step", label="H", color="#1f77b4")\nax.legend()',
                  "main.series.h", {"edgecolor": "#2a9d8f"}, ["stroke: #2a9d8f"]),
    "errorbar": ('ax.errorbar([0, 1], [1, 2], yerr=0.2, capsize=2, label="E", color="#1f77b4")\nax.legend()',
                 # its bars and its line; the caps' marker edge errorbar sets itself, which `color` does
                 # not reach in the plot either
                 "main.series.e", {"color": "#2a9d8f"}, ["stroke: #2a9d8f"] * 2),
    "stem": ('ax.stem([0, 1], [1, 2], label="S")\nax.legend()',
             "main.series.s", {"color": "#2a9d8f"}, ["stroke: #2a9d8f"] * 2),
    "scatter": ('ax.scatter([0, 1], [1, 2], label="S", color="#1f77b4")\nax.legend()',
                "main.series.s", {"facecolor": "#2a9d8f"}, ["fill: #2a9d8f"]),
    "fill_between": ('ax.fill_between([0, 1, 2], [0, 1, 0], [1, 2, 1], label="F", color="#1f77b4")\nax.legend()',
                     "main.series.f", {"facecolor": "#2a9d8f"}, ["fill: #2a9d8f"]),
    "stackplot": ('ax.stackplot([0, 1, 2], [1, 2, 3], [1, 1, 1], labels=["S1", "S2"])\nax.legend()',
                  "main.series.s1", {"facecolor": "#2a9d8f"}, ["fill: #2a9d8f"]),
    "line": ('ax.plot([0, 1, 2], [1, 2, 3], label="Ln", color="#1f77b4")\nax.legend()',
             "main.series.ln", {"color": "#2a9d8f"}, ["stroke: #2a9d8f"]),
    "step": ('ax.step([0, 1, 2], [1, 2, 3], label="St", color="#1f77b4")\nax.legend()',
             "main.series.st", {"color": "#2a9d8f"}, ["stroke: #2a9d8f"]),
    "figure-legend": ('ax.bar([0, 1, 2], [1, 2, 3], label="Before", color="#1f77b4")\nf.legend()',
                      "main.series.before", {"facecolor": "#2a9d8f"}, ["fill: #2a9d8f"]),
}


@pytest.mark.parametrize("kind", SERIES)
def test_a_whole_series_override_restyles_its_legend_key(project, kind):
    body, part, props, drawn = SERIES[kind]
    legend = "legend" if kind == "figure-legend" else "main.legend"
    root, _ = _draw(project, body)
    before = _styles(root, legend)
    assert not any(d in before for d in drawn if "url(" not in d), before  # the script's key is not the override
    root, manifest = _draw(project, body, {part: props})
    assert manifest["style"]["applied"] == [part] and not manifest["style"]["invalid"]
    key = _styles(root, legend)
    for d in set(drawn):
        assert key.count(d) >= drawn.count(d), (d, key)


def test_one_bar_leaves_the_key_and_a_pattern_over_every_bar_moves_it(project):
    body = 'ax.bar([0, 1, 2], [1, 2, 3], label="Before", color="#1f77b4")\nax.legend()'
    root, _ = _draw(project, body, {"main.series.before.1": {"facecolor": "#2a9d8f"}})
    assert "#2a9d8f" not in _styles(root, "main.legend")
    assert "fill: #2a9d8f" in _styles(root, "main.series.before.1")
    root, _ = _draw(project, body, {"main.series.before.*": {"facecolor": "#2a9d8f"}})
    assert "fill: #2a9d8f" in _styles(root, "main.legend")
    # a pattern over some bars only is not the series (`1*` resolves to bar 1 alone of the three)
    root, manifest = _draw(project, body, {"main.series.before.1*": {"facecolor": "#2a9d8f"}})
    assert manifest["style"]["applied"] == ["main.series.before.1*"]
    assert "fill: #2a9d8f" in _styles(root, "main.series.before.1")
    assert "#2a9d8f" not in _styles(root, "main.legend")


# --- a key follows the series it was made from (0.26.1), never one that shares its label ------------

RED = "fill: #ff0000"


def test_twin_axes_series_sharing_a_label_each_keep_their_own_key(project):
    body = ('ax.bar([0, 1], [1, 2], label="A", color="#1f77b4")\n'
            't = ax.twinx(); idf.name(t, "tw")\n'
            't.bar([0, 1], [2, 1], label="A", color="#00aa00")\n'
            'h1, l1 = ax.get_legend_handles_labels(); h2, l2 = t.get_legend_handles_labels()\n'
            'ax.legend(h1 + h2, l1 + l2)')
    root, manifest = _draw(project, body, {"main.series.a": {"facecolor": "#ff0000"}})
    key = _styles(root, "main.legend")
    assert key.count(RED) == 1 and "fill: #00aa00" in key, key
    # the twin's series recolours the key it made, though that key is in the other axes' legend
    root, _ = _draw(project, body, {"tw.series.a": {"facecolor": "#ff0000"}})
    key = _styles(root, "main.legend")
    assert key.count(RED) == 1 and "fill: #1f77b4" in key, key


def test_a_figure_legend_over_two_axes_sharing_a_label_recolours_one_key(project):
    body = ('ax.remove()\nax, side = f.subplots(1, 2)\nidf.name(ax, "main"); idf.name(side, "side")\n'
            'ax.bar([0, 1], [1, 2], label="A", color="#1f77b4")\n'
            'side.bar([0, 1], [2, 1], label="A", color="#00aa00")\nf.legend()')
    root, _ = _draw(project, body, {"side.series.a": {"facecolor": "#ff0000"}})
    key = _styles(root, "legend")
    assert key.count(RED) == 1 and "fill: #1f77b4" in key, key


def test_a_proxy_handle_sharing_the_label_is_not_the_series_key(project):
    body = ('from matplotlib.patches import Patch\n'
            'ax.bar([0, 1], [1, 2], label="A", color="#1f77b4")\n'
            'ax.legend(handles=[Patch(color="#00ff00", label="A")])')
    root, manifest = _draw(project, body, {"main.series.a": {"facecolor": "#ff0000"}})
    assert "fill: #ff0000" in _styles(root, "main.series.a.0")
    key = _styles(root, "main.legend")
    assert RED not in key and "fill: #00ff00" in key, key
    assert not any("legend" in w for w in manifest["warnings"])  # its origin is known: it is no series


def test_a_renamed_entry_follows_its_series(project):
    body = 'b = ax.bar([0, 1], [1, 2], label="A", color="#1f77b4")\nax.legend([b], ["Renamed"])'
    root, _ = _draw(project, body, {"main.series.a": {"facecolor": "#ff0000"}})
    assert RED in _styles(root, "main.legend")


def test_an_entry_whose_text_is_overridden_still_follows(project):
    body = ('ax.bar([0, 1], [1, 2], label="A", color="#1f77b4")\n'
            'ax.bar([0, 1], [1, 2], label="B", color="#00aa00")\nax.legend()')
    root, _ = _draw(project, body, {"main.series.a": {"facecolor": "#ff0000"}, "main.legend.a": {"text": "Q"}})
    key = _styles(root, "main.legend")
    assert key.count(RED) == 1 and "fill: #00aa00" in key, key


def test_lines_sharing_a_label_each_key_takes_the_groups_value(project):
    # each line is its own entry's origin; the label makes them one group, and a write to it moves both keys
    body = ('ax.plot([0, 1], [1, 2], label="L", color="#1f77b4")\n'
            'ax.plot([0, 1], [2, 1], label="L", color="#00aa00")\nax.legend()')
    root, manifest = _draw(project, body, {"main.series.l": {"color": "#ff0000"}})
    assert manifest["style"]["applied"] == ["main.series.l"]
    key = _styles(root, "main.legend")
    assert key.count("stroke: #ff0000") == 2 and "#00aa00" not in key and "#1f77b4" not in key, key


def test_a_key_whose_origin_is_unknown_stays_as_drawn_and_is_reported_once(project):
    # a legend built where idofig's record cannot see it (here: a matplotlib whose builder is not the one
    # idofig wraps) is never matched by its text
    body = ('import matplotlib.legend as L\n'
            'L.Legend._init_legend_box = L.Legend._init_legend_box.__wrapped__\n'
            'ax.bar([0, 1], [1, 2], label="A", color="#1f77b4")\n'
            'ax.plot([0, 1], [1, 2], label="B", color="#00aa00")\nax.legend()')
    root, manifest = _draw(project, body, {"main.series.a": {"facecolor": "#ff0000"},
                                           "main.series.b": {"color": "#ff0000"}})
    assert "fill: #ff0000" in _styles(root, "main.series.a.0")
    key = _styles(root, "main.legend")
    assert "#ff0000" not in key and "fill: #1f77b4" in key and "stroke: #00aa00" in key, key
    said = [w for w in manifest["warnings"] if w.startswith("main.legend:")]
    assert len(said) == 1 and "as the script drew" in said[0], manifest["warnings"]


def test_the_hist_bar_carrying_the_label_is_one_member_and_leaves_the_key(project):
    """0.28.1: the bar matplotlib gives a hist's label is a member of the series (until then it alone was
    `main.series.h`); an override on that one bar leaves the key alone, as one member's does."""
    root, _ = _draw(project, 'ax.hist([1, 2, 2, 3], bins=3, label="H", color="#1f77b4")\nax.legend()',
                    {"main.series.h.0": {"facecolor": "#2a9d8f"}})
    assert "#2a9d8f" not in _styles(root, "main.legend")


def test_a_members_override_outranks_its_group_on_that_member_and_the_key_follows_the_group(project):
    body = 'ax.bar([0, 1, 2], [1, 2, 3], label="Before", color="#1f77b4")\nax.legend()'
    root, manifest = _draw(project, body, {"main.series.before": {"facecolor": "#2a9d8f"},
                                           "main.series.before.1": {"facecolor": "#e76f51"}})
    assert manifest["parts"]["main.series.before.1"]["props"]["facecolor"] == "#e76f51"
    assert manifest["parts"]["main.series.before.0"]["props"]["facecolor"] == "#2a9d8f"
    key = _styles(root, "main.legend")
    assert "fill: #2a9d8f" in key and "#e76f51" not in key


# --- colorbars ---------------------------------------------------------------------------------------

def _solids_pixels(root, gid):
    """The RGB colours a colorbar's solids drew: the pixels of the PNG matplotlib embeds when it
    rasterizes them (50 colours or more), else the fills of their vector cells (a contourf's few)."""
    import re

    import matplotlib.image as mimage
    import numpy as np

    group = _group(root, gid)
    assert group is not None, f"no <g id={gid!r}> in panel.svg: the colorbar's solids lost their name"
    image = next((e for e in group.iter() if e.tag.endswith("image")), None)
    if image is None:
        fills = re.findall(r"fill: #([0-9a-f]{6})", " ".join(e.get("style", "") for e in group.iter()))
        assert fills, "the solids drew nothing"
        return np.array([[int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)] for h in fills])
    href = next(v for k, v in image.attrib.items() if k.endswith("href"))
    png = mimage.imread(io.BytesIO(base64.b64decode(href.split(",", 1)[1])))
    return png[..., :3].reshape(-1, 3)


def _near(pixels, cmap_name, at) -> bool:
    import matplotlib
    import numpy as np

    want = np.array(matplotlib.colormaps[cmap_name](at)[:3])
    return bool((np.abs(pixels - want).max(axis=1) < 0.02).any())  # 8-bit PNG: 1/255 ≈ 0.004


def _all_from(pixels, cmap_name) -> bool:
    """Whether every colour drawn is one of the colormap's 256 (within an 8-bit PNG's rounding,
    plus what anti-aliasing at a cell's edge blends)."""
    import matplotlib
    import numpy as np

    lut = matplotlib.colormaps[cmap_name](np.linspace(0, 1, 256))[:, :3]
    dist = np.abs(np.unique(pixels, axis=0)[:, None, :] - lut[None]).max(axis=2).min(axis=1)
    return bool((dist < 0.02).mean() > 0.95)


IMAGE = 'im = ax.imshow([[0, 1], [2, 3]], cmap="viridis")\nidf.colorbar(im, ax=ax, name="level")'


def test_a_colorbar_follows_its_images_cmap(project):
    root, manifest = _draw(project, IMAGE, {"main.image0": {"cmap": "magma_r"}})
    assert manifest["parts"]["cbar.level.solids"]["props"]["cmap"] == "magma_r"
    px = _solids_pixels(root, "cbar.level.solids")
    assert _near(px, "magma_r", 0.0) and _near(px, "magma_r", 1.0) and not _near(px, "viridis", 1.0)


def test_the_colorbars_own_cmap_wins_on_it_over_its_images(project):
    root, manifest = _draw(project, IMAGE, {"main.image0": {"cmap": "magma_r", "vmin": -1},
                                            "cbar.level.solids": {"cmap": "Greys"}})
    parts = manifest["parts"]
    assert parts["main.image0"]["props"]["cmap"] == "magma_r"
    assert parts["cbar.level.solids"]["props"]["cmap"] == "Greys"
    assert parts["cbar.level.solids"]["props"]["vmin"] == -1  # the range still the image's
    px = _solids_pixels(root, "cbar.level.solids")
    assert _near(px, "Greys", 0.0) and _near(px, "Greys", 1.0) and not _near(px, "magma_r", 0.5)


def test_a_colorbar_of_a_separate_mappable_follows_nothing(project):
    body = ('im = ax.imshow([[0, 1], [2, 3]], cmap="viridis")\n'
            'sm = matplotlib.cm.ScalarMappable(norm=matplotlib.colors.Normalize(0, 3), cmap="viridis")\n'
            'idf.colorbar(sm, ax=ax, name="level")')
    root, manifest = _draw(project, body, {"main.image0": {"cmap": "magma_r"}})
    assert manifest["parts"]["cbar.level.solids"]["props"]["cmap"] == "viridis"
    assert _near(_solids_pixels(root, "cbar.level.solids"), "viridis", 1.0)


@pytest.mark.parametrize("draw", [
    'm = ax.scatter([0, 1, 2], [0, 1, 2], c=[0, 1, 2], cmap="viridis")',
    'm = ax.pcolormesh(np.arange(12.0).reshape(3, 4), cmap="viridis")',
    'm = ax.contourf(np.arange(12.0).reshape(3, 4), cmap="viridis")',
], ids=["scatter", "pcolormesh", "contourf"])
def test_a_colorbar_follows_its_collections_cmap(project, draw):
    root, manifest = _draw(project, draw + '\nidf.colorbar(m, ax=ax, name="level")',
                           {"main.coll0": {"cmap": "magma_r"}})
    assert manifest["style"]["applied"] == ["main.coll0"] and not manifest["style"]["invalid"]
    assert manifest["parts"]["cbar.level.solids"]["props"]["cmap"] == "magma_r"
    px = _solids_pixels(root, "cbar.level.solids")
    assert _all_from(px, "magma_r") and not _all_from(px, "viridis")


@pytest.mark.parametrize("override", [{"cmap": "viridis"}, {"vmin": -0.05}, {"vmax": 0.2}])
def test_a_colormap_or_bound_override_keeps_the_colorbars_script_ticks(project, override):
    # 0.31.0: matplotlib's update_normal reset the colorbar's formatter on a cmap/vmin/vmax change, so labels the
    # script set ("0.1") were drawn by the default formatter ("0.10") and the tick parts were renamed, detaching
    # their overrides. The expected labels are the script's own strings.
    body = ('im = ax.imshow(np.arange(12).reshape(3, 4) / 100, cmap="magma")\n'
            'cb = idf.colorbar(im, ax=ax, name="level")\n'
            'cb.set_ticks([0.0, 0.05, 0.1], labels=["0", "0.05", "0.1"])\n')
    _, before = _draw(project, body)
    ticks = {n: p for n, p in before["parts"].items() if n.startswith("cbar.level.ytick") and not n.endswith("*")}
    texts = sorted(p["props"].get("text") for p in ticks.values() if p.get("kind") == "text")
    assert texts == ["0", "0.05", "0.1"], texts
    _, after = _draw(project, body, {"main.image0": override})
    ticks_after = {n: p for n, p in after["parts"].items() if n.startswith("cbar.level.ytick") and not n.endswith("*")}
    assert sorted(ticks_after) == sorted(ticks)
    assert sorted(p["props"].get("text") for p in ticks_after.values() if p.get("kind") == "text") == texts
    assert not after["style"]["detached"] and not after["style"]["invalid"]


def test_a_legend_key_is_a_part_linked_to_its_series(project):
    """0.31.0: each entry's key is `<legend>.<entry>.key`, role legend-key, carrying the entry's `series`; a
    style on it restyles that key alone."""
    body = ('ax.plot([0, 1], [0, 1], label="before")\nax.plot([0, 1], [1, 0], label="after")\n'
            'ax.legend()')
    root, manifest = _draw(project, body, {"main.legend.after.key": {"color": "#e76f51"}})
    parts = manifest["parts"]
    for label in ("before", "after"):
        key = parts[f"main.legend.{label}.key"]
        assert key["role"] == "legend-key" and key["parent"] == "main.legend"
        assert key["series"] == parts[f"main.legend.{label}"]["series"] == f"main.series.{label}"
    assert "#e76f51" in _styles(root, "main.legend.after.key")
    assert "#e76f51" not in _styles(root, "main.series.after"), "the key alone"
    assert manifest["style"]["invalid"] == [] and manifest["style"]["detached"] == []
