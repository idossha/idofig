"""A piece (0.17.0): one named part of another panel's drawing, cut from that panel's manifest.

Standard library only (compose imports it, rule 7). Everything here is derived from a manifest at
every compose and stored nowhere: what belongs to a part, the region a piece shows, and the parts
`explode` makes pieces of.
"""

from __future__ import annotations

import re
from functools import lru_cache
from html import escape, unescape

from .units import PT_PER_MM

PAD_MM = 0.5  # a piece's default margin round its part's ink: an antialiased edge, a stroke's half-width
MAX_PAD_MM = 20.0
# The first render (0.14.0) whose drawing gives every drawn artist a part — figure-level text, an
# annotation's arrow, an inset axes — so a piece cut by part groups leaves no ink out. Drawn under an
# older one, those were in no part's group and no piece printed them.
FIRST_CUT_RENDER = 7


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


def _ground(parts: dict, n: str) -> bool:
    """The figure's own background: never a piece, and nobody's owner (a part drawn in its group is
    the figure's, as if it had no owner)."""
    p = parts.get(n) or {}
    return p.get("role") == "background" and not _parent(parts, p)


def owners(parts: dict, inside: dict | None = None) -> dict[str, str | None]:
    """{part: the one part it belongs to, or None at the top} (0.21.0). A part with a group of its
    own in the drawing (a key of ``inside``, from `nesting`) belongs to the innermost part whose
    group holds that group, and is at the top when none does — whatever its ``parent``, list or name
    say, because a ``<use>`` of the holding group prints it: by the manifest, a part parented to one
    axes but drawn in another's group was printed by both pieces, and a ``fig.legend`` named
    ``main.legend`` (drawn last, outside ``main``) went with ``main`` and under later axes. A part
    with no group of its own belongs to its ``parent``, else to a part that lists it in ``members``,
    else to the longest part its name continues (``map-3.field`` → ``map-3``). One owner each, so no
    part is in two pieces (0.19 joined a part listed by one part and nested in another to both)."""
    inside = inside or {}
    listed = {m: g for g, p in parts.items() for m in p.get("members") or () if m != g}
    out: dict[str, str | None] = {}
    for n, p in parts.items():
        if n in inside:
            o = inside[n]
        else:
            o = _parent(parts, p) or listed.get(n)
            stem = n
            while o is None and "." in stem:
                stem = stem.rsplit(".", 1)[0]
                o = stem if stem in parts else None
        out[n] = None if o is None or o == n or _ground(parts, o) else o
    return out


def _chain(own: dict, n: str) -> list[str] | None:
    """``n`` and its owners up to the top; None when they loop (a hand-made manifest)."""
    out = [n]
    while (o := own.get(out[-1])) is not None:
        if o in out:
            return None
        out.append(o)
    return out


def members(parts: dict, part: str, inside: dict | None = None) -> set[str]:
    """``part`` and every part that belongs to it (`owners`, all the way up), and — for a part that
    lists others (``main.xtick.*``) — those it lists, with theirs. What a piece of ``part`` prints,
    and what the checks read for it."""
    own = owners(parts, inside)
    heads = {part} | {m for m in (parts.get(part) or {}).get("members") or () if m in parts}
    return {n for n in parts if (c := _chain(own, n)) and heads.intersection(c)} | {part}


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


def _inked(parts: dict, n: str) -> bool:
    """A drawn part with ink of its own: not the figure's background, not a part that only lists
    others (``main.xtick.*``: its box is its members'), not an empty text (an arrow-only
    ``ax.annotate("", …)``: its box is its arrow's, which its axes' group draws — as a piece of its
    own it was a rectangle over the arrow)."""
    p = parts[n]
    empty = p.get("kind") == "text" and (p.get("props") or {}).get("text") == ""
    return bool(p.get("bbox")) and not p.get("group") and not empty and not _ground(parts, n)


def explode_parts(manifest: dict, svg: str | None = None) -> list[str]:
    """The parts ``explode`` makes a piece of: the top (`owners`) of every drawn part, so each drawn
    part is in exactly one piece and the exploded figure looks as it did. In the order ``svg`` (the
    panel's drawing) draws them, which is the order they stack in: in the manifest's, a figure legend
    drawn over an axes went under that axes' background. Refused, naming them, when a drawn part
    is in no piece or in two (`unowned`): explode never loses ink silently."""
    parts = manifest.get("parts", {})
    inside = nesting(svg, "", parts) if svg is not None else {}
    own = owners(parts, inside)
    tops = list(dict.fromkeys(c[-1] for n in parts if _inked(parts, n) and (c := _chain(own, n))))
    if bad := unowned(manifest, tops, inside):
        raise ValueError(f"part{'s' if len(bad) > 1 else ''} {', '.join(map(repr, bad))} would be in no piece or in "
                         "two (its owners loop, or it lists parts drawn elsewhere)")
    if svg is not None:
        at = {n: v[0] for n, v in groups(svg).items() if v}
        pos = {t: min((at[m] for m in members(parts, t, inside) if m in at), default=len(at)) for t in tops}
        tops.sort(key=pos.__getitem__)  # stable: a part with no group keeps its manifest place
    return tops


def unowned(manifest: dict, tops: list[str], inside: dict | None = None) -> list[str]:
    """The drawn parts with ink of their own (`_inked`) in none of ``tops``, or in more than one."""
    parts = manifest.get("parts", {})
    count = {n: 0 for n in parts if _inked(parts, n)}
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

# An attribute, either quotes; the name is the whole name, so ``data-style=`` is never ``style=``.
_ATTR = re.compile(r"""([^\s=/<>"']+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_TAG = re.compile(r"<(/?)([A-Za-z][\w:.-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*?)(/?)>")
_UNDRAWN = frozenset({"defs", "clipPath", "mask", "pattern", "marker", "symbol", "linearGradient",
                      "radialGradient", "filter"})


def _attrs(text: str) -> list[tuple[str, str]]:
    """A tag's attributes as (name, value as written, for double quotes)."""
    return [(m[1], m[2] if m[2] is not None else m[3].replace('"', "&quot;")) for m in _ATTR.finditer(text)]


def _carry(attrs: list[tuple[str, str]]) -> str:
    """What an ancestor group draws its content with, re-emitted on a wrapper: every attribute but
    its id and data. A ``<use>`` inherits from where it stands, not from the referenced element's
    ancestors, so a fill, stroke, font or visibility set on an ancestor as an attribute is lost
    unless carried; 0.19 carried six names (transform, clip-path, style, opacity, mask, filter)."""
    return " ".join(f'{k}="{v}"' for k, v in attrs if k != "id" and not k.startswith("data-"))


@lru_cache(maxsize=64)  # keyed by the namespaced markup itself: compose's cache hands back the same str
def groups(inner: str) -> dict[str, tuple[int, tuple[tuple[int, str | None, str], ...]] | None]:
    """Every id'd element of a panel's markup, by its id unescaped: ``(its index in drawing order,
    its ancestors from the outermost as (where it starts, its id, what it draws its content with —
    `_carry`))``, or None when it is never drawn where it stands (inside ``<defs>``, a
    ``<clipPath>`` …)."""
    out: dict = {}
    stack: list[tuple[str, int, str | None, str, bool]] = []  # (tag, start, id, carried, undrawn)
    for m in _TAG.finditer(inner):
        close, tag, text, empty = m.groups()
        if close:
            while stack and stack.pop()[0] != tag:  # well-formed: one pop
                pass
            continue
        attrs = _attrs(text)
        eid = next((unescape(v) for k, v in attrs if k == "id"), None)
        undrawn = tag in _UNDRAWN or (bool(stack) and stack[-1][4])
        if eid is not None:
            out[eid] = None if undrawn else (len(out), tuple((s, i, c) for _, s, i, c, _ in stack))
        if not empty:
            stack.append((tag, m.start(), eid, _carry(attrs), undrawn))
    return out


def nesting(markup: str, prefix: str, parts: dict) -> dict[str, str | None]:
    """{part: the innermost other part whose group holds its group, or None} for every part with a
    drawn group of its own in a panel's drawing (ids ``<prefix>::<part>``, or bare with ``prefix``
    empty); a part with none is not a key."""
    pre = f"{prefix}::" if prefix else ""
    index, out = groups(markup), {}
    for n in parts:
        v = index.get(pre + n)
        if not v:
            continue
        out[n] = next((a[len(pre):] for _, a, _ in reversed(v[1])
                       if a and a.startswith(pre) and a[len(pre):] in parts), None)
    return out


def referable(eid: str) -> bool:
    """Whether a ``<use>`` can name ``eid`` the same way in every renderer: written as it is (one
    encoding, html-escaped), an id holding ``#``, ``%`` or a space is not — rsvg reads ``#a%20b`` as
    the id ``a%20b`` and a browser as ``a b``, and ``#`` ends the fragment in both."""
    return not any(c in "#%" or c.isspace() or not c.isprintable() for c in eid)


def href(eid: str) -> str:
    """The ``xlink:href`` value naming element ``eid`` (`referable` ids only)."""
    return "#" + escape(eid)


def cut(inner: str, prefix: str, parts: dict, names: set[str]) -> tuple[str | None, str | None]:
    """A piece's own ink (0.19.0): a ``<use>`` of each of its parts' groups in ``inner`` (a panel's
    markup, ids ``<prefix>::<part>``) that no other of them holds, in drawing order, inside what its
    ancestors draw it with (`_carry`) — each ancestor once for all the ``<use>``s under it, so a
    translucent group over two of them composites them together, as the whole panel did, not each
    alone (0.21.0). ``(markup, None)``, or ``(None, why)`` when only a rectangle of the drawing can
    show the piece: a drawn part of ``names`` has no group of its own and is in none of the others',
    or its group's id cannot be referenced (`referable`)."""
    index = groups(inner)
    have = {n: index[f"{prefix}::{n}"] for n in names if index.get(f"{prefix}::{n}")}
    ids = {f"{prefix}::{n}" for n in have}
    top = sorted((v[0], n, v[1]) for n, v in have.items() if not any(a in ids for _, a, _ in v[1]))
    own = owners(parts, {n: None for n in have})  # a part with no group: its parent, list or name

    def shown(n: str, seen: frozenset = frozenset()) -> bool:
        if n in have:
            return True
        o, listed = own.get(n), (parts.get(n) or {}).get("members") or ()
        return ((o in names and o not in seen and shown(o, seen | {n}))
                or (bool(listed) and all(m in names and m not in seen and shown(m, seen | {n}) for m in listed)))

    lost = sorted(n for n in names if (parts.get(n) or {}).get("bbox") and not shown(n))
    if lost:
        return None, f"part {lost[0]!r} has no group of its own in the drawing"
    if not top:
        return None, "none of its parts has a group in the drawing"
    if bad := [n for _, n, _ in top if not referable(f"{prefix}::{n}")]:
        return None, f"part {bad[0]!r} has an id no renderer can be relied on to reference (a #, % or space): rename it"
    out: list[str] = []
    opened: list[int] = []  # the ancestors whose wrapper is open, by where they start in the markup
    for _, n, ancestors in top:
        chain = [(s, c) for s, _, c in ancestors if c]
        i = 0
        while i < len(opened) and i < len(chain) and opened[i] == chain[i][0]:
            i += 1
        out.append("</g>" * (len(opened) - i))
        del opened[i:]
        for s, c in chain[i:]:
            out.append(f"<g {c}>")
            opened.append(s)
        out.append(f'<use xlink:href="{href(f"{prefix}::{n}")}"/>')
    out.append("</g>" * len(opened))
    return "".join(out), None


_INK = frozenset({"path", "text", "image", "rect", "circle", "ellipse", "line", "polyline", "polygon", "use"})


def prune(inner: str, prefix: str, parts: dict, names: set[str]) -> str:
    """A rectangle-cut piece's copy of the drawing (0.21.0): ``inner`` without the drawn group of any
    part not in ``names``, without ink in no part's group unless a part of ``names`` is drawn with no
    group (that ink may be its), and with no ids (the drawing itself is in the figure, which its
    clips and references still name). 0.19 ``<use>``d the whole drawing, so the rectangle also
    printed the ink of every part-cut neighbour under it a second time."""
    index = groups(inner)
    loose = any((parts.get(n) or {}).get("bbox") and not index.get(f"{prefix}::{n}") for n in names)
    # Where a group of ``names`` starts inside another part's group (a legend drawn in its axes' group):
    # that holder is kept, its own ink and other parts dropped, or the piece printed nothing (0.23.0).
    holds = {s for n in names if (v := index.get(f"{prefix}::{n}")) for s, _, _ in v[1]}
    out: list[str] = []
    skip, pos = 0, 0  # open elements of a skipped element; where the markup not yet copied starts
    stack: list[tuple[bool, bool]] = []  # per open element: (undrawn, in a group of names)
    for m in _TAG.finditer(inner):
        close, tag, text, empty = m.groups()
        if not skip:
            out.append(inner[pos:m.start()])
        pos = m.end()
        if close:
            if stack:
                stack.pop()
            if skip:
                skip -= 1
                continue
            out.append(m.group(0))
            continue
        attrs = _attrs(text)
        eid = next((unescape(v) for k, v in attrs if k == "id"), None)
        name = eid[len(prefix) + 2:] if eid and eid.startswith(f"{prefix}::") else None
        up = stack[-1] if stack else (False, False)
        undrawn, mine = tag in _UNDRAWN or up[0], up[1] or name in names
        if not empty:
            stack.append((undrawn, mine))
        if skip:
            skip += not empty
            continue
        if not undrawn and ((name in parts and name not in names and m.start() not in holds)
                            or (not loose and not mine and tag in _INK)):
            skip = int(not empty)
            continue
        kept = " ".join(f'{k}="{v}"' for k, v in attrs if k != "id")
        out.append(f"<{tag}{' ' + kept if kept else ''}{'/' if empty else ''}>")
    if not skip:
        out.append(inner[pos:])
    return "".join(out)
