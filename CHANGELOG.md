# Changelog

What changed for people who make figures with idofig, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow `src/idofig/_version.py`.
Releases before 0.7.0 are described in their commit messages (`git log`) and in SPEC.md.

## [0.31.0] — unreleased

### Fixed

- **An editor's live preview no longer stops for an hour after a pause.** A warm worker left unused for ten minutes
  exits; the next edit read that as a crash and refused the producer's live previews for an hour, so every edit
  waited for its script. The next edit now starts a new worker and is previewed once it has run the script.
- **The first edit of a figure runs its script once.** An edit made while a producer's worker was still starting
  answered `starting`, and an editor then ran the script a second time beside it. A `warm_save` now waits for the
  booting worker (at most 45 s, then answers `starting` as before).
- **A colormap or range change keeps a colorbar's tick labels.** Recolouring an image or a scatter that a colorbar
  follows (`cmap`, `vmin`, `vmax`) redrew the colorbar's ticks with matplotlib's default labels — `0.1` became
  `0.10` — and renamed its tick parts (`cbar.level.ytick2.0-1` became `…0-10`), detaching any override on them.
  The script's ticks and labels now stay, in a build and in a live preview. A change of the norm's scale (linear to
  log) still gets matplotlib's new ticks.

### Added

- **`warm_render {figure, panel, size?, props?}`**: an editor can show a panel at a size or with a style it has not
  written yet — a drag, a hover over a swatch — drawn by the same code as the warm save of that edit, so the bytes
  are the committed edit's. Nothing is written but the preview; no undo; refused by name for a script that reads
  its own size, or a property a live figure cannot put back.

- **Neuro panels recolour as they look.** A line contour's `color` recolours its lines (it filled the regions
  between them); a topomap's significance dots follow `color`; an electrode is one part, `<axes>.electrode.<n>`,
  whose `color` sets its disc, label and leader but not its ± sign (the disc is now `….disc`; an override written
  on the old name reaches the whole electrode, and a key it cannot take is reported); a colorbar without edges no
  longer lists an undrawn `cbar.<n>.coll0`.
- **Settings that did nothing are refused, and said.** `linewidth`, `edgecolor` and `size` on a mesh, `color` on a
  mesh coloured by values (set `cmap`), and `xmin`…`ymax` on a 3D axes are reported invalid and kept.
- **An unknown SUNA journal profile is reported.** A project whose `suna.json` names a profile idofig has no preset
  for was checked against the `suna` preset without a word; `status` and `check` now name the profile and the
  preset used.
- **`add-panel --template mesh` takes FreeSurfer and GIFTI surfaces** (`lh.inflated`, `*.surf.gii`), refused before,
  and colours the mesh by example values with a colorbar that follows it.

### Changed

- **New templates `surface` and `slice`**: a cortical surface and an MRI slice from `idofig.neuro`, each with a
  colorbar that follows its colours. `neuro.read_surface(path)` gives a surface's vertices for per-vertex values.
- **More undos are previewed live.** Removing a legend's `visible`, an image's or a collection's `vmin`/`vmax`, the
  colormap of a mapped part a colorbar follows, or a 3D view (`elev`, `azim`, `roll`, `zoom`, `proj`) is now shown
  at once from the live figure, as a build draws it, instead of waiting for the script. A colorbar's own solids
  still wait for the script when their range override is removed.
- **Saves are faster.** The draw that lays a panel out no longer paints pixels nobody reads; a rasterized mesh that
  did not change is not drawn again (a six-mesh panel's live save 1.7 → 0.5 s); a simplified surface is kept under
  `.idofig/cache/simplify/` and read back (0.9 s → 15 ms for a 330k-face surface); a live save is answered before
  its worker's memory is measured. Every saved byte is the same.
- **A legend's keys are parts** (`main.legend.<entry>.key`, role `legend-key`, with the entry's `series`): a canvas
  selects and recolours a key on its own. The SVG id of a key changes from matplotlib's (`line2d_13`) to its name.
- **Panels built by 0.30.0 read stale** (render 19): a rebuild keeps a colorbar's script ticks under a colormap
  override. A panel without one draws the same bytes.

## [0.30.0] — unreleased

### Fixed

- **An errorbar series is recoloured as one.** A colour, alpha, visibility or line width on an errorbar
  series (`ax.errorbar(…, label="m")`, the part `main.series.m`) was refused by an editor and by
  `idofig style` ("parts of kind 'mixed' cannot be styled"), though a build applied it; it is now taken, set
  on the line, the caps and the bars, and its legend key follows. A line's colour now also moves the markers
  drawn in that colour, and always an errorbar cap's, so a recoloured series no longer keeps its caps in the
  old colour. A marker given a colour of its own (a white face) keeps it. A stem series takes them too, its
  baseline included.
- **The error bars of a bar series have a name.** `ax.bar(…, yerr=…, label="dose")` drew error bars named by
  drawing order (`main.line0`, `main.coll0`); they are now `main.series.dose.errorbar`, one part to recolour
  (`main.bars0.errorbar` for an unlabelled one). A bar's colour still does not reach them, as in matplotlib.
  **A style.json entry on the old name is reported as detached and names the new part; nothing is deleted.**
  Every other part keeps its name.
- **An editor no longer lists colours nothing draws.** A line drawn as markers only, an empty topomap mask,
  caps a script coloured by their marker alone kept matplotlib's default blue as a colour of theirs, and an
  editor offered it as a data colour. The manifest now lists such colours under `undrawn`.
- **A render beside a colorbar of real data is not flagged.** The editability advisory flagged any picture
  (RGB pixels) in a panel with a colorbar, even one following a value-drawn image. It now flags a picture only
  when the panel's colorbar follows nothing drawn and no other part carries a colormap.
- **An editor's palette list opens at once after a restart.** The palettes and colormaps answer is kept in
  `.idofig/colormaps.json` for this idofig and matplotlib, so a new session no longer waits for a Python to
  import matplotlib (over 20 s once, while producers were booting).
- **`idofig mesh-simplify` reads FreeSurfer and GIFTI surfaces** (`lh.inflated`, `.surf.gii`), as
  `idofig.neuro.surface` does. Before, it refused them ("file_type 'inflated' not supported").

### Added

- **`idofig add-panel … --producer NAME`** names the producer a template or a script makes (a template's
  script is then `NAME.py`); naming a producer the figure has, the panel joins it. Servers take `producer`
  on `add_panel`.

### Changed

- **Panels built by 0.29.0 read stale** (render 18): a rebuild gives the names and colours above. A panel
  with none of them draws the same bytes.

## [0.29.0] — unreleased

### Fixed

- **Undoing back and forth works.** A size going 9, 10, 9, 10 made two undo steps the engine could not tell
  apart; undoing the last one used up the first, which an editor then refused as "used" and dropped while
  the file still held it. Every undo is now its own: each file of an issued undo carries `step`. Undos
  issued by an older idofig are taken as before.
- **Removing a colour from a hatched bar previews as the script draws it.** An editor's live preview of a
  removed `color` kept the override's hatch colour; a build drew the script's. Every property an editor
  previews the removal of now puts back everything its setter changed, checked for every kind of part a
  script commonly draws.
- **An alpha override on a scatter whose script gave an alpha per point draws.** Before, it failed the
  build.

### Changed

- **Opening a figure's style popup no longer boots all its producers at once.** At most two scripts boot
  at a time, and one whose memory has never been measured boots alone. The producer of the selected panel
  boots first, a panel being edited jumps the queue, and its worker is never stopped to make room for
  another. **`warm_start`** takes `priority` (0–100, higher first); without it the order is the order asked.

## [0.28.1] — unreleased

### Fixed

- **A colour set on a colorbar's extend triangle now stays when the image's colormap changes.**
  Before, the triangle took the new colormap's end colour, while `idofig status` still listed the
  override as applied. This is fixed in a build and in an editor's live preview alike.
- **A histogram drawn with `label=` is one series.** `ax.hist(x, label="control")` is now the part
  `main.series.control` and holds all its bars. Before, that name held only the first bar, the other
  bars were named by drawing order, and the editability advisory asked for a `label=` the script
  already had. **A style.json entry on the old `main.bars0` of a labelled histogram is now reported as
  detached and names the new part; nothing is deleted.** An entry on `main.series.control` now restyles
  every bar, where it restyled only the first. Unlabelled bar containers keep their names.
- **An editor draws a script's colormap as the script drew it.** A colormap the script registered,
  or one it named like a matplotlib colormap (`from_list("viridis", …)`), now carries its colours in the
  manifest too. Before, an editor showed nothing for the first and matplotlib's colours for the second.
  A translucent colormap's colours keep their alpha.
- **The editability advisory gives advice that can be followed.** A boxplot or violinplot is one
  finding per axes, and the fix it names (a gid on each artist, restyled together by a pattern) clears
  it. An unlabelled errorbar is one finding, not two. A violinplot's lines, all drawn in one colour,
  are no longer reported as one colour per mark. docs/producers.md, *Build for the canvas*, shows the
  hist, boxplot and violinplot ways, and says that `legend(handles=[a, b])` with drawn series (from twin
  axes, say) is fine.
- **An override that cannot apply says why.** An entry on a tick label of an axes drawn with
  `axis("off")`, or on the dividers of a colorbar drawn without edges, is detached with a warning
  saying it is not drawn. A colorbar without edges no longer lists a `.dividers` part.

### Changed

- **Panels built by 0.28.0 read stale** (render 17): a rebuild gives the names and colours above.
  A panel with none of them draws the same bytes.

## [0.28.0] — unreleased

### Added

- **Many style edits at once, as one edit: `update_styles`.** An editor that recolours a whole figure
  sends every part's change in one request. Every edit is checked before any file is written, and one
  bad edit refuses them all, naming each problem; each panel's style.json is written once, and the
  whole change is one undo (`undo_list` lists it as kind `styles`). Where an editor sent one request per
  part, 182 parts over 8 panels took 2.3 s and as many undo steps.

### Changed

- **Undoing a colour, a size or a hidden part is previewed at once.** A warm preview used to refuse
  any removed override, and then ran the panel's script again, which took 33 s for a large surface
  figure. The worker now puts back what the script drew for the common properties before every save:
  visibility, alpha, colours, line widths, marker sizes, fonts, text, hatches and colormaps. Each
  preview is still checked against a cold build. Removing any other override (a rotation, say), or
  the colormap of a plot a colorbar follows, works as before.
- **Up to 8 producers stay warm** (was 3), within the same memory budget: a figure with three
  producers no longer stopped every other figure's.
- **An undo lasts for 256 later steps** (was 64), because each style edit is now one.

### Fixed

- **Surface panels build about a fifth faster.** A cortex producer of 82k faces took 33 s and now
  takes 27 s, with the same bytes drawn. A save projects each mesh once per view, and measures each
  collection once per position, where it did both again for every draw of the same figure.

## [0.27.0] — unreleased

### Added

- **`idofig check` and `idofig status` now say what in a panel an editor cannot refine, and how to fix
  it in the script.** The editability advisory reads each panel's manifest and reports data drawn one
  mark at a time (named by drawing order), a collection that carries one colour per mark, a colorbar made
  from a `ScalarMappable` that no colormap change reaches, legend keys made from proxies or handle
  tuples, and an RGB picture beside a colorbar. Each finding names the part and gives a one-line fix.
  It is advisory: builds and `check` still pass. `idofig status` prints one summary line per panel,
  `idofig check` one warning per finding, and the server's `status` and `figure` answers carry each
  panel's `advisory`. See docs/producers.md, *Build for the canvas*, the new guide to drawing a figure
  so every series, colormap and key is one part an editor can refine; the bundled templates follow it.
- **A colormap your script defines is drawn by an editor.** A part drawn in a colormap matplotlib's
  registry does not have (one made with `LinearSegmentedColormap.from_list`, say) now carries its 16
  colours in the manifest (`cmap_stops`), so SUNA's style popup shows its gradient instead of a name.
- **The manifest says which part a colorbar follows** (`follows`, `null` for a `ScalarMappable`) and
  which legend keys were made from proxies (`proxy`).

### Changed

- **A colorbar's dividers and extend triangles have names:** `<cbar>.dividers`, `<cbar>.extend.lower`
  and `<cbar>.extend.upper`, where they were `<cbar>.coll0`, `<cbar>.patch0` and `<cbar>.patch1`.
  **If a figure's style.json restyles one of those by its old name, that entry is now reported as
  detached** (in `idofig status`, `check` and the editor) **and is no longer applied; nothing is deleted**,
  and the panel's warnings name the new part: rename the entry to apply it again.
- **Every panel is redrawn once.** The render number is 16: panels built by an older idofig read stale
  (`drawn by idofig 0.26.x; idofig 0.27.0 may draw it differently`) until rebuilt. A drawing changes
  only where a colorbar has dividers or extends (their ids in panel.svg); every manifest changes.
- **The heatmap template labels its image** (`main.series.value`, was the positional `main.image0`).

### Fixed

- **A brain render or any RGB picture is no longer listed as colour-mapped.** Every image recorded
  matplotlib's default colormap, so an editor offered a colormap for a picture and a pick changed
  nothing. Only an image drawn from values records `cmap`, `vmin` and `vmax` now.
- **An axes turned off with `axis("off")` no longer lists tick labels and gridlines** that are never
  drawn, so an editor no longer offers parts nothing can make visible. A style.json entry on one of
  them is reported detached.

## [0.26.3] — unreleased

### Fixed

- **Undoing a style edit while its preview was being confirmed no longer switches that panel's live previews
  off.** If the undo (or another edit of the panel) landed while the build that confirms a preview was
  running its script, the build drew the new file but recorded the old one, compared that drawing with the
  preview, and declared that the preview "differed from the script's own run"; from then on the panel's
  style edits waited for the script. The build now records the style and size each panel was actually drawn
  from, so the preview is simply superseded and the next edit is previewed as before. A panel whose edit
  the run drew is now fresh after that build, where it used to be rebuilt once more. Drawings are unchanged:
  no panel goes stale. A divergence remembered before this release is forgotten once the figure is built
  with 0.26.3, as every remembered divergence is when the idofig or matplotlib that builds it changes.

## [0.26.2] — unreleased

### Fixed

- **Emptying a title or an axis label in the editor no longer loses it from the live preview's part list.**
  Setting the text of a title, an axis label, a legend title or a figure title to nothing in style.json
  drew correctly, but the next live preview reported that override as detached and dropped the part from
  its manifest, where a full build keeps it. The drawing is unchanged.

## [0.26.1] — unreleased

### Fixed

- **A legend key follows the series it was drawn from, and only that one.** Recolouring a series in
  style.json now recolours exactly the legend key made from it. Until now the key was found by its label:
  a twin axes' series or a hand-made legend patch that happened to share the label was recoloured too, a
  key whose entry the script renamed (`ax.legend([bars], ["Renamed"])`) never followed, and after renaming
  an entry in style.json the editor's live preview stopped recolouring its key while a full build did.
  Lines, scatters, fills, bars, hist, errorbar and stem keys follow as before. Where idofig cannot tell
  which series a legend's keys were made from, it leaves them as the script drew them and says so in the
  panel's warnings, rather than guess.

Panels with a whole-series override are drawn under a new render number, so they show as stale and rebuild
once; panels without one draw the same bytes.

## [0.26.0] — unreleased

### Fixed

- **A legend now shows the colours of a recoloured bar series.** Recolouring a bar, hist, errorbar or stem
  series in style.json (its group, or a `*` pattern over all of it) now recolours its legend key too; until
  now the bars changed and the key kept the old colour. Recolouring one bar leaves the key alone, as
  restyling one member always should. Lines, scatters, fills and stacks already followed and still do,
  in an axes' legend and a figure's.
- **A colorbar keeps its name and its own colormap when its image is recoloured.** Changing an image's or a
  collection's `cmap`, `vmin` or `vmax` redraws its colorbar (so any of the three changes the colorbar in panel.svg); the colorbar's solids now keep their name
  (`cbar.<name>.solids`) in panel.svg and in the manifest, which reports the colormap drawn, and a `cmap`
  set on the colorbar itself now wins on it instead of being dropped. A colorbar drawn from a separate
  `ScalarMappable` still follows nothing; restyle it on its own.

Panels with either kind of override are drawn differently, so they show as stale and rebuild once; panels
without one draw the same bytes.

## [0.25.0] — unreleased

### Added

- **An editor can show colour swatches and colormap gradients without its own copy of matplotlib's
  tables.** `idofig colormaps` (and the server's `colormaps` call) lists every palette and colormap the
  project's matplotlib has: each palette's colours in order, starting with the default colour cycle, and
  each colormap as 16 colours with its family (uniform, sequential, diverging, cyclic, qualitative,
  other). The server works it out once, in about half a second, and answers instantly after that. Nothing
  about drawing changed: built panels stay fresh.

### Fixed

- **A misspelt colormap no longer fails the whole panel.** A `cmap` in style.json that matplotlib does not
  have is now reported as an invalid override, kept in the file and not applied, like any other invalid
  value; until now the panel's build failed with matplotlib's traceback.

## [0.24.1] — unreleased

### Fixed

- **A producer whose script failed or timed out once gets instant previews back.** 0.24.0 remembered such a
  failure until the script, its inputs or idofig changed, so a timeout under machine load, or a data file since
  fixed, disabled warm previews for that producer for good. The failure is now remembered for an hour, then
  tried again; an app can offer **Try again** at once — the refusal is marked `retryable`, and `warm_start` with
  `retry: true` runs the script again. A producer refused for its memory is still refused: retrying never
  overrides the memory budget.
- **Restarting a warm worker no longer makes its first check skip panels.** A restart landing while the previous
  worker was finishing could delete the new worker's first output, so the check that its drawing equals the
  build's was skipped for those panels. Each worker now keeps its own. Built files are byte for byte unchanged.

## [0.24.0] — unreleased

### Added

- **An editor can offer grid dividers only where they work, and write the right number of ratios.** Each
  panel's manifest now says whether `layout.width_ratios`/`height_ratios` apply, and if not why (a code such as
  `no-layout-engine` or `nested`); when they do, the grid's rows, columns, ratios and each subplot's cell, with
  colorbars, insets and twins marked as not being cells. A ratio written where it does not apply is still
  warned of, as before.
- **An inspector can show the script's own value behind every override.** Each subplot's manifest entry carries
  the limits the script set (an inverted axis reads inverted) and its frame size before any `w_mm`/`h_mm`; each
  legend lists its entries in the script's order with their labels. Nothing about drawing changed: panel.svg is
  byte for byte the same. Panels built by 0.23 read stale once (their manifest gained these fields).

### Fixed

- **A warm preview ends in exactly one verdict, whatever the timing.** An edit landing while a build was
  deciding could give one preview both "dropped" and "confirmed"; a build whose warm bookkeeping failed was
  reported as a failed build. Preview numbers now keep increasing across server restarts.
- **The server starts even when warm previews cannot** (a read-only `.idofig`): warm requests are refused with
  the code `unavailable` instead of the server failing. A producer that cannot start warm always ends in
  `warm.failed`, never stuck "starting"; a script that failed is not re-run by every new server; what cannot be
  written to `.idofig/warm.json` is kept in memory and said once.
- **An undo interrupted by a crash is recovered.** Its step reappears in `undo_list` (marked `interrupted` when
  it was half applied) and sending it again completes it; one fully applied is marked used.
- **A script building a figure path with `"…/{fid}/…".format(fid=…)` is refused for copying**, like the other
  spellings — it would have read the old figure's files.

## [0.23.0] — unreleased

### Added

- **An app can tell why an undo was refused, why a panel is stale, and which undo steps exist without
  reading idofig's wording.** Every refusal of `restore` carries a code (`changed`, `used`, `expired`,
  `unknown`, `outside`, … — all listed in SPEC); every reason a panel is stale is listed, each with a code
  (`script-changed`, `style-changed`, `resized`, …) beside the familiar words; and `undo_list` answers the undo
  steps still available, with who asked for each (`origin`, e.g. "canvas" or "agent"). An undo step is recorded
  before its first file changes. Older readers of `reasons` see the same words.
- **Large figures can be previewed warm when the machine has the memory.** Warm workers share one memory
  budget — a quarter of physical memory, or `IDOFIG_WARM_MB` — instead of a fixed 1.5 GB each, and a producer
  known to be too large is refused at once instead of being run again after every start.

### Fixed

- **A warm preview always gets its answer and its verdict.** A save to a worker that hangs, dies or is stopped
  is answered as refused within two minutes; a script that never finishes is given up after its `timeout_s`
  (or five minutes). Each preview carries a number and ends in exactly one event — confirmed, diverged, or
  dropped with a reason — and a build of another panel no longer throws previews away unsaid.
- **Stopping a warm producer while it starts, or mid-save, stops it** — it was set ready again, or counted as
  failed and never offered again.
- **Removing a style override no longer turns warm previews off for that panel.** The worker runs the script
  again and the next edit is warm.
- **What warm previews remember is safe with two apps open and survives an upgrade.** A divergence is kept per
  panel and forgotten when idofig or matplotlib changes; the file is locked, bounded, and a corrupt one is
  ignored.

- **A legend or other part drawn inside its axes is no longer lost when its piece is cut as a rectangle.**
  The piece printed nothing; it now prints its part, without the axes' own ink.
- **Exploding a panel drawn by an idofig no piece can be cut from is refused**, naming the rebuild that fixes
  it, instead of hiding the panel behind pieces that are never drawn.
- **Imploding a panel that is not built never drops a piece unasked.** Whether its pieces still show their
  parts cannot be told, so implode asks for `discard: true`, as for a detached piece.
- **More scripts can be moved or copied to another figure.** `HERE = Path(__file__).resolve()` then
  `HERE.parents[2]`, `Path(__file__).stem`, `os.path.dirname(os.path.abspath(__file__))` with `os.path.join`,
  a 1000-term sum, and `**kwargs` passed to calls that cannot be idofig's (an image's `save`, a callback, a
  star import) no longer refuse a copy. A path beside the script is still refused however it is spelled, and
  `"figures/%s/x.csv" % fid`, `.format(fid)` and `functools.partial(idf.panels, figure=…)` are now caught.
- **A refused move or copy says why on one line**, whatever the script or its `run` holds.
- **An undo cannot be applied twice.** It is claimed before any file is written, so two editors pressing
  Undo at once restore once, and a crash mid-undo leaves it usable. Once files are restored, a later hiccup
  (the journal, a figure that fails to compose) is reported as a warning, never as "nothing restored". An
  undo that overwrote later work records what it replaced.
- **`dx_mm: 0` on one of two twin axes is honoured.** It disagreed silently with a move on the other twin;
  the first twin's value now applies and the panel's warnings say so. Every panel is rebuilt once after
  updating.

## [0.22.0] — unreleased

### Added

- **Edits land warm.** An app can show a style or size change in about the time one panel takes to save,
  instead of waiting for the whole script: `warm_start` keeps a producer's live figures in a worker process,
  `warm_save` re-saves panels from them, and a build of the figure, run once edits pause, confirms each
  preview byte for byte — or replaces it, says so (`warm.diverged`) and stops previewing that kind of change
  for that script until it or its inputs change. A preview is never written where a build's panels are, so a
  crash leaves the panel stale, never wrong. A script that is slow to save (meshes) gains little.

### Fixed

- **A script that adds the project's code folder through a name can be moved or copied to another
  figure.** `CODE = ROOT / "code"; sys.path.insert(0, str(CODE))`, an annotated or tuple assignment, and
  the `Path(__file__)…/"code"` chain written inline are followed; what idofig cannot follow is still
  refused, naming the line.
- **A script that names its figure through an alias is refused before it is copied.** `fn = idf.panels;
  fn(figure=…)`, `getattr(idf, "panels")(**kw)` and `figure=`/`**kwargs` passed to a call idofig cannot
  follow no longer slip through and draw the copy into the old figure. The check is described as what it
  is: a guard against honest mistakes, not a sandbox.
- **A script idofig cannot analyse is refused in words**, not answered with a traceback; a script saved
  with a byte-order mark is read as Python reads it.
- **An undo that cannot be taken says why** — `used`, `expired` or `unknown` in the error's `reason` —
  and an undo that overwrote later work is recorded in `.idofig/journal.jsonl`. Pruning undo records no
  longer fails when a second server removes one at the same moment.
- **A style edit can be undone while figure.json is invalid.**
- **Resizing either of two twin axes resizes their shared frame**, and two twins sized differently are
  reported; a colorbar shared by several axes, and an inset placed in an inset of fixed size, are reported
  when a resize leaves them behind. Every panel is rebuilt once after updating.

## [0.21.0] — unreleased

### Changed

- **Imploding a panel puts it back together and says what it dropped.** A moved piece is put back,
  and the answer's `notes` list every move, piece letter, `pad_mm`, hand-added piece and annotation
  that implode dropped or detached. Only a detached piece (its part no longer drawn) still needs
  `discard: true`. Before, implode refused after any ordinary rebuild — new data or wider tick labels
  made every untouched piece look moved — and `discard` then dropped real work without a word.
- **Pieces of a panel drawn by another idofig are drawn.** A panel whose producer runs under its own
  interpreter stays fresh with a warning; its pieces are now cut from that drawing when it names
  every artist (idofig 0.14 or later), with one warning. A drawing from before 0.14 leaves its
  pieces stale, says in words what to do, and keeps them in the figure's size.
- **Resizing a picture placed with `idofig.image` keeps its shape.** `w_mm`/`h_mm` fit it inside the
  size asked from its top-left corner, as for an image axes, and the panel's warnings say the size
  drawn. Before, the picture was stretched to the box. Every panel is rebuilt once after updating.
- **A figure exploded by idofig 0.17 or 0.18 with a part named `letter`, `clip`, `trim` or `drawing`
  opens again.** It composes with a warning, and its next edit renames the piece (`grid.letter` →
  `grid.letter-2`, anchors following), saying so in the answer. A new id of that kind is still refused.

### Fixed

- **A piece prints what the whole panel printed.** A fill, stroke or font set on an enclosing group
  is kept, and a translucent group over several of a piece's parts blends them once, as before the
  explode.
- **Every drawn part is in exactly one piece, stacked where it was drawn.** A part drawn inside
  another subplot's group goes with that subplot (it printed twice), a legend drawn last stays on top,
  and explode refuses, naming the parts, rather than leave any out.
- **A piece that can only be cut as a rectangle says so**, with a warning naming the part, and no
  longer prints a neighbouring piece's ink a second time. A part whose name holds `#`, `%` or a space
  is one of these (no renderer references such an id reliably); `(`, `)` and `/` work.

## [0.20.0] — unreleased

### Changed

- **Undoing a move or copy never silently throws away later work.** If a file the move or copy wrote
  has been edited since, the undo now refuses and names each changed file; an editor sends
  `restore {files, overwrite: true}` to put the files back anyway, and the answer lists what it
  replaced (`overwritten`). An undo is offered for a week, or until 64 newer moves and copies.
  Before, an old undo could roll a figure back past later edits without a word.
- **Resizing an image or other fixed-aspect subplot keeps its top-left corner.** It now grows to the
  largest box of its aspect inside the size asked (or, given one side, to that side), and the panel's
  warnings say the size actually drawn so an editor can show the real box. Before, it was shrunk and
  shifted to the centre of the box asked.
- **An inset and a subplot's own colorbar follow it when it is resized.** A moved inset keeps its
  place and proportion inside the resized subplot, and a colorbar keeps its gap beside it and matches
  its side; before, the inset was left behind and a grown subplot ran under its colorbar. A colorbar
  shared by several subplots, and a colorbar of a subplot that is only moved, stay where they were.
- **Axis limits show the range asked, never a reversed one.** `xmin`/`ymin` is the lowest value shown
  and `xmax`/`ymax` the highest, on the side the script's axis puts them, so an inverted axis stays
  inverted. A low limit at or above the high one is refused when written, and one that crosses the
  script's own other limit is reported and not applied. Before, either flipped the axis silently.
- **Moving or copying a panel reads the script, not its text.** A comment, a docstring, a variable
  called `figure` or a category label equal to the figure's id no longer blocks a copy; a path into
  the old figure's folder built with an f-string, `+` or `/`, a dynamic import, a `sys.path` change
  and `**kwargs` passed to idofig now do, and every refusal names its line and what to change.
- **Joining a copy already in the figure says what size it replaced** (`joined` in the answer), and a
  copy whose other panels are drawn at other sizes is no longer joined: the panel brings its own.
- Every panel is rebuilt once after updating (its drawing may change for the reasons above).

### Fixed

- **A panel re-added beside a producer whose panels were all removed runs directly again.**
  `python make.py` no longer stops on two producers of one script when one places nothing, and
  `idofig add-panel --script` reuses the kept producer, so the panel is drawn instead of discarded.
- **Restoring a single file reaches only real figures and panels.** It no longer creates folders and
  a style.json for a figure or panel that does not exist, and never deletes a removed panel's kept style.
- **A legend's columns and order last one save,** so a notebook that removes `order` and saves the
  same figure again draws the script's order.
- **A style.json that uses a newer key under an older schema number is refused, naming the fix**
  (`set "schema": 3`), instead of being drawn unshaped by older idofig releases.
- **A figure folder that is a link outside the project is refused before a move or copy writes
  anything,** instead of writing there and then refusing the undo.

## [0.19.0] — unreleased

### Changed

- **A piece shows its own part and nothing else.** A piece of a subplot, legend or colorbar is now
  drawn from that part's own drawing instead of a rectangle of the panel, so a label sitting just
  above a brain surface no longer carries a sliver of the surface, a figure legend drawn over a plot
  leaves no copy behind when it is moved, overlapping pieces no longer draw translucent fills twice,
  and the journal checks read every bit of ink a piece prints. Exploding still looks exactly as the
  whole panel did, and figure.json is unchanged. In the rare case a part has no drawing of its own,
  that piece falls back to the rectangle, and the `figure`/`status` answers say so (`cut: "box"`).
- **Exploding stacks the pieces as the panel drew them,** so a legend drawn over an axes stays on top.
- **Implode no longer throws away work on the pieces.** If any piece was moved, lettered, re-cut,
  detached after a script change, or added by hand, implode refuses and names each one; send
  `implode {panel, discard: true}` to drop them on purpose. A panel exploded and imploded with
  nothing changed in between comes back byte for byte, as before.

### Fixed

- **Exploding keeps the panel's letter where it was.** When the nearest piece is too far to carry the
  letter there, the next nearest that can takes it; when none can, explode refuses and says to move
  the letter first. Before, the letter silently disappeared.
- **Every drawn part ends up in exactly one piece.** A part whose parent the drawing does not list is
  its own piece; a part named under one subplot but drawn in another belongs to the one it is drawn in.
- **A piece of a panel drawn by another idofig version is reported as stale** instead of being cut
  from measurements that do not match the drawing. Rebuild the panel to place it.
- **A piece can no longer get an id figure.svg already uses.** A part named `drawing` or `letter` now
  becomes `grid.drawing-2`; panel ids ending in `.drawing`, `.clip`, `.trim` or `.letter` (or named
  `annotations` or `figure.background`) are refused.
- **`idofig add-panel` and `idofig new` write nothing when the figure refuses the edit.** `add-panel`
  left the new script behind for a refused panel, and neither checked that the journal states the
  figure's column.

### Added

- **A hidden panel that no piece shows any more is flagged** in `status` (`"unused": true` and a
  warning), so an editor can offer to remove it; it still builds until someone does. Showing a panel
  whole together with a piece of it is a supported layout, checked once.

## [0.18.0] — unreleased

### Added

- **A subplot can be reshaped by hand without touching its script.** In a panel's `style.json`, an
  axes takes `w_mm` and `h_mm` (its plot area's size; its top-left corner stays put and its labels
  keep their printed size), and `xmin`, `xmax`, `ymin`, `ymax` (which part of the data it shows; the
  script still draws all of it). A legend takes `ncols` and `order` (`"2,0,1"`). `layout` takes
  `width_ratios` and `height_ratios` for a panel laid out as one grid, so the divider between two
  subplots can be dragged. Each draws exactly what the script saying it would draw, by `idofig build`
  and by a direct run alike. Resizing a piece is resizing its part. A value that no longer fits the
  drawing (an order for another number of entries, ratios for another grid, a limit at 0 on a log
  axis) is reported and kept. The property table describes every new key; the ratios are its one new
  type, a list of numbers.
- **An `ellipse` annotation,** drawn in the box its two corners span, styled like `box`.

### Changed

- **A style.json that uses a shape key is written as schema 3,** which idofig 0.17 and older refuse
  rather than drawing the panel unshaped. Other style files are written as before.

- **Removing the last panel of a script keeps its producer,** with `panels: []` and every panel in
  `unplaced`, so its inputs, cost, timeout and panel sizes are not lost and `panel.add` with
  `producer` brings any panel back. Such a producer is never run by `build` or `check`; it has
  nothing to save. Figures written before read as they did.
- **A panel or piece moved or copied to a figure that already holds the same script joins that copy**
  instead of copying the script again and drawing every sibling twice. Carrying several panels of one
  slow script to another figure now costs one copy and one run.
- **Panels of a producer that leaves some panels unplaced are stale once after upgrading** (their
  record now includes the unplaced sizes); one build makes them fresh. Other panels are untouched.

### Fixed

- **Undo of a move or copy only touches what that move or copy wrote.** `restore {files}` accepted
  any path under `figures/` with its checksum, so a request could delete a `figure.json` or create a
  style file anywhere there (anywhere in the project when figures live at its root). It now takes
  only an undo idofig itself issued, once, and never deletes a `figure.json`; the single-file
  `restore` reaches only a figure's own `figure.json` and its panels' `style.json`. An undo also
  removes the empty `panels/<id>/` folder it leaves.
- **A script path with `..`, an absolute path or a symlink is copied into the destination figure.**
  `figures/a/../a/make.py` wrote the "copy" into the source figure, an absolute path failed with a
  bare error, and an image path climbing out of its figure was copied from outside it. A copy that
  would land outside the destination is refused.
- **A script that reads files beside itself is refused before it is copied, built or not.** Reads
  through `Path(__file__).parent`, `os.path.dirname(__file__)`, `sys.argv[0]`, a module imported
  from the script's own folder, `figure = FID`, `**kwargs` into idofig and the figure's id written in
  the script were missed (a never-built script was not checked at all). The message says what to
  move out of the figure. Scripts that reach the project root with
  `Path(__file__).resolve().parents[2]` move as before.
- **A panel added back under an old id drawing another of its script's panels is stale,** as is
  every panel of a producer whose unplaced sizes changed; both read fresh with the old drawing.
- **An id a removed panel left files or a lock entry under is not reused** by a move or copy, where
  the new panel could read fresh with the old drawing.
- **A move or copy whose figure then fails to compose still answers with its undo,** reporting the
  compose error per figure; the files were written and the undo was lost. The CLI reports it on
  stderr.
- **Changing a figure's width scales the sizes of its unplaced panels** along with the placed ones.
- **Running a script directly when two producers run it and one renames or leaves out panels stops at
  once and says to set `IDOFIG_PRODUCER`,** instead of failing later on a panel name.

## [0.17.0] — unreleased

### Added

- **A multi-axes panel can be pulled apart without touching its script.** The `explode` edit turns
  one panel into pieces — each subplot with its labels, each colorbar, a figure-level legend, title or
  text — placed exactly where they were, so the figure looks the same; each piece can then be moved,
  lettered and given annotations on its own. The script still runs once and draws the whole panel;
  styling a piece is styling that panel. `implode` puts the panel back whole, exactly as it was. One
  piece can also be cut out by hand (`panel.add` with `piece`), for example a legend placed elsewhere.
  A piece whose part a script change renamed is kept and reported, never drawn elsewhere, and is
  re-attached with the `piece` edit. A piece moved or copied to another figure takes its panel there
  as a hidden copy, with its own copy of the script, as panels already travel. A piece is a
  rectangle of the drawing: ink of a neighbour that falls inside it shows too; lower its `pad_mm`
  when it does.

### Changed

- **Figures with a piece or a hidden panel are written as schema 6,** which idofig 0.16 and older
  refuse rather than drawing the hidden panel whole. Other figures are written and drawn as before.
- **Removing a panel that pieces show is refused** until it is imploded or its pieces are removed.

### Fixed

- **A figure edit that names an unknown journal, or a column the journal does not state, now writes
  nothing.** The edit answered an error but had already saved the journal, so every later compose of
  that figure failed until figure.json was fixed by hand. Valid edits are unchanged.

## [0.16.0] — unreleased

### Added

- **A panel can move to another figure, be copied there, or be duplicated, without editing its
  script.** `idofig transfer fig-1 a --move --to fig-2` (or `--copy`; without `--to`, a duplicate
  beside it) carries the panel, its placement, its style and a copy of its script. A panel of a
  multi-panel script travels alone: the new figure's copy of the script still draws its other panels,
  which are simply not placed there. When the id is already taken, the copy becomes `a-2` and still
  draws as `a`. The whole move is one step: if anything fails, neither figure changes, and the answer
  carries an undo that puts both back at once. A script that reads files beside it in its figure's
  folder, or names its figure, is refused rather than copied to draw the wrong thing.
- **Panels can be restacked.** The `panel.order` edit brings a panel to the front, sends it to the
  back, moves it one step, or to a position.

### Fixed

- **Removing a panel no longer breaks the figure's build.** Removing one panel of a script that draws
  several left the script asking for a panel the figure no longer had, and every build failed. The
  figure now records the panel as drawn but not placed; nothing is deleted, so adding it back
  restores its style. Removing a panel an arrow points at is no longer refused: the arrow is kept,
  reported as detached.

### Changed

- **Figures that use this are written as schema 5,** which idofig 0.15 and older refuse rather than
  failing every build. Other figures are written as before, and no panel is drawn differently.

## [0.15.0] — unreleased

### Added

- **A line a script drew can be bent and stretched from its ends.** style.json `vertices` on a line
  moves its points and adds new ones, in mm: `"lead.1": {"vertices": {"0": [0, 0.4], "1.5": [1, 0]}}`
  moves the first point 0.4 mm down and adds a bend halfway along the second segment, 1 mm right.
  `"-1"` is the last point, so the end stays the end when the script adds points. The offsets are
  relative to the script's points, so new data keeps the bend, and a turned or scaled line's vertex
  still lands exactly where it was asked to. The script is never edited. Each line of up to 64
  points lists its vertices in manifest.json, so an editor can put a handle on each.
- **An arrow or a line over the figure can bend.** An annotation's `via: [anchor, …]` routes it
  through bend points, each anchored like its ends (a point, a part, a data coordinate); its heads
  follow the first and last segments. A figure that uses it is written as schema 4, which older
  idofig releases refuse rather than drawing the arrow straight.

### Changed

- **Panels are rebuilt once after upgrading.** The vertices are written into each panel's
  manifest when it is drawn, so every panel reads as stale until its next build. Nothing is drawn
  differently.

## [0.14.0] — unreleased

### Added

- **Arrows, lines on the figure and inset axes can be selected, moved, scaled and restyled.** An
  arrow drawn with `ax.annotate(..., arrowprops=...)` is now a part of its own
  (`main.text.peak.arrow`, or `main.arrow0` when the annotation has no words). So is anything a
  script adds to the figure itself — `fig.add_artist(Line2D(...))`, a `ConnectionPatch` between two
  axes — as `line0`, `patch0` or `series.<label>`. An inset axes (`ax.inset_axes`) is an axes
  like any other, `main.inset0` or the name `idf.name(ins, "zoom")` gives it, with everything in
  it named under it. Each takes the same `dx_mm`, `dy_mm`, `scale`, `rotate` and style
  properties as any other part of its kind. Before, none of them had a name, so an editor could
  not click one and a style.json entry could not reach it.

### Changed

- **Panels are rebuilt once after upgrading.** The new names are written when a panel is drawn, so
  every panel reads as stale until its next build. A panel with none of these artists comes out
  byte for byte as before, apart from the render number in its manifest.

### Fixed

- **An inset axes moved by `dx_mm`/`dy_mm` lands where it was asked to.** It was moved from the box
  it was created with rather than the one it was drawn in, so a 3 mm move landed 7 mm away and
  changed its size. An inset whose host axes moves in the same build now moves with it.

## [0.13.0] — unreleased

### Added

- **A render made elsewhere is one call: `idf.image(fig, "renders/lh_lateral.png", 2, 10, 30, 24,
  name="brain")`.** It is fitted in the box (mm) with its aspect kept, centred, and embedded with its
  own pixels, never resampled. A render with a transparent background is cropped to what it drew
  and loses the dark fringe Blender, PyVista or nilearn leave around it. The image is the part
  `brain.image`. Its axes keeps the file's pixel coordinates, cropped or not, so a point measured
  on the render is drawn where it was measured. The cropping and the fringe fix are also
  `idofig.rasters.crop_alpha` and `idofig.rasters.bleed`, numpy only.
- **`idofig.neuro`: topomaps, cortical surfaces and MRI slices, each part named.**
  - `neuro.topomap(ax, values, info, mask=cluster)` draws mne's scalp map and names its parts
    `topo.field`, `topo.head`, `topo.nose`, `topo.ear.left`, `topo.ear.right`, `topo.mask`, so a
    style.json override recolours the significance dots or thins the outline. The map is clipped at
    the head outline, the dots are a fixed size in mm, and the colour scale is centred on zero.
    A `label` (a cluster's p) can sit under the head.
  - `neuro.surface(ax, "lh.inflated", t_map, sulc="lh.sulc", threshold=2)` draws a FreeSurfer or
    GIFTI surface as an idofig mesh, orthographic, zoomed to fill the box its axes was placed in.
    Below the threshold it shows the sulci in two greys, or one colour such as a medial wall's;
    `outline=` draws a region's or a cluster's border on it. Pass both hemispheres for a ventral
    or dorsal view. It opens on a named view (`lateral`, `medial`, `ventral` …) that style.json
    can turn.
  - `neuro.surface_views(fig, 0, 0, 120, 30, {"left": "lh.pial", "right": "rh.pial"}, values)`
    lays out several views in a row at one scale, each sized to the brain it shows, with
    `L lat`-style tags if you want them. `neuro.view_size` gives a view's shape for your own
    layouts.
  - `neuro.volume_slice(ax, "T1.nii.gz", axis="z", at=12, overlay="tmap.nii.gz", roi="roi.nii.gz",
    crosshair=target, orientation="all", coordinate=True)` cuts an anatomy, an overlay and an
    ROI outline at a position in mm, with a crosshair through a point, the sides' letters and
    `x = −25, y = −22, z = −14 mm` under it. Volumes on different grids line up without
    resampling, a 4-D file's k-th volume is `(file, k)`, `extent=` crops in mm, and slices are
    neurological by default.
  - `neuro.centroid(roi, side="left")` finds where to cut, `neuro.line_profile(field, through=target,
    axis="x")` samples a volume along the crosshair for a profile plot, and `neuro.parcel_values`
    turns one value per FreeSurfer parcel into one per vertex. `neuro.volume_to_surface(("groupmean.nii.gz",
    1), "lh.central.gii", cortex="lh.mask")` maps a volume onto the cortex along each vertex's
    normal, as nilearn's `vol_to_surf` does, so a producer can go from NIfTI to surface without a
    preprocessing step.
  - `neuro.electrodes(ax, xy, names, colors=..., signs=[1, -1, 1, -1])` draws signed electrode
    discs on a render or a cap map, with labels placed clear of each other and of the discs.
  - `neuro.callouts(fig, neuro.project(ax3d, points), labels)` names points of a brain view
    with leader lines.
  - Install with `pip install "idofig[neuro]"` (or `[eeg]` for mne alone, `[mri]` for nibabel).
    `import idofig` and `import idofig.neuro` import neither.
- `idofig add-panel fig-2 eeg --template topomap` writes a producer with an example scalp map.
- **Agents read the docs of the idofig a project runs.** `idofig docs` prints where this version's
  `agents.md` (how to work on figures: which file holds each adjustment, the rules, the
  neuroscience helpers), `producers.md` and `SPEC.md` are; a wheel now ships them. `idofig skill
  install` puts a short `idofig` skill into `~/.claude/skills` (and `~/.agents/skills`, or a
  project's `.claude/skills` with `--project`) that tells an agent to run `idofig docs`. It never
  writes over a skill another tool or you put there unless you pass `--force`.
- `idf.mesh(..., background=)` colours the faces whose value is NaN, which used to be transparent.
- A producer that imports mne or nibabel records their versions in figure.lock.json beside
  matplotlib's.

### Changed

- Nothing is stale after upgrading: panels that do not use the new helpers are drawn as before.

### Fixed

- `idf.colorbar(ScalarMappable(...), cax=cax)` no longer fails for a mappable drawn on no axes; it
  takes the figure from `cax` as well as from `ax`.

## [0.12.0] — unreleased

### Added

- **A huge mesh no longer makes a slow, heavy panel.** `idf.mesh` draws a file of more than
  100 000 triangles simplified to about that many (`max_faces=`; `max_faces=None` draws every
  one). The surface keeps its shape and its colours: each drawn triangle is one of the file's,
  so a field per vertex or per face and the file's own colours land where they were. The same
  file still builds the same bytes. A 152 000-face surface builds in 1.7 s at the default and
  1.2 s at `max_faces=50_000`, against 2.1 s whole.
- **`idofig mesh-simplify data/cortex.ply data/cortex-50k.ply --faces 50000`** writes the
  smaller mesh as a file, so a project can commit a small surface instead of a huge one. A
  `.ply` keeps the file's colours; `.glb`, `.obj` and `.stl` are written for a file without
  colours. The original is never overwritten.
- The manifest's `mesh` entry says how many triangles and vertices the file has
  (`file_faces`, `file_vertices`) beside the ones drawn (`faces`, `vertices`, unchanged in
  meaning).

### Changed

- Upgrading makes every panel stale once (render 6): a mesh panel drawn by 0.11.0 from a file
  of more than 100 000 triangles is drawn differently now. Other panels are drawn as before.
  idofig now depends on fast-simplification (a small compiled package with wheels for Linux,
  macOS and Windows), which only a simplification imports.

## [0.11.0] — unreleased

### Added

- **A 3D mesh is a panel you can turn without touching the script.** `idf.mesh(ax,
  "data/cortex.ply", scalars=field, cmap="inferno")` draws a `.glb`, `.gltf`, `.stl`, `.ply` or
  `.obj` on a 3D axes — coloured by a field per vertex or per face, by one colour, or by the
  file's own colours — lit from the viewer and smoothly over its shared vertices (`smooth=False`
  for flat facets), framed to its bounds on one scale, and rasterized
  at print resolution past 20 000 faces, keeping its name (`main.mesh.cortex`). The view is
  five style.json properties on the 3D axes — `elev`, `azim`, `roll`, `zoom`, `proj` — so an
  editor or `idofig style fig-3 brain main elev=10 azim=-90` turns it and a rebuild redraws it
  lit from the new side. **`idofig add-panel FIG PANEL --mesh data/head.glb`** (or the server's
  `add_panel` with `mesh`) writes the producer and lists the mesh in its inputs, so editing the
  mesh file makes the panel stale. The manifest says which file a mesh part drew, with its face
  and vertex counts and bounds. idofig now depends on trimesh, which only `idf.mesh` imports. A
  150 000-face surface builds in about 3 s under matplotlib 3.8 to 3.11 (matplotlib before 3.11
  alone took 12–20 s: idofig projects the triangles itself, drawing what matplotlib draws).

### Changed

- Upgrading makes every panel stale once (render 5). A 3D axes' part has the role `axes3d`
  and its manifest props carry its view; an axes named by a `gid` has its role (`axes`,
  `axes3d`, `colorbar`) rather than `author`, so a view set on a 2D axes or a colorbar is
  refused ("only a 3D axes has a view") and reported. Nothing is drawn differently and no name
  changes.

### Fixed

- `import idofig.compose` (and so the server and the command line) no longer imports
  matplotlib.

## [0.10.0] — unreleased

### Added

- **A panel's manifest says what its data marks drew, so slides can build a plot as a plot.**
  A line's, a scatter's and a bar series' parts carry `data` — x and y, a scatter's colour
  values, a bar's position, value, baseline and category — up to 1000 values a series; a
  larger series says the values were left out and gives their range instead. Each axes gives
  two data-to-point `anchors` per linear or log axis (and its `categories`), enough to place
  any value on the panel without matplotlib. Each legend entry names the `series` it stands
  for, joined by the artist it was made from, not by its text. A `build` list gives a default
  reveal order — axes, then grid, then each series in the order matplotlib draws it, then
  legends and colorbars, then free text — with an entrance for each step (`draw-on`, `grow`,
  `stagger`, `fade`). Read it in any `manifest.json`, or through the server's `workspace` and
  `parts`; nothing in `figure.json` or `style.json` changes.
- **Bars and points are addressable one by one in panel.svg.** Each bar carries `data-index`,
  `data-value` and, on a categorical axis, `data-key`; each mark of a scatter or a marker line
  gets its own id (`main.series.cells.3`) with `data-index` when every point is drawn — when
  matplotlib skips one (a value ≤ 0 on a log axis) or a series has more than 1000, the series
  stays one group and the manifest says why. These ids are positional: a point inserted
  before another renumbers it; a bar's `data-key` does not.
- **Gridlines have names** (`main.xgrid.0-5`, all of them `main.xgrid.*`), so a grid can be
  restyled, or revealed after its axes. An unlabelled bar container is now the group
  `main.bars0` over its bars.

### Changed

- Upgrading makes every panel stale once (render 4). A panel with bars, points or a grid gains
  the attributes and ids above; nothing is drawn differently, no existing part is renamed, and
  a panel with none of them keeps its bytes. A broad pattern such as `main.*` in style.json now
  also reaches the gridlines, and `check` holds a drawn grid to the journal's line weight (one
  finding for `main.xgrid.*`).

## [0.9.0] — unreleased

### Added

- Every named artist accepts physical position, clockwise rotation and positive uniform scale,
  including data marks, images, ticks and legend entries. Nested SVG transforms and clipping
  follow the selected artist, with accurate composed manifest boxes for canvas handles.
- Common geometry metadata includes the untransformed frame, own/composed matrices and actual
  printed scale. Render 3 refreshes old manifests. Named images gain a stable outer group containing
  their native flip and clipping; unedited vector drawing remains unchanged.

### Fixed

- **Two writers no longer lose an edit.** An app's `serve`, a one-shot `idofig rpc` and
  `idofig style` each read, merged and wrote `style.json` / `figure.json` with nothing between
  them, so two at once could drop one's entry. Edits now take `.idofig/edit.lock` (separate
  from `build.lock`, so an edit never waits on a build); undo's pre-image and `restore`'s check
  are read under it too.

### Changed

- Geometry no longer imposes arbitrary offset, rotation or scale ranges. Values must be finite
  and scale strictly positive; transforms that overflow SVG coordinates fail the build.

## [0.8.0] — unreleased

### Added

- **A legend can be rotated on its own.** `rotate` (degrees, −180 to 180, clockwise) on a
  legend part turns it — frame, keys, entries and title — about its centre, after its
  `dx_mm`/`dy_mm`: `idofig style FIG PANEL main.legend rotate=90`, or `update_style` on the
  server. Inside a turned axes it turns with the axes too. The script is not touched; nothing
  reflows. A panel without the entry, or with `rotate` 0, is written byte for byte as before; a
  manifest written by 0.8.0 gains `rotate` in each legend's `props`. No panel goes stale on
  upgrading.

## [0.7.0] — unreleased

### Added

- **An axes, or a group of axes, can be scaled and rotated with everything drawn in it.**
  `scale` (0.25–4) and `rotate` (degrees, −180 to 180, clockwise) on an axes part, or on a
  pattern naming several (`row1.*`), turn and size it about its box's centre, after the layout
  and after `dx_mm`/`dy_mm`; its ticks, labels, title, legend, images and marks come along.
  Set them with `idofig style FIG PANEL main scale=0.9 rotate=10`, or `update_style` on the
  server; a value out of range is refused with the range it must be in. The script is not
  touched and the panel is not redrawn at another size. The manifest boxes each part where it
  now is, gives the axes' untransformed `frame` and its `matrix` for a canvas to draw handles
  on, and `check` holds text and strokes to the size they print at (a 7 pt label at scale 0.8
  is checked, and reported, as 5.6 pt). A panel without these entries — or with `scale` 1 and
  `rotate` 0 — is written byte for byte as before; a manifest written by 0.7.0 gains the two
  values in each axes' `props`. No panel goes stale on upgrading.
