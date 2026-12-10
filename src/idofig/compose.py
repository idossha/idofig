"""figure.json + panel SVGs → figure.svg. Standard library only; milliseconds per figure.

Panels are placed, never scaled: every panel was drawn at its printed size, so a 7 pt
label in a panel is a 7 pt label in the figure. One user unit is one point.

Output structure (stable ids, so a canvas can address everything)::

    <svg data-idofig-figure="fig-2" viewBox="0 0 W H" width="…mm" height="…mm">
      <rect id="figure.background"/>
      <g id="dose" data-idofig-panel="dose" transform="translate(x y)">  … ids "dose::<part>" …</g>
      <text id="dose.letter" data-idofig-role="letter">a</text>
      <defs><g id="grid.drawing"> … a hidden panel's drawing, once … </g></defs>
      <g id="grid.map-1" data-idofig-panel="grid.map-1" data-idofig-piece="grid" transform="…">
        <use xlink:href="#grid::map-1"/></g>          … one <use> per group of the piece's parts …
      <g id="annotations"> <g id="sig-1" data-idofig-annotation="bracket"> … </g> </g>
    </svg>
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from . import journals as J
from . import pieces as PC
from . import spec as S
from .fsutil import write_atomic
from .mplsetup import SVG_FONT_STACK
from .project import Project
from .props import css_color
from .units import PT_PER_MM, fmt

_DECL = re.compile(r"^\s*<\?xml[^>]*\?>\s*", re.S)
_DOCTYPE = re.compile(r"<!DOCTYPE[^>]*>\s*", re.S)
_ROOT_OPEN = re.compile(r"<svg\b([^>]*)>", re.S)
_ID = re.compile(r'(?<![\w:.-])id="([^"]+)"')  # an id attribute, never data-id=
_VIEWBOX = re.compile(r'viewBox="([^"]+)"')
_WH = re.compile(r'\b(width|height)="([0-9.]+)(pt|px|mm|in)?"')
_UNIT_TO_PT = {None: 0.75, "px": 0.75, "pt": 1.0, "mm": PT_PER_MM, "in": 72.0}
_AT = {"center": (0.5, 0.5), "top": (0.5, 0.0), "bottom": (0.5, 1.0), "left": (0.0, 0.5), "right": (1.0, 0.5),
       "top-left": (0.0, 0.0), "top-right": (1.0, 0.0), "bottom-left": (0.0, 1.0), "bottom-right": (1.0, 1.0)}
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
        ".webp": "image/webp"}


@dataclass
class ComposeResult:
    svg: str
    path: Path
    width_mm: float
    height_mm: float
    top_mm: float = 0.0
    left_mm: float = 0.0
    changed: bool = False
    warnings: list[str] = field(default_factory=list)
    detached: list[dict] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    pieces: list[dict] = field(default_factory=list)
    ms: float = 0.0

    def to_json(self) -> dict:
        return {"path": str(self.path), "width_mm": self.width_mm, "height_mm": self.height_mm,
                "top_mm": self.top_mm, "left_mm": self.left_mm, "changed": self.changed, "warnings": self.warnings, "detached": self.detached,
                "missing": self.missing, "pieces": self.pieces, "ms": round(self.ms, 2)}


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def split_svg(text: str) -> tuple[str, str]:
    """(root attributes, inner markup) of an SVG document."""
    text = _DOCTYPE.sub("", _DECL.sub("", text))
    m = _ROOT_OPEN.search(text)
    if not m:
        raise ValueError("not an SVG document")
    end = text.rfind("</svg>")
    return m.group(1), text[m.end(): end if end >= 0 else len(text)]


def namespace_ids(inner: str, prefix: str) -> str:
    """Prefix every id defined in ``inner`` (and every reference to one) with ``prefix::``."""
    ids = set(_ID.findall(inner))
    if not ids:
        return inner

    def id_sub(m: re.Match) -> str:
        return f'id="{prefix}::{m.group(1)}"'

    inner = _ID.sub(id_sub, inner)

    def ref_sub(m: re.Match) -> str:
        target = m.group(2)
        if target in ids:
            return f"{m.group(1)}{prefix}::{target}{m.group(3)}"
        return m.group(0)

    inner = re.sub(r'(url\(#)([^)\s]+)(\))', ref_sub, inner)
    inner = re.sub(r'((?:xlink:)?href="#)([^"]+)(")', ref_sub, inner)
    inner = inner.replace("*{stroke-linejoin", f"#{prefix} *{{stroke-linejoin")
    return inner


# A panel's namespaced markup, by the sha256 of its panel.svg bytes and the prefix.
#
# ``namespace_ids`` is a handful of regex passes over the whole panel, and a panel
# holding a rasterised layer is hundreds of kB of base64 — 90 % of ``status`` (which
# composes every figure to say whether figure.svg is fresh) went there, and a server
# answers ``status`` after every edit and every file change: 270 ms for a ten-figure
# project, during which every other request waits. Keyed by the bytes' own digest, a hit
# is always the markup those exact bytes produce; a changed file is a new key.
_PANEL_CACHE: "OrderedDict[tuple[str, str], tuple[str, str]]" = OrderedDict()
_PANEL_CACHE_MAX = 256
_PANEL_CACHE_LOCK = threading.Lock()


def _namespaced(raw: bytes, prefix: str) -> tuple[str, str]:
    """(root attributes, namespaced inner markup) of panel SVG bytes; cached by content."""
    key = (hashlib.sha256(raw).hexdigest(), prefix)
    with _PANEL_CACHE_LOCK:
        hit = _PANEL_CACHE.get(key)
        if hit is not None:
            _PANEL_CACHE.move_to_end(key)
            return hit
    attrs, inner = split_svg(raw.decode("utf-8"))
    value = (attrs, namespace_ids(inner, prefix))
    with _PANEL_CACHE_LOCK:
        _PANEL_CACHE[key] = value
        while len(_PANEL_CACHE) > _PANEL_CACHE_MAX:
            _PANEL_CACHE.popitem(last=False)
    return value


def _svg_size_pt(attrs: str) -> tuple[float, float] | None:
    vb = _VIEWBOX.search(attrs)
    if vb:
        parts = [float(x) for x in re.split(r"[\s,]+", vb.group(1).strip())]
        if len(parts) == 4:
            vw, vh = parts[2], parts[3]
            wh = {k: (float(v), u) for k, v, u in _WH.findall(attrs)}
            if "width" in wh and "height" in wh:
                return wh["width"][0] * _UNIT_TO_PT[wh["width"][1] or None], \
                       wh["height"][0] * _UNIT_TO_PT[wh["height"][1] or None]
            return vw, vh
    wh = {k: (float(v), u) for k, v, u in _WH.findall(attrs)}
    if "width" in wh and "height" in wh:
        return wh["width"][0] * _UNIT_TO_PT[wh["width"][1] or None], wh["height"][0] * _UNIT_TO_PT[wh["height"][1] or None]
    return None


def _viewbox(attrs: str) -> tuple[float, float, float, float] | None:
    vb = _VIEWBOX.search(attrs)
    if not vb:
        return None
    parts = [float(x) for x in re.split(r"[\s,]+", vb.group(1).strip())]
    return tuple(parts) if len(parts) == 4 else None  # type: ignore[return-value]


def _text_size(journal: dict) -> float:
    lo, hi = journal.get("minFontPt"), journal.get("maxFontPt")
    v = 7.0
    if lo is not None:
        v = max(v, lo)
    if hi is not None:
        v = min(v, hi)
    return v


@dataclass
class _Piece:
    of: str
    part: str
    origin: tuple[float, float]  # where the source manifest's (0, 0) lands in the figure, pt
    members: set[str]


class _Anchors:
    def __init__(self, doc: dict, manifests: dict[str, dict], pieces: dict[str, "_Piece | str"]):
        self.panels = {p["id"]: p for p in doc.get("panels", [])}
        self.manifests = manifests
        self.pieces = pieces  # piece id → where it is drawn, or why it is not

    def _frame(self, pid: str, name: str) -> tuple[str, float, float] | str:
        """(the manifest that names ``name``, where its (0, 0) lands in pt) for a part or axes anchor
        to panel ``pid``: a piece's source manifest at the piece; a hidden panel's part through the
        first piece that shows it, so an arrow to a part follows the piece it is in."""
        pn = self.panels[pid]
        if "piece" in pn:
            pc = self.pieces.get(pid)
            if not isinstance(pc, _Piece):
                return pc or f"piece {pid!r} is not drawn"
            if name not in pc.members:
                return f"{name!r} is not in piece {pid!r} (it shows {pc.part!r} of {pc.of!r})"
            return pc.of, *pc.origin
        if pn.get("hidden"):
            for pc in self.pieces.values():
                if isinstance(pc, _Piece) and pc.of == pid and name in pc.members:
                    return pid, *pc.origin
            return f"{name!r} of hidden panel {pid!r} is in no piece"
        return pid, pn["place"]["x"] * PT_PER_MM, pn["place"]["y"] * PT_PER_MM

    def resolve(self, a: dict) -> tuple[float, float] | str:
        off = a.get("offset", [0, 0])
        dx, dy = off[0] * PT_PER_MM, off[1] * PT_PER_MM
        if "panel" not in a:
            return a["x"] * PT_PER_MM + dx, a["y"] * PT_PER_MM + dy
        pid = a["panel"]
        if pid not in self.panels:
            return f"panel {pid!r} no longer exists"
        place = self.panels[pid]["place"]
        if "part" in a or "data" in a:
            frame = self._frame(pid, a["part"] if "part" in a else a["axes"])
            if isinstance(frame, str):
                return frame
            pid, ox, oy = frame
        if "part" in a:
            m = self.manifests.get(pid)
            if m is None:
                return f"panel {pid!r} has not been built"
            part = m.get("parts", {}).get(a["part"])
            if part is None:
                return f"part {a['part']!r} is not in panel {pid!r} any more"
            box = part.get("bbox")
            if not box:
                return f"part {a['part']!r} is not drawn"
            x0, y0, x1, y1 = box
            fx, fy = _AT[a.get("at", "center")]
            return ox + x0 + fx * (x1 - x0) + dx, oy + y0 + fy * (y1 - y0) + dy
        if "data" in a:
            m = self.manifests.get(pid)
            if m is None:
                return f"panel {pid!r} has not been built"
            ax = m.get("axes", {}).get(a["axes"])
            if ax is None:
                return f"axes {a['axes']!r} is not in panel {pid!r} any more"
            # A scaled or rotated axes (0.7.0): the point is placed in its frame, then turned with it.
            bx0, by0, bx1, by1 = ax.get("frame") or ax["bbox"]
            fx = _frac(a["data"][0], ax["xlim"], ax["xscale"])
            fy = _frac(a["data"][1], ax["ylim"], ax["yscale"])
            if isinstance(fx, str):
                return fx
            if isinstance(fy, str):
                return fy
            px, py = bx0 + fx * (bx1 - bx0), by1 - fy * (by1 - by0)
            if "matrix" in ax:
                ma, mb, mc, md, me, mf = ax["matrix"]
                px, py = ma * px + mc * py + me, mb * px + md * py + mf
            return ox + px + dx, oy + py + dy
        # mm from the panel's top-left: a piece's is its place, a hidden panel's its own (unseen) place
        ox, oy = place["x"] * PT_PER_MM, place["y"] * PT_PER_MM
        return ox + a["x"] * PT_PER_MM + dx, oy + a["y"] * PT_PER_MM + dy


def _frac(v: float, lim: list[float], scale: str) -> float | str:
    lo, hi = lim
    if scale == "linear":
        return (v - lo) / (hi - lo) if hi != lo else 0.0
    if scale == "log":
        if v <= 0 or lo <= 0 or hi <= 0:
            return "a log-axis anchor must be positive"
        return (math.log10(v) - math.log10(lo)) / (math.log10(hi) - math.log10(lo))
    return f"anchoring to data on a {scale!r} axis is not supported"


def _style(a: dict, journal: dict) -> dict:
    s = {"color": "#000000", "width_pt": 0.75, "size_pt": _text_size(journal), "weight": "normal",
         "fill": "none", "gap_mm": 0.8, "leg_mm": 1.0}
    s.update(a.get("style", {}))
    s["color"], s["fill"] = css_color(s["color"]), css_color(s["fill"])
    return s


def _font(size: float, weight: str, color: str) -> str:
    w = "700" if weight == "bold" else "400"
    return f"font-family: {SVG_FONT_STACK}; font-size: {fmt(size)}px; font-weight: {w}; fill: {color}"


def _arrowhead(x1: float, y1: float, x2: float, y2: float, size: float, color: str) -> str:
    ang = math.atan2(y2 - y1, x2 - x1)
    back = size
    half = size * 0.45
    bx, by = x2 - back * math.cos(ang), y2 - back * math.sin(ang)
    px, py = -math.sin(ang), math.cos(ang)
    pts = [(x2, y2), (bx + half * px, by + half * py), (bx - half * px, by - half * py)]
    d = " ".join(f"{fmt(x)},{fmt(y)}" for x, y in pts)
    return f'<polygon points="{d}" style="fill: {color}; stroke: none"/>'


def _annotation(a: dict, anchors: _Anchors, journal: dict
                ) -> tuple[str | None, str | None, tuple[float, float, float, float] | None]:
    """(markup, why it is detached, the box it covers in pt as x0, y0, x1, y1)."""
    s = _style(a, journal)
    aid = escape(a["id"])
    t = a["type"]
    color = s["color"]
    if t == "text":
        p = anchors.resolve(a["at"])
        if isinstance(p, str):
            return None, p, None
        anchor = a.get("align", "start")
        rot = s.get("rotate")
        transform = f' transform="rotate({fmt(rot)} {fmt(p[0])} {fmt(p[1])})"' if rot else ""
        # ponytail: a text's width is estimated at 0.55 em a character (no font metrics without
        # matplotlib, rule 7) and its rotation is ignored; place a long rotated text inside.
        size, tw = s["size_pt"], 0.55 * s["size_pt"] * len(a["text"])
        x0 = p[0] - tw * {"start": 0.0, "middle": 0.5, "end": 1.0}.get(anchor, 0.0)
        box = (x0, p[1] - size * 0.74, x0 + tw, p[1] + size * 0.22)
        return (f'<text id="{aid}" data-idofig-annotation="text" x="{fmt(p[0])}" y="{fmt(p[1])}"{transform} '
                f'style="{_font(s["size_pt"], s["weight"], color)}; text-anchor: {anchor}">{escape(a["text"])}</text>'), None, box
    p1 = anchors.resolve(a["from"])
    p2 = anchors.resolve(a["to"])
    for p in (p1, p2):
        if isinstance(p, str):
            return None, p, None
    (x1, y1), (x2, y2) = p1, p2  # type: ignore[misc]
    w = s["width_pt"]
    stroke = f"fill: none; stroke: {color}; stroke-width: {fmt(w)}; stroke-linecap: butt; stroke-linejoin: miter"
    if s.get("dash"):
        stroke += "; stroke-dasharray: " + " ".join(fmt(x) for x in s["dash"])
    if t in {"arrow", "line"}:
        # from → via… → to (0.15.0); a via point that no longer resolves detaches it, as an end does
        via = [anchors.resolve(v) for v in a.get("via", [])]
        for p in via:
            if isinstance(p, str):
                return None, p, None
        pts = [(x1, y1), *via, (x2, y2)]  # type: ignore[list-item]
        head = a.get("head", "end" if t == "arrow" else "none")
        size = max(3.0, w * 5)
        ends = [list(pts[0]), list(pts[-1])]
        parts = []
        # each head points along its own segment: the last for the end, the first for the start
        (ax_, ay_), (bx_, by_) = pts[-2], pts[-1]
        L = math.hypot(bx_ - ax_, by_ - ay_) or 1.0
        if head in {"end", "both"}:
            ends[1] = [bx_ - (bx_ - ax_) / L * size * 0.8, by_ - (by_ - ay_) / L * size * 0.8]
            parts.append(_arrowhead(ax_, ay_, bx_, by_, size, color))
        (ax_, ay_), (bx_, by_) = pts[1], pts[0]
        L = math.hypot(bx_ - ax_, by_ - ay_) or 1.0
        if head in {"start", "both"}:
            ends[0] = [bx_ - (bx_ - ax_) / L * size * 0.8, by_ - (by_ - ay_) / L * size * 0.8]
            parts.append(_arrowhead(ax_, ay_, bx_, by_, size, color))
        drawn = [ends[0], *pts[1:-1], ends[1]]
        d = "M " + " L ".join(f"{fmt(x)} {fmt(y)}" for x, y in drawn)
        line = f'<path d="{d}" style="{stroke}"/>'
        r = size * 0.45 if head != "none" else w / 2
        xs, ys = [x for x, _ in pts], [y for _, y in pts]
        box = (min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r)
        return f'<g id="{aid}" data-idofig-annotation="{t}">{line}{"".join(parts)}</g>', None, box
    if t == "bracket":
        gap = s["gap_mm"] * PT_PER_MM
        leg = s["leg_mm"] * PT_PER_MM
        # Both legs are `leg_mm` long and the bar clears the outer anchor by `gap_mm`: the
        # significance-bracket convention. Legs that reached down to each anchor drew a long
        # line into the short bar of an unequal pair and read as a data mark.
        if a.get("side", "above") == "above":
            ybar = min(y1, y2) - gap - leg
            ly = ybar - 1.0
        else:
            ybar = max(y1, y2) + gap + leg
            ly = ybar + s["size_pt"]
        yleg = ybar + leg if a.get("side", "above") == "above" else ybar - leg
        d = f"M {fmt(x1)} {fmt(yleg)} L {fmt(x1)} {fmt(ybar)} L {fmt(x2)} {fmt(ybar)} L {fmt(x2)} {fmt(yleg)}"
        label = ""
        if a.get("label"):
            label = (f'<text x="{fmt((x1 + x2) / 2)}" y="{fmt(ly)}" style="{_font(s["size_pt"], s["weight"], color)}; '
                     f'text-anchor: middle">{escape(a["label"])}</text>')
        ys = [ybar, yleg] + ([ly - s["size_pt"] * 0.74, ly + s["size_pt"] * 0.22] if label else [])
        lw = 0.55 * s["size_pt"] * len(a.get("label") or "") / 2
        box = (min(x1, x2, (x1 + x2) / 2 - lw), min(ys), max(x1, x2, (x1 + x2) / 2 + lw), max(ys))
        return f'<g id="{aid}" data-idofig-annotation="bracket"><path d="{d}" style="{stroke}"/>{label}</g>', None, box
    if t in {"box", "ellipse"}:
        x, y, w_, h_ = min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1)
        fill = s["fill"]
        style = stroke.replace("fill: none", f"fill: {fill}")
        if t == "ellipse":  # 0.18.0: the ellipse inscribed in the box `from` and `to` span
            return (f'<ellipse id="{aid}" data-idofig-annotation="ellipse" cx="{fmt(x + w_ / 2)}" '
                    f'cy="{fmt(y + h_ / 2)}" rx="{fmt(w_ / 2)}" ry="{fmt(h_ / 2)}" style="{style}"/>'), None, \
                (x, y, x + w_, y + h_)
        return (f'<rect id="{aid}" data-idofig-annotation="box" x="{fmt(x)}" y="{fmt(y)}" '
                f'width="{fmt(w_)}" height="{fmt(h_)}" style="{style}"/>'), None, (x, y, x + w_, y + h_)
    return None, f"unknown annotation type {t!r}", None


def compose(project: Project, figure_id: str, *, write: bool = True,
            panel_dirs: dict[str, Path] | None = None) -> ComposeResult:
    """Compose figure.svg (written when ``write``). ``panel_dirs`` reads some panels' panel.svg and
    manifest.json from elsewhere: a warm preview (0.22.0), composed but never written as figure.svg."""
    t0 = time.perf_counter()
    doc = S.load_figure(project.figure_json(figure_id))
    journal = J.load(doc.get("journal") or project.journal, str(project.root))
    width_mm = J.width_mm(journal, doc["width"])
    letters = J.letter_style(journal, doc.get("letters"))
    out_path = project.figure_dir(figure_id) / "figure.svg"
    warnings: list[str] = []
    needed = S.figure_schema(doc)
    if needed == 6 and doc["schema"] < 6:
        warnings.append('figure.json has a piece or a hidden panel under "schema": '
                        f'{doc["schema"]}, which an idofig older than 0.17 reads and composes the hidden '
                        'panel whole, without its pieces: set "schema": 6')
    elif needed == 5 and doc["schema"] < 5:
        warnings.append('figure.json draws a panel under another name (draws) or declares unplaced panels '
                        f'under "schema": {doc["schema"]}, which an idofig older than 0.16 reads, and its '
                        'producers then fail: set "schema": 5')
    elif needed == 4 and doc["schema"] < 4:
        warnings.append('figure.json gives an annotation bend points (via) under "schema": '
                        f'{doc["schema"]}, which an idofig older than 0.15 reads and draws straight: '
                        'set "schema": 4')
    elif doc["schema"] < needed:
        # Written by hand (or by a 0.3 development build): 0.2.x reads it too, and composed such
        # letters at the figure-wide place, in black, calling figure.svg fresh.
        warnings.append('figure.json uses letter_offset_mm or letters.color under "schema": 2, which an '
                        'idofig older than 0.3 reads and draws without them: set "schema": 3')
    missing: list[str] = []
    manifests: dict[str, dict] = {}
    body: list[str] = []

    panels = doc.get("panels", [])
    by_id = {pn["id"]: pn for pn in panels}
    for pn in panels:
        if PC.reserved(pn["id"]):  # kept from 0.17–0.18 (spec._reserved): said until the next edit renames a piece
            warnings.append(f"panel id {pn['id']!r} is an id figure.svg gives something else"
                            + ("; the figure's next edit renames the piece" if "piece" in pn else ": rename the panel"))
    # What each panel and letter covers (mm, figure.json's frame): checked against the figure's
    # edges, and what the height fits when figure.json states none.
    boxes: list[tuple[str, float, float, float, float]] = []

    # Each drawn panel's namespaced markup (None: not built) and manifest, read first: a piece may be
    # stacked before the panel it is cut from.
    drawn: dict[str, tuple[str, str] | None] = {}
    for pn in panels:
        if "image" in pn or "piece" in pn:
            continue
        pid = pn["id"]
        pdir = (panel_dirs or {}).get(pid) or project.panel_dir(figure_id, pid)
        try:
            raw = (pdir / "panel.svg").read_bytes()
        except FileNotFoundError:
            drawn[pid] = None
            continue
        man = _read(pdir / "manifest.json")
        if man is not None:
            try:
                manifests[pid] = json.loads(man)
            except ValueError:
                warnings.append(f"panel {pid!r}: manifest.json is not valid JSON")
        drawn[pid] = _namespaced(raw, pid)
    sources = {pn["piece"]["of"] for pn in panels if "piece" in pn}
    pieces: dict[str, _Piece | str] = {}
    piece_info: list[dict] = []

    for pn in panels:
        pid = pn["id"]
        place = pn["place"]
        x, y = place["x"] * PT_PER_MM, place["y"] * PT_PER_MM
        if "image" in pn:
            boxes.append((f"panel {pid!r}", place["x"], place["y"], place["w"], place["h"]))
            src = (project.root / pn["image"]).resolve()
            if not src.is_file() or project.root not in src.parents:
                missing.append(pid)
                warnings.append(f"image panel {pid!r}: {pn['image']} not found")
                continue
            body.append(_image_panel(pid, src, x, y, place))
            continue
        if "piece" in pn:
            body.extend(_piece(pn, by_id, drawn, manifests, pieces, piece_info, boxes, missing, warnings))
            continue
        got = drawn[pid]
        hidden = pn.get("hidden", False)
        if got is None:
            if not hidden:  # a hidden panel is in the fit only through its pieces
                boxes.append((f"panel {pid!r}", place["x"], place["y"], place["w"], place["h"]))
            missing.append(pid)
            continue
        attrs, inner = got
        size = _svg_size_pt(attrs)
        if size is not None:
            dw = abs(size[0] - place["w"] * PT_PER_MM) / PT_PER_MM
            dh = abs(size[1] - place["h"] * PT_PER_MM) / PT_PER_MM
            if dw > 0.05 or dh > 0.05:
                warnings.append(
                    f"panel {pid!r} was drawn at {fmt(size[0] / PT_PER_MM, 1)}×{fmt(size[1] / PT_PER_MM, 1)} mm "
                    f"but is placed as {fmt(place['w'], 1)}×{fmt(place['h'], 1)} mm; rebuild it"
                )
        if hidden:
            # Drawn once, in <defs>, under the panel's own id (its stylesheet is scoped to `#<id> *`),
            # and shown only where each piece's <use> clips it: a copy per piece made a 2 MB panel
            # exploded into 50 pieces a 100 MB figure.svg.
            if pid in sources:
                body.append(f'<defs><g id="{pid}" data-idofig-hidden="{pid}">{inner}</g></defs>')
            continue
        if pid in sources:
            inner = f'<g id="{pid}.drawing">{inner}</g>'  # what its pieces <use>, untranslated
        trim = (manifests.get(pid) or {}).get("trim")
        if trim:
            # Cropped to its ink (style.json trim): the crop's corner sits at the place's corner,
            # so the panel shrinks towards its top-left and no neighbour moves. The panel's own
            # background would otherwise still cover what was cropped off.
            tx, ty, tw, th = trim["x_pt"], trim["y_pt"], trim["w_pt"], trim["h_pt"]
            boxes.append((f"panel {pid!r}", place["x"], place["y"], tw / PT_PER_MM, th / PT_PER_MM))
            body.append(
                f'<g id="{pid}" data-idofig-panel="{pid}" data-idofig-trim="{fmt(tw)} {fmt(th)}" '
                f'transform="translate({fmt(x - tx)} {fmt(y - ty)})" clip-path="url(#{pid}.trim)">'
                f'<clipPath id="{pid}.trim"><rect x="{fmt(tx)}" y="{fmt(ty)}" width="{fmt(tw)}" '
                f'height="{fmt(th)}"/></clipPath>{inner}</g>'
            )
            continue
        boxes.append((f"panel {pid!r}", place["x"], place["y"], place["w"], place["h"]))
        body.append(
            f'<g id="{pid}" data-idofig-panel="{pid}" transform="translate({fmt(x)} {fmt(y)})">'
            f"{inner}</g>"
        )

    if letters.get("show", True):
        size = float(letters["size_pt"])
        font = _font(size, letters.get("weight", "bold"), css_color(letters["color"]))
        ox, oy = (v * PT_PER_MM for v in letters.get("offset_mm", [0, 0]))
        stale = {pc["id"] for pc in piece_info if pc["state"] == "stale"}
        for pn in panels:
            letter = pn.get("letter")
            # a hidden panel shows only through its pieces; a piece not drawn has nothing to letter
            if not letter or pn.get("hidden") or ("piece" in pn and not isinstance(pieces.get(pn["id"]), _Piece)
                                                  and pn["id"] not in stale):
                continue
            text = J.format_letter(letter, letters)
            # The figure-wide rule places every letter; a panel's own offset moves just its
            # letter from there (panels at different heights, a letter clearing an axis label).
            px, py = (v * PT_PER_MM for v in pn.get("letter_offset_mm", (0, 0)))
            lx = pn["place"]["x"] * PT_PER_MM + ox + px
            ly = pn["place"]["y"] * PT_PER_MM + oy + py + size * 0.74
            # The figure grows to take it in (a letter moved off the paper would be missing from
            # print): its cap height, and 0.6 em a character across (ponytail: no font metrics).
            boxes.append((f"the letter of panel {pn['id']!r}", lx / PT_PER_MM, (ly - size * 0.74) / PT_PER_MM,
                          size * 0.6 * len(text) / PT_PER_MM, size * 0.74 / PT_PER_MM))
            if pn["id"] in stale:  # in the fit as its piece is, so the figure's size does not change; not drawn
                continue
            body.append(
                f'<text id="{pn["id"]}.letter" data-idofig-role="letter" x="{fmt(lx)}" y="{fmt(ly)}" '
                f'style="{font}">{escape(text)}</text>'
            )

    anchors = _Anchors(doc, manifests, pieces)
    ann_out = []
    detached = []
    for a in doc.get("annotations", []):
        markup, problem, box = _annotation(a, anchors, journal)
        if problem:
            detached.append({"id": a["id"], "reason": problem})
        elif markup:
            ann_out.append(markup)
            boxes.append((f"annotation {a['id']!r}", box[0] / PT_PER_MM, box[1] / PT_PER_MM,
                          (box[2] - box[0]) / PT_PER_MM, (box[3] - box[1]) / PT_PER_MM))
    if ann_out:
        body.append('<g id="annotations">' + "".join(ann_out) + "</g>")

    # The figure is always as large as what it draws (user decision 2026-09-24): every panel (a
    # trimmed one at its crop), letter and annotation, plus fit_margin_mm. Empty bands above and
    # to the left are cut by starting the view there; figure.json's coordinates stay as they are.
    # The column's width and the height (figure.json's, and the journal's maxHeightMm) are maxima:
    # exceeding one is reported, never shrunk. Derived here, never stored (D1).
    margin = float(doc.get("fit_margin_mm", 0.0))
    if boxes:
        left_mm = round(min(b[1] for b in boxes) - margin, 3)
        top_mm = round(min(b[2] for b in boxes) - margin, 3)
        fit_w = round(max(b[1] + b[3] for b in boxes) + margin - left_mm, 3)
        height_mm = round(max(b[2] + b[4] for b in boxes) + margin - top_mm, 3)
    else:
        left_mm, top_mm, fit_w, height_mm = 0.0, 0.0, width_mm, 50.0
    if fit_w > width_mm + 0.01:
        warnings.append(f"the figure is {fmt(fit_w, 2)} mm wide; its column allows {fmt(width_mm, 2)} mm")
    caps = [(float(doc["height"]["mm"]), "its height")] if doc.get("height") else []
    if journal.get("maxHeightMm"):
        caps.append((float(journal["maxHeightMm"]), f"{journal.get('name') or journal.get('id')}"))
    for cap, who in caps:
        if height_mm > cap + 0.01:
            warnings.append(f"the figure is {fmt(height_mm, 2)} mm tall; {who} allows {fmt(cap, 2)} mm")
    width_mm = fit_w
    W, H, T, L = width_mm * PT_PER_MM, height_mm * PT_PER_MM, top_mm * PT_PER_MM, left_mm * PT_PER_MM

    svg = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1" '
        f'width="{fmt(width_mm)}mm" height="{fmt(height_mm)}mm" viewBox="{fmt(L)} {fmt(T)} {fmt(W)} {fmt(H)}" '
        f'data-idofig-figure="{escape(figure_id)}">\n'
        f'<rect id="figure.background" data-idofig-role="background" x="{fmt(L)}" y="{fmt(T)}" width="{fmt(W)}" height="{fmt(H)}" '
        'style="fill: #ffffff"/>\n'
        + "\n".join(body)
        + "\n</svg>\n"
    )
    changed = False
    if write:
        old = _read(out_path)
        if old != svg:
            write_atomic(out_path, svg)
            changed = True
    return ComposeResult(svg=svg, path=out_path, width_mm=width_mm, height_mm=height_mm, top_mm=top_mm, left_mm=left_mm, changed=changed,
                         warnings=warnings, detached=detached, missing=missing, pieces=piece_info,
                         ms=(time.perf_counter() - t0) * 1000)


def _piece(pn: dict, by_id: dict, drawn: dict, manifests: dict, pieces: dict, info: list, boxes: list,
           missing: list, warnings: list) -> list[str]:
    """A piece's markup (SPEC.md, *Pieces*): a ``<use>`` of each of its parts' groups in its source's
    drawing (``PC.cut``), the part's ink corner at the piece's place; a rectangle of the drawing only
    where a part has no group. Records where it is drawn or why not."""
    from .build import RENDER, drawn_under  # build imports this module

    pid, place, pc = pn["id"], pn["place"], pn["piece"]
    of, part = pc["of"], pc["part"]
    entry = {"id": pid, "of": of, "part": part}
    r = inside = None
    if of not in by_id:
        why, state = f"panel {of!r} no longer exists", "detached"
    elif drawn.get(of) is None or of not in manifests:
        why, state = f"panel {of!r} has not been built", "missing"
    else:
        inside = PC.nesting(drawn[of][1], of, manifests[of].get("parts", {}))
        r = PC.region(manifests[of], of, part, pc.get("pad_mm", PC.PAD_MM), inside)
        why, state = (r, "detached") if isinstance(r, str) else (None, "placed")
        render = drawn_under(manifests[of])
        if why is None and not PC.FIRST_CUT_RENDER <= render <= RENDER:
            # A manifest and the panel.svg beside it come from one run, and a piece is cut by ids, so
            # any render that names every drawn artist is cut as this one is (0.21.0: 0.19 drew no
            # piece of render 8, and build keeps such a panel fresh when its producer's own idofig
            # drew it, so the figure lost every piece for good).
            why, state = ((f"panel {of!r} was drawn by an idofig of render {render} (before 0.14), whose drawing "
                           "gives figure-level text, annotation arrows and inset axes no part, so a piece of it "
                           "would leave their ink out: upgrade idofig where its producer runs, then rebuild "
                           "the figure with --force") if render < PC.FIRST_CUT_RENDER else
                          (f"panel {of!r} was drawn by a newer idofig (render {render}; this one composes "
                           f"{RENDER}): upgrade the idofig that composes"), "stale")
    if why is not None:
        # Kept in figure.json and reported, never drawn elsewhere: re-attached with the piece op.
        pieces[pid] = why
        info.append({**entry, "state": state, "reason": why})
        if state == "missing":
            missing.append(pid)
        else:
            warnings.append(f"piece {pid!r} is {state}: {why}")
        if state == "stale":  # not drawn, but still in the fit: the figure's size never changes unsaid
            (x0, y0, x1, y1), (ix, iy) = r
            boxes.append((f"piece {pid!r}", place["x"] + (x0 - ix) / PT_PER_MM, place["y"] + (y0 - iy) / PT_PER_MM,
                          (x1 - x0) / PT_PER_MM, (y1 - y0) / PT_PER_MM))
        return []
    (x0, y0, x1, y1), (ix, iy) = r
    w, h = x1 - x0, y1 - y0
    # `place` puts the part's own ink corner, so pad_mm widens the box and never moves what is drawn
    ox, oy = place["x"] * PT_PER_MM - ix, place["y"] * PT_PER_MM - iy  # where the manifest's (0, 0) lands
    trim = manifests[of].get("trim")
    tx, ty = (trim or {}).get("x_pt", 0.0), (trim or {}).get("y_pt", 0.0)
    parts = manifests[of].get("parts", {})
    names = PC.members(parts, part, inside)
    pieces[pid] = _Piece(of, part, (ox, oy), names)
    box = [round((ox + x0) / PT_PER_MM, 3), round((oy + y0) / PT_PER_MM, 3), round(w / PT_PER_MM, 3), round(h / PT_PER_MM, 3)]
    boxes.append((f"piece {pid!r}", *box))
    used, why_box = PC.cut(drawn[of][1], of, parts, names)
    info.append({**entry, "state": "placed", "box_mm": box, "cut": "parts" if used is not None else "box"})
    if render != RENDER and (said := f"panel {of!r} was drawn by an idofig of render {render} (this one draws "
                                     f"{RENDER}); its pieces are cut from that drawing, as it prints") not in warnings:
        warnings.append(said)
    # the drawing's own coordinates are the manifest's plus a trimmed source's crop corner
    head = (f'<g id="{pid}" data-idofig-panel="{pid}" data-idofig-piece="{of}" '
            f'transform="translate({fmt(ox - tx)} {fmt(oy - ty)})"')
    if used is not None:
        # Its parts' own groups, so a neighbour's ink never comes along and shared translucent ink is
        # drawn once; a trimmed source's crop still cuts what it cut.
        if not trim:
            return [f"{head}>{used}</g>"]
        return [f'{head} clip-path="url(#{pid}.clip)"><clipPath id="{pid}.clip"><rect x="{fmt(tx)}" y="{fmt(ty)}" '
                f'width="{fmt(trim["w_pt"])}" height="{fmt(trim["h_pt"])}"/></clipPath>{used}</g>']
    # Said, not silent (0.21.0): the rectangle prints whatever else of the drawing lies in it that is no
    # other part's (`PC.prune`), and that ink no check reads.
    warnings.append(f"piece {pid!r} is cut as a rectangle of {of!r}'s drawing: {why_box}")
    return [f'{head} clip-path="url(#{pid}.clip)">'
            f'<clipPath id="{pid}.clip"><rect x="{fmt(x0 + tx)}" y="{fmt(y0 + ty)}" width="{fmt(w)}" '
            f'height="{fmt(h)}"/></clipPath>{PC.prune(drawn[of][1], of, parts, names)}</g>']


def _image_panel(pid: str, src: Path, x: float, y: float, place: dict) -> str:
    w, h = place["w"] * PT_PER_MM, place["h"] * PT_PER_MM
    if src.suffix.lower() == ".svg":
        attrs, inner = _namespaced(src.read_bytes(), pid)
        vb = _viewbox(attrs)
        size = _svg_size_pt(attrs)
        if vb is None and size is not None:
            vb = (0.0, 0.0, size[0], size[1])
        if vb is None:
            vb = (0.0, 0.0, w, h)
        s = min(w / vb[2], h / vb[3]) if vb[2] and vb[3] else 1.0
        tx = x - vb[0] * s + (w - vb[2] * s) / 2
        ty = y - vb[1] * s + (h - vb[3] * s) / 2
        return (f'<g id="{pid}" data-idofig-panel="{pid}" data-idofig-image="svg" '
                f'transform="translate({fmt(tx)} {fmt(ty)}) scale({fmt(s, 6)})">{inner}</g>')
    mime = MIME.get(src.suffix.lower(), "application/octet-stream")
    data = base64.b64encode(src.read_bytes()).decode("ascii")
    return (f'<image id="{pid}" data-idofig-panel="{pid}" data-idofig-image="raster" x="{fmt(x)}" y="{fmt(y)}" '
            f'width="{fmt(w)}" height="{fmt(h)}" preserveAspectRatio="xMidYMid meet" '
            f'xlink:href="data:{mime};base64,{data}"/>')
