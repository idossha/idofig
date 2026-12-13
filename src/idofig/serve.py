"""``idofig serve``: JSON-RPC 2.0 over stdio, one JSON object per line (no batches: a line
that is not strict JSON — NaN, Infinity and 1e999 are not — is answered with error -32700,
one that is not an object with -32600, and the server goes on).

Applications (SUNA) keep one server per project so composing takes milliseconds rather
than a Python start-up. Every write goes through the same functions the CLI uses.

Requests are handled in order. ``build`` requests queue on one worker thread (a second
build never refuses: it runs after the first, and finds nothing to do if the first already
covered it); each streams ``event`` notifications and answers when it is done.
``cancel`` stops the running build and drops the queued ones.

Methods
-------
hello                                   → version, root, figures dir, journal, python
workspace                               → every figure: document, manifests, styles, status
figure        {figure}                  → one figure, as in workspace (with `rules`: the journal's findings)
status        {figures?}                → figure statuses
compose       {figure}                  → compose result (figure.svg written)
build         {figures?, only?, force?, include_expensive?, retry_failed?, timeout?}  → build report
cancel                                  → {cancelled, dropped}: stops the running build, drops queued ones
update_figure {figure, ops}             → {before, after_sha, doc, compose, notes}
update_style  {figure, panel, part, props}  → {before, after_sha, path}   (props null → reset the part)
update_styles {figure, edits: [{panel, part, props}], origin?}
                                        → {panels, files: [{panel, path, after_sha}], undo} (0.28.0): many
                                          parts over many panels as one edit — every edit checked first,
                                          each style.json read fresh and written once, all or nothing; undo
                                          is what `restore {files}` takes (an engine record, kind "styles");
                                          a file the edits leave as it was is not written nor in undo
move_style    {figure, panel, from, to}     → {before, after_sha, path}   (re-attach a detached override)
restore       {path, text, expect_sha}  → restores a file for undo, only if unchanged since;
                                          {restored, sha, previous, compose}: previous is the
                                          text it replaced (for redo)
                                          With files ([{path, text, expect_sha}], a transfer's
                                          undo, sent whole: only an undo the engine issued and
                                          has not used is taken): every file as one step, all or
                                          nothing → {restored, overwritten, compose: {figure: …}};
                                          a file changed since refuses it (error data.changed)
                                          unless overwrite: true (overwritten names them)
new_figure    {figure, width?, extra?}  → {path}
add_panel     {figure, panel, template?, script?, image?, place?, letter?, mesh?}
                                        → {figure, panel, script, created} (image: a project
                                          file, placed as it is; mesh: a project mesh file the
                                          "mesh" template draws, listed in its inputs)
transfer_panel {figure, panel, mode: move|copy, to?, id?, place?, origin?}
                                        → {figure, to, mode, panel, id, producer, script, source, joined,
                                          created, undo, detached_annotations, compose}: to omitted
                                          copies within the figure (a duplicate); a piece takes its
                                          source along, hidden (source: its id there); a figure
                                          that fails to compose is {error} in compose
undo_list     {figure?}                 → {undos: [{undo, kind, mode?, figures, files, at, origin?}]}: the
                                          engine's still-usable undo records, newest first (undo: what
                                          restore {files} takes)
check         {figures?, run?}          → CI's verdict: fresh, reproducible, within the journal's rules
parts         {figure, panel}           → the panel's manifest parts
locate        {figure, panel, part}     → candidate code lines that make the part
journal                                 → the project's journal preset (resolved)
journals                                → bundled journal presets
props                                   → the style property table, per part kind
validate_style {kind, props, group?, role?}  → the problems with setting props on a part of kind ([]: valid)
colormaps                               → {matplotlib, stops, reversed_suffix, palettes, colormaps}: the palettes and
                                          colormaps the project's matplotlib has (computed once, in a child Python)
warm_start    {figure, producers?, retry?} → {figure, producers: {id: starting|ready|"not warm: …"},
                                          refused: {id: {code, reason, retryable?}}}: keeps each producer's live
                                          figures in a worker (events warm.ready / warm.failed /
                                          warm.stopped)
warm_save     {figure, panels?}         → {figure, panels: {id: {state: warm|starting|refused|fresh, svg?,
                                          manifest?, seconds?, kind?, seq?, code?, reason?}}, preview,
                                          confirm_after_s}: re-saves the panels (default: the stale ones)
                                          from the live figures, unconfirmed; a build of the figure
                                          decides each `seq` once its edits pause (events
                                          warm.confirmed / warm.diverged / warm.dropped)
warm_render   {figure, panel, size?, props?} → {figure, panel, state: rendered|starting|refused, svg?, manifest?,
                                          seconds?, size?, code?, reason?}: the panel drawn at size {w, h} mm and
                                          with props [{part, props}] as the committed edit would draw it, by the
                                          code a warm save runs; nothing written but its preview, no undo, no seq
warm_flush    {figures?}                → the build report, once every unconfirmed result is confirmed
                                          or replaced (check, and anything that reads the build, first)
warm_stop     {figure?}                 → {stopped}: ends the workers
shutdown                                → {bye}
"""

from __future__ import annotations

import json
import platform
import sys
import threading
import traceback
from queue import Empty, Queue

from . import journals as J
from . import props as P
from . import scaffold
from . import spec as S
from ._version import __version__
from .build import build, check, compliance, edit_lock, figure_status, status
from .compose import compose
from .errors import IdofigError, SpecError
from .fsutil import loads, read_json, rel, sha256_file, write_atomic
from .project import Project, check_id
from .warm import REMEMBERED_FAILURES, Warm
from .transfer import RestoreRefused, _clip, restore_files, transfer_panel, undo_list


class Server:
    def __init__(self, project: Project, out=None):
        self.project = project
        self.out = out or sys.stdout
        self.write_lock = threading.Lock()
        self.build_thread: threading.Thread | None = None
        self.build_queue: Queue = Queue()
        self.building = False
        self.cancel_flag = threading.Event()
        self.running = True
        self.warm = Warm(project, self.notify, self.reply, self._confirm)
        self.colormaps: dict | None = None  # the `colormaps` answer, kept for the server's life
        self.colormaps_lock = threading.Lock()  # one child Python at a time computes it

    # -- transport
    def send(self, obj: dict) -> None:
        """Write one message; ValueError, before a byte is written, for a NaN or Infinity (a
        line JSON.parse refuses: the client waited for an answer that never came)."""
        line = json.dumps(obj, ensure_ascii=False, allow_nan=False)
        with self.write_lock:
            self.out.write(line + "\n")
            self.out.flush()

    def notify(self, params: dict) -> None:
        self.send({"jsonrpc": "2.0", "method": "event", "params": params})

    def reply(self, rid, result=None, error: Exception | None = None) -> None:
        if rid is None:
            return
        if error is None:
            self.send({"jsonrpc": "2.0", "id": rid, "result": result})
            return
        data = {"type": type(error).__name__}
        if isinstance(error, SpecError):
            data["problems"] = error.problems
        if getattr(error, "changed", None) is not None:
            data["changed"] = error.changed
        if getattr(error, "reason", None) is not None:
            data["reason"] = error.reason  # restore's code (0.23.0; used | expired | unknown since 0.22.0)
        if not isinstance(error, IdofigError):
            data["traceback"] = traceback.format_exc()[-4000:]
        self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": str(error), "data": data}})

    def serve(self, stream=None) -> None:
        stream = stream or sys.stdin
        self.notify({"event": "ready", "version": __version__, "root": str(self.project.root)})
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                # Strictly, as replies are written: an id of NaN or 1e999 could be echoed in no
                # answer, and the ValueError ended the server with every request behind it.
                msg = loads(line)
            except ValueError as exc:
                self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse error: {exc}"}})
                continue
            self.dispatch(msg)
            if not self.running:
                break
        self.cancel_flag.set()
        self._drop_queued("the server is shutting down")
        if self.build_thread:
            self.build_queue.put(None)
            self.build_thread.join(timeout=5)
        self.warm.close()  # its workers end with it, and its previews go

    def wait_idle(self, timeout: float = 300) -> None:
        """Block until every queued build has answered (tests; shutdown)."""
        import time

        t0 = time.monotonic()
        while (self.building or not self.build_queue.empty()) and time.monotonic() - t0 < timeout:
            time.sleep(0.02)

    def dispatch(self, msg: dict) -> None:
        if not isinstance(msg, dict):
            # A batch (`[{…}]`) or a bare `5` raised out of `serve`: the server ended with no
            # reply, and every request queued behind it went unanswered.
            self.send({"jsonrpc": "2.0", "id": None, "error": {
                "code": -32600, "message": "invalid request: expected a JSON object (batches are not supported)"}})
            return
        rid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        handler = getattr(self, f"m_{method}", None) if isinstance(method, str) else None
        if handler is None:
            self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {method!r}"}})
            return
        try:
            if method in _EDITS:
                with edit_lock(self.project):
                    result = handler(rid, **params)
            else:
                result = handler(rid, **params)
        except TypeError as exc:
            self.reply(rid, error=IdofigError(f"bad parameters for {method}: {exc}"))
            return
        except Exception as exc:  # noqa: BLE001 — every failure goes back to the client
            self.reply(rid, error=exc)
            return
        if result is not _DEFERRED:
            try:
                self.reply(rid, result)
            except ValueError as exc:
                self.reply(rid, error=IdofigError(f"{method}: the answer holds a number JSON cannot carry ({exc})"))

    # -- methods
    def m_hello(self, rid):
        return {"version": __version__, "root": str(self.project.root),
                "figures_dir": rel(self.project.figures_dir, self.project.root), "journal": self.project.journal,
                "python": sys.executable, "python_version": platform.python_version()}

    def _manifest(self, fid: str, pid: str) -> dict | None:
        try:
            return read_json(self.project.panel_dir(fid, pid) / "manifest.json")
        except (FileNotFoundError, ValueError):
            return None

    def _built(self, fid: str, pid: str) -> tuple[dict, str] | None:
        """A panel's manifest and panel.svg, what explode cuts from; None when either is missing."""
        man = self._manifest(fid, pid)
        try:
            svg = (self.project.panel_dir(fid, pid) / "panel.svg").read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        return (man, svg) if man is not None else None

    def _manifests(self, fid: str, doc: dict) -> dict:
        # a piece has none of its own (its source's is under the source's id)
        return {pn["id"]: m for pn in doc.get("panels", []) if "piece" not in pn
                and (m := self._manifest(fid, pn["id"])) is not None}

    def _styles(self, fid: str, doc: dict) -> dict:
        out = {}
        for pn in doc.get("panels", []):
            if "piece" in pn:  # restyling a piece is restyling its source
                continue
            try:
                out[pn["id"]] = S.load_style(self.project.panel_dir(fid, pn["id"]) / "style.json")
            except IdofigError:
                out[pn["id"]] = None
        return out

    def _figure_entry(self, fid: str) -> dict:
        entry: dict = {"id": fid}
        try:
            doc = S.load_figure(self.project.figure_json(fid))
            entry["doc"] = doc
            entry["manifests"] = self._manifests(fid, doc)
            entry["styles"] = self._styles(fid, doc)
            journal = J.load(doc.get("journal") or self.project.journal, str(self.project.root))
            entry["journal"] = journal.get("id") or doc.get("journal") or self.project.journal
            entry["width_mm"] = J.width_mm(journal, doc["width"])  # the column: a cap, not the size
            entry["max_height_mm"] = journal.get("maxHeightMm")  # null where the journal states none
            # The journal's figure rules on what matplotlib drew (the check CI runs, minus
            # the rebuild): an editor shows them beside the figure as it is edited.
            errors, warnings = compliance(self.project, fid, doc)
            entry["rules"] = {"errors": errors, "warnings": warnings}
        except IdofigError as exc:
            entry["error"] = str(exc)
        entry["status"] = self._warm_status(figure_status(self.project, fid).to_json())
        entry["svg"] = rel(self.project.figure_dir(fid) / "figure.svg", self.project.root)
        return entry

    def m_workspace(self, rid):
        try:
            journal = J.load(self.project.journal, str(self.project.root))
        except IdofigError as exc:
            journal = {"id": self.project.journal, "error": str(exc)}
        return {"figures": [self._figure_entry(fid) for fid in self.project.figure_ids()],
                "journal": journal, "root": str(self.project.root),
                "figures_dir": rel(self.project.figures_dir, self.project.root)}

    def m_figure(self, rid, figure):
        if not self.project.figure_json(figure).is_file():
            raise IdofigError(f"no figure {figure!r} in {rel(self.project.figures_dir, self.project.root)}")
        return self._figure_entry(figure)

    def m_status(self, rid, figures=None):
        return [self._warm_status(s.to_json()) for s in status(self.project, figures)]

    def _warm_status(self, st: dict) -> dict:
        """A status as the build says it, with each panel's unconfirmed warm result (0.22.0) beside its
        state, which stays what the files say (stale until a run of the script confirms it)."""
        warm = self.warm.unconfirmed(st["id"])
        for p in st.get("panels", []):
            if p["id"] in warm:
                p["warm"] = warm[p["id"]]
        return st

    def m_compose(self, rid, figure):
        return compose(self.project, figure, write=True).to_json()

    def m_build(self, rid, figures=None, only=None, force=False, include_expensive=True, timeout=None,
                retry_failed=True):
        job = {"figures": figures, "only": only, "force": force, "include_expensive": include_expensive,
               "timeout": timeout, "retry_failed": retry_failed}
        self.build_queue.put((rid, job))
        if self.build_thread is None or not self.build_thread.is_alive():
            self.build_thread = threading.Thread(target=self._build_worker, name="idofig-build", daemon=True)
            self.build_thread.start()
        return _DEFERRED

    def _build_worker(self) -> None:
        while True:
            item = self.build_queue.get()
            if item is None:
                return
            rid, job = item
            self.building = True
            self.cancel_flag.clear()
            try:
                self.notify({"event": "build.start", **{k: v for k, v in job.items() if v not in (None, False)}})
                report = build(self.project, job["figures"], only=job["only"], force=job["force"],
                               on_event=self.notify, cancelled=self.cancel_flag.is_set, timeout=job["timeout"],
                               include_expensive=job["include_expensive"], retry_failed=job["retry_failed"])
                result = report.to_json()
            except Exception as exc:  # noqa: BLE001
                self.notify({"event": "build.done", "ok": False, "error": str(exc)})
                self.reply(rid, error=exc)
                report = None
            # What a run of the scripts drew confirms or replaces the warm results; a failed build's wait for
            # the next one, timer armed (0.23.0). Outside the build's `try` (0.24.0): `after_build` never
            # raises, and its bookkeeping never turns a good build into an error — 0.23 answered
            # `build.done ok:false` for one, skipped the other figures, and decided the first twice.
            try:
                for fid in report.figures if report is not None else job["figures"] or self.warm.pending():
                    self.warm.after_build(fid)
                if report is not None:
                    try:
                        self.notify({"event": "build.done", "ok": result["ok"], "figures": result["figures"]})
                        self.reply(rid, result)
                    except Exception as exc:  # noqa: BLE001 — an answer that cannot be written is still answered
                        self.reply(rid, error=exc)
            finally:
                self.building = False

    def _drop_queued(self, why: str) -> int:
        dropped = 0
        while True:
            try:
                item = self.build_queue.get_nowait()
            except Empty:
                return dropped
            if item is None:
                self.build_queue.put(None)
                return dropped
            self.reply(item[0], error=IdofigError(f"build cancelled: {why}"))
            dropped += 1

    def m_cancel(self, rid):
        running = self.building
        self.cancel_flag.set()
        dropped = self._drop_queued("cancelled")
        return {"cancelled": running, "dropped": dropped}

    def m_update_figure(self, rid, figure, ops):
        path = self.project.figure_json(figure)
        before_text = path.read_text(encoding="utf-8")
        notes: list[str] = []
        _, after = S.update_figure(path, ops, width_of=J.width_of(self.project),
                                   built_of=lambda pid: self._built(figure, pid), notes=notes)
        result = compose(self.project, figure, write=True)
        return {"before": before_text, "after_sha": sha256_file(path), "doc": after, "compose": result.to_json(),
                "notes": notes}

    def _drawing(self, figure: str, panel: str) -> str:
        """The panel whose drawing ``panel`` shows: a piece's source (0.17.0), else itself. A piece
        has no style.json, manifest or code of its own: one written under its id was never read."""
        try:
            entry = S.panel_entry(S.load_figure(self.project.figure_json(figure)), panel) or {}
        except IdofigError:
            return panel
        return entry["piece"]["of"] if isinstance(entry.get("piece"), dict) else panel

    def m_update_style(self, rid, figure, panel, part, props=None):
        panel = self._drawing(figure, panel)
        pdir = self.project.panel_dir(figure, panel)
        manifest = None
        try:
            manifest = read_json(pdir / "manifest.json")
        except (FileNotFoundError, ValueError):
            pass
        if props is not None and manifest is not None:
            parts = manifest.get("parts", {})
            if part not in parts and "*" not in part:
                raise IdofigError(f"panel {panel!r} has no part {part!r}; known parts: "
                                  f"{', '.join(sorted(parts)[:40])}")
            if part in parts:
                problems = P.validate_part(parts, part, {k: v for k, v in props.items() if v is not None})
                if problems:
                    raise SpecError(f"{figure}/{panel}/{part}", problems)
        path = pdir / "style.json"
        before_text = path.read_text(encoding="utf-8") if path.exists() else None
        S.update_style(path, part, props)
        return {"before": before_text, "after_sha": sha256_file(path), "path": rel(path, self.project.root)}

    def m_update_styles(self, rid, figure, edits, origin=None):
        """Several parts' overrides over several panels as ONE edit (0.28.0): a style popup's recolour or
        palette swap touched up to 182 parts over 8 panels, one `update_style` each (2.3 s, files passing
        through partial states, one undo per file). Every edit is checked as `update_style` checks one —
        the part known to the panel's manifest, its props valid for its kind — and every problem is said
        at once, naming its panel and part; then each style.json, read fresh under the edit lock, takes its
        edits in order and is written once, all or nothing (`transfer.commit`). The undo is an engine
        record (`restore {files}`), issued before the first write as a transfer's is."""
        from .fsutil import dump_json, sha256_bytes
        from .transfer import _issue, _origin, commit

        check_id("figure", figure)
        if not isinstance(edits, list) or not edits:
            raise IdofigError("edits must be a non-empty list of {panel, part, props}")
        by_panel: dict[str, list[tuple[str, dict | None]]] = {}
        for e in edits:
            if (not isinstance(e, dict) or not set(e) <= {"panel", "part", "props"} or not isinstance(e.get("panel"), str)
                    or not isinstance(e.get("part"), str) or not (e.get("props") is None or isinstance(e["props"], dict))):
                raise IdofigError("each edit is {panel, part, props} (props an object, or null to reset the part)")
            check_id("panel", e["panel"])
            by_panel.setdefault(self._drawing(figure, e["panel"]), []).append((e["part"], e.get("props")))
        problems: list[str] = []
        changes: list[tuple] = []  # (panel, path, text)
        for panel, items in by_panel.items():
            pdir = self.project.panel_dir(figure, panel)
            try:
                parts = read_json(pdir / "manifest.json").get("parts", {})
            except (FileNotFoundError, ValueError):
                parts = None  # never built: what `update_style` takes then, unchecked against a manifest
            path = pdir / "style.json"
            before = S.load_style(path)
            after = before
            for part, props in items:
                if props is not None and parts is not None:
                    if part not in parts and "*" not in part:
                        problems.append(f"{panel}/{part}: panel {panel!r} has no part {part!r}")
                        continue
                    if part in parts:
                        problems += [f"{panel}/{part}: {p}" for p in P.validate_part(
                            parts, part, {k: v for k, v in props.items() if v is not None})]
                after = S.merge_style(after, part, props)
            problems += [f"{panel}: {p}" for p in S.validate_style(after)]
            if S.style_changed(path, before, after):
                changes.append((panel, path, dump_json(after)))
        if problems:
            raise SpecError(figure, problems)
        undo = [{"path": rel(path, self.project.root),
                 "text": path.read_text(encoding="utf-8") if path.exists() else None,
                 "expect_sha": sha256_bytes(text.encode("utf-8"))} for _, path, text in changes]
        record, undo = _issue(self.project, undo, kind="styles", figures=[figure], origin=_origin(origin)) if undo else (None, [])
        try:
            commit([(path, text) for _, path, text in changes])
        except BaseException:
            if record is not None:
                record.unlink(missing_ok=True)
            raise
        return {"panels": sorted({panel for panel, _, _ in changes}),
                "files": [{"panel": panel, "path": rel(path, self.project.root), "after_sha": u["expect_sha"]}
                          for (panel, path, _), u in zip(changes, undo)], "undo": undo}

    def m_update_panel_style(self, rid, figure, panel, props):
        """style.json's panel-wide keys (``layout``: spacing and, 0.18.0, a grid's ratios; ``trim``,
        ``trim_mm``); undone with ``restore``."""
        path = self.project.panel_dir(figure, self._drawing(figure, panel)) / "style.json"
        before_text = path.read_text(encoding="utf-8") if path.exists() else None
        S.update_panel_style(path, props)
        return {"before": before_text, "after_sha": sha256_file(path), "path": rel(path, self.project.root)}

    def m_move_style(self, rid, figure, panel, **kw):
        old, new = kw["from"], kw["to"]
        panel = self._drawing(figure, panel)
        pdir = self.project.panel_dir(figure, panel)
        path = pdir / "style.json"
        try:
            parts = read_json(pdir / "manifest.json").get("parts", {})
        except (FileNotFoundError, ValueError):
            parts = {}
        if parts and new not in parts and "*" not in new:
            raise IdofigError(f"panel {panel!r} has no part {new!r}")
        before_text = path.read_text(encoding="utf-8") if path.exists() else None
        _, after = S.move_style(path, old, new)
        if new in parts:
            problems = P.validate_part(parts, new, after["parts"][new])
            if problems:
                if before_text is not None:
                    write_atomic(path, before_text)
                raise SpecError(f"{figure}/{panel}/{new}", problems)
        return {"before": before_text, "after_sha": sha256_file(path), "path": rel(path, self.project.root)}

    def m_restore(self, rid, **params):
        """Every refusal carries ``data.reason`` (0.23.0): one of ``RESTORE_REASONS``, ``error`` for what
        nobody foresaw (nothing restored: a write is all or nothing)."""
        if not set(params) <= {"path", "text", "expect_sha", "files", "overwrite"}:
            raise RestoreRefused("invalid", f"bad parameters for restore: {_clip(', '.join(sorted(params)))}")
        try:
            return self._restore(**params)
        except Exception as exc:  # noqa: BLE001 — answered by dispatch, with its code
            if getattr(exc, "reason", None) is None:
                exc.reason = "invalid-content" if isinstance(exc, SpecError) else "error"
            raise

    def _restore(self, path=None, text=None, expect_sha=None, files=None, overwrite=False):
        """Undo: put back ``text`` only if the file is still what our last write made it; or, with
        ``files`` (a transfer's ``undo``), several files as one step, all or nothing."""
        if files is not None:
            if path is not None:
                raise RestoreRefused("invalid", "restore takes path, text and expect_sha, or files, not both")
            figures, overwritten, warnings = restore_files(self.project, files, overwrite=overwrite)
            return {"restored": [f["path"] for f in files], "overwritten": overwritten, "warnings": warnings,
                    "compose": {fid: self._compose_after(fid) for fid in figures
                                if self.project.figure_json(fid).is_file()}}
        if overwrite is not False:
            raise RestoreRefused("invalid", "overwrite is for a transfer's undo (files); one file is restored only "
                                 "while unchanged")
        if path is None:
            raise RestoreRefused("invalid", "restore needs path, text and expect_sha (or files)")
        if not isinstance(path, str):
            raise RestoreRefused("invalid", "path must be a project-relative path")
        target = (self.project.root / path).resolve()
        figs = self.project.figures_dir.resolve()
        # Exactly figures/<id>/figure.json or figures/<id>/panels/<id>/style.json of a figure that
        # exists and, for a style, of a panel it has (or a removed panel's style.json it kept): with
        # figures_dir the project root, any figure.json or style.json in the project was in reach,
        # and 0.19 made figures/Zz/panels/!!/style.json, directories and all, for no figure or panel.
        # A figure.json is never deleted (no edit an undo reverses creates one); a style.json only of
        # a panel the figure has (undoing its first style edit), never a removed panel's kept one.
        where = target.relative_to(figs).parts if figs in target.parents else ()
        if not (where[1:] == ("figure.json",) or (len(where) == 4 and where[1] == "panels" and where[3] == "style.json")):
            raise RestoreRefused("outside", f"{_clip(path)} is not a figure.json or style.json of this project")
        try:
            check_id("figure", where[0])
            if target.name == "style.json":
                check_id("panel", where[2])
        except IdofigError as exc:
            raise RestoreRefused("outside", str(exc)) from None
        fjson = self.project.figure_json(where[0])
        if not fjson.is_file():
            raise RestoreRefused("no-figure", f"{_clip(path)}: there is no figure {where[0]!r} (restore puts back, it "
                                 "never creates one)")
        if text is None and target.name == "figure.json":
            raise RestoreRefused("never-deletes", f"{_clip(path)}: restore never deletes a figure.json")
        if target.name == "style.json":
            # Whether the figure has the panel is all a style undo needs, read without validating the
            # figure (0.22.0): one broken figure.json blocked undoing a style edit. Unreadable, the panel
            # counts as unknown: its style.json is put back if it is there, never made or deleted.
            try:
                panels = read_json(fjson).get("panels")
            except (ValueError, AttributeError):
                panels = None
            entry = next((p for p in panels if isinstance(p, dict) and p.get("id") == where[2]), None) \
                if isinstance(panels, list) else None
            if entry is not None and ("piece" in entry or "image" in entry):
                raise RestoreRefused("no-style", f"{_clip(path)}: panel {where[2]!r} is a "
                                     f"{'piece' if 'piece' in entry else 'image panel'}, which has no style.json of its own")
            if entry is None and (text is None or not target.is_file()):
                raise RestoreRefused("no-panel", f"{_clip(path)}: figure {where[0]!r} has no panel {where[2]!r}; restore "
                                     "reaches a removed panel's kept style.json only to put back what it held, never "
                                     "to make or delete one")
        current = sha256_file(target)
        if current != expect_sha:
            raise RestoreRefused("changed", f"{_clip(path)} changed since this edit (someone else wrote it); undo would "
                                 "overwrite that", [path])
        previous = target.read_text(encoding="utf-8") if current is not None else None
        if text is None:
            target.unlink(missing_ok=True)
        else:
            try:
                doc = loads(text)
            except ValueError as exc:
                raise SpecError(path, [f"not valid JSON: {exc}"]) from None
            if target.name == "figure.json":
                problems = S.validate_figure(doc, expected_id=target.parent.name)
            else:
                problems = S.validate_style(doc)
            if problems:
                raise SpecError(path, problems)
            write_atomic(target, text)
        fid = where[0]
        composed = self._compose_after(fid) if target.name == "figure.json" else None
        return {"restored": path, "sha": sha256_file(target), "previous": previous, "compose": composed}

    def _compose_after(self, fid: str) -> dict:
        """A figure composed after its files were written: one that fails is ``{error}`` in the answer,
        never the method's error, which a client reads as "nothing written" (0.23.0)."""
        try:
            return compose(self.project, fid, write=True).to_json()
        except IdofigError as exc:
            return {"error": str(exc)}

    def m_new_figure(self, rid, figure, width=None, extra=None):
        path = scaffold.new_figure(self.project, figure, width=width, extra=extra)
        compose(self.project, figure, write=True)
        return {"path": rel(path, self.project.root)}

    def m_add_panel(self, rid, figure, panel, template=None, script=None, place=None, letter="auto", image=None,
                    mesh=None, producer=None):
        if image:
            return scaffold.add_image_panel(self.project, figure, panel, image, place=place, letter=letter)
        return scaffold.add_panel(self.project, figure, panel, template=template, script=script, place=place,
                                  letter=letter, mesh=mesh, producer=producer)

    def m_transfer_panel(self, rid, figure, panel, mode, to=None, id=None, place=None, origin=None):
        """Move or copy a panel to another figure, or copy it within its own (a duplicate)."""
        result = transfer_panel(self.project, figure, panel, mode=mode, to=to, new_id=id, place=place, origin=origin)
        result["compose"] = {}
        for fid in dict.fromkeys([result["to"], figure]):
            # The files are written: a compose that fails is reported in the answer, which still
            # carries `undo`. Raised, the client saw a failed transfer that had happened, with no undo.
            result["compose"][fid] = self._compose_after(fid)
        return result

    def m_undo_list(self, rid, figure=None):
        """The engine's still-usable undo records, newest first (0.23.0): a GUI never reads them off disk."""
        if figure is not None and not isinstance(figure, str):
            raise IdofigError("figure must be a figure id")
        return {"undos": undo_list(self.project, figure)}

    def m_check(self, rid, figures=None, run=True):
        # Nothing reads a build before its warm results are confirmed or replaced (0.22.0).
        pending = [f for f in self.warm.pending() if figures is None or f in figures]
        if pending:
            build(self.project, pending, on_event=self.notify)
            for fid in pending:
                self.warm.after_build(fid)
        return check(self.project, figures, run=bool(run)).to_json()

    # -- edits land warm (0.22.0)
    def _confirm(self, fid: str) -> None:
        """A figure's warm edits paused: queue the build that confirms them (no client waits on it)."""
        self.m_build(None, figures=[fid], include_expensive=True)

    def m_warm_start(self, rid, figure, producers=None, retry=False, priority=0):
        if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= 100:
            raise IdofigError("priority must be a whole number from 0 to 100 (higher boots first)")
        doc = S.load_figure(self.project.figure_json(figure))
        states, refused = {}, {}
        for p in doc.get("producers", []):
            if p.get("panels") and (producers is None or p["id"] in producers):
                state, code = self.warm.start(figure, p["id"], retry=retry is True, priority=priority)
                states[p["id"]] = state
                if code is not None:  # 0.23.0: why, as a code (warm.CODES) beside the words
                    refused[p["id"]] = {"code": code, "reason": state.removeprefix("not warm: ")}
                    if code in REMEMBERED_FAILURES:  # 0.24.1: a boot failure `retry: true` tries again
                        refused[p["id"]]["retryable"] = True
        return {"figure": figure, "producers": states, "refused": refused}

    def m_warm_save(self, rid, figure, panels=None):
        if panels is not None and (not isinstance(panels, list) or not all(isinstance(p, str) for p in panels)):
            raise IdofigError("panels must be a list of panel ids")
        self.warm.save(rid, figure, panels)
        return _DEFERRED

    def m_warm_render(self, rid, figure, panel, size=None, props=None):
        check_id("figure", figure)
        check_id("panel", panel)
        self.warm.render(rid, figure, self._drawing(figure, panel), size, props)
        return _DEFERRED

    def m_warm_flush(self, rid, figures=None):
        pending = [f for f in self.warm.pending() if figures is None or f in figures]
        if not pending:
            return {"ok": True, "figures": [], "runs": [], "composed": []}
        return self.m_build(rid, figures=pending)

    def m_warm_stop(self, rid, figure=None):
        return {"stopped": self.warm.stop(figure)}

    def m_parts(self, rid, figure, panel):
        return read_json(self.project.panel_dir(figure, self._drawing(figure, panel)) / "manifest.json").get("parts", {})

    def m_locate(self, rid, figure, panel, part):
        from .locate import locate

        return locate(self.project, figure, self._drawing(figure, panel), part)

    def m_journal(self, rid):
        return J.load(self.project.journal, str(self.project.root))

    def m_journals(self, rid):
        return [J.load(j) for j in J.bundled_ids()]

    def m_props(self, rid):
        return P.describe()

    def m_validate_style(self, rid, kind, props, group=False, role=None):
        return P.validate(kind, props, group=group, role=role)

    def m_colormaps(self, rid):
        if self.colormaps is not None:
            return self.colormaps

        def work() -> None:
            # off the reader thread: the child imports matplotlib (a first import builds a font cache)
            # and a hung one would hold every other request, cancel and shutdown included, for its
            # whole timeout (0.25.0 review). A second request waits for the first's answer.
            from . import colormaps

            try:
                with self.colormaps_lock:
                    if self.colormaps is None:  # a refusal is not kept: matplotlib may be installed later
                        self.colormaps = colormaps.cached_answer(self.project.state_dir)
                self.reply(rid, self.colormaps)
            except Exception as exc:  # noqa: BLE001 — every failure goes back to the client
                self.reply(rid, error=exc)

        threading.Thread(target=work, name="idofig-colormaps", daemon=True).start()
        return _DEFERRED

    def m_shutdown(self, rid):
        self.running = False
        return {"bye": True}


class _Deferred:
    pass


_DEFERRED = _Deferred()

# Methods that write figure.json or style.json: run under `edit_lock` (see there).
_EDITS = frozenset({"update_figure", "update_style", "update_styles", "update_panel_style", "move_style", "restore",
                    "new_figure", "add_panel", "transfer_panel"})


def main(project: Project) -> int:
    Server(project).serve()
    return 0

