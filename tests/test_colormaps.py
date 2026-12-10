"""The `colormaps` query (0.25.0; SPEC.md, The server, *Colormaps and palettes*) and a style.json
`cmap` matplotlib does not have (reported invalid, the panel still builds).

Expected colours are read from the installed matplotlib in the test (`matplotlib.colormaps`,
`matplotlib.color_sequences`, `rcParams`), never typed in; the answer comes from a child Python, so
the two readers are separate processes. Reproduce: `.venv/bin/python -m pytest tests/test_colormaps.py`.
2026-12-10.
"""

from __future__ import annotations

import io
import json
import re

import matplotlib
from matplotlib.colors import to_hex

from conftest import read
from idofig import cli
from idofig import spec as S
from idofig.build import build
from idofig.colormaps import FAMILIES, STOPS, answer
from idofig.serve import Server

HEX = re.compile(r"#[0-9a-f]{6}")


def _rpc(server, method):
    server.out = io.StringIO()
    server.dispatch({"jsonrpc": "2.0", "id": 1, "method": method, "params": {}})
    return json.loads(server.out.getvalue().splitlines()[-1])


def test_the_answer_is_the_installed_matplotlibs_and_the_same_twice():
    a = answer()
    assert set(a) == {"matplotlib", "stops", "reversed_suffix", "palettes", "colormaps"}
    assert a["matplotlib"] == matplotlib.__version__ and a["stops"] == STOPS == 16
    assert a["palettes"] and a["colormaps"]  # something to check
    every = [c for p in a["palettes"] for c in p["colors"]] + [c for m in a["colormaps"] for c in m["stops"]]
    assert all(HEX.fullmatch(c) for c in every)

    matplotlib.rcdefaults()
    assert a["palettes"][0] == {"name": "default", "colors": [
        to_hex(c) for c in matplotlib.rcParams["axes.prop_cycle"].by_key()["color"]]}
    assert [p["name"] for p in a["palettes"][1:]] == list(matplotlib.color_sequences)
    for p in a["palettes"][1:]:
        assert p["colors"] == [to_hex(c) for c in matplotlib.color_sequences[p["name"]]]

    names = [m["name"] for m in a["colormaps"]]
    assert sorted(names) == sorted(n for n in matplotlib.colormaps if not n.endswith("_r"))
    assert a["reversed_suffix"] == "_r" and all(f"{n}_r" in matplotlib.colormaps for n in names)
    for m in a["colormaps"]:
        cmap = matplotlib.colormaps[m["name"]]
        assert m["stops"] == [to_hex(cmap(i / (STOPS - 1))) for i in range(STOPS)], m["name"]
        assert m["family"] == next((f for f, ns in FAMILIES.items() if m["name"] in ns), "other")
    # family order, the documented order within one, then "other" alphabetically
    order = list(FAMILIES) + ["other"]
    assert [order.index(m["family"]) for m in a["colormaps"]] == sorted(order.index(m["family"]) for m in a["colormaps"])
    other = [m["name"] for m in a["colormaps"] if m["family"] == "other"]
    assert other == sorted(other)
    assert [n for n in names if n in FAMILIES["diverging"]] == [n for n in FAMILIES["diverging"] if n in names]

    assert json.dumps(answer()) == json.dumps(a)


def test_serve_answers_once_and_keeps_it(project, monkeypatch):
    srv = Server(project, out=io.StringIO())
    first = _rpc(srv, "colormaps")["result"]
    assert first == answer()
    monkeypatch.setattr("idofig.colormaps.answer", lambda: 1 / 0)  # a second computation would fail
    assert _rpc(srv, "colormaps")["result"] == first


def test_without_matplotlib_it_is_refused_with_a_code(project, tmp_path, monkeypatch):
    shadow = tmp_path / "shadow" / "matplotlib"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text('raise ImportError("no matplotlib here")\n')
    monkeypatch.setenv("PYTHONPATH", str(shadow.parent))
    srv = Server(project, out=io.StringIO())
    err = _rpc(srv, "colormaps")["error"]
    assert err["data"]["reason"] == "no-matplotlib" and "no matplotlib here" in err["message"]
    assert "traceback" not in err["data"] and srv.colormaps is None


def test_the_cli_verb_prints_the_answer(capsys):
    assert cli.main(["colormaps"]) == 0
    assert json.loads(capsys.readouterr().out) == answer()


def test_a_cmap_matplotlib_lacks_is_invalid_and_the_panel_still_builds(project):
    src = read(project.root / "figures/fig-1/make.py")
    src = src.replace("    ax.legend()\n", "    ax.legend()\n    ax.imshow([[0, 1], [2, 3]], extent=(0, 1, 0, 1))\n")
    (project.root / "figures/fig-1/make.py").write_text(src)
    assert build(project).ok
    style = project.panel_dir("fig-1", "a") / "style.json"
    S.update_style(style, "main.image0", {"cmap": "notacmap"})  # free text at update: no matplotlib there
    rep = build(project)
    assert rep.ok, rep.runs[0].error
    man = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))
    (bad,) = man["style"]["invalid"]
    assert bad["part"] == "main.image0" and bad["prop"] == "cmap" and "notacmap" in bad["reason"]
    S.update_style(style, "main.image0", {"cmap": "magma"})
    assert build(project).ok
    man = json.loads(read(project.panel_dir("fig-1", "a") / "manifest.json"))
    assert man["style"]["invalid"] == [] and man["parts"]["main.image0"]["props"]["cmap"] == "magma"
