# Writing a producer

A producer is a script that draws one or more panels. It is the only place data becomes
graphics, so it is what makes a figure reproducible.

## The checklist

1. **Declare it.** In `figures/<fig>/figure.json`, a producer lists its command, the panels
   it draws and the data files it reads:

   ```json
   { "id": "make", "run": ["python", "figures/fig-2/make.py"],
     "inputs": ["results/fig2_stats.csv"], "panels": ["dose", "time"] }
   ```

   Every panel it draws must exist in `panels` with a `place` (mm). Project modules it
   imports are tracked automatically; **data files must be listed in `inputs`**, or idofig
   cannot tell when the panel is stale.

2. **Get figures from idofig, at their printed size.**

   ```python
   import idofig as idf
   p = idf.panels("dose", "time")      # dict: panel id → matplotlib Figure (constrained layout)
   ax = p["dose"].subplots()
   idf.name(ax, "main")                # parts become main.xlabel, main.series.<label>, …
   ```

   Never set `figsize`, never call `tight_layout()` or `savefig()`, never scale fonts to fit:
   the panel is the size it prints at. For manual layouts use `idf.panels(..., layout=None)`
   and `idf.axes_mm(fig, left, bottom, width, height)` (mm from the panel's bottom-left).
   Leave the gaps between axes to the layout: `style.json` `layout` (`hspace_mm`,
   `wspace_mm`, `pad_mm`) spaces them in mm on paper, and `trim`/`trim_mm` crops a panel to its
   ink — an editor or an agent sets those, and never edits the script to do it. Spacing needs
   the constrained layout; a `layout=None` panel reports that it had no effect.
   A panel may be moved to another figure or copied (`idofig transfer`) without touching the
   script, so keep the script portable: read data from the project root (`results/`, declared in
   `inputs`) and helpers from `code/`, never from files beside it in `figures/<fig>/`, and do not
   pass `figure=` — such a script is refused as a copy (SPEC, *Moving and copying panels*).
   `idf.panel("dose")` returns one Figure. A script that sits outside `figures/<fig>/` and
   is run directly finds its figure through the producer whose `run` names it, or through
   `idf.panels(..., figure="fig-2")`.

   A house style is fine, applied after `idf.panels()` (which resets the rc to matplotlib's
   defaults plus the journal preset, and selects the Agg backend whatever a matplotlibrc
   names; a notebook or an IPython session keeps its own — a plain run that merely imports
   IPython, as seaborn does, is no session — and each save draws on Agg: a
   panel is saved, never shown — but what a script measures before it saves, `ax.clabel`
   or adjustText, a session measures on its own canvas, so commit the panel `idofig build`
   or a script run writes). It styles the drawing, but every panel is still saved
   at its printed size with its text as text, whatever `savefig.bbox`, `savefig.pad_inches`
   or `svg.fonttype` say.

3. **Label what matters.** Give every series a `label=` (it becomes `main.series.<label>`
   and its legend key), put text in axis labels and titles, and use `gid=` for anything else
   a person might want to restyle on the canvas. Unlabelled artists get positional names.
   An arrow drawn with `ax.annotate` is a part too (`main.text.peak.arrow`; with no words,
   the positional `main.arrow0` — pass `arrowprops={"gid": "pointer", ...}` for one that
   should keep its name), as is a line or arrow added to the figure (`line0`, `patch0`, or
   `series.<label>` with a `label=`) and an inset axes: name it, `idf.name(ins, "zoom")`,
   rather than leaving it the positional `main.inset0` (0.14.0).
   Make colorbars with `idf.colorbar(mappable, name="value", ax=ax)`: its axes becomes
   `cbar.value` rather than a positional `cbar0`. Mark heavy layers (dense meshes, thousands
   of points) `rasterized=True`: a labelled one keeps its name, as an image the canvas can
   select; unlabelled ones (per-trial traces) merge into one unnamed image, as small as
   matplotlib makes it.

   A 3D mesh (`.glb .gltf .stl .ply .obj`) is data the producer reads: list it in `inputs`
   and draw it with `idf.mesh(ax, "data/cortex.ply", scalars=field, cmap="inferno",
   name="cortex")` on an axes made with `add_subplot(projection="3d")` (the part is
   `main.mesh.cortex`). `scalars` has one value per vertex (averaged per face) or per face;
   without it, `color=`, else the file's own colours, else grey. The mesh is lit from the
   viewer whatever the view — smoothly, each face by the normals of the vertices it shares
   with its neighbours (`smooth=False` lights each facet flat; an STL, whose facets share no
   vertex, is lit flat either way) — the axes' limits and box fit it on one scale, and past 20 000
   faces it is rasterized at the journal's dpi, keeping its name. Keep meshes small: past
   `max_faces` (100 000) triangles a mesh is simplified before it is drawn, each face keeping
   its value or colour (`max_faces=None` draws them all), but a huge file still costs a read
   and a simplification at every build, and its size in the repository — commit a small
   surface instead: `idofig mesh-simplify data/cortex.ply data/cortex-50k.ply --faces 50000`
   (a `.ply` keeps the file's colours), list that one in `inputs`, and keep the original out
   of the project or beside it. Several meshes on one axes
   are sorted as wholes (matplotlib has no depth buffer): a mesh that passes through another
   belongs in one file. Leave the view out of the script: `elev`, `azim`, `roll`, `zoom`,
   `proj` on the 3D axes in style.json turn it (`idofig style fig-3 brain main elev=10
   azim=-90`). `idofig add-panel fig-3 brain --mesh data/cortex.ply` writes such a producer.

   A render made elsewhere (Blender, PyVista, a nilearn screenshot, a micrograph) is data too:
   list it in `inputs` and place it with `idf.image(fig, "results/renders/lh.png", left, bottom,
   width, height, name="brain")` (mm, as `axes_mm`). It is fitted with its aspect kept, embedded
   with its own pixels, and a transparent background is cropped and loses its dark fringe; the
   part is `brain.image`. Do not resample a render to fit: render it at the resolution it prints.
   Its colours are pixels, so no colormap change reaches them: when the colormap must stay editable,
   draw the values instead (*Build for the canvas*, rule 6).

   Neuroscience panels come from `idofig.neuro` (`pip install "idofig[neuro]"`), each drawn on an
   axes you made and named, its parts named by what they are:

   ```python
   from idofig import neuro
   ax = idf.name(idf.axes_mm(fig, 2, 2, 24, 24), "topo")
   im = neuro.topomap(ax, t_values, info, mask=cluster)   # topo.field, topo.head, topo.mask …
   ax = idf.name(idf.axes_mm(fig, 2, 30, 30, 30, projection="3d"), "lh")
   m = neuro.surface(ax, "data/lh.inflated", t_map, sulc="data/lh.sulc", threshold=2.0,
                     vmin=-5, vmax=5, view="lateral")     # lh.mesh.left
   idf.colorbar(m, name="t", cax=idf.axes_mm(fig, 34, 35, 1.5, 20))   # cbar.t follows lh.mesh.left
   ax = idf.name(idf.axes_mm(fig, 40, 2, 30, 36), "axial")
   im = neuro.volume_slice(ax, "data/MNI152_T1_1mm.nii.gz", axis="z", at=12,
                           overlay="results/ratio.nii.gz", roi="data/roi.nii.gz")
   idf.colorbar(im, name="ratio", cax=idf.axes_mm(fig, 72, 10, 1.5, 20))  # follows axial.overlay
   ```

   `idofig add-panel FIG ID --template surface --mesh data/lh.inflated` (or `--template mesh` with a FreeSurfer
   or GIFTI file) and `--template slice` write these two with a colorbar, ready to replace the example values.

   Keep your lab's colours, condition names and data loading in the project; these helpers only
   draw. A surface's `view` is where it starts; turn it in style.json like any mesh. A view turn
   neither refits the zoom nor moves callouts placed from the script's view: set `zoom` with it, and
   place callouts for the view you print. `brain.*.mesh.*` addresses every view's mesh of a
   `surface_views(name="brain")` at once, so one `cmap` keeps the views and their colorbar in step.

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
 A topomap's
   colour scale is centred on zero unless you pass `vlim`; give one `vlim` to every map that
   shares a colorbar.

   What else `idofig.neuro` carries (SPEC.md, *Images and neuroscience panels*):

   | for | call |
   |---|---|
   | several views of a cortex at one scale | `neuro.surface_views(fig, l, b, w, h, {"left": lh, "right": rh}, values, views=..., tags=True)` |
   | your own layout of views | `neuro.view_size(surf, view)` sizes the box; `neuro.surface(ax, ...)` fills it |
   | both hemispheres from below or above | `neuro.surface(ax, [lh, rh], [lv, rv], view="ventral")` |
   | a region's border on the cortex | `neuro.surface(..., outline=mask, outline_color="white")` |
   | a medial wall in its own grey | `neuro.surface(..., background="#C9C9C9")` with NaN there |
   | per-parcel values | `neuro.parcel_values("lh.aparc.annot", {"insula": 0.4})` |
   | a volume on the cortex | `neuro.volume_to_surface(("groupmean.nii.gz", k), "lh.central.gii", cortex="lh.mask")` |
   | a slice through a target | `at=neuro.centroid(roi, side="left")[2]`, `crosshair=`, `orientation=`, `coordinate=`, `extent=` |
   | a profile along the crosshair | `neuro.line_profile(field, through=target, axis="x")` |
   | one volume of a 4-D group file | `("groupmean.nii.gz", k)` wherever a volume goes |
   | electrodes on a render or a cap | `neuro.electrodes(ax, xy, names, colors=..., signs=...)` (on `idf.image`, `xy` in the file's pixels) |
   | labels with leaders on a brain | `neuro.callouts(fig, neuro.project(ax3d, points), labels)` |

   A 3D axes draws in a square: a fitted surface makes its axes the square around the box you
   gave it and fills the box, so neighbouring views may overlap their (invisible) squares. Place
   surfaces with `idf.axes_mm` on a `layout=None` panel: a constrained layout moves an axes after
   the surface was fitted to it.

4. **Be deterministic.** Seed every random generator; do not print timestamps into the
   figure; read inputs from files, not from the network. Keep to the bundled font (the
   default) or one that ships with matplotlib (DejaVu Sans Mono, say); any other font is
   reported as a warning, because the panel may lay out differently on another machine —
   `sans-serif` too, when a style's `font.sans-serif` list resolves it to a system font.

5. **Save once.** `idf.save(p)` names every part, applies `style.json`, and writes
   `panel.svg` + `manifest.json` for each panel. Under `idofig build` it writes to a private
   directory that is published only if the run succeeds; run directly (`python
   figures/fig-2/make.py`) it publishes in place and recomposes `figure.svg`. A notebook
   that saves the same figure again keeps each style override set on it: after deleting an
   entry from `style.json`, re-run the cell that draws the panel, not only the save.

6. **Heavy work goes elsewhere.** If computing the data takes more than a few seconds,
   write it to `results/` in an analysis script and let the producer only read and plot.
   Mark genuinely slow producers `"cost": "expensive"`.

## Build for the canvas

A canvas (SUNA's style popup, an agent's `style.json` write) refines a panel through its parts: it
recolours a *series*, picks a *colormap* on the artist that maps the data, and moves a *named axes*
with everything on it. What the script draws decides what can be refined; build it so. The bundled
templates (`idofig add-panel --template bar|line|scatter|heatmap|mesh|topomap|blank`) follow every
rule below: start from one. The producer is named after the panel (`figures/<fig>/<panel>.py`, producer id
`<panel>`); `--producer make` names it (`figures/<fig>/make.py`, idofig ≥ 0.30), and a second
`idofig add-panel <fig> <panel2> --producer make` makes that script draw the new panel too (add its
`idf.panels("<panel>", "<panel2>")` name in the script). `--script figures/<fig>/make.py` does the same for a
script you wrote.

1. **One artist per series or group.** One call draws a whole series, with arrays; never a loop of
   single marks (each becomes a positional `main.patch7` that no one can recolour as a whole).

   ```python
   ax.bar(groups, means, color="#0072B2", label="control")     # not: for g, m in …: ax.bar(g, m)
   ax.scatter(x, y, s=8, color="#D55E00", label="treated")      # one PathCollection, not 68 scatters
   ax.broken_barh(spans, (y0, h), color="#999999", label="N2") # one collection per sleep stage
   ax.hist(values, bins=20, color="#0072B2", label="control")  # its bars are one series, main.series.control
   ```

   A boxplot or a violinplot draws many artists no label reaches (`boxplot(label=)` labels its boxes
   only). Give each a gid with one prefix, and restyle them together by the pattern:

   ```python
   bp = ax.boxplot([ctrl, treated])                  # or ax.violinplot(...)
   for key, arts in bp.items():
       for i, a in enumerate(arts if isinstance(arts, list) else [arts]):
           a.set_gid(f"ctrl-{key}-{i}")              # style.json: "ctrl-*", "ctrl-medians-*"
   ```

   A gid names its part for the whole panel: give each axes' plot its own prefix.

   An errorbar series (`ax.errorbar(…, label="m")`: a line, its caps and its bars, the group
   `main.series.m` of kind `mixed`) and the error bars of a bar series (`ax.bar(…, yerr=…, label="dose")`:
   the group `main.series.dose.errorbar`, idofig ≥ 0.30) are each recoloured as one, on that group —
   `color`, `alpha`, `visible`; the caps' marker edges follow. Give every artist that draws an explicit
   `color=` (and errorbars an explicit `ecolor=` when they differ from the bars): a helper artist made with
   matplotlib's default (a cap, a mask marker, an `axhline`) is drawn in the colour cycle's next colour, which
   then shows as a data colour in an editor. A line drawn as markers only keeps a `color` no pixel shows; the
   manifest lists it under `undrawn` and an editor leaves it out (≥ 0.30).

2. **A colour is one value per artist, or data through `cmap` + `norm`.** Never per-mark RGBA arrays,
   never `imshow` of colours you mapped yourself:

   ```python
   ax.scatter(x, y, c=values, cmap="viridis", norm=Normalize(0, 1), label="trials")
   im = ax.imshow(field, cmap="magma", vmin=0, vmax=3, label="field")   # not imshow(cmap(field))
   ```

3. **A colorbar comes from the drawn mappable**, so a colormap change reaches both:
   `idf.colorbar(im, name="field", ax=ax)` — never `fig.colorbar(ScalarMappable(norm, cmap))`.

4. **A legend comes from labelled series** (its keys are not parts: restyle the series and the key follows;
   the legend's own part takes its box, its font and its place — `loc`, `fontsize`, `frameon`, `ncols`,
   `order`, `dx_mm`/`dy_mm` — and its entries' texts are `<legend>.<label>`): `label=` on each artist and `ax.legend()` with no handles.
   No proxy `Patch`/`Line2D`, no handle tuples (`HandlerTuple`): such a key follows no series, so a
   recolour leaves it behind. One artist per group (rule 1) is what makes one key per group. Handles
   that are drawn series are fine: `ax.legend(handles=[a, b])` with `a` and `b` returned by the plot
   calls is how one legend lists series from twin axes (`a, = ax.plot(…, label="power")`,
   `b, = ax.twinx().plot(…, label="phase")`), and each key follows its series. Only a handle the
   script made and never drew, or a tuple of handles, is the fault.

5. **What moves together lives on one named axes.** A hand-drawn key, a scale bar or a schematic gets
   its own axes, so it moves, scales and hides as one part:

   ```python
   key = idf.name(idf.axes_mm(fig, 60, 4, 18, 10), "key")
   key.axis("off")
   ```

6. **A colour-mapped surface that must stay editable is drawn from its values**: `neuro.surface` or
   `idf.mesh(..., scalars=, cmap=)` keeps the colormap a part's property, and its colorbar
   (`idf.colorbar(<that part>)`) follows it. `idf.image` places a render made elsewhere with its own
   pixels: right for a photograph, a micrograph or a render whose colours are settled, and then it has
   no colorbar of its own to keep in step — its colours cannot follow a colormap change.

7. **Never draw a panel letter.** Letters are figure.json's (`letter`, `letters`, `letter_offset_mm`),
   drawn when the figure is composed.

8. **After the first build, read the editability advisory** (`idofig status` sums it per panel;
   `idofig check` lists each finding with its fix; an app shows the status's `advisory`) **and fix it
   in the script before refining.** It reads the manifest and finds only what the manifest states
   exactly: data named by drawing order, one collection carrying per-mark colours, a colorbar following
   nothing, legend keys from proxies, an RGB picture with only a colorbar that follows nothing (SPEC.md, *Checks*). It is
   advisory: a build and `check` still pass.

## Verify

```sh
idofig build fig-2          # runs what is stale, recomposes figure.svg
idofig status               # fresh / stale (and why) / failed
idofig parts fig-2 dose     # the names a canvas or a style.json can address
idofig check                # reproducible byte for byte, within the journal's rules
```

## Refining without touching code

`style.json` beside a panel holds overrides by part name. People write it from the canvas;
agents may write it with `idofig style fig-2 dose main.xlabel fontsize=8`. Overrides
survive new data. A label or legend that sits in the wrong place is moved there too
(`dx_mm=1.5 dy_mm=-0.5`), and a panel letter by `letter_offset_mm` in figure.json (written
by hand, with `"schema": 3`, which an idofig older than 0.3 refuses rather than misdraw) — no
code change, and the move survives a re-run. To fold a look override (`fontsize`, `color`,
…) into the script instead, edit the script, delete the entries, rebuild, and confirm the
panel.svg bytes did not change. Moves stay where they are: idofig applies `dx_mm`/`dy_mm`
after the layout is frozen, which a script cannot (the same move made in the script is
absorbed by the constrained layout, and the bytes change), and a letter is drawn when the
figure is composed, never by the script.

## Building a figure that stays editable

A figure stays editable when every later adjustment can be written as a small named delta in
a plain file, not as a change to the script. Build it so:

1. **One directory per figure.** `figures/<id>/` holds figure.json, its producer scripts and
   `panels/<panel>/`. Data comes from `results/` (declared in `inputs`), never computed here.
2. **Draw each panel at its printed size.** `idf.panels(...)` makes the figure the size of its
   `place`; never set `figsize`, never `savefig`, never scale fonts to fit.
3. **Name everything a person might want to refine.** `idf.name(ax, "dose")` for every axes
   (a group of axes shares a dotted prefix: `row1.brain.view0` … `view3`, so `row1.brain.*`
   addresses them all), `label=` on every series, `gid=` on free text and anything else, and
   `idf.colorbar(..., name=)`. Unnamed parts get positional names that break when the drawing
   changes. How to draw so each of these is one refinable part: *Build for the canvas*.
4. **Prefer `layout="constrained"`** (the default) when the spacing between axes should stay
   adjustable: style.json `layout` spaces it in mm. Use `layout=None` with `idf.axes_mm` when
   the geometry must be exact (image montages, aligned rows); those axes are still movable
   by name.
5. **Keep geometry in named constants** at the top of the script (`BAR_X`, `ROW_PITCH`), so a
   settled refinement can be folded in later by changing one number.

### The refinement ladder

Take the first rung that does the job; each lives in a file the build applies, and each
survives new data:

| rung | where | for |
|---|---|---|
| 1. restyle, nudge or turn a part | `style.json` `fontsize`, `color`, … ; `dx_mm`/`dy_mm` on a text or legend; `rotation` on a text, `rotate` on a legend; `elev`/`azim`/`roll`/`zoom`/`proj` on a 3D axes; `vertices` on a line (0.15) | a label, a title, a legend in the wrong place or at the wrong angle; a mesh seen from the wrong side; a leader line's end off its target |
| 2. space the axes | `style.json` `layout` (`hspace_mm`, `wspace_mm`, `pad_mm`) | gaps in a constrained panel |
| 3. crop the empty margin | `style.json` `trim` / `trim_mm` | white space around the ink |
| 4. move, scale or turn an axes or a group of axes | `style.json` `dx_mm`/`dy_mm`, `scale`, `rotate` on its name or a pattern (`*.regions`) | rearranging within a panel, closing a gap in a `layout=None` panel, a montage drawn a little too large or at a tilt |
| 5. place the panels | `figure.json` `panels[].place`, `letter_offset_mm`, `annotations` | the composition |
| 6. split a panel | two panels in figure.json, each drawn by the producer | parts that should move independently of everything |
| 6b. drop, move or copy a panel | `panel.remove` (its producer keeps drawing it, `unplaced`), `idofig transfer` (0.16; SPEC *Moving and copying panels*) | a panel that belongs in another figure, or a second variant of one |
| 7. bake it into the script | change the script's constants, delete the style.json entries, rebuild, compare panel.svg | a refinement that is settled for good (optional; a person or an agent does it, never an application) |

### Never

* edit panel.svg, manifest.json, figure.svg or figure.lock.json (they are built);
* rewrite a script to apply a refinement a file can hold (an application never edits a script);
* resize a panel's figure in the script, call `tight_layout()` or `savefig()`;
* store a derived number (a panel's fitted size, a figure number) anywhere;
* let a part's name depend on drawing order when a label, a text or a gid can name it.
