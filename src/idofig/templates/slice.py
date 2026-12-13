"""Panel {{panel}} of {{figure}}: <say in one sentence what this panel shows>.

An MRI slice drawn by idofig.neuro (pip install "idofig[mri]"): an anatomy in grey, an overlay
through a colormap, a region's outline and a crosshair at its centre. Its parts are main.anatomy,
main.overlay (recolour it with a cmap; the colorbar follows), main.roi and main.crosshair.*.
The example volumes are made here: replace them with your files (paths nibabel reads, listed
under the producer's "inputs" in figure.json).

Build:  idofig build {{figure}}        (or run this file directly: python {{script}})
"""

import nibabel as nib
import numpy as np

import idofig as idf
from idofig import neuro

# example volumes, 2 mm voxels centred on the origin: replace with nib.load("data/T1.nii.gz") and your maps
grid = np.mgrid[-40:40, -48:48, -36:36].astype(float) * 2
affine = np.diag([2.0, 2.0, 2.0, 1.0])
affine[:3, 3] = [-80, -96, -72]
head = np.exp(-((grid[0] / 70) ** 2 + (grid[1] / 85) ** 2 + (grid[2] / 65) ** 2) * 3)
anatomy = nib.Nifti1Image(head.astype(np.float32), affine)
field = nib.Nifti1Image((head * np.sin(grid[0] / 15)).astype(np.float32), affine)
roi = nib.Nifti1Image(((grid[0] - 20) ** 2 + grid[1] ** 2 + grid[2] ** 2 < 15 ** 2).astype(np.uint8), affine)

p = idf.panels("{{panel}}", layout=None)
fig = p["{{panel}}"]
w, h = fig.get_figwidth() * 25.4, fig.get_figheight() * 25.4  # mm
size = min(w - 10, h) - 2
ax = idf.name(idf.axes_mm(fig, 1, (h - size) / 2, size, size), "main")
target = neuro.centroid(roi)
im = neuro.volume_slice(ax, anatomy, axis="z", at=float(target[2]), overlay=field, threshold=0.05, roi=roi,
                        crosshair=target)
idf.colorbar(im, name="value", cax=idf.axes_mm(fig, size + 4, h / 2 - size / 3, 1.5, 2 * size / 3))

idf.save(p)
