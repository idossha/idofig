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

import ast
import copy
import re
from pathlib import Path

from . import spec as S
from .errors import IdofigError, SpecError
from .fsutil import dump_json, loads, rel, sha256_file, sha256_json, write_atomic
from .project import Project, check_id

MODES = ("move", "copy")
# A script that passes its figure to idofig (`idf.panels("a", figure="fig-1")`) draws into that
# figure wherever it is run from: copied, it would overwrite the source figure's panels. Any
# `figure =` (a literal, a variable: `figure=FID`), not only `figure="…"`, which `figure = FID` passed.
_NAMES_FIGURE = re.compile(r"\bfigure\s*=(?!=)")
# `idf.panels(**kw)`: what it passes cannot be read, so it may be figure=.
_SPLATS = re.compile(r"\b(?:panels|panel|save|resolve_context)\s*\([^()]*\*\*")
# `Path(__file__)` with its `.parent` / `.parents[n]` chain: how far up the script reads from. Every
# other use of `__file__` (`os.path.dirname(__file__)`, `.with_name(…)`) cannot be followed.
_FILE_CHAIN = re.compile(r"(?:pathlib\s*\.\s*)?Path\s*\(\s*__file__\s*\)\s*(?:\.\s*(?:resolve|absolute)\s*\(\s*\)\s*)?"
                         r"(?P<chain>(?:\.\s*parent\b\s*|\.\s*parents\s*\[\s*\d+\s*\]\s*)*)")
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


def _script(project: Project, fid: str, producer: dict) -> tuple[str, Path]:
    """The one ``run`` argument that is a file in the figure's directory, the script that travels:
    the argument as written and the file it resolves to (``..``, an absolute path and a symlink
    are followed, so the copy is placed from where the file really is)."""
    fdir = project.figure_dir(fid).resolve()
    hits = [(arg, path) for arg in producer.get("run", [])[1:]
            if (path := (project.root / arg).resolve()).is_file() and fdir in path.parents]
    if len(hits) != 1:
        raise IdofigError(
            f"producer {producer['id']!r} runs {producer.get('run')}: only a producer whose run names one "
            f"script inside {rel(fdir, project.root)}/ travels with its panel (a script elsewhere is shared "
            "by figures that name it; copy it into the figure first)")
    return hits[0]


def _within(project: Project, path: Path, fid: str) -> Path:
    """``path``, refused unless it resolves inside figure ``fid``'s directory: a write a transfer
    makes never lands anywhere else (through ``..``, an absolute path or a symlinked directory)."""
    if project.figure_dir(fid).resolve() not in path.resolve().parents:
        raise IdofigError(f"{path} is not inside {rel(project.figure_dir(fid), project.root)}/: a transfer "
                          "writes nothing outside the figure it copies into")
    return path


def _local_imports(text: str, script: Path) -> list[str]:
    """Modules the script imports from its own directory (Python puts the script's directory first
    on its path), which a copy elsewhere would not find, or would find in another figure."""
    out = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ImportFrom) and node.level:
            out.append("." * node.level + (node.module or ""))
            continue
        names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                 else [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
        for name in names:
            top = name.split(".")[0]
            if (script.parent / f"{top}.py").is_file() or (script.parent / top).is_dir():
                out.append(top)
    return sorted(set(out))


def _file_reads(text: str, script: Path, fdir: Path) -> str | None:
    """Why the script's use of ``__file__`` (or ``sys.argv[0]``) may read beside it, or None. A
    ``Path(__file__)`` climbing out of the figure's directory (``.parents[2]``, the project root)
    reaches the same place from the copy, at the same depth; one that stays in it, or any use
    idofig cannot follow, is refused rather than guessed."""
    if re.search(r"\bsys\s*\.\s*argv\s*\[\s*0\s*\]", text):
        return "reads sys.argv[0] (its own path)"
    followed = 0
    for m in _FILE_CHAIN.finditer(text):
        followed += 1
        chain = m["chain"]
        up = chain.count("parent") - chain.count("parents") + sum(
            int(n) + 1 for n in re.findall(r"parents\s*\[\s*(\d+)\s*\]", chain))
        if up == 0 or up > len(script.parents) or (d := script.parents[up - 1]) == fdir or fdir in d.parents:
            return f"reads from its own directory ({m[0].strip()})"
    if text.count("__file__") > followed:
        return "uses __file__ in a way idofig cannot follow (only Path(__file__) with .parent/.parents[n] is)"
    return None


def _refuse_local(project: Project, fid: str, producer: dict, script: str, path: Path) -> None:
    """Refuse a script that would read the wrong file, or draw into its old figure, as a copy. Read
    from its text, so a producer never built (no lock to say what it imported) is checked too."""
    fdir = project.figure_dir(fid).resolve()
    prefix = rel(project.figure_dir(fid), project.root)
    local = [x for x in producer.get("inputs", []) if _inside(x, prefix)]
    from .build import read_lock

    built = read_lock(project, fid)["producers"].get(producer["id"], {})
    # what its last build imported, when that build ran this command (another run, another script)
    discovered = built.get("discovered", []) if built.get("run") == producer.get("run") else []
    local += [x for x in discovered if _inside(x, prefix) and x != rel(path, project.root)]
    text = path.read_text(encoding="utf-8")
    try:
        local += [f"module {m}" for m in _local_imports(text, path)]
    except SyntaxError as exc:
        raise IdofigError(f"{script} is not Python idofig can read ({exc.msg}, line {exc.lineno}): fix it, then "
                          "move or copy its panel") from None
    move_out = "Move what it reads out of the figure (results/, code/), and reach it from the project root"
    if local:
        raise IdofigError(f"{script} reads {', '.join(sorted(set(local)))} beside it in {prefix}/: a copy "
                          f"elsewhere would read the old figure's file. {move_out} first")
    if why := _file_reads(text, path, fdir):
        raise IdofigError(f"{script} {why}: a copy elsewhere would read the old figure's files. {move_out} "
                          "(ROOT = Path(__file__).resolve().parents[2]) first")
    if _NAMES_FIGURE.search(text) or _SPLATS.search(text) or re.search(rf"""["']{re.escape(fid)}["']""", text):
        raise IdofigError(f"{script} names its figure (figure=…, **kwargs into idofig, or the text {fid!r}): a "
                          f"copy would still draw into {fid}. Remove it from the script (a script in "
                          "figures/<id>/ needs none: build and a direct run both know its figure); a variable "
                          "that merely is called figure, rename it")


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


def _twin(project: Project, to: str, b2: dict, producer: dict, script: str, text: bytes) -> list[dict]:
    """B's producers that are a byte-identical copy of ``producer``: their script in B holds
    ``text``, and run (but for the script), inputs, cost and timeout are the same. A second panel or
    piece of one script carried to B is placed from such a copy instead of copying the script again
    (each copy redrew every sibling as unplaced: 33 s a run for one real script)."""
    same = {k: v for k, v in producer.items() if k not in {"id", "panels", "unplaced", "run"}}
    out = []
    for pr in b2.get("producers", []):
        try:
            s2, p2 = _script(project, to, pr)
        except IdofigError:
            continue
        if ({k: v for k, v in pr.items() if k not in {"id", "panels", "unplaced", "run"}} == same
                and [None if x == s2 else x for x in pr["run"]] == [None if x == script else x for x in producer["run"]]
                and p2.read_bytes() == text):
            out.append(pr)
    return out


def _twin_source(project: Project, fid: str, to: str, a: dict, b2: dict, of: str, style_src: Path) -> str | None:
    """A panel of B that draws what piece source ``of`` draws: a byte-identical copy of its script
    drawing the same name, with the same style.json. A piece carried to B is cut from it."""
    producer = S.producer_of(a, of)
    script, path = _script(project, fid, producer)
    name = S.panel_entry(a, of).get("draws", of)
    style = style_src.read_bytes() if style_src.is_file() else None
    for pr in _twin(project, to, b2, producer, script, path.read_bytes()):
        for q in pr["panels"]:
            kept = project.panel_dir(to, q) / "style.json"
            if (S.panel_entry(b2, q).get("draws", q) == name
                    and (kept.read_bytes() if kept.is_file() else None) == style):
                return q
    return None


def _carry_drawn(project: Project, fid: str, to: str, a: dict, b2: dict, pid: str, entry: dict,
                 changes: list) -> tuple[str, str]:
    """Carry drawn panel ``pid`` of ``a`` into ``b2`` as ``entry``: a copy of its script, a producer
    that draws it (``draws`` when its new id is not the script's name) and places nothing else the
    script draws. Returns (the new producer's id, the copied script's path). When B already holds a
    byte-identical copy of the script that leaves this panel unplaced, the panel joins it instead."""
    producer = S.producer_of(a, pid)
    nid = entry["id"]
    script, path = _script(project, fid, producer)
    if to != fid:  # a duplicate stays beside what it reads, in the figure it names
        _refuse_local(project, fid, producer, script, path)
    text = path.read_bytes()
    name = (S.panel_entry(a, pid) or {}).get("draws", pid)
    if nid != name:
        entry["draws"] = name  # the script still asks for its own name
    for pr in _twin(project, to, b2, producer, script, text) if to != fid else []:
        if name in pr.get("unplaced", {}):
            pr["panels"] = [*pr["panels"], nid]
            del pr["unplaced"][name]
            if not pr["unplaced"]:
                del pr["unplaced"]
            return pr["id"], _script(project, to, pr)[0]
    rel_in = path.relative_to(project.figure_dir(fid).resolve())
    # never the same file: a copy is a second owner
    target = _unique_path(_within(project, project.figure_dir(to) / rel_in, to))
    new_script = rel(target, project.root)
    changes.append((target, text))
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
    from .build import read_lock

    locked = set(read_lock(project, to)["panels"])

    def free(i: str) -> bool:
        # What a removed panel left under its id is that panel's: its lock entry and panel.svg (a
        # new panel there could read fresh with the old drawing), its style.json. The id is free
        # only when nothing is left but the very style travelling (the same panel coming back).
        d = project.panel_dir(to, i)
        if i in taken or i in locked:
            return False
        kept = {p.name for p in d.iterdir()} if d.is_dir() else set()
        return kept <= {"style.json"} and (not kept or (style is not None
                                                        and (d / "style.json").read_text(encoding="utf-8") == style))

    sid = None
    if of is not None:  # the source's id in B: it holds the style travelling, so `free` applies to it
        sid = _unique(of, free)
        taken.add(sid)
        style = None  # a piece's own id keeps no style.json
    if new_id is not None:
        check_id("panel", new_id)
        if not free(new_id):
            raise IdofigError(f"figure {to!r} already has a panel {new_id!r}, or keeps files of a removed one "
                              f"(panels/{new_id}/, its lock entry): pick another id")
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
        img = (project.root / src["image"]).resolve()
        fdir = project.figure_dir(fid).resolve()
        if to != fid and fdir in img.parents:  # the file is the figure's: it travels with the panel
            data = img.read_bytes()
            target = _unique_path(_within(project, project.figure_dir(to) / img.relative_to(fdir), to), same=data)
            entry["image"] = rel(target, project.root)
            if not target.exists():
                changes.append((target, data))
    elif of is not None and (twin := _twin_source(project, fid, to, a, b2, of, style_src)):
        # B already shows a byte-identical drawing of the source (an earlier piece brought it):
        # this piece is cut from it, and nothing is copied again.
        entry["piece"]["of"] = twin
        result.update(producer=S.producer_of(b2, twin)["id"], script=_script(project, to, S.producer_of(b2, twin))[0],
                      source=twin)
        style_src = None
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

    if of is not None:  # the style travels with the drawing: the source's (none when B has its twin)
        style, style_id = (style_src.read_text(encoding="utf-8") if style_src and style_src.is_file() else None), sid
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
    _issue(project, result["undo"])
    # Annotations anchored to a panel that left are kept, detached, and reported (never deleted).
    result["detached_annotations"] = [] if a2 is None else [
        an["id"] for an in a.get("annotations", [])
        if any(isinstance(x, dict) and x.get("panel") == pid
               for x in [an.get(k) for k in ("at", "from", "to")] + list(an.get("via") or []))]
    return result


# The undo records a transfer issued (one file each, named by the hash of what it may write), so
# `restore {files}` writes only what the engine itself decided an undo may write. A request is
# untrusted: before, any {path, text: null, expect_sha} under figures/ deleted that file, a
# figure.json included, and with text a figure.json or style.json could be made anywhere there.
UNDO_KEPT = 64


def _undo_key(files: list[dict]) -> str:
    # Keyed by path and text, not expect_sha: the sha is the caller's guard against a third writer,
    # and a caller may accept that loss and send the sha it reads now.
    return sha256_json([[f.get("path"), f.get("text")] for f in files])


def _issue(project: Project, undo: list[dict]) -> None:
    d = project.state_dir / "undo"
    d.mkdir(exist_ok=True)
    write_atomic(d / f"{_undo_key(undo)}.json", dump_json(undo))
    kept = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime_ns)
    for old in kept[:-UNDO_KEPT]:  # the oldest go: an undo that old is not a step an editor still offers
        old.unlink(missing_ok=True)


def restore_files(project: Project, files: list[dict]) -> list[str]:
    """Put back several files as one step (the ``undo`` a transfer answered), all or nothing, only
    if each is still what that step wrote. Only an undo this project's engine issued, unused, is
    taken: its record says which files it may write and what with. A figure.json is never deleted.
    Returns the figures touched. Redo is the transfer again."""
    if not isinstance(files, list) or not files:
        raise IdofigError("files must be a non-empty list of {path, text, expect_sha}")
    for f in files:
        if not isinstance(f, dict) or set(f) != {"path", "text", "expect_sha"} or not isinstance(f["path"], str):
            raise IdofigError("each file is {path, text, expect_sha}")
    record = project.state_dir / "undo" / f"{_undo_key(files)}.json"
    if not record.is_file():
        raise IdofigError("files is not an undo this project's idofig issued (a transfer's `undo`, sent whole and "
                          "unchanged but for expect_sha), or it was used already: nothing restored")
    figures_dir = project.figures_dir.resolve()
    changes: list[tuple[Path, str | None]] = []
    for f in files:
        target = (project.root / f["path"]).resolve()
        if figures_dir not in target.parents:
            raise IdofigError(f"{f['path']} is not inside this project's figures")
        if sha256_file(target) != f["expect_sha"]:
            raise IdofigError(f"{f['path']} changed since this edit (someone else wrote it); undo would overwrite that")
        text = f["text"]
        if target.name == "figure.json" and text is None:
            raise IdofigError(f"{f['path']}: restore never deletes a figure.json")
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
    record.unlink(missing_ok=True)
    for target, text in changes:
        # A file the transfer created leaves no directory it made (panels/<id>/, a script's folder).
        d, top = target.parent, figures_dir / target.relative_to(figures_dir).parts[0]
        while text is None and d != top and top in d.parents:
            try:
                d.rmdir()
            except OSError:
                break
            d = d.parent
    return sorted({t.relative_to(figures_dir).parts[0] for t, _ in changes})
