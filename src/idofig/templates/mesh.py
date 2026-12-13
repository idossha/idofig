"""Panel {{panel}} of {{figure}}: <say in one sentence what this panel shows>.

Inputs: {{mesh}} (listed under the producer's "inputs" in figure.json, so editing it makes the
panel stale). The view (elev, azim, roll, zoom, proj) is set on main in style.json, not here.
Its colours come from its values: recolour it with a cmap on main.mesh.<name>; its colorbar follows.

Build:  idofig build {{figure}}        (or run this file directly: python {{script}})
"""

import idofig as idf
from idofig.meshes import read_mesh

MESH = "{{mesh}}"

p = idf.panels("{{panel}}")
ax = p["{{panel}}"].add_subplot(projection="3d")
idf.name(ax, "main")

verts, faces, _ = read_mesh(MESH)
values = verts[:, 2]  # example values, one per vertex (its height): replace with your own
m = idf.mesh(ax, MESH, scalars=values, cmap="viridis")
ax.set_axis_off()
idf.colorbar(m, name="value", ax=ax, shrink=0.6)

idf.save(p)
