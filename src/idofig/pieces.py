"""A piece (0.17.0): one named part of another panel's drawing, cut from that panel's manifest.

Standard library only (compose imports it, rule 7). Everything here is derived from a manifest at
every compose and stored nowhere: what belongs to a part, the region a piece shows, and the parts
`explode` makes pieces of.
"""

from __future__ import annotations

import re
from functools import lru_cache
from html import escape

from .units import PT_PER_MM

PAD_MM = 0.5  # a piece's default margin round its part's ink: an antialiased edge, a stroke's half-width
MAX_PAD_MM = 20.0


# Ids compose gives what it draws for a panel ``<id>`` (SPEC.md, *Pieces*): a panel or piece id
# ending so could equal one of another panel's — a part named ``drawing`` of source ``grid`` made
# piece ``grid.drawing``, the id of grid's own drawing, and every ``<use>`` of it drew the wrong
# element. ``annotations`` and ``figure.background`` are figure.svg's own.
RESERVED_SUFFIXES = (".drawing", ".clip", ".trim", ".letter")
RESERVED_IDS = ("annotations", "figure.background")


def reserved(pid: str) -> bool:
    """Whether ``pid`` is an id compose gives something else in figure.svg."""
    return pid in RESERVED_IDS or pid.endswith(RESERVED_SUFFIXES)


def _parent(parts: dict, p: dict) -> str | None:
    """A part's parent when the manifest has it: a parent no part has is none (a part whose parent
    was not in the manifest was in no piece, and its ink showed only under a neighbour's box)."""
    parent = p.get("parent")
    return parent if parent in parts else None


def members(parts: dict, part: str, inside: dict | None = None) -> set[str]:
    """``part`` and every part that belongs to it: whose ``parent`` chain reaches it, that a group
    in it lists, or — for a part with no parent — whose group the drawing nests in its group
    (``inside``, from `nesting`), else whose name is under it (``<part>.…``). The name counts because
    a part a script names itself (``idf.name(im, "map-3.field")``) has no parent even when it is drawn
    in that axes: by parents alone, an exploded grid of maps lost every map image. The drawing counts
    because a parentless part drawn in an axes (an ``ax.annotate`` text given a gid) is drawn by that
    axes' group: a piece of its own drew it a second time. A parent outranks both, so no part belongs
    to two top-level parts (``left.x`` drawn in ``right`` is ``right``'s)."""
    inside = inside or {}
    out = {part}
    prefix = part + "."
    listed = {m: g for g, p in parts.items() for m in p.get("members") or ()}
    grew = True
    while grew:  # until no part joins: a chain is a few levels deep
        grew = False
        for n, p in parts.items():
            if n in out:
                continue
            parent = _parent(parts, p) or inside.get(n)
            if (parent in out if parent else n.startswith(prefix)) or listed.get(n) in out:
                out.add(n)
                grew = True
    return out


def region(manifest: dict, of: str, part: str, pad_mm: float = PAD_MM, inside: dict | None = None
           ) -> tuple[tuple[float, float, float, float], tuple[float, float]] | str:
    """What a piece of ``part`` shows, in the manifest's points (a trimmed panel's measured from its
    crop's corner): ``(x0, y0, x1, y1)``, the union of every drawn member's box, ``pad_mm`` out on
    each side as far as the panel's frame; and that union's own top-left, the corner a piece's
    ``place`` puts. A reason, when the part no longer resolves."""
    parts = manifest.get("parts", {})
    if part not in parts:
        return f"part {part!r} is not in panel {of!r} any more"
    boxes = [parts[n]["bbox"] for n in members(parts, part, inside) if parts[n].get("bbox")]
    if not boxes:
        return f"part {part!r} of panel {of!r} is not drawn"
    pad = pad_mm * PT_PER_MM
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    # The margin stops at the panel's frame (ink past it is kept): padded past it, a part touching
    # the panel's edge grew the exploded figure by the margin, white the panel never had.
    frame = manifest.get("trim") or manifest.get("size") or {}
    w, h = frame.get("w_pt", float("inf")), frame.get("h_pt", float("inf"))
    return ((round(min(x0, max(x0 - pad, 0.0)), 3), round(min(y0, max(y0 - pad, 0.0)), 3),
             round(max(x1, min(x1 + pad, w)), 3), round(max(y1, min(y1 + pad, h)), 3)),
            (round(x0, 3), round(y0, 3)))


def explode_parts(manifest: dict, svg: str | None = None) -> list[str]:
    """The parts ``explode`` makes a piece of: every drawn part with no parent (each top-level axes,
    a colorbar, a figure-level legend, text or line; a parent the manifest lacks is none), less the
    figure's background and any part that already belongs to another of them. Every drawn part but
    the background belongs to exactly one of them (`unowned` is empty), so the exploded figure looks
    as it did. In the order ``svg`` (the panel's drawing) draws them, which is the order they stack
    in: in the manifest's, a figure legend drawn over an axes went under that axes' background."""
    parts = manifest.get("parts", {})
    inside = nesting(svg, "", parts) if svg is not None else {}
    tops = [n for n, p in parts.items() if not _parent(parts, p) and n not in inside
            and p.get("role") != "background" and not isinstance(region(manifest, "", n, 0, inside), str)]
    owned: set[str] = set()
    for t in tops:
        owned |= members(parts, t, inside) - {t}
    tops = [t for t in tops if t not in owned]
    if svg is not None:
        at = {n: i for i, n in enumerate(_ID.findall(svg))}
        pos = {t: min((at[m] for m in members(parts, t, inside) if m in at), default=len(at)) for t in tops}
        tops.sort(key=pos.__getitem__)  # stable: a part with no group keeps its manifest place
    return tops


def unowned(manifest: dict, tops: list[str], inside: dict | None = None) -> list[str]:
    """The drawn parts (but the figure's background) in none of ``tops``, or in more than one."""
    parts = manifest.get("parts", {})
    count = {n: 0 for n, p in parts.items() if p.get("bbox") and not (p.get("role") == "background"
                                                                      and not _parent(parts, p))}
    for t in tops:
        for m in members(parts, t, inside):
            if m in count:
                count[m] += 1
    return sorted(n for n, k in count.items() if k != 1)


def piece_id(source: str, part: str, taken) -> str:
    """``<source>.<part>`` made a valid id (``[a-z0-9._-]``, no ``..``), suffixed ``-2``… when taken
    or reserved (a part named ``drawing`` or ``letter``)."""
    slug = re.sub(r"\.{2,}", ".", re.sub(r"[^a-z0-9._-]+", "-", part.lower())).strip(".-") or "part"
    base, n = f"{source}.{slug}", 2
    out = base
    while out in taken or reserved(out):
        out, n = f"{base}-{n}", n + 1
    return out


# ----------------------------------------------------------------------------- cutting by group

_ID = re.compile(r'\bid="([^"]+)"')
_TAG = re.compile(r"<(/?)([A-Za-z][\w:.-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*?)(/?)>")
_CARRY = re.compile(r'\b(transform|clip-path|style|opacity|mask|filter)="([^"]*)"')
_UNDRAWN = frozenset({"defs", "clipPath", "mask", "pattern", "marker", "symbol", "linearGradient",
                      "radialGradient", "filter"})


@lru_cache(maxsize=64)  # keyed by the namespaced markup itself: compose's cache hands back the same str
def groups(inner: str) -> dict[str, tuple[int, tuple[tuple[str | None, str], ...]] | None]:
    """Every id'd element of a panel's markup: ``(its index in drawing order, its ancestors from the
    outermost as (id, the attributes that change how it draws: transform, clip-path, style, …))``,
    or None when it is never drawn where it stands (inside ``<defs>``, a ``<clipPath>`` …)."""
    out: dict = {}
    stack: list[tuple[str, str | None, str, bool]] = []  # (tag, id, carried attributes, undrawn)
    for m in _TAG.finditer(inner):
        close, tag, attrs, empty = m.groups()
        if close:
            while stack and stack.pop()[0] != tag:  # well-formed: one pop
                pass
            continue
        idm = _ID.search(attrs)
        undrawn = tag in _UNDRAWN or (bool(stack) and stack[-1][3])
        if idm:
            out[idm.group(1)] = None if undrawn else (
                len(out), tuple((i, c) for _, i, c, _ in stack))
        if not empty:
            carry = " ".join(f'{k}="{v}"' for k, v in _CARRY.findall(attrs))
            stack.append((tag, idm.group(1) if idm else None, carry, undrawn))
    return out


def nesting(markup: str, prefix: str, parts: dict) -> dict[str, str]:
    """{part: the innermost other part whose group contains its group} in a panel's drawing (ids
    ``<prefix>::<part>``, or bare with ``prefix`` empty)."""
    pre = f"{prefix}::" if prefix else ""
    index, out = groups(markup), {}
    for n in parts:
        v = index.get(pre + n)
        for a, _ in reversed(v[1] if v else ()):
            if a and a.startswith(pre) and a[len(pre):] in parts:
                out[n] = a[len(pre):]
                break
    return out


def cut(inner: str, prefix: str, parts: dict, names: set[str]) -> str | None:
    """A piece's own ink (0.19.0): a ``<use>`` of each of its parts' groups in ``inner`` (a panel's
    markup, ids ``<prefix>::<part>``) that no other of them contains, in drawing order, each inside
    the transforms, clips and styles its ancestors draw it with — so the piece shows its parts and
    nothing else. None when a drawn part of ``names`` has no group of its own and is in none of the
    others' (then only a rectangle of the drawing can show it)."""
    index = groups(inner)
    have = {n: index[f"{prefix}::{n}"] for n in names if index.get(f"{prefix}::{n}")}
    ids = {f"{prefix}::{n}" for n in have}
    top = sorted((v[0], n, v[1]) for n, v in have.items() if not any(a in ids for a, _ in v[1]))

    def shown(n: str, seen: frozenset = frozenset()) -> bool:
        p = parts.get(n, {})
        if n in have:
            return True
        parent = _parent(parts, p)
        listed = p.get("members") or ()
        return ((parent in names and parent not in seen and shown(parent, seen | {n}))
                or (bool(listed) and all(m in names and m not in seen and shown(m, seen | {n}) for m in listed)))

    if not top or not all(shown(n) for n in names if parts.get(n, {}).get("bbox")):
        return None
    out = []
    for _, n, ancestors in top:
        carried = [c for _, c in ancestors if c]
        out.append("".join(f"<g {c}>" for c in carried) + f'<use xlink:href="#{escape(prefix)}::{escape(n)}"/>'
                   + "</g>" * len(carried))
    return "".join(out)
