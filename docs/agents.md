# Working on figures with an agent

How an agent works on figures with idofig: which file holds each adjustment, the rules, how to
build a figure that stays editable, the neuroscience helpers, and the loop. The `idofig` skill
points here; `idofig docs` prints where this file and the others are for the installed idofig,
so what an agent reads always matches the idofig a project runs. The contract itself is
`SPEC.md` (file formats, edit ops, properties, checks); recipes are `producers.md`. In a SUNA
project also read SUNA's `FIGURES.md` (the `suna` skill says where).

**Before writing or changing a producer, read `producers.md` *Build for the canvas*** — how to draw so
every series, colormap and key is one part a canvas or a `style.json` write can refine — and after its
first build fix what the editability advisory (`idofig check`) finds, in the script, before refining.

## The model — one place for every adjustment

| to change | edit | unit | cost |
|---|---|---|---|
| source data, new drawing content, or the producer's default wording | the producer script | — | panel redraw |
| a panel's position / size | `figure.json` `panels[].place` | mm | recompose / redraw on w,h |
| all letters (size, case, weight, wrapper, color, offset) | `figure.json` `letters` | pt / mm | recompose |
| one panel's letter position | `figure.json` `panels[].letter_offset_mm: [dx, dy]` | mm, y down | recompose |
| a part's look (colour, width, font, text, visibility) | `panels/<p>/style.json` | pt … | panel redraw |
| any named semantic part's position | `style.json` `dx_mm`, `dy_mm` (idofig ≥ 0.9; discover running engine support) | mm, y down | panel redraw |
| any named semantic part's size or angle | `style.json` `scale` (positive), `rotate` (clockwise), about its frame centre | factor / degrees | panel redraw |
| native text angle | `style.json` `rotation` (counter-clockwise); distinct from common `rotate` | degrees | panel redraw |
| gaps between axes / empty margin | `style.json` `layout` {hspace_mm, wspace_mm, pad_mm} / `trim`, `trim_mm` | mm | panel redraw |
| tick marks of an axis | `style.json` on the axis part: `tickdir`, `ticklength`, `tickwidth` | pt | panel redraw |
| a script line's vertices (drag an end, add or move a bend; idofig ≥ 0.15) | `style.json` `vertices` on a line part: `{"0": [dx, dy], "-1": […], "1.5": […]}` — `"i"` moves point i (`"-1"` the last), `"i.f"` inserts one at fraction .f of segment i→i+1; relative to the script's points; the manifest's `vertices` lists each drawn vertex and its key | mm, y down, parent space as drawn | panel redraw |
| which panels a figure has, and their stacking (idofig ≥ 0.16) | ops `panel.remove` (a multi-panel script's panel becomes its producer's `unplaced`; nothing deleted), `panel.add {…, producer}` (brings it back), `panel.order {panel, to: front\|back\|forward\|backward\|index}`; a panel to another figure or a duplicate: `idofig transfer FIG PANEL --move\|--copy [--to FIG]` (rpc `transfer_panel`; its `undo` goes to `restore {files}`, whole and once; ≥ 0.20 refuses it, naming the files, when they changed since — `overwrite: true` only when the user accepts losing those edits; ≥ 0.23 every refusal has `data.reason` (`changed`, `used`, `expired`, …), `undo_list` lists the undo steps still available, and `origin: "agent"` marks yours) — the script is copied, never edited (≥ 0.18: joins a byte-identical copy already in the figure), and refused, naming the line, when it reads beside itself (`Path(__file__).parent / "x"`, a sibling module, a `figures/<id>/` path, a dynamic import, `figure=` to idofig; ≥ 0.23 follows `__file__` through `pathlib` and `os.path`, so climbing to the root by any spelling travels); a copy whose id is taken is `a-2` with `draws: "a"`; removing a script's last panel keeps its producer with `panels: []` | — | recompose / panel redraw |
| one subplot, legend or colorbar of a multi-axes panel placed, lettered or moved on its own (idofig ≥ 0.17) | op `explode {panel}` (a piece per top-level part, placed where it was, the panel `hidden`; `implode {panel}` puts it back together and lists in the answer's `notes` what it dropped — moves, piece letters, hand-added pieces, annotations it detaches (≥ 0.21; 0.19–0.20 refused instead); it refuses only while a piece is detached, unless `discard: true`; a piece shows only its own part's ink; a `cut: "box"` piece comes with a warning naming why); one piece by hand: `panel.add {id, piece: {of, part, pad_mm?}, place: {x, y}}` and `hide {panel, hidden}`; a piece is moved with `place {x, y}` (never `w`/`h`: it is as large as its part), lettered with `letter`, re-attached after a rename with `piece {panel, part}`; restyle it in its source's `style.json`; `transfer_panel` of a piece takes its source along, hidden — the script still runs once and is never edited | mm | recompose |
| a subplot reshaped by hand: its size, the data range it shows, a grid divider, a legend's columns or order (idofig ≥ 0.18) | style.json on the axes: `w_mm`, `h_mm` (plot area; top-left stays, labels keep their size; ≥ 0.20: an image/equal-aspect axes fits inside keeping its aspect, ≥ 0.21 an `idf.image` picture too, a manifest warning gives the size drawn; an inset and its own colorbar follow), `xmin`/`xmax`/`ymin`/`ymax` (a view: lowest/highest value shown, never reversed — the script owns the direction; the script still draws all data; shared axes share it); on the legend: `ncols`, `order` ("2,0,1"); panel-wide `layout.width_ratios`/`height_ratios` (one grid, constrained layout only; else a manifest warning; ≥ 0.24 read the manifest's `grid` first — `applies`, `ncols`/`nrows`, each axes' cell — and write exactly `ncols` ratios, never counting columns from boxes); annotation type `ellipse` (`from`/`to` corners). ≥ 0.24 the manifest says what the script itself set: `axes.<name>.script` (`xlim`/`ylim` in the script's order, `frame_mm` before `w_mm`/`h_mm`) and a legend's `script.entries` (labels in the order `order` indexes) | mm | panel redraw |
| marks over the figure (arrows, brackets, boxes, text) | `figure.json` `annotations`; an arrow's or a line's bend points are `via: [anchor, …]` (idofig ≥ 0.15, schema 4); edit one with the `annotation.via` op (`{id, index, anchor, insert?}`, `anchor: null` removes) | mm, anchored to parts/data | recompose |

## Rules

1. **Scripts own what is drawn; files refine it by name.** Never hand-edit `panel.svg`,
   `manifest.json` or `figure.svg` — they are builds. Never move a whole panel to fix where
   its letter sits: use `letter_offset_mm`. Never bake a nudge into a script when a
   `dx_mm`/`dy_mm` override says it by name (a script change is right when the drawing itself
   changes: glyphs, data, layout of the axes, or default wording). A named text's wording
   can also be overridden with `style.json` `text`; use the producer when changing its default.
2. **Edit through the ops when you can** — `python -m idofig rpc update_figure '{…}'` /
   `update_style '{…}'` — or `update_styles '{"figure": …, "edits": [{panel, part, props}, …]}'`
   for many parts at once, all or nothing and one undo (0.28.0) — (params are one JSON object;
   SPEC "Edit operations") validate, re-read and write atomically; a misspelt field is an error, never ignored. Hand edits are
   fine if a build validates them — but a hand-added `letter_offset_mm` or `letters.color`
   needs `"schema": 3` with it (the ops set it), so an older idofig refuses the file
   instead of drawing it wrong.
3. **Nothing derived is stored**: figure numbers never; each panel stores its letter string,
   drawn at compose time from the figure-wide `letters` style plus its own offset.
4. **Read the check's errors and warnings** (`idofig check`): a drawn text below the journal's
   font floor is an error; most other appearance findings are advisory. The current SPEC
   defines the checks. Fix them in the right file; never invent an unstated journal number.
5. **Reproducible:** `python figures/<id>/make.py` equals `idofig build`; same inputs, same
   bytes. Rebuild with `python -m idofig build [<fig>]`, then `idofig status --exit-code`.

## Building a figure that stays editable

One directory per figure; producers draw panels at printed size (`idf.panels`); NAME every
axes (`idf.name`, dotted prefixes for groups: `row1.brain.view0…3`), every series (`label=`),
every free text (`gid=`), every inset axes (`idf.name(ins, "zoom")`) and any arrow that should keep its
name (`arrowprops={"gid": …}`; unnamed, an `ax.annotate` arrow is `main.text.<text>.arrow` or the
positional `main.arrow0`, and a line or arrow on the figure `line0`/`patch0`, ≥ 0.14); `layout="constrained"` when spacing should stay adjustable,
`layout=None` + `idf.axes_mm` when geometry must be exact; geometry in named constants; one
artist per series, colours through `cmap`, colorbars and legends from what is drawn
(`producers.md` *Build for the canvas*). Refinement ladder — first rung that works: style.json restyle/nudge → `layout` spacing →
`trim` → axes/group move → figure.json placement → split into panels → (optional, settled
only) bake into the script's constants and delete the entries. Full guide: `producers.md`.

## Neuroscience panels and renders (idofig ≥ 0.13)

Never re-implement these in a project; a project keeps only its colours, condition names, data
loading and layout. Exact behaviour: SPEC "Images and neuroscience panels"; recipes:
`producers.md`. Install `idofig[neuro]` (mne + nibabel) in the project's venv.

| need | call |
|---|---|
| a Blender/PyVista/nilearn render, a micrograph | `idf.image(fig, path, l, b, w, h, name=)` — native pixels, alpha cropped and de-fringed; axes in the file's pixel coords |
| EEG/MEG scalp map, cluster dots, p under it | `neuro.topomap(ax, values, info_or_xy, mask=, vlim=, label=)` — every channel; with `sphere="eeglab"` an inferior one is drawn outside the head outline, never filter channels by z |
| a huge surface committed small (FreeSurfer `lh.inflated`, GIFTI or a mesh file, ≥ 0.30 for the first two) | `idofig mesh-simplify surf/lh.inflated data/lh-50k.ply --faces 50000` |
| cortex (FreeSurfer/GIFTI/PLY), one view filling its box | `m = neuro.surface(ax3d, surf, values, sulc=, threshold=, background=, outline=, view=)`, then `idf.colorbar(m, name=, cax=)` (follows `<ax>.mesh.<hemi>`); `neuro.read_surface(surf)` gives its vertices for values; templates `surface` and `slice` (≥ 0.31) |
| several views at one scale (L lat, med, ventral …) | `neuro.surface_views(fig, l, b, w, h, {"left":…, "right":…}, values, views=, tags=True)`; `neuro.view_size` for own layouts |
| NIfTI → per-vertex values (replaces nilearn `vol_to_surf`) | `neuro.volume_to_surface((file, k), surf, cortex="lh.mask")` |
| per-parcel values | `neuro.parcel_values(annot, {name: value})` |
| an MRI slice through a target, crosshair, ROI outline | `neuro.volume_slice(ax, T1, axis=, at=, overlay=, roi=, crosshair=neuro.centroid(roi), orientation=, coordinate=, extent=)`; its colorbar `idf.colorbar(im, name=, cax=)` follows `<ax>.overlay` |
| a field profile along the crosshair | `neuro.line_profile(volume, through=, axis=)` |
| montage electrodes (± discs, clear labels) | `neuro.electrodes(ax, xy, names, colors=, signs=)` |
| labelled regions with leader lines | `neuro.callouts(fig, neuro.project(ax3d, points), labels)` |

**Recolouring neuro parts** (≥ 0.31): set the property on the part named; anything else is refused and kept.

| part | recolour with | refused |
|---|---|---|
| `<ax>.mesh.<name>` (a surface or mesh with values) | `cmap`, `vmin`/`vmax` — its colorbar follows | `color`/`facecolor` (its colours are its values'), `linewidth`, `edgecolor`, `size` |
| `<ax>.mesh.<name>` (one colour) | `color` | `linewidth`, `edgecolor`, `size` |
| `<ax>.field` (topomap), `<ax>.overlay` (slice) | `cmap`, `vmin`/`vmax` — the colorbar follows | |
| `<ax>.contours` (topomap), `<ax>.roi` (slice), any `ax.contour(..., colors=)` | `color` (its lines only; fills nothing) | `cmap` (drawn with `colors=`, it records none) |
| `<ax>.mask` (topomap dots) | `color` (the dots) | |
| `<ax>.electrode.<n>` (a group: disc, label, leader) | `color` sets the disc's face, the label and the leader; the ± sign keeps its own | |
| `<ax>.electrode.<n>.disc` | `facecolor`, `edgecolor` (its ring) | |
| a 3D axes (`main`) | `elev`, `azim`, `roll`, `zoom`, `proj` | `xmin`…`ymax` |

A view turn neither refits zoom nor moves callouts: set `zoom` with it, and place callouts in the script.
`brain.*.mesh.*` addresses every view's mesh at once, so views and the colorbar stay in step under one `cmap`.

A volume is a path, a nibabel image, or `(file, k)` for a 4-D file. Place 3D axes with
`idf.axes_mm` on a `layout=None` panel (a fitted surface makes its axes the square around the
box); set a surface's starting `view=` in the script and turn it later in style.json.

## Loop

Discover the running engine's properties with `idofig rpc props '{}'`; its role and type
validation determines which edits work. Pick a `cmap` from `idofig colormaps` (≥ 0.25: every
palette and colormap the project's matplotlib has, with its colours and family); a name it does not
list is reported invalid at the build and not applied. Recolour a series on its group (`main.series.before`,
a labelled hist's `main.series.<label>` (≥ 0.28.1; `main.bars0` before), an unlabelled one's
`main.bars0`, an errorbar series' `main.series.<label>` — kind `mixed`, it takes `color`, `alpha`, `visible`,
`linewidth`, caps included, ≥ 0.30 — and a `bar(yerr=…)`'s error bars `main.series.<label>.errorbar`, ≥ 0.30;
a bar's `color` does not reach them, as in matplotlib), never bar by bar; restyle a series to recolour its legend
key with it (≥ 0.31 the key is also a part, `main.legend.<entry>.key`, role `legend-key`, carrying `series`: write
it only to restyle the key alone), and the legend part for its box, font and place: ≥ 0.26 only a whole-series write moves its legend key, and
≥ 0.26.1 exactly the key made from that series (a twin's or a proxy's key sharing the label stays; a renamed
entry follows; a legend whose origins are unknown stays as drawn, with a manifest warning). A colorbar
made from the image or collection follows that one's `cmap`, `vmin` and `vmax` (≥ 0.26; its manifest
entry's `follows` names it, ≥ 0.27): write the image's alone; a `cmap` on `<cbar>.solids` overrules it on
the colorbar. Authors choose the figure's content and presentation;
use the same operations for canvas and AI edits so both rebuild from the same source files.

`idofig parts <fig> <panel>` names what you can address → edit the right file (table) →
`idofig build` → render `figure.svg` (headless Chromium or `rsvg-convert`) and LOOK at it →
`idofig check`. In SUNA, the canvas does the same edits: select the semantic target, move/scale/rotate it,
and use the inspector for its supported appearance properties. Select the parent explicitly
when all its children should move; selected marks and legend children target themselves.

**Warm previews (idofig ≥ 0.22) are for the canvas, not for you.** An app may show a style or size edit
before the script runs again (`warm_start`, `warm_save`; an app previews a drag or hover with `warm_render`,
≥ 0.31, which writes no source file — an agent edits files instead); that preview lives under `.idofig/warm/` and is
never the build. Do not read, render, copy or commit anything there: `idofig build` (or `check`, which
confirms pending previews first) is still how a figure becomes what you look at. A status warning
`edits are not previewed warm (…)` means the script reads its own size or state — not a fault to fix.
A producer refused `memory` (≥ 0.23) holds more than `IDOFIG_WARM_MB` (default a quarter of the machine's
memory) once drawn; that is the user's setting, not a script to shrink.
