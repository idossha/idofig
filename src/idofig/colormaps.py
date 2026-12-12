"""The colour palettes and colormaps the project's matplotlib has (0.25.0; SPEC.md, The server,
*Colormaps and palettes*), so an editor can draw swatches and gradients without a copy of
matplotlib's tables.

``answer()`` runs this module as a script under the Python a ``python`` producer runs under
(``sys.executable``), because composing, the server and the CLI never import matplotlib
(AGENTS.md rule 7); the server keeps the answer for its life, and on disk per idofig and matplotlib
version (``cached_answer``, 0.30.0). ``main()`` is the only code here
that imports matplotlib.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

from .errors import IdofigError

STOPS = 16  # a continuous map is sampled at i / (STOPS - 1), i = 0 … STOPS - 1
NO_MATPLOTLIB = 3  # main()'s exit status when matplotlib cannot be imported

# matplotlib's registry carries no family. These are its documented categories ("Choosing
# Colormaps"; berlin, managua and vanimo are diverging since 3.10; okabe_ito is "Qualitative" in
# matplotlib/_cm.py), in their documented order. "Miscellaneous", and anything registered but not
# listed here, is "other": a family is never guessed from a name.
FAMILIES = {
    "uniform": ("viridis", "plasma", "inferno", "magma", "cividis"),
    "sequential": ("Greys", "Purples", "Blues", "Greens", "Oranges", "Reds", "YlOrBr", "YlOrRd", "OrRd",
                   "PuRd", "RdPu", "BuPu", "GnBu", "PuBu", "YlGnBu", "PuBuGn", "BuGn", "YlGn",
                   "binary", "gist_yarg", "gist_gray", "gray", "bone", "pink", "spring", "summer", "autumn",
                   "winter", "cool", "Wistia", "hot", "afmhot", "gist_heat", "copper"),
    "diverging": ("PiYG", "PRGn", "BrBG", "PuOr", "RdGy", "RdBu", "RdYlBu", "RdYlGn", "Spectral", "coolwarm",
                  "bwr", "seismic", "berlin", "managua", "vanimo"),
    "cyclic": ("twilight", "twilight_shifted", "hsv"),
    "qualitative": ("Pastel1", "Pastel2", "Paired", "Accent", "Dark2", "Set1", "Set2", "Set3", "tab10", "tab20",
                    "tab20b", "tab20c", "okabe_ito"),
}


class ColormapsRefused(IdofigError):
    """No answer: ``reason`` is the code (``no-matplotlib`` | ``error``), the message says why."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def answer(python: str | None = None, timeout: float = 120) -> dict:
    """The answer, computed in a child Python; ColormapsRefused when there is none."""
    python = python or sys.executable
    try:
        proc = subprocess.run([python, "-m", "idofig.colormaps"], capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "MPLBACKEND": "Agg"}, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ColormapsRefused("error", f"could not list colormaps with {python}: {exc}") from None
    if proc.returncode == NO_MATPLOTLIB:
        raise ColormapsRefused("no-matplotlib", proc.stderr.strip() or f"{python} cannot import matplotlib")
    if proc.returncode != 0:
        raise ColormapsRefused("error", f"listing colormaps with {python} failed: {proc.stderr.strip()[-2000:]}")
    # main() prints the answer as its last line; a line before it is a site hook's or a warning's
    # (0.25.0 review: one stray line was a JSONDecodeError with a traceback, not a coded refusal)
    lines = proc.stdout.strip().splitlines()
    try:
        got = json.loads(lines[-1]) if lines else None
    except ValueError:
        got = None
    if not isinstance(got, dict) or "palettes" not in got or "colormaps" not in got:
        raise ColormapsRefused("error", f"listing colormaps with {python} printed no answer: {proc.stdout.strip()[-500:]!r}")
    return got


def cached_answer(state_dir, python: str | None = None) -> dict:
    """``answer()``, kept on disk in ``state_dir/colormaps.json`` for this idofig and the matplotlib
    installed for ``python`` (0.30.0): the answer depends on nothing else, and the child Python that
    imports matplotlib took over 20 s on a machine busy booting producers, the first time an editor opened
    its palettes after a start. The version is read from the installed package's metadata, never by
    importing matplotlib; where it cannot be read (another Python), nothing is kept."""
    from pathlib import Path

    from ._version import __version__
    from .fsutil import dump_json, write_atomic

    mpl = None
    if (python or sys.executable) == sys.executable:
        try:
            from importlib.metadata import version

            mpl = version("matplotlib")
        except Exception:  # noqa: BLE001 — not installed, or no metadata: computed, not kept
            mpl = None
    path = Path(state_dir) / "colormaps.json"
    if mpl:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if doc.get("idofig") == __version__ and doc.get("matplotlib") == mpl and isinstance(doc.get("answer"), dict):
                return doc["answer"]
        except (OSError, ValueError, AttributeError):
            pass
    got = answer(python) if python else answer()
    if mpl and got.get("matplotlib") == mpl:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(path, dump_json({"idofig": __version__, "matplotlib": mpl, "answer": got}))
        except OSError:  # a read-only project still answers
            pass
    return got


def compute() -> dict:
    import matplotlib as mpl
    from matplotlib.colors import to_hex

    from .mplsetup import apply_rc

    apply_rc({})  # the cycle a producer starts with (no journal preset sets one)
    default = [to_hex(c) for c in mpl.rcParams["axes.prop_cycle"].by_key()["color"]]
    palettes = [{"name": "default", "colors": default}]
    palettes += [{"name": n, "colors": [to_hex(c) for c in mpl.color_sequences[n]]} for n in mpl.color_sequences]
    registered = list(mpl.colormaps)
    names = [n for n in registered if not n.endswith("_r")]
    family = {n: f for f, listed in FAMILIES.items() for n in listed}
    ordered = [n for listed in FAMILIES.values() for n in listed if n in names]
    ordered += sorted(n for n in names if n not in family)
    colormaps = [{"name": n, "family": family.get(n, "other"),
                  "stops": [to_hex(mpl.colormaps[n](i / (STOPS - 1))) for i in range(STOPS)]} for n in ordered]
    reversible = all(f"{n}_r" in registered for n in names)
    return {"matplotlib": mpl.__version__, "stops": STOPS, "reversed_suffix": "_r" if reversible else None,
            "palettes": palettes, "colormaps": colormaps}


def main() -> int:
    try:
        import matplotlib  # noqa: F401
    except ImportError as exc:
        print(f"matplotlib cannot be imported by {sys.executable}: {exc}", file=sys.stderr)
        return NO_MATPLOTLIB
    print(json.dumps(compute()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
