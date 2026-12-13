"""Run producers, publish their panels, compose figures, and know what is stale.

The lock (``figures/<id>/figure.lock.json``) records what each panel was built from:
the producer's command, the sha256 of every file it declared or imported from the
project, the journal preset, the panel's size and its style.json. ``status`` compares
that record with the files as they are now, so it can say *why* a panel is stale.

Producers run from the project root with::

    IDOFIG_ROOT        the project root
    IDOFIG_FIGURE      the figure id
    IDOFIG_OUTPUT_DIR  a private staging directory; nothing is published until the run succeeds
    IDOFIG_ONLY        the panels wanted, when only some are stale
    IDOFIG_PRODUCER    the producer running (its `draws` names and `unplaced` panels apply)

A failed run leaves every published file exactly as it was.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue
from typing import Callable

from . import journals as J
from . import pieces as PC
from . import spec as S
from ._version import __version__
from .advise import editability
from .compose import compose
from .errors import IdofigError
from .fsutil import dump_json, read_json, rel, sha256_file, sha256_json, write_atomic, write_json
from .project import Project
from .units import PT_PER_MM

Event = Callable[[dict], None]
LOCK_SCHEMA = 1
# How idofig draws a panel, as a number: bump it in a release that changes the bytes of a panel
# whose producer, inputs, size and style did not (2, 0.3.0: named rasterized parts grouped, a 3D
# z axis named, gid'd backgrounds marked with their role, no box for what is never drawn, boxes
# for collections, text boxes in the SVG's metrics, tick values). Without it 0.2.2's panels read
# fresh while `check` failed them. The lock records per panel `render`, from the manifest of the idofig that drew it (a producer's
# `run` may name an interpreter with its own), and `builder_render`, the builder's. Drawn under
# another number, a panel is stale only while its builder's differs too; otherwise the producer's
# own idofig drew it, and a rebuild changes nothing (stale, it was rebuilt forever): a warning.
# 3, 0.9.0: common artist geometry. 4, 0.10.0: data attributes on bars and marks, named gridlines.
# 5, 0.11.0: a 3D axes' role is `axes3d` and its props carry its view (a 3D panel's manifest
# changed with no input changed: unbumped, `check` failed it as not reproducible); a gid'd axes
# has its role, not `author`. 6, 0.12.0: a mesh of more than 100 000 faces is drawn simplified
# (`idofig.mesh(max_faces=)`), and a mesh part's manifest carries `file_faces`/`file_vertices`:
# a mesh panel drawn by 0.11.0 is drawn otherwise with no input changed. 7, 0.14.0: an
# annotation's arrow, what a script draws on the figure itself and an inset axes with everything
# in it are parts — their groups in panel.svg take ids and the manifest lists them, so a panel
# with any of them is drawn otherwise with no input changed (and only a rebuild gives a canvas
# their names). 8, 0.15.0: a line of at most 64 points lists its drawn `vertices` in the manifest
# (where a canvas puts a handle on each): every panel with such a line has another manifest with
# no input changed. 9, 0.20.0: a re-boxed axes of fixed aspect is drawn from its top-left corner, a
# moved inset and a colorbar follow a re-boxed axes, and a limit is the lowest/highest value shown:
# a panel with any of them is drawn otherwise with no input changed. 10, 0.21.0: a picture
# `idofig.image` placed keeps its aspect when re-boxed (w_mm/h_mm), as an image axes does: one
# re-boxed under 9 was stretched to the box, with no input changed. 11, 0.22.0: twins re-box as one
# frame (a w_mm on the second twin was dropped), and a manifest warns of a shared colorbar or an inset
# that does not follow a re-box: such a panel is drawn, or described, otherwise with no input changed.
# 12, 0.23.0: an explicit `dx_mm`/`dy_mm` of 0 on one of two twins is a value — the twins disagree, the
# first's applies and a warning says so (11 dropped the 0 and applied the other twin's move unsaid).
# 13, 0.24.0: every manifest says what the script itself set — an axes' `script` (its limits, its frame's
# size), a legend's `script` (its entries) — and the panel's `grid`: every panel's manifest changes with no
# input changed (its panel.svg does not), and `check` compares manifests.
# 14, 0.26.0: an override on a whole bar, hist, errorbar or stem series restyles its legend key, and a
# colorbar's solids keep their name (and its own overrides) when its image's or collection's override
# (`cmap`, `vmin` or `vmax`) draws them anew: such a panel is drawn otherwise with no input changed; a panel
# with neither is not.
# 15, 0.26.1: a legend key follows the series it was made from, never one sharing its label: a twin's or a
# proxy's key that shared the label is no longer restyled, and a renamed entry's now is. A panel with a
# whole-series override is drawn otherwise with no input changed; a panel with none is not.
# 16, 0.27.0: a colorbar's dividers and extend triangles are `<cbar>.dividers` and `<cbar>.extend.lower/upper`
# (their groups' ids in panel.svg change), an RGB(A) image records no colormap, an axes drawn with axis("off")
# lists no tick label or gridline, and the manifest records a colorbar's `follows`, a legend entry's `proxy` and
# an unregistered colormap's `cmap_stops`: every panel's manifest changes with no input changed.
# 17, 0.28.1: a colorbar's extend triangle keeps its own override through a `cmap` override that redraws it, a
# labelled hist is the group `<axes>.series.<label>` (was `bars<n>` plus its first bar), a colorbar without edges
# lists no `.dividers`, a collection whose marks are all one colour has that colour, and a registered,
# builtin-named or translucent script colormap carries its `cmap_stops`: such a panel is drawn, or described,
# otherwise with no input changed; a panel with none of them is not (its manifest's `render` alone changes).
# 18, 0.30.0: the error bars of `bar(yerr=…)` are `<series>.errorbar` (their ids in panel.svg change), a `color` on
# a line moves the markers drawn in its colour and an errorbar cap's markers with it, and the manifest lists a
# part's colours no pixel shows (`undrawn`): such a panel is drawn, or described, otherwise with no input changed; a
# panel with none of them is not (its manifest's `render` alone changes).
# 19, 0.31.0: a `cmap`/`vmin`/`vmax` override keeps the ticks and labels of the colorbar that follows it (its tick
# parts keep their names); a legend's keys are parts (`<legend>.<entry>.key`: their SVG ids change); an electrode
# is a group with a `.disc`; a topomap's mask line takes its dots' colour; an undrawn colorbar divider and a
# `colors=` contour's colormap are no longer listed, nor a mesh's edgecolor/linewidth/size or a 3D axes' limits
# (refused by role). Panels with none of these draw the same bytes.
RENDER = 19


def drawn_under(manifest: dict) -> int:
    """The render number of the idofig that wrote ``manifest`` (1: idofig 0.2.x), or that
    drew a lock's panel entry."""
    render = manifest.get("render", 1)
    return render if isinstance(render, int) and not isinstance(render, bool) else 1


def _drawn_by(entry: dict) -> str:
    """The idofig that drew a lock's panel entry, as a reason names it (an entry with no version
    was written by 0.2.x, or its producer's idofig recorded none)."""
    if entry.get("idofig"):
        return f"idofig {entry['idofig']}"
    drawn = drawn_under(entry)
    return "idofig 0.2.x" if drawn == 1 else f"{'an older' if drawn < RENDER else 'a newer'} idofig"


# ----------------------------------------------------------------------------- lock


def lock_path(project: Project, fid: str) -> Path:
    return project.figure_dir(fid) / "figure.lock.json"


def read_lock(project: Project, fid: str) -> dict:
    p = lock_path(project, fid)
    try:
        doc = read_json(p)
        if isinstance(doc, dict) and doc.get("schema") == LOCK_SCHEMA:
            doc.setdefault("producers", {})
            doc.setdefault("panels", {})
            return doc
    except (FileNotFoundError, ValueError):
        pass
    return {"schema": LOCK_SCHEMA, "figure": fid, "producers": {}, "panels": {}}


def write_lock(project: Project, fid: str, lock: dict) -> None:
    lock["producers"] = dict(sorted(lock["producers"].items()))
    lock["panels"] = dict(sorted(lock["panels"].items()))
    path = lock_path(project, fid)
    text = dump_json(lock)
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except FileNotFoundError:
        pass
    write_atomic(path, text)


@contextlib.contextmanager
def project_lock(project: Project):
    """One builder per project at a time (the app's server and a terminal may both build)."""
    path = project.state_dir / "build.lock"
    with open(path, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


@contextlib.contextmanager
def edit_lock(project: Project):
    """One writer of figure.json / style.json per project at a time.

    Every edit reads fresh, merges and writes atomically, but read-merge-write is not atomic
    across processes: SUNA's long-lived `serve` and an agent's one-shot `idofig rpc` (or a
    terminal's `idofig style`) could both read the same style.json, and the second write
    silently dropped the first one's entry. The undo pre-image (`before`) and `restore`'s
    sha check are read under the same lock, so neither can interleave with another writer.
    A separate file from build.lock so an edit never waits on a long build."""
    path = project.state_dir / "edit.lock"
    with open(path, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# ----------------------------------------------------------------------------- fingerprints


def _producer_files(project: Project, producer: dict, discovered: list[str]) -> dict[str, str | None]:
    root = project.root
    files: set[str] = set()
    missing: set[str] = set()
    for arg in producer.get("run", [])[1:]:
        p = (root / arg)
        if p.suffix and p.is_file():
            try:
                files.add(rel(p.resolve(), root))
            except ValueError:
                pass
    for pattern in producer.get("inputs", []):
        hits = [p for p in root.glob(pattern) if p.is_file()]
        if not hits:
            missing.add(pattern)
        for p in hits:
            files.add(rel(p, root))
    for d in discovered:
        files.add(d)
    out: dict[str, str | None] = {f: sha256_file(root / f) for f in sorted(files)}
    for m in sorted(missing):
        out[m] = None
    return out


def _journal_sha(project: Project, doc: dict) -> str:
    return sha256_json(J.load(doc.get("journal") or project.journal, str(project.root)))


def _shared(producer: dict, files: dict, journal_sha: str) -> str:
    # `unplaced` (0.18.0) only when there is one, so a lock written before reads as it did: the
    # sizes a script draws its discarded panels at reach every panel it lays out from them.
    un = {"unplaced": producer["unplaced"]} if producer.get("unplaced") else {}
    return sha256_json({"run": producer.get("run"), "files": files, "journal": journal_sha, **un})


def _panel_own(project: Project, fid: str, doc: dict, pid: str) -> dict:
    entry = S.panel_entry(doc, pid) or {}
    place = entry.get("place", {})
    return {
        "size": [round(float(place.get("w", 0)), 3), round(float(place.get("h", 0)), 3)],
        "style": sha256_file(project.panel_dir(fid, pid) / "style.json"),
        # which of its script's panels it is (0.18.0; only when not its own id): removed and added
        # back under one id drawing another name, a panel read fresh with the old drawing
        **({"draws": entry["draws"]} if "draws" in entry else {}),
    }


# ----------------------------------------------------------------------------- status


@dataclass
class PanelStatus:
    id: str
    state: str  # fresh | stale | missing | image | orphan | failed | piece | detached (a piece's)
    producer: str | None = None
    piece: dict | None = None  # a piece's {of, part} (0.17.0)
    unused: bool | None = None  # hidden and shown by no piece: it runs for nothing (0.19.0)
    cost: str | None = None  # the producer's: cheap (apps may rebuild it automatically) or expensive
    reasons: list[str] = field(default_factory=list)  # the words (kept for older readers)
    causes: list[dict] = field(default_factory=list)  # the contract (0.23.0): {code, text}, one per reason
    detached_styles: list[str] = field(default_factory=list)
    invalid_styles: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # What a canvas cannot refine by name, read from the manifest (0.27.0, advise.py): {code, part, text}
    advisory: list[dict] = field(default_factory=list)
    error: str | None = None

    def to_json(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], {})} | {"id": self.id, "state": self.state}

    def why(self, code: str, text: str) -> None:
        """One reason it is not fresh: the words, and the code a GUI matches instead (``CAUSES``)."""
        assert code in CAUSES, code
        self.reasons.append(text)
        self.causes.append({"code": code, "text": text})


# Every reason a panel is not fresh, one code each (SPEC.md, figure.lock.json, *Why a panel is stale*).
CAUSES = ("not-built", "never-built", "no-producer", "image-missing", "script-changed", "input-changed",
          "input-added", "input-dropped", "input-missing", "command-changed", "journal-changed", "unplaced-changed",
          "inputs-older", "resized", "style-changed", "draws-changed", "svg-edited", "render", "failed-changed",
          "piece-detached", "piece-missing", "piece-stale")


@dataclass
class FigureStatus:
    id: str
    panels: list[PanelStatus] = field(default_factory=list)
    figure_svg: str = "fresh"  # fresh | stale | missing
    detached_annotations: list[dict] = field(default_factory=list)
    pieces: list[dict] = field(default_factory=list)  # compose's: where each piece is, or why not
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def stale(self) -> bool:
        return self.figure_svg != "fresh" or any(p.state in {"stale", "missing", "failed"} for p in self.panels)

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "stale": self.stale,
            "figure_svg": self.figure_svg,
            "panels": [p.to_json() for p in self.panels],
            "detached_annotations": self.detached_annotations,
            "pieces": self.pieces,
            "warnings": self.warnings,
            **({"error": self.error} if self.error else {}),
        }


def _failures(project: Project) -> dict:
    try:
        return read_json(project.state_dir / "state.json")
    except (FileNotFoundError, ValueError):
        return {}


def _record_failure(project: Project, fid: str, prid: str, message: str | None,
                    fingerprint: str | None = None) -> None:
    state = _failures(project)
    fig = state.setdefault(fid, {})
    if message is None:
        if prid not in fig:
            if not fig:
                state.pop(fid, None)
            return
        fig.pop(prid, None)
        if not fig:
            state.pop(fid, None)
    else:
        fig[prid] = {"error": message[-4000:], "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                     "fingerprint": fingerprint}
    write_json(project.state_dir / "state.json", state)


def _fingerprint(shared: str, own: dict[str, dict]) -> str:
    """Everything a producer's run depended on: a failure is only final for these inputs."""
    return sha256_json({"shared": shared, "own": own})


def _describe(before: dict, now: dict, scripts: set[str] = frozenset()) -> list[tuple[str, str]]:
    """What changed between two producers' file fingerprints, as ``(code, text)``; ``scripts`` are the
    files its ``run`` names (a change there is ``script-changed``)."""
    reasons = []
    for f in sorted(set(before) | set(now)):
        a, b = before.get(f), now.get(f)
        if a == b:
            continue
        if f not in before:
            reasons.append(("input-added", f"new input {f}"))
        elif f not in now:
            reasons.append(("input-dropped", f"{f} is no longer an input"))
        elif b is None:
            reasons.append(("input-missing", f"{f} is missing"))
        else:
            reasons.append(("script-changed" if f in scripts else "input-changed", f"{f} changed"))
    return reasons


def _versions(lock: dict, prid: str) -> dict:
    """The idofig and matplotlib a producer was last built with: what a remembered warm divergence holds for."""
    bw = lock["producers"].get(prid, {}).get("built_with") or {}
    return {"idofig": bw.get("idofig"), "matplotlib": bw.get("matplotlib")}


def figure_status(project: Project, fid: str) -> FigureStatus:
    st = FigureStatus(id=fid)
    try:
        doc = S.load_figure(project.figure_json(fid))
    except IdofigError as exc:
        st.error = str(exc)
        st.figure_svg = "stale"
        return st
    lock = read_lock(project, fid)
    failures = _failures(project).get(fid, {})
    journal_sha = _journal_sha(project, doc)
    current_files: dict[str, dict] = {}
    for pr in doc.get("producers", []):
        discovered = lock["producers"].get(pr["id"], {}).get("discovered", [])
        current_files[pr["id"]] = _producer_files(project, pr, discovered)

    for pn in doc.get("panels", []):
        pid = pn["id"]
        if "piece" in pn:
            # Never built: what it shows is its source's drawing, whose state is its own entry. Its
            # state here is compose's (piece, detached or missing), set below.
            st.panels.append(PanelStatus(pid, "piece", piece={"of": pn["piece"]["of"], "part": pn["piece"]["part"]}))
            continue
        if "image" in pn:
            ok = (project.root / pn["image"]).is_file()
            ps = PanelStatus(pid, "image" if ok else "missing")
            if not ok:
                ps.why("image-missing", f"{pn['image']} not found")
            st.panels.append(ps)
            continue
        pr = S.producer_of(doc, pid)
        ps = PanelStatus(pid, "fresh", producer=pr["id"] if pr else None,
                         cost=pr.get("cost", "cheap") if pr else None)
        render_note = None
        pdir = project.panel_dir(fid, pid)
        svg_sha = sha256_file(pdir / "panel.svg")
        entry = lock["panels"].get(pid)
        if pr is None:
            ps.state = "orphan" if svg_sha else "missing"
            ps.why("no-producer", "no producer draws this panel")
        elif pr["id"] in failures:
            failure = failures[pr["id"]]
            ps.error = failure["error"]
            now = _fingerprint(_shared(pr, current_files[pr["id"]], journal_sha),
                               {q: _panel_own(project, fid, doc, q) for q in pr["panels"]})
            if failure.get("fingerprint") in (None, now):
                ps.state = "failed"
        if pr is not None and ps.state == "fresh":
            if svg_sha is None:
                ps.state = "missing"
                ps.why("not-built", "not built yet")
            elif entry is None:
                ps.state = "stale"
                ps.why("never-built", "never built by idofig")
            else:
                files = current_files[pr["id"]]
                if _shared(pr, files, journal_sha) != entry.get("shared"):
                    ps.state = "stale"
                    before = lock["producers"].get(pr["id"], {}).get("files", {})
                    scripts = {rel((project.root / a).resolve(), project.root) for a in pr.get("run", [])[1:]
                               if (project.root / a).is_file() and project.root in (project.root / a).resolve().parents}
                    why = _describe(before, files, scripts)
                    if lock["producers"].get(pr["id"], {}).get("run") != pr.get("run"):
                        why.insert(0, ("command-changed", "the producer's command changed"))
                    if lock["producers"].get(pr["id"], {}).get("journal") != journal_sha:
                        why.insert(0, ("journal-changed", "the journal preset changed"))
                    if lock["producers"].get(pr["id"], {}).get("unplaced") != pr.get("unplaced"):
                        why.insert(0, ("unplaced-changed", "the producer's unplaced panels changed"))
                    for code, text in why or [("inputs-older", "built from older inputs than the rest of its producer")]:
                        ps.why(code, text)
                own = _panel_own(project, fid, doc, pid)
                if own["size"] != entry.get("size"):
                    ps.state = "stale"
                    ps.why("resized", f"resized to {own['size'][0]:g}×{own['size'][1]:g} mm")
                if own["style"] != entry.get("style"):
                    ps.state = "stale"
                    ps.why("style-changed", "style.json changed")
                if own.get("draws") != entry.get("draws"):
                    ps.state = "stale"
                    ps.why("draws-changed", f"now draws its script's {own.get('draws', pid)!r}")
                if svg_sha != entry.get("svg"):
                    ps.state = "stale"
                    ps.why("svg-edited", "panel.svg was changed outside idofig")
                drawn = drawn_under(entry)  # a lock without one was written by 0.2.x
                if drawn != RENDER:
                    who = _drawn_by(entry)
                    if entry.get("builder_render", drawn) != RENDER:  # see RENDER
                        ps.state = "stale"
                        ps.why("render", f"drawn by {who}; idofig {__version__} may draw it differently")
                    else:
                        # After that idofig is upgraded the panel still reads fresh (the lock
                        # cannot see it), so the step names the forced build that redraws it. 0.2.x
                        # (render 1) reads figure.json in the producer too (`idofig.panels()`) and
                        # refuses a 3: once a letter was moved, every rebuild failed with a bare
                        # "schema must be 2" that named no cause.
                        what = ("cannot read this figure.json (schema 3: a letter offset or colour), so its "
                                "next build fails" if drawn == 1 and doc["schema"] == 3
                                else f"draws panels differently from idofig {__version__}")
                        render_note = (f"drawn by {who}, the one its producer's run uses, which {what}: "
                                       + (f"upgrade idofig where the producer runs, then `idofig build --force {fid}`"
                                          if drawn < RENDER else "upgrade the idofig that builds"))
            if ps.error is not None:
                if ps.state == "fresh":
                    ps.error = None  # the inputs went back to what the published panel was built from
                else:
                    ps.why("failed-changed", "changed since the last failed build")
        try:
            man = read_json(pdir / "manifest.json")
            ps.detached_styles = list(man.get("style", {}).get("detached", []))
            ps.invalid_styles = list(man.get("style", {}).get("invalid", []))
            ps.warnings = list(man.get("warnings", []))
            if drawn_under(man) == RENDER:  # advice on what this idofig drew; an older drawing is stale
                ps.advisory = editability(man)
        except (FileNotFoundError, ValueError):
            pass
        if render_note:
            ps.warnings.append(render_note)
        if pr is not None:
            from .warm import diverged  # stdlib only

            for (who, kind), d in sorted(diverged(project, fid, pr["id"], _shared(pr, current_files[pr["id"]], journal_sha),
                                                  versions=_versions(lock, pr["id"])).items()):
                # Remembered until its script, inputs, idofig or matplotlib change (0.22.0; per panel, 0.23.0): an
                # editor offers no warm preview of such an edit.
                if who in (pid, "*"):
                    ps.warnings.append(f"edits are not previewed warm ({kind}): {d['reason']}")
        if pn.get("hidden") and not S.has_pieces(doc, pid):
            # Left behind when its last piece moved away or was removed: never removed silently, so
            # said here, where an editor can offer to remove it.
            ps.unused = True
            ps.warnings.append("hidden and shown by no piece: its script still runs on every build — remove "
                               "the panel, or show it (hide false)")
        st.panels.append(ps)

    try:
        result = compose(project, fid, write=False)
        st.detached_annotations = result.detached
        st.pieces = result.pieces
        st.warnings.extend(result.warnings)
        if project.journal_note:
            st.warnings.append(project.journal_note)
        by_piece = {pc["id"]: pc for pc in result.pieces}
        for ps in st.panels:
            if ps.piece is not None and by_piece[ps.id]["state"] != "placed":
                ps.state = by_piece[ps.id]["state"]
                ps.why(f"piece-{ps.state}", by_piece[ps.id]["reason"])
        try:
            on_disk = (project.figure_dir(fid) / "figure.svg").read_text(encoding="utf-8")
            st.figure_svg = "fresh" if on_disk == result.svg else "stale"
        except FileNotFoundError:
            st.figure_svg = "missing"
    except IdofigError as exc:
        st.error = str(exc)
        st.figure_svg = "stale"
    return st


def status(project: Project, figure_ids: list[str] | None = None) -> list[FigureStatus]:
    return [figure_status(project, fid) for fid in (figure_ids or project.figure_ids())]


# ----------------------------------------------------------------------------- running producers


def _argv(producer: dict) -> list[str]:
    argv = list(producer["run"])
    if argv[0] in {"python", "python3"}:
        argv[0] = sys.executable
    return argv


def producer_env(project: Project, fid: str, doc: dict, producer: dict, panels: list[str], staging: Path) -> dict:
    """The environment a producer runs in (SPEC.md, Running a producer); a warm worker (0.22.0) runs in
    the same one, so what it draws is what a build draws."""
    env = dict(os.environ)
    env.update({
        "IDOFIG_ROOT": str(project.root),
        "IDOFIG_FIGURE": fid,
        "IDOFIG_OUTPUT_DIR": str(staging),
        "IDOFIG_PRODUCER": producer["id"],  # which producer's names and unplaced panels apply (0.16.0)
        "MPLBACKEND": "Agg",
        "PYTHONHASHSEED": "0",
        "PYTHONUNBUFFERED": "1",
    })
    if set(panels) != set(producer["panels"]):
        env["IDOFIG_ONLY"] = ",".join(panels)
    else:
        env.pop("IDOFIG_ONLY", None)
    if doc.get("journal"):
        env["IDOFIG_JOURNAL"] = doc["journal"]
    return env


@dataclass
class RunResult:
    producer: str
    panels: list[str]
    ok: bool
    seconds: float
    output: str = ""
    error: str | None = None


def run_producer(project: Project, fid: str, doc: dict, producer: dict, panels: list[str], *,
                 staging: Path, on_event: Event | None = None, timeout: float | None = None,
                 cancelled: Callable[[], bool] | None = None) -> RunResult:
    staging.mkdir(parents=True, exist_ok=True)
    env = producer_env(project, fid, doc, producer, panels, staging)
    argv = _argv(producer)
    t0 = time.perf_counter()
    lines: list[str] = []
    emit = on_event or (lambda e: None)
    emit({"event": "producer.start", "figure": fid, "producer": producer["id"], "panels": panels, "argv": argv})
    try:
        proc = subprocess.Popen(argv, cwd=project.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
    except OSError as exc:
        return RunResult(producer["id"], panels, False, 0.0, error=f"cannot start {argv[0]!r}: {exc}")
    limit = timeout or producer.get("timeout_s")
    assert proc.stdout is not None
    queue: Queue[str | None] = Queue()

    def pump() -> None:
        for raw in proc.stdout:  # type: ignore[union-attr]
            queue.put(raw.rstrip("\n"))
        queue.put(None)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()

    def drain(block: bool) -> bool:
        """Forward output lines; True once the stream has ended."""
        while True:
            try:
                line = queue.get(timeout=0.05) if block else queue.get_nowait()
            except Empty:
                return False
            if line is None:
                return True
            lines.append(line)
            emit({"event": "producer.output", "figure": fid, "producer": producer["id"], "line": line})
            block = False

    ended = False
    while not ended:
        ended = drain(block=True)
        if cancelled and cancelled():
            proc.kill()
            proc.wait()
            return RunResult(producer["id"], panels, False, time.perf_counter() - t0, "\n".join(lines),
                             error="cancelled")
        if limit and time.perf_counter() - t0 > limit:
            proc.kill()
            proc.wait()
            return RunResult(producer["id"], panels, False, time.perf_counter() - t0, "\n".join(lines),
                             error=f"timed out after {limit:g} s")
    proc.wait()
    reader.join(timeout=1)
    output = "\n".join(lines)
    seconds = time.perf_counter() - t0
    if proc.returncode != 0:
        tail = "\n".join(lines[-40:])
        return RunResult(producer["id"], panels, False, seconds, output,
                         error=f"exited with code {proc.returncode}\n{tail}")
    for pid in panels:
        svg = staging / pid / "panel.svg"
        if not svg.is_file() or not (staging / pid / "manifest.json").is_file():
            return RunResult(producer["id"], panels, False, seconds, output,
                             error=f"did not write panel {pid!r} (does it call idofig.save() for every panel it declares?)")
        try:
            ET.fromstring(svg.read_bytes())
        except ET.ParseError as exc:
            return RunResult(producer["id"], panels, False, seconds, output,
                             error=f"panel {pid!r}: the SVG is not well-formed ({exc})")
    return RunResult(producer["id"], panels, True, seconds, output)


def _versions_from(staging: Path) -> tuple[list[str], dict, dict]:
    try:
        run = read_json(staging / "_run.json")
        return list(run.get("discovered", [])), dict(run.get("versions", {})), dict(run.get("drew") or {})
    except (FileNotFoundError, ValueError):
        return [], {}, {}


def _record_build(project: Project, fid: str, doc: dict, producer: dict, panels: list[str], discovered: list[str],
                  versions: dict, lock: dict, *, before: dict | None = None, drew: dict | None = None) -> None:
    """Record what ``panels`` were built from.

    ``before`` holds the fingerprints taken *before* the producer ran (``files``, ``own``,
    ``journal``). An input edited while the producer was running must leave the panel stale,
    so the lock records what the run saw, never what is on disk after it.

    ``drew`` (0.26.3, ``_run.json``; absent from an older producer's idofig): each panel's style and size as its
    save read them — an edit landing between ``before`` and the save was drawn, and a warm result of the
    fingerprinted file, compared with that drawing, was remembered as a divergence.
    """
    journal_sha = before["journal"] if before else _journal_sha(project, doc)
    files = _producer_files(project, producer, discovered)
    if before:
        files = {f: before["files"].get(f, h) if f in before["files"] else h for f, h in files.items()}
    lock["producers"][producer["id"]] = {
        "run": producer["run"],
        "files": files,
        "journal": journal_sha,
        "discovered": discovered,
        "built_with": versions,
        **({"unplaced": producer["unplaced"]} if producer.get("unplaced") else {}),
    }
    shared = _shared(producer, files, journal_sha)
    for pid in panels:
        pdir = project.panel_dir(fid, pid)
        own = before["own"][pid] if before else _panel_own(project, fid, doc, pid)
        d = (drew or {}).get(pid) or {}
        own = {**own, **({"style": d["style"]} if "style" in d else {}),  # None: drawn with no style.json
               **({"size": d["size"]} if d.get("size") is not None else {})}
        try:  # just written, by the producer's own idofig maybe: 0.2.2 wrote a NaN into some
            drawn = drawn_under(read_json(pdir / "manifest.json"))
        except ValueError:
            drawn = 1
        lock["panels"][pid] = {
            "producer": producer["id"],
            "shared": shared,
            "size": own["size"],
            "style": own["style"],
            **({"draws": own["draws"]} if "draws" in own else {}),
            "svg": sha256_file(pdir / "panel.svg"),
            "manifest": sha256_file(pdir / "manifest.json"),
            # What drew it and what built it (see RENDER): recorded as the builder's, the 0.2.2
            # panels of a producer whose run names a venv with idofig 0.2.2 showed fresh. Per panel,
            # as `render` is: read from the producer's `built_with`, which a build of some of its
            # panels (`only`) rewrites, the others' reason named the new idofig as what drew them.
            "render": drawn,
            "builder_render": RENDER,
            "idofig": versions.get("idofig"),
        }
    known = {p["id"] for p in doc.get("panels", [])}
    for pid in list(lock["panels"]):
        if pid not in known:
            del lock["panels"][pid]
    for prid in list(lock["producers"]):
        if prid not in {p["id"] for p in doc.get("producers", [])}:
            del lock["producers"][prid]


def current_versions() -> dict:
    import importlib.metadata as md

    out = {"python": platform.python_version(), "idofig": __version__}
    for pkg in ("matplotlib", "numpy"):
        try:
            out[pkg] = md.version(pkg)
        except md.PackageNotFoundError:
            pass
    # What draws an idofig.neuro panel (0.13.0), when the producer imported it: its interpolation
    # and its file readers are part of what the panel's bytes depend on.
    for pkg in ("mne", "nibabel"):
        if pkg in sys.modules:
            try:
                out[pkg] = md.version(pkg)
            except md.PackageNotFoundError:
                pass
    return out


@dataclass
class BuildReport:
    figures: list[str] = field(default_factory=list)
    runs: list[RunResult] = field(default_factory=list)
    composed: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.runs)

    def to_json(self) -> dict:
        return {
            "ok": self.ok,
            "figures": self.figures,
            "runs": [
                {"producer": r.producer, "panels": r.panels, "ok": r.ok, "seconds": round(r.seconds, 3),
                 **({"error": r.error} if r.error else {})}
                for r in self.runs
            ],
            "composed": self.composed,
        }


def build(project: Project, figure_ids: list[str] | None = None, *, only: list[str] | None = None,
          force: bool = False, on_event: Event | None = None, cancelled: Callable[[], bool] | None = None,
          timeout: float | None = None, include_expensive: bool = True, retry_failed: bool = True) -> BuildReport:
    """Rebuild stale panels (all of ``only`` when given, everything with ``force``) and recompose.

    ``retry_failed=False`` is for automatic builds: a producer that failed on exactly these
    inputs is not run again until something it depends on changes.
    """
    rebuild = {"stale", "missing", "failed"} if retry_failed else {"stale", "missing"}
    report = BuildReport()
    emit = on_event or (lambda e: None)
    with project_lock(project):
        for fid in figure_ids or project.figure_ids():
            doc = S.load_figure(project.figure_json(fid))
            st = figure_status(project, fid)
            by_id = {p.id: p for p in st.panels}
            lock = read_lock(project, fid)
            for producer in doc.get("producers", []):
                wanted = [pid for pid in producer["panels"]
                          if (only is None or pid in only)
                          and (force or only is not None or by_id.get(pid) is None
                               or by_id[pid].state in rebuild)]
                if not wanted:
                    if all(by_id.get(pid) is not None and by_id[pid].state == "fresh" for pid in producer["panels"]):
                        _record_failure(project, fid, producer["id"], None)
                    continue
                if not include_expensive and producer.get("cost") == "expensive" and not force and only is None:
                    emit({"event": "producer.skipped", "figure": fid, "producer": producer["id"],
                          "reason": "expensive producers wait for an explicit build"})
                    continue
                staging = project.state_dir / "staging" / f"{fid}-{producer['id']}-{uuid.uuid4().hex[:8]}"
                journal_sha = _journal_sha(project, doc)
                prev = lock["producers"].get(producer["id"], {}).get("discovered", [])
                before = {"journal": journal_sha, "files": _producer_files(project, producer, prev),
                          "own": {q: _panel_own(project, fid, doc, q) for q in producer["panels"]}}
                try:
                    result = run_producer(project, fid, doc, producer, wanted, staging=staging, on_event=emit,
                                          timeout=timeout, cancelled=cancelled)
                    report.runs.append(result)
                    if result.ok:
                        for pid in wanted:
                            dest = project.panel_dir(fid, pid)
                            dest.mkdir(parents=True, exist_ok=True)
                            os.replace(staging / pid / "panel.svg", dest / "panel.svg")
                            os.replace(staging / pid / "manifest.json", dest / "manifest.json")
                        discovered, versions, drew = _versions_from(staging)
                        _record_build(project, fid, doc, producer, wanted, discovered, versions, lock, before=before,
                                      drew=drew)
                        _record_failure(project, fid, producer["id"], None)
                    elif result.error != "cancelled":
                        shared = _shared(producer, before["files"], journal_sha)
                        _record_failure(project, fid, producer["id"], result.error,
                                        _fingerprint(shared, before["own"]))
                    emit({"event": "producer.done", "figure": fid, "producer": producer["id"], "ok": result.ok,
                          "seconds": round(result.seconds, 3), **({"error": result.error} if result.error else {})})
                finally:
                    shutil.rmtree(staging, ignore_errors=True)
            composed = compose(project, fid, write=True)
            lock["figure_svg"] = sha256_file(composed.path)
            write_lock(project, fid, lock)
            report.figures.append(fid)
            report.composed.append({"figure": fid, **composed.to_json()})
            emit({"event": "figure.composed", "figure": fid, **composed.to_json()})
    return report


def after_direct_run(project: Project, fid: str, panels: list[str], script: Path | None,
                     discovered: list[str]) -> str:
    """A producer ran outside ``idofig build`` and published panels in place: record it
    in the lock (when a declared producer drew them) and recompose the figure."""
    doc = S.load_figure(project.figure_json(fid))
    with project_lock(project):
        lock = read_lock(project, fid)
        owners = {S.producer_of(doc, pid)["id"] for pid in panels if S.producer_of(doc, pid)}
        for prid in owners:
            producer = next(p for p in doc["producers"] if p["id"] == prid)
            mine = [pid for pid in panels if pid in producer["panels"]]
            _record_build(project, fid, doc, producer, mine, discovered, current_versions(), lock)
            _record_failure(project, fid, prid, None)
        composed = compose(project, fid, write=True)
        lock["figure_svg"] = sha256_file(composed.path)
        write_lock(project, fid, lock)
    return str(composed.path)


# ----------------------------------------------------------------------------- check


@dataclass
class CheckReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_json(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings}


# Kinds whose box is the ink a reader sees. A data mark is clipped to its axes but boxed
# unclipped (every zoomed plot would be flagged for data nobody sees), so it is not checked.
_INK_KINDS = {"text", "legend", "axes"}
_INK_TOLERANCE_MM = 0.2  # a spine's half-width at the panel edge is ~0.1 mm and is not a finding


def compliance(project: Project, fid: str, doc: dict) -> tuple[list[str], list[str]]:
    """The journal's figure rules on what was drawn, and ink drawn outside its panel's box.
    Findings name ``<figure>/<panel>: <part> is …`` so an editor can select the part."""
    errors: list[str] = []
    warnings: list[str] = []
    journal = J.load(doc.get("journal") or project.journal, str(project.root))
    jname = journal.get("name") or journal.get("id")
    lo, hi = journal.get("minFontPt"), journal.get("maxFontPt")
    lw = journal.get("lineWeightPt") or {}
    width = J.width_mm(journal, doc["width"])
    presets = {k: v for k, v in (journal.get("widthPresetsMm") or {}).items() if v}
    if "mm" in doc["width"] and presets and not any(abs(width - v) < 0.5 for v in presets.values()):
        warnings.append(f"{fid}: width {width:g} mm matches none of {jname}'s widths "
                        f"({', '.join(f'{k} {v:g} mm' for k, v in presets.items())})")
    # The journal's maxHeightMm is a cap on the fitted height; compose reports exceeding it,
    # advisory (user decision 2026-09-24: sizes fit the content, journal and column are maxima).
    # Letters are figure text, held to the journal's floor but not its ceiling: no preset states a
    # label size, and labels are set larger than the text they label (8 pt over Nature's 7; D4).
    letters = J.letter_style(journal, doc.get("letters"))
    size = float(letters["size_pt"])  # validated: a positive number
    if (letters.get("show", True) and lo is not None and size < lo - 1e-6
            and any(pn.get("letter") for pn in doc.get("panels", []))):
        warnings.append(f"{fid}: panel letters are {size:g} pt; {jname} requires at least {lo:g} pt")
    for pn in doc.get("panels", []):
        if "piece" in pn:  # its parts are its source's, checked there
            continue
        try:
            man = read_json(project.panel_dir(fid, pn["id"]) / "manifest.json")
        except (FileNotFoundError, ValueError):
            continue
        parts = man.get("parts", {})
        # A hidden panel prints only what its pieces show (0.17.0): each part is read where it is
        # placed, its finding named by the first piece that shows it, so an editor selects that
        # piece; a part no piece shows is not printed and breaks no rule. Its ink is not held to the
        # panel's box, which prints nowhere: a piece shows its part's whole box.
        shown_in: dict[str, str] | None = None
        if pn.get("hidden"):
            shown_in = {}
            try:  # what the drawing nests in a part's group is that part's, as compose cuts it
                inside = PC.nesting((project.panel_dir(fid, pn["id"]) / "panel.svg").read_text(encoding="utf-8"),
                                    "", parts)
            except FileNotFoundError:
                inside = {}
            for q in reversed(S.has_pieces(doc, pn["id"])):
                q_part = S.panel_entry(doc, q)["piece"]["part"]
                if q_part in parts:
                    shown_in |= dict.fromkeys(PC.members(parts, q_part, inside), q)
        # A trimmed panel's boxes are measured from its crop's corner (SPEC.md, manifest.json).
        frame = man.get("trim") or man.get("size") or {}
        w_pt, h_pt = frame.get("w_pt"), frame.get("h_pt")
        # Boxes another render measured are not checked for ink: 0.2.x boxed parts it never drew
        # and a set_dpi(300) panel at 300/72 its size (18 false findings on one project).
        current = drawn_under(man) == RENDER
        # One finding per rule for a group's members (an axis' tick labels, a series' bars),
        # naming the group, which an editor selects: one per tick label made 20 of a port's 73.
        # A legend's entries count as its group when the legend is a part (a manifest written
        # before a figure legend's gid named its entries gives them a parent that is none).
        group_of = {m: g for g, part in parts.items() if part.get("group") for m in part.get("members", [])}
        group_of |= {n: part["parent"] for n, part in parts.items()
                     if part.get("role") in ("legend-entry", "legend-key") and part.get("parent") in parts}
        found: dict[tuple[str, str, str], list[tuple[str, float]]] = {}  # (rule, part or group, panel) → [(part, value)]

        def breaks(rule: str, name: str, value: float) -> None:
            where = pn["id"] if shown_in is None else shown_in.get(name)
            if where is not None:
                found.setdefault((rule, group_of.get(name, name), where), []).append((name, value))

        def thin(name: str, w: float | None) -> None:
            if w is not None and w > 0 and lw.get("min") is not None and w < lw["min"] - 1e-6:
                breaks("thin", name, w)

        for name, part in parts.items():
            box, props = part.get("bbox"), part.get("props") or {}
            # Drawn in a scaled axes (0.7.0), a size and a stroke print at that scale: 7 pt at 0.8 is 5.6 pt.
            es = part.get("effective_scale", 1)
            eff = lambda v: None if v is None else round(v * es, 3)  # noqa: E731
            if part.get("kind") == "axis":
                # No box, drawn or not: its major tick marks are its stroke while it is drawn and
                # they have a length (`tickwidth: 0.1` passed Nature's 0.25 pt; an image axes' under
                # axis("off") were findings nothing could fix). Its minor ones are not read:
                # idofig's rc draws them at 0.75 × the major width, its defaults included.
                if (current and part.get("drawn", True) and props.get("visible")
                        and (props.get("ticklength") or 0) > 0):
                    thin(name, eff(props.get("tickwidth")))
                continue
            if not box:  # not drawn, so it breaks no rule (a colorbar's dividers were stroke findings)
                continue
            if current and part.get("kind") in _INK_KINDS and not part.get("group") and w_pt and h_pt and shown_in is None:
                out = max(-box[0], -box[1], box[2] - w_pt, box[3] - h_pt) / PT_PER_MM
                if out > _INK_TOLERANCE_MM:
                    breaks("ink", name, round(out, 2))
            if part.get("kind") == "text" and props.get("text"):
                size = eff(props.get("fontsize"))
                if size is not None and lo is not None and size < lo - 1e-6:
                    breaks("small", name, size)
                if size is not None and hi is not None and size > hi + 1e-6:
                    breaks("large", name, size)
            # A drawn stroke of any kind thinner than the journal's line weight (a network's
            # LineCollection at 0.2 pt passed Nature's 0.25 pt). None: a markers-only line, an edge
            # in no colour (pcolor's default) or in its face colour (a scatter's, which merges into
            # its fill; an all-stroke '+' reads the colour it is drawn in). A manifest another
            # render wrote gets 0.2.x's line and spine check: it wrote "#000000" for no colour.
            # A legend key (0.31.0) draws its series' stroke again: the series is the finding.
            if (part.get("kind") in ({"line", "spine", "patch", "collection"} if current else {"line", "spine"})
                    and part.get("role") != "legend-key"
                    and props.get("linestyle") not in {"None", "none", "", " "}
                    and props.get("edgecolor", props.get("color")) not in {"none", "face"}):
                thin(name, eff(part.get("thinnest_pt", props.get("linewidth"))))
        texts = {"ink": "{v} mm outside its panel's box{n}",
                 "small": "{v} pt{n}; {j} requires at least {lo:g} pt",
                 "large": "{v} pt{n}; {j} states at most {hi:g} pt",
                 "thin": "{v} pt wide{n}; {j} states at least {lw:g} pt"}
        for (rule, unit, where), hits in found.items():
            values = sorted(v for _, v in hits)
            v = f"{values[0]:g}" if values[0] == values[-1] else f"{values[0]:g}–{values[-1]:g}"
            n = f" ({len(hits)} parts)" if len(hits) > 1 else ""
            text = texts[rule].format(v=v, n=n, j=jname, lo=lo, hi=hi, lw=lw.get("min"))
            (errors if rule == "small" else warnings).append(
                f"{fid}/{where}: {unit if len(hits) > 1 else hits[0][0]} is {text}")
    return errors, warnings


def check(project: Project, figure_ids: list[str] | None = None, *, run: bool = True,
          on_event: Event | None = None) -> CheckReport:
    """What CI runs: everything fresh, reproducible byte-for-byte, and within the journal's rules."""
    rep = CheckReport()
    for fid in figure_ids or project.figure_ids():
        st = figure_status(project, fid)
        if st.error:
            rep.errors.append(f"{fid}: {st.error}")
            continue
        doc = S.load_figure(project.figure_json(fid))
        for p in st.panels:
            if p.state in {"stale", "missing", "failed"}:
                rep.errors.append(f"{fid}/{p.id}: {p.state}" + (f" ({'; '.join(p.reasons)})" if p.reasons else "")
                                  + (f": {p.error.splitlines()[0]}" if p.error else ""))
            if p.detached_styles:
                rep.warnings.append(f"{fid}/{p.id}: detached style overrides: {', '.join(p.detached_styles)}")
            for inv in p.invalid_styles:
                rep.warnings.append(f"{fid}/{p.id}: ignored {inv['part']}.{inv['prop']}: {inv['reason']}")
            for w in p.warnings:
                rep.warnings.append(f"{fid}/{p.id}: {w}")
            for a in p.advisory:  # advisory: a warning, never an error (docs/producers.md, *Build for the canvas*)
                rep.warnings.append(f"{fid}/{p.id}: editability: {a['text']}")
        if st.figure_svg != "fresh":
            rep.errors.append(f"{fid}: figure.svg is {st.figure_svg}; run `idofig build {fid}`")
        for d in st.detached_annotations:
            rep.warnings.append(f"{fid}: annotation {d['id']!r} is detached: {d['reason']}")
        for w in st.warnings:
            rep.warnings.append(f"{fid}: {w}")
        e, w = compliance(project, fid, doc)
        rep.errors.extend(e)
        rep.warnings.extend(w)
        if run:
            for producer in doc.get("producers", []):
                if not producer["panels"]:  # all its panels removed: nothing to draw, nothing to compare
                    continue
                staging = project.state_dir / "staging" / f"check-{fid}-{producer['id']}-{uuid.uuid4().hex[:8]}"
                try:
                    res = run_producer(project, fid, doc, producer, list(producer["panels"]), staging=staging,
                                       on_event=on_event)
                    if not res.ok:
                        rep.errors.append(f"{fid}/{producer['id']}: rebuild failed: {res.error}")
                        continue
                    lock = read_lock(project, fid)
                    for pid in producer["panels"]:
                        fresh = (staging / pid / "panel.svg").read_bytes()
                        try:
                            committed = (project.panel_dir(fid, pid) / "panel.svg").read_bytes()
                        except FileNotFoundError:
                            committed = b""
                        if fresh == committed:
                            continue
                        # A producer whose own idofig was upgraded draws under a new render the
                        # lock cannot see: not irreproducible, but redrawn by a forced build.
                        entry = lock["panels"].get(pid)
                        try:  # run_producer checked it is there
                            now = drawn_under(read_json(staging / pid / "manifest.json"))
                        except ValueError:
                            now = None
                        if entry is not None and now is not None and now != drawn_under(entry):
                            rep.errors.append(
                                f"{fid}/{pid}: drawn by {_drawn_by(entry)} (render {drawn_under(entry)}); "
                                f"its producer now draws with render {now} — `idofig build --force {fid}` redraws it")
                        else:
                            rep.errors.append(f"{fid}/{pid}: not reproducible — a fresh build differs from the "
                                              "committed panel.svg")
                finally:
                    shutil.rmtree(staging, ignore_errors=True)
    return rep


def as_json(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)

