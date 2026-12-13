"""Panel {{panel}} of {{figure}}: <say in one sentence what this panel shows>.

A cortical surface drawn by idofig.neuro (pip install "idofig[mri]"): {{mesh}} (a FreeSurfer
surface such as lh.inflated, or a GIFTI .surf.gii; listed under the producer's "inputs").
Its parts are main.mesh.<hemisphere> (recolour it with a cmap; the colorbar follows) and cbar.value.
Its view starts lateral; turn it with elev/azim on main in style.json, never here.

Build:  idofig build {{figure}}        (or run this file directly: python {{script}})
"""

import idofig as idf
from idofig import neuro

SURFACE = "{{mesh}}"
HEMI = "right" if SURFACE.rsplit("/", 1)[-1].startswith("rh.") else "left"  # which side a lateral view looks at

p = idf.panels("{{panel}}", layout=None)
fig = p["{{panel}}"]
w, h = fig.get_figwidth() * 25.4, fig.get_figheight() * 25.4  # mm
size = min(w - 10, h) - 2
ax = idf.name(idf.axes_mm(fig, 1, (h - size) / 2, size, size, projection="3d"), "main")

verts, _ = neuro.read_surface(SURFACE)
values = verts[:, 1] - verts[:, 1].mean()  # example values, one per vertex: replace with your own map
m = neuro.surface(ax, SURFACE, values, hemi=HEMI, cmap="RdBu_r", view="lateral")
idf.colorbar(m, name="value", cax=idf.axes_mm(fig, size + 4, h / 2 - size / 3, 1.5, 2 * size / 3))

idf.save(p)
