"""The style properties a canvas or an agent may set on a named part, by part kind.

This module is pure (no matplotlib) so the server can validate an edit before it is
written. ``style.apply`` in the drawing process maps each property to a matplotlib setter.

A part's *kind* is recorded in its panel manifest:

``text`` ``line`` ``patch`` ``collection`` ``image`` ``axes`` ``axis`` ``spine`` ``legend``
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable

from ._colornames import NAMES as COLOR_NAMES

_HEX = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")
_CYCLE = re.compile(r"C[0-9]")
_GRAY = re.compile(r"0(?:\.\d+)?|1(?:\.0+)?")

LINESTYLES = {"-", "--", ":", "-.", "solid", "dashed", "dotted", "dashdot", "none", "None", ""}
MARKERS = {"", " ", "*", "+", ",", ".", "1", "2", "3", "4", "8", "<", ">", "D", "H", "None", "P", "X",
           "^", "_", "d", "h", "none", "o", "p", "s", "v", "x", "|"}
WEIGHTS = {"ultralight", "light", "normal", "regular", "book", "medium", "roman", "semibold",
           "demibold", "demi", "bold", "heavy", "extra bold", "black"}
FONTSTYLES = {"normal", "italic", "oblique"}
LEGEND_LOCS = {"best", "upper right", "upper left", "lower left", "lower right", "right", "center left",
               "center right", "lower center", "upper center", "center"}


def is_color(value: Any) -> bool:
    """Whether matplotlib takes ``value`` as a colour, read as it reads one: a one-letter name in
    lower case only, a longer one in any case, nothing around it (fullmatch: a `$` let "#fff\\n"
    through). Stripped and lower-cased, 'K' and ' red ' passed, and `set_color` raised at the draw."""
    if not isinstance(value, str):
        return False
    return bool(
        value.lower() == "none" or _HEX.fullmatch(value) or _CYCLE.fullmatch(value) or _GRAY.fullmatch(value)
        or (value if len(value) == 1 else value.lower()) in COLOR_NAMES
    )


# The spellings only matplotlib knows, as the hex they stand for, so figure.svg holds colours CSS
# knows: every SVG renderer drops `fill: C1` or `fill: 0.5`, and a letter came out black. C0–C9
# are matplotlib's default cycle (compose never imports matplotlib to read a project's own).
_TAB10 = ("#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22",
          "#17becf")
_MATPLOTLIB_ONLY = {
    "b": "#0000ff", "g": "#008000", "r": "#ff0000", "c": "#00bfbf", "m": "#bf00bf", "y": "#bfbf00", "k": "#000000",
    "w": "#ffffff",
    **{f"tab:{n}": h for n, h in zip(("blue", "orange", "green", "red", "purple", "brown", "pink", "gray", "olive",
                                      "cyan"), _TAB10)},
    **{f"C{i}": h for i, h in enumerate(_TAB10)},
}


def css_color(value: str) -> str:
    """A colour :func:`is_color` accepts, as CSS writes it."""
    if _GRAY.fullmatch(value):
        return "#" + format(round(float(value) * 255), "02x") * 3  # as matplotlib's to_hex rounds
    return _MATPLOTLIB_ONLY.get(value) or _MATPLOTLIB_ONLY.get(value.lower()) or value  # "Tab:Blue" too


Check = Callable[[Any], "str | None"]


def _described(check: Check, **spec: Any) -> Check:
    """Attach a JSON description, so an application can build its editors from this table."""
    check.spec = {k: v for k, v in spec.items() if v is not None}  # type: ignore[attr-defined]
    return check


def is_finite_number(v: Any) -> bool:
    """A number matplotlib can take: a finite float, or an int small enough to be one. NaN passes
    every bound (`dx_mm: NaN` was listed applied and emptied its part from the SVG), and a
    310-digit int raised OverflowError out of the check, failing the whole producer."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def _num(lo: float | None = None, hi: float | None = None, unit: str | None = None, integer: bool = False) -> Check:
    def check(v: Any) -> str | None:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return "must be a number"
        if not is_finite_number(v):
            return "must be a finite number"
        if integer and v != int(v):
            return "must be a whole number"
        if lo is not None and v < lo:
            return f"must be ≥ {lo}"
        if hi is not None and v > hi:
            return f"must be ≤ {hi}"
        return None

    return _described(check, type="number", min=lo, max=hi, unit=unit, integer=integer or None)


def _color_check(v: Any) -> str | None:
    return None if is_color(v) else "must be a colour (#rrggbb, a matplotlib colour name, 'C0'…'C9' or 'none')"


def _bool_check(v: Any) -> str | None:
    return None if isinstance(v, bool) else "must be true or false"


def _str_check(v: Any) -> str | None:
    return None if isinstance(v, str) else "must be text"


def _enum(options: set[str]) -> Check:
    def check(v: Any) -> str | None:
        return None if isinstance(v, str) and v in options else f"must be one of {sorted(options)}"

    return _described(check, type="enum", options=sorted(options))


def _weight_check(v: Any) -> str | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 100 <= v <= 900:
        return None
    return None if isinstance(v, str) and v in WEIGHTS else "must be a font weight (e.g. 'bold' or 100–900)"


def _cmap_check(v: Any) -> str | None:
    return None if isinstance(v, str) and re.match(r"^[A-Za-z0-9_.:-]+$", v) else "must be a colormap name"


_color = _described(_color_check, type="color")
_bool = _described(_bool_check, type="bool")
_str = _described(_str_check, type="text")
_weight = _described(_weight_check, type="enum", options=["normal", "bold", "light", "semibold", "heavy"])
_cmap = _described(_cmap_check, type="text")
_ORDER_RE = re.compile(r"(?:0|[1-9][0-9]{0,2})(?:,(?:0|[1-9][0-9]{0,2}))*")


def _order_check(v: Any) -> str | None:
    # A legend's entries are known only at the draw: there, an order that is not each of them once
    # is reported as invalid (kept in the file), as when the script adds a series.
    return None if isinstance(v, str) and _ORDER_RE.fullmatch(v) else (
        'must be the entries\' indices in the order to show them, comma-separated: "2,0,1"')


_order = _described(_order_check, type="text", format="indices")


_ALPHA = _num(0, 1)
_WIDTH = _num(0, 100, "pt")
_SIZE = _num(0.1, 500, "pt")
_OFFSET = _num(unit="mm")

# A part's move from where the script drew it, in mm with y down. Applied after the layout
# is frozen (``styling.apply_offsets``), so the part lands exactly that far away. An axes moves
# with everything drawn in it (0.6.0).
OFFSETS = ("dx_mm", "dy_mm")
# Uniform scale and clockwise turn about each artist's box centre, after layout.
# Identity (1, 0) writes nothing; all kinds share the same validators below.
TRANSFORMS = ("scale", "rotate")
_ROTATE = _num(unit="deg")
TICK_MARKS = ("tickdir", "ticklength", "tickwidth")
# A 3D axes' view (0.11.0), applied before layout; an editor that orients a mesh writes them.
VIEW = ("elev", "azim", "roll", "zoom", "proj")
# Shape inside a panel (0.18.0). An axes' plot-area size, re-boxed after the layout where its
# dx_mm/dy_mm are applied (nothing is scaled: ticks and labels follow at their printed size), and
# its limits, a view set before the layout as a 3D axes' angles are. A legend's columns and order.
AXES_SIZE = ("w_mm", "h_mm")
LIMITS = ("xmin", "xmax", "ymin", "ymax")
LEGEND_SHAPE = ("ncols", "order")
# What an idofig older than 0.18 would draw without (it reports them invalid and draws the panel
# unshaped, reading fresh): a style.json using any is schema 3, which those refuse.
SCHEMA_3_PROPS = frozenset(AXES_SIZE + LIMITS + LEGEND_SHAPE)
# A line's vertices (0.15.0): key → [dx_mm, dy_mm], y down, in the line's parent space as drawn
# (after its own scale, rotate and move), so a vertex lands exactly that far from where the
# script's points put it. "i" moves point i ("-1" the last, so the end stays the end when a
# script adds points); "i.f" inserts a vertex at fraction .f along the script's segment i → i+1.
# Relative to the script's points, so new data keeps the bend and nothing rewrites a script.
VERTICES = "vertices"
_INT_KEY = re.compile(r"-?(?:0|[1-9][0-9]*)")
_FRACTION_KEY = re.compile(r"(?:0|[1-9][0-9]*)\.[0-9]*[1-9]")


def vertex_key(key: Any) -> tuple[int, float] | None:
    """``(point or segment, fraction)`` a vertices key stands for (fraction 0: an existing point),
    or None when it is no key. "1.0" and "01" are refused, so one place has one spelling."""
    if not isinstance(key, str):
        return None
    if _INT_KEY.fullmatch(key):
        return int(key), 0.0
    if _FRACTION_KEY.fullmatch(key):
        whole, frac = key.split(".")
        return int(whole), float("0." + frac)
    return None


def vertices_problem(v: Any, *, patch: bool = False) -> str | None:
    """Why ``v`` is no ``vertices`` value, or None. In an edit (``patch``) a null removes a key."""
    if not isinstance(v, dict):
        return 'must be an object mapping a vertex ("0", "-1", "1.5") to [dx_mm, dy_mm]'
    for key, off in v.items():
        if vertex_key(key) is None:
            return f'key {key!r} is not a vertex: an index ("2", "-1" the last) or a point along a segment ("1.5")'
        if off is None and patch:
            continue
        if not (isinstance(off, list) and len(off) == 2 and all(is_finite_number(x) for x in off)):
            return f"[{key!r}] must be [dx_mm, dy_mm], finite millimetres"
    return None


def vertex_plan(n: int, vertices: dict) -> tuple[list[tuple[str, int, float, float, float]], list[str]]:
    """The vertices a line of ``n`` script points draws, in order, as ``(key, point or segment,
    fraction, dx_mm, dy_mm)``, and the keys that address nothing at ``n`` (detached: kept in the
    file, applied to nothing). An existing point's key is the one style.json uses for it ("2" and
    "-1" of 3 points both apply, and add), else "-1" for the last, so an editor writes the end as
    the end. Insertions on one segment go in the order of their fractions."""
    detached = []
    inserted: dict[int, list[tuple[float, str]]] = {}
    moved: dict[int, list[str]] = {}
    for key in vertices:
        i, frac = vertex_key(key)  # type: ignore[misc]  # validated
        if frac and 0 <= i < n - 1:
            inserted.setdefault(i, []).append((frac, key))
        elif not frac and -n <= i < n:
            moved.setdefault(i % n, []).append(key)
        else:
            detached.append(key)
    drawn: list[tuple[str, int, float, float, float]] = []
    for i in range(n):
        keys = moved.get(i, [])
        if keys:
            key = str(i) if str(i) in keys else keys[0]
        else:
            key = "-1" if i == n - 1 and n > 1 else str(i)
        drawn.append((key, i, 0.0, sum(vertices[k][0] for k in keys), sum(vertices[k][1] for k in keys)))
        for frac, k in sorted(inserted.get(i, [])):
            drawn.append((k, i, frac, *vertices[k]))
    return drawn, sorted(detached)


PROPS: dict[str, dict[str, Callable[[Any], str | None]]] = {
    "text": {
        "text": _str, "fontsize": _SIZE, "fontweight": _weight, "fontstyle": _enum(FONTSTYLES),
        "fontfamily": _str, "color": _color, "alpha": _ALPHA, "visible": _bool, "rotation": _num(-360, 360),
    },
    "line": {
        "color": _color, "linewidth": _WIDTH, "linestyle": _enum(LINESTYLES), "alpha": _ALPHA, "visible": _bool,
        "marker": _enum(MARKERS), "markersize": _num(0, 100, "pt"), "markerfacecolor": _color, "markeredgecolor": _color,
        VERTICES: _described(lambda v: vertices_problem(v, patch=True), type="vertices", unit="mm"),
    },
    "patch": {
        "facecolor": _color, "edgecolor": _color, "color": _color, "linewidth": _WIDTH,
        "linestyle": _enum(LINESTYLES), "alpha": _ALPHA, "visible": _bool, "hatch": _str,
    },
    "collection": {
        "facecolor": _color, "edgecolor": _color, "color": _color, "linewidth": _WIDTH, "alpha": _ALPHA,
        "visible": _bool, "size": _num(0, 10000), "cmap": _cmap, "vmin": _num(), "vmax": _num(),
    },
    "image": {"alpha": _ALPHA, "visible": _bool, "cmap": _cmap, "vmin": _num(), "vmax": _num()},
    "axes": {
        "facecolor": _color, "visible": _bool, "elev": _num(-180, 180, "deg"), "azim": _num(-180, 180, "deg"),
        "roll": _num(-180, 180, "deg"), "zoom": _num(0.1, 10), "proj": _enum({"ortho", "persp"}),
        "w_mm": _num(1, 1000, "mm"), "h_mm": _num(1, 1000, "mm"),
        **{k: _num() for k in LIMITS},
    },
    "axis": {"visible": _bool, "tickdir": _enum({"in", "out", "inout"}), "ticklength": _WIDTH, "tickwidth": _WIDTH},
    "spine": {"visible": _bool, "linewidth": _WIDTH, "color": _color},
    "legend": {
        "visible": _bool, "loc": _enum(LEGEND_LOCS), "frameon": _bool, "fontsize": _SIZE, "title": _str,
        "ncols": _num(1, 50, integer=True), "order": _order,
    },
}

# Properties that only make sense on one artist, never on a group or a wildcard.
SINGLE_ONLY = {"text", "title", VERTICES, "order"}  # vertices: a key indexes one line's points; order one legend's entries

# Geometry is available for every artist; only unsupported matplotlib setters are refused.
REFUSED_BY_ROLE = {
    "axis3d": dict.fromkeys(TICK_MARKS, "a 3D axis draws its tick marks from its own settings, not from tick_params"),
    "axes": dict.fromkeys(VIEW, "only a 3D axes has a view"),
    "colorbar": {**dict.fromkeys(VIEW, "only a 3D axes has a view"),
                 **dict.fromkeys(LIMITS, "a colorbar's range is its image's or collection's vmin/vmax")},
    # 0.31.0: a mesh draws no edges and has no marker size; a 3D axes is framed to its meshes, not by limits
    "mesh": {"linewidth": "a mesh draws no edges", "edgecolor": "a mesh draws no edges",
             "size": "a mesh has no marker size"},
    "axes3d": dict.fromkeys(LIMITS, "a 3D axes is framed to what it draws; turn or zoom it (elev, azim, zoom)"),
}


def _positive(v: Any) -> str | None:
    problem = _num()(v)
    return problem or ("must be positive" if v <= 0 else None)


_SCALE = _described(_positive, type="number", exclusiveMin=0)
for _table in PROPS.values():
    _table.update(dx_mm=_OFFSET, dy_mm=_OFFSET, scale=_SCALE, rotate=_ROTATE)


def allowed(kind: str) -> list[str]:
    return sorted(PROPS.get(kind, {}))


# style.json's panel-wide keys, as `update_panel_style` takes them. A grid's ratios are a list, one
# positive number per column (row): `numbers`, the one type the part table has no use for.
MAX_RATIOS = 64
_LAYOUT_MM = _num(0, 100, "mm")


def ratios_problem(v: Any) -> str | None:
    if not (isinstance(v, list) and 1 <= len(v) <= MAX_RATIOS):
        return f"must be a list of 1 to {MAX_RATIOS} positive numbers, one per column (row) of the grid"
    if not all(is_finite_number(x) and 0 < x <= 1000 for x in v):
        return "must hold positive finite numbers, each at most 1000"
    return None


LAYOUT: dict[str, Check] = {
    "hspace_mm": _LAYOUT_MM, "wspace_mm": _LAYOUT_MM, "pad_mm": _LAYOUT_MM,
    "width_ratios": _described(ratios_problem, type="numbers", exclusiveMin=0, max=1000, maxItems=MAX_RATIOS),
    "height_ratios": _described(ratios_problem, type="numbers", exclusiveMin=0, max=1000, maxItems=MAX_RATIOS),
}


def describe() -> dict:
    """The property table as JSON: ``{kinds: {kind: {prop: {type, min?, max?, unit?, options?,
    integer?, format?}}}, single_only, refused_by_role: {role: [prop…]}, panel: {layout: {key: spec},
    trim, trim_mm}}``."""
    return {
        "kinds": {kind: {prop: dict(check.spec) for prop, check in table.items()}  # type: ignore[attr-defined]
                  for kind, table in PROPS.items()},
        "single_only": sorted(SINGLE_ONLY),
        "refused_by_role": {role: sorted(props) for role, props in REFUSED_BY_ROLE.items()},
        "panel": {"layout": {k: dict(c.spec) for k, c in LAYOUT.items()},  # type: ignore[attr-defined]
                  "trim": {"type": "bool"}, "trim_mm": {"type": "number", "min": 0, "max": 50, "unit": "mm"}},
    }


def validate(kind: str, props: dict, *, group: bool = False, role: str | None = None) -> list[str]:
    """Problems with setting ``props`` on a part of ``kind`` (and ``role``, as the manifest
    records it) — an empty list means valid."""
    table = PROPS.get(kind)
    if table is None:
        return [f"parts of kind {kind!r} cannot be styled"]
    refused = REFUSED_BY_ROLE.get(role, {})
    problems = []
    for key, value in props.items():
        check = table.get(key)
        if check is None:
            problems.append(f"{key!r} is not a {kind} property (allowed: {', '.join(sorted(table))})")
            continue
        if group and key in SINGLE_ONLY:
            problems.append(f"{key!r} can only be set on a single part, not a group")
            continue
        if key in refused:
            problems.append(f"{key}: {refused[key]}")
            continue
        msg = check(value)
        if msg:
            problems.append(f"{key} {msg}")
    return problems


def validate_part(parts: dict, name: str, props: dict) -> list[str]:
    """Problems with setting ``props`` on the manifest part ``name``. A group of several kinds (``mixed``: an
    errorbar's line, caps and bars) takes what every member's kind takes, set on each member — as a build
    applies it (0.30.0; refused whole before, though the build applied it)."""
    info = parts[name]
    members = [parts[m] for m in info.get("members", []) if m in parts] if info.get("kind") == "mixed" else []
    if members:
        return sorted({p for m in members for p in validate(m["kind"], props, group=True, role=m.get("role"))})
    problems = validate(info["kind"], props, group=bool(info.get("group")), role=info.get("role"))
    if info.get("role") == "mesh" and (info.get("props") or {}).get("cmap"):  # 0.31.0, as the build refuses it
        problems += [f"{k}: its colours come from its values: set cmap (and vmin/vmax) instead"
                     for k in ("color", "facecolor") if k in props]
    return problems
