"""Every property a warm worker puts back (styling.REVERSIBLE, SPEC.md *Edits land warm*) on every kind of part a
script commonly draws: each set on every part of its kind, saved warm, removed, saved warm again — and the removal's
preview is compared byte for byte with a cold build of the same files (a copy of the project, built fresh: the
script's own drawing, never the worker's). A removal may be refused (`removed-override`, the script runs) but never
previewed differently. The review of f9688ce found one: `set_color` on a hatched patch also set its hatch colour,
which nothing put back. Reproduce: `.venv/bin/python -m pytest tests/test_warm_reversible.py -q -s` (prints the
outcome of each kind × property)."""

from __future__ import annotations

import json

import pytest

from conftest import read, write
from idofig import props as P
from idofig import styling
from idofig import warm as W
from idofig.build import build
from test_warm import Client, _cold_one, _warm_bytes

HEAD = '''
import numpy as np
import idofig as idf
p = idf.panels("a")
f = p["a"]
ax = f.subplots()
idf.name(ax, "main")
'''

# One script per family of parts, each drawing what the review named: script-set hatch (with and without an edge),
# markers, mapped and unmapped collections, an array alpha, errorbar containers, fills, text with a box.
SCRIPTS = {
    "text": 'ax.set_title(r"$\\alpha$ title", color="#445566", fontsize="large")\n'
            'ax.text(0.5, 0.5, "boxed", bbox=dict(facecolor="#eeeeee", edgecolor="#333333"))\n'
            'ax.set_xlabel("x", alpha=0.5)\n',
    "lines": 'ax.plot([0, 1, 2], [1, 3, 2], marker="o")\n'
             'ax.plot([0, 1, 2], [2, 1, 3], marker="s", markerfacecolor="white", alpha=0.7)\n'
             'ax.errorbar([0, 1, 2], [1, 2, 1.5], yerr=0.2, fmt="o-", capsize=3)\n',
    "patches": 'ax.bar([0, 1, 2], [1, 2, 1.5], hatch="//", label="b")\n'
               'ax.bar([3, 4], [1, 2], hatch="xx", edgecolor="#333333", color="#99ccff")\n'
               'ax.hist(np.random.RandomState(0).randn(50), bins=5, alpha=0.5)\n'
               'ax.axvspan(0, 1, color="#cc0000", alpha=0.2)\n'
               'ax.fill([5, 6, 6], [0, 0, 1], facecolor="#00aa00", hatch="..")\n'
               'ax.legend()\n',
    "collections": 'ax.scatter([0.2, 1.2, 1.8], [2, 1, 2.5], c=[0, 1, 2], cmap="viridis")\n'
                   'ax.scatter([0.2, 1.2, 1.8], [1, 2, 0.5], s=[10, 40, 90], alpha=0.5)\n'
                   'ax.scatter([0.5, 1.5], [0.5, 2.5], alpha=np.array([0.3, 0.8]), color="#884400")\n'
                   'ax.scatter([1, 2], [1, 2], marker="+")\n'
                   'ax.fill_between([0, 1, 2], [1, 2, 1], [2, 3, 2], alpha=0.3, hatch="//")\n'
                   'ax.errorbar([0, 1, 2], [1, 2, 1.5], yerr=0.2, fmt="none")\n',
    # a mappable a colorbar follows: its colormap and bounds are put back, the colorbar keeping its script ticks
    # (0.31.0; refused before, the colorbar redrew its ticks)
    "followed": 'sc = ax.scatter([0.2, 1.2, 1.8], [2, 1, 2.5], c=[0, 1, 2], cmap="viridis")\n'
                'cb = idf.colorbar(sc, ax=ax, name="level")\n'
                'cb.set_ticks([0, 1, 2], labels=["0", "1", "2"])\n',
    "image": 'ax.imshow(np.arange(12).reshape(3, 4), cmap="viridis", alpha=0.9)\n',
    # 0.31.0: a line contour's colour is its edge alone, put back as such; one drawn with colors= maps nothing
    "contour": 'x, y = np.meshgrid(np.linspace(-1, 1, 12), np.linspace(-1, 1, 12))\n'
               'ax.contour(x, y, x * y, levels=3, colors="k")\n'
               'ax.contour(x, y, x + y, levels=3)\n'
               'ax.contourf(x, y, x - y, levels=3, alpha=0.5)\n',
    # 0.31.0: a 3D view's keys on an axes3d, restored exactly (its attributes), and a legend's visibility. Its axes
    # is off, as a brain's or a mesh's: a 3D axes with tick labels lays them out from its previous draw, so any view
    # change of it — set, not only removed — differs warm from cold (measured at 0.30.0 too; its confirm says so)
    "view": 'ax.remove()\nax = f.add_subplot(projection="3d")\nidf.name(ax, "main")\nax.set_axis_off()\n'
            'ax.plot([0, 1, 2], [1, 3, 2], [0, 1, 0], label="l")\nax.legend()\n',
    # 0.30.0: whole series of several kinds (`mixed`), styled on their group: a labelled errorbar (caps' marker
    # edges follow a colour), the error bars of a labelled bar(yerr=), a stem
    "series": 'ax.errorbar([0, 1, 2], [1, 2, 1.5], yerr=0.2, fmt="o-", capsize=3, label="e", color="#0072B2")\n'
              'ax.bar([3, 4], [1, 2], yerr=[0.1, 0.2], capsize=2, label="b", color="#E69F00")\n'
              'ax.stem([5, 6], [1, 2], label="s")\n'
              'ax.legend()\n',
}

VALUES = {"visible": False, "alpha": 0.4, "color": "#cc0000", "facecolor": "#00aa00", "edgecolor": "#0000cc",
          "linewidth": 3.0, "markersize": 9.0, "markerfacecolor": "#00aa00", "markeredgecolor": "#0000cc",
          "fontsize": 12.0, "fontweight": "bold", "fontstyle": "italic", "fontfamily": "monospace", "text": "x",
          "hatch": "xx", "cmap": "magma", "vmin": 0.5, "vmax": 1.5, "elev": 40.0, "azim": -50.0, "roll": 10.0,
          "zoom": 0.8, "proj": "persp"}


def _steps(parts: dict) -> list[tuple[str, dict]]:
    """``(label, {part: props})`` per kind × property, then each kind's properties at once; every part of the
    kind that takes the property (its own validation), groups left out (their members are the parts)."""
    out = []
    for kind, keys in styling.REVERSIBLE.items():
        def takes(key, info):
            # a hidden 3D axes fails matplotlib's constrained layout (its tight box is None), warm and cold alike
            if key == "visible" and info.get("role") == "axes3d":
                return False
            return not P.validate(kind, {key: VALUES[key]}, group=False, role=info.get("role"))
        mine = {n: i for n, i in parts.items() if i.get("kind") == kind and not i.get("group")}
        for key in keys:
            edit = {n: {key: VALUES[key]} for n, i in mine.items() if takes(key, i)}
            if edit:
                out.append((f"{kind}.{key}", edit))
        every = {n: {k: VALUES[k] for k in keys if takes(k, i) and k != "visible"} for n, i in mine.items()}
        if any(every.values()):
            out.append((f"{kind}.*", {n: v for n, v in every.items() if v}))
    # a group of several kinds takes what each member's kind takes (P.validate_part), set on its members
    mixed = [n for n, i in parts.items() if i.get("kind") == "mixed"]
    for key in ("visible", "alpha", "color", "linewidth"):
        edit = {n: {key: VALUES[key]} for n in mixed if not P.validate_part(parts, n, {key: VALUES[key]})}
        if edit:
            out.append((f"mixed.{key}", edit))
    return out


@pytest.mark.parametrize("name", list(SCRIPTS))
def test_every_reversible_property_removed_is_previewed_as_a_cold_build(project, monkeypatch, tmp_path, name):
    monkeypatch.setattr(W, "CONFIRM_AFTER_S", 60)  # never confirmed here: each removal is compared with cold
    write(project.root / "figures/fig-1/make.py", HEAD + SCRIPTS[name] + "idf.save(p)\n")
    doc = json.loads(read(project.figure_json("fig-1")))
    doc["producers"][0]["panels"] = ["a"]
    doc["panels"] = [p for p in doc["panels"] if p["id"] == "a"]
    project.figure_json("fig-1").write_text(json.dumps(doc))
    build(project)
    parts = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))["parts"]
    steps = _steps(parts)
    assert steps, "has properties to check"
    style = project.panel_dir("fig-1", "a") / "style.json"
    cold = _cold_one(project, tmp_path, "cold")  # no override: the script's own drawing
    c = Client(project)
    diverged, outcome = [], {}
    try:
        c.call("warm_start", figure="fig-1")
        c.event("warm.ready")
        for label, edit in steps:
            write(style, json.dumps({"schema": 2, "parts": edit}))
            r = c.call("warm_save", figure="fig-1", panels=["a"])["result"]["panels"]["a"]
            assert r["state"] == "warm", (label, r)
            write(style, json.dumps({"schema": 2, "parts": {}}))
            ready = len(c.events("warm.ready"))
            reply = c.call("warm_save", figure="fig-1", panels=["a"])
            r = reply["result"]["panels"]["a"]
            if r["state"] != "warm":
                outcome[label] = r.get("code")
                assert r.get("code") == "removed-override", (label, r)
                c.wait(lambda m: len(c.events("warm.ready")) > ready)  # its worker runs the script again
                continue
            outcome[label] = "exact" if _warm_bytes(project, reply, "a") == cold else "DIVERGED"
            if outcome[label] != "exact":
                diverged.append(label)
    finally:
        c.close()
    print("\n" + name, json.dumps(outcome, indent=1))
    assert not diverged, diverged
