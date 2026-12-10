"""Edits land warm (0.22.0, SPEC.md *Edits land warm*): a style or size change is re-saved from the
producer's live matplotlib figures, kept by a worker process after its script ran, instead of running
the script again — and a run of the script then confirms it.

Two halves in one module:

* the **worker** (``python -m idofig.warm RFD WFD IDLE_S SCRIPT [ARGS…]``), run with the producer's
  interpreter in the environment a build gives it: it runs the script once (its saves go to a private
  directory), keeps the figures each ``idofig.save`` wrote, and re-saves panels on request, reading
  figure.json and style.json fresh. It imports matplotlib; it is never imported by the engine.
* the **pool** (:class:`Warm`), the server's side: standard library only (rule 7). It starts, feeds,
  bounds and stops workers, writes their results under ``.idofig/warm/<server pid>/`` — never where a
  build's panels are — and, after a build of the figure, compares each warm result with what the run
  of the script drew: equal, it is confirmed; different, the run's result is the build and the engine
  remembers that this producer's warm path diverged for that kind of change (``.idofig/warm.json``).

Nothing warm is ever recorded as fresh: panel.svg, manifest.json, the lock and figure.svg are written
only by a build, so a crash leaves the panel stale, never fresh with an unconfirmed drawing.
"""

from __future__ import annotations

import hashlib
import json
import os
import select
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

# Measured on five real figures (SPEC.md, *Edits land warm*); constants, not settings.
CONFIRM_AFTER_S = 1.5  # a run of the script confirms the warm results once a figure's edits pause this long
IDLE_S = 600  # a worker no edit has used for ten minutes exits
MAX_WORKERS = 3  # live producers per server; the least recently used one is stopped beyond
MAX_RSS_MB = 1500  # a worker larger than this after its script ran is not kept
# Re-applied from scratch by every save (a save's Undo, `forget_offsets`): may be removed from style.json
# between two warm saves. Every other override is set with matplotlib's setter and stays set on the live
# figure (SPEC.md, *All of this lasts one save*), so removing one cannot be previewed warm.
PER_SAVE = {"dx_mm", "dy_mm", "scale", "rotate", "w_mm", "h_mm", "ncols", "order", "vertices"}
PROTOCOL = 1


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rss_of(pid: int) -> float:
    """A worker's resident memory now, in MB (`ps`; 0 when it cannot be read). Not its peak
    (`ru_maxrss`): a script that peaks at 1.6 GB while computing keeps far less once it has drawn."""
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout
        return round(int(out.strip()) / 1024, 1)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


# ----------------------------------------------------------------------------- the worker


def _keys(style: dict) -> set[tuple[str, str]]:
    return {(part, prop) for part, props in (style.get("parts") or {}).items() for prop in props
            if prop not in PER_SAVE}


def _positions(fig) -> list:
    """Each axes' boxes as the script left them, before a save laid them out: the layout engine starts
    from the boxes it finds, so a re-save starts where the script's own save started. Measured: re-laid
    out from the boxes of an 88 mm save, a 70 mm one put its clip rectangle 1e-13 elsewhere — the same
    drawing, another clip-path id."""
    # The attributes, not get_position(): that applies a fixed aspect first, which a save does in its draw.
    return [(ax, ax._originalPosition.frozen(), ax._position.frozen()) for ax in fig.get_axes()]


def _restore(where: list) -> None:
    for ax, original, active in where:
        # `_set_position`, not `set_position`: the public one also takes the axes out of the layout.
        ax._set_position(original, which="original")
        ax._set_position(active, which="active")


def worker(argv: list[str]) -> int:
    rfd, wfd, idle, script, args = int(argv[0]), int(argv[1]), float(argv[2]), argv[3], argv[4:]
    out = os.fdopen(wfd, "w", encoding="utf-8", buffering=1)
    send = lambda obj: out.write(json.dumps(obj) + "\n")  # noqa: E731
    from . import draw
    from . import spec as S
    from ._version import __version__
    from .units import mm_to_in

    kept: dict[str, tuple] = {}

    def hook(ctx, figs):
        for pid, fig in figs:
            if pid is not None:
                kept[pid] = (ctx, fig, _positions(fig))
    draw._WARM_HOOK = hook
    sys.argv = [script, *args]
    sys.path[0] = os.path.dirname(os.path.abspath(script))
    t0 = time.perf_counter()
    import runpy
    import traceback

    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as exc:
        if exc.code not in (None, 0):
            send({"error": f"the script exited with {exc.code}"})
            return 1
    except BaseException:  # noqa: BLE001 — told to the engine, which runs the script cold
        send({"error": "the script failed:\n" + traceback.format_exc()[-2000:]})
        return 1
    seconds = time.perf_counter() - t0
    if not kept:
        send({"error": "the script saved no panel"})
        return 1
    applied = {pid: _keys(S.load_style(ctx.project.panel_dir(ctx.figure_id, pid) / "style.json"))
               for pid, (ctx, *_) in kept.items()}
    send({"ready": True, "protocol": PROTOCOL, "version": __version__, "panels": sorted(kept),
          "seconds": round(seconds, 3)})
    parent = os.getppid()
    inp = os.fdopen(rfd, "r", encoding="utf-8")
    idle_since = time.monotonic()
    while True:
        ready, _, _ = select.select([inp], [], [], min(5.0, idle))
        if not ready:  # never outlives the engine, nor idles forever
            if os.getppid() != parent or time.monotonic() - idle_since > idle:
                return 0
            continue
        line = inp.readline()
        if not line:
            return 0  # the engine closed the pipe: it stopped, or stopped this worker
        req = json.loads(line)
        if req.get("quit"):
            return 0
        idle_since = time.monotonic()
        saved, refused = {}, {}
        for pid in req["save"]:
            if pid not in kept:
                refused[pid] = "its script did not save it in this worker"
                continue
            ctx, fig, where = kept[pid]
            path = ctx.project.panel_dir(ctx.figure_id, pid) / "style.json"
            try:
                before = path.read_bytes() if path.is_file() else None
                style = S.load_style(path)
                entry = S.panel_entry(S.load_figure(ctx.project.figure_json(ctx.figure_id)), pid)
            except Exception as exc:  # noqa: BLE001 — an invalid file: the run of the script says so
                refused[pid] = f"cannot read its files ({exc})"
                continue
            gone = sorted(f"{a}.{b}" for a, b in applied[pid] - _keys(style))
            if gone:
                # The live figure still draws what a removed override set: previewing it would be wrong.
                refused[pid] = (f"style overrides were removed ({', '.join(gone[:4])}), which a live figure keeps "
                                "drawing: it is shown once the script runs")
                continue
            size = (mm_to_in(entry["place"]["w"]), mm_to_in(entry["place"]["h"]))
            t = time.perf_counter()
            try:
                fig._idofig["size_in"] = size
                _restore(where)
                svg, manifest = draw._save_one(ctx, pid, fig, draw.SaveReport())
            except Exception as exc:  # noqa: BLE001
                refused[pid] = f"the warm save failed ({type(exc).__name__}: {exc})"
                continue
            after = path.read_bytes() if path.is_file() else None
            d = Path(req["out"]) / pid
            d.mkdir(parents=True, exist_ok=True)
            from .fsutil import write_atomic

            write_atomic(d / "panel.svg", svg)
            write_atomic(d / "manifest.json", manifest)
            applied[pid] |= _keys(style)
            saved[pid] = {"seconds": round(time.perf_counter() - t, 3), "svg_sha": _sha(svg.encode("utf-8")),
                          # which style and size it drew: a run of the script is compared with it only for these
                          "style": None if before is None else _sha(before), "size": [
                              round(float(entry["place"]["w"]), 3), round(float(entry["place"]["h"]), 3)],
                          "raced": before != after}
        send({"saved": saved, "refused": refused})


# ----------------------------------------------------------------------------- the pool (the server's side)


def _record_path(project) -> Path:
    return project.state_dir / "warm.json"


def divergences(project) -> dict:
    """``{figure: {producer: {kind: {fingerprint, panel, at, reason}}}}``: where a run of the script drew
    otherwise than its warm preview, for those inputs (``fingerprint``: the producer's shared hash)."""
    from .fsutil import read_json

    try:
        doc = read_json(_record_path(project))
        return doc if isinstance(doc, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def diverged(project, fid: str, prid: str, shared: str) -> dict[str, dict]:
    """This producer's divergences that still hold: recorded for the inputs it has now."""
    return {k: v for k, v in divergences(project).get(fid, {}).get(prid, {}).items()
            if isinstance(v, dict) and v.get("fingerprint") == shared}


KIND_WORDS = {"style": "a style change", "size": "a size change", "run": "any change"}


class _Worker:
    def __init__(self, fid: str, prid: str, shared: str):
        self.fid, self.prid, self.shared = fid, prid, shared
        self.proc: subprocess.Popen | None = None
        self.send = self.recv = None
        self.state = "starting"  # starting | ready | stopped
        self.reason: str | None = None
        self.failed = False  # stopped because it cannot be warm (not idle or evicted): not started again
        self.panels: list[str] = []
        self.used = time.monotonic()
        self.rss_mb = 0.0
        self.lock = threading.Lock()  # one request at a time
        self.waiting: list = []  # (rid, panels) asked while it was busy: answered by one save
        self.sizes: dict = {}  # its panels' sizes when its script ran: what its live figures were made at


class Warm:
    """The server's warm workers, their results and their confirmation (see the module docstring)."""

    def __init__(self, project, notify, reply, schedule_confirm):
        self.project = project
        self.notify, self.reply, self.schedule_confirm = notify, reply, schedule_confirm
        self.dir = project.state_dir / "warm" / str(os.getpid())
        self.workers: dict[tuple[str, str], _Worker] = {}
        self.results: dict[str, dict[str, dict]] = {}  # figure → panel → its latest warm result
        self.timers: dict[str, threading.Timer] = {}
        self.lock = threading.Lock()
        base = project.state_dir / "warm"
        if base.is_dir():  # a dead server's previews: never read, removed
            for d in base.iterdir():
                if d.name.isdigit() and not _alive(int(d.name)):
                    shutil.rmtree(d, ignore_errors=True)

    # -- eligibility
    def _producer(self, fid: str, prid: str):
        from . import spec as S
        from .build import _journal_sha, _producer_files, _shared, read_lock

        doc = S.load_figure(self.project.figure_json(fid))
        pr = next((p for p in doc.get("producers", []) if p["id"] == prid), None)
        if pr is None:
            return doc, None, None
        lock = read_lock(self.project, fid)
        files = _producer_files(self.project, pr, lock["producers"].get(prid, {}).get("discovered", []))
        return doc, pr, _shared(pr, files, _journal_sha(self.project, doc))

    def _argv(self, pr: dict) -> list[str] | str:
        from .build import _argv

        argv = _argv(pr)
        if len(argv) < 2 or not argv[1].endswith(".py") or not (self.project.root / argv[1]).is_file():
            return f"its run ({' '.join(pr['run'])}) is not an interpreter followed by a script"
        return [argv[0], "-m", "idofig.warm", "{rfd}", "{wfd}", str(IDLE_S), *argv[1:]]

    # -- workers
    def start(self, fid: str, prid: str) -> str:
        """Start the producer's worker unless it runs or cannot; answers its state, or why not."""
        doc, pr, shared = self._producer(fid, prid)
        if pr is None:
            return f"no producer {prid!r}"
        key = (fid, prid)
        with self.lock:
            w = self.workers.get(key)
            if w is not None and w.state != "stopped" and w.shared == shared:
                return w.state
            if w is not None and w.failed and w.shared == shared:
                return f"not warm: {w.reason}"  # until its script or inputs change: it would fail again
            if w is not None:
                self._stop(w, "its script or inputs changed")
            if (d := diverged(self.project, fid, prid, shared).get("run")) is not None:
                return f"not warm: {d['reason']}"
            argv = self._argv(pr)
            if isinstance(argv, str):
                return f"not warm: {argv}"
            w = _Worker(fid, prid, shared)
            w.sizes = _sizes(doc, pr)
            self.workers[key] = w
            self._evict()
        threading.Thread(target=self._boot, args=(w, doc, pr, argv), daemon=True, name=f"warm-{fid}-{prid}").start()
        return "starting"

    def _boot(self, w: _Worker, doc: dict, pr: dict, argv: list[str]) -> None:
        from ._version import __version__
        from .build import figure_status, producer_env

        birth = self.dir / "birth" / f"{w.fid}-{w.prid}"
        shutil.rmtree(birth, ignore_errors=True)
        birth.mkdir(parents=True)
        r1, w1 = os.pipe()  # engine → worker
        r2, w2 = os.pipe()  # worker → engine
        argv = [a.format(rfd=r1, wfd=w2) for a in argv]
        log = open(self.dir / f"{w.fid}-{w.prid}.log", "w", encoding="utf-8")
        t0 = time.perf_counter()
        try:
            w.proc = subprocess.Popen(argv, cwd=self.project.root, pass_fds=(r1, w2), stdin=subprocess.DEVNULL,
                                      stdout=log, stderr=subprocess.STDOUT,
                                      env=producer_env(self.project, w.fid, doc, pr, list(pr["panels"]), birth))
        except OSError as exc:
            os.close(r1), os.close(w1), os.close(r2), os.close(w2)
            return self._failed(w, f"cannot start {argv[0]!r}: {exc}")
        finally:
            log.close()
        os.close(r1)
        os.close(w2)
        w.send = os.fdopen(w1, "w", encoding="utf-8", buffering=1)
        w.recv = os.fdopen(r2, "r", encoding="utf-8")
        msg = self._read(w)
        if msg is None or "error" in msg:
            tail = (self.dir / f"{w.fid}-{w.prid}.log").read_text(encoding="utf-8", errors="replace")[-1500:]
            return self._failed(w, (msg or {}).get("error") or f"the worker ended before its script did:\n{tail}")
        if msg.get("protocol") != PROTOCOL or msg.get("version") != __version__:
            return self._failed(w, f"its producer runs idofig {msg.get('version')}, this engine {__version__}: warm "
                                   "edits need the same idofig on both sides")
        rss = _rss_of(w.proc.pid)
        if rss > MAX_RSS_MB:
            return self._failed(w, f"its live figures take {rss:.0f} MB, more than the {MAX_RSS_MB} MB a warm "
                                   "producer may hold")
        # The birth gate: what the worker's own run drew equals what a build published, for every panel
        # the lock says is fresh. A worker that cannot reproduce the build would only ever preview wrong.
        fresh = {p.id for p in figure_status(self.project, w.fid).panels if p.state == "fresh"}
        for pid in msg["panels"]:
            pub = self.project.panel_dir(w.fid, pid) / "panel.svg"
            mine = birth / pid / "panel.svg"
            if pid in fresh and mine.is_file() and mine.read_bytes() != pub.read_bytes():
                self._record(w.fid, w.prid, "run", w.shared, pid,
                             f"its script run under the warm worker draws {pid!r} otherwise than a build")
                return self._failed(w, f"its script run under the warm worker draws {pid!r} otherwise than a build")
        shutil.rmtree(birth, ignore_errors=True)
        w.panels, w.rss_mb, w.state = msg["panels"], rss, "ready"
        self.notify({"event": "warm.ready", "figure": w.fid, "producer": w.prid,
                     "seconds": round(time.perf_counter() - t0, 3), "rss_mb": w.rss_mb})
        self._serve_waiting(w)

    def _read(self, w: _Worker) -> dict | None:
        try:
            line = w.recv.readline()
        except (OSError, ValueError):
            return None
        return json.loads(line) if line else None

    def _failed(self, w: _Worker, reason: str) -> None:
        w.failed = True
        self._stop(w, reason)
        self.notify({"event": "warm.failed", "figure": w.fid, "producer": w.prid, "reason": reason})
        batch, w.waiting = w.waiting, []
        self._deliver(w.fid, batch, {p: {"state": "refused", "reason": f"not warm: {reason}"}
                                     for _, ps, _ in batch for p in ps}, {})

    def _stop(self, w: _Worker, reason: str) -> None:
        if w.state == "stopped":
            return
        w.state, w.reason = "stopped", reason
        for f in (w.send, w.recv):
            try:
                f and f.close()
            except OSError:
                pass
        if w.proc is not None and w.proc.poll() is None:
            w.proc.terminate()
            try:
                w.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                w.proc.kill()
                w.proc.wait()

    def _evict(self) -> None:
        live = sorted((w for w in self.workers.values() if w.state != "stopped"), key=lambda w: w.used)
        for w in live[:max(0, len(live) - MAX_WORKERS)]:
            self._stop(w, f"more than {MAX_WORKERS} producers were warm; it was used least recently")
            self.notify({"event": "warm.stopped", "figure": w.fid, "producer": w.prid, "reason": w.reason})

    def stop(self, fid: str | None = None) -> list[str]:
        with self.lock:
            out = []
            for (f, p), w in list(self.workers.items()):
                if fid is None or f == fid:
                    if w.state != "stopped":
                        out.append(p)
                    self._stop(w, "stopped")
                    del self.workers[(f, p)]
            return out

    def close(self) -> None:
        self.stop()
        for t in self.timers.values():
            t.cancel()
        shutil.rmtree(self.dir, ignore_errors=True)

    # -- saving
    def save(self, rid, fid: str, panels: list[str] | None) -> None:
        """Re-save ``panels`` of ``fid`` warm (default: its stale ones) and answer ``rid`` once saved."""
        from . import spec as S
        from .build import figure_status

        st = {p.id: p for p in figure_status(self.project, fid).panels}
        doc = S.load_figure(self.project.figure_json(fid))
        wanted = panels if panels is not None else [p for p, s in st.items() if s.state in {"stale", "missing"}]
        answer: dict = {}
        by_worker: dict[str, list[str]] = {}
        for pid in wanted:
            s = st.get(pid)
            pr = S.producer_of(doc, pid)
            if s is None or pr is None:
                answer[pid] = {"state": "refused", "reason": "no producer draws it"}
            elif s.state == "fresh":
                answer[pid] = {"state": "fresh"}
            else:
                by_worker.setdefault(pr["id"], []).append(pid)
        pending = []
        for prid, pids in by_worker.items():
            state = self.start(fid, prid)
            if state.startswith("not warm") or state.startswith("no producer"):
                answer.update({p: {"state": "refused", "reason": state} for p in pids})
                continue
            w = self.workers[(fid, prid)]
            _, pr, shared = self._producer(fid, prid)
            kinds = diverged(self.project, fid, prid, shared)
            if "size" in kinds and w.state != "stopped" and w.sizes != _sizes(doc, pr):
                # This script reads its size: figures made at the old one draw a style change otherwise
                # too (measured on four real figures, each placing its axes in mm from its width).
                with self.lock:
                    self._stop(w, "its panels were resized and its script draws from its size: it runs again")
                state = self.start(fid, prid)
                w = self.workers[(fid, prid)]
            ok = []
            for p in pids:
                kind = self._kind(fid, p, doc)
                if kind in kinds:
                    answer[p] = {"state": "refused", "reason": f"not previewed: {kinds[kind]['reason']}"}
                else:
                    ok.append(p)
            if not ok:
                continue
            if w.state == "starting":
                answer.update({p: {"state": "starting"} for p in ok})
                continue
            pending.append((w, ok))
        if not pending:
            self.reply(rid, {"figure": fid, "panels": answer})
            return
        box = {"left": len(pending), "answer": answer}
        for w, ok in pending:
            w.waiting.append((rid, ok, box))
            threading.Thread(target=self._serve_waiting, args=(w,), daemon=True).start()

    def _kind(self, fid: str, pid: str, doc: dict) -> str:
        """What changed since the panel was last built: its ``size`` (place w/h), else its ``style``."""
        from .build import _panel_own, read_lock

        entry = read_lock(self.project, fid)["panels"].get(pid) or {}
        return "size" if _panel_own(self.project, fid, doc, pid)["size"] != entry.get("size") else "style"

    def _serve_waiting(self, w: _Worker) -> None:
        """Answer every request waiting on ``w`` with one save of the union of their panels: a drag sends
        many values, the files hold the latest, and one save of them answers all."""
        if not w.lock.acquire(blocking=False):
            return  # the thread holding it takes these too
        try:
            while w.waiting and w.state == "ready":
                batch, w.waiting = w.waiting, []
                pids = sorted({p for _, ps, _ in batch for p in ps})
                out = self.dir / w.fid
                w.used = time.monotonic()
                try:
                    w.send.write(json.dumps({"save": pids, "out": str(out)}) + "\n")
                    msg = self._read(w)
                except (OSError, ValueError):
                    msg = None
                if msg is None:
                    self._failed(w, "the worker ended (it may have run out of memory)")
                    msg = {"saved": {}, "refused": {p: "the worker ended" for p in pids}}
                w.rss_mb = _rss_of(w.proc.pid) if w.state == "ready" else w.rss_mb
                done = self._results(w, msg)
                self._deliver(w.fid, batch, done, {**self._preview(w.fid), "confirm_after_s": CONFIRM_AFTER_S})
                if w.rss_mb > MAX_RSS_MB:
                    self._failed(w, f"its live figures grew to {w.rss_mb:.0f} MB, past {MAX_RSS_MB} MB")
        finally:
            w.lock.release()
        if w.waiting and w.state == "ready":
            self._serve_waiting(w)

    def _deliver(self, fid: str, batch: list, done: dict, extra: dict) -> None:
        """Answer each request of ``batch`` once every worker it waits on has answered its panels."""
        for rid, ps, box in batch:
            box["answer"].update({p: done[p] for p in ps if p in done})
            box["left"] -= 1
            if not box["left"]:
                self.reply(rid, {"figure": fid, "panels": box["answer"], **extra})

    def _results(self, w: _Worker, msg: dict) -> dict[str, dict]:
        from . import spec as S
        from .fsutil import rel

        doc = S.load_figure(self.project.figure_json(w.fid))
        out = {}
        for pid, why in msg.get("refused", {}).items():
            out[pid] = {"state": "refused", "reason": why}
        with self.lock:
            figs = self.results.setdefault(w.fid, {})
            for pid, r in msg.get("saved", {}).items():
                d = self.dir / w.fid / pid
                res = {"state": "warm", "svg": rel(d / "panel.svg", self.project.root),
                       "manifest": rel(d / "manifest.json", self.project.root), "seconds": r["seconds"],
                       "kind": self._kind(w.fid, pid, doc)}
                out[pid] = res
                if not r["raced"]:  # edited while saving: a newer save is coming, this one confirms nothing
                    figs[pid] = {**res, "producer": w.prid, "shared": w.shared, "svg_sha": r["svg_sha"],
                                 "style": r["style"], "size": r["size"], "at": time.time()}
            if msg.get("saved"):
                if (t := self.timers.get(w.fid)) is not None:
                    t.cancel()
                t = threading.Timer(CONFIRM_AFTER_S, self.schedule_confirm, args=(w.fid,))
                t.daemon = True
                self.timers[w.fid] = t
                t.start()
        return out

    def _preview(self, fid: str) -> dict:
        """figure.svg as it would be with the warm panels, under the server's warm directory."""
        from .compose import compose
        from .fsutil import rel, write_atomic

        dirs = {pid: self.dir / fid / pid for pid in self.results.get(fid, {})}
        try:
            res = compose(self.project, fid, write=False, panel_dirs=dirs)
        except Exception as exc:  # noqa: BLE001 — a preview that cannot be composed is said, nothing else
            return {"preview": None, "preview_error": str(exc)}
        path = self.dir / fid / "figure.svg"
        write_atomic(path, res.svg)
        return {"preview": rel(path, self.project.root)}

    # -- confirmation
    def pending(self, fid: str | None = None) -> list[str]:
        with self.lock:
            return sorted(f for f, r in self.results.items() if r and (fid is None or f == fid))

    def unconfirmed(self, fid: str) -> dict[str, dict]:
        with self.lock:
            return {p: {"state": "unconfirmed", "svg": r["svg"], "manifest": r["manifest"], "kind": r["kind"]}
                    for p, r in self.results.get(fid, {}).items()}

    def after_build(self, fid: str) -> None:
        """A build of ``fid`` ran its scripts cold: each warm result drawn from the files the build drew
        from is confirmed when the bytes are equal, and replaced — the divergence remembered — when not."""
        from .build import read_lock
        from .fsutil import sha256_file
        from .transfer import journal

        if (t := self.timers.pop(fid, None)) is not None:
            t.cancel()
        lock = read_lock(self.project, fid)
        confirmed, replaced = [], {}
        with self.lock:
            results = self.results.pop(fid, {})
        for pid, r in results.items():
            entry = lock["panels"].get(pid) or {}
            if entry.get("style") != r["style"] or entry.get("size") != r["size"] or entry.get("shared") != r["shared"]:
                continue  # drawn from other files than the build drew from (edited since, or the build failed)
            if sha256_file(self.project.panel_dir(fid, pid) / "panel.svg") == r["svg_sha"]:
                confirmed.append(pid)
            else:
                replaced.setdefault((r["producer"], r["kind"], r["shared"]), []).append(pid)
        if confirmed:
            self.notify({"event": "warm.confirmed", "figure": fid, "panels": sorted(confirmed)})
        for (prid, kind, shared), pids in replaced.items():
            reason = (f"a run of its script draws {', '.join(map(repr, sorted(pids)))} otherwise than the warm "
                      f"preview after {KIND_WORDS[kind]} (the script reads its size or state the live figure "
                      "kept), so such changes are shown once the script runs")
            self._record(fid, prid, kind, shared, sorted(pids)[0], reason)
            journal(self.project, "warm.diverged", figure=fid, producer=prid, kind=kind, panels=sorted(pids))
            self.notify({"event": "warm.diverged", "figure": fid, "producer": prid, "panels": sorted(pids),
                         "kind": kind, "reason": reason})

    def _record(self, fid: str, prid: str, kind: str, shared: str, pid: str, reason: str) -> None:
        from .fsutil import write_json

        with self.lock:
            doc = divergences(self.project)
            doc.setdefault(fid, {}).setdefault(prid, {})[kind] = {
                "fingerprint": shared, "panel": pid, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "reason": reason}
            write_json(_record_path(self.project), doc)


def _sizes(doc: dict, pr: dict) -> dict:
    from . import spec as S

    return {pid: [(S.panel_entry(doc, pid) or {}).get("place", {}).get(k) for k in ("w", "h")] for pid in pr["panels"]}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


if __name__ == "__main__":
    sys.exit(worker(sys.argv[1:]))
