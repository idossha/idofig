"""figure.json (schema 2–6) and style.json (schema 1 or 2): validation, loading, and edits.

Both files are sources of truth that people, agents and the canvas edit. Every write
re-reads the file from disk, applies the change to that fresh copy, validates the
result and writes atomically, because someone else may have edited it since.

figure.json keys idofig owns: ``schema id width height journal letters producers panels
annotations``. Any other top-level key (``caption``, ``namespace``, ``label`` ...) belongs
to the application that embeds idofig and is preserved untouched.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Callable

from . import pieces as PC
from .errors import NotJSONError, SpecError
from .fsutil import loads, read_json, write_json
from .project import ID_RE
from .props import _num as _num_check
from .props import SCHEMA_3_PROPS, VERTICES, is_color, is_finite_number, ratios_problem, vertices_problem
from .units import PT_PER_MM

FIGURE_SCHEMA = 2  # a new figure's; see figure_schema
STYLE_SCHEMA = 1  # a new style's; see style_schema
OWNED_KEYS = {"schema", "id", "width", "height", "journal", "letters", "producers", "panels", "annotations",
              "fit_margin_mm"}
# style.json's panel-wide keys (0.4): the layout engine's spacing, and the crop to the drawn ink;
# a grid's column and row ratios (0.18.0).
LAYOUT_KEYS = ("hspace_mm", "wspace_mm", "pad_mm", "width_ratios", "height_ratios")
RATIO_KEYS = ("width_ratios", "height_ratios")
PANEL_STYLE_KEYS = ("layout", "trim", "trim_mm")
_LAYOUT_MM = _num_check(0, 100, "mm")
_TRIM_MM = _num_check(0, 50, "mm")
_FIT_MM = _num_check(0, 50, "mm")
_PAD_MM = _num_check(0, PC.MAX_PAD_MM, "mm")
ANNOTATION_TYPES = {"text", "arrow", "line", "bracket", "box", "ellipse"}
ANCHOR_POSITIONS = {
    "center", "top", "bottom", "left", "right", "top-left", "top-right", "bottom-left", "bottom-right",
}
PART_NAME_RE = re.compile(r"^[^\s\"'<>&]+$")
LETTER_KEYS = {"show", "case", "weight", "size_pt", "offset_mm", "wrapper", "color"}
MAX_VIA = 64  # an annotation's bend points: a hand-drawn path, not a data series


# ----------------------------------------------------------------------------- helpers


_is_num = is_finite_number  # an int too large for a float is none: 10**400 raised OverflowError here


def _is_pair(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 2 and all(_is_num(x) for x in v)


def _id_ok(v: Any) -> bool:
    return isinstance(v, str) and bool(ID_RE.match(v)) and ".." not in v


def _one_of(v: Any, options: Any) -> bool:
    """``v`` is one of the strings ``options``. With ``in`` alone, ``"weight": ["bold"]`` raised
    "unhashable type", and one such figure.json broke ``workspace`` for the whole project."""
    return isinstance(v, str) and v in options


# How far a letter moves from where the figure-wide rule puts it (mm, each way), as a part does:
# unbounded, [-500, 0] drew a letter off the figure unreported, and 1e308 wrote x="inf".
LETTER_OFFSET_MM = 100


def _is_letter_offset(v: Any) -> bool:
    return _is_pair(v) and all(abs(x) <= LETTER_OFFSET_MM for x in v)


# ----------------------------------------------------------------------------- figure.json


def validate_anchor(a: Any, where: str, panel_ids: set[str]) -> list[str]:
    p: list[str] = []
    if not isinstance(a, dict):
        return [f"{where} must be an object"]
    if "offset" in a:
        if not _is_pair(a["offset"]):
            p.append(f"{where}.offset must be [dx_mm, dy_mm]")
    if "panel" in a:
        # A panel the figure no longer has (removed, moved to another figure) detaches the
        # annotation at compose, kept and reported (0.16.0): refused here, removing a panel that
        # an arrow pointed at was refused whole. A new or edited anchor is still held to the
        # figure's panels (`_check_new_anchors`), so a typo stays loud.
        if not _id_ok(a["panel"]):
            p.append(f"{where}.panel must be a panel id")
        if "part" in a:
            if not isinstance(a["part"], str) or not a["part"]:
                p.append(f"{where}.part must be a part name")
            if not _one_of(a.get("at", "center"), ANCHOR_POSITIONS):
                p.append(f"{where}.at must be one of {sorted(ANCHOR_POSITIONS)}")
        elif "data" in a:
            if not isinstance(a.get("axes"), str):
                p.append(f"{where}.axes (an axes name) is required with data")
            d = a["data"]
            if not (isinstance(d, list) and len(d) == 2 and all(_is_num(x) for x in d)):
                p.append(f"{where}.data must be [x, y] in data units")
        elif "x" in a or "y" in a:
            if not (_is_num(a.get("x")) and _is_num(a.get("y"))):
                p.append(f"{where} needs numeric x and y (mm from the panel's top-left)")
        else:
            p.append(f"{where} with a panel needs part, data or x/y")
    elif not (_is_num(a.get("x")) and _is_num(a.get("y"))):
        p.append(f"{where} needs x and y in mm, or a panel reference")
    return p


def validate_annotation(a: Any, i: int, panel_ids: set[str]) -> list[str]:
    where = f"annotations[{i}]"
    if not isinstance(a, dict):
        return [f"{where} must be an object"]
    p: list[str] = []
    if not _id_ok(a.get("id")):
        p.append(f"{where}.id must be an id (lowercase letters, digits, - _ .)")
    t = a.get("type")
    if not _one_of(t, ANNOTATION_TYPES):
        p.append(f"{where}.type must be one of {sorted(ANNOTATION_TYPES)}")
        return p
    if t == "text":
        p += validate_anchor(a.get("at"), f"{where}.at", panel_ids)
        if not isinstance(a.get("text"), str):
            p.append(f"{where}.text must be text")
        if not _one_of(a.get("align", "start"), {"start", "middle", "end"}):
            p.append(f"{where}.align must be start, middle or end")
    else:
        p += validate_anchor(a.get("from"), f"{where}.from", panel_ids)
        p += validate_anchor(a.get("to"), f"{where}.to", panel_ids)
    if "via" in a:
        # Bend points (0.15.0): the path runs from → via… → to.
        via = a["via"]
        if t not in {"arrow", "line"}:
            p.append(f"{where}.via is only for an arrow or a line")
        elif not isinstance(via, list) or len(via) > MAX_VIA:
            p.append(f"{where}.via must be a list of at most {MAX_VIA} anchors")
        else:
            for j, anchor in enumerate(via):
                p += validate_anchor(anchor, f"{where}.via[{j}]", panel_ids)
    if t in {"arrow", "line"} and not _one_of(a.get("head", "end" if t == "arrow" else "none"),
                                              {"end", "start", "both", "none"}):
        p.append(f"{where}.head must be end, start, both or none")
    if t == "bracket":
        if "label" in a and not isinstance(a["label"], str):
            p.append(f"{where}.label must be text")
        if not _one_of(a.get("side", "above"), {"above", "below"}):
            p.append(f"{where}.side must be above or below")
    style = a.get("style", {})
    if not isinstance(style, dict):
        p.append(f"{where}.style must be an object")
    else:
        for k, v in style.items():
            if k in {"color", "fill"}:
                from .props import is_color

                if not is_color(v):
                    p.append(f"{where}.style.{k} must be a colour")
            elif k in {"width_pt", "size_pt", "gap_mm", "leg_mm", "rotate"}:
                if not _is_num(v):
                    p.append(f"{where}.style.{k} must be a number")
            elif k == "weight":
                if not _one_of(v, {"normal", "bold"}):
                    p.append(f"{where}.style.weight must be normal or bold")
            elif k == "dash":
                if not (isinstance(v, list) and all(_is_num(x) and x >= 0 for x in v)):
                    p.append(f"{where}.style.dash must be a list of lengths in pt")
            else:
                p.append(f"{where}.style.{k} is not an annotation style key")
    return p


def validate_figure(doc: Any, *, expected_id: str | None = None) -> list[str]:
    if not isinstance(doc, dict):
        return ["the file must contain a JSON object"]
    p: list[str] = []
    if doc.get("schema") is None and ("widthPreset" in doc or "namespace" in doc):
        return ["this is a figure.json from SUNA 1.x (no \"schema\": 2). idofig does not convert it: "
                "rebuild the figure with producers (see docs/producers.md); its figure.svg keeps working "
                "in the manuscript until then"]
    # Any schema is read whatever the keys (a 0.3 development build wrote the 0.3 keys under
    # 2, and so does a hand edit); a write gives the file the one it needs (figure_schema), and
    # compose warns about a number lower than it needs until then.
    if doc.get("schema") not in (2, 3, 4, 5, 6):
        p.append(f"schema must be 2, 3, 4, 5 or 6 (found {doc.get('schema')!r})")
    fid = doc.get("id")
    if not _id_ok(fid):
        p.append("id must be a figure id (lowercase letters, digits, - _ .)")
    elif expected_id and fid != expected_id:
        p.append(f"id {fid!r} must equal the directory name {expected_id!r}")
    w = doc.get("width")
    if not isinstance(w, dict) or not (
        ("preset" in w and _one_of(w["preset"], {"single", "onehalf", "double"}) and len(w) == 1)
        or ("mm" in w and _is_num(w["mm"]) and w["mm"] > 0 and len(w) == 1)
    ):
        p.append('width must be {"preset": "single"|"onehalf"|"double"} or {"mm": <number>}')
    if "height" in doc and doc["height"] is not None:
        h = doc["height"]
        if not (isinstance(h, dict) and _is_num(h.get("mm")) and h["mm"] > 0):
            p.append('height must be {"mm": <number>} or absent')
    if "fit_margin_mm" in doc and (why := _FIT_MM(doc["fit_margin_mm"])):
        p.append(f"fit_margin_mm {why}")
    if "journal" in doc and not isinstance(doc["journal"], str):
        p.append("journal must be a journal id or path")
    if "letters" in doc:
        lt = doc["letters"]
        if not isinstance(lt, dict):
            p.append("letters must be an object")
        else:
            # Every key is checked: an unknown one used to pass and do nothing, so a typo such
            # as "offset" for "offset_mm" looked accepted while the letters never moved.
            for k in sorted(set(lt) - LETTER_KEYS):
                p.append(f"letters.{k} is not a letters key (allowed: {', '.join(sorted(LETTER_KEYS))})")
            if "case" in lt and not _one_of(lt["case"], {"lower", "upper"}):
                p.append("letters.case must be lower or upper")
            if "weight" in lt and not _one_of(lt["weight"], {"normal", "bold"}):
                p.append("letters.weight must be normal or bold")
            if "wrapper" in lt and not _one_of(lt["wrapper"], {"none", "parens", "period"}):
                p.append("letters.wrapper must be none, parens or period")
            if "size_pt" in lt and not (_is_num(lt["size_pt"]) and lt["size_pt"] > 0):
                p.append("letters.size_pt must be a positive number")
            if "show" in lt and not isinstance(lt["show"], bool):
                p.append("letters.show must be true or false")
            if "offset_mm" in lt and not _is_letter_offset(lt["offset_mm"]):
                p.append(f"letters.offset_mm must be [dx, dy] in mm, each within ±{LETTER_OFFSET_MM}")
            if "color" in lt and not is_color(lt["color"]):
                p.append("letters.color must be a colour")

    panels = doc.get("panels", [])
    panel_ids: set[str] = set()
    image_panels: set[str] = set()
    draws: dict[str, str] = {}  # panel id → the name its producer's script asks idofig.panels() for
    pieces: dict[str, Any] = {}  # piece id → the panel it shows a part of
    if not isinstance(panels, list):
        p.append("panels must be a list")
        panels = []
    for i, pn in enumerate(panels):
        where = f"panels[{i}]"
        if not isinstance(pn, dict):
            p.append(f"{where} must be an object")
            continue
        pid = pn.get("id")
        if not _id_ok(pid):
            p.append(f"{where}.id must be a panel id (lowercase letters, digits, - _ .)")
        elif pid in panel_ids:
            p.append(f"{where}.id {pid!r} is used twice")
        else:
            panel_ids.add(pid)  # a reserved id is refused only when new: `edited_figure`
        if "letter" in pn and pn["letter"] is not None and not (
            isinstance(pn["letter"], str) and 0 < len(pn["letter"]) <= 3
        ):
            p.append(f"{where}.letter must be a short label such as 'a', or null")
        if "letter_offset_mm" in pn and not _is_letter_offset(pn["letter_offset_mm"]):
            p.append(f"{where}.letter_offset_mm must be [dx, dy] in mm, each within ±{LETTER_OFFSET_MM}")
        place = pn.get("place")
        if "piece" in pn:
            # A piece (0.17.0) is cut from its source's drawing at printed size: its size is its
            # part's, derived at compose and stored nowhere, so its place is a corner only.
            p += _piece_problems(pn, where)
            if _id_ok(pid):
                pieces[pid] = pn["piece"].get("of") if isinstance(pn["piece"], dict) else None
        elif not isinstance(place, dict) or not all(_is_num(place.get(k)) for k in ("x", "y", "w", "h")):
            p.append(f"{where}.place must be {{x, y, w, h}} in mm")
        elif place["w"] <= 0 or place["h"] <= 0:
            p.append(f"{where}.place w and h must be positive")
        if "hidden" in pn:
            if not isinstance(pn["hidden"], bool):
                p.append(f"{where}.hidden must be true or false")
            elif "piece" in pn or "image" in pn:
                p.append(f"{where}.hidden is for a drawn panel that pieces show, not a piece or an image")
        if "image" in pn:
            if not isinstance(pn["image"], str) or not pn["image"]:
                p.append(f"{where}.image must be a project-relative path")
            elif _id_ok(pid):
                image_panels.add(pid)
        if "draws" in pn:
            if not _id_ok(pn["draws"]):
                p.append(f"{where}.draws must be the panel id its script asks for")
            elif "image" in pn:
                p.append(f"{where}.draws is for a drawn panel, not an image panel")
        if _id_ok(pid):
            draws[pid] = pn["draws"] if _id_ok(pn.get("draws")) else pid

    producers = doc.get("producers", [])
    owner: dict[str, str] = {}
    if not isinstance(producers, list):
        p.append("producers must be a list")
        producers = []
    prod_ids: set[str] = set()
    for i, pr in enumerate(producers):
        where = f"producers[{i}]"
        if not isinstance(pr, dict):
            p.append(f"{where} must be an object")
            continue
        prid = pr.get("id")
        if not _id_ok(prid):
            p.append(f"{where}.id must be an id")
        elif prid in prod_ids:
            p.append(f"{where}.id {prid!r} is used twice")
        else:
            prod_ids.add(prid)
        run = pr.get("run")
        if not (isinstance(run, list) and run and all(isinstance(x, str) and x for x in run)):
            p.append(f"{where}.run must be a non-empty list of strings (argv), e.g. [\"python\", \"figures/x/make.py\"]")
        inputs = pr.get("inputs", [])
        if not (isinstance(inputs, list) and all(isinstance(x, str) and x for x in inputs)):
            p.append(f"{where}.inputs must be a list of project-relative paths or globs")
        else:
            for x in inputs:
                if x.startswith("/") or ".." in Path(x).parts:
                    p.append(f"{where}.inputs {x!r} must be inside the project (relative, no '..')")
        outs = pr.get("panels")
        # Empty (0.18.0): every panel of its script removed, kept for its unplaced, inputs, cost and
        # timeout so a panel.add brings one back; a build runs it for nothing never (nothing to save).
        if not (isinstance(outs, list) and all(isinstance(x, str) for x in outs)):
            p.append(f"{where}.panels must list the panel ids this producer draws")
            outs = []
        for x in outs:
            if x not in panel_ids:
                p.append(f"{where}.panels names {x!r}, which is not in panels")
            elif x in image_panels:
                p.append(f"{where}.panels names {x!r}, which is an image panel")
            elif x in pieces:
                p.append(f"{where}.panels names {x!r}, which is a piece (its source's producer draws it)")
            elif x in owner:
                p.append(f"panel {x!r} is drawn by two producers ({owner[x]!r} and {prid!r})")
            else:
                owner[x] = str(prid)
        names: dict[str, str] = {}  # what the script asks for → the panel it is
        for x in outs:
            n = draws.get(x)
            if n is not None and n in names:
                p.append(f"{where}: panels {names[n]!r} and {x!r} both draw {n!r}")
            elif n is not None:
                names[n] = x
        if "unplaced" in pr:
            un = pr["unplaced"]
            if not isinstance(un, dict):
                p.append(f"{where}.unplaced must map a panel id the script draws to its size {{w, h}} in mm")
                un = {}
            for n, size in un.items():
                if not _id_ok(n):
                    p.append(f"{where}.unplaced {n!r} must be a panel id")
                elif n in names:
                    p.append(f"{where}.unplaced {n!r} is also drawn as panel {names[n]!r}")
                if not (isinstance(size, dict) and set(size) == {"w", "h"}
                        and all(_is_num(size[k]) and size[k] > 0 for k in ("w", "h"))):
                    p.append(f"{where}.unplaced[{n!r}] must be {{w, h}} in mm, both positive")
        if not _one_of(pr.get("cost", "cheap"), {"cheap", "expensive"}):
            p.append(f"{where}.cost must be cheap or expensive")
        if "timeout_s" in pr and not (_is_num(pr["timeout_s"]) and pr["timeout_s"] > 0):
            p.append(f"{where}.timeout_s must be a positive number")

    for pid, of in pieces.items():
        # A source the figure no longer has detaches the piece at compose (kept, reported), as an
        # anchor to a removed panel does; a source that is itself a piece or an image is a mistake.
        if of == pid:
            p.append(f"piece {pid!r} shows a part of itself")
        elif of in pieces:
            p.append(f"piece {pid!r} shows a part of {of!r}, which is a piece: cut it from {pieces[of]!r}")
        elif of in image_panels:
            p.append(f"piece {pid!r} shows a part of {of!r}, which is an image panel (it has no parts)")

    anns = doc.get("annotations", [])
    if not isinstance(anns, list):
        p.append("annotations must be a list")
        anns = []
    ann_ids: set[str] = set()
    for i, a in enumerate(anns):
        p += validate_annotation(a, i, panel_ids)
        if isinstance(a, dict) and isinstance(a.get("id"), str):
            if a["id"] in ann_ids:
                p.append(f"annotations[{i}].id {a['id']!r} is used twice")
            ann_ids.add(a["id"])
    return p


def _piece_problems(pn: dict, where: str) -> list[str]:
    p: list[str] = []
    pc = pn["piece"]
    if not isinstance(pc, dict) or not {"of", "part"} <= set(pc) <= {"of", "part", "pad_mm"}:
        return [f"{where}.piece must be {{of, part, pad_mm?}}"]
    if not _id_ok(pc["of"]):
        p.append(f"{where}.piece.of must be a panel id of this figure")
    if not isinstance(pc["part"], str) or not PART_NAME_RE.match(pc["part"]):
        p.append(f"{where}.piece.part must be a part or axes name of that panel")
    if "pad_mm" in pc and (why := _PAD_MM(pc["pad_mm"])):
        p.append(f"{where}.piece.pad_mm {why}")
    place = pn.get("place")
    if not isinstance(place, dict) or set(place) != {"x", "y"} or not all(_is_num(place[k]) for k in ("x", "y")):
        p.append(f"{where}.place must be {{x, y}} in mm: a piece is as large as its part")
    for k in ("image", "draws"):
        if k in pn:
            p.append(f"{where}.{k} is not for a piece")
    return p


def has_pieces(doc: dict, panel_id: str) -> list[str]:
    """The ids of the pieces that show a part of ``panel_id``."""
    return [pn["id"] for pn in doc.get("panels", [])
            if isinstance(pn, dict) and isinstance(pn.get("piece"), dict) and pn["piece"].get("of") == panel_id]


def uses_schema_6(doc: dict) -> bool:
    """A piece or a hidden panel (0.17.0): an idofig older than 0.17 checks no panel key it does not
    know, so it composed a hidden panel whole and drew no piece, calling figure.svg fresh."""
    return any(isinstance(pn, dict) and ("piece" in pn or "hidden" in pn) for pn in doc.get("panels", []))


def uses_schema_5(doc: dict) -> bool:
    """A panel drawn under another name (`draws`) or a producer's `unplaced` panels (0.16.0): an
    idofig older than 0.16 checks neither key, so its producer asked figure.json for a panel it
    has not got and every build of the figure failed."""
    return (any(isinstance(pn, dict) and "draws" in pn for pn in doc.get("panels", []))
            or any(isinstance(pr, dict) and pr.get("unplaced") for pr in doc.get("producers", [])))


def figure_schema(doc: dict) -> int:
    """The schema a figure.json is written with: 3 when it uses a key an idofig older than 0.3
    would ignore without a word (a panel's `letter_offset_mm`, `letters.color`; 0.4's
    `fit_margin_mm`), else 2. Under
    2, two 0.2.2 servers left running redrew five figures' letters at the figure-wide place, in
    black, and called them fresh; 0.2.x refuses a 3. A key like those goes on this list.
    4 (0.15.0) when an annotation has bend points (`via`): 0.3–0.14 check no annotation key they
    do not know and would draw the arrow straight, calling figure.svg fresh; they refuse a 4.
    5 (0.16.0) when a panel has `draws` or a producer `unplaced` (`uses_schema_5`).
    6 (0.17.0) when a panel is a piece or hidden (`uses_schema_6`)."""
    if uses_schema_6(doc):
        return 6
    if uses_schema_5(doc):
        return 5
    if any(isinstance(a, dict) and a.get("via") for a in doc.get("annotations", [])):
        return 4
    uses_3 = ("color" in doc.get("letters", {}) or "fit_margin_mm" in doc
              or any("letter_offset_mm" in pn for pn in doc.get("panels", [])))
    return 3 if uses_3 else 2


def load_figure(path: Path | str, *, expected_id: str | None = None) -> dict:
    path = Path(path)
    try:
        doc = read_json(path)  # not JSON: a SpecError naming the file
    except FileNotFoundError:
        raise SpecError(path, ["file not found"]) from None
    problems = validate_figure(doc, expected_id=expected_id or path.parent.name)
    if problems:
        raise SpecError(path, problems)
    return doc


def new_figure(figure_id: str, *, width: dict | None = None) -> dict:
    return {
        "schema": FIGURE_SCHEMA,
        "id": figure_id,
        "width": width or {"preset": "double"},
        "producers": [],
        "panels": [],
        "annotations": [],
    }


def producer_of(doc: dict, panel_id: str) -> dict | None:
    for pr in doc.get("producers", []):
        if panel_id in pr.get("panels", []):
            return pr
    return None


def panel_entry(doc: dict, panel_id: str) -> dict | None:
    for pn in doc.get("panels", []):
        if pn.get("id") == panel_id:
            return pn
    return None


# ----------------------------------------------------------------------------- edits


def _find(items: list, key: str, where: str) -> dict:
    for it in items:
        if isinstance(it, dict) and it.get("id") == key:
            return it
    raise SpecError("figure.json", [f"{where} {key!r} does not exist"])


def apply_ops(doc: dict, ops: list[dict], width_of: Callable[[dict], float] | None = None,
              built_of: Callable[[str], tuple[dict, str] | None] | None = None,
              notes: list[str] | None = None) -> dict:
    """Apply edit operations to a copy of ``doc``. Validation happens after, on the result.

    ``width_of`` resolves a document's width to millimetres (it needs the journal); with it,
    a ``width`` op scales the layout to the new width (see ``_scale_layout``). ``built_of``
    reads a panel's built manifest and panel.svg (``None``: not built), which ``explode`` cuts its
    pieces from, in the order the drawing stacks them, and ``implode`` compares its pieces with.
    ``notes`` receives what an operation did that its caller did not spell out (what ``implode``
    dropped), for the answer."""
    if not isinstance(ops, list) or not all(isinstance(op, dict) for op in ops):
        raise SpecError("figure.json", ["ops must be a list of objects"])
    try:
        return _apply_ops(doc, ops, width_of, built_of, [] if notes is None else notes)
    except KeyError as exc:
        raise SpecError("figure.json", [f"operation is missing the field {exc.args[0]!r}"]) from None
    except NotJSONError:  # the journal preset a `width` op reads (width_of) names itself, not a bad operation
        raise
    except (TypeError, ValueError, OverflowError) as exc:  # OverflowError: a `place` of 10**400 mm
        raise SpecError("figure.json", [f"bad operation: {exc}"]) from None


# The fields each operation takes. A misspelt field is refused rather than ignored: an edit
# sent as {"op": "annotation.update", "set": …} used to succeed and change nothing, which is
# the silent kind of wrong an agent cannot see.
OP_FIELDS: dict[str, set[str]] = {
    "place": {"panel", "x", "y", "w", "h"},
    "letter": {"panel", "letter", "offset_mm"},
    "panel.add": {"id", "letter", "place", "image", "draws", "producer", "piece"},
    "panel.remove": {"id"},
    "panel.order": {"panel", "to"},
    "producer.set": {"id", "run", "inputs", "panels", "cost", "timeout_s", "unplaced"},
    "producer.remove": {"id"},
    "annotation.add": {"annotation"},
    "annotation.update": {"id", "patch"},
    "annotation.remove": {"id"},
    "annotation.via": {"id", "index", "anchor", "insert"},
    "width": {"preset", "mm", "scale_panels"},
    "height": {"mm"},
    "letters": {"patch"},
    "journal": {"journal"},
    "app.set": {"key", "value"},
    "explode": {"panel"},
    "implode": {"panel", "discard"},
    "hide": {"panel", "hidden"},
    "piece": {"panel", "part", "pad_mm"},
}


def _check_op_fields(op: dict) -> None:
    kind = op.get("op")
    allowed = OP_FIELDS.get(kind)  # type: ignore[arg-type]
    if allowed is None:
        raise SpecError("figure.json", [f"unknown operation {kind!r}"])
    extra = sorted(k for k in op if k != "op" and k not in allowed)
    if extra:
        raise SpecError("figure.json", [
            f"operation {kind!r} does not take {', '.join(repr(k) for k in extra)}; "
            f"it takes {', '.join(sorted(allowed))}"])


def _scale_layout(doc: dict, r: float) -> None:
    """Scale the layout horizontally by ``r``: every panel's x and w, and the x of every
    point anchor (a free point, or a point in a panel). Part and data anchors follow their
    part by themselves. Panels whose width changes are redrawn by the next build."""
    for pn in doc.get("panels", []):
        place = dict(pn.get("place", {}))
        for k in ("x", "w"):
            if k in place:
                place[k] = round(float(place[k]) * r, 3)
        pn["place"] = place
    for pr in doc.get("producers", []):
        # what the script draws and discards scales with what it places: it may lay one out from another
        for size in (pr.get("unplaced") or {}).values():
            if isinstance(size, dict) and _is_num(size.get("w")):
                size["w"] = round(float(size["w"]) * r, 3)
    for a in doc.get("annotations", []):
        for anchor in [a.get(key) for key in ("at", "from", "to")] + list(a.get("via", [])):
            if isinstance(anchor, dict) and "x" in anchor and "part" not in anchor and "data" not in anchor:
                anchor["x"] = round(float(anchor["x"]) * r, 3)


def _check_new_anchors(doc: dict, annotation: Any) -> None:
    """An anchor an edit writes names a panel the figure has: a kept anchor to a removed panel is
    detached (validate_anchor), but a new one to no panel is a typo, refused."""
    if not isinstance(annotation, dict):
        return
    ids = {p.get("id") for p in doc.get("panels", []) if isinstance(p, dict)}
    via = annotation.get("via")
    for a in [annotation.get(k) for k in ("at", "from", "to")] + (via if isinstance(via, list) else []):
        if isinstance(a, dict) and isinstance(a.get("panel"), str) and a["panel"] not in ids:
            raise SpecError("figure.json", [f"an anchor names panel {a['panel']!r}, which is not a panel "
                                            "of this figure"])


def _exploded(out: dict, pid: str, built: tuple[dict, str] | None) -> list[dict]:
    """The pieces ``explode`` makes of ``pid`` in ``out`` (whose pieces of ``pid`` it ignores), each
    placed where it was, the source's letter on the nearest that can print it where it was. The
    same answer for the same figure and drawing: implode compares a figure's pieces with it."""
    src = _find(out["panels"], pid, "panel")
    if not built:
        raise SpecError("figure.json", [f"panel {pid!r} has not been built: build it, then explode it"])
    manifest, svg = built
    from .build import RENDER, drawn_under  # build imports this module

    render = drawn_under(manifest)
    if not PC.FIRST_CUT_RENDER <= render <= RENDER:
        # Its pieces would be `stale`, never drawn, and the hidden source with them: the panel vanished
        # from a figure explode promises looks as it did (0.22.0).
        raise SpecError("figure.json", [
            f"panel {pid!r} was drawn under render {render}, which no piece can be cut from (this idofig cuts "
            f"renders {PC.FIRST_CUT_RENDER}–{RENDER}): " + (
                "rebuild it with an idofig of 0.14 or later where its producer runs (`idofig build --force "
                "<figure>`), then explode it" if render < PC.FIRST_CUT_RENDER
                else "upgrade the idofig that edits, or rebuild it with this one (`idofig build --force <figure>`)")])
    try:
        names = PC.explode_parts(manifest, svg)
    except ValueError as exc:  # a drawn part in no piece or in two: refused, never lost
        raise SpecError("figure.json", [f"panel {pid!r} cannot be exploded: {exc}"]) from None
    inside = PC.nesting(svg, "", manifest.get("parts", {}))
    if not names:
        raise SpecError("figure.json", [f"panel {pid!r} draws no part to cut a piece from"])
    mine = set(has_pieces(out, pid))
    taken = {p.get("id") for p in out["panels"] if p.get("id") not in mine}
    x0, y0 = src["place"]["x"], src["place"]["y"]
    made = []
    for name in names:
        _, (rx, ry) = PC.region(manifest, pid, name, PC.PAD_MM, inside)
        nid = PC.piece_id(pid, name, taken)
        taken.add(nid)
        made.append({"id": nid, "piece": {"of": pid, "part": name},
                     "place": {"x": round(x0 + rx / PT_PER_MM, 3), "y": round(y0 + ry / PT_PER_MM, 3)}})
    if src.get("letter"):
        # The letter goes to the nearest piece to the source's corner that can print it where it was
        # (its offset within ±LETTER_OFFSET_MM), and then moves with that piece; the hidden source
        # keeps its own, undrawn, for implode. 0.17 tried the nearest only, and past the limit gave
        # the letter to no piece: the exploded figure printed none.
        dx, dy = src.get("letter_offset_mm", (0, 0))
        for first in sorted(made, key=lambda m: (m["place"]["x"] - x0) ** 2 + (m["place"]["y"] - y0) ** 2):
            off = [round(dx + x0 - first["place"]["x"], 3), round(dy + y0 - first["place"]["y"], 3)]
            if _is_letter_offset(off):
                first["letter"] = src["letter"]
                if off != [0, 0]:
                    first["letter_offset_mm"] = off
                break
        else:
            raise SpecError("figure.json", [f"panel {pid!r}'s letter would print more than {LETTER_OFFSET_MM} mm "
                                            "from every piece, so no piece can keep it where it is: move the "
                                            "letter nearer the panel, then explode it"])
    return made


def _explode(out: dict, pid: str, built: tuple[dict, str] | None) -> None:
    """Pieces of every top-level part of ``pid``, each placed exactly where it was, and ``pid``
    hidden: the figure looks as it did, and each piece can then move and take a letter alone."""
    src = _find(out["panels"], pid, "panel")
    if "piece" in src or "image" in src:
        raise SpecError("figure.json", [f"panel {pid!r} is {'a piece' if 'piece' in src else 'an image panel'}: "
                                        "only a drawn panel explodes"])
    if src.get("hidden") or has_pieces(out, pid):
        raise SpecError("figure.json", [f"panel {pid!r} already has pieces or is hidden: implode it first"])
    made = _exploded(out, pid, built)
    i = out["panels"].index(src)
    out["panels"][i + 1:i + 1] = made  # stacked where the source was, in the order the drawing stacks them
    src["hidden"] = True


def _implode(out: dict, pid: str, built: tuple[dict, str] | None, discard: bool, notes: list[str]) -> None:
    """Remove ``pid``'s pieces and show it whole: put it back together. An annotation anchored to a
    part or an axes of a piece is re-anchored to the source (the same part, where the source draws
    it); one anchored to a point of a piece is kept, detached.

    What it drops is listed in ``notes`` (0.21.0): a piece placed elsewhere than the panel draws its
    part (put back), a letter of its own or printed elsewhere, a ``pad_mm``, a piece explode does not
    make (added by hand, a duplicate), and each annotation it detaches. Only a detached piece — its
    part no longer drawn, so the piece is the one record of what it showed — refuses implode until
    ``discard: true``. 0.19 refused any piece unlike explode's of the moment, so after an ordinary
    rebuild (new data, wider tick labels) every untouched piece read as moved and implode needed
    ``discard``, which then dropped real work without a word."""
    src = _find(out["panels"], pid, "panel")
    gone = has_pieces(out, pid)
    if not gone and not src.get("hidden"):
        raise SpecError("figure.json", [f"panel {pid!r} has no pieces and is not hidden: nothing to implode"])
    pieces = [q for q in out["panels"] if q.get("id") in gone]
    manifest, svg = built if built else ({}, None)
    inside = PC.nesting(svg, "", manifest.get("parts", {})) if svg is not None else {}
    # Unbuilt, no piece can be shown still to resolve: each counts as one implode cannot check (0.23.0:
    # 0.22 computed this only with a build, and dropped a detached piece of an unbuilt source unasked).
    lost = {q["id"]: why for q in pieces if isinstance(why := PC.region(manifest, pid, q["piece"]["part"], 0, inside)
                                                       if built else f"panel {pid!r} is not built, so whether it "
                                                       "still draws this part cannot be told", str)}
    if lost and not discard:
        raise SpecError("figure.json", [
            f"imploding {pid!r} would drop {'detached pieces' if built else 'pieces it cannot check'}, the one "
            "record of what each showed: "
            + "; ".join(f"{q} ({why})" for q, why in lost.items())
            + " — re-attach them (the piece op) or remove them, or implode with discard: true"])
    try:
        made = {m["piece"]["part"]: m for m in _exploded(out, pid, built)}
    except SpecError:
        made = {}  # not built, or no letter fits: places are then not compared
    sx, sy = src["place"]["x"], src["place"]["y"]
    seen: set[str] = set()
    for q in pieces:
        part, said = q["piece"]["part"], []
        if q["id"] in lost:
            said.append(f"{'detached' if built else 'not checked'} ({lost[q['id']]})")
        elif part not in made or part in seen:
            said.append(f"a piece explode does not make (of {part!r})")
        else:
            seen.add(part)
            dx, dy = (round(q["place"][k] - made[part]["place"][k], 3) for k in ("x", "y"))
            if dx or dy:
                said.append(f"placed {dx:+g}, {dy:+g} mm from where the panel draws it")
        if not made and not said:
            said.append("its place (the panel is not built, so it is not compared)")
        if "pad_mm" in q["piece"]:
            said.append(f"pad_mm {q['piece']['pad_mm']:g}")
        if q.get("letter") is not None:
            if q["letter"] != src.get("letter"):
                said.append(f"letter {q['letter']!r}")
            else:  # the panel's own letter, which it prints again: only where it prints can differ
                qx, qy = q.get("letter_offset_mm", (0, 0))
                px, py = src.get("letter_offset_mm", (0, 0))
                if abs(q["place"]["x"] + qx - sx - px) > 0.0005 or abs(q["place"]["y"] + qy - sy - py) > 0.0005:
                    said.append(f"letter {q['letter']!r} printed elsewhere than the panel's")
        if said:
            notes.append(f"implode {pid!r} dropped {q['id']}: " + "; ".join(said))
    out["panels"] = [p for p in out["panels"] if p.get("id") not in gone]
    src.pop("hidden", None)
    for a in out["annotations"]:
        for anchor in [a.get(k) for k in ("at", "from", "to")] + list(a.get("via") or []):
            if isinstance(anchor, dict) and anchor.get("panel") in gone:
                if "part" in anchor or "data" in anchor:
                    anchor["panel"] = pid
                else:
                    notes.append(f"implode {pid!r} detached annotation {a.get('id')!r}: it is anchored to a point "
                                 f"of piece {anchor['panel']!r}")


def _apply_ops(doc: dict, ops: list[dict], width_of: Callable[[dict], float] | None,
               built_of: Callable[[str], tuple[dict, str] | None] | None, notes: list[str]) -> dict:
    for op in ops:
        _check_op_fields(op)
    out = copy.deepcopy(doc)
    out.setdefault("producers", [])
    out.setdefault("panels", [])
    out.setdefault("annotations", [])
    for op in ops:
        kind = op.get("op")
        if kind == "place":
            pn = _find(out["panels"], op["panel"], "panel")
            place = dict(pn.get("place", {}))
            for k in ("x", "y", "w", "h"):
                if k in op:
                    place[k] = round(float(op[k]), 3)
            pn["place"] = place
        elif kind == "letter":
            # Only the fields sent change: read as null, a missing `letter` removed the letter.
            if "letter" not in op and "offset_mm" not in op:
                raise SpecError("figure.json", ["operation 'letter' needs letter, offset_mm or both"])
            pn = _find(out["panels"], op["panel"], "panel")
            if "letter" in op:
                if op["letter"] is None:
                    pn.pop("letter", None)
                else:
                    pn["letter"] = op["letter"]
            if "offset_mm" in op:
                off = op["offset_mm"]
                if off is None:
                    pn.pop("letter_offset_mm", None)
                else:  # rounded to µm like `place`; anything that is not [dx, dy] fails validation
                    pn["letter_offset_mm"] = [round(v, 3) for v in off] if _is_pair(off) else copy.deepcopy(off)
        elif kind == "panel.add":
            entry = {k: op[k] for k in ("id", "letter", "place", "image", "draws", "piece") if k in op}
            out["panels"].append(entry)
            if "producer" in op:
                # Joins a producer's panels; the name its script asks for leaves `unplaced`, so
                # re-adding a removed panel is this op (and its kept style.json re-attaches).
                pr = _find(out["producers"], op["producer"], "producer")
                pr["panels"] = [*pr.get("panels", []), op["id"]]
                un = pr.get("unplaced")
                if isinstance(un, dict):
                    un.pop(op.get("draws", op["id"]), None)
        elif kind == "panel.remove":
            # Never breaks a build (0.16.0): a panel of a producer becomes one of its `unplaced`
            # (the script still asks for it, and gets a figure at its size, drawn and discarded).
            # 0.15 only dropped the id, and the script's idofig.panels("a", "b") then failed every
            # build. No file is deleted: the script and panels/<id>/style.json stay, so re-adding
            # the panel re-attaches it. Its last placed panel gone, the producer stays with
            # `panels: []` (0.18.0): dropped, it took its unplaced, inputs, cost and timeout along,
            # and none of its panels could be re-added.
            gone = _find(out["panels"], op["id"], "panel")
            if shown := has_pieces(out, op["id"]):
                # Refused, not carried: a piece shows nothing without its source, and removing the
                # pieces with it would drop their places and letters unasked (nothing lost silently).
                raise SpecError("figure.json", [f"panel {op['id']!r} is shown by pieces {', '.join(shown)}: "
                                                "implode it, or remove them first"])
            out["panels"] = [p for p in out["panels"] if p.get("id") != op["id"]]
            for pr in out["producers"]:
                if op["id"] in pr.get("panels", []):
                    pr["panels"] = [x for x in pr["panels"] if x != op["id"]]
                    place = gone.get("place") or {}
                    if isinstance(pr.get("unplaced", {}), dict):
                        pr.setdefault("unplaced", {})[gone.get("draws", op["id"])] = {
                            "w": place.get("w"), "h": place.get("h")}
        elif kind == "panel.order":
            # Stacking is the panels array's order, last on top (compose draws them in turn).
            pn = _find(out["panels"], op["panel"], "panel")
            rest = [p for p in out["panels"] if p is not pn]
            i, to = out["panels"].index(pn), op["to"]
            if to in ("front", "back", "forward", "backward"):
                i = {"front": len(rest), "back": 0, "forward": min(i + 1, len(rest)),
                     "backward": max(i - 1, 0)}[to]
            elif isinstance(to, bool) or not isinstance(to, int) or not 0 <= to <= len(rest):
                raise SpecError("figure.json", [f"panel.order to must be front, back, forward, backward or "
                                                f"an index from 0 to {len(rest)} (got {to!r})"])
            else:
                i = to
            rest.insert(i, pn)
            out["panels"] = rest
        elif kind == "producer.set":
            entry = {k: op[k] for k in ("id", "run", "inputs", "panels", "cost", "timeout_s", "unplaced")
                     if k in op}
            existing = [pr for pr in out["producers"] if pr.get("id") == entry.get("id")]
            if existing:
                existing[0].update(entry)
            else:
                out["producers"].append(entry)
        elif kind == "producer.remove":
            _find(out["producers"], op["id"], "producer")
            out["producers"] = [pr for pr in out["producers"] if pr.get("id") != op["id"]]
        elif kind == "annotation.add":
            out["annotations"].append(copy.deepcopy(op["annotation"]))
            _check_new_anchors(out, op["annotation"])
        elif kind == "annotation.update":
            a = _find(out["annotations"], op["id"], "annotation")
            for k, v in op.get("patch", {}).items():
                if k == "id":
                    continue
                if v is None:
                    a.pop(k, None)
                else:
                    a[k] = copy.deepcopy(v)
            _check_new_anchors(out, {k: v for k, v in op.get("patch", {}).items() if v is not None})
        elif kind == "annotation.remove":
            _find(out["annotations"], op["id"], "annotation")
            out["annotations"] = [a for a in out["annotations"] if a.get("id") != op["id"]]
        elif kind == "annotation.via":
            # One bend point by index, on the fresh read (rule 6): a whole `via` sent by an editor
            # from what it last read put back a bend another writer had moved since.
            a = _find(out["annotations"], op["id"], "annotation")
            via = list(a.get("via") or [])
            i = op.get("index")
            insert = op.get("insert", False)
            if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i <= len(via) - (0 if insert else 1):
                raise SpecError("figure.json", [f"annotation {op['id']!r} has no bend point {i!r} "
                                                f"(it has {len(via)})"])
            if op.get("anchor") is not None:
                _check_new_anchors(out, {"via": [op["anchor"]]})
            if insert:
                via.insert(i, copy.deepcopy(op.get("anchor")))
            elif op.get("anchor") is None:
                via.pop(i)
            else:
                via[i] = copy.deepcopy(op["anchor"])
            a["via"] = via
        elif kind == "width":
            # A figure made narrower keeps its layout: panels are scaled to the new width
            # (and redrawn at it) unless the caller places them itself (scale_panels: false).
            # Left alone, a double-column layout set to one column hangs 90 mm past its edge.
            old = width_of(out) if width_of and op.get("scale_panels", True) else None
            out["width"] = {"preset": op["preset"]} if "preset" in op else {"mm": op["mm"]}
            if old:
                new = width_of(out)
                if abs(new - old) > 1e-9:
                    _scale_layout(out, new / old)
        elif kind == "height":
            if op.get("mm") is None:
                out.pop("height", None)
            else:
                out["height"] = {"mm": op["mm"]}
        elif kind == "letters":
            lt = dict(out.get("letters", {}))
            for k, v in op.get("patch", {}).items():
                if v is None:
                    lt.pop(k, None)
                else:
                    lt[k] = v
            if lt:
                out["letters"] = lt
            else:
                out.pop("letters", None)
        elif kind == "journal":
            if op.get("journal") is None:
                out.pop("journal", None)
            else:
                out["journal"] = op["journal"]
        elif kind == "app.set":
            key = op["key"]
            if key in OWNED_KEYS:
                raise SpecError("figure.json", [f"{key!r} is owned by idofig; use its own operation"])
            if op.get("value") is None:
                out.pop(key, None)
            else:
                out[key] = copy.deepcopy(op["value"])
        elif kind == "explode":
            _explode(out, op["panel"], built_of(op["panel"]) if built_of else None)
        elif kind == "implode":
            if op.get("discard", False) not in (True, False):
                raise SpecError("figure.json", [f"implode's discard must be true or false (got {op['discard']!r})"])
            _implode(out, op["panel"], built_of(op["panel"]) if built_of else None, op.get("discard", False), notes)
        elif kind == "hide":
            # A panel shown only through its pieces: drawn, built and checked, composed only by them.
            pn = _find(out["panels"], op["panel"], "panel")
            if op["hidden"] is True:
                pn["hidden"] = True
            elif op["hidden"] is False:
                pn.pop("hidden", None)
            else:
                raise SpecError("figure.json", [f"hide's hidden must be true or false (got {op['hidden']!r})"])
        elif kind == "piece":
            # Re-attach a detached piece to its part's new name, or change its margin; null: the default.
            pn = _find(out["panels"], op["panel"], "panel")
            if not isinstance(pn.get("piece"), dict):
                raise SpecError("figure.json", [f"panel {op['panel']!r} is not a piece"])
            if "part" not in op and "pad_mm" not in op:
                raise SpecError("figure.json", ["operation 'piece' needs part, pad_mm or both"])
            for k in ("part", "pad_mm"):
                if k in op and op[k] is None:
                    if k == "part":
                        raise SpecError("figure.json", ["a piece's part cannot be removed"])
                    pn["piece"].pop(k, None)
                elif k in op:
                    pn["piece"][k] = op[k]
        else:
            raise SpecError("figure.json", [f"unknown operation {kind!r}"])
    for pr in out["producers"]:
        # no unplaced panel is no `unplaced`: kept empty, it wrote schema 5 for nothing
        if isinstance(pr, dict) and pr.get("unplaced") == {}:
            del pr["unplaced"]
    for a in out["annotations"]:
        # no bend points is no `via`: kept empty, it wrote schema 4 for an arrow that does not bend
        if isinstance(a, dict) and a.get("via") == []:
            del a["via"]
    return out


def _reserved(before: dict, after: dict, notes: list[str]) -> list[str]:
    """A panel id figure.svg gives something else (`pieces.reserved`) is refused when an edit brings
    it, and kept when the figure had it (0.21.0): 0.17–0.18 exploded a part named ``letter`` into
    piece ``grid.letter``, and 0.19 refusing every such figure on read made each op and compose of it
    fail until edited by hand. A kept piece is renamed here (it has no files; its anchors follow) and
    the rename noted; a kept drawn panel stays, warned at compose."""
    had = {pn.get("id") for pn in before.get("panels", []) if isinstance(pn, dict)}
    problems, taken = [], {pn.get("id") for pn in after.get("panels", []) if isinstance(pn, dict)}
    for pn in after.get("panels", []):
        pid = pn.get("id") if isinstance(pn, dict) else None
        if not isinstance(pid, str) or not PC.reserved(pid):
            continue
        if pid not in had:
            problems.append(f"panel id {pid!r} is an id figure.svg gives something else: it may not be "
                            f"{' or '.join(PC.RESERVED_IDS)} or end in {', '.join(PC.RESERVED_SUFFIXES)}")
        elif "piece" in pn:
            new, n = f"{pid}-2", 3
            while new in taken or PC.reserved(new):
                new, n = f"{pid}-{n}", n + 1
            taken.add(new)
            pn["id"] = new
            for a in after.get("annotations", []):
                for anchor in [a.get(k) for k in ("at", "from", "to")] + list(a.get("via") or []):
                    if isinstance(anchor, dict) and anchor.get("panel") == pid:
                        anchor["panel"] = new
            notes.append(f"piece {pid!r} renamed {new!r}: figure.svg gives {pid!r} to something of panel "
                         f"{pid.rsplit('.', 1)[0]!r}")
    return problems


def edited_figure(path: Path | str, ops: list[dict], width_of: Callable[[dict], float] | None = None,
                  built_of: Callable[[str], tuple[dict, str] | None] | None = None,
                  notes: list[str] | None = None) -> tuple[dict, dict]:
    """What ``update_figure`` would write, refused as it would be, writing nothing: (before, after).
    A caller that writes another file with the edit (a new producer's script) asks this first, so a
    refused edit leaves nothing behind."""
    path = Path(path)
    before = load_figure(path)
    notes = [] if notes is None else notes
    after = apply_ops(before, ops, width_of, built_of, notes)
    problems = validate_figure(after, expected_id=path.parent.name) + _reserved(before, after, notes)
    if problems:
        raise SpecError(path, problems)
    after["schema"] = figure_schema(after)  # on a valid figure; any of 2, 3 and 4 is valid either way
    if width_of is not None:
        # The journal and the column resolve before anything is written: an unknown `journal`
        # was written, then failed the compose after it, so the refused edit stuck and every
        # later compose of the figure failed.
        width_of(after)
    return before, after


def update_figure(path: Path | str, ops: list[dict], width_of: Callable[[dict], float] | None = None,
                  built_of: Callable[[str], tuple[dict, str] | None] | None = None,
                  notes: list[str] | None = None) -> tuple[dict, dict]:
    """Read fresh, apply ``ops``, validate, write atomically. Returns (before, after); ``notes``
    receives what the edit did beyond its operations (`apply_ops`, `_reserved`)."""
    before, after = edited_figure(path, ops, width_of, built_of, notes)
    if after != before:
        write_json(path, after)
    return before, after


# ----------------------------------------------------------------------------- style.json


def validate_style(doc: Any) -> list[str]:
    if not isinstance(doc, dict):
        return ["the file must contain a JSON object"]
    p: list[str] = []
    if doc.get("schema") not in (1, 2, 3):
        p.append("schema must be 1, 2 or 3")
    elif doc["schema"] < (need := style_schema(doc)):
        # A hand-written or restored file using a newer key under an older number: the idofig that
        # number promises to (0.4–0.17 for 1 or 2) would draw it unshaped and call it fresh.
        p.append(f"schema is {doc['schema']}, but the file uses a key of schema {need} "
                 f"({', '.join(_schema_keys(doc, need))}): set \"schema\": {need}")
    p += _panel_style_problems(doc)
    parts = doc.get("parts", {})
    if not isinstance(parts, dict):
        return p + ["parts must be an object mapping part names to properties"]
    for name, props in parts.items():
        if not PART_NAME_RE.match(name):
            p.append(f"part name {name!r} is not valid")
        if not isinstance(props, dict) or not props:
            p.append(f"parts[{name!r}] must be a non-empty object of properties")
            continue
        for k, v in props.items():
            if k == VERTICES:
                # The one value that is an object (0.15.0); an older idofig refuses the file
                # ("must be a string, number or boolean") rather than draw the line unbent.
                if why := vertices_problem(v):
                    p.append(f"parts[{name!r}].vertices {why}")
            elif not isinstance(v, (str, int, float, bool)):
                p.append(f"parts[{name!r}].{k} must be a string, number or boolean")
            elif not isinstance(v, (str, bool)) and not is_finite_number(v):
                # Here, where every write passes (the property check runs only on a part the
                # manifest names): `dx_mm=nan` on a wildcard reached the file, and every workspace
                # reply carried a NaN JSON.parse rejects; a 400-digit int came back as null.
                p.append(f"parts[{name!r}].{k} must be a finite number")
        for lo, hi in (("xmin", "xmax"), ("ymin", "ymax")):
            # A view's low and high data values (0.20.0); 0.18–0.19 passed xmin > xmax to set_xlim,
            # which inverted the axis without a word. The direction is the script's (invert_xaxis).
            a, b = props.get(lo), props.get(hi)
            if is_finite_number(a) and is_finite_number(b) and not isinstance(a, bool) and not isinstance(b, bool) \
                    and a >= b:
                p.append(f"parts[{name!r}].{lo} ({a:g}) must be below {hi} ({b:g}): they are the lowest and highest "
                         "value shown; an axis runs the way the script draws it (reverse it there, ax.invert_xaxis())")
    return p


def _panel_style_problems(doc: dict) -> list[str]:
    p: list[str] = []
    lay = doc.get("layout")
    if lay is not None:
        if not isinstance(lay, dict):
            p.append("layout must be an object of " + ", ".join(LAYOUT_KEYS))
        else:
            for k, v in lay.items():
                if k not in LAYOUT_KEYS:
                    p.append(f"layout.{k} is not a layout key (allowed: {', '.join(LAYOUT_KEYS)})")
                elif why := (ratios_problem(v) if k in RATIO_KEYS else _LAYOUT_MM(v)):  # NaN passes every bound
                    p.append(f"layout.{k} {why}")
    if "trim" in doc and not isinstance(doc["trim"], bool):
        p.append("trim must be true or false")
    if "trim_mm" in doc and (why := _TRIM_MM(doc["trim_mm"])):
        p.append(f"trim_mm {why}")
    return p


def style_schema(doc: dict) -> int:
    """2 when style.json uses a panel-wide key (`layout`, `trim`, `trim_mm`) an idofig older than
    0.4 would ignore without a word — it checks no top-level key but `parts`, and would draw the
    panel unspaced and uncropped, calling it fresh — else 1, which every idofig reads.
    3 (0.18.0) when it shapes inside the panel (`props.SCHEMA_3_PROPS` on a part, a grid's ratios):
    0.4–0.17 report such a property invalid and draw the panel unshaped, reading fresh."""
    parts = doc.get("parts") if isinstance(doc.get("parts"), dict) else {}
    if (any(isinstance(pr, dict) and SCHEMA_3_PROPS & set(pr) for pr in parts.values())
            or (isinstance(doc.get("layout"), dict) and any(k in doc["layout"] for k in RATIO_KEYS))):
        return 3
    return 2 if any(k in doc for k in PANEL_STYLE_KEYS) else 1


def _schema_keys(doc: dict, schema: int) -> list[str]:
    """The keys that make ``doc`` need ``schema`` (2 or 3), for the message that names them."""
    parts = doc.get("parts") if isinstance(doc.get("parts"), dict) else {}
    lay = doc.get("layout") if isinstance(doc.get("layout"), dict) else {}
    if schema == 3:
        return sorted({f"{n}.{k}" for n, pr in parts.items() if isinstance(pr, dict) for k in SCHEMA_3_PROPS & set(pr)}
                      | {f"layout.{k}" for k in RATIO_KEYS if k in lay})
    return sorted(k for k in PANEL_STYLE_KEYS if k in doc)


def update_panel_style(path: Path | str, props: dict) -> tuple[dict, dict]:
    """Set the panel-wide keys: ``layout`` (merged key by key; a ``None`` value removes one, and
    ``layout: None`` all), ``trim`` and ``trim_mm`` (``None`` removes). Read fresh, validate,
    write atomically."""
    path = Path(path)
    unknown = sorted(set(props) - set(PANEL_STYLE_KEYS))
    if unknown:
        raise SpecError(path, [f"{k} is not a panel style key (allowed: {', '.join(PANEL_STYLE_KEYS)})"
                               for k in unknown])
    before = load_style(path)
    after = copy.deepcopy(before)
    for k, v in props.items():
        if k == "layout" and isinstance(v, dict):
            lay = dict(after.get("layout") or {})
            for lk, lv in v.items():
                if lv is None:
                    lay.pop(lk, None)
                else:
                    lay[lk] = lv
            v = lay or None
        if v is None:
            after.pop(k, None)
        else:
            after[k] = v
    after["schema"] = style_schema(after)
    problems = validate_style(after)
    if problems:
        raise SpecError(path, problems)
    if after != before:
        write_json(path, after)
    return before, after


def load_style(path: Path | str) -> dict:
    """The style file, or an empty one when it does not exist."""
    path = Path(path)
    return parse_style(path, path.read_bytes() if path.exists() else None)


def parse_style(path: Path | str, data: bytes | None) -> dict:
    """The style file ``path`` from ``data``, its bytes as a caller read them once (None: absent): a save hashes
    what it applies (0.26.3), and a second read could see another edit."""
    if data is None:
        return {"schema": STYLE_SCHEMA, "parts": {}}
    try:
        doc = loads(data.decode("utf-8"))
    except ValueError as exc:  # UnicodeDecodeError too: a SpecError naming the file, as read_json says it
        raise NotJSONError(path, [f"not valid JSON: {exc}"]) from None
    problems = validate_style(doc)
    if problems:
        raise SpecError(path, problems)
    doc.setdefault("parts", {})
    return doc


def move_style(path: Path | str, old: str, new: str) -> tuple[dict, dict]:
    """Re-attach ``old``'s overrides to ``new`` — how a detached override (its part was
    renamed by a script change) is put back to work. Moved properties win over ones ``new``
    already had. Read fresh, validate, write atomically."""
    path = Path(path)
    before = load_style(path)
    parts = before.get("parts", {})
    if old not in parts:
        raise SpecError(path, [f"there are no overrides for {old!r}"])
    if old == new:
        return before, before
    after = copy.deepcopy(before)
    moved = after["parts"].pop(old)
    merged = dict(after["parts"].get(new, {}))
    merged.update(moved)
    after["parts"][new] = merged
    problems = validate_style(after)
    if problems:
        raise SpecError(path, problems)
    write_json(path, after)
    return before, after


def merge_style(before: dict, part: str, props: dict | None) -> dict:
    """``before`` with ``props`` merged into one part's overrides (a ``None`` value removes that
    property; ``props=None`` removes the part's overrides), its schema set; not validated. What
    :func:`update_style` writes, and each edit of a batch (``update_styles``, 0.28.0) applies in turn."""
    after = copy.deepcopy(before)
    parts = after.setdefault("parts", {})
    if props is None:
        parts.pop(part, None)
    else:
        cur = dict(parts.get(part, {}))
        for k, v in props.items():
            if k == VERTICES and isinstance(v, dict):
                # merged key by key, a null removing one, as `layout` is: an edit of one vertex
                # keeps the others, whoever wrote them since
                merged = dict(cur.get(k) or {}) if isinstance(cur.get(k), dict) else {}
                for vk, off in v.items():
                    if off is None:
                        merged.pop(vk, None)
                    else:
                        merged[vk] = off
                v = merged or None
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        if cur:
            parts[part] = cur
        else:
            parts.pop(part, None)
    after["schema"] = style_schema(after)
    return after


def style_changed(path: Path, before: dict, after: dict) -> bool:
    """Whether :func:`update_style` writes ``after`` over ``before``: when it differs — an edit that
    removes the last override still writes, so the file says so — never to make a file that held nothing."""
    return after != before and (bool(after.get("parts")) or path.exists())


def update_style(path: Path | str, part: str, props: dict | None) -> tuple[dict, dict]:
    """Merge ``props`` into one part's overrides (a ``None`` value removes that property;
    ``props=None`` removes the part's overrides). Read fresh, validate, write atomically."""
    path = Path(path)
    before = load_style(path)
    after = merge_style(before, part, props)
    problems = validate_style(after)
    if problems:
        raise SpecError(path, problems)
    if style_changed(path, before, after):
        write_json(path, after)
    return before, after
