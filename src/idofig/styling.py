"""Apply a panel's style.json to named parts, before layout, with matplotlib's own setters.

Because overrides are applied to artists (not to the SVG afterwards), a bigger font
re-flows the layout exactly as if the author had typed it into the script.

Resolution order, so the most specific entry wins: wildcard patterns, then groups,
then single parts. An entry that matches nothing is *detached*: reported, kept in the
file, never applied to something else. An invalid property is reported and skipped.
"""

from __future__ import annotations

import fnmatch
import math
from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable

import matplotlib
import numpy as np
from matplotlib.axes import Axes
from matplotlib.collections import PathCollection
from matplotlib.container import Container, ErrorbarContainer
from matplotlib.colors import to_hex, to_rgba
from matplotlib.legend import Legend
from matplotlib.offsetbox import DrawingArea
from matplotlib.text import Annotation
from matplotlib.transforms import Bbox, ScaledTranslation

from . import props as P
from .naming import AUTO, PartTable, _container_members, all_axes, axis_letters, colorbar_extends, host_axes, kind_of
from .units import MM_PER_IN


@dataclass
class StyleReport:
    applied: list[str] = field(default_factory=list)
    detached: list[str] = field(default_factory=list)
    invalid: list[dict] = field(default_factory=list)
    base: dict[str, dict] = field(default_factory=dict)


class Undo(ExitStack):
    """What one save changes on the script's figure to write it (canvas, dpi, size, a frozen
    layout, moved parts, wrapped draws), put back when the save closes it, last change first.
    Left in place, a figure saved again (a notebook re-running its save cell) kept the first
    save's layout — a y label lengthened in between was clipped 2 mm off the panel — and an
    offset removed in between kept its part moved. Style overrides stay set (SPEC.md, Moving a
    part): putting one back takes more than a value (a size replaces every mark's size)."""

    def keep(self, obj: Any, *names: str) -> None:
        """Put these attributes back as they are now (the last named first)."""
        for name in names:
            self.callback(setattr, obj, name, getattr(obj, name))

    def set(self, obj: Any, name: str, value: Any) -> None:
        self.keep(obj, name)
        setattr(obj, name, value)

    def method(self, obj: Any, name: str, fn: Any) -> None:
        """Replace a method on one object; closing takes the replacement off again."""
        if name in vars(obj):
            self.keep(obj, name)
        else:
            self.callback(vars(obj).pop, name, None)  # its class's method answers again
        setattr(obj, name, fn)


def _hex(c: Any) -> str | None:
    """A colour as ``#rrggbb``, or ``none`` when it is fully transparent: matplotlib's "none" is
    (0, 0, 0, 0), and read as black, pcolor's default edge, drawn in no colour, was a stroke
    finding, and an editor showed black edges on bars that had none."""
    try:
        rgba = to_rgba(c)
    except (ValueError, TypeError):
        return None
    return "none" if rgba[3] == 0 else to_hex(rgba, keep_alpha=False)


def mapped_image(artist: Any) -> bool:
    """Whether an image maps values through its colormap: a 2-D array does, RGB(A) pixels do not."""
    a = artist.get_array()
    return a is not None and np.ndim(a) == 2


def _shared_color(colors: Any) -> str | None:
    """A collection's colour: ``none`` when it draws none, its one colour, or None when its
    marks have several. Rows all alike are one colour (0.28.1: a violinplot's extrema lines, one row per
    violin in one colour, read as per-mark colours, and the advisory asked for a fix already made)."""
    if len(colors) == 0 or not colors[:, 3].any():
        return "none"
    return _hex(colors[0]) if (colors == colors[0]).all() else None


def _offsets(artist: Any) -> dict:
    """A part's style offsets: 0 unless ``apply`` recorded one for this save (a script never
    offsets a part, so 0 is its ``base`` too)."""
    return {k: getattr(artist, f"_idofig_{k}", 0.0) for k in P.OFFSETS}


def _transform(artist: Any) -> dict:
    """An axes' scale and rotate: identity unless ``apply`` recorded one for this save."""
    return {"scale": getattr(artist, "_idofig_scale", 1.0), "rotate": getattr(artist, "_idofig_rotate", 0.0)}


def _get_props(artist: Any, kind: str) -> dict:
    """Current values of the styleable properties (for the manifest and for 'was X in code').

    Not read back, so never in the manifest's ``props`` or ``base`` (SPEC.md says the same):
    a legend's ``loc``, a patch's ``color``, a collection's ``color``, its ``size`` unless its
    marks share one, and its ``cmap``/``vmin``/``vmax`` unless it maps values to colours."""
    try:
        if kind == "text":
            return {
                "text": artist.get_text(), "fontsize": _num(artist.get_fontsize()),
                "fontweight": artist.get_fontweight(), "fontstyle": artist.get_fontstyle(),
                "fontfamily": (artist.get_fontfamily() or [None])[0], "color": _hex(artist.get_color()),
                "alpha": _alpha(artist), "visible": artist.get_visible(),
                "rotation": _num(artist.get_rotation(), None),
                **_offsets(artist),
            }
        if kind == "line":
            return {
                "color": _hex(artist.get_color()), "linewidth": _num(artist.get_linewidth()),
                "linestyle": artist.get_linestyle(), "alpha": _alpha(artist), "visible": artist.get_visible(),
                "marker": str(artist.get_marker()), "markersize": _num(artist.get_markersize()),
                "markerfacecolor": _hex(artist.get_markerfacecolor()),
                "markeredgecolor": _hex(artist.get_markeredgecolor()),
            }
        if kind == "patch":
            # Read back so the stroke check skips an edge drawn with no line style (0 wide:
            # `bar(…, linestyle="none", linewidth=0.1)` was a finding). A dash pattern reads "--".
            ls = artist.get_linestyle()
            return {
                "facecolor": _hex(artist.get_facecolor()), "edgecolor": _hex(artist.get_edgecolor()),
                "linewidth": _num(artist.get_linewidth()),
                "linestyle": ls if isinstance(ls, str) else "--", "alpha": _alpha(artist),
                "visible": artist.get_visible(), "hatch": artist.get_hatch(),
            }
        if kind == "collection":
            # An edge in each mark's face colour (`edgecolors="face"`, a scatter's default) merges
            # into the fill: `face`, no stroke (read as the face colours, a scatter's 0.1 pt edge
            # was a finding), unless the mark is all stroke. What was set is read: a
            # colour-mapped collection's mapped colours replace `_edgecolors`.
            edge = getattr(artist, "_original_edgecolor", None)
            face = isinstance(edge, str) and edge.lower() == "face" and not _all_stroke(artist)
            # atleast_1d: an eventplot gives one width, not one per mark; iterated, it raised,
            # and its 0.1 pt spikes passed Nature's 0.25 pt unread.
            widths = {_num(w) for w in np.atleast_1d(artist.get_linewidth())}
            out = {
                "facecolor": _shared_color(artist.get_facecolor()),
                "edgecolor": "face" if face else _shared_color(artist.get_edgecolor()),
                # as for colours: null when the marks differ (the thinnest is `thinnest_pt`)
                "linewidth": widths.pop() if len(widths) == 1 else None,
                "alpha": _alpha(artist), "visible": artist.get_visible(),
            }
            if hasattr(artist, "get_sizes") and len(artist.get_sizes()) == 1:
                out["size"] = _num(artist.get_sizes()[0], None)
            # A contour drawn with `colors=` maps nothing a colormap reaches (0.31.0: it listed an "unnamed" map
            # of 16 identical stops, and a cmap override changed nothing).
            if (getattr(artist, "get_array", None) is not None and artist.get_array() is not None
                    and getattr(artist, "colors", None) is None):
                out["cmap"] = artist.get_cmap().name
                vmin, vmax = artist.get_clim()
                out["vmin"], out["vmax"] = _num(vmin, 6), _num(vmax, 6)
            return out
        if kind == "image":
            out = {"alpha": _alpha(artist), "visible": artist.get_visible()}
            # An RGB(A) picture maps nothing (0.27.0): until then it recorded matplotlib's default
            # "viridis", so a canvas listed a brain render under Colormaps and a pick changed nothing.
            if mapped_image(artist):
                vmin, vmax = artist.get_clim()
                out |= {"cmap": artist.get_cmap().name, "vmin": _num(vmin, 6), "vmax": _num(vmax, 6)}
            return out
        if kind == "axes":
            return {"facecolor": _hex(artist.get_facecolor()), "visible": artist.get_visible(), **_offsets(artist),
                    **_transform(artist), **(_view(artist) if getattr(artist, "name", None) == "3d" else {})}
        if kind == "axis":
            tick = artist.majorTicks[0]  # the tick every later one copies its settings from
            return {"visible": artist.get_visible(), "tickdir": tick.get_tickdir(),
                    "ticklength": _num(tick.tick1line.get_markersize()),
                    "tickwidth": _num(tick.tick1line.get_markeredgewidth())}
        if kind == "spine":
            return {"visible": artist.get_visible(), "linewidth": _num(artist.get_linewidth()),
                    "color": _hex(artist.get_edgecolor())}
        if kind == "legend":
            texts = artist.get_texts()
            return {"visible": artist.get_visible(), "frameon": artist.get_frame_on(),
                    "fontsize": _num(texts[0].get_fontsize()) if texts else None,
                    "title": artist.get_title().get_text(), **_offsets(artist),
                    "rotate": getattr(artist, "_idofig_rotate", 0.0)}
    except Exception:  # a getter a third-party artist does not implement
        return {}
    return {}


def view_zoom(ax) -> float:
    """A 3D axes' zoom, read back from its box: ``set_box_aspect(aspect, zoom)`` stores the aspect
    scaled to ``K * zoom`` long, K being 1.8294640721620434 (matplotlib 3.2's look), times 25/24
    since 3.9 (its automargin change)."""
    import matplotlib

    k = 1.8294640721620434 * (25 / 24 if tuple(int(v) for v in matplotlib.__version__.split(".")[:2]) >= (3, 9) else 1)
    return float(np.linalg.norm(ax._box_aspect)) / k


def _view(ax) -> dict:
    """A 3D axes' view as drawn: what style.json's ``elev`` … ``proj`` set (0.11.0)."""
    return {"elev": _num(ax.elev), "azim": _num(ax.azim), "roll": _num(ax.roll), "zoom": _num(view_zoom(ax), 6),
            "proj": "ortho" if ax._focal_length == math.inf else "persp"}


def _set_view(ax, key: str, value: Any) -> None:
    if key == "proj":
        if value != _view(ax)["proj"]:  # set again, a script's own focal length went back to 1
            ax.set_proj_type(value)
    elif key == "zoom":
        ax.set_box_aspect(ax._roll_to_vertical(ax._box_aspect), zoom=value)
    else:
        # What `view_init(elev=…)` stores; called, it reset the angles it was not given to the
        # axes' initial ones and its vertical axis to z.
        setattr(ax, key, float(value))


_COLOURS = ("color", "facecolor", "edgecolor", "markerfacecolor", "markeredgecolor")
_NO_LINE = (None, "None", "none", " ", "")


def undrawn_colours(artist: Any, kind: str, props: dict) -> list[str]:
    """The colour properties of ``props`` that draw nothing (0.30.0): every one of a hidden part, a line with
    no point, a collection with no mark (or only marks of size 0); a line's ``color`` when it draws no segment
    (markers only, or a zero width), a marker's colours when it draws no marker, a face no marker shape fills or
    a patch leaves unfilled, an edge of zero width. An editor reading the colours a panel draws leaves them out: a
    markers-only line keeps matplotlib's cycle colour as its ``color`` (``#1f77b4``), which no pixel shows."""
    have = [k for k in _COLOURS if isinstance(props.get(k), str) and props[k] != "none"]
    if not have:
        return []
    if not artist.get_visible():
        return have
    out: set[str] = set()
    if kind == "line":
        xy = np.asarray(artist.get_xydata(), dtype=float).reshape(-1, 2)
        n = int(np.isfinite(xy).all(axis=1).sum())
        if artist.get_linestyle() in _NO_LINE or not artist.get_linewidth() > 0 or n < 2:
            out.add("color")
        if artist.get_marker() in _NO_LINE or not artist.get_markersize() > 0 or n < 1:
            out |= {"markerfacecolor", "markeredgecolor"}
        else:
            if not artist.get_markeredgewidth() > 0:
                out.add("markeredgecolor")
            if not artist._marker.is_filled() or artist.get_fillstyle() == "none":
                out.add("markerfacecolor")
    elif kind == "patch":
        if not artist.get_fill():
            out.add("facecolor")
        if not artist.get_linewidth() > 0:
            out.add("edgecolor")
    elif kind == "collection":
        marks = len(artist.get_offsets()) if isinstance(artist, PathCollection) else len(artist.get_paths())
        sizes = np.asarray(artist.get_sizes() if isinstance(artist, PathCollection) else [1.0], dtype=float)
        if not marks or (sizes.size and not np.any(sizes > 0)):
            return have
        if not np.any(np.asarray(artist.get_linewidth(), dtype=float) > 0):
            out.add("edgecolor")
    return [k for k in have if k in out]


def get_props(artist: Any, kind: str) -> dict:
    """Style values and the common post-layout geometry contract; a line's ``vertices`` only when
    a style set them (absent, a manifest keeps the bytes it had before 0.15.0)."""
    bent = getattr(artist, "_idofig_vertices", None)
    return {**_get_props(artist, kind), **_offsets(artist), **_transform(artist), **({P.VERTICES: bent} if bent else {})}


def svg_offset(part) -> bool:
    """Moves new artist kinds in SVG; preserve established text/legend/axes placement."""
    return part.kind not in {"text", "axes", "legend"} or part.role in {"tick", "legend-entry", "legend-title"}


def _num(v: Any, places: int | None = 3) -> float | None:
    """``v`` rounded to ``places`` (None: as it is), or None when it is no finite number.
    matplotlib draws with a NaN without a word (an all-NaN image's limits, `lw=float("nan")`),
    and a manifest is JSON, which has none: every panel's save failed in the encoder."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v if places is None else round(v, places)


def _alpha(artist: Any) -> float | None:
    """A part's one alpha, or None when it has none or each mark has its own (an array, which
    stopped every panel's save in the JSON encoder)."""
    a = artist.get_alpha()
    return None if np.ndim(a) else _num(a, None)


def _all_stroke(coll: Any) -> bool:
    """Whether a scatter's marks are strokes alone ('+', 'x', '|', '_', '1'–'4', tick markers):
    their edge, which matplotlib sets to ``face`` itself, is the whole mark, and read as
    ``face`` a '+' drawn 0.1 pt wide passed Nature's 0.25 pt. Only a scatter is asked: other
    collections' marks have an inside, and a pcolormesh makes paths of its cells only when
    asked (0.8 s for 700 × 700)."""
    if not isinstance(coll, PathCollection):
        return False
    return all(len(line) <= 2 for path in coll.get_paths() for line in path.to_polygons(closed_only=False))


# What a warm worker can put back of an artist as the script left it (0.28.0, SPEC.md *Edits land warm*):
# per kind, the properties whose setter takes back exactly what its getter (or the attribute named) gave.
# A removed override of one of these is previewed warm; any other stays set on a live figure, and its
# removal waits for the script (`removed-override`). Measured warm == cold for every kind × property on the parts
# scripts commonly draw: tests/test_warm_reversible.py (matplotlib 3.8.4 and 3.11.2).
REVERSIBLE = {
    "text": ("visible", "alpha", "color", "fontsize", "fontweight", "fontstyle", "fontfamily", "text"),
    "line": ("visible", "alpha", "color", "linewidth", "markersize", "markerfacecolor", "markeredgecolor"),
    "patch": ("visible", "alpha", "facecolor", "edgecolor", "color", "linewidth", "hatch"),
    "collection": ("visible", "alpha", "cmap", "vmin", "vmax", "facecolor", "edgecolor", "color"),
    "image": ("visible", "alpha", "cmap", "vmin", "vmax"),
    # a 3D view (0.31.0): the angles, zoom and projection are the axes' own attributes, put back exactly
    "axes": ("visible", *P.VIEW),
    "axis": ("visible",),
    "legend": ("visible",),
}
# Read as the setter takes it back, where the getter answers something else: a patch's or collection's
# colours as given (before its alpha), a patch's width as stored, a marker's colour as given ("auto"
# follows the line's colour; what the getter resolves it to would not).
_STATE = {("patch", "facecolor"): "_original_facecolor", ("patch", "edgecolor"): "_original_edgecolor",
          ("patch", "linewidth"): "_linewidth", ("collection", "facecolor"): "_original_facecolor",
          ("collection", "edgecolor"): "_original_edgecolor", ("line", "markerfacecolor"): "_markerfacecolor",
          ("line", "markeredgecolor"): "_markeredgecolor"}
# Put back in this order: a patch's or collection's alpha recolours from the colours it was given.
_PUT_ORDER = ("alpha", "facecolor", "edgecolor", "color", "markerfacecolor", "markeredgecolor", "linewidth",
              "markersize", "hatch", "cmap", "vmin", "vmax", "fontsize", "fontweight", "fontstyle", "fontfamily",
              "text", *P.VIEW, "visible")
# Set only in a warm worker (idofig.warm): {id(artist): (artist, kind, {prop: what the script left}, {attribute:
# what the script left})}, each prop read the first time an override sets it, so every value is the script's; None in
# every other run (a build). The attributes are every one of the artist's own a setter replaced, read before it ran
# the first time it replaced it: a setter touches more than its getter tells — a patch's `set_color` also sets its
# hatch colour (`_hatch_color`), which putting the face and edge back left green (review of f9688ce, warm != cold).
# Put back after the props, they make the artist's own state the script's whatever matplotlib's setters do; a setter
# that changes another object in place (a colormap's colorizer, a colorbar) is the props' to put back.
# Only what was set is put back: a 3D collection's setters also recompute its shaded colours, so putting
# back a face colour nobody set redrew a lit surface flat (measured 2026-12-11, a cortex panel diverged).
ORIGINALS: dict | None = None
_ABSENT = object()  # an attribute a setter added: put back by removing it
_NOT_STATE = ("_idofig", "_stale", "stale_callback")  # idofig's own records (put back by name), and the redraw flag


def _same(same_color, a: Any, b: Any) -> bool:
    try:
        return bool(same_color(a, b))
    except (ValueError, TypeError):
        return False


def _was(artist: Any, kind: str, key: str) -> Any:
    """What ``key`` of ``artist`` is now, read as its setter takes it back."""
    attr = _STATE.get((kind, key))
    if key in ("vmin", "vmax"):
        return artist.get_clim()[key == "vmax"]
    if kind == "axes" and key in P.VIEW:
        return _view(artist)[key]
    return getattr(artist, attr) if attr else getattr(artist, f"get_{key}")()


def revert_overrides() -> None:
    """Every artist a warm worker's saves restyled put back as its script left it, for the properties
    ``REVERSIBLE`` names (0.28.0): a save then applies style.json from there, so an override removed
    since the last save is drawn as the script drew it — as a run of the script draws it."""
    for artist, kind, was, attrs in (ORIGINALS or {}).values():
        for key in sorted(was, key=_PUT_ORDER.index):
            if key == "vmax" and "vmin" in was:
                continue  # put back with vmin, at once: one bound at a time can pass through vmin > vmax
            if key == "vmin":
                _keeping_ticks(artist, lambda: _clim(artist, was["vmin"], was.get("vmax", artist.get_clim()[1])))
            else:
                _apply(artist, kind, key, was[key])
            solids_again = artist.__dict__.get("_idofig_set")
            if solids_again:
                solids_again.pop(key, None)  # a colorbar's own override, set again on new solids: gone with it
        for k, v in attrs.items():  # then what else a setter changed, exactly as the script left it
            if v is _ABSENT:
                artist.__dict__.pop(k, None)
            else:
                artist.__dict__[k] = v
        artist.stale = True


def reversible(kind: str | None, key: str) -> bool:
    """Whether a warm worker previews the removal of ``key`` on a part of ``kind`` (None: a pattern, which
    may match any kind)."""
    if kind == "mixed":  # a group of lines, patches and collections (an errorbar or stem series): all of them
        return all(key in REVERSIBLE[k] for k in ("line", "patch", "collection"))
    if kind == "colorbar-solids":  # its norm is its mappable's: the bounds are the mappable's to put back (_set)
        return key in REVERSIBLE["collection"] and key not in ("vmin", "vmax")
    return key in REVERSIBLE.get(kind, ()) if kind else all(key in keys for keys in REVERSIBLE.values())


def _set(artist: Any, kind: str, key: str, value: Any) -> None:
    if ORIGINALS is None or key not in REVERSIBLE.get(kind, ()) or (key in ("vmin", "vmax") and _is_solids(artist)):
        return _apply(artist, kind, key, value)
    _, _, was, attrs = ORIGINALS.setdefault(id(artist), (artist, kind, {}, {}))
    # a patch's or collection's colour is both its face and its edge (0.30.0: a collection's, for an errorbar series)
    both = key == "color" and kind in ("patch", "collection") and not _line_contour(artist)
    one = "facecolor" if getattr(artist, "_idofig_face_only", False) else "edgecolor"
    for k in ("facecolor", "edgecolor") if both and one == "edgecolor" else (one,) if key == "color" and kind in (
            "patch", "collection") else (key,):
        if k not in was:
            was[k] = _was(artist, kind, k)
    before = dict(vars(artist))
    _apply(artist, kind, key, value)
    for k, v in vars(artist).items():
        if k not in attrs and not k.startswith(_NOT_STATE) and (k not in before or before[k] is not v):
            attrs[k] = before.get(k, _ABSENT)


def _line_contour(artist: Any) -> bool:
    """Whether ``artist`` is a contour of lines (``ax.contour``, a topomap's or a slice's): a colour is its lines'."""
    from matplotlib.contour import ContourSet

    return isinstance(artist, ContourSet) and not artist.filled


def _is_solids(artist: Any) -> bool:
    """Whether ``artist`` is a colorbar's solids, which draw with their mappable's norm: a bound recorded on them
    would be the mappable's override, put back over the mappable's own (measured: warm != cold)."""
    cbar = getattr(getattr(artist, "axes", None), "_colorbar", None)
    return cbar is not None and cbar.solids is artist


def _apply(artist: Any, kind: str, key: str, value: Any) -> None:
    if key == "alpha" and (np.ndim(value) or np.ndim(artist.get_alpha())):
        # matplotlib compares the new alpha with the old one (`alpha != self._alpha`), which raises when either
        # is an array (a scatter's alpha per mark): an alpha override on one failed the save, warm and cold.
        artist._alpha = None
    if key in _MOVES:  # recorded now, applied once the layout is frozen (apply_offsets, axes_transforms)
        setattr(artist, f"_idofig_{key}", float(value))
    elif key == P.VERTICES:  # recorded now, applied once the layout is frozen (apply_vertices)
        artist._idofig_vertices = dict(value)
    elif kind == "text":
        axis = _axis3d_of(artist) if key == "rotation" else None
        if axis is not None:
            # A 3D axis turns a label longer than 4 characters to its angle at every draw, over
            # any rotation set (`rotation: 0` on "depth" was drawn at 87.4°).
            axis.set_rotate_label(False)
        {"text": artist.set_text, "fontsize": artist.set_fontsize, "fontweight": artist.set_fontweight,
         "fontstyle": artist.set_fontstyle, "fontfamily": artist.set_fontfamily, "color": artist.set_color,
         "alpha": artist.set_alpha, "visible": artist.set_visible, "rotation": artist.set_rotation}[key](value)
    elif kind == "line":
        if key == "color":
            # Markers drawn in the line's colour keep following it (0.30.0): an errorbar's caps carry their
            # colour as an explicit marker edge, so a recoloured series left its caps in the old colour.
            # A marker the script gave a colour of its own (a white face) keeps it.
            # An errorbar's cap is drawn in its marker's colour alone (`bar(yerr=…)` leaves its line colour at the
            # cycle's while its marker edge is the ecolor), so a cap's markers always take the colour.
            from matplotlib.colors import same_color
            old = artist.get_color()
            cap = any(isinstance(c, ErrorbarContainer) and any(artist is m for m in c.lines[1])
                      for c in getattr(getattr(artist, "axes", None), "containers", []))
            for raw, setter in (("_markeredgecolor", artist.set_markeredgecolor),
                                ("_markerfacecolor", artist.set_markerfacecolor)):
                given = getattr(artist, raw, "auto")
                if not (isinstance(given, str) and given in ("auto", "none")) and (cap or _same(same_color, given, old)):
                    setter(value)
        {"color": artist.set_color, "linewidth": artist.set_linewidth, "linestyle": artist.set_linestyle,
         "alpha": artist.set_alpha, "visible": artist.set_visible, "marker": artist.set_marker,
         "markersize": artist.set_markersize, "markerfacecolor": artist.set_markerfacecolor,
         "markeredgecolor": artist.set_markeredgecolor}[key](value)
    elif kind == "patch":
        if key == "color" and getattr(artist, "_idofig_face_only", False):
            return artist.set_facecolor(value)  # an electrode's disc: its ring stays white (0.31.0)
        {"facecolor": artist.set_facecolor, "edgecolor": artist.set_edgecolor, "color": artist.set_color,
         "linewidth": artist.set_linewidth, "linestyle": artist.set_linestyle, "alpha": artist.set_alpha,
         "visible": artist.set_visible, "hatch": artist.set_hatch}[key](value)
    elif kind == "collection":
        if key == "color" and _line_contour(artist):
            artist.set_edgecolor(value)  # a line contour fills nothing: set_color made it solid (0.31.0)
        elif key == "size":
            artist.set_sizes([value])
        elif key in ("cmap", "vmin", "vmax"):
            _set_mapping(artist, key, value)
        else:
            {"facecolor": artist.set_facecolor, "edgecolor": artist.set_edgecolor, "color": artist.set_color,
             "linewidth": artist.set_linewidth, "alpha": artist.set_alpha, "visible": artist.set_visible}[key](value)
    elif kind == "image":
        if key in ("cmap", "vmin", "vmax"):
            _set_mapping(artist, key, value)
        else:
            {"alpha": artist.set_alpha, "visible": artist.set_visible}[key](value)
    elif kind == "axes":
        if key in P.VIEW:
            _set_view(artist, key, value)
        elif key in P.AXES_SIZE:  # recorded now, applied once the layout is frozen (apply_offsets)
            setattr(artist, f"_idofig_{key}", float(value))
        elif key in P.LIMITS:
            # A view, set before the layout so tick labels are laid out for it; on a shared axis
            # the limit is the share group's (matplotlib sets every sibling). `xmin` is the lowest
            # value shown, on whichever side the script's axis puts it (an inverted one: the right).
            lim = artist.get_xlim() if key[0] == "x" else artist.get_ylim()
            first = (key[1:] == "min") != (lim[0] > lim[1])  # the bound matplotlib calls left/bottom
            (artist.set_xlim if key[0] == "x" else artist.set_ylim)(*((value, None) if first else (None, value)))
            artist.__dict__.setdefault("_idofig_limits", {})[key] = value
        else:
            {"facecolor": artist.set_facecolor, "visible": artist.set_visible}[key](value)
    elif kind == "axis":
        if key == "visible":
            artist.set_visible(value)
        elif key == "tickdir":  # minor ticks too: a figure with inward major and outward minor ticks looks broken
            artist.set_tick_params(which="both", direction=value)
        else:
            artist.set_tick_params(which="major", **{{"ticklength": "length", "tickwidth": "width"}[key]: value})
    elif kind == "spine":
        {"visible": artist.set_visible, "linewidth": artist.set_linewidth, "color": artist.set_edgecolor}[key](value)
    elif kind == "legend":
        if key == "visible":
            artist.set_visible(value)
        elif key == "frameon":
            artist.set_frame_on(value)
        elif key == "fontsize":
            for text in artist.get_texts():
                text.set_fontsize(value)
        elif key == "title":
            artist.set_title(value)
        elif key == "loc":
            if hasattr(artist, "set_loc"):
                artist.set_loc(value)
            else:  # matplotlib < 3.8
                artist._loc = artist.codes[value]
        elif key in P.LEGEND_SHAPE:
            setattr(artist, f"_idofig_{key}", value)
            _repack_legend(artist)


def _clim(artist: Any, vmin: Any, vmax: Any) -> None:
    """Both bounds of a mappable's norm at once, a None one too (``set_clim`` skips a None: a script's unscaled
    norm put back by a warm worker would keep the override's bound)."""
    artist.set_clim(vmin, vmax)
    for key, value in (("vmin", vmin), ("vmax", vmax)):
        if value is None:
            setattr(artist.norm, key, None)


def _set_mapping(artist: Any, key: str, value: Any) -> None:
    _keeping_ticks(artist, lambda: artist.set_cmap(value) if key == "cmap"
                   else artist.set_clim(**{key: value}))


def _long(cb: Any) -> Any:
    """A colorbar's long axis: ``long_axis`` from matplotlib 3.10 (a property), ``_long_axis()`` before."""
    return cb.long_axis if "long_axis" in dir(type(cb)) else cb._long_axis()


def _keeping_ticks(mappable: Any, change) -> None:
    """``change`` (a colormap or a bound of ``mappable``), with every colorbar that follows it keeping its tick
    locators and formatters (0.31.0). matplotlib's ``update_normal``, which the change calls, resets them whenever
    it takes the norm for another (always, under 3.11): a script's ``set_ticks(…, labels=…)`` was dropped — "0.1"
    drawn "0.10" — and the colorbar's tick parts renamed (``ytick2.0-1`` → ``ytick2.0-10``), detaching their
    overrides, in a build and warm alike."""
    fig = getattr(getattr(mappable, "figure", None), "figure", None)  # a subfigure's `figure` is its root
    bars = [ax._colorbar for ax in (all_axes(fig) if fig is not None else [])
            if getattr(ax, "_colorbar", None) is not None and ax._colorbar.mappable is mappable]
    # Read off the long axis, not the colorbar: `cb.set_ticks(…, labels=…)` puts its formatter on the axis alone.
    kept = [(cb, cb._locator, cb._formatter, cb._minorlocator, cb._minorformatter, _long(cb).get_scale(),
             [getattr(_long(cb), f"get_{w}_{t}")() for w in ("major", "minor") for t in ("locator", "formatter")])
            for cb in bars]
    change()
    for cb, loc, fmt, minloc, minfmt, scale, tickers in kept:
        axis = _long(cb)
        if axis.get_scale() != scale:
            continue  # the norm's scale changed (linear → log): matplotlib's new ticks are the right ones
        cb._locator, cb._formatter, cb._minorlocator, cb._minorformatter = loc, fmt, minloc, minfmt
        for (w, t), v in zip([(w, t) for w in ("major", "minor") for t in ("locator", "formatter")], tickers):
            getattr(axis, f"set_{w}_{t}")(v)


def _legend_entries(legend) -> list:
    """A legend's entry boxes (each a marker and its label) in the order the script made them,
    kept the first time a style reorders it: re-packed from what an earlier save packed, an order
    applied at every save turned the entries again each time."""
    entries = legend.__dict__.get("_idofig_entries")
    if entries is None:
        legend._idofig_columns = list(legend._legend_handle_box.get_children())  # the script's packing
        entries = [e for column in legend._idofig_columns for e in column.get_children()]
        legend._idofig_entries = entries
        legend._idofig_script_ncols = legend._ncols
    return entries


def _order(value: str) -> list[int]:
    return [int(i) for i in value.split(",")]


def _repack_legend(legend) -> None:
    """Pack a legend's entries in ``ncols`` columns and in ``order`` (each the script's when not set),
    filled column by column as matplotlib packs them; the entries themselves (and so their names
    and the series they are joined to) are the script's."""
    from matplotlib.offsetbox import VPacker

    entries = _legend_entries(legend)
    if not entries:  # a legend with no entry has nothing to pack (an order on it is invalid, late_problem)
        return
    order = getattr(legend, "_idofig_order", None)
    ncols = int(getattr(legend, "_idofig_ncols", None) or legend._idofig_script_ncols)
    shown = [entries[i] for i in _order(order)] if order else list(entries)
    first = legend._legend_handle_box.get_children()[0]
    columns = [VPacker(pad=0, sep=first.sep, align=first.align, children=list(c))
               for c in np.array_split(np.array(shown, dtype=object), ncols) if len(c)]
    legend._ncols = ncols
    legend._legend_handle_box._children = columns
    figure = legend.figure
    if figure is not None:
        for c in columns:
            c.set_figure(figure)


def late_problem(artist: Any, kind: str, key: str, value: Any, entry: dict | None = None) -> str | None:
    """Why a value valid on its own does not fit the part as the script drew it (known only at
    the draw), or None: reported as invalid, kept in the file, applied to nothing. ``entry`` is
    the rest of the style entry being applied (a limit's other bound may be in it)."""
    if key == "cmap" and isinstance(value, str) and value not in matplotlib.colormaps:
        # Until 0.25 set_cmap raised here and the whole panel failed to build, traceback and all.
        return f"{value!r} is not a colormap matplotlib {matplotlib.__version__} has (`idofig colormaps` lists them)"
    if (kind == "collection" and key in ("color", "facecolor") and getattr(artist, "_idofig_mesh", None)
            and artist.get_array() is not None):
        return "its colours come from its values: set cmap (and vmin/vmax) instead"
    if kind == "legend" and key == "order":
        n = len(_legend_entries(artist))
        if sorted(_order(value)) != list(range(n)):
            return f"order must list each of the legend's {n} entries once, 0 to {n - 1} (got {value!r})"
    if kind == "axes" and key in P.LIMITS:
        scale = artist.get_xscale() if key[0] == "x" else artist.get_yscale()
        if scale == "log" and value <= 0:
            return f"{key} must be positive on a log axis (got {value:g})"
        # The other bound: the same entry's, else the one drawn now (the script's, or an earlier
        # entry's). Applied regardless, a pair that crossed inverted the axis without a word.
        other = key[0] + ("max" if key.endswith("min") else "min")
        lim = sorted(artist.get_xlim() if key[0] == "x" else artist.get_ylim())
        bound = (entry or {}).get(other, lim[1] if other.endswith("max") else lim[0])
        lo, hi = (value, bound) if key.endswith("min") else (bound, value)
        if not lo < hi:
            return (f"{key} {value:g} is not {'below' if key.endswith('min') else 'above'} the axis' {other} "
                    f"{bound:g}: set {other} too (the view would be empty or reversed)")
    return None


def shared_limit_warnings(table: PartTable) -> list[str]:
    """Two axes of one share group given different limits: one value prints for all of them (the
    one applied last), and the other entry must not look applied."""
    seen: dict[tuple[int, str], tuple[str, Any]] = {}
    out = []
    for name, part in sorted(table.parts.items()):
        for ax in part.artists if not part.group else []:
            for key, value in (getattr(ax, "_idofig_limits", None) or {}).items() if isinstance(ax, Axes) else []:
                group = ax.get_shared_x_axes() if key[0] == "x" else ax.get_shared_y_axes()
                rep = min(id(a) for a in group.get_siblings(ax))
                first = seen.setdefault((rep, key), (name, value))
                if first[0] != name and first[1] != value:
                    out.append(f"{first[0]} and {name} share their {key[0]} axis and set {key} to {first[1]:g} and "
                               f"{value:g}: one limit prints for both ({value:g}, the one applied last)")
    return out


_LEGEND_KEYS = {"color", "facecolor", "edgecolor", "linewidth", "linestyle", "alpha", "marker", "markersize",
                "markerfacecolor", "markeredgecolor", "hatch"}


def record_legend_origins() -> None:
    """Keep, on each entry of every legend built from now on, the handle it was made from
    (``entry._idofig_origin``: a ``Line2D``, a ``BarContainer``, a proxy ``Patch`` …). matplotlib
    keeps no link from an entry to it; its builder is handed each one, so the record is made there,
    when the script builds its legend, before any override, and stays on the live figure (a warm
    save reads the record a cold run made) and on the entry through a repack. Until 0.26.1 a key
    was found by its text: a twin's or a proxy's key sharing the label was restyled, a renamed one
    never, and a warm save whose entry text was overridden found none."""
    from functools import wraps

    build = Legend.__dict__.get("_init_legend_box")
    if build is None or hasattr(build, "__wrapped__"):  # another matplotlib, or recorded already
        return

    @wraps(build)
    def recording(self, *args, **kwargs):
        build(self, *args, **kwargs)
        try:
            handles, labels = (list(args) + [kwargs.get("handles"), kwargs.get("labels")])[:2]
            hmap = self.get_legend_handler_map()
            # the entries matplotlib packs: one per handle it has a handler for, in order
            made = [h for h, _ in zip(handles, labels) if self.get_legend_handler(hmap, h) is not None]
            entries = [e for column in self._legend_handle_box.get_children() for e in column.get_children()]
            if len(made) == len(entries):
                for entry, handle in zip(entries, made):
                    entry._idofig_origin = handle
        except Exception:  # internals that differ leave the origins unknown (said at the save), never a failed legend
            pass

    Legend._init_legend_box = recording


def legend_origins(legend: Any) -> list | None:
    """The handle each entry of ``legend`` was made from, in its texts' order, or None when any is
    unknown (``record_legend_origins`` recorded nothing for this matplotlib or this legend)."""
    try:
        entries = [e for column in legend._legend_handle_box.get_children() for e in column.get_children()]
    except AttributeError:
        return None
    if len(entries) != len(legend.get_texts()) or any("_idofig_origin" not in vars(e) for e in entries):
        return None
    return [e._idofig_origin for e in entries]


def is_drawn_handle(handle: Any, table: PartTable) -> bool:
    """Whether a legend handle is a part the panel draws (a container: any of its members); a tuple
    of handles (``HandlerTuple``) or a proxy artist added to no axes is not."""
    members = _container_members(handle) if isinstance(handle, Container) else [handle]
    return any(table.claimed(m) for m in members)


def _series(artist: Any) -> tuple[list, list]:
    """The artists one series is, and what a legend entry made from it can have been made from. A
    bar, errorbar or stem series is its container (matplotlib labels the container and makes every
    bar, cap and stem ``_nolegend_``; ``hist`` labels its first bar alone, so its legend is made from
    that bar): read from the styled artist, as until 0.26.0 a bar series' key never followed."""
    for c in getattr(getattr(artist, "axes", None), "containers", []):
        members = _container_members(c)
        if any(m is artist for m in members):
            return members, [c, *members]
    return [artist], [artist]


def _sync_legend(table: PartTable, names: list[str], props: dict) -> None:
    """A legend entry is a copy of its series made when the legend was built; restyling the
    series must restyle its key too, or the legend describes a different plot. A key follows the
    series it was made from (``record_legend_origins``), whatever its text says and wherever its
    legend is, never another that shares its label; a legend whose origins are unknown is left as
    drawn and said once. Only an entry that addresses the whole series moves its key (a group, or a
    pattern over every member): one bar's override is that bar's. Every artist of the key takes
    what its kind can (an errorbar's key is a line, caps and bars)."""
    wanted = {k: v for k, v in props.items() if k in _LEGEND_KEYS}
    if not wanted:
        return
    styled = {id(a) for n in names for a in table.parts[n].artists}
    origins: set[int] = set()
    for name in names:
        for artist in table.parts[name].artists:
            if kind_of(artist) not in {"line", "patch", "collection"}:
                continue
            members, made_from = _series(artist)
            if all(id(m) in styled for m in members):
                origins.update(map(id, made_from))
    if not origins:
        return
    for lname, part in table.parts.items():
        legend = part.artists[0] if not part.group and part.artists else None
        if not isinstance(legend, Legend):
            continue
        for column in legend._legend_handle_box.get_children():
            for entry in column.get_children():
                if "_idofig_origin" not in vars(entry):
                    note = (f"{lname}: the series its keys were made from is not known (a legend built where "
                            "idofig cannot record it), so its keys stay as the script drew them")
                    if note not in table.warnings:
                        table.warnings.append(note)
                    continue
                if id(entry._idofig_origin) not in origins:
                    continue
                for box in entry.get_children():
                    if isinstance(box, DrawingArea):
                        for handle in box.get_children():
                            _set_key(handle, wanted)


def _set_key(handle: Any, wanted: dict) -> None:
    hk = kind_of(handle)
    for key, value in wanted.items():
        if hk and not P.validate(hk, {key: value}):
            try:
                _set(handle, hk, key, value)
            except Exception:  # a handle type without that setter
                pass


# The colorbar's own overrides set again on solids drawn anew: all but its range, which is the
# mappable's norm (shared), and set on new solids it makes matplotlib draw them anew once more.
_SOLIDS_AGAIN_SKIP = {"vmin", "vmax"}
# What a colorbar makes anew with its solids; each keeps its own overrides to be set again (0.28.1: an extend
# triangle's were never recorded, so a cmap override drew it in the new colormap while the manifest said applied).
_DRAWN_ANEW = {"colorbar-solids", "colorbar-extend"}


def _follow_colorbars(table: PartTable) -> None:
    """A colorbar draws its solids anew whenever its image or collection changes (matplotlib's
    ``update_normal``, on a ``cmap``/``vmin``/``vmax`` override), so its colours follow the
    mappable's. Until 0.26.0 the part ``<cbar>.solids`` kept naming the removed artist: the
    manifest said the old colormap, panel.svg lost the solids' id, and the colorbar's own override
    was dropped when the mappable's was applied after it. The part is moved to the solids drawn,
    and the colorbar's own overrides are set on them again, so they win on the colorbar."""
    for name, part in table.parts.items():
        if part.role != "colorbar-solids" or part.parent not in table.parts:
            continue
        cbar = getattr(table.parts[part.parent].artists[0], "_colorbar", None)
        # Its extend triangles are made anew with its solids (0.27.0, now that they are parts by name).
        drawn = [(name, getattr(cbar, "solids", None), "collection")]
        drawn += [(f"{part.parent}.extend.{side}", patch, "patch") for side, patch in colorbar_extends(cbar)]
        for pname, live, kind in drawn:
            if pname not in table.parts:
                continue
            q = table.parts[pname]
            old = q.artists[0]
            if live is None or live is old:
                continue
            table.by_artist.pop(id(old), None)
            table.by_artist[id(live)] = pname
            q.artists[0] = live
            live.set_gid(old.get_gid())
            for attr in (AUTO, "_idofig_base", "_idofig_set"):
                if attr in old.__dict__:
                    live.__dict__[attr] = old.__dict__[attr]
            for key, value in live.__dict__.get("_idofig_set", {}).items():
                if key not in _SOLIDS_AGAIN_SKIP:
                    _set(live, kind, key, value)


def _targets(table: PartTable, pattern: str) -> tuple[list[str], bool]:
    """Names of single parts an entry addresses, and whether it addresses a group."""
    if pattern in table.parts:
        part = table.parts[pattern]
        if part.group:
            return list(part.members), True
        return [pattern], False
    if "*" in pattern:
        hits = [n for n, part in table.parts.items() if not part.group and fnmatch.fnmatchcase(n, pattern)]
        return hits, True
    return [], False


def _movers(table: PartTable, names: list[str]) -> list[str]:
    """Of the parts an entry addresses, those a move moves itself: a part drawn in an axes the
    same entry moves comes along with its axes (moved again, `main.*` moved main's labels twice
    as far as main)."""
    contained = set()
    def descend(artist):
        for child in artist.get_children():
            if id(child) not in contained:
                contained.add(id(child))
                descend(child)
    for name in names:
        for artist in table.parts[name].artists:
            descend(artist)
    return [name for name in names if not any(id(a) in contained for a in table.parts[name].artists)]



# What moves a part as a whole, with what is drawn in it: taken in the final pass, and on a group
# or pattern entry by the parts not drawn in an axes the same entry moves (`_movers`).
_MOVES = P.OFFSETS + P.TRANSFORMS


def _specificity(pattern: str, table: PartTable) -> int:
    if "*" in pattern:
        return 0
    part = table.parts.get(pattern)
    return 1 if part is not None and part.group else 2


def apply(table: PartTable, style: dict, report: StyleReport, *, final: bool) -> None:
    """Apply every entry that resolves now. With ``final``, whatever still resolves to
    nothing is recorded as detached."""
    entries = sorted(style.get("parts", {}).items(), key=lambda kv: (_specificity(kv[0], table), kv[0]))
    for pattern, props in entries:
        _follow_colorbars(table)
        names, group = _targets(table, pattern)
        if not names:
            if final and pattern not in report.applied and pattern not in report.detached:
                report.detached.append(pattern)
            continue
        good: dict[str, Any] = {}
        movers = _movers(table, names)
        for key, value in props.items():
            if key in _MOVES and not final:
                # Taken in the final pass, when every part has its role: before the draw, a tick
                # label with a gid is not known to be one, and its offset got past the refusal.
                continue
            problems = []
            for kind, role in {(table.parts[n].kind, table.parts[n].role)
                               for n in (movers if key in _MOVES else names)}:
                problems += P.validate(kind, {key: value}, group=group or len(names) > 1, role=role)
            if problems:
                entry = {"part": pattern, "prop": key, "reason": "; ".join(sorted(set(problems)))}
                if entry not in report.invalid:
                    report.invalid.append(entry)
            else:
                good[key] = value
        for name in names:
            part = table.parts[name]
            for artist in part.artists:
                kind = kind_of(artist) or part.kind
                base = report.base.setdefault(name, {})
                current = get_props(artist, kind)
                # An override stays set after a save, and a second save read it as the script's
                # value (base 9 pt for a 7 pt label). The script's value is kept with the value
                # set, and is base again unless the script has set the property since.
                earlier = artist.__dict__.setdefault("_idofig_base", {})
                for key, value in good.items():
                    if key in _MOVES and name not in movers:
                        continue
                    if key == "rotation" and not final and _axis3d_of(artist) is not None:
                        # The angle a 3D axis turns its label to is known once drawn (read before,
                        # base was 0 for a label drawn at 87.4°); set then, it still reaches the layout.
                        continue
                    if key not in base and key in current:
                        was = earlier.get(key)  # (the script's value, the value set) at an earlier save
                        base[key] = was[0] if was and was[1] == current[key] else current[key]
                    if why := late_problem(artist, kind, key, value, good):
                        entry = {"part": pattern, "prop": key, "reason": why}
                        if entry not in report.invalid:
                            report.invalid.append(entry)
                        continue
                    _set(artist, kind, key, value)
                    if part.role in _DRAWN_ANEW:  # set again if the colorbar draws new solids
                        artist.__dict__.setdefault("_idofig_set", {})[key] = value
                after = get_props(artist, kind) if good else {}
                for key in good:
                    if key in base and key in after:
                        earlier[key] = (base[key], after[key])
        _sync_legend(table, names, good)
        if pattern not in report.applied:
            report.applied.append(pattern)
        if pattern in report.detached:
            report.detached.remove(pattern)
    _follow_colorbars(table)


def offsets(table: PartTable) -> list[tuple[Any, float, float]]:
    """``(artist, dx_mm, dy_mm)`` for every part a style moves (``apply`` recorded them)."""
    out = []
    for part in table.parts.values():
        if part.group or svg_offset(part):  # SVG-only moves do not mutate matplotlib
            continue
        for artist in part.artists:
            dx, dy = _offsets(artist).values()
            if dx or dy or any(hasattr(artist, f"_idofig_{k}") for k in P.AXES_SIZE):
                out.append((artist, dx, dy))
    return out


def forget_offsets(table: PartTable) -> None:
    """Drop the offsets ``apply`` recorded, once the save that moved them is written: an entry
    removed from style.json (or set to 0) before the next save leaves its part where the
    script draws it, and a legend packed as the script packed it."""
    for part in table.parts.values():
        for artist in part.artists:
            if "_idofig_columns" in vars(artist):
                # A re-packed legend goes back to the script's columns (0.20.0): kept, an `order`
                # removed from style.json before the next save of the same figure (a notebook)
                # still ordered the entries, and a later `ncols` re-packed them in that order.
                artist._legend_handle_box._children = artist._idofig_columns
                artist._ncols = artist._idofig_script_ncols
            for key in (*_MOVES, *P.AXES_SIZE, *P.LEGEND_SHAPE, P.VERTICES, "script_xy", "vertex_keys",
                        "vertex_count", "limits", "columns", "entries", "script_ncols"):
                vars(artist).pop(f"_idofig_{key}", None)


def apply_offsets(fig, moves: list[tuple[Any, float, float]], undo: Undo,
                  name_of: Callable[[Any], str] = lambda ax: "an axes") -> tuple[list[tuple[Any, tuple, tuple]], list[str]]:
    """Move each part by its offset (mm, y down) on a figure a save has just laid out, its
    layout frozen first: applied before the layout, a constrained layout absorbed the move (a
    3 pt xlabel nudge shrank the axes instead). A move is a translation evaluated at draw
    time, in the drawing's own dpi. Returns ``(axes, (w, h) asked, (w, h) drawn)`` in mm for each
    re-boxed axes whose fixed aspect drew it at another size than asked, and the warnings for what
    does not follow a move or re-box (0.22.0), each naming its axes by ``name_of``."""
    _freeze(fig, undo)
    moved_axes: set[int] = set()
    hosts = host_axes(fig)
    order = {id(a): i for i, a in enumerate(all_axes(fig))}
    notes: list[str] = []
    by_axes = {id(a): (a, dx, dy) for a, dx, dy in moves if isinstance(a, Axes)}
    size = {k: (getattr(a, "_idofig_w_mm", None), getattr(a, "_idofig_h_mm", None)) for k, (a, _, _) in by_axes.items()}
    # Twins share one frame (0.22.0): a move or re-box of any of them is the group's, merged key by
    # key, the first twin in drawing order winning where two disagree, which is said. 0.21 moved the
    # group with the first twin it came to, and a w_mm on the other was dropped without a word.
    rep_of: dict[int, Any] = {}
    for k in list(by_axes):
        if k not in by_axes:
            continue
        twins = sorted(by_axes[k][0]._twinned_axes.get_siblings(by_axes[k][0]), key=lambda t: order.get(id(t), 0))
        if len(twins) < 2:
            continue
        rep = twins[0]
        rep_of.update((id(t), rep) for t in twins)
        merged = []
        for i, key in enumerate(("dx_mm", "dy_mm", "w_mm", "h_mm")):
            # Every twin that sets the key, an explicit 0 included (0.23.0): 0 says "this frame stays", so
            # `dx_mm: 0` on one twin and 5 on the other disagree. 0.22 dropped zeros, applied 5 unsaid.
            vals = [(t, float(getattr(t, f"_idofig_{key}"))) for t in twins if hasattr(t, f"_idofig_{key}")]
            if len({v for _, v in vals}) > 1:
                notes.append(f"{' and '.join(name_of(t) for t in twins)} are twins and share one frame, but set {key} "
                             f"to {' and '.join(f'{v:g}' for _, v in vals)}: {vals[0][1]:g} ({name_of(vals[0][0])}'s) "
                             "applies to all of them")
            merged.append(vals[0][1] if vals else (0.0 if i < 2 else None))
        for t in twins:
            by_axes.pop(id(t), None)
            size.pop(id(t), None)
        by_axes[id(rep)] = (rep, merged[0], merged[1])
        size[id(rep)] = (merged[2], merged[3])
    reboxed = {k for k, wh in size.items() if any(wh)}

    def frame(ax):  # the axes whose box a twin draws in
        return rep_of.get(id(ax), ax)
    # A colorbar made for one re-boxed axes follows it (0.20.0): it is a separate axes the frozen
    # layout left where it was, and a grown axes ran under it.
    followers = {}
    for cax in all_axes(fig):
        info = getattr(cax, "_colorbar_info", None) or {}
        parents = info.get("parents") or []
        if id(cax) in hosts:
            continue
        if len(parents) == 1 and id(frame(parents[0])) in reboxed:
            followers[id(cax)] = (frame(parents[0]), info.get("location", "right"))
            by_axes.setdefault(id(cax), (cax, 0.0, 0.0))
        elif len(parents) > 1 and (grown := [p for p in parents if id(frame(p)) in reboxed]):
            # Not followed (it would have to follow several frames at once), and said (0.22.0): 0.21
            # documented it and let a grown axes run under the colorbar without a word.
            notes.append(f"{name_of(cax)} is shared by {', '.join(name_of(p) for p in parents)}, so it does not follow "
                         f"{' or '.join(name_of(p) for p in grown)}'s w_mm/h_mm and may overlap it: move it with its own "
                         "dx_mm/dy_mm, or size it with w_mm/h_mm")
    # Where the save drew each axes involved, read before any locator is set aside: without one,
    # `get_position` goes back to the box the axes was made with (an inset moved 3 mm landed 7 mm
    # away at another size, 0.14.0).
    involved = set(by_axes)
    for k in list(involved):
        ax = by_axes[k][0]
        while (h := hosts.get(id(ax))) is not None:
            involved.add(id(h))
            ax = h
    lookup = {id(ax): ax for ax in all_axes(fig)}
    involved |= {id(p) for p, _ in followers.values()}
    involved |= {id(frame(lookup[k])) for k in list(involved) if k in lookup}
    drawn = {k: lookup[k].get_position() for k in involved if k in lookup}
    w_in, h_in = fig.get_size_inches()
    final: dict[int, Bbox] = {}
    fitted: list[tuple[Any, tuple, tuple]] = []

    # A host between a moved inset and a changed axes that keeps its own locator, not one in its host's
    # frame (an inset of fixed size in inches, mpl_toolkits' inset_axes, one placed in figure
    # coordinates), is drawn where that locator puts it, not where its host's change would take it: the
    # inset placed in it would land off it. Said (0.22.0), as the locator cannot be asked before the draw.
    def subtree(h) -> set[int]:
        out = set()
        for k in lookup:
            a = lookup[k]
            while (a := hosts.get(id(a))) is not None:
                if a is h:
                    out.add(k)
                    break
        return out
    for k, (ax, _, _) in list(by_axes.items()):
        h = hosts.get(id(ax))
        while h is not None:
            loc = h.get_axes_locator()
            up = hosts.get(id(h))
            own = loc is not None and not (type(loc).__name__ == "_TransformedBoundsLocator" and up is not None
                                           and getattr(loc, "_transform", None) in (up.transAxes, up.transData))
            if id(frame(h)) not in by_axes and own and set(by_axes) - subtree(h) - {id(h)}:
                notes.append(f"{name_of(ax)} is placed in {name_of(h)}'s frame where it would be drawn after the axes "
                             f"around it moved or were re-boxed, but {name_of(h)} keeps its own locator (an inset of "
                             f"fixed size, or placed in figure coordinates) and may be drawn elsewhere: give "
                             f"{name_of(h)} its own w_mm/h_mm or dx_mm/dy_mm so both are placed together")
                break
            h = up

    def box_of(ax) -> Bbox:
        if frame(ax) is not ax:
            return box_of(frame(ax))
        if id(ax) in final:
            return final[id(ax)]
        box = drawn[id(ax)]
        host = hosts.get(id(ax))
        if host is not None:
            # A moved inset is taken off its locator, which is what made it follow its host: it
            # keeps its place and proportion in the host's frame as drawn after the host's own
            # move and re-box (as its locator places an inset that is not moved).
            box = _map_box(box, drawn[id(frame(host))], box_of(host))
        elif id(ax) in followers:
            parent, loc = followers[id(ax)]
            box = _follow(box, drawn[id(parent)], box_of(parent), loc)
        _, dx, dy = by_axes.get(id(ax), (ax, 0.0, 0.0))
        box = box.translated(dx / MM_PER_IN / w_in, -dy / MM_PER_IN / h_in)
        w_mm, h_mm = size.get(id(ax), (None, None))
        if w_mm or h_mm:
            # The size it prints at without its own w_mm/h_mm, its twins' too: the manifest's script frame_mm.
            laid = (box.width * w_in * MM_PER_IN, box.height * h_in * MM_PER_IN)
            for t in ax._twinned_axes.get_siblings(ax):
                undo.callback(vars(t).pop, "_idofig_laid_mm", None)
                t._idofig_laid_mm = laid
            box = _rebox(ax, box, w_mm, h_mm, w_in, h_in)
            got = (box.width * w_in * MM_PER_IN, box.height * h_in * MM_PER_IN)
            asked = (w_mm or got[0], h_mm or got[1])
            if any(abs(g - a) > 0.005 for g, a in zip(got, asked)):
                fitted.append((ax, asked, got))
        final[id(ax)] = box
        return box

    moves = [m for m in moves if not isinstance(m[0], Axes)] + list(by_axes.values())
    # Axes first: a moved legend's anchor is read where its axes already is.
    for artist, dx, dy in sorted(moves, key=lambda m: not isinstance(m[0], Axes)):
        dx_in, dy_in = dx / MM_PER_IN, -dy / MM_PER_IN
        shift = ScaledTranslation(dx_in, dy_in, fig.dpi_scale_trans)
        if isinstance(artist, Axes):
            _move_axes(artist, box_of(artist), undo, moved_axes)
        elif isinstance(artist, Legend):
            # Its anchor box moves, keeping its `loc`, padding and size: pinned by a corner to a
            # zero-size box, a mode="expand" legend collapsed to 0 mm, and one measured by the
            # manifest's renderer came out 0.34 mm lower. The anchor goes back as the attribute
            # it was: `set_bbox_to_anchor` reads a box in its parent's transform, and a script's
            # own anchor put back through it drew the legend metres off the panel.
            anchor = artist.get_bbox_to_anchor().transformed(fig.dpi_scale_trans.inverted())
            undo.keep(artist, "_bbox_to_anchor")
            artist.set_bbox_to_anchor(anchor.translated(dx_in, dy_in), transform=fig.dpi_scale_trans)
        elif isinstance(artist, Annotation):
            # It resets its transform at every draw: its text coordinates move instead, and its
            # arrow still ends at `xy`.
            undo.set(artist, "anncoords", partial(_shifted_coords, artist, artist.anncoords, shift))
        elif _axis3d_of(artist) is not None:
            undo.keep(artist, "_transform")
            undo.method(artist, "draw", partial(_draw_3d_label, artist, shift, artist.draw, {}))
        else:
            undo.keep(artist, "_transform", "_transformSet")
            artist.set_transform(artist.get_transform() + shift)
    return fitted, notes


def _map_box(box: Bbox, old: Bbox, new: Bbox) -> Bbox:
    """``box``, at the same fractions of ``new`` as it was of ``old``."""
    fx = lambda x: new.x0 + (x - old.x0) / old.width * new.width  # noqa: E731
    fy = lambda y: new.y0 + (y - old.y0) / old.height * new.height  # noqa: E731
    return Bbox.from_extents(fx(box.x0), fy(box.y0), fx(box.x1), fy(box.y1))


def _follow(cb: Bbox, old: Bbox, new: Bbox, loc: str) -> Bbox:
    """A colorbar beside an axes re-boxed from ``old`` to ``new``: the same gap to the frame and
    its length and place along the side in proportion to the side (matplotlib sets its thickness by its aspect)."""
    along = _map_box(cb, old, new)
    if loc == "right":
        x0 = new.x1 + cb.x0 - old.x1
        return Bbox.from_extents(x0, along.y0, x0 + cb.width, along.y1)
    if loc == "left":
        x1 = new.x0 - (old.x0 - cb.x1)
        return Bbox.from_extents(x1 - cb.width, along.y0, x1, along.y1)
    if loc == "top":
        y0 = new.y1 + cb.y0 - old.y1
        return Bbox.from_extents(along.x0, y0, along.x1, y0 + cb.height)
    y1 = new.y0 - (old.y0 - cb.y1)
    return Bbox.from_extents(along.x0, y1 - cb.height, along.x1, y1)


def aspect_locked(ax) -> bool:
    """Whether a re-box keeps the axes' aspect: matplotlib shrinks the box to one at every draw (an
    image, an equal aspect, a box aspect, polar, 3D), or the axes is a picture `idofig.image` placed
    (0.21.0) — drawn with ``aspect="auto"`` to fill its box exactly, so given a box of another
    shape it stretched the picture (a brain render drawn wide and flat)."""
    return (getattr(ax, "name", None) == "3d" or ax.get_box_aspect() is not None
            or getattr(ax, "_idofig_picture", False)
            or (ax.get_aspect() != "auto" and ax.get_adjustable() == "box"))


def _rebox(ax, box: Bbox, w_mm, h_mm, w_in: float, h_in: float) -> Bbox:
    """The re-box (0.18.0), its top-left corner kept where the layout and dx_mm/dy_mm put it, so a
    canvas resizes by the bottom-right handle without moving anything. Nothing is scaled: its ticks,
    labels, title and legend are placed from the box at the draw, at their printed size. An axes of
    fixed aspect (0.20.0) is the largest box of that aspect inside ``w × h`` (one of them alone: the
    other follows the aspect), still from its top-left corner: given the box asked, matplotlib shrank
    it at the draw and centred it (w 60 × h 20 on an image drew 20 × 20, 20 mm to the right)."""
    w = w_mm / MM_PER_IN / w_in if w_mm else box.width
    h = h_mm / MM_PER_IN / h_in if h_mm else box.height
    if aspect_locked(ax) and box.width > 0 and box.height > 0:
        r = box.height * h_in / (box.width * w_in)  # height over width on paper, as drawn
        wp, hp = (w_mm / MM_PER_IN if w_mm else None), (h_mm / MM_PER_IN if h_mm else None)
        if wp is None or (hp is not None and hp < wp * r):
            wp = hp / r
        hp = wp * r
        w, h = wp / w_in, hp / h_in
    return Bbox.from_extents(box.x0, box.y1 - h, box.x0 + w, box.y1)


def _move_axes(ax, box: Bbox, undo: Undo, moved: set[int]) -> None:
    """Put an axes' box where ``box`` says, and so everything drawn in it (its labels, ticks, title,
    legend, images, texts, annotations: all are placed from the box), as the save laid it out. Its
    twins share the box and move with it, once. `_set_position`, not `set_position`: that one takes
    the axes out of any later layout, and a notebook's next save left it where this save moved it.
    A locator (an inset, a colorbar made from `ax=`) places the box anew at every draw, so it is
    set aside for the save."""
    twins = ax._twinned_axes.get_siblings(ax)
    if any(id(t) in moved for t in twins):
        return
    moved.update(id(t) for t in twins)
    for t in twins:
        undo.callback(t.set_axes_locator, t.get_axes_locator())
        undo.callback(t._set_position, t.get_position(original=True), "original")
        undo.callback(t._set_position, t.get_position(), "active")
        t.set_axes_locator(None)
    ax._set_position(box, "both")  # its twins too


def _flat_line(artist) -> bool:
    """A 2D ``Line2D``: what ``vertices`` bends (a 3D line's points are projected at each draw)."""
    from matplotlib.lines import Line2D

    return isinstance(artist, Line2D) and getattr(getattr(artist, "axes", None), "name", None) != "3d"


def bent_lines(table: PartTable) -> bool:
    """Whether a style bends a line (``apply`` recorded its ``vertices``)."""
    return any(getattr(p.artists[0], "_idofig_vertices", None) for p in table.parts.values()
               if not p.group and p.kind == "line")


def apply_vertices(table: PartTable, report: StyleReport, undo: Undo) -> None:
    """Bend each line a style gives ``vertices`` (0.15.0), on a figure whose layout is frozen: its
    points as the script drew them, moved and with points inserted, set on the line for this save
    (``undo`` puts the script's back). An offset is in the line's parent space as drawn, after its
    own ``scale``/``rotate`` (undone here: a vertex of a turned, scaled line lands exactly
    ``(dx, dy)`` mm from where it was) and its ``dx_mm``/``dy_mm`` (a translation, the same
    everywhere). The line still turns about the centre of the script's points (``artist_transforms``
    reads them back): about its bent box, moving one end moved the whole line. A key that addresses
    no point of this line is detached, ``"<part> vertices[<key>]"``: reported, kept, applied to
    nothing."""
    for name, part in table.parts.items():
        if part.group or part.kind != "line":
            continue
        artist = part.artists[0]
        bend = getattr(artist, "_idofig_vertices", None)
        if not bend:
            continue
        if not _flat_line(artist):
            entry = {"part": name, "prop": P.VERTICES, "reason": "only a 2D line's vertices move"}
            if entry not in report.invalid:
                report.invalid.append(entry)
            continue
        xy = np.asarray(artist.get_xydata(), dtype=float)
        plan, detached = P.vertex_plan(len(xy), bend)
        for key in detached:
            if f"{name} vertices[{key}]" not in report.detached:
                report.detached.append(f"{name} vertices[{key}]")
        artist._idofig_vertex_keys = [key for key, *_ in plan]
        artist._idofig_vertex_count = len(xy)
        if all(not (frac or dx or dy) for _, _, frac, dx, dy in plan):
            continue
        trans = artist.get_transform()
        disp = trans.transform(xy)
        s, r = (float(v) for v in _transform(artist).values())
        cos, sin = math.cos(math.radians(r)), math.sin(math.radians(r))
        px_per_mm = artist.figure.dpi / MM_PER_IN
        out = []
        for _, i, frac, dx, dy in plan:
            x, y = disp[i] + frac * (disp[i + 1] - disp[i]) if frac else disp[i]
            # (s·R)⁻¹ of the offset, R clockwise in y down as the SVG turns; display's y is up
            qx, qy = (cos * dx + sin * dy) / s, (-sin * dx + cos * dy) / s
            out.append((x + qx * px_per_mm, y - qy * px_per_mm))
        out = np.array(out)
        new = trans.inverted().transform(out)
        if not np.isfinite(new[np.isfinite(out).all(axis=1)]).all():  # a gap (NaN) stays a gap
            raise ValueError(f"{name}: vertices move a point outside finite data coordinates")
        undo.callback(artist.set_data, *artist.get_data(orig=True))
        artist._idofig_script_xy = xy
        artist.set_data(new[:, 0], new[:, 1])


def _script_box(artist, box_of: Callable[[Any], list[float] | None]) -> list[float] | None:
    """``box_of(artist)``, a bent line's measured with the script's points, which it turns about."""
    xy = getattr(artist, "_idofig_script_xy", None)
    if xy is None:
        return box_of(artist)
    bent = artist.get_data(orig=True)
    artist.set_data(xy[:, 0], xy[:, 1])
    try:
        return box_of(artist)
    finally:
        artist.set_data(*bent)


MAX_VERTICES = 64  # a line with more points is data, not a path drawn by hand: no handles


def drawn_vertices(artist, height_pt: float) -> tuple[int, list[tuple[str, float, float]]] | None:
    """A line's script point count and its vertices as drawn, ``(key, x, y)`` in the panel's
    points (y down, before any SVG matrix), each with the ``vertices`` key that addresses it; None
    for a line that is not a 2D ``Line2D`` or has more than ``MAX_VERTICES`` points. A point that
    is not finite is left out — so the count is given too: a gap's keys skip (0, 1, 3, -1), and an
    editor that counted the keys took "-1" for point 3 and failed."""
    if not _flat_line(artist):
        return None
    xy = np.asarray(artist.get_xydata(), dtype=float)
    if not 0 < len(xy) <= MAX_VERTICES:
        return None
    keys = getattr(artist, "_idofig_vertex_keys", None) or [k for k, *_ in P.vertex_plan(len(xy), {})[0]]
    count = getattr(artist, "_idofig_vertex_count", len(xy))
    pt_per_px = 72 / artist.figure.dpi
    disp = artist.get_transform().transform(xy)
    return count, [(key, float(x) * pt_per_px, height_pt - float(y) * pt_per_px)
                   for key, (x, y) in zip(keys, disp) if math.isfinite(x) and math.isfinite(y)]


def axes_transforms(fig) -> dict[int, tuple[Any, tuple[float, ...], float]]:
    """``{id(ax): (ax, matrix, scale)}`` for every axes a style scales or rotates, its twins
    included (they share its box, and take the first sibling's values that are not identity).
    ``matrix`` is SVG's ``(a, b, c, d, e, f)`` in the panel's points, y down: translate to the
    box's centre ∘ rotate (clockwise, as SVG turns in y down) ∘ scale ∘ translate back, the box
    as the save drew it (after its layout, its locator and its ``dx_mm``/``dy_mm``). Read after
    the save's draw; the transform is on the axes' group (``svgpost.transform_groups``)."""
    w_pt, h_pt = fig.get_figwidth() * 72, fig.get_figheight() * 72
    out: dict[int, tuple[Any, tuple[float, ...], float]] = {}
    for ax in all_axes(fig):
        if id(ax) in out:
            continue
        twins = ax._twinned_axes.get_siblings(ax)
        values = next((v for t in twins if (v := _transform(t)) != {"scale": 1.0, "rotate": 0.0}), None)
        if values is None:
            continue
        s = float(values["scale"])
        box = ax.get_position()
        matrix = _about((box.x0 + box.x1) / 2 * w_pt, h_pt - (box.y0 + box.y1) / 2 * h_pt, s, float(values["rotate"]))
        for t in twins:
            out[id(t)] = (t, matrix, s)
    return out


def artist_transforms(table: PartTable, box_of: Callable[[Any], list[float] | None]
                      ) -> dict[int, tuple[Any, tuple[float, ...], float]]:
    """Local post-layout transforms, in panel points, about each artist's own box."""
    out = {}
    for part in table.parts.values():
        if part.kind == "axes" or part.group:
            continue
        for artist in part.artists:
            scale, rotate = _transform(artist).values()
            dx, dy = _offsets(artist).values() if svg_offset(part) else (0, 0)
            if (scale, rotate, dx, dy) == (1, 0, 0, 0):
                continue
            box = _script_box(artist, box_of)
            if box:
                m = _about((box[0] + box[2]) / 2, (box[1] + box[3]) / 2, scale, rotate)
                m = (*m[:4], m[4] + dx * 72 / MM_PER_IN, m[5] + dy * 72 / MM_PER_IN)
                if not all(math.isfinite(v) for v in m):
                    raise ValueError("artist transform exceeds finite SVG coordinates")
                out[id(artist)] = (artist, m, scale)
    return out


def _about(cx: float, cy: float, s: float, deg: float) -> tuple[float, ...]:
    """SVG's ``(a, b, c, d, e, f)`` for translate(c) ∘ rotate(deg, clockwise in y down) ∘ scale(s)
    ∘ translate(−c)."""
    r = math.radians(deg)
    a, b, c, d = s * math.cos(r), s * math.sin(r), -s * math.sin(r), s * math.cos(r)
    matrix = (a, b, c, d, cx - a * cx - c * cy, cy - b * cx - d * cy)
    if not all(math.isfinite(v) for v in matrix) or not 0 < a * d - b * c < math.inf:
        raise ValueError("artist transform exceeds finite invertible SVG coordinates")
    return matrix


def then(outer: tuple[float, ...], inner: tuple[float, ...]) -> tuple[float, ...]:
    """The SVG matrix of ``inner`` then ``outer`` (a group's inside a transformed group's)."""
    a1, b1, c1, d1, e1, f1 = outer
    a2, b2, c2, d2, e2, f2 = inner
    return (a1 * a2 + c1 * b2, b1 * a2 + d1 * b2, a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1)


def map_box(box: list[float], m: tuple[float, ...]) -> list[float]:
    """The axis-aligned box around ``box`` ([x0, y0, x1, y1]) mapped by SVG matrix ``m``."""
    a, b, c, d, e, f = m
    xs = [a * x + c * y + e for x in (box[0], box[2]) for y in (box[1], box[3])]
    ys = [b * x + d * y + f for x in (box[0], box[2]) for y in (box[1], box[3])]
    return [round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3)]


def _freeze(fig, undo: Undo) -> None:
    """Keep what matplotlib places anew at every draw where the save just placed it, so only a
    moved part moves: the layout (its engine is turned off); titles (matplotlib lifts one that
    dips below its axes and lines them up: a title moved 6 mm down came out 1.6 mm down); and
    every `loc="best"` legend of an axes, one shown with `ax.add_artist` too, as the fixed
    `loc` best chose (it avoids the axes' texts: it jumped 57 mm when a text moved)."""
    engine = fig.get_layout_engine()
    fig.set_layout_engine("none")  # a placeholder that keeps the engine's colorbar layout, so it goes back
    undo.callback(fig.set_layout_engine, engine if engine is not None else "none")
    for ax in all_axes(fig):
        undo.set(ax, "_autotitlepos", False)  # the positions the save computed, in axes fractions
        for legend in ax.get_children():
            if not isinstance(legend, Legend) or legend._loc != 0 or not legend.get_visible():  # 0: "best"
                continue
            # The frame the save drew, at the SVG's 72 dpi whatever the figure's (read at a
            # producer's 300 dpi, a (2, 1) mm move landed (-4.35, 42.2) mm away).
            frame = legend.legendPatch
            x0, y0, w, h = (v / 72 for v in (frame.get_x(), frame.get_y(), frame.get_width(), frame.get_height()))
            box = legend.get_bbox_to_anchor().transformed(fig.dpi_scale_trans.inverted())
            pad = legend.borderaxespad * legend._fontsize / 72  # as matplotlib pads an anchored legend
            across = {"left": box.x0 + pad, "center": box.x0 + (box.width - w) / 2, "right": box.x1 - pad - w}
            up = {"lower": box.y0 + pad, "center": box.y0 + (box.height - h) / 2, "upper": box.y1 - pad - h}
            side = min(across, key=lambda k: abs(across[k] - x0))
            height = min(up, key=lambda k: abs(up[k] - y0))
            undo.keep(legend, "_loc_used_default", "_loc")  # setting `_loc` back clears the first
            _set(legend, "legend", "loc", "center" if side == height == "center" else f"{height} {side}")


def _shifted_coords(artist, coords, shift, renderer):
    """An annotation's text coordinates, moved (``Annotation.anncoords`` takes a callable)."""
    return artist._get_xy_transform(renderer, coords) + shift


def _axis3d_of(artist):
    """The 3D axis ``artist`` is the label of, or None."""
    ax = getattr(artist, "axes", None)
    if getattr(ax, "name", None) != "3d":
        return None
    return next((axis for axis, _ in axis_letters(ax) if artist is axis.label), None)


def _draw_3d_label(artist, shift, plain, state: dict, renderer) -> None:
    """A moved 3D axis label's draw: its axis points the label's transform back at the data
    before every draw (`Axis3D._update_all_positions`), dropping the move, so it is added
    here — once for a label drawn on both sides after one reset."""
    if artist._transform is not state.get("moved"):
        state["moved"] = artist._transform + shift
        artist._transform = state["moved"]
    plain(renderer)


def tick_params_from_style(fig, table: PartTable, style: dict) -> None:
    """Tick-label wildcards (``main.xtick.*``) are applied through ``tick_params`` before the
    first draw, so layout accounts for them even though tick labels do not exist yet."""
    for pattern, props in style.get("parts", {}).items():
        for ax in all_axes(fig):
            p = table.axes_names.get(id(ax))
            if p is None:
                continue
            for _, letter in axis_letters(ax):
                if pattern != f"{p}.{letter}tick.*":
                    continue
                kw = {}
                if "fontsize" in props and not P.validate("text", {"fontsize": props["fontsize"]}):
                    kw["labelsize"] = props["fontsize"]
                if "color" in props and not P.validate("text", {"color": props["color"]}):
                    kw["labelcolor"] = props["color"]
                if "rotation" in props and not P.validate("text", {"rotation": props["rotation"]}):
                    kw["labelrotation"] = props["rotation"]
                if props.get("visible") is False:
                    kw.update({"labelbottom": False, "labeltop": False} if letter == "x" else
                              {"labelleft": False, "labelright": False})
                if kw:
                    ax.tick_params(axis=letter, which="major", **kw)


def apply_layout(fig, layout: dict, undo: Undo) -> list[str]:
    """style.json's ``layout`` (mm) on the constrained layout engine, before the save lays the
    panel out, so matplotlib re-flows the axes; ``undo`` puts the engine and gridspecs back.

    A mm means a mm on paper. ``pad_mm`` is the engine's ``w_pad``/``h_pad`` (inches): the
    clear space around every axes' ink, the panel's edges included. ``wspace_mm``/``hspace_mm``
    is the clear gap between neighbouring axes' ink (tick labels and axis labels included). The
    engine gives each side of an axes ``wspace / 2 / ncols`` of the figure as that margin
    (``_constrained_layout.get_margin_from_padding``), so the gap is ``wspace * W / ncols``:
    it is set on each gridspec as ``wspace_mm * ncols / W_mm`` — one engine-wide fraction
    would be wrong for every grid of another shape. Where a gap is less than twice the pad,
    matplotlib uses the pads (its rule, kept)."""
    from matplotlib.layout_engine import ConstrainedLayoutEngine

    if not layout:
        return []
    engine = fig.get_layout_engine()
    if not isinstance(engine, ConstrainedLayoutEngine):
        # Axes placed by hand (`layout=None`, axes_mm) or a tight layout: nothing re-flows, and
        # faking it by moving axes would rewrite what the script placed.
        return ["style.json layout had no effect: this panel has no constrained layout engine "
                "(its axes are placed by the script); set layout=\"constrained\" in idofig.panels() "
                "or space the axes in the script"]
    params = dict(engine._params)
    undo.callback(engine._params.update, params)
    warnings = _apply_ratios(fig, layout, undo)
    if "pad_mm" in layout:
        pad_in = layout["pad_mm"] / MM_PER_IN
        engine.set(w_pad=pad_in, h_pad=pad_in)
    w_mm, h_mm = fig.get_figwidth() * MM_PER_IN, fig.get_figheight() * MM_PER_IN
    grids = {id(g): g for ax in fig.axes if (ss := ax.get_subplotspec()) is not None
             for g in [ss.get_gridspec()]}
    for gs in grids.values():
        nrows, ncols = gs.get_geometry()
        # ponytail: fractions of the whole panel; a gridspec inside a subfigure is spaced as if it spanned it.
        for key, attr, n, span in (("wspace_mm", "wspace", ncols, w_mm), ("hspace_mm", "hspace", nrows, h_mm)):
            if key not in layout:
                continue
            name = attr if hasattr(gs, attr) else f"_{attr}"  # GridSpecFromSubplotSpec keeps `_wspace`
            undo.set(gs, name, layout[key] * n / span)
    return warnings


# Why a panel's `layout.width_ratios`/`height_ratios` do not apply, one code each (0.24.0; SPEC.md, *Shape
# inside a panel*): the manifest's `grid` and the warning a written key gets say the same.
GRID_CODES = ("no-layout-engine", "no-grid", "nested", "several-grids")


def one_grid(fig):
    """``(gridspec, None, None)`` when the panel is laid out by one grid — the constrained layout, and every
    axes in a grid in that one — else ``(None, code, why)`` (``GRID_CODES``). What ``_apply_ratios`` applies
    and the manifest's ``grid`` reports are decided here, so the two never disagree."""
    from matplotlib.gridspec import GridSpecFromSubplotSpec
    from matplotlib.layout_engine import ConstrainedLayoutEngine

    if not isinstance(fig.get_layout_engine(), ConstrainedLayoutEngine):
        return None, "no-layout-engine", ("this panel has no constrained layout engine (its axes are placed by the "
                                          "script)")
    grids = {id(g): g for ax in fig.axes if (ss := ax.get_subplotspec()) is not None for g in [ss.get_gridspec()]}
    if len(grids) == 1:
        return next(iter(grids.values())), None, None
    if not grids:
        return None, "no-grid", "no axes of this panel is in a grid (its axes are placed by the script)"
    nested = any(isinstance(g, GridSpecFromSubplotSpec) or getattr(g, "figure", fig) is not fig for g in grids.values())
    return None, "nested" if nested else "several-grids", (
        f"its axes are in {len(grids)} grids (side by side, nested, or a colorbar made with its own gridspec), not "
        "one: lay the panel out as one grid, or space it with wspace_mm/hspace_mm")


def grid_fact(fig, table: PartTable) -> dict:
    """The manifest's ``grid`` (0.24.0): whether the panel's ratios keys apply, and when they do the grid
    itself — ``nrows``, ``ncols``, the ratios in effect, each named axes' cell (``rows``/``cols`` as
    ``[start, stop)``) — and why each other named axes is not a cell (``colorbar``, ``inset``, ``twin``:
    the frame of the twin drawn first, ``placed``: placed by the script outside the grid). Read, never
    inferred from boxes: a colorbar or an inset counted as a column wrote the wrong number of ratios."""
    gs, code, why = one_grid(fig)
    if gs is None:
        return {"applies": False, "code": code, "reason": why}
    nrows, ncols = gs.get_geometry()
    order = {id(a): i for i, a in enumerate(all_axes(fig))}
    hosts = host_axes(fig)
    cells, outside = {}, {}
    for ax in all_axes(fig):
        name = table.axes_names.get(id(ax))
        if name is None:
            continue
        ss = ax.get_subplotspec()
        first = min(ax._twinned_axes.get_siblings(ax), key=lambda t: order.get(id(t), 0))
        if id(ax) in hosts:
            outside[name] = "inset"
        elif getattr(ax, "_colorbar", None) is not None or getattr(ax, "_colorbar_info", None):
            outside[name] = "colorbar"
        elif first is not ax:
            outside[name] = "twin"
        elif ss is None or ss.get_gridspec() is not gs:
            outside[name] = "placed"
        else:
            cells[name] = {"rows": [ss.rowspan.start, ss.rowspan.stop], "cols": [ss.colspan.start, ss.colspan.stop]}
    return {"applies": True, "nrows": nrows, "ncols": ncols,
            "width_ratios": [round(float(v), 6) for v in gs.get_width_ratios()],
            "height_ratios": [round(float(v), 6) for v in gs.get_height_ratios()],
            "cells": cells, **({"outside": outside} if outside else {})}


def script_limits(fig) -> dict:
    """Each axes' ``(xlim, ylim)`` as its script left them, before any style override (0.24.0), read before
    the first override is set: a limit stays set on the live figure after a save (a notebook, a warm
    worker), so what an earlier save left is the script's still unless the script has set the axis since
    — kept with what that save left it at (``keep_script_limits``), as ``base`` keeps a property's."""
    out = {}
    for ax in all_axes(fig):
        now = (tuple(float(v) for v in ax.get_xlim()), tuple(float(v) for v in ax.get_ylim()))
        was = vars(ax).get("_idofig_script_lims")
        out[id(ax)] = was[0] if was and was[1] == now else now
    return out


def keep_script_limits(fig, script: dict) -> None:
    for ax in all_axes(fig):
        if id(ax) in script:
            ax._idofig_script_lims = (script[id(ax)], (tuple(float(v) for v in ax.get_xlim()),
                                                       tuple(float(v) for v in ax.get_ylim())))


def _apply_ratios(fig, layout: dict, undo: Undo) -> list[str]:
    """A grid's ``width_ratios``/``height_ratios`` (0.18.0), set on the gridspec before the layout,
    so the constrained layout re-flows the panel as if the script had passed them: a canvas drags
    the divider between two subplots. Only where every axes in a grid is in one and the same grid
    (a colorbar or an inset placed beside one is not in it, ``one_grid``); anything else is said, and
    nothing moves."""
    warnings = []
    for key, i, what in (("width_ratios", 1, "columns"), ("height_ratios", 0, "rows")):
        if key not in layout:
            continue
        gs, _, why = one_grid(fig)
        if gs is not None and len(layout[key]) != gs.get_geometry()[i]:
            why = f"its grid has {gs.get_geometry()[i]} {what}; {key} lists {len(layout[key])}"
        elif gs is not None:
            undo.callback(getattr(gs, f"set_{key}"), getattr(gs, f"get_{key}")())
            getattr(gs, f"set_{key}")(layout[key])
            continue
        warnings.append(f"style.json layout {key} had no effect: {why}")
    return warnings

