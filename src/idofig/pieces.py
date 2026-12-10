"""A piece (0.17.0): one named part of another panel's drawing, cut from that panel's manifest.

Standard library only (compose imports it, rule 7). Everything here is derived from a manifest at
every compose and stored nowhere: what belongs to a part, the region a piece shows, and the parts
`explode` makes pieces of.
"""

from __future__ import annotations

import re

from .units import PT_PER_MM

PAD_MM = 0.5  # a piece's default margin round its part's ink: an antialiased edge, a stroke's half-width
MAX_PAD_MM = 20.0


def members(parts: dict, part: str) -> set[str]:
    """``part`` and every part that belongs to it: whose ``parent`` chain reaches it, that a group
    in it lists, or whose name is under it (``<part>.…``). The name counts because a part a script
    names itself (``idf.name(im, "map-3.field")``) has no parent even when it is drawn in that axes:
    by parents alone, an exploded grid of maps lost every map image."""
    out = {part}
    prefix = part + "."
    listed = {m: g for g, p in parts.items() for m in p.get("members") or ()}
    grew = True
    while grew:  # until no part joins: a chain is a few levels deep
        grew = False
        for n, p in parts.items():
            if n in out:
                continue
            if n.startswith(prefix) or p.get("parent") in out or listed.get(n) in out:
                out.add(n)
                grew = True
    return out


def region(manifest: dict, of: str, part: str, pad_mm: float = PAD_MM
           ) -> tuple[tuple[float, float, float, float], tuple[float, float]] | str:
    """What a piece of ``part`` shows, in the manifest's points (a trimmed panel's measured from its
    crop's corner): ``(x0, y0, x1, y1)``, the union of every drawn member's box, ``pad_mm`` out on
    each side as far as the panel's frame; and that union's own top-left, the corner a piece's
    ``place`` puts. A reason, when the part no longer resolves."""
    parts = manifest.get("parts", {})
    if part not in parts:
        return f"part {part!r} is not in panel {of!r} any more"
    boxes = [parts[n]["bbox"] for n in members(parts, part) if parts[n].get("bbox")]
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


def explode_parts(manifest: dict) -> list[str]:
    """The parts ``explode`` makes a piece of, in the manifest's order: every drawn part with no
    parent (each top-level axes, a colorbar, a figure-level legend, text or line), less the figure's
    background and any part that already belongs to another of them. Everything a reader sees is in
    one of them, so the exploded figure looks as it did."""
    parts = manifest.get("parts", {})
    tops = [n for n, p in parts.items()
            if not p.get("parent") and p.get("role") != "background" and not isinstance(region(manifest, "", n), str)]
    owned: set[str] = set()
    for t in tops:
        owned |= members(parts, t) - {t}
    return [t for t in tops if t not in owned]


def piece_id(source: str, part: str, taken) -> str:
    """``<source>.<part>`` made a valid id (``[a-z0-9._-]``, no ``..``), suffixed ``-2``… when taken."""
    slug = re.sub(r"\.{2,}", ".", re.sub(r"[^a-z0-9._-]+", "-", part.lower())).strip(".-") or "part"
    base, n = f"{source}.{slug}", 2
    out = base
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    return out
