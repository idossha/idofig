"""Edits land warm (0.22.0, SPEC.md *Edits land warm*): a style or size change is re-saved from the
producer's live matplotlib figures, kept by a worker process after its script ran, instead of running
the script again — and a run of the script then confirms it.

Two halves in one module:

* the **worker** (``python -m idofig.warm RFD WFD IDLE_S SCRIPT [ARGS…]``), run with the producer's
  interpreter in the environment a build gives it: it runs the script once (its saves go to a private
  directory), keeps the figures each ``idofig.save`` wrote, and re-saves panels on request, reading
  figure.json and style.json fresh. It imports matplotlib only when the script does; it is never
  imported by the engine.
* the **pool** (:class:`Warm`), the server's side: standard library only (rule 7). It starts, feeds,
  bounds and stops workers, writes their results under ``.idofig/warm/<server pid>-<nonce>/`` — never
  where a build's panels are — and, after a build of the figure, compares each warm result with what the
  run of the script drew: equal, it is confirmed; different, the run's result is the build and the engine
  remembers that this producer's warm path diverged for that panel and kind of change
  (``.idofig/warm.json``).

Nothing warm is ever recorded as fresh: panel.svg, manifest.json, the lock and figure.svg are written
only by a build, so a crash leaves the panel stale, never fresh with an unconfirmed drawing.

Every warm result carries a ``seq`` (0.23.0), and ends in exactly one event naming it: ``warm.confirmed``,
``warm.diverged`` or ``warm.dropped`` (a newer save of the panel replaced it, it was edited while saved,
the confirming build failed or never drew it from its files).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import select
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

# Measured on five real figures (SPEC.md, *Edits land warm*).
CONFIRM_AFTER_S = 1.5  # a run of the script confirms the warm results once a figure's edits pause this long
IDLE_S = 600  # a worker no edit has used for ten minutes exits
# Scripts booting at once (0.29.0): 0.28.1 booted every producer a prewarm named together, and a figure's eight
# never-measured cortex producers each took ~30 s of CPU and over 1 GB before the budget could count one. A
# producer never measured boots alone (UNKNOWN_BOOTS_ALONE): its memory is what the budget cannot yet see.
MAX_BOOTS = 2
EDIT_PRIORITY = 1000  # a producer a save waits on boots before any a prewarm asked for (warm_start `priority`, 0-100)
MAX_WORKERS = 8  # live producers per server (0.28.0: 3 — one three-producer figure evicted every other); memory is the bound that matters (budget_mb)
# A script that has not saved its panels by then is given up on (a producer's `timeout_s` wins, as for a
# cold run): the slowest real producer measured booted in 35 s.
BOOT_TIMEOUT_S = 300
SAVE_TIMEOUT_S = 120  # one warm save (of every panel asked): the slowest measured, 12 mesh panels, ~22 s
# A save asked while its worker boots waits for it this long, then answers `starting` (0.31.0: it answered at
# once, a client then ran the script cold beside the booting worker — the script ran twice for one edit). The
# slowest real producer measured booted in 35 s.
BOOT_WAIT_S = 45
# The resident memory all of a server's warm workers may hold together, as a share of the machine's
# physical memory, unless IDOFIG_WARM_MB sets it (SPEC.md, *Bounds*).
MEMORY_SHARE = 0.25
# Re-applied from scratch by every save (a save's Undo, `forget_offsets`): may be removed from style.json
# between two warm saves. Every other override is set with matplotlib's setter and stays set on the live
# figure (SPEC.md, *All of this lasts one save*), so removing one cannot be previewed warm.
PER_SAVE = {"dx_mm", "dy_mm", "scale", "rotate", "w_mm", "h_mm", "ncols", "order", "vertices"}
PROTOCOL = 2
# Why a producer is not warm or a panel not previewed (SPEC.md lists them with their words).
CODES = ("no-producer", "not-a-script", "version", "failed", "timeout", "memory", "diverged", "removed-override",
         "stopped", "unreadable", "not-saved", "error", "unavailable", "not-reversible")
REMEMBERED_FAILURES = ("failed", "timeout")  # a script's own failure at boot, remembered with its cost (0.24.0)
# How long a remembered failure is honoured (0.24.1): its cause may lie outside the fingerprint (machine load, a
# data file it does not list), and a failing boot costs at most BOOT_TIMEOUT_S once an hour.
FAILURE_MEMORY_S = 3600
RETRY_WORDS = "remembered for an hour; warm_start with retry: true tries again now"
DROPPED = ("superseded", "raced", "failed", "undecided")  # why a warm result ends without a decision
KEPT_RECORDS = 256  # entries of each kind in .idofig/warm.json, the newest
_TIMEOUT = object()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rss_of(pid: int) -> float:
    """A worker's resident memory now, in MB (`ps`; 0 when it cannot be read). Not its peak
    (`ru_maxrss`): a script that peaks at 1.6 GB while computing keeps far less once it has drawn.
    shortcut: the worker's own process only — a child process its script left running is not counted
    (SPEC.md, *Bounds*); sum the process group if a producer ever keeps one."""
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout
        return round(int(out.strip()) / 1024, 1)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def budget_mb() -> float:
    """What a server's warm workers may hold together, in MB: ``IDOFIG_WARM_MB``, else MEMORY_SHARE of the
    machine's physical memory (2048 when it cannot be read)."""
    env = os.environ.get("IDOFIG_WARM_MB")
    if env:
        try:
            if (v := float(env)) > 0:
                return v
        except ValueError:
            pass
    try:
        return round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**20 * MEMORY_SHARE)
    except (ValueError, OSError, AttributeError):
        return 2048.0


def _line(text: str, n: int = 300) -> str:
    """A reason made one bounded line: it reaches a GUI and an agent's context."""
    s = " ".join(str(text).split())
    return s if len(s) <= n else s[: n - 1] + "…"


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


def _peak_mb() -> float:
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / 2**20 if sys.platform == "darwin" else peak / 1024, 1)  # bytes on macOS, KB elsewhere


def worker(argv: list[str]) -> int:
    rfd, wfd, idle, script, args = int(argv[0]), int(argv[1]), float(argv[2]), argv[3], argv[4:]
    out = os.fdopen(wfd, "w", encoding="utf-8", buffering=1)
    send = lambda obj: out.write(json.dumps(obj) + "\n")  # noqa: E731
    # What the script can see of this process before it runs (SPEC.md, *What a script can observe*):
    # idofig's standard-library modules, never matplotlib or numpy — `idofig.draw` imports neither.
    from . import draw
    from . import spec as S
    from ._version import __version__
    from .units import mm_to_in

    from . import styling

    kept: dict[str, tuple] = {}
    # Each restyled artist as its script left it (0.28.0): a save puts the reversible properties back first,
    # so an override removed since is previewed, not refused (styling.REVERSIBLE).
    styling.ORIGINALS = {}
    kinds: dict[str, dict] = {}  # panel → {part: kind}, from the manifest its last save wrote, else its build's

    def kinds_of(pid: str, ctx, manifest: str | None = None) -> dict:
        if manifest is None and pid in kinds:
            return kinds[pid]
        try:
            # before its first warm save, the build's manifest: a part's kind is the script's, whatever its style
            text = manifest if manifest is not None else (ctx.project.panel_dir(ctx.figure_id, pid) / "manifest.json").read_text(encoding="utf-8")
            parts = json.loads(text).get("parts", {})
            # A mappable a colorbar follows is put back too (0.31.0): its colorbar keeps the script's ticks through
            # the colormap set again (styling._keeping_ticks); 0.28–0.30 refused it ("0" drawn "0.00").
            kinds[pid] = {n: "colorbar-solids" if p.get("role") == "colorbar-solids" else p.get("kind")
                          for n, p in parts.items()}
        except (OSError, ValueError, AttributeError, TypeError):
            kinds[pid] = {}
        return kinds[pid]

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
    except BaseException as exc:  # noqa: BLE001 — told to the engine, which runs the script cold
        traceback.print_exc()  # into the worker's log, whole
        send({"error": f"the script failed: {type(exc).__name__}: {exc}"})
        return 1
    seconds = time.perf_counter() - t0
    if not kept:
        send({"error": "the script saved no panel"})
        return 1
    applied = {pid: _keys(S.load_style(ctx.project.panel_dir(ctx.figure_id, pid) / "style.json"))
               for pid, (ctx, *_) in kept.items()}
    mpl = sys.modules.get("matplotlib")
    send({"ready": True, "protocol": PROTOCOL, "version": __version__, "panels": sorted(kept),
          "seconds": round(seconds, 3), "matplotlib": getattr(mpl, "__version__", None), "peak_mb": _peak_mb()})

    def one(pid: str, d: Path, render: tuple | None = None) -> dict:
        """Save ``pid`` from its live figure into ``d``: from its files, or — a render, ``(raw, size_mm)`` — from
        ``raw`` (style.json's bytes as an edit would write them; None: no style) at ``size_mm`` (None: its place's).
        A refusal is ``{code, reason}``."""
        raw, size_mm = render or (None, None)
        from .fsutil import write_atomic

        if pid not in kept:
            return {"code": "not-saved", "reason": "its script did not save it in this worker"}
        ctx, fig, where = kept[pid]
        path = ctx.project.panel_dir(ctx.figure_id, pid) / "style.json"
        try:
            before = path.read_bytes() if path.is_file() else None
            style = S.load_style(path) if render is None else S.parse_style(path, raw)
            entry = S.panel_entry(S.load_figure(ctx.project.figure_json(ctx.figure_id)), pid)
        except Exception as exc:  # noqa: BLE001 — an invalid file: the run of the script says so
            return {"code": "unreadable", "reason": f"cannot read its files ({exc})"}
        known = kinds_of(pid, ctx)
        kind = lambda a: None if "*" in a else known.get(a, "")  # noqa: E731
        gone = sorted(f"{a}.{b}" for a, b in applied[pid] - _keys(style) if not styling.reversible(kind(a), b))
        if gone:
            # The live figure still draws what a removed override set: previewing it would be wrong.
            return {"code": "removed-override", "reason": (
                f"style overrides were removed ({', '.join(gone[:4])}), which a live figure keeps drawing: it is "
                "shown once the script runs")}
        if render is not None:  # a render sets nothing a later save could not put back
            sticky = sorted(f"{a}.{b}" for a, b in _keys(style) - applied[pid] if not styling.reversible(kind(a), b))
            if sticky:
                return {"code": "not-reversible", "reason": (
                    f"{', '.join(sticky[:4])} would stay set on the live figure after the render: render it by saving")}
        w_mm, h_mm = size_mm or (entry["place"]["w"], entry["place"]["h"])
        t = time.perf_counter()
        try:
            fig._idofig["size_in"] = (mm_to_in(w_mm), mm_to_in(h_mm))
            _restore(where)
            styling.revert_overrides()
            svg, manifest = draw._save_one(ctx, pid, fig, rep := draw.SaveReport(), *(() if render is None else (raw,)))
            kinds_of(pid, ctx, manifest)
        except Exception as exc:  # noqa: BLE001
            return {"code": "error", "reason": f"the warm save failed ({type(exc).__name__}: {exc})"}
        after = path.read_bytes() if path.is_file() else None
        d.mkdir(parents=True, exist_ok=True)
        write_atomic(d / "panel.svg", svg)
        write_atomic(d / "manifest.json", manifest)
        applied[pid] = _keys(style)  # every key removed since was put back (else refused above)
        return {"seconds": round(time.perf_counter() - t, 3), "svg_sha": _sha(svg.encode("utf-8")),
                # which style and size it drew: a run of the script is compared with it only for these
                "style": rep.drew[pid]["style"], "size": [  # the bytes it applied (0.26.3)
                    round(float(w_mm), 3), round(float(h_mm), 3)],
                "raced": before != after}

    parent = os.getppid()
    inp = os.fdopen(rfd, "r", encoding="utf-8")
    idle_since = time.monotonic()
    while True:
        ready, _, _ = select.select([inp], [], [], min(5.0, idle))
        if not ready:  # never outlives the engine, nor idles forever
            if os.getppid() != parent:
                return 0
            if time.monotonic() - idle_since > idle:
                # said, so the engine's next save reads a stop, not a failure (0.31.0: it read EOF as `failed`,
                # remembered for an hour, and every edit of the producer waited for its script)
                send({"bye": "idle"})
                return 0
            continue
        line = inp.readline()
        if not line:
            return 0  # the engine closed the pipe: it stopped, or stopped this worker
        req = json.loads(line)
        if req.get("quit"):
            return 0
        idle_since = time.monotonic()
        if "render" in req:  # 0.31.0: a hypothetical size or style, drawn by the code a save runs, written nowhere
            pid = req["render"]
            raw = None if req["style"] is None else req["style"].encode("utf-8")
            got = one(pid, Path(req["out"]), (raw, req.get("size")))
            send({"rendered": got} if "code" not in got else {"refused": got})
            continue
        saved, refused = {}, {}
        for pid in req["save"]:
            got = one(pid, Path(req["out"]) / pid)
            (refused if "code" in got else saved)[pid] = got
        send({"saved": saved, "refused": refused})


# ----------------------------------------------------------------------------- what is remembered


def _record_path(project) -> Path:
    return project.state_dir / "warm.json"


def _read_record(project) -> dict:
    """``.idofig/warm.json`` (schema 2, 0.23.0): ``{schema, diverged: {"<fig>/<producer>/<panel>/<kind>":
    {fingerprint, versions, panel, at, reason}}, costs: {"<fig>/<producer>": {fingerprint, versions,
    seconds, rss_mb, at}}}``. Anything else — a 0.22 file, a corrupt one — reads as empty."""
    from .fsutil import read_json

    try:
        doc = read_json(_record_path(project))
    except (FileNotFoundError, ValueError, OSError):
        return {"schema": 2, "diverged": {}, "costs": {}}
    if not isinstance(doc, dict) or doc.get("schema") != 2:
        return {"schema": 2, "diverged": {}, "costs": {}}
    return {"schema": 2, **{k: v if isinstance(v := doc.get(k), dict) else {} for k in ("diverged", "costs")}}


def _update_record(project, change) -> None:
    """Read, change and write ``.idofig/warm.json`` under a file lock, so two servers never lose each
    other's entries (0.22 read-modified-wrote under an in-process lock); each kind keeps its newest
    KEPT_RECORDS entries, of figures that still exist."""
    from .fsutil import dump_json, write_atomic

    with open(project.state_dir / "warm.lock", "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            doc = _read_record(project)
            change(doc)
            for kind in ("diverged", "costs"):
                items = [(k, v) for k, v in doc[kind].items() if isinstance(v, dict)
                         and project.figure_json(k.split("/")[0]).is_file()]
                items.sort(key=lambda kv: str(kv[1].get("at", "")))
                doc[kind] = dict(items[-KEPT_RECORDS:])
            write_atomic(_record_path(project), dump_json(doc))
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def built_versions(project, fid: str, prid: str) -> dict:
    """The idofig and matplotlib a producer's last build ran under (the lock's ``built_with``): with its
    input fingerprint, what a remembered divergence or cost holds for. An upgrade, once built, forgets it."""
    from .build import _versions, read_lock

    return _versions(read_lock(project, fid), prid)


def _records(project, extra: dict | None) -> dict:
    """``.idofig/warm.json`` with ``extra`` (a server's records it could not write, 0.24.0) over it."""
    doc = _read_record(project)
    for kind in ("diverged", "costs"):
        doc[kind].update((extra or {}).get(kind, {}))
    return doc


def diverged(project, fid: str, prid: str, shared: str, versions: dict | None = None,
             extra: dict | None = None) -> dict[tuple[str, str], dict]:
    """``{(panel, kind): {fingerprint, versions, panel, at, reason}}``: where a run of this producer's script
    drew otherwise than its warm preview, for the inputs and versions it has now (``panel`` ``*``: the
    whole producer — its worker's own run drew a fresh panel otherwise)."""
    versions = built_versions(project, fid, prid) if versions is None else versions
    out = {}
    for key, v in _records(project, extra)["diverged"].items():
        parts = key.split("/")
        if (len(parts) == 4 and parts[:2] == [fid, prid] and isinstance(v, dict) and v.get("fingerprint") == shared
                and v.get("versions") == versions):
            out[(parts[2], parts[3])] = v
    return out


def remembered_cost(project, fid: str, prid: str, shared: str, extra: dict | None = None) -> dict | None:
    """What keeping this producer warm cost — ``{fingerprint, versions, seconds, rss_mb, at, failed?}`` —
    for its inputs and versions now; ``failed`` (0.24.0): ``{code, reason, at_s}`` of its script's failure at boot
    (``at_s``, 0.24.1: when, in seconds since the epoch; honoured FAILURE_MEMORY_S)."""
    v = _records(project, extra)["costs"].get(f"{fid}/{prid}")
    return v if isinstance(v, dict) and v.get("fingerprint") == shared \
        and v.get("versions") == built_versions(project, fid, prid) else None


KIND_WORDS = {"style": "a style change", "size": "a size change", "run": "any change"}


# ----------------------------------------------------------------------------- the pool (the server's side)


class _Worker:
    def __init__(self, fid: str, prid: str, shared: str):
        self.fid, self.prid, self.shared = fid, prid, shared
        self.proc: subprocess.Popen | None = None
        self.rfd: int | None = None  # worker → engine, read with a deadline (`_read`)
        self.wfd: int | None = None  # engine → worker
        self.buf = b""
        self.reading = False  # a thread is reading rfd: it closes the pipes once the worker is stopped
        self.state = "starting"  # starting | ready | stopped
        self.reason: str | None = None
        self.code: str | None = None
        self.failed = False  # stopped because it cannot be warm (not idle, evicted or stopped): not started again
        self.failed_at = 0.0  # when (time.time()): a REMEMBERED_FAILURES code is tried again FAILURE_MEMORY_S later
        self.panels: list[str] = []
        self.used = time.monotonic()
        self.rss_mb = 0.0
        self.versions: dict = {}
        self.restart = False  # its live figure keeps a removed override: run its script again
        self.lock = threading.Lock()  # one request at a time
        self.waiting: list = []  # (rid, panels, box) asked while it was busy: answered by one save
        self.sizes: dict = {}  # its panels' sizes when its script ran: what its live figures were made at
        self.known_mb = 0.0  # its remembered resident memory, counted against the budget while it starts
        self.priority = 0  # its place in the boot queue: higher boots first (EDIT_PRIORITY: a save waits on it)
        self.boot: tuple | None = None  # (doc, pr, argv) while it waits in the queue to boot


def _refused(code: str, reason: str) -> dict:
    assert code in CODES, code
    return {"state": "refused", "code": code, "reason": _line(reason)}


class Warm:
    """The server's warm workers, their results and their confirmation (see the module docstring)."""

    def __init__(self, project, notify, reply, schedule_confirm):
        self.project = project
        self.notify, self.reply, self.schedule_confirm = notify, reply, schedule_confirm
        self.workers: dict[tuple[str, str], _Worker] = {}
        self.results: dict[str, dict[str, dict]] = {}  # figure → panel → its latest warm result
        self.timers: dict[str, threading.Timer] = {}
        self.queue: list[_Worker] = []  # starting, waiting for a boot slot (MAX_BOOTS), in the order they asked
        self.booting: set[_Worker] = set()
        self.edited: set[tuple[str, str]] = set()  # the producers the latest save waited on: never evicted for another
        # Increases across servers (0.24.0): microseconds since the epoch when the server started, then one
        # per result — a server never makes a thousand results a millisecond, so a later server's seqs are
        # all above an earlier one's (0.23 started at 0, and a GUI read a new server's events as old).
        self.seq = time.time_ns() // 1000
        self.lock = threading.RLock()
        self.mem: dict = {"diverged": {}, "costs": {}}  # records .idofig/warm.json would not take (0.24.0)
        self.unpersisted = False
        self.unavailable: str | None = None  # why warm cannot run in this server at all (0.24.0)
        self._owner = None
        try:
            self.dir, self._owner = _own_dir(project.state_dir / "warm")
        except OSError as exc:
            # Warm is an optimisation: the server starts, and every warm request is refused, saying why
            # (0.23 raised here, and the whole server failed to start on a read-only .idofig).
            self.dir = project.state_dir / "warm" / "unavailable"
            self.unavailable = _line(f"its directory cannot be made or locked ({exc})")
            return
        try:
            for d in self.dir.parent.iterdir():  # a dead server's previews: never read, removed
                if d != self.dir and d.is_dir() and _dead(d):
                    shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass  # left for the next server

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
            return f"its run ({_line(' '.join(pr['run']), 120)}) is not an interpreter followed by a script"
        return [argv[0], "-m", "idofig.warm", "{rfd}", "{wfd}", str(IDLE_S), *argv[1:]]

    # -- workers
    def start(self, fid: str, prid: str, retry: bool = False, priority: int = 0) -> tuple[str, str | None]:
        """Start the producer's worker unless it runs or cannot: ``(its state, None)``, or
        ``("not warm: why", code)``. ``retry`` ignores a remembered boot failure (never the memory budget).
        Its script boots when a slot is free (``MAX_BOOTS``), higher ``priority`` first; one still queued is
        moved up when asked again with a higher one (an edit of its panel: ``EDIT_PRIORITY``)."""
        if self.unavailable is not None:
            return f"not warm: {self.unavailable}", "unavailable"
        doc, pr, shared = self._producer(fid, prid)
        if pr is None:
            return f"not warm: no producer {prid!r}", "no-producer"
        key = (fid, prid)
        with self.lock:
            w = self.workers.get(key)
            if w is not None and w.state != "stopped" and w.shared == shared:
                if priority > w.priority:
                    w.priority = priority
                    self._pump()  # queued still: moved up (the lock is re-entrant)
                return w.state, None
            if w is not None and w.failed and w.shared == shared:
                if w.code not in REMEMBERED_FAILURES:  # until its script or inputs change: it would fail again
                    return f"not warm: {w.reason}", w.code
                if not retry and time.time() - w.failed_at < FAILURE_MEMORY_S:
                    return f"not warm: {w.reason} ({RETRY_WORDS})", w.code
            if w is not None:
                self._stop(w, "its script or inputs changed")
            if (d := diverged(self.project, fid, prid, shared, extra=self.mem).get(("*", "run"))) is not None:
                return f"not warm: {d['reason']}", "diverged"
            argv = self._argv(pr)
            if isinstance(argv, str):
                return f"not warm: {argv}", "not-a-script"
            # Known to exceed the budget, for these inputs and versions: refused without running it (0.23.0:
            # 0.22 ran a 35 s, 2 GB producer in full after every server start to learn it again).
            cost = remembered_cost(self.project, fid, prid, shared, extra=self.mem)
            if cost is not None and (cost.get("rss_mb") or 0) > (budget := budget_mb()):
                return (f"not warm: its live figures took {cost['rss_mb']:.0f} MB when last measured ({cost['at']}), "
                        f"more than the {budget:.0f} MB warm workers may hold (IDOFIG_WARM_MB sets it)"), "memory"
            # Its script failed at boot for these inputs and versions, within the last FAILURE_MEMORY_S (0.24.0:
            # 0.23 ran it once more in every new server to learn it again; 0.24.1: 0.24.0 refused it for good).
            failed = (cost or {}).get("failed")
            at_s = failed.get("at_s") if isinstance(failed, dict) else None
            if (not retry and isinstance(failed, dict) and failed.get("code") in REMEMBERED_FAILURES
                    and isinstance(at_s, (int, float)) and time.time() - at_s < FAILURE_MEMORY_S):
                return (f"not warm: {failed.get('reason')} (when last run, {cost.get('at')}; {RETRY_WORDS})",
                        failed["code"])
            w = _Worker(fid, prid, shared)
            w.sizes = _sizes(doc, pr)
            w.known_mb = float((cost or {}).get("rss_mb") or 0)
            w.priority, w.boot = priority, (doc, pr, argv)
            self.workers[key] = w
            self.queue.append(w)
            self._evict()
            self._fit_budget(keep=w)
        self._pump()
        return "starting", None

    def _pump(self) -> None:
        """Boot the queued workers a slot is free for, highest priority first (in the order asked among equals),
        never past the head: a later, smaller producer never overtakes the one the author selected. A producer
        whose memory was never measured boots with no other booting, and none boots beside it."""
        with self.lock:
            self.queue = [w for w in self.queue if w.state != "stopped"]
            self.queue.sort(key=lambda w: -w.priority)  # stable: the order asked among equals
            go = []
            # a worker stopped while booting holds no slot: its process is ended, its thread only tidies up
            booting = [b for b in self.booting if b.state != "stopped"]
            while self.queue and len(booting) < MAX_BOOTS:
                w = self.queue[0]
                if any(not b.known_mb for b in booting) or (not w.known_mb and booting):
                    break
                self.queue.pop(0)
                self.booting.add(w)
                booting.append(w)
                go.append(w)
        for w in go:
            doc, pr, argv = w.boot
            w.boot = None
            threading.Thread(target=self._boot, args=(w, doc, pr, argv), daemon=True,
                             name=f"warm-{w.fid}-{w.prid}").start()

    def _boot(self, w: _Worker, doc: dict, pr: dict, argv: list[str]) -> None:
        """Run the worker's script and make it ready; whatever goes wrong ends in ``warm.failed`` with the
        worker stopped (0.24.0: an error here — a disk, ``figure_status`` — left it ``starting`` for ever,
        its process alive, every save answered ``starting``)."""
        # Its own (0.24.1): 0.24.0 used one per producer, and a boot thread stopped by a restart removed it
        # while the new worker's script wrote into it — the new worker's birth gate then skipped those panels.
        # id(w): unique among live workers, and this thread keeps w alive until its own is removed.
        birth = self.dir / "birth" / f"{w.fid}-{w.prid}-{id(w):x}"
        try:
            self._boot_inner(w, doc, pr, argv, birth)
        except Exception as exc:  # noqa: BLE001 — never a worker left starting
            self._failed(w, f"the worker could not be started ({type(exc).__name__}: {exc})", "error")
            self._done_reading(w)
        finally:
            shutil.rmtree(birth, ignore_errors=True)
            with self.lock:
                self.booting.discard(w)
            self._pump()

    def _boot_inner(self, w: _Worker, doc: dict, pr: dict, argv: list[str], birth: Path) -> None:
        from ._version import __version__
        from .build import figure_status, producer_env

        if w.state == "stopped":  # stopped (or its server closed) before this thread ran: nothing to make
            return
        birth.mkdir(parents=True)
        env = producer_env(self.project, w.fid, doc, pr, list(pr["panels"]), birth)  # before a pipe is open
        r1, w1 = os.pipe()  # engine → worker
        r2, w2 = os.pipe()  # worker → engine
        argv = [a.format(rfd=r1, wfd=w2) for a in argv]
        logpath = self.dir / f"{w.fid}-{w.prid}.log"
        t0 = time.perf_counter()
        try:
            with open(logpath, "w", encoding="utf-8") as log:
                proc = subprocess.Popen(argv, cwd=self.project.root, pass_fds=(r1, w2), stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=subprocess.STDOUT, env=env)
        except OSError as exc:
            for fd in (r1, w1, r2, w2):
                os.close(fd)
            return self._failed(w, f"cannot start {argv[0]!r}: {exc}", "failed")
        os.close(r1)
        os.close(w2)
        with self.lock:
            w.proc, w.wfd, w.rfd, w.reading = proc, w1, r2, True
            stopped = w.state == "stopped"  # stopped while it started (0.22 set it ready regardless)
        if stopped:
            self._kill(proc)
            return self._done_reading(w)
        msg = self._read(w, float(pr.get("timeout_s") or BOOT_TIMEOUT_S))
        with self.lock:
            stopped = w.state == "stopped"
        if stopped:
            return self._done_reading(w)
        self._done_reading(w, keep_open=True)
        if msg is _TIMEOUT:
            return self._failed(w, f"its script did not finish within {pr.get('timeout_s') or BOOT_TIMEOUT_S:g} s",
                                "timeout", remember=True)
        if msg is None or "error" in msg:
            tail = logpath.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:] or ["no output"]
            # Remembered only when the script itself failed: a worker that ended unsaid may have been killed.
            return self._failed(w, (msg or {}).get("error") or f"the worker ended before its script did ({tail[0]})",
                                "failed", remember=msg is not None)
        if msg.get("protocol") != PROTOCOL or msg.get("version") != __version__:
            return self._failed(w, f"its producer runs idofig {msg.get('version')}, this engine {__version__}: warm "
                                   "edits need the same idofig on both sides", "version")
        # Resident memory once the script has drawn; its peak when `ps` cannot say (never skipped).
        rss = _rss_of(proc.pid) or float(msg.get("peak_mb") or 0)
        w.versions = {"idofig": msg.get("version"), "matplotlib": msg.get("matplotlib")}
        self._remember_cost(w, float(msg.get("seconds") or 0), rss)
        if rss > (budget := budget_mb()):
            return self._failed(w, f"its live figures take {rss:.0f} MB, more than the {budget:.0f} MB warm workers "
                                   "may hold (IDOFIG_WARM_MB sets it)", "memory")
        # The birth gate: what the worker's own run drew equals what a build published, for every panel
        # the lock says is fresh. A worker that cannot reproduce the build would only ever preview wrong.
        fresh = {p.id for p in figure_status(self.project, w.fid).panels if p.state == "fresh"}
        for pid in msg["panels"]:
            pub = self.project.panel_dir(w.fid, pid) / "panel.svg"
            mine = birth / pid / "panel.svg"
            if pid in fresh and mine.is_file() and mine.read_bytes() != pub.read_bytes():
                why = f"its script run under the warm worker draws {pid!r} otherwise than a build"
                self._record_divergence(w.fid, w.prid, "*", "run", w.shared, pid, why)
                return self._failed(w, why, "diverged")
        with self.lock:
            if w.state == "stopped":
                return
            w.panels, w.rss_mb, w.state = msg["panels"], rss, "ready"
        self.notify({"event": "warm.ready", "figure": w.fid, "producer": w.prid,
                     "seconds": round(time.perf_counter() - t0, 3), "rss_mb": w.rss_mb})
        self._fit_budget(keep=w)
        self._serve_waiting(w)

    def _read(self, w: _Worker, timeout: float):
        """One message from the worker: a dict, None when it ended, ``_TIMEOUT`` past ``timeout`` (0.22
        read with no deadline: a script that never finished left its worker `starting` for ever)."""
        deadline = time.monotonic() + timeout
        while b"\n" not in w.buf:
            left = deadline - time.monotonic()
            if left <= 0:
                return _TIMEOUT
            try:
                ready, _, _ = select.select([w.rfd], [], [], left)
                if not ready:
                    return _TIMEOUT
                chunk = os.read(w.rfd, 65536)
            except (OSError, ValueError, TypeError):
                return None
            if not chunk:
                return None
            w.buf += chunk
        line, w.buf = w.buf.split(b"\n", 1)
        try:
            return json.loads(line)
        except ValueError:
            return None

    def _done_reading(self, w: _Worker, keep_open: bool = False) -> None:
        with self.lock:
            w.reading = False
            if w.state == "stopped" and not keep_open:
                self._close(w)

    def _close(self, w: _Worker) -> None:
        """Close the pipes (under self.lock, by whoever reads last): closed while another thread read
        them, the fd could be reused by another file under its select."""
        for name in ("rfd", "wfd"):
            fd = getattr(w, name)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(w, name, None)

    @staticmethod
    def _kill(proc) -> None:
        """Terminate ``proc`` now and reap it on a thread of its own: callers hold the manager's lock, and
        waiting there stalled every save and status for up to 5 s (0.24.0)."""
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()

        def reap():
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()  # a stopped (SIGSTOP) or deaf worker
                proc.wait()
        threading.Thread(target=reap, daemon=True, name=f"warm-reap-{proc.pid}").start()

    def _failed(self, w: _Worker, reason: str, code: str, remember: bool = False) -> None:
        """``w`` cannot be warm (for these inputs): stopped, said, and not started again. A worker stopped
        on purpose first (warm_stop, eviction) is no failure (0.22 read its closed pipe as one, and kept it
        `not warm` until its script changed)."""
        reason = _line(reason)
        with self.lock:
            if w.state == "stopped":
                return
            w.failed, w.failed_at = True, time.time()
            self._stop(w, reason, code)
            batch, w.waiting = w.waiting, []
        if remember:  # its script's own failure: a later server refuses it, for a while, without running it (0.24.0)
            self._remember_cost(w, None, None, failed={"code": code, "reason": reason, "at_s": int(w.failed_at)})  # floored, never rounded: a time in the future would outlive its window
        self.notify({"event": "warm.failed", "figure": w.fid, "producer": w.prid, "reason": reason, "code": code,
                     "log": str(Path(self.dir.name) / f"{w.fid}-{w.prid}.log")})
        self._deliver(w.fid, batch, {p: _refused(code, f"not warm: {reason}") for _, ps, _ in batch for p in ps}, {})

    def _stop(self, w: _Worker, reason: str, code: str = "stopped") -> None:
        with self.lock:
            if w.state == "stopped":
                return
            w.state, w.reason, w.code = "stopped", reason, code
            proc = w.proc
        self._kill(proc)  # a worker still booting has none yet: _boot kills it once it has
        with self.lock:
            if not w.reading:
                self._close(w)
            waiting = bool(w.waiting)
        if waiting:  # requests that waited for it to boot: refused now, never left to their BOOT_WAIT_S
            threading.Thread(target=self._serve_waiting, args=(w,), daemon=True).start()
        self._pump()  # its boot slot, if it held one, is free

    def _evict(self) -> None:
        with self.lock:
            live = sorted((w for w in self.workers.values() if w.state != "stopped"), key=lambda w: w.used)
            spare = [w for w in live if (w.fid, w.prid) not in self.edited]  # never the one being edited
            for w in spare[:max(0, len(live) - MAX_WORKERS)]:
                self._stop(w, f"more than {MAX_WORKERS} producers were warm; it was used least recently", "stopped")
                self.notify({"event": "warm.stopped", "figure": w.fid, "producer": w.prid, "reason": w.reason,
                             "code": "evicted"})

    def _fit_budget(self, keep: _Worker | None = None) -> None:
        """Stop the least recently used workers until all hold no more than the budget together."""
        budget = budget_mb()

        def mb(w):  # a starting worker counts what it held when last measured (0.24.0: 0.23 counted none)
            return w.rss_mb if w.state == "ready" else w.known_mb
        with self.lock:
            live = sorted((w for w in self.workers.values() if w.state != "stopped"), key=lambda w: w.used)
            total = sum(mb(w) for w in live)
            for w in live:
                if total <= budget:
                    break
                if w is keep or not mb(w) or (w.fid, w.prid) in self.edited:  # never the one being edited
                    continue
                self._stop(w, f"warm workers held {total:.0f} MB together, more than the {budget:.0f} MB budget; it "
                              "was used least recently", "stopped")
                self.notify({"event": "warm.stopped", "figure": w.fid, "producer": w.prid, "reason": w.reason,
                             "code": "evicted"})
                total -= mb(w)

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
        with self.lock:
            procs = [w.proc for w in self.workers.values() if w.proc is not None]
        self.stop()
        with self.lock:
            for t in self.timers.values():
                t.cancel()
        for proc in procs:  # outside the lock: the server is going, its workers with it
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self._owner is not None:
            self._owner.close()
            shutil.rmtree(self.dir, ignore_errors=True)

    # -- saving
    def save(self, rid, fid: str, panels: list[str] | None) -> None:
        """Re-save ``panels`` of ``fid`` warm (default: its stale ones) and answer ``rid`` once saved: every
        request is answered, a result or a refusal, in bounded time."""
        try:
            self._save(rid, fid, panels)
        except Exception as exc:  # noqa: BLE001 — never an unanswered request
            self.reply(rid, error=exc)

    def _save(self, rid, fid: str, panels: list[str] | None) -> None:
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
                answer[pid] = _refused("no-producer", "no producer draws it")
            elif s.state == "fresh":
                answer[pid] = {"state": "fresh"}
            else:
                by_worker.setdefault(pr["id"], []).append(pid)
        pending = []
        with self.lock:
            self.edited = {(fid, prid) for prid in by_worker}
        for prid, pids in by_worker.items():
            state, code = self.start(fid, prid, priority=EDIT_PRIORITY)
            if code is not None:
                answer.update({p: _refused(code, state) for p in pids})
                continue
            _, pr, shared = self._producer(fid, prid)
            kinds = diverged(self.project, fid, prid, shared, extra=self.mem)
            with self.lock:
                w = self.workers[(fid, prid)]
            if any(k == "size" for _, k in kinds) and w.state != "stopped" and w.sizes != _sizes(doc, pr):
                # This script reads its size: figures made at the old one draw a style change otherwise
                # too (measured on four real figures, each placing its axes in mm from its width).
                self._stop(w, "its panels were resized and its script draws from its size: it runs again")
                state, code = self.start(fid, prid, priority=EDIT_PRIORITY)
                if code is not None:
                    answer.update({p: _refused(code, state) for p in pids})
                    continue
                with self.lock:
                    w = self.workers[(fid, prid)]
            ok = []
            for p in pids:
                kind = self._kind(fid, p, doc)
                if (p, kind) in kinds:
                    answer[p] = _refused("diverged", f"not previewed: {kinds[(p, kind)]['reason']}")
                else:
                    ok.append(p)
            if not ok:
                continue
            pending.append((w, ok))  # a booting worker too: served once it is ready (BOOT_WAIT_S)
        if not pending:
            self.reply(rid, {"figure": fid, "panels": answer})
            return
        box = {"left": len(pending), "answer": answer}
        for w, ok in pending:
            self._enqueue(w, [(rid, ok, box)])

    def _enqueue(self, w: _Worker, batch: list) -> None:
        """Put requests on ``w``'s waiting list and serve them: now when it is ready, when it is once it booted
        (``_boot_inner``), or as ``starting`` past BOOT_WAIT_S — never left unanswered."""
        with self.lock:
            w.waiting.extend(batch)
            starting = w.state == "starting"
        if starting:
            for entry in batch:
                t = threading.Timer(BOOT_WAIT_S, self._waited_out, args=(w, entry))
                t.daemon = True
                t.start()
        threading.Thread(target=self._serve_waiting, args=(w,), daemon=True).start()

    def _waited_out(self, w: _Worker, entry: tuple) -> None:
        """A request still waiting on a booting worker after BOOT_WAIT_S: answered ``starting``, as before 0.31.0."""
        with self.lock:
            if w.state != "starting" or not any(e is entry for e in w.waiting):
                return
            w.waiting = [e for e in w.waiting if e is not entry]
        self._deliver(w.fid, [entry], {p: {"state": "starting"} for p in entry[1]}, {})

    # -- rendering what an edit would draw (0.31.0)
    def render(self, rid, fid: str, pid: str, size: dict | None, edits: list | None) -> None:
        """Answer ``rid`` with ``pid`` drawn at ``size`` ({w, h} mm) and with ``edits`` ([{part, props}], merged as
        ``update_styles`` merges them) — what the committed edit would show, by the code a warm save runs — written
        only under the server's warm directory: no style.json, figure.json or undo is touched, nothing confirmed."""
        try:
            self._render(rid, fid, pid, size, edits)
        except Exception as exc:  # noqa: BLE001 — never an unanswered request
            self.reply(rid, error=exc)

    def _render(self, rid, fid: str, pid: str, size: dict | None, edits: list | None) -> None:
        from . import props as P
        from . import spec as S
        from .errors import IdofigError, SpecError
        from .fsutil import dump_json, read_json

        if size is not None and not (isinstance(size, dict) and set(size) == {"w", "h"} and all(
                isinstance(size[k], (int, float)) and not isinstance(size[k], bool) and 1 <= size[k] <= 2000
                for k in ("w", "h"))):
            raise IdofigError("size is {w, h} in mm, each from 1 to 2000")
        if edits is not None and not (isinstance(edits, list) and all(
                isinstance(e, dict) and set(e) <= {"part", "props"} and isinstance(e.get("part"), str)
                and (e.get("props") is None or isinstance(e["props"], dict)) for e in edits)):
            raise IdofigError("props is a list of {part, props} (props an object, or null to reset the part)")
        doc = S.load_figure(self.project.figure_json(fid))
        pr = S.producer_of(doc, pid)
        head = {"figure": fid, "panel": pid}
        if pr is None:
            return self.reply(rid, {**head, **_refused("no-producer", "no producer draws it")})
        path = self.project.panel_dir(fid, pid) / "style.json"
        raw = path.read_text(encoding="utf-8") if path.is_file() else None
        if edits:
            try:
                parts = read_json(self.project.panel_dir(fid, pid) / "manifest.json").get("parts", {})
            except (FileNotFoundError, ValueError):
                parts = {}
            style, problems = S.load_style(path), []
            for e in edits:
                part, props = e["part"], e.get("props")
                if props is not None and part in parts:
                    problems += [f"{part}: {q}" for q in P.validate_part(
                        parts, part, {k: v for k, v in props.items() if v is not None})]
                elif props is not None and "*" not in part:
                    problems.append(f"{part}: panel {pid!r} has no part {part!r}")
                style = S.merge_style(style, part, props)
            problems += S.validate_style(style)
            if problems:
                raise SpecError(pid, problems)
            raw = dump_json(style)  # the bytes update_styles would write
        _, _, shared = self._producer(fid, pr["id"])
        kinds = diverged(self.project, fid, pr["id"], shared, extra=self.mem)
        for kind, asked in (("size", size is not None), ("style", bool(edits))):
            if asked and (pid, kind) in kinds:  # its script reads its size or state: a render would mislead
                return self.reply(rid, {**head, **_refused("diverged", f"not rendered: {kinds[(pid, kind)]['reason']}")})
        state, code = self.start(fid, pr["id"], priority=EDIT_PRIORITY)
        if code is not None:
            return self.reply(rid, {**head, **_refused(code, state)})
        with self.lock:
            w = self.workers[(fid, pr["id"])]
        if w.state != "ready":  # a drag or a hover moves on: it is not kept waiting for a boot
            return self.reply(rid, {**head, "state": w.state})
        req = {"render": pid, "style": raw, "size": None if size is None else [size["w"], size["h"]],
               "out": str(self.dir / fid / "render" / pid)}
        threading.Thread(target=self._render_on, args=(rid, w, req), daemon=True).start()

    def _render_on(self, rid, w: _Worker, req: dict) -> None:
        from .fsutil import rel

        head = {"figure": w.fid, "panel": req["render"]}
        try:
            with w.lock:  # one request at a time on its pipe; saves asked meanwhile are served after
                with self.lock:
                    live = w.state == "ready"
                    w.reading = live
                if not live:
                    return self.reply(rid, {**head, **_refused(w.code or "stopped", f"not warm: {w.reason}")})
                try:
                    w.used = time.monotonic()
                    try:
                        os.write(w.wfd, (json.dumps(req) + "\n").encode("utf-8"))
                        msg = self._read(w, SAVE_TIMEOUT_S)
                    except (OSError, TypeError):
                        msg = self._read(w, 1.0)  # exited idle: it said so before it went
                finally:
                    self._done_reading(w)
            if isinstance(msg, dict) and "bye" in msg:
                self._again(w, [], f"it was idle for {IDLE_S:g} s")
                return self.reply(rid, {**head, "state": "starting"})
            if msg is _TIMEOUT:
                self._failed(w, f"a warm render took longer than {SAVE_TIMEOUT_S:g} s", "timeout")
                return self.reply(rid, {**head, **_refused("timeout", f"not warm: a render took longer than "
                                                                      f"{SAVE_TIMEOUT_S:g} s")})
            if not isinstance(msg, dict):
                self._failed(w, "the worker ended (it may have run out of memory)", "failed")
                return self.reply(rid, {**head, **_refused("failed", f"not warm: {w.reason}")})
            if "refused" in msg:
                why = msg["refused"]
                return self.reply(rid, {**head, **_refused(why.get("code") if why.get("code") in CODES else "error",
                                                           str(why.get("reason", "")))})
            d = Path(req["out"])
            self.reply(rid, {**head, "state": "rendered", "svg": rel(d / "panel.svg", self.project.root),
                             "manifest": rel(d / "manifest.json", self.project.root),
                             "seconds": msg["rendered"]["seconds"], "size": msg["rendered"]["size"]})
        except Exception as exc:  # noqa: BLE001
            self.reply(rid, error=exc)
        finally:
            with self.lock:
                again = bool(w.waiting) and w.state == "ready"
            if again:
                self._serve_waiting(w)

    def _kind(self, fid: str, pid: str, doc: dict) -> str:
        """What changed since the panel was last built: its ``size`` (place w/h), else its ``style``."""
        from .build import _panel_own, read_lock

        entry = read_lock(self.project, fid)["panels"].get(pid) or {}
        return "size" if _panel_own(self.project, fid, doc, pid)["size"] != entry.get("size") else "style"

    def _serve_waiting(self, w: _Worker) -> None:
        """Answer every request waiting on ``w`` with one save of the union of their panels: a drag sends
        many values, the files hold the latest, and one save of them answers all. A request waiting on a
        worker stopped meanwhile is answered with a refusal."""
        if not w.lock.acquire(blocking=False):
            return  # the thread holding it takes these too
        idle: list = []  # requests its worker, gone idle, never saw: put on its successor
        try:
            while True:
                with self.lock:
                    if not w.waiting or w.state == "starting":  # a booting worker is served once ready
                        break
                    batch, w.waiting = w.waiting, []
                    live = w.state == "ready"
                    w.reading = live
                pids = sorted({p for _, ps, _ in batch for p in ps})
                dropped: list = []
                if not live:
                    done, extra = {p: _refused(w.code or "stopped", f"not warm: {w.reason or 'the worker stopped'}")
                                   for p in pids}, {}
                else:
                    try:
                        res = self._save_batch(w, pids)
                        if res is None:  # it had exited idle: nothing was saved
                            idle += batch
                            break
                        done, extra, dropped = res
                    except Exception as exc:  # noqa: BLE001 — 0.22 left the whole batch unanswered
                        done, extra = {p: _refused("error", f"the warm save failed ({type(exc).__name__}: {exc})")
                                       for p in pids}, {}
                    finally:
                        self._done_reading(w)
                self._deliver(w.fid, batch, done, extra)
                self._drop(w.fid, dropped)
                if live and w.state == "ready":
                    self._account(w)
        finally:
            w.lock.release()
        if idle:
            self._again(w, idle, f"it was idle for {IDLE_S:g} s")
            return
        if w.restart:
            w.restart = False
            self._again(w, [], "its live figure keeps a removed style override: its script runs again")
            return
        with self.lock:
            again = bool(w.waiting) and w.state != "starting"
        if again:
            self._serve_waiting(w)

    def _again(self, w: _Worker, batch: list, reason: str) -> None:
        """``w`` is stopped (not failed) and a new worker runs its script; ``batch`` — with what else waited on
        ``w`` — waits for it, as a first edit does (0.31.0: those were refused `stopped`, or, after an idle exit,
        `failed` for an hour). Its refusal, if it cannot start, answers them."""
        with self.lock:  # taken and stopped at once: a request arriving now finds w stopped and a new worker
            batch, w.waiting = batch + w.waiting, []
            self._stop(w, reason, "stopped")
        state, code = self.start(w.fid, w.prid, priority=EDIT_PRIORITY)
        if code is not None:
            self._deliver(w.fid, batch, {p: _refused(code, state) for _, ps, _ in batch for p in ps}, {})
            return
        with self.lock:
            nw = self.workers[(w.fid, w.prid)]
        self._enqueue(nw, batch)

    def _save_batch(self, w: _Worker, pids: list[str]) -> tuple[dict, dict, list] | None:
        """One save of ``pids`` by ``w``: ``(answers, extra, dropped)``, or None when ``w`` had exited idle."""
        out = self.dir / w.fid
        w.used = time.monotonic()
        try:
            os.write(w.wfd, (json.dumps({"save": pids, "out": str(out)}) + "\n").encode("utf-8"))
            msg = self._read(w, SAVE_TIMEOUT_S)
        except (OSError, TypeError):
            msg = self._read(w, 1.0)  # its pipe is closed: a worker that exited idle said so before it went
        if isinstance(msg, dict) and "bye" in msg:
            return None  # stopped by _again, which starts its successor
        if msg is _TIMEOUT:
            self._failed(w, f"a warm save took longer than {SAVE_TIMEOUT_S:g} s", "timeout")
            return {p: _refused("timeout", f"not warm: a warm save took longer than {SAVE_TIMEOUT_S:g} s")
                    for p in pids}, {}, []
        if msg is None:
            with self.lock:
                deliberate = w.state == "stopped" and not w.failed
            if not deliberate:
                self._failed(w, "the worker ended (it may have run out of memory)", "failed")
            code = w.code if deliberate else "failed"
            return {p: _refused(code or "stopped", f"not warm: {w.reason}") for p in pids}, {}, []
        done, dropped = self._results(w, msg)
        if any(r.get("code") == "removed-override" for r in done.values()):
            w.restart = True
            for r in done.values():
                if r.get("code") == "removed-override":
                    r["reason"] = _line(r["reason"] + "; its worker runs the script again, so the next edit is warm")
        extra = {**self._preview(w.fid), "confirm_after_s": CONFIRM_AFTER_S}
        return done, extra, dropped

    def _account(self, w: _Worker) -> None:
        """Its memory after a save, read once the save is answered (0.31.0): `ps` took ~30 ms of every edit."""
        rss = _rss_of(w.proc.pid) if w.proc is not None else 0.0
        w.rss_mb = rss or w.rss_mb
        if w.rss_mb > (budget := budget_mb()):
            self._remember_cost(w, None, w.rss_mb)
            self._failed(w, f"its live figures grew to {w.rss_mb:.0f} MB, past the {budget:.0f} MB warm workers may "
                            "hold", "memory")
        else:
            self._fit_budget(keep=w)

    def _deliver(self, fid: str, batch: list, done: dict, extra: dict) -> None:
        """Answer each request of ``batch`` once every worker it waits on has answered its panels."""
        for rid, ps, box in batch:
            with self.lock:
                box["answer"].update({p: done[p] for p in ps if p in done})
                box["left"] -= 1
                last = not box["left"]
            if last:
                try:
                    self.reply(rid, {"figure": fid, "panels": box["answer"], **extra})
                except Exception as exc:  # noqa: BLE001 — an answer that cannot be written is still an answer
                    self.reply(rid, error=exc)

    def _results(self, w: _Worker, msg: dict) -> tuple[dict[str, dict], list]:
        from . import spec as S
        from .fsutil import rel

        doc = S.load_figure(self.project.figure_json(w.fid))
        kinds = {pid: self._kind(w.fid, pid, doc) for pid in msg.get("saved", {})}
        out: dict = {}
        for pid, why in msg.get("refused", {}).items():
            code, text = (why.get("code"), why.get("reason")) if isinstance(why, dict) else ("error", str(why))
            out[pid] = _refused(code if code in CODES else "error", text)
        dropped = []
        with self.lock:
            figs = self.results.setdefault(w.fid, {})
            kept = False
            for pid, r in msg.get("saved", {}).items():
                self.seq += 1
                d = self.dir / w.fid / pid
                res = {"state": "warm", "svg": rel(d / "panel.svg", self.project.root),
                       "manifest": rel(d / "manifest.json", self.project.root), "seconds": r["seconds"],
                       "kind": kinds[pid], "seq": self.seq}
                out[pid] = res
                if r["raced"]:  # edited while saving: a newer save is coming, this one confirms nothing
                    dropped.append((pid, self.seq, "raced", "its files changed while it was saved"))
                    continue
                if (old := figs.get(pid)) is not None:
                    dropped.append((pid, old["seq"], "superseded", "a newer warm save of the panel replaced it"))
                figs[pid] = {**res, "producer": w.prid, "shared": w.shared, "svg_sha": r["svg_sha"],
                             "style": r["style"], "size": r["size"], "at": time.time(), "builds": 0}
                kept = True
            if kept:
                self._arm(w.fid, restart=True)
        return out, dropped

    def _arm(self, fid: str, restart: bool) -> None:
        """The figure's confirmation timer (under self.lock): restarted by a save, armed if none is pending."""
        t = self.timers.get(fid)
        if t is not None and not t.finished.is_set():
            if not restart:
                return
            t.cancel()
        t = threading.Timer(CONFIRM_AFTER_S, self.schedule_confirm, args=(fid,))
        t.daemon = True
        self.timers[fid] = t
        t.start()

    def _drop(self, fid: str, dropped: list) -> None:
        """``warm.dropped`` for results that end with no decision, one event per reason."""
        by: dict = {}
        for pid, seq, code, reason in dropped:
            by.setdefault((code, reason), {})[pid] = seq
        for (code, reason), seqs in by.items():
            self.notify({"event": "warm.dropped", "figure": fid, "panels": sorted(seqs), "seq": seqs, "code": code,
                         "reason": reason})

    def _preview(self, fid: str) -> dict:
        """figure.svg as it would be with the warm panels, under the server's warm directory."""
        from .compose import compose
        from .fsutil import rel, write_atomic

        with self.lock:
            dirs = {pid: self.dir / fid / pid for pid in self.results.get(fid, {})}
        try:
            res = compose(self.project, fid, write=False, panel_dirs=dirs)
        except Exception as exc:  # noqa: BLE001 — a preview that cannot be composed is said, nothing else
            return {"preview": None, "preview_error": _line(exc)}
        path = self.dir / fid / "figure.svg"
        write_atomic(path, res.svg)
        return {"preview": rel(path, self.project.root)}

    # -- confirmation
    def pending(self, fid: str | None = None) -> list[str]:
        with self.lock:
            return sorted(f for f, r in self.results.items() if r and (fid is None or f == fid))

    def unconfirmed(self, fid: str) -> dict[str, dict]:
        with self.lock:
            return {p: {"state": "unconfirmed", "svg": r["svg"], "manifest": r["manifest"], "kind": r["kind"],
                        "seq": r["seq"]} for p, r in self.results.get(fid, {}).items()}

    def after_build(self, fid: str) -> None:
        """A build of ``fid`` ran: decide its warm results (``_after_build``). Never raises — warm bookkeeping
        never changes a build's outcome (0.24.0): if it fails, the figure's pending results end as
        ``warm.dropped {failed}``, said."""
        try:
            self._after_build(fid)
        except Exception as exc:  # noqa: BLE001
            with self.lock:
                figs = self.results.pop(fid, {})
                if (t := self.timers.pop(fid, None)) is not None:
                    t.cancel()
            self._drop(fid, [(pid, r["seq"], "failed", _line(f"its confirmation failed ({type(exc).__name__}: {exc})"))
                             for pid, r in figs.items()])

    def _after_build(self, fid: str) -> None:
        """Each warm result the build drew from the same files is decided — confirmed when the bytes are
        equal, replaced and the divergence remembered when not — and one it can never decide is dropped,
        said. Every other result keeps waiting, its timer armed (0.22 dropped every result of the figure: a
        save landing during the confirm, or an unrelated build, left the panel stale, its preview gone
        unsaid, no confirmation queued). Decisions are read off disk unlocked, then each is taken only if
        its result is still the panel's — removed and decided under one hold of the lock — and only those
        removed are said: a save landing meanwhile, which drops the old result as superseded, or a second
        build deciding it first, gives each seq one event (0.24.0: 0.23 said both)."""
        from .build import figure_status, read_lock
        from .fsutil import sha256_file

        with self.lock:
            results = dict(self.results.get(fid, {}))
        if not results:
            return
        lock = read_lock(self.project, fid)
        states = {p.id: p.state for p in figure_status(self.project, fid).panels}
        decided: dict = {}  # pid → (result, verdict, code, reason)
        for pid, r in results.items():
            entry = lock["panels"].get(pid) or {}
            if entry.get("style") == r["style"] and entry.get("size") == r["size"] and entry.get("shared") == r["shared"]:
                same = sha256_file(self.project.panel_dir(fid, pid) / "panel.svg") == r["svg_sha"]
                decided[pid] = (r, "confirmed" if same else "diverged", None, None)
            elif states.get(pid) == "fresh":
                decided[pid] = (r, "dropped", "superseded", "the build drew the panel from files changed since")
            elif states.get(pid) == "failed":
                decided[pid] = (r, "dropped", "failed", "the build that confirms it failed")
            elif r["builds"] >= 2:  # a third build that does not draw it (cancelled, or another's)
                decided[pid] = (r, "dropped", "undecided", "three builds of the figure did not draw it from its files")
            else:
                r["builds"] += 1
        with self.lock:
            figs = self.results.get(fid, {})
            taken = {pid: d for pid, d in decided.items() if figs.get(pid) is d[0]}
            for pid in taken:
                del figs[pid]
            if figs:
                self._arm(fid, restart=False)
            else:
                self.results.pop(fid, None)
                if (t := self.timers.pop(fid, None)) is not None:
                    t.cancel()
        confirmed = {pid: r["seq"] for pid, (r, v, _, _) in taken.items() if v == "confirmed"}
        replaced: dict = {}
        for pid, (r, v, _, _) in taken.items():
            if v == "diverged":
                replaced.setdefault((r["producer"], r["kind"], r["shared"]), {})[pid] = r["seq"]
        if confirmed:
            self.notify({"event": "warm.confirmed", "figure": fid, "panels": sorted(confirmed), "seq": confirmed})
        for (prid, kind, shared), seqs in replaced.items():
            pids = sorted(seqs)
            reason = (f"a run of its script draws {', '.join(map(repr, pids))} otherwise than the warm "
                      f"preview after {KIND_WORDS[kind]} (the script reads its size or state the live figure "
                      "kept), so such changes are shown once the script runs")
            for pid in pids:  # remembered before it is said: a client reading status on the event sees it
                self._record_divergence(fid, prid, pid, kind, shared, pid, reason)
            self._journal("warm.diverged", figure=fid, producer=prid, kind=kind, panels=pids)
            self.notify({"event": "warm.diverged", "figure": fid, "producer": prid, "panels": pids, "seq": seqs,
                         "kind": kind, "reason": reason})
        self._drop(fid, [(pid, r["seq"], code, why) for pid, (r, v, code, why) in taken.items() if v == "dropped"])

    def _persist(self, change) -> None:
        """Apply ``change`` to ``.idofig/warm.json`` and to this server's memory of it. A file that cannot be
        written (read-only, no lock, a full disk) leaves the record in memory for this server's life, said
        once in a ``warm.unpersisted`` event (0.24.0: 0.23 raised, which stopped the path that wrote it)."""
        with self.lock:
            change(self.mem)
        try:
            _update_record(self.project, change)
        except Exception as exc:  # noqa: BLE001 — an optimisation's memory: never worth a failure
            with self.lock:
                said, self.unpersisted = self.unpersisted, True
            if not said:
                self.notify({"event": "warm.unpersisted", "reason": _line(
                    f".idofig/warm.json cannot be written ({type(exc).__name__}: {exc}): what this server learns of "
                    "costs and divergences is kept in memory only, until it stops")})

    def _journal(self, event: str, **fields) -> None:
        from .transfer import journal

        try:
            journal(self.project, event, **fields)
        except OSError:
            pass  # the event said it; the journal is a record beyond it

    def _record_divergence(self, fid: str, prid: str, pid: str, kind: str, shared: str, panel: str, reason: str) -> None:
        try:
            versions = built_versions(self.project, fid, prid)
        except Exception:  # noqa: BLE001 — an unreadable lock: kept for no versions, so never matched
            versions = None

        def change(doc):
            doc["diverged"][f"{fid}/{prid}/{pid}/{kind}"] = {
                "fingerprint": shared, "versions": versions, "panel": panel,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "reason": reason}
        self._persist(change)

    def _remember_cost(self, w: _Worker, seconds: float | None, rss: float | None, failed: dict | None = None) -> None:
        """What keeping this producer warm costs, for these inputs and versions: a later server refuses one
        known to exceed the budget, or whose script failed at boot (``failed``, 0.24.0), without running it."""
        try:
            versions = built_versions(self.project, w.fid, w.prid)
        except Exception:  # noqa: BLE001
            versions = None

        def change(doc):
            old = doc["costs"].get(f"{w.fid}/{w.prid}") or {}
            same = old.get("fingerprint") == w.shared and old.get("versions") == versions
            doc["costs"][f"{w.fid}/{w.prid}"] = {
                "fingerprint": w.shared, "versions": versions,
                "seconds": seconds if seconds is not None else old.get("seconds") if same else None,
                "rss_mb": rss if rss is not None else old.get("rss_mb") if same else None,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"), **({"failed": failed} if failed else {})}
        self._persist(change)


def _sizes(doc: dict, pr: dict) -> dict:
    from . import spec as S

    return {pid: [(S.panel_entry(doc, pid) or {}).get("place", {}).get(k) for k in ("w", "h")] for pid in pr["panels"]}


def _own_dir(base: Path):
    """``base/<pid>-<nonce>``, made already owned (0.24.0): made under a temporary name outside ``base``, its
    ``.owner`` locked, then renamed in — so no server scanning ``base`` ever sees it without its lock (0.23
    made it, then locked it, and a server scanning between took it for a dead one's and removed it).
    Returns the directory and the open, locked ``.owner``.
    shortcut: a server killed between mkdtemp and the rename leaves an empty ``.idofig/.warm-*``; nothing
    reads it, and none has been seen — sweep them if one ever is."""
    import tempfile

    base.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".warm-", dir=base.parent))
    owner = open(tmp / ".owner", "w")
    try:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        final = base / f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        os.rename(tmp, final)
    except OSError:
        owner.close()
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return final, owner


def _dead(d: Path) -> bool:
    """Whether a server's warm directory is a dead server's: its ``.owner`` lock is free (0.23.0), or, for a
    0.22 directory (named by a pid alone), its pid is gone."""
    owner = d / ".owner"
    if owner.is_file():
        try:
            with open(owner, "a") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh, fcntl.LOCK_UN)
            return True
        except OSError:
            return False
    if "-" in d.name:  # a 0.23 directory without its lock: what a closing server's boot thread left behind
        return True
    if d.name.isdigit():
        try:
            os.kill(int(d.name), 0)
        except ProcessLookupError:
            return True
        except (PermissionError, OverflowError):
            return False
        return False
    return False


if __name__ == "__main__":
    sys.exit(worker(sys.argv[1:]))
