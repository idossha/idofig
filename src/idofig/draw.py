"""The API a producer script uses: ``panels`` → draw → ``save``.

::

    import idofig as fig

    p = fig.panels("dose", "time")          # sized from figure.json (mm), journal style applied
    ax = p["dose"].subplots(); fig.name(ax, "main")
    ax.bar(groups, control, label="control")
    ax.set_xlabel("dose (mg)")
    ...
    fig.save(p)                              # names parts, applies style.json, writes SVG + manifest

Run it through ``idofig build`` or directly with ``python path/to/script.py``; both
produce the same bytes. A direct run publishes the panels and recomposes the figure.
"""

from __future__ import annotations

import json
import math
import os
import sys
from dataclasses import dataclass, field
from functools import partial
from io import StringIO
from pathlib import Path

from . import journals as J
from . import spec as S
from .errors import ContextError, IdofigError
from .fsutil import dump_json, rel, sha256_bytes, write_atomic
from .project import Project, find_project
from .units import PT_PER_IN, PT_PER_MM, mm_to_in, pt_to_mm


@dataclass
class Context:
    project: Project
    figure_id: str
    figure: dict
    output_dir: Path | None
    only: set[str] | None
    script: Path | None
    journal: dict = field(default_factory=dict)

    @property
    def staged(self) -> bool:
        return self.output_dir is not None


def _script_path() -> Path | None:
    main = sys.modules.get("__main__")
    f = getattr(main, "__file__", None)
    if f and Path(f).is_file():
        return Path(f).resolve()
    if sys.argv and sys.argv[0] and Path(sys.argv[0]).is_file():
        return Path(sys.argv[0]).resolve()
    return None


def resolve_context(figure: str | None = None) -> Context:
    script = _script_path()
    project = find_project(os.environ.get("IDOFIG_ROOT") or (script.parent if script else None))
    fid = figure or os.environ.get("IDOFIG_FIGURE")
    if not fid and script is not None:
        try:
            relparts = script.relative_to(project.figures_dir).parts
            if len(relparts) >= 2 and (project.figures_dir / relparts[0] / "figure.json").is_file():
                fid = relparts[0]
        except ValueError:
            pass
        if not fid:
            srel = rel(script, project.root)
            owners = []
            for candidate in project.figure_ids():
                try:
                    doc = S.load_figure(project.figure_json(candidate))
                except IdofigError:
                    continue
                if any(srel in pr.get("run", []) for pr in doc.get("producers", [])):
                    owners.append(candidate)
            if len(owners) == 1:
                fid = owners[0]
            elif len(owners) > 1:
                raise ContextError(f"{srel} is a producer of several figures ({', '.join(owners)}); "
                                   "pass figure=... to idofig.panels()")
    if not fid:
        raise ContextError(
            "cannot tell which figure these panels belong to: run the script through `idofig build`, "
            "keep it inside figures/<id>/, list it in a producer's run, or pass figure=... to idofig.panels()"
        )
    doc = S.load_figure(project.figure_json(fid))
    out = os.environ.get("IDOFIG_OUTPUT_DIR")
    only = os.environ.get("IDOFIG_ONLY")
    journal = J.load(doc.get("journal") or project.journal, str(project.root))
    return Context(
        project=project,
        figure_id=fid,
        figure=doc,
        output_dir=Path(out) if out else None,
        only=set(x for x in only.split(",") if x) if only else None,
        script=script,
        journal=journal,
    )


def _use_agg() -> None:
    """Select Agg, the backend ``build`` runs producers with, unless this is a session.

    Kept, the canvas a plain ``python make.py`` gets (macosx on a Mac, or a matplotlibrc's)
    measured what the script measures before saving (``clabel``) otherwise than ``build``. A
    session — a notebook, IPython, ``python -i``, an MPLBACKEND set for it, even before it has
    chosen one — keeps its backend: switched, none of its later plots showed, and matplotlib
    3.8 closed its figures (each save draws on Agg anyway, :func:`_on_agg`). IPython is a
    session while its shell runs, not when a library imports it (seaborn does, via ipywidgets).
    """
    import matplotlib

    ipython = sys.modules.get("IPython")
    shell = ipython is not None and getattr(ipython, "get_ipython", lambda: None)() is not None
    session = os.environ.get("MPLBACKEND") or sys.flags.interactive or hasattr(sys, "ps1") or shell
    if not session:
        matplotlib.use("Agg")


def _on_agg(fig, undo) -> None:
    """Draw this save on an Agg canvas at the figure's own dpi and at the size ``panels`` made
    it, as ``build`` does (rule 4); ``undo`` gives the session back its canvas, dpi and size.
    A session's canvas lays a panel out otherwise: a Retina display doubles its dpi (72 → 144),
    and an svg canvas cannot measure a part."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    canvas = fig.canvas
    # Read before a new canvas is made: under matplotlib < 3.11 it resets `_original_dpi` to the
    # doubled dpi, the doubling was never undone, and the session kept 144 as the figure's own.
    own = fig._original_dpi
    if type(canvas) is not FigureCanvasAgg:
        undo.callback(fig.set_canvas, canvas)
        undo.keep(fig, "_original_dpi")
        FigureCanvasAgg(fig)  # it makes itself the figure's canvas
    # Only the canvas's scaling is undone: a dpi the script set (`set_dpi(300)`), halved to 150,
    # laid the panel out otherwise.
    ratio = getattr(canvas, "device_pixel_ratio", 1)
    if ratio != 1 and math.isclose(fig.dpi, own * ratio):
        undo.set(fig, "dpi", own)
    # A GUI canvas sizes the figure to its window (macosx's to whole pixels: an 88 × 60 mm panel
    # was saved at 87.84 × 59.97 mm), and a script may resize it: a panel is saved at its place
    # size (rule 3); forward=False leaves the window as it is.
    size = getattr(fig, "_idofig", {}).get("size_in")
    have = tuple(fig.get_size_inches())
    if size is not None and have != size:
        undo.callback(fig.set_size_inches, *have, False)
        fig.set_size_inches(*size, forward=False)


class Panels(dict):
    """Panel id → matplotlib Figure, in the order requested."""

    def __init__(self, ctx: Context, items):
        super().__init__(items)
        self.ctx = ctx


def panels(*ids: str, figure: str | None = None, layout: str | None = "constrained") -> Panels:
    """Create one matplotlib Figure per panel, at the panel's physical size from figure.json.

    ``layout`` is passed to matplotlib (``"constrained"`` by default, so style overrides
    re-flow the layout; ``None`` if the script positions its axes itself). Do not call
    ``tight_layout()`` afterwards: it runs once, before overrides are applied.
    """
    if not ids:
        raise ContextError("idofig.panels() needs at least one panel id")
    ctx = resolve_context(figure)
    _use_agg()  # after the context: a call that fails changes nothing
    import matplotlib.pyplot as plt

    from .mplsetup import apply_rc
    from .styling import record_legend_origins

    apply_rc(ctx.journal)
    record_legend_origins()  # before the script builds a legend: a key follows the series it was made from
    # The ids are the names the script asks for. Its producer may place one under another id
    # (`draws`, 0.16.0: a copied panel whose id was taken) or not place it at all (`unplaced`):
    # the script gets a figure of the declared size, drawn and never saved, so one panel of a
    # multi-panel script can be removed or moved away without editing it. An id neither the
    # producer nor the figure knows is still an error (a typo stays loud).
    pr = _producer(ctx)
    names = {(S.panel_entry(ctx.figure, q) or {}).get("draws", q): q for q in (pr or {}).get("panels", [])}
    unplaced = (pr or {}).get("unplaced", {})
    out = []
    for name in ids:
        if name in unplaced:
            size = (mm_to_in(unplaced[name]["w"]), mm_to_in(unplaced[name]["h"]))
            f = plt.figure(figsize=size, dpi=72, layout=layout)
            f._idofig = {"panel": None, "name": name, "figure": ctx.figure_id, "size_in": size}
            out.append((name, f))
            continue
        pid = names.get(name, name)
        entry = S.panel_entry(ctx.figure, pid)
        if entry is None:
            raise ContextError(
                f"panel {pid!r} is not in {rel(ctx.project.figure_json(ctx.figure_id), ctx.project.root)}; "
                f"add it there (or with `idofig add-panel {ctx.figure_id} {pid}`), or declare it in its "
                "producer's unplaced"
            )
        if "image" in entry:
            raise ContextError(f"panel {pid!r} is an image panel; it is placed, not drawn")
        size = (mm_to_in(entry["place"]["w"]), mm_to_in(entry["place"]["h"]))
        f = plt.figure(figsize=size, dpi=72, layout=layout)
        f._idofig = {"panel": pid, "figure": ctx.figure_id, "size_in": size,  # what each save draws it at
                     "size_mm": [round(float(entry["place"][k]), 3) for k in ("w", "h")]}  # as the lock says sizes
        out.append((name, f))
    return Panels(ctx, out)


def _producer(ctx: Context) -> dict | None:
    """The producer this run is: ``IDOFIG_PRODUCER`` under ``build``, else the one producer whose
    ``run`` names the script (a direct run finds it as ``build`` names it, so both draw the same
    panels under the same ids). None when no single producer is it: ids are then figure.json's."""
    producers = ctx.figure.get("producers", [])
    want = os.environ.get("IDOFIG_PRODUCER")
    if want and os.environ.get("IDOFIG_FIGURE") == ctx.figure_id:  # not a figure= the script chose itself
        return next((p for p in producers if p.get("id") == want), None)
    if ctx.script is None:
        return None
    try:
        srel = rel(ctx.script, ctx.project.root)
    except ValueError:
        return None
    hits = [p for p in producers if srel in p.get("run", [])]
    # A producer every panel of which was removed (`panels: []`, 0.18.0) places nothing and no
    # panel needs it: a direct run is not it (0.20.0). Counted, a panel re-added under a new
    # producer of the same script stopped `python make.py` while `idofig build` drew it.
    hits = [p for p in hits if p.get("panels")] or hits
    if len(hits) > 1 and any(p.get("unplaced") or any("draws" in (S.panel_entry(ctx.figure, q) or {})
                                                      for q in p.get("panels", [])) for p in hits):
        # Which producer's names apply decides what is saved where: guessed, a run drew into the
        # wrong panel, or failed later on a name only the other producer knows.
        ids = ", ".join(p["id"] for p in hits)
        raise ContextError(f"producers {ids} of {ctx.figure_id} all run {srel}, and their panels draw other names "
                           f"(draws) or leave some unplaced: say which this run is — IDOFIG_PRODUCER=<id> python "
                           f"{srel}, or `idofig build {ctx.figure_id}`")
    return hits[0] if len(hits) == 1 else None


def panel(pid: str, *, figure: str | None = None, layout: str | None = "constrained"):
    """One panel's matplotlib Figure (see :func:`panels`)."""
    return panels(pid, figure=figure, layout=layout)[pid]


def name(ax, value: str):
    """Give an axes a stable name; its parts become ``<value>.xlabel`` and so on."""
    from .project import check_id

    ax._idofig_name = check_id("axes", value)
    return ax


def colorbar(mappable, *, name: str | None = None, **kwargs):
    """``Figure.colorbar`` with a stable name: its axes becomes ``cbar.<name>``."""
    host = mappable.axes if getattr(mappable, "axes", None) is not None else kwargs.get("ax") or kwargs.get("cax")
    if host is None:
        raise IdofigError("a colorbar of a mappable on no axes needs ax= or cax=")
    fig = host.figure
    cbar = fig.colorbar(mappable, **kwargs)
    if name:
        from .project import check_id

        cbar._idofig_name = check_id("colorbar", name)
    return cbar


# ---------------------------------------------------------------------------- saving


@dataclass
class SaveReport:
    panels: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    unplaced: list[str] = field(default_factory=list)
    detached: dict[str, list[str]] = field(default_factory=dict)
    invalid: dict[str, list[dict]] = field(default_factory=dict)
    warnings: dict[str, list[str]] = field(default_factory=dict)
    figure_svg: str | None = None
    # pid → {style: sha256 of the style.json bytes applied (None: none), size: [w, h] mm drawn at} (0.26.3): what
    # a build records it drew from, so an edit landing between its fingerprint and this save is never taken as drawn
    drew: dict[str, dict] = field(default_factory=dict)


def _finite(box) -> bool:
    return box is not None and all(map(math.isfinite, box.bounds))


def _bbox(artist, renderer, height_pt: float, *, clipped: bool = False):
    """``artist``'s box in the panel's points, y down; with ``clipped``, only the part its
    clipping lets through (None if it hides all of it)."""
    from matplotlib.collections import Collection
    from matplotlib.quiver import Quiver

    try:
        if not artist.get_visible():
            return None
        box = _extent(artist, renderer)
        # A quiver's box from matplotlib is finite but wrong (its positions go through the data
        # transform twice: arrows drawn at [196, 144, 330, 263] pt were boxed 7 m across), so it
        # is measured from its marks too.
        if isinstance(artist, Collection) and (not _finite(box) or isinstance(artist, Quiver)):
            box, clipped = _collection_extent(artist), True
        if box is not None and clipped:
            box = _clip(artist, box)
    except Exception:
        return None
    if not _finite(box):
        return None
    if box.width == 0 and box.height == 0:
        return None
    r = lambda v: round(float(v), 3)  # noqa: E731
    return [r(box.x0), r(height_pt - box.y1), r(box.x1), r(height_pt - box.y0)]


def _collection_extent(coll):
    """Where a collection drew its marks, in display units: its paths through the transforms its
    own draw uses (``_prepare_points``). matplotlib 3.11 boxes a scatter, a LineCollection, a
    pcolor, a hexbin or an eventplot as infinite: 118 of a ported project's 152 collections had
    no box, so a canvas could not select a series and an annotation anchored to one detached.
    Only such a box (or a quiver's, see :func:`_bbox`) is computed here; :func:`_bbox` clips it."""
    import numpy as np
    from matplotlib.collections import EllipseCollection
    from matplotlib.path import get_path_collection_extents
    from matplotlib.quiver import Quiver
    from matplotlib.transforms import Affine2D

    sizes = coll.get_sizes() if hasattr(coll, "set_sizes") else None
    if sizes is not None and len(sizes):
        # A mark's scale is what the last draw set, for its dpi: a rasterized scatter, drawn at
        # savefig.dpi (600), was boxed 22 pt too large on every side. Set again for the dpi
        # measured, as its draw does (a RegularPolyCollection's turns them too).
        coll.set_sizes(sizes, coll.figure.dpi)
        if getattr(coll, "_rotation", 0):
            coll._transforms = Affine2D().rotate(-coll._rotation).get_matrix() @ coll._transforms
    # So are an ellipse's and a quiver arrow's (a rasterized EllipseCollection was boxed 36–57
    # pt too far out on each side).
    if isinstance(coll, EllipseCollection):
        coll._set_transforms()
    elif isinstance(coll, Quiver):
        coll._init()
    transform, offset_trf, offsets, paths = coll._prepare_points()
    transforms = coll.get_transforms()
    offsets = np.asarray(offsets, dtype=float)
    # The same paths through the same transforms box the same (0.28.0): a save measures a collection
    # more than once, and a cortex's 82k triangles took 0.2–0.4 s each time. Only affine transforms are
    # compared by their matrix; anything else is measured again.
    key = None
    if transform.is_affine and offset_trf.is_affine:
        key = (transform.frozen().get_matrix().tobytes(), offset_trf.frozen().get_matrix().tobytes(),
               np.asarray(transforms).tobytes(), offsets.tobytes())
        hit = coll.__dict__.get("_idofig_extent")
        if hit is not None and hit[0] == key and hit[1] is paths:
            return hit[2]
    # A mark at NaN or inf is not drawn, but the extents count it at display (0, 0): a scatter
    # with one NaN point was boxed to its axes' corner. Its size and path go with it.
    keep = np.isfinite(offsets).all(axis=1)
    box = None
    if keep.any():
        kept_paths, kept_transforms, kept_offsets = paths, transforms, offsets
        if not keep.all():
            if len(transforms) == len(offsets):
                kept_transforms = transforms[keep]
            if len(paths) == len(offsets):
                kept_paths = [p for p, k in zip(paths, keep) if k]
            kept_offsets = offsets[keep]
        box = get_path_collection_extents(transform.frozen(), kept_paths, kept_transforms, kept_offsets,
                                          offset_trf.frozen())
    if key is not None:
        coll.__dict__["_idofig_extent"] = (key, paths, box)
    return box


def _extent(artist, renderer):
    """``artist.get_window_extent``, except for a 3D axes' text, which ``Text3D.draw`` puts at its
    projection only while it draws: measured after, "peak" drawn at (162, 54) pt was boxed at
    (6758, -6558), 2314 mm outside its panel. It is measured where its draw puts it."""
    from matplotlib.axis import Axis
    if isinstance(artist, Axis):
        return artist.get_tightbbox(renderer)
    art3d = sys.modules.get("mpl_toolkits.mplot3d.art3d")  # imported by any 3D axes
    if art3d is None or not isinstance(artist, art3d.Text3D):
        return artist.get_window_extent(renderer)
    import numpy as np
    from matplotlib import cbook
    from mpl_toolkits.mplot3d import proj3d

    at = np.array([artist._x, artist._y, artist._z], dtype=float)
    xs, ys, zs = np.array([at, at + artist._dir_vec]).T  # the point, and one along the text's direction
    project = getattr(proj3d, "_scale_proj_transform", None)  # matplotlib 3.11: through the axes' scales
    px, py, _ = project(xs, ys, zs, artist.axes) if project else proj3d.proj_transform(xs, ys, zs, artist.axes.M)
    angle = art3d._norm_text_angle(math.degrees(math.atan2(py[1] - py[0], px[1] - px[0])))
    with cbook._setattr_cm(artist, _x=px[0], _y=py[0], _rotation=angle):
        return artist.get_window_extent(renderer)


def _clip(artist, box):
    """The part of ``box`` its artist's clipping lets through, or None. matplotlib measures a
    text whole: a point label (``clip_on=True``) outside a zoomed view, which nobody sees, was
    reported 109 mm outside its panel. Texts and the collections idofig measures are clipped;
    other data marks keep matplotlib's whole box (build.compliance does not check them)."""
    from matplotlib.transforms import Bbox

    if not artist.get_clip_on():
        return box
    path = artist.get_clip_path()
    for clip in (artist.get_clip_box(), path.get_fully_transformed_path().get_extents() if path is not None else None):
        if clip is not None:
            cut = Bbox.intersection(box, clip)
            # Hidden when clipping takes a side the box had: a horizontal LineCollection has no
            # height to lose (dropped, it ran across its axes).
            if cut is None or cut.width <= 0 < box.width or cut.height <= 0 < box.height:
                return None
            box = cut
    return box


def _union(boxes):
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _axes_info(ax, renderer, height_pt: float, mats: dict) -> dict:
    from . import marks

    box = _bbox(ax, renderer, height_pt) or [0, 0, 0, 0]
    info = {
        "bbox": box,
        "xscale": ax.get_xscale(),
        "yscale": ax.get_yscale(),
        "xlim": [float(v) for v in ax.get_xlim()],
        "ylim": [float(v) for v in ax.get_ylim()],
    }
    # Where data values sit (0.10.0): in `frame`'s points, like the box, before any `matrix`.
    anchors = marks.anchors(ax, height_pt)
    if anchors:
        info["anchors"] = anchors
    cats = {k: c for k, c in (("x", marks.categories(ax.xaxis)), ("y", marks.categories(ax.yaxis))) if c}
    if cats:
        info["categories"] = cats
    if id(ax) in mats and box[2] > box[0]:
        # Scaled or rotated (0.7.0): `bbox` is the box around the turned frame; `frame` is the
        # frame before the turn and `matrix` maps it (and a data point placed in it) to the panel.
        from .styling import map_box

        m = mats[id(ax)][1]
        info.update(bbox=map_box(box, m), frame=box, matrix=[round(v, 6) for v in m])
    return info


def _svg_renderer(fig, height_pt: float):
    from matplotlib.backends.backend_svg import RendererSVG

    return RendererSVG(fig.get_figwidth() * PT_PER_IN, height_pt, StringIO())


def _ships_with_matplotlib(path: str) -> bool:
    """A face from matplotlib's own mpl-data (DejaVu Sans, DejaVu Sans Mono, …): the same file on
    every machine with the same matplotlib, which the lock records — as reproducible as ours."""
    import matplotlib

    try:
        return os.path.commonpath([os.path.realpath(path), os.path.realpath(matplotlib.get_data_path())]) == \
            os.path.realpath(matplotlib.get_data_path())
    except ValueError:
        return False


def _check_fonts(table) -> list[str]:
    from matplotlib import font_manager

    from .mplsetup import FONT_FAMILY

    bad: dict[str, str | None] = {}  # family → the face a generic family resolves to here
    for part in table.parts.values():
        if part.kind != "text":
            continue
        for artist in part.artists:
            try:
                fam = artist.get_fontfamily()
            except Exception:
                continue
            for f in fam:
                if f == FONT_FAMILY:
                    continue
                # A generic family ('sans-serif', …) is checked as the face it resolves to. Given
                # as a string, findfont reads a fontconfig pattern ('-' starts a size) and raised,
                # so it was skipped: Arial first in `font.sans-serif` warned of nothing. A
                # one-item list is a family, never a pattern.
                try:
                    path = font_manager.findfont(font_manager.FontProperties(family=[f]), fallback_to_default=False)
                except ValueError:
                    bad[f] = None
                    continue
                if "LiberationSans" not in os.path.basename(path) and not _ships_with_matplotlib(path):
                    generic = f.lower() in font_manager.font_family_aliases
                    bad[f] = font_manager.get_font(path).family_name if generic else None
    out = []
    for f in sorted(bad):
        what = f"font {f!r}" + (f" resolves to {bad[f]!r} here, which" if bad[f] else "")
        out.append(f"{what} is not bundled with idofig; this panel may lay out differently on other machines")
    return out


# The settings a saved panel depends on for its size, its text and its bytes (rule 4).
SAVE_RC = {"svg.fonttype": "none", "svg.hashsalt": "idofig", "savefig.bbox": None, "savefig.pad_inches": 0}


def _svg(fig) -> str:
    """The panel's SVG. A panel is its printed size and its text stays text, whatever the
    script set: a project style that turns on ``savefig.bbox = "tight"`` would otherwise
    crop the panel (rule 3), and ``svg.fonttype = "path"`` would hide every font size from
    the checker."""
    import matplotlib

    buf = StringIO()
    with matplotlib.rc_context(SAVE_RC):
        fig.savefig(buf, format="svg", bbox_inches=fig.bbox_inches,
                    metadata={"Creator": None, "Date": None, "Format": None, "Type": None})
    return buf.getvalue()


def _flush_raster(renderer) -> None:
    """Emit the image of the rasterized artists drawn so far (what matplotlib does after a
    rasterized artist when it does not composite)."""
    if getattr(renderer, "_rasterizing", False) and renderer._raster_depth == 0:
        renderer.stop_rasterizing()
        renderer._rasterizing = False


def _draw_named(artist, plain, raster_name, renderer) -> None:
    """A named artist's ``draw`` during a save (see :func:`_instrument`)."""
    # A hidden artist draws nothing, nor does an annotation whose point is outside its axes
    # (its draw returns on `_check_xy`): counted drawn, it got matplotlib's 1 pt box at the
    # panel's corner.
    check = getattr(artist, "_check_xy", None)
    drawn = artist.get_visible() and (check is None or bool(check(renderer)))
    if drawn:
        artist._idofig_drawn = True
    # Wrapped, a part that draws nothing left an empty <g id> in the SVG (and no box).
    if raster_name is None or not drawn:
        plain(renderer)
        return
    _flush_raster(renderer)  # a previous part's pending image must not land in this group
    renderer.open_group(raster_name, gid=raster_name)
    try:
        plain(renderer)
        _flush_raster(renderer)
    finally:
        renderer.close_group(raster_name)


def _recording(artist, plain, *args, **kwargs):
    """``plain`` (an image's ``make_image``), recording that the artist was drawn when visible."""
    if artist.get_visible():
        artist._idofig_drawn = True
    return plain(*args, **kwargs)


def _without_gid(artist, plain, renderer) -> None:
    """``plain`` (a 3D axis' ``draw_pane`` or ``draw_grid``) with the artist's gid off."""
    gid = artist.get_gid()
    artist.set_gid(None)
    try:
        plain(renderer)
    finally:
        artist.set_gid(gid)


def _instrument(table, undo) -> None:
    """Wrap the named artists' draws for the save that writes the panel (``undo`` unwraps them).

    * Only what is drawn gets a box (``_idofig_drawn``): matplotlib measures the labels of an
      axes turned off, anything in a hidden axes and a hidden legend's entries all the same,
      and the ink check flagged them at their default places. An image an axes composites is
      asked only for its image (``make_image``), which counts.
    * A rasterized part whose name is not positional keeps it: its ``<image>`` goes in ``<g
      id="<name>">`` (matplotlib opens the part's group on the raster renderer, so it never
      reached the SVG). Positional ones still share one image: an image each made 150 traces
      1.7 → 4.4 MB.
    * A 3D axis opens its pane and grid groups with its gid too; only the axis keeps it.
    """
    for name, part in table.parts.items():
        if part.group:
            continue
        artist = part.artists[0]
        artist._idofig_drawn = False
        raster_name = name if artist.get_rasterized() and part.stability != "positional" else None
        undo.method(artist, "draw", partial(_draw_named, artist, artist.draw, raster_name))
        if part.kind == "image":
            undo.method(artist, "make_image", partial(_recording, artist, artist.make_image))
        for method in ("draw_pane", "draw_grid"):  # an Axis3D's
            if part.kind == "axis" and hasattr(artist, method):
                undo.method(artist, method, partial(_without_gid, artist, getattr(artist, method)))


def _layout_draw(fig) -> None:
    """The draw that lays a panel out and makes its ticks, with the canvas's renderer drawing no pixel (0.31.0):
    everything a layout and the measures read — text metrics, tick positions, a 3D projection — is computed as in
    a full draw, and nothing reads the Agg pixels it would fill (byte-identical saves on every golden, warm and
    mesh panel, measured; a mesh panel's save 0.86 → 0.65 s)."""
    renderer = fig.canvas.get_renderer()
    with renderer._draw_disabled():
        fig.draw(renderer)


_FILE = object()  # _save_one's style: read from the panel's style.json


def _save_one(ctx: Context, pid: str, fig, report: SaveReport, style_raw: bytes | None | object = _FILE) -> tuple[str, str]:
    """The panel's SVG and manifest. ``style_raw`` (0.31.0, ``warm_render``): style.json's bytes as an edit would
    write them, drawn instead of the file's — the same code a save of that file runs, so the same bytes."""
    from . import marks, naming, styling
    from .build import RENDER
    from . import svgpost
    from .svgpost import finish_panel_svg

    style_path = ctx.project.panel_dir(ctx.figure_id, pid) / "style.json"
    raw = (style_path.read_bytes() if style_path.is_file() else None) if style_raw is _FILE else style_raw  # read once: what is applied is what is hashed
    style = S.parse_style(style_path, raw)
    report.drew[pid] = {"style": None if raw is None else sha256_bytes(raw),
                        "size": getattr(fig, "_idofig", {}).get("size_mm")}
    sreport = styling.StyleReport()

    table = naming.assign_structural(fig)
    with styling.Undo() as undo:  # what the save changes to write the panel, put back once it is written
        undo.callback(styling.forget_offsets, table)
        _on_agg(fig, undo)
        layout_warnings = styling.apply_layout(fig, style.get("layout"), undo)
        script_lims = styling.script_limits(fig)  # before any override is set (0.24.0)
        styling.tick_params_from_style(fig, table, style)
        styling.apply(table, style, sreport, final=False)
        _layout_draw(fig)
        naming.assign_ticks(fig, table)
        naming.legend_series(fig, table)
        styling.apply(table, style, sreport, final=True)
        limit_warnings = styling.shared_limit_warnings(table)

        moves = styling.offsets(table)
        fitted, follow_warnings = [], []
        if moves or styling.bent_lines(table):
            # Parts move within the layout a save computes, frozen: `fig.canvas.draw()` measures
            # text otherwise, and frozen after it the axes sat 0.68 pt off. A panel with no
            # offset is saved once, as before (tests/golden/). A line is bent in that layout too:
            # a vertex goes where its axes is drawn.
            _svg(fig)
            fitted, follow_warnings = styling.apply_offsets(
                fig, moves, undo, lambda ax: table.axes_names.get(id(ax), "an unnamed axes"))
            styling.apply_vertices(table, sreport, undo)
        _instrument(table, undo)
        svg_text = _svg(fig)
        svg_text = svgpost.wrap_images(svg_text, [n for n, p in table.parts.items() if p.kind == "image" and not p.group])
        width_pt = fig.get_figwidth() * PT_PER_IN
        height_pt = fig.get_figheight() * PT_PER_IN
        # Boxes are in the SVG's units, points, at 72 dpi whatever the figure's: measured at a
        # producer's `set_dpi(300)`, every box was 300/72 too large, far outside the panel.
        undo.set(fig, "dpi", 72)
        mats = styling.axes_transforms(fig)
        groups = {table.axes_names[k]: m for k, (_, m, _) in mats.items()
                  if k in table.axes_names and table.parts[table.axes_names[k]].artists[0]._idofig_drawn}
        # A turned legend (0.8.0), about its box as the manifest measures it (the SVG renderer's metrics)
        svg_renderer = _svg_renderer(fig, height_pt)
        legends = styling.artist_transforms(table, lambda lg: _bbox(lg, svg_renderer, height_pt))
        mats.update(legends)
        groups.update({n: legends[id(p.artists[0])][1] for n, p in table.parts.items()
                       if not p.group and id(p.artists[0]) in legends})
        svg_text, unplaced = svgpost.transform_groups(svg_text, groups)
        # Actual SVG ancestry includes axis labels/ticks and inset axes that semantic
        # parent names intentionally flatten. Measure the same nesting the browser paints.
        import xml.etree.ElementTree as ET
        hosts = {}
        named_mats = {n: mats[id(p.artists[0])][1:] for n, p in table.parts.items()
                      if not p.group and id(p.artists[0]) in mats and n not in unplaced}
        def walk(el, outer=None):
            name = el.get("id")
            own = named_mats.get(name)
            host = ((styling.then(outer[0], own[0]), outer[1] * own[1]) if outer else own) if own else outer
            if name and host:
                hosts[name] = host
            for child in el:
                walk(child, host)
        if named_mats:
            walk(ET.fromstring(svg_text))
        parts, axes, roles = _measure(fig, table, sreport, height_pt, mats, hosts, script_lims)
        grid = styling.grid_fact(fig, table)
        styling.keep_script_limits(fig, script_lims)
        _mesh_entries(table, parts, ctx.project.root)
        svg_text = marks.annotate(svg_text, table, parts)
        build = marks.build_steps(fig, table, parts)

    warnings = list(table.warnings) + layout_warnings + limit_warnings + follow_warnings + _check_fonts(table)
    warnings += _renamed_colorbar_parts(table, sreport.detached) + _off_axes_entries(table, sreport.detached)
    warnings += [f"{table.axes_names.get(id(ax), 'an axes')}: w_mm × h_mm {asked[0]:.2f} × {asked[1]:.2f} drawn "
                 f"{got[0]:.2f} × {got[1]:.2f} mm: its aspect is fixed (an image, an equal aspect, polar or 3D), so "
                 "it fits inside the size asked, from its top-left corner" for ax, asked, got in fitted]
    warnings += [f"{name}: scale/rotate had no effect: its group is not in panel.svg (a rasterized axes "
                 f"with a positional name); name it" for name in unplaced]
    trim = None
    if style.get("trim", "trim_mm" in style):  # trim_mm alone turns it on; trim: false keeps it off
        trim = _trim(parts, axes, width_pt, height_pt, style.get("trim_mm", 0.0) * PT_PER_MM)
        if trim is None:
            warnings.append("style.json trim had no effect: the panel draws nothing to crop to")
    manifest = {
        "schema": 1,
        "figure": ctx.figure_id,
        "panel": pid,
        # How this idofig draws (build.RENDER): the lock records it from here, so a panel an older
        # idofig drew is stale, and the ink check skips the boxes an older one measured.
        "render": RENDER,
        "size": {"w_pt": round(width_pt, 3), "h_pt": round(height_pt, 3),
                 "w_mm": round(pt_to_mm(width_pt), 3), "h_mm": round(pt_to_mm(height_pt), 3)},
        **({"trim": trim} if trim else {}),
        "parts": parts,
        "axes": axes,
        "grid": grid,
        "build": build,
        "style": {"applied": sreport.applied, "detached": sreport.detached, "invalid": sreport.invalid},
        "warnings": warnings,
    }
    svg = finish_panel_svg(svg_text, panel=pid, roles=roles)
    if sreport.detached:
        report.detached[pid] = list(sreport.detached)
    if sreport.invalid:
        report.invalid[pid] = list(sreport.invalid)
    if warnings:
        report.warnings[pid] = warnings
    try:
        return svg, dump_json(manifest)
    except (ValueError, TypeError) as exc:
        # A value get_props did not clean (a NaN, an array) is named with its panel, not left a
        # bare encoder traceback.
        raise IdofigError(f"{ctx.figure_id}/{pid}: the manifest holds a value JSON cannot carry ({exc})") from None


def _mesh_entries(table, parts: dict, root: Path) -> None:
    """A mesh part's ``mesh`` (0.11.0): its file, project-relative (absolute when outside the
    project), the faces, vertices and bounds drawn from it (0.12.0: fewer than the file's
    ``file_faces``/``file_vertices`` when it was simplified), so an editor can load the file and
    show the box the panel draws."""
    for n, part in table.parts.items():
        info = None if part.group else getattr(part.artists[0], "_idofig_mesh", None)
        if info is None:
            continue
        inside = info["path"] == root.resolve() or root.resolve() in info["path"].parents
        path = rel(info["path"], root.resolve()) if inside else info["path"].as_posix()
        parts[n]["mesh"] = {"path": path, "faces": info["faces"], "vertices": info["vertices"],
                            "file_faces": info["file_faces"], "file_vertices": info["file_vertices"],
                            "bounds": info["bounds"]}


def _trim(parts: dict, axes: dict, width_pt: float, height_pt: float, margin_pt: float) -> dict | None:
    """The box the drawn ink fills plus ``margin_pt``, within the panel, as ``{x_pt, y_pt, w_pt,
    h_pt}`` in the panel's points; every box in ``parts`` and ``axes`` is moved to be measured
    from its corner, which compose places at the panel's place. Measured after the offsets, so
    a nudged label is inside. A background (the panel's, an axes') is not ink. Nothing is
    rescaled (rule 3): the panel.svg keeps its drawn size, compose crops it."""
    boxes = [pt["bbox"] for pt in parts.values()
             if pt.get("bbox") and not pt.get("group") and pt.get("role") != "background"]
    boxes += [a["bbox"] for a in axes.values() if a.get("bbox") and a["bbox"][2] > a["bbox"][0]]
    ink = _union(boxes)
    if ink is None:
        return None
    x0, y0 = max(0.0, ink[0] - margin_pt), max(0.0, ink[1] - margin_pt)
    x1, y1 = min(width_pt, ink[2] + margin_pt), min(height_pt, ink[3] + margin_pt)
    if x1 <= x0 or y1 <= y0:
        return None
    r = lambda v: round(float(v), 3)  # noqa: E731
    x0, y0 = r(x0), r(y0)
    for entry in [*parts.values(), *axes.values()]:
        for key in ("bbox", "frame"):
            b = entry.get(key)
            if b:
                entry[key] = [r(b[0] - x0), r(b[1] - y0), r(b[2] - x0), r(b[3] - y0)]
        if "matrix" in entry:  # measured from the crop's corner too: T(-x0, -y0) ∘ M ∘ T(x0, y0)
            a, b, c, d, e, f = entry["matrix"]
            entry["matrix"] = [a, b, c, d, round(e + a * x0 + c * y0 - x0, 6), round(f + b * x0 + d * y0 - y0, 6)]
        if "own_matrix" in entry:
            a, b, c, d, e, f = entry["own_matrix"]
            entry["own_matrix"] = [a, b, c, d, round(e + a * x0 + c * y0 - x0, 6), round(f + b * x0 + d * y0 - y0, 6)]
        for axis, origin in (("x", x0), ("y", y0)):
            if axis in entry.get("anchors", {}):
                entry["anchors"][axis] = [[v, r(pt - origin)] for v, pt in entry["anchors"][axis]]
        for v in entry.get("vertices", []):
            v["at"] = [r(v["at"][0] - x0), r(v["at"][1] - y0)]
    return {"x_pt": x0, "y_pt": y0, "w_pt": r(x1 - x0), "h_pt": r(y1 - y0)}


def _renamed_colorbar_parts(table, detached: list[str]) -> list[str]:
    """A detached entry that named a colorbar's dividers or extend triangles by their positional
    names before 0.27.0, a labelled histogram as ``bars<n>`` before 0.28.1, or the error bars of ``bar(yerr=…)``
    by drawing order before 0.30.0, with the name that part has now. The entry is never rewritten: it stays
    detached until the author renames it."""
    from .naming import colorbar_extends

    now, undrawn = dict(table.renamed), set()
    for name, part in table.parts.items():
        cbar = getattr(part.artists[0], "_colorbar", None) if part.role == "colorbar" and not part.group else None
        if cbar is None:
            continue
        if f"{name}.dividers" in table.parts:
            now[f"{name}.coll0"] = f"{name}.dividers"
        else:  # drawedges off: listed until 0.28.1, drawn never
            undrawn |= {f"{name}.coll0", f"{name}.dividers"}
        now |= {f"{name}.patch{i}": f"{name}.extend.{side}" for i, (side, _) in enumerate(colorbar_extends(cbar))}
    return ([f"style.json entry {old!r} names a part renamed in idofig {table.renamed_in.get(old, '0.27.0')}; "
             f"it is {now[old]!r} now: rename the entry"
             for old in detached if old in now]
            + [f"style.json entry {old!r}: not drawn: its colorbar draws no dividers (drawedges=False)"
               for old in detached if old in undrawn])


def _off_axes_entries(table, detached: list[str]) -> list[str]:
    """A detached entry on a tick label or gridline of an axes drawn with axis("off"), which lists none
    (0.27.0): said, so the entry is not taken for a renamed part. Never rewritten or removed."""
    import re

    off = [name for name in table.axes_names.values()
           if (ax := table.parts[name].artists[0]) is not None and not getattr(ax, "_axis3don", ax.axison)]
    return [f"style.json entry {old!r}: not drawn: the axes {name!r} is off (axis(\"off\")), so it draws no tick "
            "label or gridline" for old in detached for name in off
            if re.match(rf"{re.escape(name)}\.[xyz](tick2?|grid)\.", old)]


def _script_cmap_stops(name: str, drawn) -> list[str] | None:
    """A colormap the script made, as drawn: 16 stops sampled as the `colormaps` query samples a builtin
    one, so a canvas draws the map, not a name (0.27.0). None for matplotlib's own builtin of that name.
    Decided against the builtin registry, not ``name in matplotlib.colormaps`` (0.28.1): the producer
    process also holds maps the script registered, and a script map may reuse a builtin's name; either
    was listed without stops and a canvas drew the builtin. A stop keeps its alpha (``#rrggbbaa``) when
    any stop of the map is translucent; an opaque map keeps the query's ``#rrggbb``."""
    import matplotlib
    from matplotlib.colors import to_hex

    from .colormaps import STOPS
    at = [i / (STOPS - 1) for i in range(STOPS)]
    rgba = [tuple(float(v) for v in drawn(x)) for x in at]
    registry = matplotlib.colormaps
    if name in getattr(registry, "_builtin_cmaps", ()) and [tuple(float(v) for v in registry[name](x)) for x in at] == rgba:
        return None
    alpha = any(c[3] < 1 for c in rgba)
    return [to_hex(c, keep_alpha=alpha) for c in rgba]


def _measure(fig, table, sreport, height_pt: float, mats: dict, hosts: dict,
             script_lims: dict) -> tuple[dict, dict, dict]:
    """The manifest's parts and axes, measured on the figure the save just wrote (its offsets
    still applied), and the roles the SVG marks. A part drawn in a scaled or rotated axes is
    boxed around its turned box (``mats``, from ``styling.axes_transforms``), and records the
    scale it prints at (``effective_scale``), which the size and stroke checks multiply by."""
    import numpy as np

    from . import props as P
    from . import styling

    # Measured with the text metrics the SVG was laid out with, the SVG renderer's. Agg's round a
    # text to whole pixels at 72 dpi and, under matplotlib < 3.11, pad a math text a pixel a side:
    # a `log$_{10}$` xlabel whose ink was 1.2 mm inside its panel was boxed 0.7 mm outside it.
    renderer = _svg_renderer(fig, height_pt)
    parts: dict[str, dict] = {}
    roles: dict[str, str] = {}
    for n, part in table.parts.items():
        entry: dict = {"kind": part.kind, "role": part.role, "stability": part.stability}
        if part.parent:
            entry["parent"] = part.parent
        if part.group:
            entry["group"] = True
            entry["members"] = part.members
            entry["bbox"] = _union(parts[m].get("bbox") for m in part.members if m in parts)
        else:
            artist = part.artists[0]
            entry["bbox"] = (_bbox(artist, renderer, height_pt, clipped=part.kind == "text")
                             if artist._idofig_drawn else None)
            entry["frame"] = _bbox(artist, renderer, height_pt) if artist._idofig_drawn else None
            entry["offset_in_matrix"] = styling.svg_offset(part)
            own = mats.get(id(artist))
            if own is not None:
                entry["own_matrix"] = [round(v, 6) for v in own[1]]
            host = hosts.get(n)
            if host is not None:
                entry["matrix"] = [round(v, 6) for v in host[0]]
                if entry["bbox"]:
                    entry["bbox"] = styling.map_box(entry["bbox"], host[0])
                if host[1] != 1:
                    entry["effective_scale"] = round(host[1], 6)
            drawn = styling.drawn_vertices(artist, height_pt) if part.kind == "line" and artist._idofig_drawn else None
            if drawn and drawn[1]:
                # Where a canvas draws a handle per vertex, through every SVG matrix the line is in,
                # with the style.json key that moves it ("1.5": a vertex a style inserted), and how
                # many points the script drew (a NaN point has no vertex; "-1" is still the last).
                m = host[0] if host is not None else (1, 0, 0, 1, 0, 0)
                entry["vertex_count"] = drawn[0]
                entry["vertices"] = [{"key": k, "at": [round(m[0] * x + m[2] * y + m[4], 3), round(m[1] * x + m[3] * y + m[5], 3)]}
                                     for k, x, y in drawn[1]]
            if part.kind == "axis" and not artist._idofig_drawn:
                # An axis has no box, drawn or not, so this says it was not (an axes turned off
                # with axis("off"), a hidden axes): its tick marks were held to the line weight.
                entry["drawn"] = False
            # What an editor shows and compares an override with, less what the role refuses.
            refused = P.REFUSED_BY_ROLE.get(part.role, {})
            entry["props"] = {k: v for k, v in styling.get_props(artist, part.kind).items() if k not in refused}
            if undrawn := styling.undrawn_colours(artist, part.kind, entry["props"]):
                entry["undrawn"] = undrawn  # colours it holds and no pixel shows (0.30.0)
            if part.kind == "collection" and "linewidth" in entry["props"] and entry["props"]["linewidth"] is None:
                # Marks of several widths have none; the stroke check reads the thinnest drawn
                # (read from the first mark, [1.0, 0.1] passed Nature's 0.25 pt).
                drawn = [w for w in np.atleast_1d(artist.get_linewidth()) if 0 < w < math.inf]  # NaN is neither
                if drawn:
                    entry["thinnest_pt"] = round(float(min(drawn)), 3)
            cmap = entry["props"].get("cmap")
            if isinstance(cmap, str) and (stops := _script_cmap_stops(cmap, artist.get_cmap())):
                entry["cmap_stops"] = stops
            if part.role == "colorbar" and getattr(artist, "_colorbar", None) is not None:
                # The drawn part it takes its colours from (0.27.0); null: a ScalarMappable drawn nowhere,
                # which no colormap change in this panel reaches.
                entry["follows"] = table.by_artist.get(id(artist._colorbar.mappable))
            if part.role in {"background", "legend-frame"}:
                roles[n] = part.role
            if part.series:
                entry["series"] = part.series
        if n in sreport.base:
            entry["base"] = sreport.base[n]
        if part.kind == "legend" and not part.group:
            # The script's own entries, in its order, with its labels (0.24.0): what `order` indexes, so a
            # GUI reorders by label and sees that the script added or removed one since `order` was written.
            entries = []
            origins = styling.legend_origins(part.artists[0])
            for k, text in enumerate(part.artists[0].get_texts()):
                en = table.by_artist.get(id(text))
                label = sreport.base.get(en, {}).get("text", text.get_text()) if en else text.get_text()
                # Made from a handle that is no drawn part (0.27.0): a proxy, or a tuple of handles; its
                # key follows no series a canvas restyles. Absent when its origin is unknown.
                proxy = origins is not None and not styling.is_drawn_handle(origins[k], table)
                entries.append({"label": label, **({"part": en} if en else {}), **({"proxy": True} if proxy else {})})
            entry["script"] = {"entries": entries}
        parts[n] = entry

    from .naming import all_axes

    axes = {}
    for ax in all_axes(fig):
        an = table.axes_names.get(id(ax))
        if an:
            axes[an] = _axes_info(ax, renderer, height_pt, {id(ax): (ax, *hosts[an])} if an in hosts else {})
            # What the script set, before any override (0.24.0): its limits in its own order (an inverted
            # axis reads inverted) and the frame's size without its own w_mm/h_mm (as drawn when it has none).
            xlim, ylim = script_lims.get(id(ax), (ax.get_xlim(), ax.get_ylim()))
            box = axes[an].get("frame", axes[an]["bbox"])
            laid = vars(ax).get("_idofig_laid_mm") or (pt_to_mm(box[2] - box[0]), pt_to_mm(box[3] - box[1]))
            axes[an]["script"] = {"xlim": [float(v) for v in xlim], "ylim": [float(v) for v in ylim],
                                  "frame_mm": [round(float(v), 3) for v in laid]}
    return parts, axes, roles


def _discovered(root: Path) -> list[str]:
    """Project files this process imported (helpers a producer uses), for staleness."""
    out = set()
    skip = {".venv", "venv", ".idofig", "site-packages", "node_modules", ".git"}
    for mod in list(sys.modules.values()):
        f = getattr(mod, "__file__", None)
        if not f or not f.endswith(".py"):
            continue
        try:
            p = Path(f).resolve()
            relp = p.relative_to(root)
        except (ValueError, OSError):
            continue
        if any(part in skip for part in relp.parts):
            continue
        out.add(relp.as_posix())
    return sorted(out)


# Set by a warm worker (`python -m idofig.warm`) only: called with the context and the (panel id, figure)
# pairs each save is about to write, so the worker can save them again after the script ends. None in
# every other run.
_WARM_HOOK = None


def save(*objs, figure: str | None = None) -> SaveReport:
    """Write each panel's SVG and manifest.

    Accepts the result of :func:`panels`, a single Figure made by :func:`panel`, or several.
    When the script runs outside ``idofig build`` the panels are published in place and the
    figure is recomposed.
    """
    figs: list = []
    ctx: Context | None = None
    def pid_of(key, f):  # a dict's key is the name the script asked for; the figure knows its panel id
        info = getattr(f, "_idofig", None)
        return info["panel"] if info else key

    for obj in objs:
        if isinstance(obj, Panels):
            ctx = ctx or obj.ctx
            figs.extend((pid_of(k, f), f) for k, f in obj.items())
        elif isinstance(obj, dict):
            figs.extend((pid_of(k, f), f) for k, f in obj.items())
        elif isinstance(obj, (list, tuple)):
            for f in obj:
                figs.append((f._idofig["panel"], f))
        else:
            info = getattr(obj, "_idofig", None)
            if info is None:
                raise ContextError("idofig.save() takes figures made by idofig.panels() or idofig.panel()")
            figs.append((info["panel"], obj))
    if ctx is None:
        ctx = resolve_context(figure or (figs[0][1]._idofig["figure"] if figs else None))

    if _WARM_HOOK is not None:  # a warm worker keeps the figures, as they are before this save (idofig.warm, 0.22.0)
        _WARM_HOOK(ctx, figs)
    report = SaveReport()
    outputs: list[tuple[str, str, str]] = []
    for pid, fig in figs:
        if pid is None:  # an unplaced panel: drawn by the script, never saved, composed or checked
            report.unplaced.append(fig._idofig["name"])
            continue
        if ctx.only is not None and pid not in ctx.only:
            report.skipped.append(pid)
            continue
        svg, manifest = _save_one(ctx, pid, fig, report)
        outputs.append((pid, svg, manifest))
        report.panels.append(pid)

    if ctx.staged:
        for pid, svg, manifest in outputs:
            d = ctx.output_dir / pid
            write_atomic(d / "panel.svg", svg)
            write_atomic(d / "manifest.json", manifest)
        from .build import current_versions

        # A script may save panel by panel (`for f in p.values(): idf.save(f)`): each call writes this
        # report, so what an earlier call of THIS run drew is carried along (the staging directory is
        # one run's). The last call's alone left every earlier panel to the fingerprint taken before
        # the run — the very race `drew` closes (0.26.3 review: a spurious warm.diverged for panel a
        # of `save(p["a"]); save(p["b"])`).
        run_file = ctx.output_dir / "_run.json"
        earlier: dict = {}
        if run_file.is_file():
            try:
                got = json.loads(run_file.read_text(encoding="utf-8")).get("drew")
                earlier = got if isinstance(got, dict) else {}
            except (OSError, ValueError):
                earlier = {}
        write_atomic(run_file,
                     dump_json({"discovered": _discovered(ctx.project.root), "versions": current_versions(),
                                "drew": {**earlier, **report.drew}}))
    else:
        for pid, svg, manifest in outputs:
            d = ctx.project.panel_dir(ctx.figure_id, pid)
            write_atomic(d / "panel.svg", svg)
            write_atomic(d / "manifest.json", manifest)
        from .build import after_direct_run

        report.figure_svg = after_direct_run(
            ctx.project, ctx.figure_id, [pid for pid, _, _ in outputs], ctx.script, _discovered(ctx.project.root)
        )
    for pid, items in report.detached.items():
        print(f"idofig: {ctx.figure_id}/{pid}: {len(items)} style override(s) detached: {', '.join(items)}",
              file=sys.stderr)
    for pid, items in report.invalid.items():
        for it in items:
            print(f"idofig: {ctx.figure_id}/{pid}: ignored {it['part']}.{it['prop']}: {it['reason']}",
                  file=sys.stderr)
    return report


def mm(value: float) -> float:
    """Millimetres → inches, for the rare figsize or axes position a script sets itself."""
    return mm_to_in(value)


def pt(value_mm: float) -> float:
    """Millimetres → points."""
    from .units import mm_to_pt

    return mm_to_pt(value_mm)


def axes_mm(fig, left: float, bottom: float, width: float, height: float, **kwargs):
    """Add an axes at an exact position in millimetres from the panel's bottom-left."""
    w_mm = fig.get_figwidth() * 25.4
    h_mm = fig.get_figheight() * 25.4
    return fig.add_axes((left / w_mm, bottom / h_mm, width / w_mm, height / h_mm), **kwargs)

