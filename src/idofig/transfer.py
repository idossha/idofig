"""Move or copy a panel within a figure or to another figure (0.16.0), and put files back as one step.

A panel is portable as an engine operation, so an editor can move, copy and duplicate panels by
hand and no one edits a script. What travels (SPEC.md, *Moving and copying panels*): the panel's
entry, its producer's entry, the producer's script (copied, never moved: one owner per panel, a
copy is a second independent one), its ``panels/<id>/style.json`` and an image panel's file when
it lives in the source figure's directory. What the script reads from the project (``inputs``,
modules under the project) stays where it is and is shared, as it was. A script that depends on
anything else in its figure's directory, or names its figure, is refused: a copy would read the
wrong file, or draw into the old figure.

Every write is all-or-nothing across both directories (:func:`commit`), and the answer carries
``undo``: the files as they were, which ``restore`` puts back in one call.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

from . import spec as S
from .errors import IdofigError, SpecError
from .fsutil import dump_json, loads, rel, sha256_file, write_atomic
from .project import Project, check_id

MODES = ("move", "copy")
# A script that passes its figure to idofig (`idf.panels("a", figure="fig-1")`) draws into that
# figure wherever it is run from: copied, it would overwrite the source figure's panels.
_NAMES_FIGURE = re.compile(r"""\bfigure\s*=\s*["']""")
DUPLICATE_OFFSET_MM = 5.0  # a copy within its figure, placed where nothing said: beside, not on top


def _unique(base: str, free) -> str:
    if free(base):
        return base
    n = 2
    while not free(f"{base}-{n}"):
        n += 1
    return f"{base}-{n}"


def _unique_path(path: Path, same: bytes | None = None) -> Path:
    """``path``, or ``<stem>-2<suffix>`` … when it is taken (by a file other than ``same``'s bytes)."""
    def free(stem: str) -> bool:
        p = path.with_name(stem + path.suffix)
        return not p.exists() or (same is not None and p.read_bytes() == same)
    return path.with_name(_unique(path.stem, free) + path.suffix)


def _inside(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _script(project: Project, fid: str, producer: dict) -> str:
    """The one ``run`` argument that is a file in the figure's directory: the script that travels."""
    fdir = project.figure_dir(fid).resolve()
    hits = [arg for arg in producer.get("run", [])[1:]
            if (project.root / arg).is_file() and fdir in (project.root / arg).resolve().parents]
    if len(hits) != 1:
        raise IdofigError(
            f"producer {producer['id']!r} runs {producer.get('run')}: only a producer whose run names one "
            f"script inside {rel(fdir, project.root)}/ travels with its panel (a script elsewhere is shared "
            "by figures that name it; copy it into the figure first)")
    return hits[0]


def _refuse_local(project: Project, fid: str, producer: dict, script: str) -> None:
    """Refuse a script that would read the wrong file, or draw into its old figure, as a copy."""
    prefix = rel(project.figure_dir(fid), project.root)
    local = [x for x in producer.get("inputs", []) if _inside(x, prefix)]
    from .build import read_lock

    discovered = read_lock(project, fid)["producers"].get(producer["id"], {}).get("discovered", [])
    local += [x for x in discovered if _inside(x, prefix) and x != script]
    if local:
        raise IdofigError(
            f"{script} reads {', '.join(sorted(set(local)))} beside it in {prefix}/: a copy elsewhere would read "
            "the old figure's file. Move what it reads out of the figure (results/, code/) first")
    if _NAMES_FIGURE.search((project.root / script).read_text(encoding="utf-8")):
        raise IdofigError(f"{script} names its figure (figure=...): a copy would still draw into {fid}. "
                          "Remove figure= from the script (a script in figures/<id>/ needs none)")


def commit(changes: list[tuple[Path, str | bytes | None]]) -> list[tuple[Path, bytes | None]]:
    """Write each ``(path, content)`` (``None`` deletes), all or nothing: if one write fails, every
    file already written is put back. Returns each path with its bytes before (``None``: none)."""
    done: list[tuple[Path, bytes | None]] = []
    try:
        for path, content in changes:
            before = path.read_bytes() if path.exists() else None
            if content is None:
                path.unlink(missing_ok=True)
            else:
                write_atomic(path, content)
            done.append((path, before))
    except BaseException:
        for path, before in reversed(done):
            if before is None:
                path.unlink(missing_ok=True)
                try:  # a panels/<id>/ made for the style.json, left empty
                    path.parent.rmdir()
                except OSError:
                    pass
            else:
                write_atomic(path, before)
        raise
    return done


def _carry_drawn(project: Project, fid: str, to: str, a: dict, b2: dict, pid: str, entry: dict,
                 changes: list) -> tuple[str, str]:
    """Carry drawn panel ``pid`` of ``a`` into ``b2`` as ``entry``: a copy of its script, a producer
    that draws it (``draws`` when its new id is not the script's name) and places nothing else the
    script draws. Returns (the new producer's id, the copied script's path)."""
    producer = S.producer_of(a, pid)
    nid = entry["id"]
    script = _script(project, fid, producer)
    if to != fid:  # a duplicate stays beside what it reads, in the figure it names
        _refuse_local(project, fid, producer, script)
    text = (project.root / script).read_bytes()
    rel_in = Path(script).relative_to(rel(project.figure_dir(fid), project.root))
    target = _unique_path(project.figure_dir(to) / rel_in)  # never the same file: a copy is a second owner
    new_script = rel(target, project.root)
    changes.append((target, text))
    name = (S.panel_entry(a, pid) or {}).get("draws", pid)
    if nid != name:
        entry["draws"] = name  # the script still asks for its own name
    # Every other panel the script draws, the new figure does not place.
    unplaced = copy.deepcopy(producer.get("unplaced", {}))
    for q in producer["panels"]:
        if q != pid:
            qe = S.panel_entry(a, q)
            unplaced[qe.get("draws", q)] = {"w": qe["place"]["w"], "h": qe["place"]["h"]}
    prid = _unique(producer["id"], lambda i: i not in {p["id"] for p in b2.get("producers", [])})
    new_pr = {k: copy.deepcopy(v) for k, v in producer.items() if k not in {"id", "panels", "unplaced"}}
    new_pr["run"] = [new_script if x == script else x for x in producer["run"]]
    new_pr = {"id": prid, **new_pr, "panels": [nid], **({"unplaced": unplaced} if unplaced else {})}
    b2.setdefault("producers", []).append(new_pr)
    return prid, new_script


def transfer_panel(project: Project, fid: str, pid: str, *, mode: str, to: str | None = None,
                   new_id: str | None = None, place: dict | None = None) -> dict:
    """Move or copy panel ``pid`` of figure ``fid`` to figure ``to`` (default: ``fid``, a duplicate).

    ``new_id`` names the panel in ``to`` (default: its id, suffixed ``-2``… when taken there);
    ``place`` merges into its place (default: where it was; a duplicate 5 mm right and down)."""
    if mode not in MODES:
        raise IdofigError(f"mode must be move or copy (got {mode!r})")
    to = to or fid
    if to == fid and mode == "move":
        raise IdofigError("a panel moves within its figure with the place operation, not a transfer")
    a_path, b_path = project.figure_json(fid), project.figure_json(to)
    if not b_path.is_file():
        raise IdofigError(f"there is no figure {to!r}")
    a = S.load_figure(a_path)
    b = a if to == fid else S.load_figure(b_path)
    src = S.panel_entry(a, pid)
    if src is None:
        raise IdofigError(f"figure {fid!r} has no panel {pid!r}")
    piece = src.get("piece")
    # A piece carries its source (0.17.0): into another figure the source goes too, hidden, so
    # the piece is still cut from a drawing of that figure (`of` never names another figure's panel).
    of = piece["of"] if piece is not None and to != fid else None
    if of is not None and (S.panel_entry(a, of) is None or "piece" in S.panel_entry(a, of)):
        raise IdofigError(f"piece {pid!r} of {fid!r} shows a part of {piece['of']!r}, which it has not got: "
                          "nothing to carry")
    producer = S.producer_of(a, of or pid)
    if producer is None and "image" not in src and piece is None:
        raise IdofigError(f"panel {pid!r} of {fid!r} has no producer (nothing draws it): nothing to carry")
    if of is not None and producer is None:
        raise IdofigError(f"panel {of!r} of {fid!r}, which piece {pid!r} is cut from, has no producer: nothing to carry")
    style_src = project.panel_dir(fid, of or pid) / "style.json"
    style = style_src.read_text(encoding="utf-8") if style_src.is_file() else None

    taken = {p["id"] for p in b.get("panels", [])}

    def free(i: str) -> bool:
        # A panels/<id>/style.json kept from a removed panel is that panel's: the id is free only
        # when it holds the very style travelling (the same panel coming back).
        kept = project.panel_dir(to, i) / "style.json"
        return i not in taken and (not kept.exists() or (style is not None and kept.read_text(encoding="utf-8") == style))

    sid = None
    if of is not None:  # the source's id in B: it holds the style travelling, so `free` applies to it
        sid = _unique(of, free)
        taken.add(sid)
        style = None  # a piece's own id keeps no style.json
    if new_id is not None:
        check_id("panel", new_id)
        if not free(new_id):
            raise IdofigError(f"figure {to!r} already has a panel {new_id!r}, or keeps its style.json from a "
                              "removed one: pick another id")
        nid = new_id
    else:
        nid = _unique(pid, free)

    # A copy is a whole, shown panel: a hidden source copied alone would show nothing.
    entry = {k: copy.deepcopy(v) for k, v in src.items() if k not in {"draws", "hidden"}}
    entry["id"] = nid
    p0 = dict(src["place"])
    if to == fid and place is None:
        p0["x"], p0["y"] = p0["x"] + DUPLICATE_OFFSET_MM, p0["y"] + DUPLICATE_OFFSET_MM
    keys = {"x", "y"} if piece is not None else {"x", "y", "w", "h"}
    what = "x and y (a piece is as large as its part)" if piece is not None else "x, y, w and h"
    if place is not None and (not isinstance(place, dict) or not set(place) <= keys):
        raise IdofigError(f"place takes {what} in mm (any of them)")
    try:  # rounded to µm, as the place operation rounds
        entry["place"] = {**p0, **{k: round(float(v), 3) for k, v in (place or {}).items()}}
    except (TypeError, ValueError, OverflowError):
        raise IdofigError(f"place takes {what} in mm (any of them)") from None
    if src.get("letter") and src["letter"] in {p.get("letter") for p in b["panels"]}:
        from .scaffold import _next_letter  # the letter is taken there: the next free one, or none

        entry.pop("letter")
        if letter := _next_letter(b):
            entry["letter"] = letter

    changes: list[tuple[Path, str | bytes | None]] = []
    result: dict = {"figure": fid, "to": to, "mode": mode, "panel": pid, "id": nid, "producer": None,
                    "script": None, "source": None, "created": []}
    b2 = copy.deepcopy(b)
    if "image" in src:
        img = src["image"]
        prefix = rel(project.figure_dir(fid), project.root)
        if to != fid and _inside(img, prefix):  # the file is the figure's: it travels with the panel
            data = (project.root / img).read_bytes()
            target = _unique_path(project.figure_dir(to) / Path(img).relative_to(prefix), same=data)
            entry["image"] = rel(target, project.root)
            if not target.exists():
                changes.append((target, data))
    elif of is not None:
        # The source travels as a hidden panel of B, with no letter of its own (a hidden panel
        # draws none); A keeps its own for the pieces still cut from it.
        src_entry = {k: copy.deepcopy(v) for k, v in S.panel_entry(a, of).items()
                     if k not in {"draws", "letter", "letter_offset_mm"}}
        src_entry.update(id=sid, hidden=True)
        prid, new_script = _carry_drawn(project, fid, to, a, b2, of, src_entry, changes)
        b2.setdefault("panels", []).append(src_entry)
        entry["piece"]["of"] = sid
        result.update(producer=prid, script=new_script, source=sid)
    elif piece is None:
        prid, new_script = _carry_drawn(project, fid, to, a, b2, pid, entry, changes)
        result.update(producer=prid, script=new_script)
    b2.setdefault("panels", []).append(entry)

    if to == fid:
        a2 = None
        docs = [(b_path, b, b2)]
    else:
        a2 = S.apply_ops(a, [{"op": "panel.remove", "id": pid}]) if mode == "move" else None
        docs = [(b_path, b, b2)] + ([(a_path, a, a2)] if a2 is not None else [])
    for path, _, doc in docs:
        problems = S.validate_figure(doc, expected_id=path.parent.name)
        if problems:
            raise SpecError(path, problems)
        doc["schema"] = S.figure_schema(doc)

    if of is not None:  # the style travels with the drawing: the source's
        style, style_id = (style_src.read_text(encoding="utf-8") if style_src.is_file() else None), sid
    else:
        style_id = nid
    if style is not None and not (project.panel_dir(to, style_id) / "style.json").exists():
        changes.append((project.panel_dir(to, style_id) / "style.json", style))
    result["created"] = [rel(p, project.root) for p, _ in changes]
    changes += [(path, dump_json(doc)) for path, _, doc in docs]
    # The undo, in the order to apply it: each file as it was (text None: it did not exist; only
    # figure.json existed before, so every one is text), guarded by the sha this step left.
    result["undo"] = [{"path": rel(path, project.root), "text": None if before is None else before.decode("utf-8"),
                       "expect_sha": sha256_file(path)} for path, before in reversed(commit(changes))]
    # Annotations anchored to a panel that left are kept, detached, and reported (never deleted).
    result["detached_annotations"] = [] if a2 is None else [
        an["id"] for an in a.get("annotations", [])
        if any(isinstance(x, dict) and x.get("panel") == pid
               for x in [an.get(k) for k in ("at", "from", "to")] + list(an.get("via") or []))]
    return result


def restore_files(project: Project, files: list[dict]) -> list[str]:
    """Put back several files as one step (the ``undo`` a transfer answered), all or nothing, only
    if each is still what that step wrote. A figure.json or style.json is validated; any other file
    is one a transfer created (a script, an image), which restore only deletes. Returns the figures touched. Redo is the transfer again."""
    if not isinstance(files, list) or not files:
        raise IdofigError("files must be a non-empty list of {path, text, expect_sha}")
    changes: list[tuple[Path, str | None]] = []
    for f in files:
        if not isinstance(f, dict) or set(f) != {"path", "text", "expect_sha"} or not isinstance(f["path"], str):
            raise IdofigError("each file is {path, text, expect_sha}")
        target = (project.root / f["path"]).resolve()
        if project.figures_dir.resolve() not in target.parents:
            raise IdofigError(f"{f['path']} is not inside this project's figures")
        if sha256_file(target) != f["expect_sha"]:
            raise IdofigError(f"{f['path']} changed since this edit (someone else wrote it); undo would overwrite that")
        text = f["text"]
        if text is not None and not isinstance(text, str):
            raise IdofigError(f"{f['path']}: text must be a string or null")
        if target.name in {"figure.json", "style.json"} and text is not None:
            try:
                doc = loads(text)
            except ValueError as exc:
                raise SpecError(f["path"], [f"not valid JSON: {exc}"]) from None
            problems = (S.validate_figure(doc, expected_id=target.parent.name) if target.name == "figure.json"
                        else S.validate_style(doc))
            if problems:
                raise SpecError(f["path"], problems)
        elif text is not None:
            raise IdofigError(f"{f['path']}: restore only deletes a file a transfer created (text null)")
        changes.append((target, text))
    commit(changes)
    return sorted({t.relative_to(project.figures_dir.resolve()).parts[0] for t, _ in changes})
