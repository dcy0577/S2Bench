"""Prepare the evaluation surface for point distances and label transfer."""
import numpy as np

from .mesh import clean, mesh_report, orient_outward, remove_internal_faces
from .solid_validity import solid_report


def _prepare(comps):
    """mesh_report of the submitted mesh, then evaluation faces Fe: cleaned (non-finite / degenerate triangles and
    unused vertices dropped, coincident opposite faces between shells removed) and, for closed components, every
    incorrectly oriented shells flipped outward for the distance calculation. Valid
    inward cavity shells keep their submitted orientation. Solid validity is
    checked on original faces before any evaluation-only repairs."""
    for c in comps:
        c.report = mesh_report(c.V, c.F)
        c.solid_report = solid_report(c.V, c.F)
        V, F, _ = clean(c.V, c.F)
        used, inv = np.unique(F, return_inverse=True)
        V, F = V[used], inv.reshape(-1, 3)
        F = remove_internal_faces(V, F)
        if (c.report["closed"] and c.report["inside_out_shells"]
                and c.solid_report["valid_solid"] is not True):
            F = orient_outward(V, F)
        c.V, c.Fe = V, F
    return comps
