"""The editability advisory (0.27.0): what in a panel a canvas cannot refine by name, read from its
manifest alone, each finding with the one-line fix in the producer (docs/producers.md, *Build for
the canvas*). Advisory: it never fails a build, nor ``check`` on its own. Standard library only, so
``status`` and the server stay fast.

Only what a manifest states exactly is found; a construction it cannot tell apart from a good one
(a legend made from one of several series, a key drawn by hand on a data axes) is left to the guide.
"""

from __future__ import annotations

DATA_KINDS = ("line", "patch", "collection", "image")
# What a collection draws without being a data series a producer chose the colours of.
_NOT_DATA = {"mesh", "colorbar-solids", "colorbar-dividers"}


def _plural(n: int, word: str) -> str:
    if n == 1:
        return f"{n} {word}"
    return f"{n} {word[:-1]}ies" if word.endswith("y") else f"{n} {word}{'es' if word.endswith('ch') else 's'}"


def _drawn(part: dict) -> bool:
    return bool(part.get("bbox") or part.get("frame"))


def editability(manifest: dict) -> list[dict]:
    """The findings for one panel's manifest: ``{code, part, text}``, ``part`` the part (or axes)
    an editor selects, ``text`` what is wrong and the fix. Codes: ``positional-marks``,
    ``per-mark-colours``, ``colorbar-follows-nothing``, ``legend-proxies``, ``picture-with-colorbar``."""
    parts: dict = manifest.get("parts", {})
    out: list[dict] = []

    # E1: data drawn as unnamed single artists, by axes, so 23 bars are one finding, and an unlabelled
    # errorbar (a line and a collection) one too, not one per kind with the same part and code.
    positional: dict[str, list[str]] = {}
    for name, p in parts.items():
        if (p.get("kind") in DATA_KINDS and p.get("role") == p.get("kind") and p.get("stability") == "positional"
                and not p.get("group") and _drawn(p)):
            positional.setdefault(p.get("parent") or "the figure", []).append(name)
    for where, names in positional.items():
        kinds: dict[str, int] = {}
        for n in names:
            kinds[parts[n]["kind"]] = kinds.get(parts[n]["kind"], 0) + 1
        what = " and ".join(_plural(c, k) for k, c in kinds.items())
        out.append({"code": "positional-marks", "part": names[0] if where == "the figure" else where,
                    "text": f"{what} in {where} named by drawing order ({names[0]}"
                            f"{f' … {names[-1]}' if len(names) > 1 else ''}): draw each series as one artist with "
                            "label= (or gid=), never one mark at a time; a boxplot's or violinplot's artists: "
                            "a gid on each (a.set_gid(f\"ctrl-{key}-{i}\")), restyled together by \"ctrl-*\""})

    # E2: one collection carrying many colours, none of them a colormap's.
    for name, p in parts.items():
        props = p.get("props") or {}
        if (p.get("kind") == "collection" and not p.get("group") and p.get("role") not in _NOT_DATA
                and "cmap" not in props and None in (props.get("facecolor", "none"), props.get("edgecolor", "none"))
                and _drawn(p)):
            out.append({"code": "per-mark-colours", "part": name,
                        "text": f"{name} gives each mark its own colour, so no colour of it can be changed: draw one "
                                "artist per colour group (label= each), or map values with c=/array + cmap= and norm"})

    # E3: a colorbar of a ScalarMappable drawn nowhere ("follows" is recorded from 0.27.0).
    for name, p in parts.items():
        if p.get("role") == "colorbar" and "follows" in p and p["follows"] is None:
            out.append({"code": "colorbar-follows-nothing", "part": name,
                        "text": f"{name} is made from a ScalarMappable, so a colormap change to the data never "
                                "reaches it: make it with idf.colorbar(<the drawn image or collection>, name=…)"})

    # E4: legend keys made from proxies or handle tuples ("proxy" is recorded from 0.27.0).
    for name, p in parts.items():
        entries = (p.get("script") or {}).get("entries", []) if p.get("kind") == "legend" else []
        proxies = [e["label"] for e in entries if e.get("proxy")]
        if proxies:
            out.append({"code": "legend-proxies", "part": name,
                        "text": f"{name}: keys made from a proxy or a handle tuple ({', '.join(proxies[:4])}"
                                f"{', …' if len(proxies) > 4 else ''}) follow no series a restyle reaches: label the "
                                "drawn series and call legend() with no handles"})

    # E5: a colorbar that follows nothing (E3) in a panel whose only images are pictures — the bar was
    # presumably meant for the picture, whose pixels no colormap reaches. A colorbar that follows a drawn
    # mappable describes that mappable; a picture beside it (a montage, a render) is fine (0.30.0).
    loose = [n for n, p in parts.items() if p.get("role") == "colorbar" and "follows" in p and p["follows"] is None]
    mapped = any("cmap" in (p.get("props") or {}) for p in parts.values()
                 if p.get("role") not in ("colorbar-solids", "colorbar"))
    if loose and not mapped:
        for name, p in parts.items():
            if p.get("kind") == "image" and not p.get("group") and "cmap" not in (p.get("props") or {}) and _drawn(p):
                out.append({"code": "picture-with-colorbar", "part": name,
                            "text": f"{name} is a picture (RGB pixels) and {loose[0]} follows nothing drawn: no "
                                    "colormap change reaches either; draw the values with neuro.surface/idf.mesh "
                                    "(values + cmap) or imshow of the values, and idf.colorbar that"})
    return out
