# idofig file formats and rules

Schemas: `figure.json` 2, 3, 4, 5 and 6, `style.json` 1, `figure.lock.json` 1, `manifest.json` 1. Each
file carries its number in `"schema"`; this document describes those versions.

One user unit in every SVG idofig writes is one typographic point. All placement in
`figure.json` is in millimetres, measured from the figure's top-left corner.

## Layout of a project

```
<root>/                     has idofig.toml, or pyproject.toml with [tool.idofig], or suna.json
  figures/<figure-id>/
    figure.json             source
    <anything>.py           producers (anywhere in the project is allowed)
    panels/<panel-id>/
      style.json            source (optional)
      panel.svg             built
      manifest.json         built
    figure.svg              built, committed
    figure.lock.json        built, committed
  .idofig/                  machine-local; never committed (idofig writes its own .gitignore: *)
    build.lock              one builder per project at a time (an app's server and a terminal)
    edit.lock               one writer of figure.json/style.json at a time (serve, rpc, `idofig style`)
    state.json              each producer's last failure, with the inputs it failed on
    undo/                   the undo records a transfer issued, and marks of used and expired ones (0.22.0)
    journal.jsonl           what the engine did that leaves no other trace (0.22.0): an undo that overwrote
                            later work, a warm preview a run of the script replaced; one JSON object a line
    warm.json               where a run of a script drew otherwise than its warm preview, per producer and
                            kind of change, with the inputs it held for (0.22.0)
    warm/<server pid>/      a running server's unconfirmed warm results and its workers' logs: never read
                            by status or build; removed when that server ends, or by the next one
    staging/<run>/          a producer run's private output directory, removed after the run
```

Ids (figure, panel, producer, annotation, axes names) match `^[a-z0-9][a-z0-9._-]*$`.

**Finding the project.** The root is the nearest directory, at or above the working
directory (a producer run directly starts from its script's directory), that has
`idofig.toml`, a `pyproject.toml` with a `[tool.idofig]` table, or `suna.json`, checked in
that order. `IDOFIG_ROOT` names the root and skips the search.

Configuration (`idofig.toml`, top-level or under `[tool.idofig]`; or `[tool.idofig]` in
`pyproject.toml`):

| key | default | meaning |
|---|---|---|
| `figures` | `suna.json` → `directories.figures`, else `"figures"` | where figures live; must be inside the project |
| `journal` | `suna.json` → `activeProfileId` when idofig bundles a preset of that id, else `"suna"` | bundled preset id, or a path (absolute or project-relative) to a JSON preset |

The `suna.json` defaults apply whenever the root has a `suna.json`, and only to keys the
configuration leaves unset, so switching the journal in SUNA and building from a terminal
give the same figures. An `activeProfileId` idofig does not bundle falls back to `"suna"`, and says so
(0.31.0): every figure's `status` warnings and `check` carry "suna.json's journal profile '<id>' has no idofig
preset: figures are checked against 'suna' …" — before, the fallback was silent, and a figure was checked
against rules its author had not chosen.
`IDOFIG_JOURNAL` overrides the project's journal; a figure's own `journal` still wins.

**Running a producer.** `idofig build` and `idofig check` run a producer from the project
root with the environment they were started with, plus:

| variable | value |
|---|---|
| `IDOFIG_ROOT` | the project root |
| `IDOFIG_FIGURE` | the figure id |
| `IDOFIG_OUTPUT_DIR` | a private directory under `.idofig/staging/`; `idofig.save()` writes there. `build` publishes the panels only after the run succeeds; `check` compares them with the committed ones |
| `IDOFIG_ONLY` | comma-separated panel ids, set only when some of the producer's panels are wanted; `idofig.save()` skips the others |
| `IDOFIG_PRODUCER` | the producer's id (0.16.0): whose `draws` names and `unplaced` panels `idofig.panels()` applies |
| `IDOFIG_JOURNAL` | the figure's own `journal`, when figure.json sets one |
| `MPLBACKEND`, `PYTHONHASHSEED`, `PYTHONUNBUFFERED` | `Agg`, `0`, `1` |

Run directly (`python figures/fig-1/make.py`), idofig sets none of these (each save draws on
Agg, as `build` does; see Determinism): the script's
figure is the `figure=` it passes, else the `figures/<id>/` it sits in, else the one figure
whose producer `run` names it, and the producer is the one whose `run` names the script (when exactly
one does; otherwise the ids it asks for are figure.json's panel ids — and when several do and one of
them has `unplaced` or a panel with `draws`, the run stops at `idofig.panels()` naming them and
`IDOFIG_PRODUCER=<id> python …`, 0.18.0: 0.17 ignored both and failed later on a name only that
producer knew). A producer with `panels: []` (every panel of it removed) places nothing and no panel
needs it, so a direct run does not count it while another producer of the script places a panel
(0.20.0: counted, a panel re-added under a second producer of the same script stopped `python make.py`
while `idofig build` drew it — build and a direct run must draw the same); `idofig.save()` then publishes in place, records the panels
in the lock (those a declared producer draws) and recomposes `figure.svg`.

## figure.json — schema 2, 3, 4, 5 and 6

| key | owner | required | value |
|---|---|---|---|
| `schema` | idofig | yes | `2`, or `3` when the figure uses a key idofig 0.3 added (below), or `4` when an annotation has `via` (0.15.0), or `5` when a panel has `draws` or a producer `unplaced` (0.16.0), or `6` when a panel is a piece or hidden (0.17.0) |
| `id` | idofig | yes | equals the directory name |
| `width` | idofig | yes | `{"preset": "single"\|"onehalf"\|"double"}` or `{"mm": n}`: the column, the figure's **maximum** width (below) |
| `height` | idofig | no | `{"mm": n}`: a **maximum** height; absent → only the journal's `maxHeightMm`, if it states one |
| `fit_margin_mm` | idofig | no | 0–50 mm of white kept around what the figure draws (default 0); schema 3 |
| `journal` | idofig | no | overrides the project's journal for this figure |
| `letters` | idofig | no | `{show, case: lower\|upper, weight: normal\|bold, size_pt, offset_mm: [dx, dy], wrapper: none\|parens\|period, color}`; `offset_mm` in mm, each within ±100; `color` is a colour as an annotation's is (default `#000000`); any other key is an error |
| `producers` | idofig | no | see below |
| `panels` | idofig | no | see below |
| `annotations` | idofig | no | see below |
| anything else | the application | no | preserved untouched (`caption`, `namespace`, `label`, …) |

**Fit (0.5.0).** A figure is always exactly as large as what it draws, both ways: every
panel (a trimmed one at its crop's size, see style.json), every letter (its cap height and
0.6 em a character, where `letters.offset_mm` and the panel's `letter_offset_mm` put it) and
every annotation that resolves (a text at 0.55 em a character, unrotated), plus
`fit_margin_mm` on each side. Empty bands above and to the left are cut by starting the view
there: figure.svg's `viewBox` is `<left> <top> W H` in points, and figure.json's coordinates
are untouched — a panel at `x: 10, y: 12` is still at 10, 12 mm; the view starts there.
Nothing of the fitted size is stored (compose's result reports `width_mm`, `height_mm`,
`left_mm`, `top_mm`; figure.svg's `width`/`height` carry it).

`width` and `height` are **maxima**, never sizes: the column (`width`) caps the width, and the
height is capped by `height` when figure.json states one and by the journal's `maxHeightMm`
when the journal states one (D4: no stated number, no cap). A figure past a cap is reported —
`the figure is 188 mm wide; its column allows 183 mm`, `the figure is 210 mm tall; Neuron
allows 200 mm` — advisory, from `compose`, `status` and `check`; nothing is shrunk, rescaled
or moved. Figures written for 0.4 or older read as before and need no edit: their `height`
was the paper's size and is now its cap, so an old figure only loses the empty paper it had.
No schema bump: an older idofig draws the same figure with that empty paper around it, not a
wrong one. (0.4 fitted only a figure with no `height`, kept the column's full width and
ignored annotations; 0.4's figure-edge findings are gone, as nothing drawn can cross an edge.)

**Schema 3** is schema 2 plus the keys an idofig older than 0.3 would ignore without a
word: a panel's `letter_offset_mm` and `letters.color`, and 0.4's `fit_margin_mm` (0.2.x checks no panel or letters key
it does not know, and composed those letters at the figure-wide place, in black, calling
figure.svg fresh). An edit writes `3` when the figure uses either and `2` when it uses
neither, so 0.2.x refuses the one file it would draw wrong ("schema must be 2") and reads
every other. It refuses it wherever it reads it, a producer included (`idofig.panels()` reads
figure.json, in a build or a direct `python make.py`): a producer whose `run` uses 0.2.x cannot
draw a panel of a schema-3 figure, so upgrade the idofig it runs before moving or colouring a
letter (`status` says so; see figure.lock.json). idofig reads either number whatever the keys
(a 0.3 development build wrote them under 2, and so does a hand edit; the next edit writes 3),
and until then `compose`, `status` and `check` warn: `figure.json uses letter_offset_mm or
letters.color under "schema": 2, which an idofig older than 0.3 reads and draws without them:
set "schema": 3`. Adding either key by hand, set `"schema": 3` with it.

**Schema 4** (0.15.0) is schema 3 plus an annotation's `via`: idofig 0.3–0.14 check no
annotation key they do not know and would draw a bent arrow straight, calling figure.svg fresh,
so an edit writes `4` when any annotation has `via` (and 3 or 2 otherwise, as above), and those
releases refuse it ("schema must be 2 or 3"). idofig reads 2, 3 and 4 whatever the keys; under a
lower number than its keys need, `compose`, `status` and `check` warn: `figure.json gives an
annotation bend points (via) under "schema": 3, which an idofig older than 0.15 reads and draws
straight: set "schema": 4`.

**Schema 5** (0.16.0) is schema 4 plus a panel's `draws` and a producer's `unplaced` (below):
idofig 0.15 and older check neither key, so their `idofig.panels("a", "b")` asked figure.json for a
panel it has not got and every build of the figure failed with a bare "panel 'b' is not in
figure.json". An edit writes `5` when either is used (else 4, 3 or 2, as above), and those releases
refuse it ("schema must be 2, 3 or 4"). Under a lower number `compose`, `status` and `check` warn:
`figure.json draws a panel under another name (draws) or declares unplaced panels under "schema": 4,
which an idofig older than 0.16 reads, and its producers then fail: set "schema": 5`. A panel's
order in `panels` (`panel.order`) needs no new schema: every idofig composes the panels in that
order.

**Schema 6** (0.17.0) is schema 5 plus a panel's `piece` and `hidden` (see Pieces). Under a lower
number `compose`, `status` and `check` warn: `figure.json has a piece or a hidden panel under
"schema": 5, which an idofig older than 0.17 reads and composes the hidden panel whole, without its
pieces: set "schema": 6`.

**Producer** — `{id, run, inputs?, panels, unplaced?, cost?, timeout_s?}`

* `run`: argv list. `"python"`/`"python3"` as the first element means "the interpreter
  running idofig" (the project environment). Paths are project-relative.
* `inputs`: project-relative paths or globs the producer reads. Imported project modules
  are discovered and tracked automatically; data files must be declared.
* `panels`: panel ids this producer draws. A panel has at most one producer. Empty (0.18.0) when
  every panel its script draws was removed: the producer is kept, with its `unplaced`, `inputs`,
  `cost` and `timeout_s`, so `panel.add {producer}` brings a panel back; `build` and `check` never
  run it (it has nothing to save), and a direct `python make.py` of it saves nothing. 0.17 dropped
  the producer with its last panel, and nothing of it could be re-added.
* `unplaced` (0.16.0, schema 5): `{"<name>": {"w": mm, "h": mm}}` — panels the script draws that
  this figure does not place. `<name>` is what the script asks `idofig.panels()` for; the script
  gets a real figure of that size for it, which it draws on and which is never saved, composed,
  checked or recorded in the lock. So one panel of a multi-panel script can be removed, or moved
  to another figure, without editing the script; the size keeps every figure the script makes as
  it was (a script that lays one panel out from another's size draws the same). A name may be in
  `unplaced` or drawn as one of the producer's panels, never both; an empty `unplaced` is no
  `unplaced` (an edit drops it). A name the script asks for that neither the producer nor the
  figure knows is still an error, `panel 'x' is not in …/figure.json; add it there …, or declare it
  in its producer's unplaced`: a typo stays loud.
* `cost`: `cheap` (default; applications may rebuild automatically) or `expensive`.
* `timeout_s`: seconds after which a run is killed and fails (a build's own timeout wins).

**Panel** — `{id, letter?, letter_offset_mm?, place: {x, y, w, h}, image?, draws?, hidden?}`, or a
piece: `{id, letter?, letter_offset_mm?, piece: {of, part, pad_mm?}, place: {x, y}}` (0.17.0, schema 6;
see Pieces)

* `place` is the panel's printed box in mm. A produced panel is drawn at exactly `w × h`
  and placed without scaling; changing `w`/`h` makes it stale.
* `image`: a project-relative `.svg`, `.png`, `.jpg`/`.jpeg`, `.gif` or `.webp` placed
  (contain-fit) instead of drawn. Image panels have no producer and are never edited inside.
* `letter`: the panel label; drawn at compose time in the journal's style.
* `letter_offset_mm`: `[dx, dy]` in mm, y down, each within ±100 — moves this panel's letter
  from where the figure-wide rule puts it. A letter's top-left is at the panel's top-left
  corner + `letters.offset_mm` + `letter_offset_mm`, so it moves with its panel. Kept on a
  panel without a letter (it applies when one is set).
* `draws` (0.16.0, schema 5): the name the panel's producer script asks `idofig.panels()` for, when
  it is not the panel's id. A script hard-codes its names (`idf.panels("a", "b")`), so a panel
  copied into a figure that already has an `a`, or duplicated beside itself, is placed as `a-2`
  with `draws: "a"`, and no script is edited. Within one producer no two panels draw the same name.
  `idofig.panels()` returns its figures keyed by the names asked for, and each is saved under its
  panel id (`panels/a-2/`, the manifest's `panel`). An image panel takes none.
* `hidden` (0.17.0, schema 6): `true` on a drawn panel shown only through its pieces — drawn, built
  and checked, never composed itself (see Pieces). An image panel or a piece takes none.

**Annotation** — `{id, type, …, style?}` drawn over the panels:

| type | fields |
|---|---|
| `text` | `at`, `text`, `align: start\|middle\|end` |
| `arrow` | `from`, `to`, `via?`, `head: end\|start\|both\|none` (default `end`) |
| `line` | `from`, `to`, `via?`, `head` (default `none`) |
| `bracket` | `from`, `to`, `label?`, `side: above\|below`; the bar clears the outer anchor by `gap_mm`, both legs are `leg_mm` |
| `box` | `from`, `to` (opposite corners) |
| `ellipse` | `from`, `to` (opposite corners of the box it is inscribed in; 0.18.0) |

`via` (0.15.0, schema 4): a list of at most 64 anchors, the bend points of an arrow or a line —
its path runs `from` → each `via` in order → `to`, straight between them. An end's head points
along its own segment (the last for `end`, the first for `start`), and the box compose fits the
figure to covers every point. A `via` anchor takes every form an end does and is validated the
same way; one that no longer resolves detaches the annotation, as an end does. Any other type
refuses `via`. An empty `via` is no `via`: an edit drops it (and the schema it would need).

`style`: `color`, `fill`, `width_pt`, `size_pt`, `weight: normal|bold`, `dash: [pt…]`,
`gap_mm`, `leg_mm`, `rotate`. A colour is hex, a name or `none`, as matplotlib takes them — a
one-letter name in lower case only, a longer one in any case, and nothing around it (`K` and
`" red "` are refused) — here and in style.json; the spellings CSS does not know (`r`, `k`, …, `C0`–`C9`, `tab:blue`, a grey level such as `"0.5"`)
are composed into figure.svg as the hex they stand for, `C0`–`C9` as matplotlib's default
cycle. So is `letters.color`.

**Anchor** (`at`, `from`, `to`, each of `via`), plus optional `offset: [dx_mm, dy_mm]`:

| form | meaning |
|---|---|
| `{x, y}` | mm from the figure's top-left |
| `{panel, x, y}` | mm from the panel's top-left |
| `{panel, part, at}` | a point of a named part's box; `at` ∈ center, top, bottom, left, right, top-left, top-right, bottom-left, bottom-right |
| `{panel, axes, data: [x, y]}` | a data coordinate of a named axes (linear or log scales) |

`panel` may be a piece (its part's box, or its axes' data, where the piece is placed) or a hidden
panel (through the piece that shows the part); see Pieces.

An anchor that no longer resolves makes its annotation **detached**: not drawn, reported
by `compose`, `status` and `check`, and kept in the file. So does a `panel` the figure no longer
has (0.16.0: removed, or moved to another figure): `panel 'b' no longer exists`. Before, figure.json
refused an anchor to a panel it has not got, so removing a panel an arrow pointed at was refused
whole. An anchor an edit writes (`annotation.add`, `annotation.update`, `annotation.via`) must still
name one of the figure's panels: a new anchor to no panel is a typo, refused.

## Edit operations

Applications and agents edit figure.json with a list of operations (`update_figure` on the
server, `idofig rpc update_figure`), applied all-or-nothing to a fresh read and validated
before the atomic write. A refused edit writes nothing, on every path that writes figure.json
(0.19.0: `add-panel` and `new` resolve the journal's column first, and `add-panel` writes its
script only once figure.json would take it; it left a script behind for a refused panel). A field an operation does not take is an error, never ignored.

| op | fields | effect |
|---|---|---|
| `place` | `panel`, `x?`, `y?`, `w?`, `h?` | move or resize a panel (mm); a new `w`/`h` makes it stale |
| `letter` | `panel`, `letter?`, `offset_mm?` | `letter` sets the panel's letter (`null` removes it); `offset_mm: [dx, dy]` sets its `letter_offset_mm` (`null` returns the letter to the figure-wide position). Only the fields sent change; an op with neither is an error |
| `panel.add` | `id`, `letter?`, `place`, `image?`, `draws?`, `producer?`, `piece?` | add a panel (with `piece`, a piece: `place` is `{x, y}`); with `producer` it joins that producer's `panels`, and the name it draws (`draws`, else `id`) leaves its `unplaced` — how a removed panel comes back (its kept `style.json` re-attaches by id). `add-panel --producer NAME` (and `add_panel {producer}`, 0.30.0) names the producer a template or a new `--script` makes (default: the panel's id; a template's script is then `<NAME>.py`); naming a producer the figure has, the panel joins it through this op, and a template, a mesh or another script beside it is refused, as is a NAME other than the producer already running `--script`. `add-panel --script` (and `add_panel {script}`) joins the producer already running that script — the one leaving the panel's name `unplaced` first, a kept empty one included — through this op (0.20.0: it joined by `producer.set`, the name stayed `unplaced`, and the panel was drawn and discarded) |
| `panel.remove` | `id` | remove a panel without breaking a build (0.16.0): a panel of a producer becomes one of its `unplaced`, at its place's `w`/`h`; a producer left with no placed panel stays, with `panels: []` (0.18.0; 0.16–0.17 dropped it, its `unplaced`, `inputs`, `cost` and `timeout_s` with it). No file is deleted — the script and `panels/<id>/style.json` stay. 0.15 dropped the id from its producer, and the script's `idofig.panels("a", "b")` then failed every build. Annotations anchored to it are kept, detached. Refused for a panel pieces show (0.17.0): implode it, or remove them first |
| `panel.order` | `panel`, `to` | restack (0.16.0): `to` is `front` (last in `panels`, drawn on top), `back`, `forward`, `backward` (one step; at an end, none) or an index from 0 to the number of panels − 1, its position after the move |
| `producer.set` | `id`, `run?`, `inputs?`, `panels?`, `unplaced?`, `cost?`, `timeout_s?` | add a producer, or update the fields given |
| `producer.remove` | `id` | remove a producer |
| `annotation.add` | `annotation` | add an annotation |
| `annotation.update` | `id`, `patch` | merge `patch` into an annotation; a `null` value removes that field |
| `annotation.remove` | `id` | remove an annotation |
| `annotation.via` | `id`, `index`, `anchor`, `insert?` | one bend point of an arrow or a line, on the fresh read (0.15.0): `anchor` sets `via[index]`, `null` removes it, `insert: true` inserts `anchor` before `index` (`index` may be the list's length); an index the list has not got is an error. An editor sends this, not a whole `via` from what it last read, so a bend another writer moved since is kept |
| `width` | `preset` or `mm`, `scale_panels?` | set the column (the maximum width); the layout is scaled to it (panels' `x`/`w`, producers' `unplaced` `w` (0.18.0: a script may lay one panel out from another's size), point anchors' `x`) unless `scale_panels: false` |
| `height` | `mm` | set a maximum height; `null` removes it (the journal's `maxHeightMm` still caps) |
| `letters` | `patch` | merge into `letters`; a `null` value removes that field |
| `journal` | `journal` | per-figure journal; `null` removes it |
| `app.set` | `key`, `value` | set an application key (`caption`, …); idofig's own keys are refused |
| `explode` | `panel` | a piece of every top-level part of a built panel, each where it was, and the panel hidden (0.17.0; see Pieces). Needs the panel's manifest and panel.svg (0.19.0: the drawing says how the pieces stack): the server passes them, a bare `spec.update_figure` refuses |
| `implode` | `panel`, `discard?` | remove the panel's pieces and show it whole; part and data anchors of the pieces move to the panel. What it drops is listed in the answer's `notes` (0.21.0); refused, naming each, only while a piece is detached, unless `discard: true` (see Pieces) |
| `hide` | `panel`, `hidden` | `true` hides a drawn panel (composed only through its pieces); `false` shows it |
| `piece` | `panel`, `part?`, `pad_mm?` | a piece's part (re-attach a detached piece to its part's new name) or margin (`null`: the default 0.5 mm) |

## Moving and copying panels (0.16.0)

`transfer_panel` (server; `idofig transfer FIG PANEL --move|--copy [--to FIG] [--id ID] [--place
x,y,w,h]`) moves or copies a panel to another figure, or copies it within its own figure (a
duplicate: `to` omitted). One owner per panel holds: a move moves the owner, a copy makes a second,
independent one — its own script file, producer and `style.json`; nothing is linked, and no script
is edited.

What travels, into figure B (`to`):

* the panel's entry, at `place` merged over where it was (a duplicate, placed where nothing said, 5 mm
  right and down); under `id` when given, else its own id, `-2`, `-3` … when B has it. An id for
  which B keeps anything of a removed panel is taken (0.18.0): its lock entry, or a `panels/<id>/`
  holding more than a `style.json` identical to the style travelling (the same panel coming back) —
  a kept panel.svg and lock entry could make the new panel read fresh with the old drawing; 0.17
  checked only the style.json. Its letter, unless B uses it: then B's next free one, or none;
* for a drawn panel, its producer's entry (`id` suffixed when B has it; `run` naming the copy;
  `inputs`, `cost`, `timeout_s` as they were), with `panels: [<new id>]`, the panel's `draws` when its
  new id is not the name the script asks for, and every other panel the script draws in `unplaced`
  at its size (and the producer's own `unplaced`);
* the producer's script, copied to the same path under `figures/B/` (`<stem>-2.py` … when taken):
  always a new file, never shared, so the two figures can diverge. The path is the file's real one
  (0.18.0): a `run` argument with `..`, an absolute one or a symlink is resolved, and a copy that
  would land outside `figures/B/` (a symlinked folder there) is refused. 0.17 placed the copy from the
  argument as written: `figures/A/../A/make.py` wrote the "copy" into A;
* **unless B already has it** (0.18.0): when one of B's producers runs a byte-identical copy of the
  script (same `run` but for the script, same `inputs`, `cost`, `timeout_s`) and leaves the panel's
  name `unplaced`, the panel joins that producer (its name leaves `unplaced`; `created` is empty), so
  carrying a second panel of one script costs no second copy and no second run. A copy edited since
  is no twin, nor (0.20.0) one that draws any other name of the script at another size than A does
  (a script may lay one panel out from another's size: joined, it would draw the panel otherwise than
  A). The joining panel is drawn at its place — its size in A, or `place` — and the size the copy had
  recorded for its name is replaced; the answer's `joined` says so, `{"producer": "make",
  "unplaced_was": {"w": 88, "h": 60}}` (`null` when nothing was joined; 0.18–0.19 dropped the record
  without a word);
* `panels/<id>/style.json`, copied;
* an image panel's file, copied to the same path under `figures/B/`, when it lives in A's directory
  — where it resolves, not how it is written (`figures/A/../../results/s.svg` is shared) — (one in
  `results/` is shared, as it was). A duplicate places the same file.

What stays and is shared, as it was: everything the script reads from the project — its `inputs`,
the modules it imports from `code/`. Scripts reach them from the project root (`ROOT =
Path(__file__).resolve().parents[2]`, `sys.path.insert(0, ROOT / "code")`, a path relative to the
working directory, which `build` sets to the root); the copy sits at the same depth, so those
resolve unchanged. Refused, with nothing written:

| refused | why |
|---|---|
| a producer whose `run` names no script, or more than one, inside A's directory | a script elsewhere is shared by every figure that names it, and moving it changes its depth below the root |
| a script with an `input` inside A's directory, or a module it imports from there — read from its text (0.18.0: `import helpers` with `helpers.py` beside it, any relative import), and from the lock's `discovered` when its last build ran the same command | the copy would read A's file, and A's edits would change B's panel. Read from the text, a producer never built is checked too: 0.17 read only the lock, so one never built passed unchecked |
| a script whose `__file__` may read beside it (0.18.0): a path built from `__file__` that is used and lands inside A's directory — other than the script itself — (`Path(__file__).parent / "data.csv"`, `open(Path(__file__).with_suffix(".csv"))`, `os.path.join(os.path.dirname(__file__), "x")`), the script's own path handed to a call idofig cannot follow (`load(__file__)`: what it reads beside it cannot be told), or `sys.argv[0]` | `Path(__file__).parent / "data.csv"` reads A's file from the copy. **`__file__` is followed as a path (0.23.0)** through `Path(…)`, `.resolve()`/`.absolute()`, `.parent`, `.parents[n]`, `.joinpath`, `/`, `os.path.abspath`/`realpath`/`normpath`/`dirname`/`join` (`..` normalized) and names a plain assignment binds to them: a chain that climbs out of the figure (`Path(__file__).resolve().parents[2]`, `HERE = Path(__file__).resolve(); HERE.parents[2]`, `os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")`) reaches the same place from the copy, at the same depth, and is accepted. The script naming itself reads nothing of A — its copy's `__file__` is the copy — so `Path(__file__).stem`/`.name`/`.suffix`, `print(__file__)` and `open(__file__)` travel, and binding the script's own path or its folder to a name (`HERE = Path(__file__).parent`) is checked where the name is used, not where it is bound. 0.18–0.22 followed only `Path(__file__)` chains written inline, so those idioms were refused (`Path(__file__) climbs 0`, `uses __file__ in a way idofig cannot follow`); what idofig cannot follow it still refuses rather than guesses |
| a string or path the script builds that reaches into A's directory (0.20.0): `figures/<A>/` in a string literal or an f-string's text, a `+`, a `/` or `os.path.join`/`Path(…)` of literals that spells it, or `figures/` followed by a value idofig cannot read (`f"figures/{fid}/x.csv"`, `Path("figures") / FID`, and — 0.23.0 — `"figures/%s/x.csv" % fid`, `"figures/{}/x.csv".format(fid)`) | the working directory is the project root under `build` and a direct run alike, so `np.loadtxt("figures/A/data.csv")` reads A's file from the copy. A string that merely equals an id (`"a"`, a category label) is no path and is not refused (0.18–0.19 refused it). With figures at the project root a computed `f"{fid}/x.csv"` is not seen |
| an import by name or a run of another file (0.20.0): `importlib.import_module`/`__import__` of a module beside the script or of a name only known at run time, `runpy`, `exec`, `spec_from_file_location`; a `sys.path` assignment, or a `sys.path.insert`/`append` of a folder that is not a literal path or one climbing from `Path(__file__)` out of the figure (`sys.path.insert(0, str(ROOT / "code"))` is accepted, and — 0.22.0 — so is a name built from such a path: `CODE = ROOT / "code"`, an annotated `ROOT: Path = …` or a tuple `ROOT, X = …, …`, the chain written inline, `.parent`/`.parents[n]`/`.resolve()`/`str()`/`Path()` of it; a name bound twice to different values, or by a loop, `+=` or `:=`, is not followed, and is refused with its line) | each can load code from A's directory, as `import helpers` beside it does. 0.20–0.21 followed only a name assigned straight from `Path(__file__)`, and refused the common `CODE = ROOT / "code"; sys.path.insert(0, str(CODE))` |
| a script that may name its figure (0.20.0, read from its syntax tree): `figure=` or `**kwargs` passed to idofig's `panels`/`panel`/`save`/`resolve_context` — under any alias it is imported as, and (0.22.0) any name a plain assignment binds to idofig or one of those (`fn = idf.panels`, `m = idf`) — a positional figure given to `resolve_context`, `getattr` on idofig (0.22.0), one of those functions handed with `figure=` or `**kwargs` to another call (0.23.0: `functools.partial(idf.panels, figure="x")`; `from idofig import *` makes them names), `figure=` or `**kwargs` passed to a call idofig cannot follow **where idofig or one of those functions is handed around as a value** (0.23.0; a parameter, a name bound by a loop, a call's result, `obj.save(…)`/`.panel(…)`/`.panels(…)` on an object idofig cannot name; never an import's, a `def`'s, a builtin's or a method of another name, such as `ax.plot(**kw)`), or the text `IDOFIG_FIGURE` (and the other `IDOFIG_*` variables a run is told its figure by) | it draws into A wherever it runs: the copy would overwrite A's panels. 0.18–0.19 matched `figure =` anywhere in the text, so a comment, a docstring or a variable called `figure` refused a copy, while `idf.panels(sorted(x), **kw)` passed; 0.20–0.21 let `fn = idf.panels; fn(figure=…)` and `getattr(idf, "panels")(**kw)` through; 0.22 refused every call it could not follow with `**kwargs` — PIL's `im.save(path, **opts)`, a callback parameter, anything from a star import — though nothing of idofig's could reach it |
| a script idofig cannot analyse (0.22.0): an expression nested more than 100 deep other than a chain of `+`, `/` or `%`, or one the parser gives up on | refused in words (`… could not be analysed …`): 0.21 recursed past Python's limit on a 1000-term sum and the server answered a traceback. A chain is long, not deep (0.23.0): it is read in a loop, each link once, so a 1000-term string or numeric sum travels; 0.22 refused it as "nested more than 100 deep", and re-read every link's chain |
| a figure directory (A's or B's) that is a link out of the project's figures folder (0.20.0) | 0.19 wrote through the link, and the undo then refused every path there: a transfer that could not be undone |
| a panel no producer draws, a `move` within one figure (that is `place`), a `mode` other than `move`/`copy`, a figure or panel that does not exist, an `id` B has, a `place` key other than `x`, `y`, `w`, `h` | nothing to carry, or nothing to do |

**What this check is (0.22.0).** A guard against honest mistakes, not a sandbox: it reads what a figure
script plainly writes, refuses where it cannot follow and a figure could be named or a file beside the
script read, and a script written to evade it (idofig's function set as an attribute of an object, code
built at run time) can. A script is read as Python reads it, a byte-order mark included (0.22.0; 0.21
refused such a script as unreadable).

A duplicate is refused for neither the figure-local reads nor `figure=`: its copy stays beside what it
reads, in the figure it names. Comments, docstrings and bare string statements never count, and every
refusal names its line and what to change (`figures/fig-1/make.py cannot be copied out of
figures/fig-1/ as it is …: line 12: reads a path in figures/fig-1/ …`). **A refusal is one bounded line
(0.23.0):** the problems are joined with `; ` (the first six, then `(and N more)`), and anything quoted from
the script or the request — the `run` argument, a module name, a parser message — has its control
characters replaced and is cut at 60–200 characters; the caller still escapes it, but is never handed a
multi-line payload (0.22 joined the problems with newlines and quoted `run` as written).

On a move, A then removes the panel as `panel.remove` does: its producer marks it `unplaced` (with
`panels: []` when nothing of it stays placed). A's script and `panels/<id>/` are never deleted, and A's annotations
anchored to the panel are kept, detached, and listed in `detached_annotations`.

Every file is written all or nothing: the created files first, then B's figure.json, then A's; if a
write fails, each file already written is put back (a created one removed). Both figure.json files
are validated before anything is written. The answer:

```json
{"figure": "fig-1", "to": "fig-2", "mode": "move", "panel": "a", "id": "a-2",
 "producer": "make-2", "script": "figures/fig-2/make-2.py", "joined": null,
 "created": ["figures/fig-2/make-2.py", "figures/fig-2/panels/a-2/style.json"],
 "undo": [{"path": "figures/fig-1/figure.json", "text": "…", "expect_sha": "…"}, …],
 "detached_annotations": ["to-a"], "compose": {"fig-2": {…}, "fig-1": {…}}}
```

`producer` and `script` are `null` for an image panel. `source` (0.17.0) is `null` but for a piece.
The files are written before the figures are composed: a figure that fails to compose is
`"compose": {"fig-2": {"error": "…"}}` in the answer (0.18.0), which still carries `undo`; 0.17
answered an error, and the client lost the undo of a transfer that had happened. The CLI says so on
stderr and exits 1.

**A piece (0.17.0)** travels with its source: into figure B the source goes too, as a hidden panel
with no letter (carried as a drawn panel is above, with the same refusals: its script is copied, its
`style.json` copied, its producer places nothing else), under its own id or `-2`…, and the piece is
placed with `of` naming it — a piece's `of` is always a panel of its own figure, never another
figure's. `place` takes `x` and `y` only. On a move the piece leaves A and the source stays, for A's
other pieces (and hidden, drawing nothing, when it was the last: remove it then). Each transfer
carries its own copy of the source: two pieces moved one by one to B are two copied scripts, each
drawing the whole panel. `source` names the source's id in B. A duplicate of a piece (`to` omitted)
is a second piece of the same source, 5 mm right and down: no file is written. A copy of a hidden
panel itself is a whole, shown panel: `hidden` does not travel. A second piece of the same source
carried to B is cut from the source B already shows (0.18.0) when that panel's producer is a
byte-identical copy (above) drawing the same name with a byte-identical `style.json`; otherwise it
brings its own copy, as before. `undo` is every file the step wrote, in the
order to put them back — `text` what it held before (`null`: it did not exist, so undo deletes it),
`expect_sha` what the step left — and `restore` takes it whole (`{"files": undo}`): one undo step
across both figures, refused whole if any file changed since. Redo is the transfer again.

**Only an undo the engine issued (0.18.0).** A transfer records its `undo` in
`.idofig/undo/<sha256 of the whole undo>.json`; `restore {files}` takes only a list that is a record
— every path, text, `expect_sha` and `step`, in its order — and uses the record up: a second restore of it is
refused. **Every record is its own (0.29.0):** each file of an issued undo carries `step`, a nonce the record
was issued with, so two steps whose files are the same bytes (a size going 9, 10, 9, 10: steps 1 and 3 put the
same text back under the same sha) are two records with their own marks. 0.28 keyed a record by its files
alone: undoing step 3 marked step 1's record used too, and step 1 was refused `used` while the file still held
it. A list without `step` is a record issued before 0.29, keyed as it was. **The engine notices a later edit (0.20.0):** each file must still hold what the step left
(the record's `expect_sha`); any that does not refuses the whole undo, naming each file (the error's
`data.changed`), unless the request says `overwrite: true` — the caller's explicit choice to lose those
edits, reported in the answer's `overwritten`. 0.18–0.19 keyed the record by path and text and compared
the caller's sha, so an old undo re-sent with each file's current sha rolled figure.json back past
every later edit, silently. A record lives until it is used, until 256 newer ones are issued (0.28.0; 64 before, when a GUI's every style edit became one — `update_styles`), or for a
week (pruned whenever the store is read or written, safely while another server prunes it too — 0.22.0;
0.21 raised when a record vanished between listing and reading it): an undo older than that is no step an
editor still offers, and its files have moved on. **Why an undo is refused is machine-readable (0.22.0):**
the error's `data.reason` is `used` (taken already), `expired` (past the 256 newest or a week) or `unknown`
(never issued here, or forgotten); a used or expired record leaves an empty mark (`<key>.used`,
`<key>.expired`) for a month (at most 1024), so a GUI whose history still holds the step can say which —
0.21 answered one error for all three. An `overwrite: true` that replaced later work is also recorded in
the engine's journal (`.idofig/journal.jsonl`: `{"at", "event": "undo.overwrite", "undo", "files": [{path,
sha256}]}` — 0.23.0: each overwritten file with the sha256 of what the overwrite replaced), not
only in the answer a client may drop. **An undo is claimed before a byte is written (0.23.0):** the record
is renamed `<key>.claim` (one rename only one server can win: the other is refused `used`), the files are
checked again and written, then the claim becomes `<key>.used`; a write that fails puts the record back,
usable. 0.22 marked the record used after writing, so two servers could both pass the check and both write
(the loser raising after it had written), and a crash between the write and the mark left the undo live for a
second application. Once the files are written nothing answers that they were not: a mark or journal line
that cannot be written is in the answer's `warnings`, and a figure that fails to compose is `{error}` in its
`compose` (0.22 answered either as the method's error). So what an undo may delete or
write is what the engine decided when it wrote the files, never what a request says: a request is
untrusted (a GUI and agents send them), and 0.17 deleted any file under `figures/` named with its
sha — a figure.json too — and made a figure.json or style.json wherever asked. A figure.json is never
deleted, whatever a record says; a directory the deleted files leave empty (`panels/<id>/`) is
removed. B's new
panel is `missing` until its next build; nothing built is copied (a manifest names its figure and
panel).

## Pieces (0.17.0)

A piece is a panel entry that shows one named part of another panel's drawing — an axes with its
tick labels, axis labels, title and the legend the manifest parents to it; a colorbar; a figure-level
legend, title or text — so a multi-axes panel can be pulled apart on a canvas and each part placed,
lettered and moved alone, while its script runs once and is never edited.

* **`piece: {"of": "<panel id>", "part": "<part or axes name>", "pad_mm"?: n}`** on a panel entry,
  whose `place` is then `{x, y}` only. `of` is a panel of the same figure (a figure-side id, never a
  script-side name: that is `draws`'s namespace) that is drawn — not an image panel, not a piece.
  A piece is in no producer's `panels`, has no `panels/<id>/`, and is never built: restyling it is
  restyling `of` (its `style.json`) — one drawing, one style.
* **What it shows.** The part and every part that belongs to it, and — for a part that lists others
  (`main.xtick.*`) — those it lists with theirs. **Each part belongs to one part, read from the
  drawing first (0.21.0):** a part with a group of its own in panel.svg belongs to the innermost part
  whose group holds that group, and is at the top when none does, whatever its `parent`, a list or
  its name say — because a `<use>` of the holding group prints it. 0.19 read the manifest first: a
  part parented to one axes but drawn in another's group was printed by both pieces; a part listed
  by one part and nested in another was in both; a `fig.legend` the script named `main.legend`
  (drawn last, outside `main`) went with `main` and printed under later axes. A part with no group of
  its own belongs to its `parent`, else to a part listing it in `members`, else to the longest part
  its name continues (`map-3.field` → `map-3`; `left2` is never under `left`). The figure's
  background is nobody's owner and never a piece. So what a piece prints and what the checks read
  for it are one set (`test_pieces` derives it from panel.svg with its own reader and compares).
  A `parent` the manifest does not have is no parent: such a part was in no piece, and its ink showed
  only where a neighbour's rectangle happened to cover it.
* **A piece is cut by its parts' groups (0.19.0).** It draws a `<use>` of each of those parts' groups
  in `of`'s drawing (`<g id="<of>::<part>">`) that no other of them contains, in drawing order, each
  inside what its ancestors in the drawing draw it with — so it shows its own ink and nothing else,
  at printed size, never scaled; compose imports no matplotlib. **An ancestor is carried whole and
  once (0.21.0):** every attribute but its `id` and `data-*` is re-emitted on a wrapper `<g>`
  (attributes parsed by name, either quotes), and `<use>`s that share an ancestor share its wrapper.
  A `<use>` inherits from where it stands, not from the referenced element's ancestors: 0.19 carried
  six names (`transform`, `clip-path`, `style`, `opacity`, `mask`, `filter`, read by a pattern that
  also took `data-style=`), so a fill, stroke or font set on an ancestor as an attribute was lost, and
  it gave each `<use>` its own copy of a translucent ancestor, so two overlapping parts under it
  composited darker than in the whole panel. Across pieces this cannot hold: two pieces under one
  translucent ancestor each carry it (they move apart); matplotlib writes no group opacity. A trimmed source's
  crop still clips its pieces. 0.17–0.18 showed a padded rectangle of the drawing, and one cause did
  four kinds of harm: overlapping rectangles drew shared translucent ink twice (an alpha band, a
  scatter), a neighbour's opaque background could white out ink, a neighbour's ink inside the
  rectangle printed as a sliver and moved with the piece (a view label carried a sliver of the brain
  surface under it; a `fig.legend` over an axes left a copy behind when the legend moved), and that
  ink was held to no rule (a 4 pt label inside another piece's rectangle passed the font floor).
  **The rectangle stays only where a drawn part has no group of its own and lies in none of the
  others'** (a part matplotlib draws without opening a group for its gid, outside its parent's
  group), **or where its group's id cannot be referenced**; such a piece is `cut: "box"` in the
  answers below, and compose warns (`piece 'p' is cut as a rectangle of 'grid''s drawing: part 'x'
  has no group of its own in the drawing`, 0.21.0). It prints, inside its rectangle, a copy of the
  drawing without any other part's group and without ids (0.21.0: 0.19 `<use>`d the whole drawing,
  so a part-cut neighbour's ink under the rectangle printed twice); ink in no part's group is kept
  only when one of its own parts has no group (that ink may be it), so two rectangles over the
  same loose ink print it twice only then. A group of another part that **holds** a group of the
  piece's own (a legend drawn inside its axes' group) is kept around it, its own ink and its other
  parts dropped (0.23.0: 0.22 dropped the holder whole, and a box-cut legend piece printed nothing).
  **An id is referenced as written (0.21.0)**, html-escaped: `xlink:href="#<of>::<part>"`, and
  `groups` reads ids unescaped. Percent-encoding is not one encoding — rsvg reads `#a%20b` as the id
  `a%20b`, a browser as `a b` — so a part whose id holds `#`, `%` or a space is cut as a box, with the
  warning `… has an id no renderer can be relied on to reference …: rename it`; `(`, `)` and `/` are
  referenced as they are (`test_pieces` renders one with rsvg).
  The region — the union of the parts' `bbox`, widened by `pad_mm` (0–20, default 0.5) on
  each side but never past `of`'s own frame (padded past it, a part touching the panel's edge grew
  the exploded figure by white the panel never had) — is still the piece's box: what the fit
  measures and what an editor selects, derived at every compose and stored nowhere.
* **`place: {x, y}` is where the part's own ink corner goes** — the union's top-left, not the padded
  region's — so `pad_mm` only widens or narrows the clip and never moves what is drawn. (Planned as
  the padded region's corner; setting `pad_mm` then moved the piece's content by the change.)
* **Composed once.** figure.svg holds a source's drawing once and each piece `<use>`s its parts'
  groups from it (`<g id="<piece>" data-idofig-panel="<piece>" data-idofig-piece="<of>"
  transform="translate(…)">`, then `<use xlink:href="#<of>::<part>"/>`…; a box-cut piece `<use>`s
  the whole drawing inside a `<clipPath id="<piece>.clip">`): a copy per piece made a 2 MB panel
  exploded into 51 pieces a 100 MB figure.svg. A hidden source's drawing is in `<defs>` under its own
  id (its stylesheet is scoped to `#<id> *`); a shown one's is wrapped in `<g id="<of>.drawing">`
  inside its panel. A figure with no piece composes byte for byte as before.
* **Reserved ids (0.19.0).** figure.svg names a panel's drawing, clip, crop and letter `<id>.drawing`,
  `<id>.clip`, `<id>.trim` and `<id>.letter`, and has its own `annotations` and `figure.background`:
  a panel or piece id may not end in those suffixes or be those ids. 0.17 checked neither: a part
  named `drawing` of `grid` made piece `grid.drawing`, the id of grid's drawing, and the `<use>`
  drew the wrong element. Explode suffixes such an id (`grid.drawing-2`), as does a transfer; an
  edit that brings one is refused. **One the figure already has is kept on read (0.21.0)** — 0.19
  refused such a figure (exploded under 0.17–0.18) on read, so every op and compose of it failed
  until edited by hand — and compose warns; the figure's next edit renames a piece so
  (`grid.letter` → `grid.letter-2`, its anchors following; an op sent to the old id in that edit
  still applies) and says so in the answer's `notes`. A drawn panel so named keeps its id (it has
  files and a lock entry) and keeps the warning.
* **A shown source with pieces draws both (0.17.0, stated 0.19.0).** `hide {hidden: false}` on a
  source, or a `panel.add` piece of a shown panel, is accepted: a whole panel and a detail of it
  elsewhere (its legend, one subplot enlarged by placement) is a figure an author may want. Each
  part is then checked once, named by the source (`fig-1/grid: …`); the piece's copy adds no finding.
  Re-shown in place after an explode, every part prints twice on top of itself: hide it again, or
  implode.
* **A source drawn under another render (0.21.0).** A manifest and the panel.svg beside it come
  from one run, and a piece is cut by ids, so a piece is cut from any render from 7 (0.14.0) to this
  one's — the renders that give every drawn artist a part — and `placed`, with one warning per
  source (`panel 'grid' was drawn by an idofig of render 8 (this one draws 10); its pieces are cut
  from that drawing, as it prints`). Build keeps such a panel `fresh` when its producer's own idofig
  drew it (a rebuild changes nothing), so 0.19, which drew no piece of another render, lost every
  piece of such a figure for good. Before render 7 a figure-level text, an annotation's arrow and an
  inset axes were in no part's group, so no piece could print them: a piece of such a source — or of
  a newer render this idofig cannot read — is `stale`, not drawn, with what to do in words
  (`… upgrade idofig where its producer runs, then rebuild the figure with --force`, or `upgrade the
  idofig that composes`). **A stale piece and its letter stay in the fit**, so the figure's size
  does not change unsaid; a detached piece leaves it, with its warning.
* **A hidden source no piece shows is reported (0.19.0).** Its last piece moved to another figure
  or removed, it still runs its script on every build for nothing: its status entry carries
  `"unused": true` and a warning, so an editor can offer to remove it. It is never removed
  unasked.
* **`hidden: true`** on a drawn panel: it is drawn, saved, recorded in the lock and checked as any
  panel, and composed only through its pieces — no body, no letter, not in the fit. A panel whose
  every part is placed as a piece is hidden; a panel with one piece cut out (a copy of its legend
  elsewhere) is not. `unplaced` stays what it is: a drawing never saved, with no boxes to cut from.
* **Letters.** A piece takes `letter` and `letter_offset_mm` like any panel; its letter is placed
  from its `place`. A piece that is not drawn draws no letter.
* **Anchors.** `{panel: <piece>, part}` and `{panel: <piece>, axes, data}` resolve through the
  piece's placement (the part's box, the axes' data transform, offset by where the piece puts the
  source's origin); a part or axes the piece does not show detaches the annotation (`'x' is not in
  piece 'p'`). `{panel: <piece>, x, y}` is mm from the piece's place. A part or data anchor to a
  hidden panel resolves through the first piece (in `panels` order) that shows it, so an arrow drawn
  to a subplot before the explode follows that subplot's piece; one no piece shows is detached. A
  point anchor to a hidden panel stays at its (unseen) place.
* **Detached, never lost.** A piece whose `of` the figure no longer has, or whose part the manifest
  no longer has or does not draw (a re-run renamed it), is **detached**: kept in figure.json, not
  drawn and not drawn elsewhere, reported by `compose` (`piece 'p' is detached: part 'left' is not in
  panel 'grid' any more`), `status` and `check`, and re-attached with the `piece` op. A piece of a
  panel not built yet is `missing`, as that panel is.
* **Removing a source is refused** while pieces show it: `panel 'grid' is shown by pieces …:
  implode it, or remove them first`. Carrying the pieces away with it would drop their places and
  letters unasked; a piece cannot outlive its drawing. A hand edit that leaves a piece with no
  source is valid and detaches the piece. E1's move of the source to another figure is refused the
  same way.
* **`explode {panel}`** makes a piece of every drawn part with no parent — each top-level axes, a
  colorbar, a figure-level legend, title, text or line — less the figure's background and any part
  that already belongs to another of them, so everything a reader sees is in one piece; each is
  placed exactly where it was, ids `<panel>.<part>` (`[a-z0-9._-]`, suffixed `-2`… when taken),
  stacked where the source was in the order the drawing stacks them (0.19.0: in the manifest's
  order, a figure legend drawn over an axes went under that axes' background), and the source
  becomes hidden. Every drawn part but the background is in exactly one piece — **explode checks it
  (0.21.0)**: a drawn part in no piece or two (owners that loop in a hand-made manifest) refuses it,
  naming the parts; 0.19 only claimed it, and a part held by a box-less part that the figure's
  background holds was in none, its ink lost. The source's letter
  goes to the nearest piece to its corner that can print it where it was — its offset within
  ±100 mm — and is kept on the hidden source too, for implode; when no piece can, explode is refused
  (`move the letter nearer the panel, then explode it`). 0.17 tried the nearest piece only and, past
  the limit, gave the letter to none: the exploded figure printed no letter. The figure looks the
  same: figure.svg paints the same primitives with the same matrices and clips in the same order as
  the whole panel did, read by the test's own SVG walker with no renderer (`test_pieces`), and
  rendered pixels agree within antialiasing where rsvg-convert is installed; only the fitted size
  can shrink by the source panel's empty margin, as fit measures what is drawn. Refused for a panel
  not built yet (no manifest to cut from), a piece, an image panel, or a panel that already has
  pieces or is hidden, and (0.23.0) for a panel drawn under a render no piece is cut from — before
  render 7 (0.14) or by a newer idofig — naming the rebuild that fixes it (`idofig build --force
  <figure>`): its pieces would be `stale`, never drawn, and the hidden source with them, so the panel
  vanished from the figure (0.22).
* **`implode {panel, discard?}`** puts the panel back together: removes its pieces and un-hides it.
  An annotation anchored to a part or an axes of one of them is re-anchored to the source (the same
  part, where the source draws it); one anchored to a point of a piece is kept, detached. Explode
  then implode gives back figure.json and figure.svg byte for byte. **What it drops is listed
  (0.21.0)** in the answer's `notes`, one line a piece: placed elsewhere than the panel draws its
  part (`grid.legend: placed +60, +0 mm from where the panel draws it`), a letter of its own or the
  panel's letter printed elsewhere, a `pad_mm`, a piece explode does not make (added by hand, a
  duplicate: `a piece explode does not make (of 'right.title')`), and each annotation it detaches.
  A move is put back without asking: implode means "put it back together", and the caller holds the
  undo (the answer's `before`). **Only a detached piece refuses** — its part no longer drawn, the
  piece is the one record of what it showed — naming each, until `discard: true`; with the source not
  built (no manifest or panel.svg), whether a piece still resolves cannot be told, so every piece counts
  as one implode cannot check, and it is refused the same way (0.23.0: 0.22 checked only with a build,
  and dropped a detached piece of an unbuilt source unasked). 0.19 refused any
  piece unlike explode's of the moment: after an ordinary rebuild (new data, wider tick labels, a
  rounding) every untouched piece read as moved, and the only way out, `discard`, dropped real moves,
  letters and hand-added pieces without a word. Refusing or listing, rather than keeping a record
  for the next explode, keeps figure.json the only record. 0.17 removed every piece without a word.
* **Checks read a part where it prints.** A hidden panel's findings are named by the first piece
  that shows the part (`fig-1/grid.left: left.xlabel is 4 pt …`), so an editor selects that piece; a
  part no piece shows is not printed and is not a finding; its ink is not held to the panel's box.
  A shown source is checked as before. A piece has no findings of its own. Cut by its parts' groups,
  a piece prints exactly the parts the checks read for it (`test_pieces` walks figure.svg to hold
  this); a box-cut piece prints no other part's group (0.21.0), but may print ink in no part's group
  that the checks do not read (the one gap left, said by its warning).
* **Schema 6.** 0.16 checks no panel key it does not know, so it would compose a hidden panel
  whole and draw no piece, calling figure.svg fresh; an edit writes `6` when a panel has `piece` or
  `hidden` (else 5, 4, 3 or 2), and 0.16 and older refuse it ("schema must be 2, 3, 4 or 5").

## style.json — schema 1, 2 and 3

```json
{ "schema": 1, "parts": { "<part name or pattern>": { "<property>": <value>, … } } }
{ "schema": 2, "layout": {"hspace_mm": 4, "wspace_mm": 6, "pad_mm": 1}, "trim_mm": 1, "parts": { … } }
{ "schema": 3, "layout": {"width_ratios": [2, 1]}, "parts": { "main": {"w_mm": 60, "xmin": 0} } }
```

**Schema 3 (0.18.0)** is schema 2 plus the shape keys (Shape inside a panel, below): a part's
`w_mm`, `h_mm`, `xmin`, `xmax`, `ymin`, `ymax`, `ncols` or `order`, or `layout`'s `width_ratios` or
`height_ratios`. idofig 0.4–0.17 check a part's values only for their JSON type and report a property
they do not know as invalid at the draw: they would draw the panel unshaped and call it fresh. An
edit writes `3` while the file uses one (else 2 or 1), and those releases refuse it ("schema must be
1 or 2"); idofig reads 1, 2 and 3. **A file's schema is at least what its keys need (0.20.0):** one
that uses a key under an older number — a hand-written or restored schema-1 file with `w_mm`, `ncols`
or `trim` — is refused on every read and write, naming the keys and the fix (`schema is 1, but the file
uses a key of schema 3 (main.w_mm): set "schema": 3`); 0.19 read it, and the releases its number
promised to would draw it unshaped and call it fresh.

**Panel-wide keys (0.4).** Schema 2 is schema 1 plus the keys an idofig older than 0.4 would
ignore without a word (it checks no top-level key but `parts`): an edit writes `2` when the
file uses one and `1` when it uses none, so 0.3 refuses the one file it would draw wrong.

* `layout` — the constrained layout engine's spacing, in mm on paper (and, 0.18.0, a grid's
  `width_ratios`/`height_ratios`: Shape inside a panel), applied before the save
  lays the panel out, so matplotlib re-flows the axes. `pad_mm` is the clear space around
  every axes' ink, the panel's edges included (the engine's `w_pad`/`h_pad`, in inches).
  `wspace_mm`/`hspace_mm` is the clear gap between neighbouring axes' ink, tick and axis
  labels included: the engine gives each side of an axes `wspace / 2 / ncols` of the figure,
  so idofig sets each gridspec's own `wspace` to `wspace_mm × ncols / W_mm` (one engine-wide
  fraction would be wrong for a grid of another shape). Where a gap is less than twice the pad,
  matplotlib uses the pads (its rule, kept: set `pad_mm` lower for a narrower gap). Each value
  is a finite number from 0 to 100 (a ratio list: below); any other key is an error. A panel with no constrained
  layout (`idofig.panels(..., layout=None)`, axes placed with `axes_mm`) takes no spacing: the
  manifest's `warnings` say `style.json layout had no effect: …` and nothing moves — spacing never
  rewrites where a script placed an axes. To move one (or a group of them), give it an
  explicit `dx_mm`/`dy_mm` (Moving a part, below).
* `trim: true`, or `trim_mm: <margin>` (0–50 mm; alone it turns trim on, and `trim: false`
  keeps it off) — crop the panel to its ink plus the margin. The ink is every drawn part's box
  after styles and `dx_mm`/`dy_mm` (a panel's or an axes' background is not ink) and every
  axes' frame, within the panel. Nothing is rescaled: panel.svg keeps its drawn size, the
  manifest records the crop (`trim`), and compose places the crop's top-left corner at the
  panel's place, clipped to the crop, so the panel shrinks towards its top-left and no
  neighbour moves. The cropped size is derived at every build and stored nowhere else.

A script is never rewritten to space or crop a panel: both are refinements, and refinements
live in style.json (the producer owns what is drawn).

Patterns may use `*` (`main.xtick.*`, `*.xlabel`). Resolution order: patterns, then groups,
then single parts — the most specific wins. Every kind additionally accepts the common
geometry properties described below. Other properties by part kind:

| kind | properties |
|---|---|
| text | text, fontsize, fontweight, fontstyle, fontfamily, color, alpha, visible, rotation, dx_mm, dy_mm |
| line | color, linewidth, linestyle, alpha, visible, marker, markersize, markerfacecolor, markeredgecolor, vertices (below) |
| patch | facecolor, edgecolor, color, linewidth, linestyle, alpha, visible, hatch |
| collection | facecolor, edgecolor, color, linewidth, alpha, visible, size, cmap, vmin, vmax |
| image | alpha, visible, cmap, vmin, vmax |
| axes | facecolor, visible, dx_mm, dy_mm, scale, rotate, w_mm, h_mm, xmin, xmax, ymin, ymax (0.18.0; a colorbar takes no limits: its range is its image's `vmin`/`vmax`); a 3D axes also elev, azim, roll, zoom, proj |
| axis | visible, tickdir (in\|out\|inout), ticklength (pt), tickwidth (pt) |
| spine | visible, linewidth, color |
| legend | visible, loc, frameon, fontsize, title, ncols, order (0.18.0), dx_mm, dy_mm, scale, rotate |

**A group of several kinds** (`mixed`: an `errorbar` series is a line, its caps and its bars; a `stem` series
its marker line, stems and baseline; the error bars of a `bar(yerr=…)`) takes what every member's kind takes —
`color`, `alpha`, `visible`, `linewidth` and the geometry — set on each member, as for any group (0.30.0: the
server and `idofig style` refused one whole, "parts of kind 'mixed' cannot be styled", though a build applied
it). A `color` on a line also moves the markers drawn in its colour (a marker edge or face that was the line's
colour), and always an errorbar cap's: a cap is drawn in its marker alone, whose edge `errorbar` sets itself
(0.30.0; until then a recoloured errorbar series kept its caps in the old colour). A marker given a colour of
its own (a white face) keeps it.

`text` and `title` apply only to single parts. A `cmap` is any name matplotlib's registry has
(`idofig colormaps` lists them with their colours); the name is free text when written, since
writing never imports matplotlib, and one the producer's matplotlib lacks is **invalid** at the draw
(0.25.0: 0.24 and older failed the whole panel's build with matplotlib's traceback). Overrides are applied with matplotlib
setters before layout, so they reflow the panel.

**Restyling a series restyles its legend key** (by kind, 0.26.0). An entry that addresses the whole series
— the series' part or group, or a `*` pattern that covers every member — sets the same properties on every
artist of its key, each property its kind takes (a patch key takes `facecolor`, `edgecolor`, `color`,
`linewidth`, `linestyle`, `alpha`, `hatch`; a line key `color`, `linewidth`, `linestyle`, `alpha`,
`marker`, `markersize`, `markerfacecolor`, `markeredgecolor`); one its key's kind lacks is skipped, never
an error. An entry on one member of a series (one bar, one cap) leaves the key alone; a member's own
override still outranks its group's on that member, and the key shows the group's. By kind, as matplotlib
3.11 draws the key: `bar`/`barh`, `hist` (its bars are the group `<axes>.series.<label>` from 0.28.1:
matplotlib puts its label on the first bar alone, and until then that bar alone was `<axes>.series.<label>`
and the bars the group `<axes>.bars<n>`), `fill_between`,
`stackplot` and a `histtype="step"` outline have a patch key; `plot` and `step` a line; `scatter` a
collection; `errorbar` a line, its caps and its bars (a cap's marker edge follows `color` in the plot from
0.30.0, and in the key where it was the line's colour; before, neither); `stem` its marker line, stems and baseline as lines.
An axes' legend and a figure's (`fig.legend`) both follow. Until 0.26.0 a bar, errorbar or stem series'
key did not follow (matplotlib labels the container, and each bar `_nolegend_`), and one hist bar moved it.
Each entry's key is a part too (0.31.0, render 19): `<legend>.<entry>.key`, role `legend-key`, a member
of the legend like its entries (`main.legend.control.key`), carrying the entry's `series` when it has one.
Restyled by name, it changes that key alone, never the series; a canvas selects it to recolour the key or
to reach its series through `series`. Before, the key had a positional SVG id (`line2d_13`) and no part. A
key of several artists (an errorbar's) is named by its handle; a key draws its series' stroke again, so it
raises no stroke-width finding of its own, and a finding on several keys names the legend.

**A key follows the series it was made from** (0.26.1). When the script builds a legend, idofig records,
for each entry, the handle matplotlib built it from (a line, a bar or errorbar or stem container, a
collection, a proxy `Patch`): the series' container, or the series' artist, or (a hist) its first bar.
A whole-series write restyles exactly the keys made from that series — whatever the entry's text says now
(its own `text` override included, cold and warm alike), in whichever legend it is (a twin's combined
legend, a `fig.legend` over several axes) — and never a key made from anything else: a twin's series or a
proxy handle that shares the label stays as drawn, and a renamed entry (`ax.legend([bars], ["Renamed"])`)
follows. Lines sharing one label are one group and each its own entry's origin: a write to the group moves
every one of their keys. An entry made from several handles at once (a tuple under `HandlerTuple`) is
made from no ONE series and follows none: its key stays as the script drew it, without a warning (measured
on 0.26.1). The record survives a repack (`ncols`, `order`) and a legend the script builds
again is recorded again. Where the origin is not known (a matplotlib whose legend builder differs, a legend
built where idofig cannot see it), that legend's keys are left as the script drew them and one warning
names the legend (`<legend>: the series its keys were made from is not known …`): never matched by text,
since a key that silently takes another series' colour is worse than one that does not follow. Until
0.26.1 a key was found by its text: a twin's or a proxy's key sharing the label was restyled, a renamed
one never, and a warm save after an entry's `text` override found none. A part named by its text (a
legend entry, an axes' or a figure's text) keeps its script-text name on a warm save after a `text`
override, as a cold run names it.

**A colorbar follows its mappable** (0.26.0). A colorbar matplotlib ties to an image or a colour-mapped
collection (`idofig.colorbar(im, …)`, `fig.colorbar(im, …)`: `imshow`, `pcolormesh`, `scatter(c=…)`,
`contourf`) takes that mappable's `cmap`, `vmin` and `vmax` overrides: matplotlib draws its solids anew,
and `<cbar>.solids` names the solids drawn (until 0.26.0 it named the removed ones: the manifest gave the
old `cmap`, panel.svg lost the solids' id, and the colorbar's own override was dropped whenever the
mappable's was applied after it). Since 0.26.0 (render 14) any of the three on the mappable — a `vmin` or
`vmax` as much as a `cmap` — changes the colorbar part's bytes in panel.svg. Two exceptions. The colorbar's own `cmap` override (on `<cbar>.solids`)
wins on the colorbar — the colorbar then shows another colormap than its image, by the author's own
choice; its range stays the mappable's. A colorbar of a separate `ScalarMappable`, which matplotlib does
not tie to the image, cannot be known to belong to it and follows nothing: a client restyling the image
writes the colorbar's `cmap` too. **Its ticks stay the script's (0.31.0, render 19):** matplotlib's
`update_normal`, which redraws the colorbar, resets its tick locator and formatter whenever it takes the norm for
another — always under 3.11 — so a `cmap`, `vmin` or `vmax` override dropped labels the script set
(`set_ticks([0, 0.05, 0.1], labels=["0", "0.05", "0.1"])` drew `0.10`) and renamed the colorbar's tick parts
(`ytick2.0-1` → `ytick2.0-10`), detaching their overrides. The long axis' major and minor locators and formatters
are now put back after the change, unless the norm's scale changed (linear → log), when matplotlib's new ticks
are the right ones.
An entry that matches nothing is **detached**; an invalid property is **ignored** — both
are reported in the manifest and by `status`/`check`, and neither is ever removed. A number
must be finite (`NaN` passes every bound) and, if an integer, small enough to be a float (one
beyond about 1.8 × 10^308, a 310-digit literal say, is not): a write that sets another is
refused, on a part, a group or a pattern, with a manifest or without, and a style.json that
holds one is refused whole, naming the file, as one holding a bare `NaN` is. A file with a bare `NaN` or `Infinity` in it, or a number too large for a
float (`1e999`), is not JSON — idofig reads it (a journal preset or a manifest too) as
invalid, naming the file, and writes no such file (a manifest idofig 0.2.2 wrote may hold a
`NaN`: `parts` and `locate` refuse it, naming it, and `style` writes the override unchecked,
as when there is no manifest); no server reply carries one (an answer that would is an error
for its request), and a request that holds one is a parse error (-32700), as a line that is
not JSON is.
A detached entry is re-attached by moving it to the part's new name
(`idofig style FIG PANEL OLD --move-to NEW`, or `move_style` on the server).

**Common artist geometry (0.9.0).** Every named artist kind accepts `dx_mm`, `dy_mm`
(finite millimetres, positive right/down), `scale` (finite, strictly positive uniform factor,
default 1), and `rotate` (finite clockwise degrees, default 0). No role-based geometry
refusals apply: ticks, legend entries, data lines, patches, collections, images, spines and
axes may all move independently. The legacy text `rotation` remains matplotlib's typography
setting, counter-clockwise, and is independent of the common clockwise `rotate`.

Geometry is applied after layout. Scale and turn are SVG group transforms about the centre
of the artist's untransformed built bounding box; axes use their frame centre. They carry
that artist's native clipping and child drawing with it. An image's native flip is preserved
inside a wrapper. A nested artist transforms first in its parent's coordinates, then inherits
its containing SVG groups' transforms. `dx_mm`/`dy_mm` are local parent-space displacement,
so a parent scale or turn also scales or turns that displacement. The matrix for a new
SVG-positioned artist is `translate(c + offset) ∘ rotate ∘ scale ∘ translate(-c)`.

Existing text, legend and axes offsets retain their post-layout matplotlib placement behavior:
annotation text moves while its arrow endpoint stays anchored; an axes moves its box and twins;
a legend keeps its anchor and size. Their raw frame already includes that displacement, so the
SVG matrix applies scale/rotation only. Newly movable artists (including individual tick and
legend labels) apply their displacement in SVG, avoiding matplotlib's tick-transform sharing.
The manifest's `offset_in_matrix` distinguishes the two representations; the public properties
and physical units are the same. The panel itself continues to be redrawn at its printed size.

A group or pattern applies geometry once to each addressed artist not already contained in
another addressed artist. Specific child overrides remain independent. Identity geometry
writes no SVG matrix. A missing drawable group is reported as a warning; no source override
is silently deleted. Non-finite input and nonpositive scale are rejected; finite values that
overflow the resulting SVG matrix fail the build instead of publishing corrupt coordinates.

Each individual part supplies `frame` (its raw built box in panel points), optional `own_matrix`
(its own SVG transform), and optional `matrix` (the composed transform through actual SVG
ancestors). `bbox` is the axis-aligned box after that composed transform. All coordinates are
crop-adjusted when `trim` applies. `effective_scale` includes nested scaling so checks read the
size actually printed. A canvas uses `frame` and the matrices for its handles and selection;
it must not transform an already transformed `bbox` a second time.

All of this lasts one save. Once the panel is written, the script's figure is as it was —
its layout engine, its titles' and legends' placement and anchors, each part where the script put it —
so a script that saves, changes the figure and saves again (a notebook re-running its save
cell) is laid out afresh, and an offset removed from style.json in between moves nothing.
A style override is not taken back: it is set on the script's part with matplotlib's setter
and stays set, so a script that saves again after an entry is removed from style.json still
draws the value that entry set, until it draws that part again (re-run the cell that draws
it, or the script; `build` always runs the script afresh).

A panel with no offset takes none of this: it is saved once, as before, and its panel.svg
has the bytes idofig 0.2.2 wrote — unless it has a named rasterized part, a 3D axes, an
axes background or legend frame named by a gid, whose group now carries its role
(`data-idofig-role`, see Part names), or a legend named by a gid, whose frame, entries and
title are now named after it; or unless its script changes the figure's size after
`idofig.panels()`: it is now saved at its place size (see Determinism), where 0.2.2 saved it
at the script's size and compose warned that it was drawn at another; or unless (0.10.0) it
draws bars, a scatter, a marker line or a grid, whose elements gain data attributes, mark ids
and gridline names (manifest.json, *Data*) — nothing is drawn differently. `tests/golden/`
holds such a panel, whose panel.svg is 0.2.2's to the byte but for its three bars' data
attributes, and a test checks under any matplotlib that the draws a save wraps (tracking what
was drawn, naming rasterized parts) add no byte.

**A line's vertices (0.15.0).** `vertices` on a single line part (a 2D `Line2D`; never a group
or a pattern, and a 3D line refuses it as invalid) moves its points and inserts new ones, so an
editor can drag either end of a leader line back onto a box, or bend it, without the script
changing — the offsets are relative to the script's points, so new data keeps the bend:

```json
"lead.1": { "rotate": 2.8, "vertices": { "0": [0.06, 0.37], "-1": [0, -1.2], "1.5": [0.8, 0] } }
```

* A key `"i"` (an integer, `-1` the last point, `-n` the first) moves point *i*; a key
  `"i.f"` (a non-negative integer, a point, and a fraction with no trailing zero: `"1.5"`,
  `"0.25"`, never `"1.0"`) inserts a vertex at fraction .f along the script's segment *i* →
  *i + 1*, then offsets it. Several insertions on one segment are drawn in the order of their
  fractions; `"2"` and `"-1"` on a line of three points are one point, and both apply (they add).
* The value is `[dx_mm, dy_mm]`, finite millimetres, y down, in the line's **parent space as
  drawn**: after its own `scale`, `rotate` and `dx_mm`/`dy_mm`, before the transforms of the
  groups it is in — the same space as `dx_mm`/`dy_mm`. A vertex lands exactly that far from where
  it would be drawn; idofig maps the offset through the inverse of the line's own scale and turn
  into its data coordinates. The line still scales and turns about the centre of the script's
  points (about its bent box, moving an end would move the whole line).
* It is applied after the layout, which is frozen first as for a move, and lasts one save, like
  every geometry property; the script's points are put back once the panel is written.
* A key that addresses no point of the current line (`"7"` on three points; `"2.5"` when there is
  no segment 2 → 3) is **detached**: reported in the manifest's `style.detached` as
  `"<part> vertices[<key>]"` (a part name has no space, so a consumer splits on the first), kept in
  the file, applied to nothing. The other keys of the entry still apply.
* An edit (`update_style`, `idofig style`) merges `vertices` key by key, a `null` removing one
  (`{"vertices": {"1.5": null}}`); `"vertices": null` removes them all. style.json holds the one
  object-valued property; an idofig older than 0.15 refuses such a file ("must be a string, number
  or boolean") rather than drawing the line unbent, so the style schema stays 1 or 2.

The manifest entry of every drawn 2D line of at most 64 points (`MAX_VERTICES`) has
`vertex_count` — how many points the script drew, so `"-1"` is known to be point `vertex_count - 1`
even when a point that is not finite (a NaN gap) has no vertex and the keys skip (`0, 1, 3, -1`) —
and `vertices: [{key, at: [x, y]}, …]`: each vertex as drawn, in drawing order, in the panel's points
through every SVG matrix the line is in (crop-adjusted when trimmed), with the key an editor writes
to move it — an existing point's key is the one style.json uses for it, else `"-1"` for the last
and `"i"` for the others, and a key with a point is a vertex a style inserted. A longer line (a
data trace) has none. Its `props` carry `vertices` as set, only when a style sets them.

**Tick marks.** `tickdir` sets the direction of an axis' major and minor tick marks;
`ticklength` and `tickwidth` set its major ones. They are applied with `tick_params` before
layout. A 3D axis (role `axis3d`) refuses them: it draws its tick marks from its own
settings, never from `tick_params`.

**A 3D axes' view (0.11.0).** A 3D axes (role `axes3d`) takes its view from style.json, applied
before layout like any other override, so an editor turns a mesh by writing a file and a
rebuild draws it:

| prop | value | applied as |
|---|---|---|
| `elev`, `azim`, `roll` | finite degrees, −180 … 180 | `ax.view_init(elev=…, azim=…, roll=…)`'s angles; the others and the vertical axis stay as the script set them (`view_init` itself resets what it is not given) |
| `zoom` | 0.1 … 10 | `ax.set_box_aspect(<its aspect>, zoom=…)` |
| `proj` | `ortho` \| `persp` | `ax.set_proj_type(…)`, only when it differs (a script's own focal length survives `persp`; a new `persp` has matplotlib's focal length 1) |

A 2D axes (role `axes`) and a colorbar refuse them, `only a 3D axes has a view`; the manifest's
`props` of a 3D axes carry the five as drawn (`zoom` read back from the box: its length over
matplotlib's 1.8294640721620434, × 25/24 since 3.9).

**What a 3D axes, a mesh and a contour refuse or take** (0.31.0). A 3D axes refuses `xmin` … `ymax` (`a 3D axes
is framed to what it draws`: they changed nothing a viewer could read on a framed mesh). A mesh (role `mesh`)
refuses `linewidth`, `edgecolor` (it draws no edges) and `size`; one coloured by values (its `props` carry a
`cmap`) refuses `color` and `facecolor` — `its colours come from its values: set cmap (and vmin/vmax) instead`
— where they had been taken and then drawn over by its values at the next draw. A contour of lines
(`ax.contour`, a topomap's `contours`, a slice's `roi`) takes `color` as its lines' colour alone (`set_color`
had filled the regions between its lines); one drawn with `colors=` records no `cmap`, `vmin`, `vmax` or
`cmap_stops`, as it maps nothing. Entries written before stay in style.json, reported invalid. A topomap's
`mask` dots are drawn in the line's colour, so `color` moves them.

## Shape inside a panel (0.18.0)

An author reshapes a subplot by hand — on a canvas, or through an agent — with named overrides in
style.json; the script still draws what it draws and is never edited. All of them are in the
panel's fingerprint (style.json's sha), last one save, and are applied by `idofig.save()` itself, so a
direct `python make.py` run writes the bytes `idofig build` writes (`test_shape`).

**An axes' size — `w_mm`, `h_mm`** (each 1–1000 mm, either alone). The axes' plot area (its frame) is
re-boxed to that size after the layout, where `dx_mm`/`dy_mm` are applied, the layout frozen first.
Nothing is scaled: its ticks, tick labels, axis labels, title and legend are placed from the box at
the draw, at their printed size, so a canvas resize never changes a font. What stays fixed is the
frame's **top-left corner**, where the layout and `dx_mm`/`dy_mm` put it: a canvas resizes by the
bottom-right handle by writing `w_mm`/`h_mm` alone, and by the top-left one by writing `dx_mm`/`dy_mm`
with them. `scale` and `rotate` then turn the re-boxed frame about its own centre. Neighbours do not
move (the layout is frozen: a larger axes may overlap one — move it, or give a grid column room with
`width_ratios`, which re-flows); twins share the box and are re-boxed with it. **Twins are one frame
(0.22.0):** a `dx_mm`, `dy_mm`, `w_mm` or `h_mm` on either twin applies to the group, merged key by key;
where two twins set one key to different values, the first twin in drawing order wins and the manifest's
`warnings` say so (`main and right are twins and share one frame, but set w_mm to 30 and 40: 30 (main's)
applies to all of them`). 0.21 moved the group with the first twin it came to, and a `w_mm` set only on the
other was dropped without a word. **An explicit 0 is a value (0.23.0, render 12):** `dx_mm: 0` says "this
frame stays", so with `dx_mm: 5` on the other twin they disagree — the first's applies and it is said.
0.22 filtered zeros out and moved the frame 5 mm unsaid. What follows a re-box
(0.20.0; 0.18–0.19 said so of an inset and did not do it, and left a colorbar under a grown axes):

* **an inset** keeps its place and proportion in its host's new frame — as matplotlib's own locator
  places an inset that is not moved; one moved by its own `dx_mm`/`dy_mm` (taken off its locator)
  is placed so too, then moved (`test_shape` compares the two);
* **a colorbar made for that one axes** (`idofig.colorbar(…, ax=main)`) keeps its gap to the frame,
  and its length and place along the frame's side in proportion to the side (as long as the side,
  when it was); matplotlib then draws it `aspect` times as long as thick (20 by default), as it draws
  any colorbar. Its own `dx_mm`/`dy_mm`/`w_mm`/`h_mm` then apply.

What does not follow: a colorbar shared by several axes, any other axes (a neighbour, a legend of the
figure), and a colorbar when its axes is only moved (`dx_mm`/`dy_mm` alone: as before 0.20.0). **A shared
colorbar is said (0.22.0):** `cbar.both is shared by left, other, so it does not follow left's w_mm/h_mm
and may overlap it: …` in the manifest's `warnings`. **So is an inset placed against a frame that may move
(0.22.0):** a moved inset is placed in its host's frame as the host would be drawn after the axes around it
moved or were re-boxed; a host that keeps a locator of its own — an inset of fixed size in inches
(mpl_toolkits' `inset_axes(width=1.0)`), one placed in figure coordinates — is drawn where that locator
puts it instead, which cannot be asked before the draw, so the manifest warns (`inner is placed in mid's
frame … but mid keeps its own locator …: give mid its own w_mm/h_mm or dx_mm/dy_mm`). 0.21 placed it
without a word against a box the host was not drawn at.
**An axes with a fixed aspect** (an image, `set_aspect("equal")`, a box aspect, polar, 3D, and —
0.21.0 — a picture `idofig.image` placed, which is drawn with `aspect="auto"` to fill its box, so
0.20 stretched it to any box asked: a brain render drawn wide and flat) keeps it:
its frame is the largest box of that aspect inside `w_mm × h_mm` — one of them alone sets the size and
the other follows the aspect — from the same top-left corner (0.20.0; 0.18–0.19 handed matplotlib the
box asked, which shrank it at the draw and centred it: `w_mm: 60, h_mm: 20` on a square image drew
20 × 20 mm, 20 mm right of the corner). When the frame drawn is not the size asked, the manifest's
`warnings` say so (`main: w_mm × h_mm 60.00 × 20.00 drawn 20.00 × 20.00 mm: its aspect is fixed …`),
and a canvas shows the box from `frame`. The manifest's `frame`, `bbox` and matrices are measured after
the re-box: they describe what prints.
**A piece** (Pieces) shows its part's ink, so resizing a piece on a canvas is writing its part's
`w_mm`/`h_mm` in the source's style.json: the piece's `place` is its ink's top-left, which the frame's
corner holds still, so the piece grows from its corner and does not jump (`test_shape`; a part grown
past its panel's edge loses the margin there, as Pieces says).

**Grid ratios — `layout.width_ratios`, `layout.height_ratios`**: a list of 1–64 positive numbers (each
at most 1000), one per column (row) of the panel's grid, set on the gridspec before the layout, so the
constrained layout re-flows the panel exactly as a script passing `gridspec_kw={"width_ratios": …}`
lays it out (`test_shape` compares the two). A canvas drags the divider between two subplots by
rewriting the two ratios beside it. Applied only where every axes of the panel that is in a grid is in
one and the same grid; otherwise nothing moves and the manifest's `warnings` say why — `style.json
layout width_ratios had no effect: its grid has 2 columns; width_ratios lists 3`, `… its axes are in
2 grids (side by side, nested, or a colorbar made with its own gridspec), not one …`, `… no axes of
this panel is in a grid …` — and the key is kept, so it applies again once the grid fits. A panel
without the constrained layout (`layout=None`, axes placed with `axes_mm`) takes none, as for spacing.
**Whether they apply, and the grid itself, are in the manifest (0.24.0)**, as `grid` (manifest.json, *The grid*),
decided by the same code that applies them: a canvas reads `ncols`, the ratios in effect and each axes' cell
there, offers dividers only where `applies` is true, and writes `ncols` ratios — never counting columns from
axes boxes, where a colorbar, an inset or a twin looks like a column. The codes for "they do not apply"
(`styling.GRID_CODES`): `no-layout-engine` (no constrained layout: axes placed by the script), `no-grid` (no
axes is in a grid), `nested` (a subgridspec, a subfigure, or a colorbar made with a gridspec of its own),
`several-grids` (side by side). A ratio key written where it does not apply is still warned of, as above.

**Limits — `xmin`, `xmax`, `ymin`, `ymax`** (finite numbers, any of them). A view, like an image's
`vmin`/`vmax` or a 3D axes' `elev`/`azim`: it chooses which part of the data the axes shows, set before
the layout (so tick labels are laid out for it) with `set_xlim`/`set_ylim`. It is a refinement, not a
redraw of the analysis: the script still computes and draws every value, nothing is filtered, and new
data is shown through the same window; removing the key shows the script's own limits again on the
next build. `xmin`/`ymin` is the lowest value shown and `xmax`/`ymax` the highest, on whichever side the
script's axis puts them (0.20.0): an axis inverted by the script (`ax.invert_xaxis()`) stays inverted,
`xmin` setting its right end. A reversed or empty view is not expressible in style.json — the direction
is the script's: `xmin ≥ xmax` in one entry is refused on write (0.18–0.19 passed it to `set_xlim`,
which inverted the axis without a word), and a bound that does not stay below (above) the other bound
as drawn — the same entry's, else the script's or an earlier entry's — is **invalid** at the draw
(`ymin 5 is not below the axis' ymax 3.1: set ymax too`, reported in `style.invalid`, kept in the file,
not applied). On a log axis a limit at or below 0 is invalid at the draw too. On a **shared
axis** the limit is the share group's — matplotlib sets every sibling, so one entry shows on all of
them (`sharex=True` panels stay aligned); two axes of one group given different values print the one
applied last (entries apply in resolution order: by specificity, then name) and the manifest warns
`left and right share their x axis and set xmax to 1.5 and 1.8: one limit prints for both (1.8, …)`.
A colorbar refuses them (`a colorbar's range is its image's or collection's vmin/vmax`). The limits as
drawn are the manifest's `axes.<name>.xlim`/`ylim`; the script's own, which an inspector shows as the value an
unset key would have, are `axes.<name>.script.xlim`/`ylim` (0.24.0: 0.23 had only the drawn ones, so once
`xmin` was set the script's `xmin` was lost). Both are `[left, right]` (`[bottom, top]`) as matplotlib holds
them — an inverted axis reads inverted, `[2.1, -0.1]` — so on an inverted axis `xmin` is `xlim[1]` and `xmax`
is `xlim[0]`, and setting `xmin` moves the right end (`test_shape`).

**A legend's columns and order — `ncols`** (a whole number, 1–50) **and `order`** (a single legend
only: its entries' indices in the order to show them, comma-separated, `"2,0,1"`, the index being an
entry's place in the order the script made them). The legend's entries are re-packed, column by
column as matplotlib packs them (`test_shape` compares with `legend(handles in that order, ncols=…)`);
the entries themselves, their names and the series they are joined to are the script's. An `order`
that does not list each entry once — the script added or removed a series — is **invalid**, reported by name
in `style.invalid` and kept, and the legend is drawn in the script's order: never part-applied (what still
matched could put an entry the author never placed first). The script's entries, in its order and by its
labels, are the legend part's `script.entries` (0.24.0, manifest.json *What the script set*): a canvas shows and
reorders them by label, and sees that their number no longer matches an `order` it wrote.
Its location is `loc`, as before. Unlike other overrides, the re-pack lasts one save (0.20.0): once the
panel is written the legend has the script's columns again, so a notebook that removes `order` before
saving the same figure again draws the script's order (0.18–0.19 kept it, and a later `ncols` re-packed
in that order).

**The `ellipse` annotation** (figure.json): `{id, type: "ellipse", from, to, style?}`, the ellipse
inscribed in the box `from` and `to` span (opposite corners, as `box`), with `box`'s style keys
(`color`, `fill`, `width_pt`, `dash`). idofig 0.17 and older refuse a figure with one ("type must be one
of …"), so no figure schema is needed.

**Detached, never dropped.** A shape key on a part that stops resolving is detached with its entry, as
every override is; one that no longer fits what the script draws (an `order` for another number of
entries, ratios for another grid, a log-axis limit) is reported and kept, never applied elsewhere.

**The property table** (`props`) describes every shape key in the types an inspector already knows:
`w_mm`/`h_mm` and the four limits are `number` (`{type, min?, max?, unit?}`), `ncols` is `number` with
`integer: true`, `order` is `text` with `format: "indices"`. Its `panel` section (0.18.0) describes
style.json's panel-wide keys — `layout` (`hspace_mm`, `wspace_mm`, `pad_mm` as `number`; the ratios as
`{"type": "numbers", "exclusiveMin": 0, "max": 1000, "maxItems": 64}`, a list: the one new type), `trim`
and `trim_mm`.

## Part names

See `src/idofig/naming.py` for the grammar. Stability classes, recorded per part:

* `author` — a `gid` the script set. Always wins; duplicates are an error. It names the
  part, and the part's `role` is still what it is (a tick label with a gid has the role
  `tick`), so a gid lifts none of a role's refusals, and an axes background or legend frame
  with a gid is marked `data-idofig-role="background"` (or `legend-frame`) in the SVG like
  one without. A legend's frame, entries and title are named after the name it has, its gid
  included (`key.frame`, `key.<entry>`, `key.title`, each with the parent `key`).
* `named` — an axes named with `idofig.name(ax, …)` or a colorbar with `idofig.colorbar(…, name=)`.
* `semantic` — derived from meaning: `main.xlabel`, `main.series.<label>`, `main.xtick.<text>`.
* `positional` — derived from order (`main.line0`, one bar of a series). Survives only while
  the drawing keeps its structure; the manifest says so.

**Gridlines, bar series, marks (0.10.0).** A drawn major gridline is named after its tick's
label (its value when the tick has none): `main.xgrid.0-5`, role `gridline`, `semantic`, in the
group `main.xgrid.*` (role `grid`), and takes a line's properties. One that is not drawn (no
grid) is not named, so its panel keeps its bytes; a 3D axis' grid is not named. An unlabelled
bar container (`ax.bar(x, h)`, `ax.hist(v)`) is the group `main.bars0`, `main.bars1`, … in the
order the axes holds them (role `series`, `positional`) over its bars, which keep their names
(`main.patch3`); a labelled one was already the group `main.series.<label>`. A histogram labelled
with `hist(x, label=…)` is labelled (0.28.1): matplotlib labels its first bar and gives the others
`_nolegend_`, so idofig reads the container's label from that bar. It still takes its `bars<n>` index,
so the unlabelled containers after it keep their names, and a style.json entry on its old `bars<n>` is
detached with a warning naming `main.series.<label>`. The error bars of `bar(yerr=…)` (or `xerr`) are
the bar series' (0.30.0): the group `<series>.errorbar` (role `series`, `semantic`, its parent the series —
`main.series.dose.errorbar`, `main.bars0.errorbar`) over `<series>.errorbar.<i>` (role `mark`, `positional`:
the data line if drawn, the caps, the bars, in matplotlib's order). They took `line<n>`/`coll<n>` by drawing
order until then; those indices stay taken, so no other part's name changes, and a style.json entry on an old
name is detached with a warning naming the new one. A bar's own `color` does not reach them, as
matplotlib's `color=` does not reach its `ecolor`: recolour them on `<series>.errorbar`. A pattern such as
`main.*` matches the gridlines, as it matches the tick labels. A scatter's or a marker line's
marks are not parts: in panel.svg the mark of data index *i* is `<part>.<i>` (manifest.json,
*Data*), `positional` — an index names it, so a new point before it renumbers it — and no
style.json entry addresses one (it would be detached). A bar's index is positional too
(`main.series.control.0`); its category, where it has one, is `data-key`, which survives a
reordering and is what a consumer matches bars across two builds on.

A 3D axes' z axis is named like the other two (`main.zlabel`, `main.zaxis`, `main.ztick.<text>`);
its axes have the role `axis3d`, and the 3D axes itself the role `axes3d` (0.11.0; a 2D axes is
`axes`, a colorbar's `colorbar`, whatever names them, a gid included). A mesh drawn with
`idofig.mesh` is `<axes>.mesh.<name>` — the `name=` it was given, else its file's stem, as a slug
(`main.mesh.cortex`) — role `mesh`, `semantic`; a second one of the same name on that axes is
`….2`, positional, and reported. A 3D axis draws its pane and grid in groups of their own,
which carry no id, so each part's id is in the SVG once.

**Helper parts (0.13.0).** What `idofig.image` and `idofig.neuro` draw is named by the helper,
`<axes>.<what it is>`, `semantic`, whatever order it was drawn in: `<axes>.image` (role `image`);
a topomap's `<axes>.field` (`image`), `<axes>.head`, `<axes>.nose`, `<axes>.ear.left`,
`<axes>.ear.right` (role `outline`, revealed with the scaffold in `build`), `<axes>.mask` (`line`),
`<axes>.sensors` and `<axes>.contours` (`collection`), `<axes>.label` (`text`); a slice's
`<axes>.anatomy`, `<axes>.overlay` (`image`), `<axes>.roi` (`collection`), `<axes>.crosshair.h`
and `.v` (`line`), `<axes>.mark.<letter>` and `<axes>.coordinate` (`text`); a view's
`<axes>.tag`; an electrode's `<axes>.electrode.<name>` — a group (role `electrode`, 0.31.0) of its disc
`.disc` (`patch`), `.leader` (`line`) and `.label` (`text`), so one `color` recolours the disc's face, its leader
and its label and leaves its ring and its sign — and its `.sign`, `.sign.v` (`line`, not members; before 0.31.0
the disc was `<axes>.electrode.<name>`, and an override written on it applies to the group: a key the group's
members do not all take is reported invalid, kept); a callout's `<name>.<label>` and `.leader`. A surface is
a mesh, `<axes>.mesh.<name>`. A gid on
such a part still wins, and a second part of one name on an axes is `….2`, positional, and
reported.

**Arrows, figure artists, insets (0.14.0).** Every drawn line, patch, collection, image and
text is a part. An annotation's arrow (`ax.annotate(…, arrowprops=…)`) is one of its own, role
`arrow`, kind `patch`, beside its words and not inside them (matplotlib draws it outside the
text's group, and the words move without it): `main.text.<text>.arrow`, `semantic`, or — an
arrow with no words — `main.arrow0`, `main.arrow1`, … `positional`; a `gid` in `arrowprops`
wins. What a script draws on the figure itself (`fig.add_artist(Line2D(…))`, a
`ConnectionPatch` between two axes, `fig.figimage`) is `series.<label>` when it has a label,
else `line0`, `patch0`, `coll0`, `image0` by kind and order, with no parent. An inset axes
(`ax.inset_axes`) is an axes like any other, with its host as its `parent` — `idofig.name(ins,
"zoom")` → `zoom`, else `<host>.inset0`, … `positional` — and its contents are named under it
(`main.inset0.line0`, `main.inset0.xtick.0-5`); the manifest's `axes` lists it, so an
annotation can anchor to its data. A host's `dx_mm`/`dy_mm`, `scale` and `rotate` carry its
insets; an inset's own move adds to its hosts'. Before 0.14.0 none of these had a name: no
canvas could select one and no style.json entry reached it. Still unnamed: what matplotlib
draws as a compound with no one kind — a table, an `AnnotationBbox`.

A rasterized part (`rasterized=True`) with a name that is not positional — an author gid, a
label, a colorbar's solids — keeps it in the SVG: its `<image>` is wrapped in `<g
id="<name>">`, one image per such part. Positional rasterized parts (`main.line0` …) merge
into one image as matplotlib draws them, with no id: an image each made 150 rasterized
traces 2.5 times larger. Label or `gid` a rasterized layer a canvas should select. A hidden
one, like any part that is not drawn, has no id in the SVG.

## manifest.json — schema 1

`{schema, figure, panel, render, size{w_pt,h_pt,w_mm,h_mm}, trim?{x_pt,y_pt,w_pt,h_pt}, parts{name: {kind, role,
stability, parent?, group?, members?, bbox, drawn?, props?, thinnest_pt?, effective_scale?, base?, data?, series?, mesh?, vertex_count?, vertices?, follows?, cmap_stops?, undrawn?}},
axes{name: {bbox, frame?, matrix?, xscale, yscale, xlim, ylim, anchors?, categories?, script}}, grid, build[{stage, parts, entrance}],
style{applied, detached, invalid}, warnings}` (a legend part also carries `script`; `grid` and both `script`s
0.24.0, render 13) — `render` is the `build.RENDER` of
the idofig that drew the panel (absent: 0.2.x). `trim` (a trimmed panel only) is the crop in
the drawn panel's points; every `bbox` of such a panel, a part's or an axes', is then
measured from the crop's corner — the frame compose places at the panel's place — so a
consumer that adds a box to the place needs no other change, and the ink check holds boxes
to the crop's size. `bbox` is `[x0, y0, x1, y1]` in the panel's
points with y downwards, whatever the figure's dpi, and a text's (a legend's too) is measured
with the text metrics the SVG is laid out with, the SVG renderer's (Agg's round it to whole
points and, under matplotlib < 3.11, pad a math text a point a side: a `log$_{10}$` xlabel
inside its panel was boxed outside it); it is `null` for a part that is not drawn
(hidden, or inside a hidden axes or legend, or an axis label, tick label, spine or
background of an axes turned off with `axis("off")`, or an annotation whose point is
outside its axes, which matplotlib skips). An axis has no box, drawn or not; `drawn: false`
marks one that is not drawn (in an axes turned off with `axis("off")`, or a hidden axes).
A text's box is the part its clipping lets through
(`null` if it hides all of it); a 3D axes' text (`ax.text(x, y, z, …)`) is measured where it
is drawn, at its projection. A collection matplotlib measures as an infinite box (a
scatter, a LineCollection, a pcolor, a hexbin, an eventplot, an EllipseCollection: most of
them, under matplotlib 3.11), and a quiver, whose box matplotlib gives tens of metres wide, is
measured from the marks it drew — its paths through the transforms and offsets it
draws them with, leaving out a mark at NaN or infinity, which is not drawn — and clipped
like a text (`null` if nothing it drew is seen, or it drew nothing, like a colorbar's
dividers); every other data mark's box, a fill_between's or a pcolormesh's included, is its
whole extent, clipped or not. A mark matplotlib does draw is counted wherever it is: a value
at or below 0 on a log axis, which matplotlib places 1000 decades down, stretches its
collection's box to the axes' edge.
`props` are the current values of the properties the part takes that idofig reads back —
all of them except a legend's `loc`, a patch's `color`, and a collection's `color`, its `size` unless its marks share one, and its `cmap`, `vmin` and `vmax` unless it
maps values to colours — less technically unsupported setters (3D axis tick-mark settings). An
editor cannot tell an override of one of those it does not read back from the script's
value. An image's `cmap`, `vmin` and `vmax` are read only when it maps values (a 2-D array): an RGB(A)
picture has none (0.27.0; until then every one recorded matplotlib's default `viridis`, and an editor
offered a colormap that changed nothing). A colour is `#rrggbb`, or `none` when nothing is drawn in it (a bar's or a pcolor's
default edge, open markers); a collection's is `none` when it draws none, and `null` when its
marks differ, and its edge is `face` when each mark's edge is drawn in its own face colour
(`edgecolors="face"`, a scatter's default) and so merges into its fill. A scatter's '+', 'x',
'|', '_', '1'–'4' and tick markers have no fill: matplotlib edges them in `face` itself, and
their edge, the whole mark, reads the colour it is drawn in. A collection's `linewidth` is `null` when its
marks differ in width, as its colours are; `thinnest_pt` then holds the thinnest it draws
(what the stroke check reads). Its `alpha`, or an image's, is `null` when each mark has its
own (an array: `scatter(…, alpha=[…])`). A number matplotlib reports as NaN or infinite (a width or a font
size a script took from data with a gap, the limits of an all-NaN image) is `null`. A rasterized collection is measured with its marks (a scatter's
sizes, an ellipse's axes, a quiver's arrows) at the size they print at, not the size the raster
pass (at `savefig.dpi`) left them. `base` holds the
values the script drew before the overrides, for the properties overridden and read back
(for an offset, 0; for `scale` 1 and `rotate` 0); a script that saves twice keeps its own values there, unless it set a
value again between the saves.

**Colours no pixel shows (0.30.0, render 18).** `undrawn` lists the colour properties of a part's `props`
(`color`, `facecolor`, `edgecolor`, `markerfacecolor`, `markeredgecolor`, each a colour other than `none`)
that draw nothing: all of them for a hidden part, a line with no finite point, a collection with no mark or
only marks of size 0; a line's `color` when it draws no segment (markers only, a zero width, one point); a
marker's colours when it draws no marker; a face no marker shape fills (`x`, `+`, `_`) or a patch leaves
unfilled; an edge of zero width. Absent when every colour shows. The values stay in `props` (what the
setter would change); an editor that lists the colours a panel draws leaves these out — a markers-only line's
`color` is matplotlib's cycle colour (`#1f77b4`), which no pixel shows, and an empty topomap mask's too.

**What a canvas needs to refine colours (0.27.0, render 16).** A colorbar's axes part (role
`colorbar`) has `follows`: the part it takes its colours from (`main.series.field`), or `null` when it
was made from a `ScalarMappable` drawn nowhere — no colormap change in the panel reaches that one. A
part whose `cmap` matplotlib's registry does not have (a colormap the script made, `from_list`) has
`cmap_stops`: 16 `#rrggbb` stops sampled at i / 15, as the `colormaps` query gives a registered one,
so an editor can draw the map the script made. From 0.28.1 (render 17) "matplotlib's registry" is its
builtin maps, compared by their sampled stops: a map the script registered, or one that reuses a builtin's
name with other colours, carries its stops too (the producer's registry held the first, and the second
looked like the builtin), and a translucent map's stops keep their alpha (`#rrggbbaa`, every stop, when any
stop's alpha is below 1); an opaque one's stay `#rrggbb`, as the query's. A legend's `script.entries` mark an entry `proxy: true`
when the handle it was made from is no part the panel draws (a proxy artist, a tuple of handles for
`HandlerTuple`); absent when its origin is unknown. An axes drawn with `axis("off")` lists no tick label
and no gridline (they are never drawn). A colorbar's dividers are `<cbar>.dividers` (role
`colorbar-dividers`; listed only when the colorbar draws edges, `drawedges=True`, from 0.28.1 — an entry
on it otherwise is detached with the warning `not drawn: its colorbar draws no dividers`; from 0.31.0 the
undrawn collection is no part at all, where it had been listed as the positional `<cbar>.coll0`) and its extend
triangles `<cbar>.extend.lower` / `.upper` (role `colorbar-extend`), named when they are redrawn too, each
keeping its own overrides through the redraw (until 0.28.1 a triangle's was lost to a `cmap` override's
colours while `style.applied` listed it); until 0.27.0 they were the positional `<cbar>.coll0` and `<cbar>.patch0`,
`patch1`. A style.json entry on an old name is detached like any other, never moved, and the manifest's
`warnings` name the part it is now (`style.json entry 'cbar.v.patch0' names a part renamed in idofig
0.27.0; it is 'cbar.v.extend.lower' now: rename the entry`). An entry on a tick label or gridline of an
axes drawn with `axis("off")` is detached and said too (0.28.1): `style.json entry 'main.xtick.0-5': not
drawn: the axes 'main' is off …`. A collection whose marks are all one colour has that colour as its
`facecolor`/`edgecolor` (0.28.1; it was null, one per mark, as for marks of several colours). The editability advisory reads these (*Checks*).

**A scaled or rotated axes (0.7.0).** An axes' `props` carry its `scale` and `rotate`. Every
part drawn in an axes that is scaled or turned (the axes itself, its twins' parts, an inset's) has
its `bbox` as the axis-aligned box around its box mapped by the axes' matrix (a turned label's
box is the box around its turned box, not its ink), and, when the scale is not 1,
`effective_scale`: the scale it prints at, by which the size and stroke checks multiply its
`fontsize`, `linewidth`, `thinnest_pt` and `tickwidth` (its `props` stay the values set). Its
`axes` entry's `bbox` is the box around the turned frame; `frame` is the frame before the
transform and `matrix` the SVG matrix `[a, b, c, d, e, f]` that maps it, both in the same
points as `bbox` (a trimmed panel's measured from the crop's corner, so the matrix differs from
panel.svg's by the crop's offset): a canvas draws the turned frame as `matrix` applied to
`frame`'s corners and its centre is `frame`'s centre. A `{panel, axes, data}` anchor is placed
in `frame` and mapped by `matrix`, so it stays on its data point. Absent, all three mean
identity, as every manifest before 0.7.0. Since 0.9.0 every individual part also carries
`frame` and, when transformed, `matrix`/`own_matrix`, as specified in Common artist geometry
above. The same measurement rule applies through all actual SVG ancestor groups.

**Data (0.10.0).** A part that is a line, a scatter or a bar series drawn in its axes' data
coordinates carries `data`, what it drew, as matplotlib holds it after unit conversion (a
category is its index, a date its day number); a value that is not finite is `null`:

| `kind` | from | fields |
|---|---|---|
| `line` | a `Line2D` with a line style (markers or not) | `n`, `x`, `y`, `addressable`/`why` when it has markers |
| `points` | a `Line2D` with markers and no line, a scatter (`PathCollection`) | `n`, `x`, `y`, `values` (a scatter's colour-mapped `c`, when it has one per point), `addressable`, `why?` |
| `bars` | a bar series group (`main.series.<label>`, `main.bars<k>`) | `n`, `orientation` (`vertical`\|`horizontal`), `positions` (each bar's centre on its category axis), `values` (signed height, or width), `baselines`, `keys?` |

`keys` is each bar's category when every bar is centred on a category of a categorical axis
and no two share one (bars offset from their category by hand have none). A line drawn partly
in axes coordinates (`axhline`), a 3D line, fills, images and meshes have no `data`; an
errorbar's data line and caps are lines of its group and carry their own. **Size cap:** a series stores at
most `DATA_CAP` = 1000 values; past it, `x`/`y`/`values` (or a bar series' arrays) are left
out, `omitted` says so (`"5000 values; the manifest stores at most 1000"`), and `x_range`,
`y_range` give the finite minimum and maximum. Nothing is truncated: a series has all its
values or none.

`addressable: true` means panel.svg gives the mark of each finite point *i* the id
`<part>.<i>` and `data-index="i"` (and `data-value` when the series has `values`); `false`
leaves the series one group and `why` says why: more than 1000 marks, rasterized, its group
not in panel.svg, an id taken, or `panel.svg draws 3 marks for its 4 points` — matplotlib skips
a mark it cannot place (a value ≤ 0 on a log axis), and a count that does not match is never
guessed at. A mark far outside the view is still drawn, clipped, and keeps its id. A bar
series' bars carry, on their own `<g>`, `data-index` (the bar's index in its container),
`data-value` and `data-key`.

A legend entry made from the axes' labelled artists (`ax.legend()`, `fig.legend()`) carries
`series`: the part (or group) its handle is. The join is by artist — the entry's handle is the
artist in the same place of `get_legend_handles_labels()`, used only when the legend's texts
are those labels one for one — never by text: a legend of hand-picked handles has no `series`.

**Mesh (0.11.0).** A part `idofig.mesh` drew carries `mesh: {path, faces, vertices,
file_faces, file_vertices, bounds}`: the file, relative to the project root in POSIX form
(absolute when it is outside the project); the triangles and vertices it drew (vertices as the
file stores them: an STL stores three per facet); the file's own triangles and vertices
(0.12.0; equal to the drawn ones unless the mesh was simplified, see Meshes); and `bounds`,
`[[xmin, ymin, zmin], [xmax, ymax, zmax]]` of the drawn triangles in data coordinates after
the file's node transforms, rounded to 6 decimals (a simplified mesh's corners move a little,
so its bounds may differ from the file's in the last digits). An editor loads the file
by `path` to show it in 3D, and the bounds are the box the panel frames.

**Anchors (0.10.0).** An axes of a flat projection gives, per linear or log axis, two
`[data, point]` pairs read from matplotlib's data transform at its limits: `anchors: {x: [[x0,
px0], [x1, px1]], y: [[y0, py0], [y1, py1]]}`, in the same points as `bbox` (y down, from the
crop's corner when trimmed: add `trim`'s `x_pt`/`y_pt` for panel.svg's own coordinates) and
before `matrix` (a turned axes' value is placed in `frame`, then mapped). A value `v` is at
`p0 + (v − d0) / (d1 − d0) × (p1 − p0)` on a linear axis, the same in `log v` on a log one. A
symlog, logit or function axis, and a polar or 3D axes, has no anchors for that axis.
`categories: {x: ["sham", "low", "high"]}` names the category each value of a categorical axis
stands for (value = index).

**Build (0.10.0).** `build` is a hint for an application that reveals the panel step by step;
idofig animates nothing. Each step names parts or groups of `parts` (a group expands to its
`members`; a series with `addressable` marks expands to `<part>.<i>`), a `stage` and an
`entrance`, in this order: one `scaffold` step (every axes' background, spines, axes, axis
labels and titles, and the figure's suptitles), one `grid` step (the gridline groups), one
`data` step per series or unnamed mark in the order matplotlib draws them (by axes, then
zorder, then the order they were added), one `legend` step per legend or colorbar, and one
`annotation` step per free text. Entrances are a closed vocabulary: `draw-on` (a line),
`grow` (a bar series, from its `baselines`), `stagger` (addressable points, by `data-index`),
`fade` (everything else). The figure's background, parts drawn inside a listed part (tick
labels in an axis, a legend's entries, a colorbar's contents) and parts that are not drawn are
in no step; what is drawn and unnamed is not in any step either, and stays visible throughout.

**What the script set (0.24.0).** Read-only facts an inspector shows as the value an unset key would have — never
style keys. Each named axes carries `script: {xlim: [a, b], ylim: [c, d], frame_mm: [w, h]}`: the limits as the
script left them, read before any override is set, in matplotlib's order (an inverted axis reads inverted; see
*Shape inside a panel*, Limits), and the size in mm its frame prints at without its own `w_mm`/`h_mm` (a twin's
count as its own; for an axes with neither, its frame as drawn, before `scale`/`rotate`). The scale kind is
`xscale`/`yscale`, which no style key changes. A legend part carries `script: {entries: [{label, part?}]}`: its
entries in the order the script made them — the indices `order` lists — with the script's labels (a `text`
override on an entry does not change it) and each entry's part name. A limit or label stays set on a figure
after a save (a notebook saving again, a warm worker): what an earlier save left is still the script's unless the
script set it since, as for `base`, so a warm save reports what a cold one does.

**The grid (0.24.0).** `grid` says whether the panel's `layout.width_ratios`/`height_ratios` apply — decided by the
code that applies them, so the two never disagree:

```json
{"applies": true, "nrows": 1, "ncols": 2, "width_ratios": [2.0, 1.0], "height_ratios": [1.0],
 "cells": {"left": {"rows": [0, 1], "cols": [0, 1]}, "right": {"rows": [0, 1], "cols": [1, 2]}},
 "outside": {"cbar.bar": "colorbar", "twin": "twin", "zoom": "inset"}}
{"applies": false, "code": "no-layout-engine", "reason": "this panel has no constrained layout engine (…)"}
```

`width_ratios`/`height_ratios` are the ratios in effect (style.json's when they apply, else the script's; one
each when unset), `cells` each named axes that is a cell of the grid with its span (`[start, stop)`, as
matplotlib's `rowspan`/`colspan`), and `outside` (absent when empty) each other named axes and why: `colorbar`,
`inset`, `twin` (drawn in the frame of the twin drawn first, which is the cell), `placed` (placed by the script
outside the grid). `code` is one of `styling.GRID_CODES` (*Shape inside a panel*, Grid ratios).

## figure.lock.json — schema 1

`{schema, figure, producers{id: {run, files{path: sha256|null}, journal, discovered,
built_with, unplaced?}}, panels{id: {producer, shared, size, style, draws?, svg, manifest, render,
builder_render, idofig}}, figure_svg}`.
A panel is **stale** when its producer's command, files, journal preset or `unplaced` changed, its size,
style or `draws` changed, its `panel.svg` differs from what the build wrote, or it was drawn under
another `render` number by a build this idofig would draw differently. `built_with` (the
Python, idofig, matplotlib and numpy versions of the process that drew the panels, and mne's
and nibabel's when the producer imported them, 0.13.0) is
recorded, never compared: a new version alone makes nothing stale. A panel's `style` and `size` are what its
save read (0.26.3: the producer's idofig writes them to the run's `_run.json` as `drew`; a producer whose
idofig does not falls back to the fingerprint taken before the run, as `files` and `journal` always do): an
edit landing after the save read style.json leaves the panel stale, one landing before it was drawn and the
panel is fresh — 0.26.2 recorded style.json as fingerprinted before the script ran, so a drawing of an undo
landing mid-run was recorded as the override's. `render`
(`build.RENDER`) changes only in a release that draws an unchanged panel differently. The
lock records two: `render` is copied from the panel's manifest, so it is the render of the
idofig that drew the panel (a producer's `run` may name an interpreter with an idofig of its
own); `builder_render` is the render of the idofig that built it. Beside them, `idofig` is
the version that drew the panel, recorded per panel because a build of some of a producer's
panels rewrites its `built_with`; a reason names an entry without one, written by 0.2.x,
`idofig 0.2.x`. A panel drawn under
another render than this idofig's is stale while its `builder_render` differs too (a
rebuild may draw it differently; a panel with neither was built by idofig 0.2.x). When its
`builder_render` is this idofig's, the producer's own idofig drew it and rebuilding with that
idofig changes nothing: the panel is not stale, and `status` and `check` warn that it was
`drawn by idofig 0.2.2, the one its producer's run uses, …` and what to do — for an older
one, ``upgrade idofig where the producer runs, then `idofig build --force <fig>` ``. Drawn by
0.2.x in a figure.json that says schema 3, which 0.2.x refuses, the warning says instead that
that idofig `cannot read this figure.json (schema 3: a letter offset or colour), so its next
build fails`, and gives the same step. The lock does not see that upgrade, so the panel still
reads fresh; `check`, which runs the producer, then reports ``drawn by idofig 0.2.2 (render
1); its producer now draws with render 2 — `idofig build --force <fig>` redraws it`` rather
than "not reproducible".

**Why a panel is stale, as codes (0.23.0).** A status panel carries `reasons` (the words, one string each,
as before) and `causes`: `[{code, text}]`, one per reason in the same order, **every** reason that applies
(a panel whose script, input, size and style all changed lists all four). **`causes[].code` is the
contract**; the `text` and `reasons` may be reworded in any release. The codes (`build.CAUSES`):

| code | text (as of 0.23.0) |
|---|---|
| `not-built` | `not built yet` (no panel.svg) |
| `never-built` | `never built by idofig` (a panel.svg the lock has no entry for) |
| `no-producer` | `no producer draws this panel` (state `orphan`, or `missing`) |
| `image-missing` | `<path> not found` (an image panel's file) |
| `script-changed` | `<path> changed` — a file its producer's `run` names |
| `input-changed` | `<path> changed` — an input or an imported module |
| `input-added` | `new input <path>` |
| `input-dropped` | `<path> is no longer an input` |
| `input-missing` | `<path> is missing` |
| `command-changed` | `the producer's command changed` |
| `journal-changed` | `the journal preset changed` |
| `unplaced-changed` | `the producer's unplaced panels changed` |
| `inputs-older` | `built from older inputs than the rest of its producer` |
| `resized` | `resized to <w>×<h> mm` |
| `style-changed` | `style.json changed` |
| `draws-changed` | `now draws its script's '<name>'` |
| `svg-edited` | `panel.svg was changed outside idofig` |
| `render` | `drawn by idofig <v>; idofig <this> may draw it differently` |
| `failed-changed` | `changed since the last failed build` |
| `piece-detached`, `piece-missing`, `piece-stale` | a piece's state, with compose's reason (see Pieces) |

**Upgrading to 0.23.0.** Render 12: an explicit `dx_mm`/`dy_mm` of 0 on one of two twins disagrees with a
move on the other (the first twin's applies, a warning says so). Every panel is stale once; a panel without
that disagreement is drawn as before but for its manifest's `render`.

**Upgrading to 0.22.0.** Render 11: a re-boxed axes with a twin is drawn from both twins' keys, and a
manifest says what does not follow a re-box (a shared colorbar, an inset placed in a host with a locator of
its own). Every panel is stale once; a panel with none of these is drawn as before but for its manifest's
`render`.

**Upgrading to 0.18.0.** Render 8 still: no panel is drawn differently and no manifest changes.
The lock records a producer's `unplaced` and a panel's `draws` (only when set), and both count: a
panel of a producer with `unplaced` built by 0.16–0.17 is stale once ("the producer's unplaced panels
changed"); one build makes it fresh.

**Upgrading to 0.13.0.** Render 6 still: nothing is stale and no panel is drawn differently.
`idofig.image` and `idofig.neuro` are new; a producer that imports mne or nibabel records their
versions in the lock's `built_with`, which is never compared.

**Upgrading to 0.12.0.** Render 6: every panel is stale once. A mesh of more than 100 000
triangles is drawn simplified (`max_faces`; pass `max_faces=None` to draw it whole, as 0.11.0
did), and every mesh part's `mesh` gains `file_faces` and `file_vertices`. Other panels are
drawn as before; unbumped, a large-mesh panel built by 0.11.0 read fresh while `check`, which
redraws it, failed it as not reproducible.

**Upgrading to 0.11.0.** Render 5: every panel is stale once. A 3D axes' role is `axes3d`, not
`axes`, and its `props` gain `elev`, `azim`, `roll`, `zoom`, `proj`; an axes named by a gid has
the role it is (`axes`, `axes3d` or `colorbar`), where it had `author`. Nothing is drawn
differently and no name changes: only manifests change. Unbumped, a 3D panel built by 0.10.0
read fresh while `check`, which redraws it, failed it as not reproducible.

**Upgrading to 0.10.0.** Render 4: every panel is stale once. Bars, scatters, marker lines
and drawn grids gain data attributes, mark ids and gridline names in panel.svg; nothing is
drawn differently, no existing name changes, and a panel with none of them keeps its bytes.
Manifests gain `data`, `series`, `anchors`, `categories` and `build`, and the gridline and
`main.bars<k>` parts: a pattern such as `main.*` now also styles the gridlines, and the stroke
check reads them (one finding for `main.xgrid.*`).

**Upgrading to 0.9.0.** Render 3 rebuilds manifests with common geometry and composed
artist boxes. Named images gain an outer SVG group enclosing their native transform and clipping;
other unedited SVG drawing stays the same.

**Upgrading from 0.2.x.** Every panel is stale (render 2) until `idofig build` redraws it.
Its panel.svg keeps its bytes unless it has a named rasterized part (every continuous
colorbar: matplotlib rasterizes its solids), a 3D axes, an axes background or legend
frame named by a gid (it gains `data-idofig-role`), or a legend named by a gid, or its script
changes the figure's size after `idofig.panels()` (it is saved at its place size; 0.2.x saved
it at the script's size, and compose warned that it was drawn at another size). A legend's
gid now names its frame, entries and title: a figure legend's were named after `legend`
(`legend.<entry>`), and a style.json entry naming one is detached, reported, until it is
moved to `<gid>.<entry>`; an axes legend's had none. Its manifest:

* gains `render`, the values of the new properties, a patch's `linestyle`, `thinnest_pt`, and
  a box for each collection matplotlib measured as infinite (and a quiver's own);
* reads `none` for a colour nothing is drawn in (0.2.x wrote `#000000`), `face` for a
  collection's edge drawn in its face colour, and `null` for a width its marks do not share
  and for a number that is not finite (0.2.x wrote `NaN`);
* loses the boxes of parts that are never drawn, and measures others anew: a clipped text as
  far as it is seen (`null` if none of it is), a 3D axes' text at its projection, a
  rasterized collection with its marks at the size they print at, and every box of a panel
  whose figure dpi is not 72 (`set_dpi(300)`) in points (0.2.x measured it at dpi/72 its size
  and distance from the corner), and every text and legend in the SVG's text metrics (0.2.x
  measured them on Agg at 72 dpi);
* may gain a font warning, which `check` reports: a text in a generic family (`sans-serif`,
  `serif`, …) is checked as the face it resolves to (see Determinism).

## Meshes (0.11.0)

`idofig.mesh(ax, path, *, name=None, color=None, scalars=None, cmap="viridis", vmin=None,
vmax=None, shade=True, smooth=True, alpha=None, rasterized=None, max_faces=100_000,
background=None)` draws a
triangle mesh file on a 3D axes
(`add_subplot(projection="3d")`; any other axes is an error) and returns its collection. The
file is input data the producer reads, like a `.npy` — never a figure format: list it in the
producer's `inputs`, or editing it leaves the panel fresh.

* `path`: `.glb`, `.gltf`, `.stl`, `.ply` or `.obj`, relative to the producer's working
  directory (the project root under `build`) or absolute, read with trimesh (a dependency
  imported only by `idofig.mesh`; `import idofig`, composing and the server never import it).
  A scene is flattened with each node's transform applied, nodes in name order. Vertices are
  kept as stored (none merged), so a per-vertex field computed for the file matches it.
  Triangles only; a scene's point clouds and paths are skipped, and a file with no triangle
  is an error.
* Colour, first that applies: `scalars` — one value per vertex (averaged over each face's
  three) or one per face (per vertex when the counts are equal), through `cmap`, `vmin`,
  `vmax` (style.json's collection `cmap`/`vmin`/`vmax` override them) — then `color`, then the
  file's own vertex or face colours (a glTF material sampled to colours), then `#c8c8c8`.
  `background` (0.13.0; one colour, or one per face; it needs `scalars`) colours the faces whose
  scalar is NaN — among per-vertex scalars, a face with a NaN corner — which otherwise take the
  colormap's "bad" colour (transparent); it follows a simplified face as its value does.
* `max_faces` (0.12.0): a file of more triangles is simplified to at most `max_faces`, about
  that many, before anything else is computed from it (normals, bounds, rasterizing); `None`
  draws every triangle, and anything but a whole number ≥ 1 or `None` is an error. A surface
  past 100 000 triangles is mostly triangles smaller than a printed pixel at a panel's size.
  The simplification is quadric edge collapse (fast-simplification, a dependency imported only
  then): vertices at the same position are merged first (an STL's three per facet; unmerged,
  no edge is shared and whole triangles were removed: 31 % of a test sphere's area was left),
  zero-area triangles are left out, and edges collapse until no more than `max_faces` remain.
  Every triangle left is one of the file's with its corners moved, so a value or colour per
  face follows it exactly: `scalars` per vertex are averaged per face on the file's mesh as
  before, then each drawn face takes its file face's value; per-face `scalars` and the file's
  own colours likewise. If which file face a drawn one came from cannot be recovered (the
  library's replay of its collapses disagreeing with its result), the mesh is refused, never
  drawn with colours on the wrong faces. The same file and arguments give the same triangles
  (the algorithm has no randomness; a rebuild is byte-identical), under a given
  fast-simplification build, as the bytes are under a given matplotlib. It needs
  fast-simplification 0.1.11 or later: 0.1.7 and 0.1.8 simplify differently on the first call in
  a process (a rebuild differed; `test_a_simplified_mesh_panel_rebuilds_byte_for_byte` fails
  under 0.1.7), and 0.1.9 and 0.1.10 require numpy 2. trimesh's own
  `simplify_quadric_decimation` calls the same library but cannot say which triangle each one
  came from, so idofig calls it directly. Inside a project (`IDOFIG_ROOT` set, as in every build and warm
  worker) the result is kept in `.idofig/cache/simplify/<sha256>.npz` (0.31.0), keyed on the vertices' and
  faces' bytes, dtypes and shapes, `max_faces` and fast-simplification's version, and read back as stored
  (no pickle): the same arrays, so the same bytes. A 327 680-face surface took 0.89 s to simplify and
  0.015 s to read back; a cortex producer simplifying 15 surfaces paid that at every boot and build. An
  unreadable or unwritable cache simplifies. A 152 096-face surface
  built in 2.1 s whole, 1.7 s at 100 000 and 1.2 s at 50 000 (matplotlib 3.11.2, Apple M2 Max,
  2026-10-09; the simplification itself 0.1 s). Better still, commit a small file:
  `idofig mesh-simplify data/cortex.ply data/cortex-50k.ply --faces 50000` writes the same
  simplification as a file (`.ply` keeps the file's colours per face; `.glb`, `.obj` and `.stl`
  are written only for a file without colours, which they could not keep per face; writing over
  the file being read is refused). The source may also be a FreeSurfer (`lh.inflated`, `rh.pial`) or
  GIFTI (`.surf.gii`) surface, read as `idofig.neuro.surface` reads it (nibabel, the `[mri]` extra; 0.30.0:
  refused, "file_type 'inflated' not supported").
* `shade=True` is a headlight: at every draw each face is `rgb × (0.35 + 0.65·|n·v|)`, n its
  normal and v the direction to the viewer under the axes' current elev, azim and roll (in
  the axes' box, where a normal is scaled by the inverse of the box's stretch), so a view set
  in style.json is lit from the front.
* `smooth=True` lights each face by a normal smoothed over its neighbours, not its own (lit
  flat, the small irregular triangles of a cortical surface come out speckled): each vertex's
  normal is the sum of the unnormalized normals (twice the area) of the faces around it,
  normalized, and a face's is the sum of its three corners', each first turned to the face's
  side. A face none of whose vertices another face shares (an STL's: three of its own per
  facet), or whose smoothed normal vanishes, keeps its own. The sums assume the file winds its
  faces consistently, as a manifold export does; where neighbours are wound oppositely a
  vertex's normal is partly cancelled, which no rule can mend without knowing the outside.
  `smooth=False` lights every face flat. Colours stay one per face.
* The projection is the one matplotlib draws, made for all triangles at once: the corners
  through `np.dot(M, …)`, a face's depth by the collection's zsort (the mean of its corners'),
  furthest first, the same 2D triangles, colours and returned zorder (a test compares them
  with matplotlib's own). Faces of equal depth are drawn in the file's order, as matplotlib
  before 3.11 draws them; 3.11's sort is not stable, and its order for a tie could differ by
  CPU. A collection clipped to the view (`axlim_clip`), with path codes or a fixed sort depth,
  or on a non-linear axis is projected by matplotlib itself. matplotlib before 3.11 projects
  face by face in Python: a 149k-face mesh's build took 12–14 s under 3.10.9 and takes 2.9 s.
* The axes' limits become the bounds of every mesh drawn on it so far (a flat mesh gets a
  thousandth of its largest extent across) and its box aspect their extents, one scale for x,
  y and z, at the axes' current zoom. Axis visibility is the script's (`ax.set_axis_off()`).
* No edges are drawn. Past `MESH_VECTOR_FACES` = 20 000 drawn faces (`rasterized=None`) the mesh is
  rasterized — at `savefig.dpi`, 600 or the journal's `minDpi` if higher — with antialiasing
  off, which leaves no seams between triangles; it keeps its name in panel.svg (one `<image>` in
  `<g id="main.mesh.cortex">`). A vector mesh's triangles may show hairline seams where an SVG
  viewer antialiases each one. A rasterized mesh keeps the pixels of its last two draws (0.31.0), each under a
  key of everything they are drawn from — the projection matrix, the display and offset transforms and
  offsets, the lit face and edge colours, line widths, styles, antialiasing, alpha, clip box, snap, joins
  and caps, and the raster buffer's size and dpi — and puts them back instead of drawing when the key is
  equal (a path effect, sketch, hatch, clip path, agg filter or non-affine transform: always drawn). A warm
  save of a six-mesh panel that changed one mesh went 1.7 → 0.5 s; each key is covered by a test that
  changes it and compares with a save that kept nothing.
* matplotlib sorts a 3D axes' collections as wholes: two meshes that pass through each other
  are drawn one over the other. Put such meshes in one file.

`idofig add-panel FIG PANEL --mesh <project file>` (the RPC's `add_panel` with `mesh`; the
`mesh` template, implied) writes a producer that draws the file on a 3D axes named `main`,
axis off, with the file in its `inputs`, coloured by example values (its height) with a colorbar
`cbar.value` that follows it (0.31.0). The file must be inside the project. A FreeSurfer surface (`lh.*`,
`rh.*`) or a GIFTI `.gii` (0.31.0; refused before) writes the `surface` template instead: `neuro.surface` with
example values and a colorbar, the hemisphere from the file's name. `--template slice` writes a
`neuro.volume_slice` of synthetic volumes with a roi, a crosshair and a colorbar. Both are among the templates
held to yielding no finding.

## Images and neuroscience panels (0.13.0)

Helpers that draw on an axes the producer made and name what they drew (Part names, *Helper
parts*). Every file they read is input data: list it in the producer's `inputs`, or editing it
leaves the panel fresh. Every size they take is in mm on the page.

**`idofig.image(fig, src, left, bottom, width, height, *, name, trim=True, **imshow)`** shows a
raster render — a file matplotlib reads (PNG; JPEG or TIFF through Pillow) or an (H, W), (H, W,
3) or (H, W, 4) array — as large as fits in the box (mm from the panel's bottom-left, as
`axes_mm`), its aspect kept, centred, on a new axes named `name`, axis off; the image is
`<name>.image`. It is embedded with `interpolation="none"` unless the call says otherwise: the
SVG carries the image's own pixels, never ones resampled to a dpi. With `trim`, an image with an
alpha channel is first cropped to its pixels with any alpha and bled (`rasters.bleed`): each
fully transparent pixel takes the colour of the nearest pixel with alpha along its row or column
(the row on a tie; repeated until every pixel has one), its alpha unchanged. A renderer leaves
black under alpha 0, and a filter or viewer that blends colour and alpha separately draws it as a
dark fringe. The axes' data coordinates are the file's pixels — x right, y down, a pixel's centre
on whole numbers — cropped or not, so a point measured on the render (an electrode, an anchor) is
drawn on it where it was measured. `rasters.crop_alpha` crops without bleeding. numpy only.

**`idofig.neuro`** (`pip install "idofig[eeg]"` for topomaps, `"idofig[mri]"` for surfaces,
slices and what is read from volumes, `"idofig[neuro]"` for both; the marks need neither;
importing `idofig.neuro` imports neither mne nor nibabel, and calling a helper without its extra
is an error that names it).

*Topomaps* (`eeg`):

* `topomap(ax, values, pos, *, mask=None, sensors=False, contours=0, cmap="RdBu_r", vlim=None,
  clip=True, marker_mm=0.8, mask_color="black", label=None, label_props=None, **mne_kwargs)`
  draws `mne.viz.plot_topomap` of one value per channel at `pos` (an mne `Info` or an (n, 2)
  array) and returns the map's image. `vlim` defaults to ± the largest finite |value|. `mask` (n
  booleans or channel indices) marks channels with filled dots `marker_mm` across (`mask_params`
  merges over them). The outlines take the rc's `axes.linewidth`; with `clip` the map is clipped
  at the head outline (the circle through its extremes), where mne clips about 1 % outside it.
  The outlines are named by shape, not order: the head is the outline with the most points, the
  nose the one with three, the ears left and right of the head's centre. `label` (a cluster's
  p, say) is written under the head, `<axes>.label`, with `label_props`.

*Surfaces* (`mri`):

* `surface(ax, surf, values=None, *, sulc=None, hemi=None, view="lateral", threshold=None,
  cmap="RdBu_r", vmin=None, vmax=None, name=None, background=None, outline=None,
  outline_color=None, proj="ortho", zoom_to_fit=True, **mesh_kwargs)` draws a cortical surface — a
  FreeSurfer surface (`lh.inflated`), a GIFTI `.surf.gii`, or any file `idofig.mesh` reads; or a
  list of them (both hemispheres on one axes, `values`, `sulc` and `outline` lists to match) — on
  a 3D axes as idofig meshes (Meshes: lit from the viewer, simplified past `max_faces`, the
  manifest's `mesh.path` the surface file), axis and background off, each named
  `<axes>.mesh.<name (one surface only), else its hemisphere, else its file's stem>`; returns the
  collection, or the list. `values` (per vertex: an array, a FreeSurfer morph file,
  `.mgh`/`.mgz`, or GIFTI data) colour it through `cmap`; a face with a vertex that is NaN or
  under `|threshold|` shows the anatomy instead: two greys from `sulc` (per vertex, FreeSurfer's
  sign: `#8c8c8c` where a face's mean is positive, a sulcus; `#c8c8c8` otherwise), else
  `background` (default `#c8c8c8`; a medial wall left NaN takes it). Without `values` the whole
  surface is its anatomy. The mesh's `background` is how: `idofig.mesh(..., background=)` (one
  colour, or one per face) colours the faces whose scalar is NaN, and style.json's
  `cmap`/`vmin`/`vmax` still restyle the rest. `outline` (a boolean per vertex: a region, a
  cluster) draws the faces with vertices both in and out of it — its border, one face wide — in
  `outline_color` (the rc's `axes.edgecolor`), over any value and hidden wherever the surface
  hides it. `view` starts the camera, in RAS (`VIEWS`): left `lateral` (elev 0, azim 180) and
  `medial` (0, 0), right `lateral` (0, 0) and `medial` (0, 180), `dorsal` (90, −90: anterior up,
  left on the left), `ventral` (−90, 90: anterior up, left on the right), `anterior` (0, 90),
  `posterior` (0, −90), or `(elev, azim)`; lateral and medial need one hemisphere (`hemi`, or a
  file named `lh.*`, `rh.*`, `*hemi-L*`, `*.L.*`, …). style.json's `elev`/`azim`/`roll`/`zoom`/
  `proj` on the axes turn it from there, as for any mesh.
* `fit(ax, margin=0.98)` (what `zoom_to_fit` does) zooms the meshes on a 3D axes to fill `margin`
  of the box the axes was placed in, under its view and projection, and returns the zoom (rounded
  to 4 decimals; style.json's `zoom` overrides it). A 3D axes draws in the square of its shorter
  side, so a box that is not square could not be filled: the axes is made the square of the box's
  longer side, centred on it (moved by the small offset matplotlib draws its box at, so the
  meshes are centred), and may overlap its neighbours, its background off. The fill is measured
  where matplotlib projects every vertex, and is exact in an orthographic view. The box is the
  axes' place when `fit` is first called on it; a later call fills the same box.
* `view_size(surf, view="lateral", hemi=None)` is the width and height, in the surface's mm, of
  one surface or several seen from `view` orthographically: the shape of the box a fitted surface
  fills, so a layout can size its axes and give several views one scale. Up on the screen is z
  turned toward the viewer, and right is up × the direction to the viewer.
* `surface_views(fig, left, bottom, width, height, surfaces, values=None, *, views=((left,
  lateral), (left, medial), (right, medial), (right, lateral)), sulc=None, outline=None, gap=1.5,
  tags=None, name="brain", **surface_kwargs)` lays out views in a row (each a hemisphere —
  `left`, `right` or `both` — and a view; `surfaces`, `values`, `sulc`, `outline` dicts by
  hemisphere) at one scale, as large as fits in the box, centred, `gap` mm apart: each view's box
  is its `view_size` times the scale, and its 3D axes, `<name>.<hemisphere>.<view>`, is fitted to
  it. `tags` (True: `L lat`, `R med`, `ven` …; or one text per view) are written under the views
  as `….tag`. Returns the axes and the scale (mm on the page per mm of brain).
* `parcel_values(annot, values, default=nan)` spreads {parcel name: value} over the vertices of a
  FreeSurfer `.annot` (or a GIFTI label file); a parcel not given, or no parcel, gets `default`;
  a name the file does not have is an error.

*Volumes* (`mri`). A volume is a path nibabel reads, a nibabel image, or `(either, k)`: the k-th
volume of a 4-D file. It is turned to RAS (`as_closest_canonical`: no resampling); an oblique
volume is an error.

* `volume_slice(ax, anatomy=None, *, axis="z", at=0.0, overlay=None, cmap="RdBu_r", vmin=None,
  vmax=None, norm=None, threshold=None, mask=None, roi=None, roi_color=None, roi_width=None,
  crosshair=None, crosshair_color="white", crosshair_width=None, halo=None, halo_pt=0.8,
  orientation=False, coordinate=False, extent=None, anatomy_limits=None, radiological=False,
  interpolation="nearest", anatomy_interpolation="bilinear")` cuts each volume at its voxel
  nearest `at` mm along `axis` (`x` sagittal, `y` coronal, `z` axial); `at` outside one is an
  error. The axes' units are mm (`imshow` extents at the voxel edges), so volumes on different
  grids line up as they are; `extent=(left, right, bottom, top)` crops the slice, else the anatomy
  (else the overlay) frames it. Axial and coronal slices are neurological (the subject's left on
  the left) unless `radiological`; sagittal has anterior on the right. The anatomy is grey from
  its 1st to 99.5th percentile of finite non-zero voxels unless `anatomy_limits`; the overlay is
  hidden where it is NaN, under `|threshold|`, or where `mask` (on the overlay's grid) is 0;
  `norm` and `vmin`/`vmax` exclude each other. The roi is its 0.5 contour in `roi_color`/
  `roi_width`, else the rc's `axes.edgecolor` and `axes.linewidth`. `crosshair` (x, y, z mm)
  draws its two in-plane coordinates as lines across the slice in `crosshair_color`
  (`crosshair_width`, else the rc's `axes.linewidth`). `halo` (a colour) draws the roi and the
  crosshair over a line `halo_pt` wider in it. `orientation` writes the sides' letters inside the
  slice, white over a dark halo: True the horizontal pair in the top corners (L and R, or P and A
  on a sagittal slice; swapped when radiological), `"all"` all four at the edges' middles (with
  P/A, I/S). `coordinate` writes under the slice where it is cut — `z = 12 mm`, or with a
  crosshair `x = −25, y = −22, z = −14 mm` (typographic minus, whole mm). Parts:
  `<axes>.anatomy`, `<axes>.overlay`, `<axes>.roi`, `<axes>.crosshair.h`, `<axes>.crosshair.v`,
  `<axes>.mark.<letter>`, `<axes>.coordinate`. Equal aspect, axis off. Returns the overlay's
  image, else the anatomy's.
* `centroid(volume, threshold=0.5, side=None)` is the mean position (x, y, z mm) of the voxels
  above `threshold`, on the subject's `left` (x < 0) or `right` (x > 0) only when `side` says;
  none is an error. Where to cut through a target, or aim a crosshair.
* `line_profile(volume, through, axis="x", *, start=None, stop=None, step=1.0, mask=None,
  average_mm=0.0)` samples the volume along the line through `through` parallel to `axis`, from
  `start` to `stop` mm along it (default: the volume's span) every `step` mm, and returns the
  positions and the values. Trilinear over the voxels that are finite and inside `mask` (on the
  volume's grid), weighed by it: NaN where less than half the weight is there, so an edge is not
  eroded toward zero. With `average_mm` each sample is the mean (NaN ignored) over points every
  1 mm out to that distance across the line in both other axes. numpy only. Exact on a field
  linear in x, y and z.

* `volume_to_surface(volume, surf, *, radius=1.0, samples=5, wider=3.0, wider_samples=7,
  mask=None, cortex=None, fill=True)` gives one value per vertex of a surface file: the mean (NaN
  ignored) of `samples` points along the vertex's normal (its faces' unnormalized normals summed,
  normalized) from −`radius` to +`radius` mm, each read as `line_profile` reads (trilinear over
  finite voxels inside `mask`, NaN under half the weight). A vertex none reached is read again to
  `wider` mm with `wider_samples` points (None: not). `cortex` (a boolean per vertex, or a
  per-vertex file, > 0 inside) makes every other vertex NaN (the medial wall); with `fill` a cortex
  vertex still unread takes the mean of its read neighbours, repeated inward, and an island with
  none stays NaN. nilearn's `vol_to_surf(kind="line")` samples the same lines but lets a NaN voxel
  make its point NaN: on the carrier-only letter's group means over fsaverage40k (2026-10-11) the
  two agreed on every NaN, at r ≥ 0.9986 with a median difference of 6·10⁻⁶ V/m, differing only at
  the brain mask's edge. numpy only.

*Marks* (no extra):

* `electrodes(ax, xy, names, *, colors="black", signs=None, radius_mm=1.15, labels=True,
  box=None, obstacles=None, label_color=None, fontsize=None, weight="bold", halo="white")` draws
  at each point (the axes' data units: a render's pixels, a cap map's coordinates) a disc
  `radius_mm` across in its colour with a white edge (0.6 pt), a white + or − (0.9 pt, 0.55 of the
  radius each way) from `signs` (1, −1; 0 or None: none), and with `labels` its name. Discs,
  signs and labels are drawn in mm from the axes' corner (they follow the axes wherever it is
  moved). The labels are placed by `place_labels(xy, sizes, radius, box, obstacles)`: each in one
  of 12 directions at 0.45, 1.9 or 3.4 mm beyond its disc, scored by 60 per mm² outside `box`
  (default the axes, less 0.3 mm), over a disc (the electrodes' and `obstacles`', x, y in data
  units and a radius in mm, each 0.25 mm wider) or over another label (each 0.35 mm wider), plus
  the step and 0.35·|sin| of the direction (beside before above or below); four labels or fewer
  by trying every combination, more by moving one at a time to its best place until none moves.
  A placement with labels overlapping each other or outside the box is an error, never drawn. A
  label set off from its disc gets a leader in its colour. Parts: `<axes>.electrode.<name>` (a group of
  `….disc`, `….label` and `….leader`, 0.31.0), `….sign`, `….sign.v`. Returns the labels' centres.
* `project(ax, points)` is where `points` (n × 3 on a 3D axes, n × 2 on a 2D one) are drawn, in mm
  from the panel's bottom-left, as the axes is placed and turned when it is called (place it with
  `axes_mm` on a `layout=None` panel so that is where it prints); a view turned later in
  style.json moves the drawing, not anchors computed before.
* `callouts(fig, anchors, labels, *, centre=None, reach=4.0, spacing=None, name="callouts",
  color=None, fontsize=None, gap=0.4)` draws, on a transparent axes over the whole panel named
  `name`, a leader from each anchor (panel mm) `reach` mm away from `centre` (default the anchors'
  mean) and its label `gap` mm beyond it — left of an anchor left of the centre, right of the
  others. The labels on each side are at least `spacing` mm apart (default 1.2 lines): sorted by
  height, pushed up until each clears the one below, then centred where they wanted to be. Parts
  `<name>.<label>`, `<name>.<label>.leader`.

`idofig add-panel FIG PANEL --template topomap` writes a producer that draws an example scalp
map with an mne montage, its dots and a colorbar. Use every channel the recording has: with
`sphere="eeglab"` a channel below the head's equator (an inferior ring, z < 0) is drawn outside the head
outline, as EEGLAB draws it, never dropped — filtering channels by z removes data from the map.

## Docs for agents and the skill (0.13.0)

What an agent needs to work on figures ships with idofig, so it matches the version a project
runs: `docs/agents.md` (which file holds each adjustment, the rules, the neuroscience helpers, the
loop), `docs/producers.md`, this file, `README.md` and `CHANGELOG.md`. A wheel carries them as
`idofig/docs/<file>`; a checkout or an editable install reads them from the repository.
`idofig docs` prints the version and each one's path (`idofig docs spec` one path, `--json`
both); it imports only the standard library.

`idofig skill install` writes the pointer skill (`src/idofig/skill/SKILL.md`: when to use idofig,
and "run `idofig docs`, read `agents.md` first" — no API) as `idofig/SKILL.md` into each skill
directory: `--dir DIR` (repeatable), else the project's `.claude/skills` with `--project`, else
`~/.claude/skills` and, when it exists, `~/.agents/skills`. The file carries the marker
`<!-- idofig:managed-skill`; idofig rewrites only a file with it (`updated`; the same text is left
`current`). A target that is a link, or whose directory is (a copy another tool owns, which a
write would change through the link), or a file without the marker (one a user wrote) is
refused, every target checked before any is written; `--force` replaces it, a link by unlinking
the link itself, never writing to what it points to. Remove the marker to keep a file of your own.
`idofig skill show` prints the skill.

## Determinism

Panels start from matplotlib's defaults plus the journal preset (`idofig.panels()` resets
the rc first, so a matplotlibrc never leaks in); fonts are the bundled Liberation Sans
(Arial metrics), named in the SVG as `Arial, 'Liberation Sans', Helvetica, sans-serif`; no
metadata; producers run with `PYTHONHASHSEED=0` and `MPLBACKEND=Agg`. A direct run sets no
`MPLBACKEND`: `idofig.panels()` selects Agg once it has found its figure, whatever a
matplotlibrc's `backend:` line names (`build`'s `MPLBACKEND` overrides that line too). A
session keeps its backend, chosen or not yet (a notebook's inline or widget backend,
IPython's `%matplotlib qt`, `python -i make.py` and `%run make.py` before anything is plotted,
an `MPLBACKEND` set for it; switched, none of the author's later plots showed, and matplotlib
3.8 closed their open figures). IPython is a session while its shell runs (Jupyter, the
IPython terminal, `%run`), not because a library imported it: seaborn imports ipywidgets
wherever it is installed, which imports IPython, and a plain run is still switched to Agg.
In a session each save draws its panel on an Agg canvas of its own at the figure's dpi, the
session's canvas and dpi given back after (a Retina display doubles a GUI's or a browser's
canvas dpi, which changes the layout: that doubling is undone, never a dpi the script set,
and the figure's own dpi is given back with it; an svg canvas cannot measure a part). What a script measures before it
saves — `ax.clabel`, adjustText, `fig.canvas.draw()` — a session measures on its own canvas,
so on a Retina GUI or an svg canvas such a panel may differ from `build`'s, and `check` then
reports it not reproducible: build it, or run the script, to write the panel to commit.
Rebuilding from the same inputs gives the same bytes; `idofig check` verifies it.

A script may change the rc after `idofig.panels()` (a house style, say), but every panel is
saved under a fixed rc context, `draw.SAVE_RC`, whatever the script set: `svg.fonttype =
none` (text stays text, so its size can be checked), `svg.hashsalt = "idofig"`,
`savefig.bbox = None` and `savefig.pad_inches = 0` (the panel is never cropped to its ink;
it is exactly its `place` size). Every save draws the panel at the size `idofig.panels()` made
it, whatever size the figure has by then, and gives the figure its size back after: a GUI
canvas sizes a figure to its window (macosx's, in whole pixels, as it is made: an 88 × 60 mm
panel was saved at 87.84 × 59.97 mm), and so does a window resized by hand, or a script's own
`set_size_inches`.

A text part whose font is neither the bundled Liberation Sans nor a face that ships with
matplotlib (its `mpl-data`, such as DejaVu Sans or DejaVu Sans Mono: the same file wherever
that matplotlib version is installed) gets a warning in the manifest, reported by `check`:
the panel may lay out differently on another machine. A generic family (`sans-serif`,
`serif`, …) is checked as the face it resolves to through matplotlib's `font.<family>` list,
which the warning names: `font 'sans-serif' resolves to 'Arial' here, which is not bundled
with idofig; …`.

## Edits land warm (0.22.0)

**The rule.** A style or size change can be shown before its script runs again: a *warm worker* — the
producer's script, run once by the producer's interpreter as `python -m idofig.warm` in the environment a
build gives it — keeps the matplotlib figures each `idofig.save` was handed, and re-saves a panel from them
on request, reading figure.json and style.json fresh. That result is **unconfirmed**: it is written only
under `.idofig/warm/<server pid>-<nonce>/` (0.23.0: a pid alone is reused; the directory is held by a lock while its server runs, and the next server removes one whose lock is free; 0.24.0: it is made under a temporary name outside `warm/`, locked, then renamed in, so no server ever sees it unlocked — 0.23 made it, then locked it, and a server scanning between removed it) (never `panels/`, never the lock, never figure.svg), and a build of the
figure — the script run cold — then confirms it. Equal bytes: `warm.confirmed`, and what the build
published is what was shown. Different: the build's result is the panel, `warm.diverged` says so in words,
and the divergence is remembered per panel and kind of change (`style` | `size`; 0.22 remembered it for
the whole producer) in `.idofig/warm.json` with the producer's input fingerprint and the idofig and
matplotlib its last build ran under (the lock's `built_with`), until any of them changes: such a change of
that panel is then not previewed (`refused`, with the reason), and its panels' status carries the
warning `edits are not previewed warm (size): …`. It is also appended to `.idofig/journal.jsonl`. A producer
remembered to diverge on size draws from its size, so once its panels are resized its worker's figures —
made at the old size — are not used for any change: the worker is started again (`starting`) and the
script runs at the new size.

**The failure it prevents.** An edit waited for its whole script: a font size on a topographic-map figure took 2.9 s, a full
run of its producer — imports, data, drawing — for a change only its save reads. Showing a re-saved live figure *as the build*
would be wrong in ways that cannot be seen: a script that reads its figure's size (`ncols = 2 if w > 3`), a
callback, state an earlier save left on the live figure. So nothing warm is ever recorded as fresh — a
crash between the warm result and its confirmation leaves the panel stale, its preview in a directory no
status reads, removed by the next server — and the bytes that land on disk are always a cold run's.

**What makes a warm save equal to a cold one** (measured: every panel of the five figures below):
re-saving a live figure is deterministic in matplotlib; each axes' boxes are put back to where they were
before the script's own save (the layout engine starts from the boxes it finds: re-laid out from an 88 mm
save, a 70 mm one put its clip rectangle 1e-13 elsewhere — the same drawing under another clip-path id);
the per-save keys (`dx_mm`, `dy_mm`, `scale`, `rotate`, `w_mm`, `h_mm`, `ncols`, `order`, `vertices`) are
re-applied from scratch by every save; every other style key is set with matplotlib's setter and stays set.
**Removing an override is previewed when the worker can put the property back (0.28.0):** the first time a
save sets an override on an artist, the worker records what the script left of every property
`styling.REVERSIBLE` lists for its kind — text: visible, alpha, color, fontsize, fontweight, fontstyle,
fontfamily, text; line: visible, alpha, color, linewidth, markersize, markerfacecolor, markeredgecolor; patch:
visible, alpha, facecolor, edgecolor, color, linewidth, hatch; collection: visible, alpha, cmap, facecolor,
edgecolor, vmin, vmax (0.31.0); image: visible, alpha, cmap, vmin, vmax (0.31.0); axes and axis: visible, and a 3D
axes' view — elev, azim, roll, zoom, proj (0.31.0); legend: visible (0.31.0) — and every save puts those back before it
applies style.json, so a removed one is drawn as the script drew it. A mappable's `vmin` and `vmax` are put back
together (one bound at a time can pass through vmin > vmax); a colorbar's solids draw with their mappable's norm, so
their own `vmin`/`vmax` are not put back (removing one is `removed-override`). A 3D view is exact on an axes drawn
with its axis off — a brain's, a mesh's: a 3D axes with tick labels lays them out from its previous draw, so any
change of its view, set or removed, differs warm from cold (as in 0.30), which its confirming build says
(`warm.diverged`). **And every attribute of the artist a
setter replaced (0.29.0):** a setter touches more than its getter tells — a patch's `set_color` also sets its
hatch colour, which 0.28 left as the override's, so a hatched bar whose colour override was removed kept a
green hatch the cold build drew black. The worker reads the artist's own attributes before each setter
runs and keeps, the first time one changes, what it was; it puts those back after the properties, whatever
matplotlib version's setters touch. A setter that changes another object in place (a colormap's colorizer,
a colorbar) is put back through its property. `tests/test_warm_reversible.py` sets each property on every
part of its kind — text with a box, mathtext, markers, an errorbar's lines and caps, hatched bars with and
without an edge, a histogram, a span, a fill, mapped and unmapped scatters, an alpha per mark, a hatched
fill_between, an image — saves, removes it and compares the removal's preview with a cold build byte for
byte (exact for all, measured under matplotlib 3.8.4 and 3.11.2). **An alpha override on a part whose script
gave an alpha per mark (0.29.0)** draws: matplotlib's `set_alpha` compared the array with the new value and
raised, and the build failed. Only a property an
override set is recorded and put back (a 3D collection's setters recompute its shaded colours), and a
part's kind is read from its last warm save's manifest, else its build's (a worker born on a style.json
that already holds the override). **Not put back:** a mappable a colorbar `follows` — its colormap set
again redraws the colorbar, whose ticks lose labels the script set by hand (`"0"` drawn `"0.00"`,
measured on a real figure; only its `visible` is put back) — **until 0.31.0**: a colorbar now keeps the
script's ticks through any colormap or bound change (*Style overrides*, `styling._keeping_ticks`), so its mappable's
`cmap`, `vmin` and `vmax` are put back like any other's. Removing any other key cannot
be previewed (`refused`: `style overrides were removed (…)`, code `removed-override`). 0.22–0.27 refused every
removal, and the worker then ran its script again — 33 s for a cortex producer — so an undo of a colour
waited for a cold build. A worker is born
only if its own run draws every fresh panel byte for byte as the build did; otherwise it is refused and the
divergence recorded as `run`.

**When confirmation runs.** `CONFIRM_AFTER_S` (1.5 s) after a figure's last warm save — a drag sends many
values, one build confirms them — as an ordinary queued build of that figure; `check` and `warm_flush`
build first whatever is unconfirmed, so nothing that reads the build reads around a preview.

**Every warm result ends in exactly one event naming it (0.23.0).** A `warm` answer carries `seq`, a number
that **increases across servers** (0.24.0: the server's start time in microseconds since the epoch, then one per
result — a later server's seqs are all above an earlier one's while the clock does not go back; 0.23 started
every server at 0, so a GUI holding an old seq read a new server's events as old; it stays below 2^53, exact in a
JavaScript number); the result then ends in one of `warm.confirmed {figure, panels, seq}`,
`warm.diverged {figure, producer, panels, seq, kind, reason}` or `warm.dropped {figure, panels, seq, code,
reason}`, where `seq` is `{panel: n}`. A build decides only the results it drew **from the same files** —
the panel's style.json, size and the producer's fingerprint as the warm save read them, against the style and
size the build's own save read (the lock's, 0.26.3: 0.26.2's lock held style.json as fingerprinted before the
script ran, so an undo landing while the confirming build ran was drawn, compared with the preview of the
override and remembered as `warm.diverged` — switching the panel's previews off — where it is `superseded`); a result the build
did not draw (another panel's build, a cancelled one) keeps waiting and its timer is armed again (0.22
dropped every result of the figure on any build, unsaid). `warm.dropped` codes: `superseded` (a newer warm
save of the panel replaced it, or the build drew the panel from files changed since), `raced` (its files
changed while it was saved: the next save is coming), `failed` (the confirming build failed, or its
confirmation could not be read — 0.24.0), `undecided` (three builds of the figure did not draw it). **Exactly one,
under any interleaving (0.24.0):** a build's decisions are read off disk unlocked, then each is taken only if its
result is still the panel's, removed and decided under one hold of the lock, and only the removed ones are said —
0.23 decided outside the lock, so a save landing meanwhile dropped the old seq as `superseded` and the build
then confirmed it too (`test_warm`, interleaved saves and builds, counts one event per seq). The bookkeeping never
changes a build's outcome: it runs after the build, never raises, and a figure whose bookkeeping fails ends its
pending results as `warm.dropped {failed}` (0.23 answered `build.done ok: false` for a build that had succeeded).

**Why not warm, as codes (0.23.0).** `warm_start` answers `refused: {producer: {code, reason}}` beside the
words, and a `refused` panel of `warm_save` carries `code`; `warm.failed` carries `code` and `log` (the
worker's log under the server's warm directory). The codes (`warm.CODES`): `no-producer`, `not-a-script`
(its run is not an interpreter and a script), `version` (its interpreter runs another idofig), `failed` (its
script failed or the worker ended), `timeout`, `memory`, `diverged` (remembered), `removed-override` (an override
no worker puts back was removed, `REVERSIBLE`; the worker runs its script again at once, so the next edit is warm — 0.22 refused every later edit of the panel),
`stopped` (warm_stop or an eviction while it was asked: not a failure, the next `warm_start` starts it),
`unreadable` (style.json or figure.json is invalid), `not-saved` (its script saved no such panel), `error` (also:
anything that goes wrong starting a worker — 0.24.0 ends it in `warm.failed` with the worker stopped; 0.23 left it
`starting` for ever), `unavailable` (0.24.0: the server's warm directory cannot be made or locked — a read-only
`.idofig`; the server starts and every warm request is refused with this code, where 0.23 failed to start).
`warm.stopped` (an eviction) carries `code: "evicted"`. Every `warm_save` is answered, a result or a refusal,
within the timeouts below — a worker that dies, hangs or is stopped mid-save, and a preview that cannot be
composed, answer as refusals.

**What a script can observe of the worker** (known bounds, 0.23.0). The worker's environment is a build's
(`producer_env`), its working directory the project root, `sys.argv` and `sys.path[0]` the script's, and
it runs the script as `__main__` with `runpy` — so `__file__` and `__name__` are as in a cold run. Before the
script runs it has imported only idofig's standard-library modules (`idofig.draw` imports neither
matplotlib nor numpy): a script that lists `sys.modules` sees `idofig.warm` and `runpy`, and `sys.modules
["__main__"]` is runpy's temporary module, not a file's. The birth gate compares the worker's own run with
the build only for panels that are **fresh**: a stale panel's first warm save is checked by its confirming
build instead, which replaces it if it differs.

**Bounds.** At most `MAX_WORKERS` (8; 3 before 0.28.0, when one figure of three producers evicted every other figure's) live producers per server, the least recently used stopped beyond —
never the producers the latest `warm_save` waited on (0.29.0: a prewarm of other producers evicted the one
being edited). **Boots are queued (0.29.0):** at most `MAX_BOOTS` (2) scripts boot at once, and a producer
whose memory was never measured boots alone, with none beside it — the budget cannot count what it has not
seen; 0.28 booted every producer a prewarm named together, and eight never-measured cortex producers each
took ~30 s of CPU and over 1 GB before one was measured. The queue boots the highest `priority` first
(`warm_start`'s, 0–100; in the order asked among equals) and never past its head, so a smaller producer
asked later never overtakes the one asked first; a producer a `warm_save` waits on is moved to the front
(`EDIT_PRIORITY`), and asking again with a higher priority moves a queued one up. A queued worker is
`starting`; its boot timeout runs from when its script starts. **A save waits for a booting worker (0.31.0):** a
`warm_save` whose producer is still booting — queued or running its script — is answered once the worker is ready
and has saved, at most `BOOT_WAIT_S` (45 s) after it was asked; past that it is answered `{state: "starting"}` as
before. 0.22–0.30 answered `starting` at once, and a client then ran the script cold beside the booting worker: two
runs for one edit. A worker stopped while requests wait for it answers them as refusals at once.
**Memory (0.23.0)** is one budget for all of a server's workers together: `IDOFIG_WARM_MB`, else a quarter of
the machine's physical memory (8192 MB on a 32 GB machine; 2048 when it cannot be read). A worker's
resident memory (`ps`, once its script has drawn and after each save; its peak `ru_maxrss` when `ps`
cannot say) above the whole budget is not kept (`memory`); otherwise the least recently used workers are
stopped until all fit. What each producer cost — seconds to run, resident MB — is remembered in
`.idofig/warm.json` (`costs`, keyed like a divergence: fingerprint, idofig and matplotlib), so a later server
refuses one known to exceed the budget **without running it** (0.22 kept a fixed 1500 MB per worker and ran
a 35 s, 2 GB producer in full after every server start to learn it again). **Timeouts (0.23.0):** a
script that has not saved its panels within its producer's `timeout_s` (as a cold run), else
`BOOT_TIMEOUT_S` (300 s), and a warm save that takes longer than `SAVE_TIMEOUT_S` (120 s) end the worker
(`timeout`). **A script that fails at boot** (`failed` — the script's own error, not a worker that ended unsaid, which may have been killed — or `timeout`) is remembered with its cost, keyed the same
way (`costs.<fig>/<producer>.failed: {code, reason, at_s}`, 0.24.0), so a later server refuses it with that code without
running it, until its script, inputs, journal or versions change (0.23 ran it once more in every new server) — or
for `FAILURE_MEMORY_S` (one hour) after `at_s`, when it was recorded, in seconds since the epoch (0.24.1: 0.24.0
refused it for good, though a timeout under load or a data file the fingerprint does not list may have been the
cause; a record without `at_s` has expired). The server that saw it fail holds it as long. Its refusal says so,
in its reason and by `retryable: true`, and `warm_start` with `retry: true` tries those producers again at once;
`retry` overrides only these two codes — never `memory`, whose remembered cost still refuses without running
the script.
Resident memory is the worker process's own: a child process its script leaves running is not counted. A
starting worker counts against the budget what it held when last measured (0.24.0; 0.23 counted only ready
workers, so several large ones starting together overshot it). A stopped worker is sent SIGTERM at once and
reaped on a thread of its own — killed after 5 s — never waited for under the manager's lock (0.23 stalled every
save and status meanwhile). **Records that cannot be written** — a read-only `.idofig`, no file lock, a full disk
— are kept in memory for the server's life and said once, `warm.unpersisted {reason}` (0.24.0; 0.23 raised,
which stopped the path that wrote them). `.idofig/warm.json` (schema 2) is read and written under a file lock (`.idofig/warm.lock`) and
replaced atomically, so two servers keep each other's entries; each kind keeps its 256 newest, of figures
that exist, and a corrupt or older file reads as empty. One unused for `IDLE_S` (600 s) exits, and says so first
(`{"bye": "idle"}` on its pipe, 0.31.0): the next save of its producer reads that as a stop, not a failure — it starts
a new worker and waits for it like a first edit (0.22–0.30 read the closed pipe as `failed`, remembered it, and
refused the producer's previews for `FAILURE_MEMORY_S`, so every edit after a ten-minute pause waited for its
script); a request that met a stopped worker of a removed override is likewise moved to its successor; a
worker exits when its pipe closes or its parent changes (the engine ended, however), and the server stops
its workers on shutdown. A changed script, input or journal (the producer's shared fingerprint) stops the
worker: the next `warm_start` runs it again. A producer whose run is not an interpreter and a script is
not warm, nor one whose interpreter runs another idofig. Requests to a busy worker are batched: one save
of the union of their panels answers them all, from the files as they are then (latest wins).

**Measured** (0.23.0; scratch copies of five real figures, this machine — 32 GB, so an 8192 MB budget —
one panel per producer; *cold* is `idofig build` after the change, *warm* is `warm_save` to its answer,
*confirmed* is to the event that ends its `seq`):

| producer (panels) | worker start, kept | style: cold | style: warm | confirmed | resize: cold | resize: warm, verdict |
|---|---|---|---|---|---|---|
| a line-and-bar figure, one producer (3) | 0.78 s, 133 MB | 0.66 s | **0.21 s** | 2.46 s, equal | 0.62 s | 0.24 s, diverged |
| a time-series figure, one producer (4) | 1.78 s, 295 MB | 1.30 s | **0.12 s** | 3.14 s, equal | 1.25 s | 0.11 s, diverged |
| an 11-panel summary figure, one producer (11) | 2.75 s, 319 MB | 1.16 s | **0.30 s** | 3.08 s, equal | 1.20 s | 0.32 s, diverged |
| a topographic-map figure (1) | 3.01 s, 349 MB | 2.98 s | **1.51 s** | 5.83 s, equal | 2.99 s | 1.43 s, diverged |
| an 8-panel figure with cortical surfaces: its schematic producer (5) | 1.22 s, 190 MB | 1.01 s | **0.12 s** | 2.64 s, equal | 0.98 s | 0.12 s, diverged |
| the same figure's landscape producer (1) | 3.73 s, 1535 MB | 3.78 s | **0.37 s** | 5.85 s, equal | 3.33 s | 0.37 s, dropped (`failed`: its script refuses the narrower panel) |
| the same figure's cortex producer (2) | 32.2 s, 2697 MB | 22.9 s | **13.9 s** | 37.9 s, equal | 22.9 s | 14.6 s, diverged |

So: a style change is shown 2–11× sooner and every one was confirmed equal; the two producers 0.22 refused
under its 1500 MB-per-worker cap are now kept (together 4.2 GB) and previewed — landscape 10× sooner,
cortex 1.6× (most of its time is its save: measuring and writing meshes, which no warm path removes). With
`IDOFIG_WARM_MB=2000` a new server refuses cortex in 0.04 s from its remembered 2697 MB, without running it
(0.22: 35 s). A resize is not previewed usefully: all these scripts place their axes in millimetres from
their figure's width, so each diverged once and its resizes then wait for the script. Confirmed is later
than cold because it waits `CONFIRM_AFTER_S` for edits to pause, then builds.

**Rendering an edit before it is made** (0.31.0, `warm_render`). An editor that shows a drag or a hover as
it happens asks for the panel at a size or with a style it has not written. The engine merges `props` into
the panel's style.json as `update_styles` would and serializes it to the bytes that edit would write; the
worker draws those bytes at `size` with `_save_one`, the function a warm save runs, so a render's
`panel.svg` is byte-identical to the warm save, and the build, of the same edit once committed (tested,
style and size). It writes only under `.idofig/warm/<figure>/render/<panel>/`: no style.json, figure.json,
undo record or `seq`, and nothing is confirmed. Refused, named: `diverged` when the producer's script was
seen to draw otherwise at another size (for `size`) or under its state (for `props`) — a script that reads
its own size cannot be rendered at another; `not-reversible` when `props` sets a key a live figure cannot
put back (`styling.REVERSIBLE`), which would stay drawn in later saves; `removed-override` as a save. A
booting worker answers `starting` at once: a drag moves on. Renders and saves share the worker's pipe one
at a time; saves asked during a render are served after it.

## Checks

Most findings are advisory, reported and never blocking: they are warnings, so `check` still
passes.

| finding | reported by | text |
|---|---|---|
| a `{"mm": n}` width that is none of the journal's stated widths (within 0.5 mm) | `check`, the server's `rules` | `fig-1: width 170 mm matches none of Nature's widths (single 89 mm, double 183 mm)` |
| the fitted figure is wider than its column by more than 0.01 mm | `compose`, `status`, `check` | `the figure is 188 mm wide; its column allows 183 mm` |
| the fitted figure is taller than figure.json's `height` or the journal's `maxHeightMm` by more than 0.01 mm | `compose`, `status`, `check` | `the figure is 40 mm tall; its height allows 35 mm`, `the figure is 210 mm tall; Neuron allows 200 mm` |
| a named text, legend or axes part that is drawn leaves its panel's box by more than 0.2 mm | `check`, the server's `rules` | `fig-1/a: main.xlabel is 1.3 mm outside its panel's box` |
| panel letters smaller than the journal's `minFontPt` | `check`, the server's `rules` | `fig-1: panel letters are 4 pt; Nature requires at least 5 pt` |
| a drawn stroke — a line (not a markers-only one), spine, patch (not one whose edge has no line style), collection (its `thinnest_pt` when its marks differ in width) or an axis' major tick marks (its `tickwidth`) — thinner than the journal's `lineWeightPt.min` | `check`, the server's `rules` | `fig-1/a: main.series.links is 0.2 pt wide; Nature states at least 0.25 pt` |
| a drawn text larger than the journal's `maxFontPt` | `check`, the server's `rules` | `fig-1/a: main.title is 9 pt; Nature states at most 7 pt` |

Sizes and widths are the ones printed: a part with an `effective_scale` (drawn in a scaled axes,
see manifest.json) is checked at its `fontsize`, `linewidth`, `thinnest_pt` or `tickwidth`
times that scale, and reported at it (`main.xlabel is 5.6 pt` for a 7 pt label at `scale`
0.8); the ink check reads the transformed boxes.

One rule is not advisory: it is an error, and `check` fails on it.

| finding | reported by | text |
|---|---|---|
| a drawn text smaller than the journal's `minFontPt` | `check`, the server's `rules` | `fig-1/a: main.xlabel is 4 pt; Nature requires at least 5 pt` |

Each rule applies only where the journal states its number (D4). An edge drawn in no colour
(its manifest colour is `none`: pcolor's and a bar's default edge, a spine set to `none`) is
no stroke, whatever its width, and neither is one drawn in its own face colour (`face`: a
scatter's default edge), which merges into the fill, nor a patch's edge with no line style
(`linestyle: none`, which matplotlib draws 0 wide). A '+' or 'x' marker has no fill, so its
edge is a stroke and is checked (see manifest.json).

**One finding per group.** The members of a group that break the same rule — an axis' tick
labels (`main.xtick.*`), a series' bars, and, counted as its group, a legend's entries — are
one finding that names the group, with how many parts broke it and the range of their values:
`fig-1/a: main.xtick.* is 4–4.5 pt (3 parts); Nature requires at least 5 pt`. When one member
breaks it, the finding names that member. Every per-part finding has the form
`<figure>/<panel>: <part> is …`, and `<part>` is a part or group in that panel's manifest, so
an editor can select what a finding names.

A hidden panel's parts are read where its pieces print them (0.17.0): `<panel>` is then the first
piece that shows the part, `<part>` still a part of the hidden panel's manifest; a part no piece
shows is no finding, and the hidden panel's ink is not held to its box (see Pieces).

A part that is not drawn has no box (see manifest.json), so it is never a finding, and a
clipped text is checked for the part of it that is seen. An axis has no box, drawn or not: its
tick marks are checked while it is `visible`, drawn and its `ticklength` is above 0 — not in an
axes turned off with `axis("off")`, which draws none; minor tick marks are not (idofig's rc draws them at 0.75 × the
major width, so its own defaults would be findings). A manifest another render wrote
(0.2.x measured parts it never drew, and a `set_dpi(300)` panel at 300/72 its size) is not
checked for ink, and only its lines and spines for stroke width, as 0.2.x checked them (it
wrote `#000000` for an edge drawn in no colour): its panel is stale until it is rebuilt, or,
drawn by the producer's own idofig, carries a warning that says so.
Data marks (lines, patches, collections, images) are not checked for ink outside the panel:
they are clipped to their axes, and matplotlib reports their box unclipped (a collection box
idofig measures is clipped; one matplotlib gives is not). Letters are not
checked against `maxFontPt`: no preset states a panel-label size, and labels are set larger
than the text they label; a journal that states no floor is silent about letters (D4).

### The editability advisory (0.27.0)

What a canvas cannot refine by name, read from a panel's manifest alone (`advise.editability`, stdlib),
for a manifest drawn under the current render. Advisory: never an error, never a failed build. `status`
returns it per panel as `advisory: [{code, part, text}]` (so the server's `status` and `figure` answers
carry it; `idofig status` prints one summary line a panel); `check` reports each as a warning,
`<figure>/<panel>: editability: <text>`. `part` is a part (or, for `positional-marks`, the axes) an editor
selects; `text` ends with the fix in the producer (docs/producers.md, *Build for the canvas*).

| code | found when | text (example) |
|---|---|---|
| `positional-marks` | drawn line, patch, collection or image parts whose role is their kind and whose name is positional, one finding per axes (0.28.1; per axes and kind before, so an unlabelled errorbar was two findings of one part) | `5 patches in bars named by drawing order (bars.patch0 … bars.patch4): draw each series as one artist with label= (or gid=), never one mark at a time; a boxplot's or violinplot's artists: a gid on each …` |
| `per-mark-colours` | a drawn collection (not a mesh or a colorbar's) whose `facecolor` or `edgecolor` is null (one per mark) and that has no `cmap` | `dots.series.trials gives each mark its own colour, so no colour of it can be changed: …` |
| `colorbar-follows-nothing` | a colorbar whose `follows` is null | `cbar.trials is made from a ScalarMappable, so a colormap change to the data never reaches it: …` |
| `legend-proxies` | a legend with `script.entries` marked `proxy` | `bars.legend: keys made from a proxy or a handle tuple (stage) follow no series a restyle reaches: …` |
| `picture-with-colorbar` | a drawn image with no `cmap` (RGB(A) pixels) in a panel with a colorbar whose `follows` is null and no other part carrying a `cmap` — the bar can only have been meant for the picture (0.30.0; until then any colorbar, so a render beside a colorbar of a value-drawn key was flagged) | `render.series.brain is a picture (RGB pixels) and cbar.trials follows nothing drawn: no colormap change reaches either; …` |

Only what the manifest states exactly is found: a legend made from one of several series, or a key
drawn by hand on a data axes, looks like a good construction there and is left to the guide.

## The server (`idofig serve`)

`idofig serve` speaks JSON-RPC 2.0 over stdio, one JSON object per line (a line that is not
strict JSON, one holding `NaN`, `Infinity` or `1e999` included, is answered with error -32700,
one that is not an object, a batch say, with -32600, and the server goes on). An application
keeps one server per project, so composing takes milliseconds rather than a Python
start-up; SUNA embeds idofig this way. `idofig rpc METHOD '{"param": …}'` calls one method
once, through the same code, and prints `{result}` or `{error}`. Every method
(`src/idofig/serve.py`):

| method | params | what it does |
|---|---|---|
| `hello` | | version, root, figures dir, journal, python |
| `workspace` | | every figure: document, manifests, styles, status, journal findings |
| `figure` | `figure` | one figure, as in `workspace` |
| `status` | `figures?` | figure statuses; a panel with an unconfirmed warm result carries `warm: {state: "unconfirmed", svg, manifest, kind}` beside its state, which stays what the files say (0.22.0); a panel that is not fresh carries `causes: [{code, text}]` beside `reasons` (0.23.0; see figure.lock.json, *Why a panel is stale, as codes*) |
| `compose` | `figure` | writes figure.svg; the compose result |
| `build` | `figures?, only?, force?, include_expensive?, retry_failed?, timeout?` | queues a build; streams `event` notifications and answers with the build report |
| `cancel` | | stops the running build and drops the queued ones |
| `update_figure` | `figure, ops` | applies [edit operations](#edit-operations) and recomposes |
| `update_style` | `figure, panel, part, props` | merges `props` into a part's overrides (a `null` value removes one; `props: null` resets the part) |
| `update_styles` | `figure, edits: [{panel, part, props}], origin?` | 0.28.0: many `update_style` edits over a figure's panels as one: every edit validated (its part known to the panel's manifest, its props, the merged style.json) before any file is written, refused whole naming each problem (`panel/part: …`); each style.json changed is written once, atomically, after an undo record is issued (`undo_list` kind `styles`); answers `{panels, files: [{panel, path, after_sha}], undo}` — `undo` is what `restore {files}` takes; an edit that changes nothing writes nothing and issues no undo (`undo: []`). A piece's edit lands in its source's style.json. A GUI's multi-part write was one `update_style` per part: 182 parts over 8 panels took 2.3 s and as many undo steps |
| `update_panel_style` | `figure, panel, props` | sets style.json's panel-wide keys — `layout` {hspace_mm, wspace_mm, pad_mm, width_ratios, height_ratios} (merged key by key; `null` removes; a ratio list is replaced whole), `trim`, `trim_mm`; answers like `update_style` |
| `move_style` | `figure, panel, from, to` | re-attaches a detached override to a part's new name |
| `restore` | `path, text, expect_sha` | undo: puts a figure.json or style.json back, only if unchanged since; answers the text it replaced (for redo). A style.json's undo reads figure.json only to learn whether the panel exists, without validating it (0.22.0: an invalid figure.json blocked undoing a style edit; unreadable, the panel counts as unknown — its style.json is put back if there, never made or deleted). Only `figures/<id>/figure.json` of a figure that exists, or `figures/<id>/panels/<id>/style.json` of one, valid ids both (0.18.0: with figures at the project root, any such name in the project was in reach; 0.20.0: 0.19 made `figures/Zz/panels/!!/style.json`, directories and all). A style.json is written for a panel the figure has, or put back where a removed panel's kept one is; it is deleted (undoing a panel's first style edit) only for a panel the figure has — a removed panel's kept style is never deleted, and a piece or image panel has none. A figure.json is never made or deleted |
| `restore` | `files: [{path, text, expect_sha, step?}], overwrite?` | undo of a step that wrote several files (a transfer's `undo`, sent whole), all or nothing; only an undo the engine issued and has not used, refused whole — `data.changed` naming the files — if any changed since, unless `overwrite: true` (0.20.0; see Moving and copying panels); answers `{restored, overwritten, warnings, compose: {figure: …}}` (0.23.0: `warnings`, what failed after the files were restored; a figure that fails to compose is `{error}`) |
| `transfer_panel` | `figure, panel, mode: move\|copy, to?, id?, place?, origin?` | moves or copies a panel to another figure, or duplicates it (`to` omitted); a piece takes its source along, hidden; see Moving and copying panels. `origin` (0.23.0): who asked, free text (`"canvas"`, `"agent"`), kept in the undo record — made one line, at most 80 characters |
| `undo_list` | `figure?` | 0.23.0: the engine's still-usable undo records, newest first — `{undos: [{undo, kind: "transfer"\|"styles", mode?: "move"\|"copy"\|"duplicate", figures, files, at, origin?}]}` — `mode` for a transfer only: `undo` is what `restore {files}` takes, `files` its paths, `figures` the figures it writes (with `figure`, only those that touch it). A record is written **before** the first figure file changes (and taken back if the write fails), so a watcher that sees a figure file change finds its undo listed already. A GUI never reads `.idofig/undo/` itself. `interrupted: true` (0.24.0): a restore of it was killed half way — sending it again completes it (*An undo killed while it writes*) |
| `new_figure` | `figure, width?, extra?` | creates a figure (`extra`: application keys) |
| `add_panel` | `figure, panel, template?, script?, image?, place?, letter?, mesh?` | adds a drawn panel (and a producer), or an image panel; `mesh` (a project mesh file) writes the `mesh` template's producer with the file in its `inputs` |
| `check` | `figures?, run?` | CI's verdict: fresh, reproducible, within the journal's rules; builds any figure with unconfirmed warm results first (0.22.0) |
| `warm_start` | `figure, producers?, retry?, priority?` | 0.22.0 (Edits land warm): starts a warm worker per producer (queued, two booting at a time, higher `priority` — 0–100, default 0 — first: 0.29.0, *Bounds*) (default: every one; a worker that failed is not started again until its script or inputs change — a boot failure, `failed` or `timeout`, for an hour, or at once with `retry: true`, 0.24.1); answers `{figure, producers: {id: "starting" \| "ready" \| "not warm: …"}, refused: {id: {code, reason, retryable?}}}` (`refused`, 0.23.0; `retryable: true`, 0.24.1, on a refusal `retry` overrides); events `warm.ready {figure, producer, seconds, rss_mb}`, `warm.failed {figure, producer, reason, code, log}` or `warm.stopped {figure, producer, reason, code: "evicted"}` |
| `warm_save` | `figure, panels?` | re-saves the panels (default: the stale ones) from the live figures, starting workers as needed; answers once saved `{figure, panels: {id: {state: "warm", svg, manifest, seconds, kind, seq} \| {state: "starting" \| "fresh"} \| {state: "refused", code, reason}}, preview, confirm_after_s}` — `svg`, `manifest` and `preview` (the figure composed with them) are project-relative paths under `.idofig/warm/`, never a build's. Then each `seq` ends in exactly one of `warm.confirmed {figure, panels, seq}`, `warm.diverged {figure, producer, panels, seq, kind, reason}` or `warm.dropped {figure, panels, seq, code, reason}` (`seq`: `{panel: n}`; 0.23.0). A status panel's `warm` carries its `seq` |
| `warm_render` | `figure, panel, size?, props?` | 0.31.0, app-facing (*Rendering an edit before it is made*): the panel as it would be drawn at `size` (`{w, h}` mm, each 1–2000) and with `props` (`[{part, props}]`, merged and checked as `update_styles` does for one panel), by the code a warm save runs; answers `{figure, panel, state: "rendered", svg, manifest, seconds, size}` (paths under `.idofig/warm/<figure>/render/<panel>/`), `{state: "starting"}` while its worker boots (never waits), or `{state: "refused", code, reason}`. No file but its own output is written, no undo, no `seq`, nothing confirmed |
| `warm_flush` | `figures?` | builds every figure with unconfirmed warm results (answers the build report, or `{ok: true, figures: []}`) |
| `warm_stop` | `figure?` | `{stopped: [producer ids]}` |
| `parts` | `figure, panel` | the panel's manifest parts |
| `locate` | `figure, panel, part` | candidate code lines that make the part |
| `journal` | | the project's journal preset, resolved |
| `journals` | | the bundled journal presets |
| `props` | | the style property table, per part kind, the properties refused by part role, and (0.18.0) `panel`: style.json's panel-wide keys |
| `validate_style` | `kind, props, group?, role?` | problems with setting `props` on a part of `kind` (and the manifest's `role`; empty: valid) |
| `colormaps` | | 0.25.0: the colour palettes and colormaps the project's matplotlib has; see *Colormaps and palettes* below. Also `idofig colormaps` (prints the same answer) |
| `shutdown` | | stops the server |

**Pieces in the answers (0.17.0).** The compose result (from `compose`, `update_figure`, `restore`,
`transfer_panel`) and every figure status (`status`, and `figure`/`workspace`'s `status`) carry
`pieces`, one entry per piece in `panels` order, so a canvas can select and drag each:

```json
{"id": "grid.left", "of": "grid", "part": "left", "state": "placed", "box_mm": [10.558, 9.993, 72.365, 54.449], "cut": "parts"}
{"id": "grid.old", "of": "grid", "part": "first", "state": "detached", "reason": "part 'first' is not in panel 'grid' any more"}
{"id": "grid.cbar", "of": "grid", "part": "cbar.heat", "state": "missing", "reason": "panel 'grid' has not been built"}
```

`cut` (0.19.0) is `parts` for a piece drawn from its parts' groups, `box` for one that falls back to
a rectangle of its source's drawing (see Pieces). `state` may be `stale` (0.19.0): the source was
drawn under another render.

`box_mm` is `[x, y, w, h]` in figure.json's frame: the region drawn, margin included (its corner is
up to `pad_mm` up and left of `place`: that piece's place is `{x: 11.058, y: 10.493}`); dragging the piece by `(dx, dy)` is `place` by the same.
In a status's `panels`, a piece is `{"id", "state": "piece" | "detached" | "missing" | "stale", "piece":
{"of", "part"}, "reasons"?}` — stale only when its source's manifest is another render's (0.19.0) — and
a hidden panel is a panel like any other, with `"unused": true` when no piece shows it (0.19.0). `figure`/`workspace` give no manifest or style for a piece:
its parts are its source's (`manifests[<of>]`). `update_style`, `update_panel_style`, `move_style`, `parts` and `locate` given a
piece's id act on its source (the answer's `path` is the source's style.json): a style.json written
under a piece's id would never be read.

The server announces itself with a `ready` event. A build streams `build.start`,
`producer.start`, `producer.output`, `producer.skipped`, `producer.done`, `figure.composed`
and `build.done`; builds queue behind each other rather than refuse. Edits answer the text
they replaced (`before`) and the new file's sha256 (`after_sha`), which is what `restore`
takes; `update_figure` also answers `notes` (0.21.0), what the edit did beyond its operations —
what `implode` dropped, a kept reserved piece id renamed — one sentence each, empty when nothing.
A failed method answers an error with `data.type`, and `data.problems` when a file
would be invalid, and `data.changed` when an undo's files changed since (0.20.0), and `data.reason`
(`used` | `expired` | `unknown`) when an undo cannot be taken (0.22.0).

**Colormaps and palettes (0.25.0).** `colormaps` answers what the project's matplotlib registers, so an
editor draws swatches and gradient previews without its own copy of matplotlib's tables:

```json
{"matplotlib": "3.11.2", "stops": 16, "reversed_suffix": "_r",
 "palettes": [{"name": "default", "colors": ["#1f77b4", "#ff7f0e", "…"]}, {"name": "tab10", "colors": ["…"]}, "…"],
 "colormaps": [{"name": "viridis", "family": "uniform", "stops": ["#440154", "#481a6c", "…"]}, "…"]}
```

* `palettes`: discrete colour sets, colours in order. First `default`, the colour cycle a producer starts
  with (`axes.prop_cycle` after idofig's rc setup, which sets none of its own); then every entry of
  matplotlib's `color_sequences` registry, in its order (tab10 … tab20c, Pastel1, …, Set3, and what else
  the installed version has, e.g. okabe_ito, petroff10).
* `colormaps`: every registered colormap but the `_r` ones, each sampled at `stops` (16) evenly spaced
  positions, `colormap(i / 15)` for i = 0 … 15, as `#rrggbb` (alpha dropped). `family` is `uniform`,
  `sequential`, `diverging`, `cyclic`, `qualitative` or `other`, from matplotlib's documented categories
  (`colormaps.FAMILIES`, the one table; its "Miscellaneous" and anything registered but not listed is
  `other` — never guessed from a name). Order: that family order, matplotlib's documented order within a
  family, `other` alphabetically. Qualitative maps appear here too, sampled like the rest, since a `cmap`
  may name one.
* `reversed_suffix`: `"_r"` when every listed name also exists reversed as `<name>_r` (true of every
  matplotlib idofig supports), else `null`.

Every colour is `#rrggbb` in lower case. The same matplotlib gives the same bytes. The answer is computed
by running `python -m idofig.colormaps` under the server's own Python (the one a `python` producer runs
under) — the server never imports matplotlib — and kept for the server's life: the first call takes
the child's start (about 0.4 s; over 20 s observed on a machine busy booting producers), later ones are
instant. From 0.30.0 it is also kept on disk, `.idofig/colormaps.json` `{idofig, matplotlib, answer}`, and a
server whose idofig and installed matplotlib (read from the package's metadata, never by importing it) match
the file answers from it without a child; any other file is computed afresh and replaced. When that Python cannot import matplotlib the
call is refused with `data.reason` `no-matplotlib` (any other failure: `error` — a child that hangs
past its 120 s, exits non-zero, or prints no answer), and nothing is kept, so a later call tries again.
The answer is the child's last line of output: a line a site hook prints before it is not the answer.
The first call is answered from its own thread, so a slow or hung child never holds another request,
a cancel or `shutdown`; a second call made meanwhile waits for the first's answer.

**Why `restore` refuses, as codes (0.23.0).** Every refusal of `restore` — one file or `files` — carries
`data.reason`, one of these (`transfer.RESTORE_REASONS`); **the code is the contract**, the message may be
reworded. Nothing is restored on any of them.

| `data.reason` | when |
|---|---|
| `invalid` | the request is malformed: an unknown parameter, `path` and `files` both, neither, `files` not a non-empty list of `{path, text, expect_sha}`, `overwrite` not a boolean or given for one file |
| `outside` | a path that is not a `figure.json` or `style.json` of this project's figures (or an invalid figure/panel id) |
| `no-figure` | the figure does not exist (restore never creates one) |
| `no-panel` | a style.json of a panel the figure has not got, to be made or deleted |
| `no-style` | a style.json of a piece or an image panel, which has none |
| `never-deletes` | the undo would delete a figure.json |
| `invalid-content` | the text is not valid JSON, not a valid figure.json/style.json (`data.problems`), or text for a file only a deletion may touch |
| `changed` | a file changed since the step it undoes; `data.changed` lists them (`overwrite: true` takes a transfer's undo anyway) |
| `used` | taken already (or being taken by another server) |
| `expired` | past the 256 newest or a week old |
| `unknown` | never issued here, altered, or forgotten |
| `error` | anything else (a disk error): the write is all or nothing, so nothing was restored |

**An undo killed while it writes (0.24.0).** A restore claims its record before a byte is written (renamed
`<key>.claim`) and holds a lock on it until it is settled. A `.claim` nobody locks was left by a restore killed
mid-commit (SIGKILL, a power loss); the next `restore` or `undo_list` settles it from the files themselves,
comparing each file's sha256 with the record: every file at its target content — it was used (`<key>.used`);
every file as the record expects — put back as it was; anything else — put back marked `interrupted`, listed by
`undo_list` with `interrupted: true`. `restore` is idempotent over a file already at its target content (it is
not "changed"), so sending the undo again completes it. 0.23 left only the `.claim`: the step vanished from
`undo_list`, and `restore` answered `used` over half-restored files. A restore whose write fails puts its claim
back; if the step was issued again meanwhile (its claim gone), the write's own error is the one raised. **A
step killed between its files** (an `update_styles` or a transfer, some files written and some not) is undone
the same way: an unwritten file still holds what the undo puts back, which is no change, so its undo restores
the written ones (`test_a_batch_killed_between_its_files_can_still_be_undone`).

