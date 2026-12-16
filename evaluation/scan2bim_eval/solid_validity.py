"""Validity of the submitted boundary, including intersections and nested voids.

This is deliberately separate from mesh_report(), whose inexpensive historical
topology fields are also used by exporters. No union, orientation repair or face
removal is performed before deciding validity. Correct cavity boundaries point
into the void; material islands inside cavities point outwards again.
"""
from __future__ import annotations

import numpy as np

from .mesh import clean, signed_volume, shells, topology, tri_areas_normals, weld

METHOD = "solid-validity-v2-intersections-and-cavities"


def solid_report(vertices, faces):
    V, F, dropped = clean(vertices, faces)
    used, inverse = np.unique(F, return_inverse=True)
    V, F = V[used], inverse.reshape(-1, 3)
    area = float(tri_areas_normals(V, F)[0].sum()) if len(F) else 0.0
    V, F = weld(V, F)
    boundary, nonmanifold, conflicts = topology(F)
    closed = bool(len(F) >= 4 and boundary == 0)
    report = dict(method=METHOD, valid_solid=False, status="invalid", reasons=[],
                  area_m2=area, cleaned_degenerate_faces=int(dropped),
                  closed=closed, oriented=bool(closed and conflicts == 0),
                  boundary_edges=int(boundary), nonmanifold_edges=int(nonmanifold),
                  orientation_conflicts=int(conflicts), vertex_manifold=None,
                  self_intersecting=None, intersection_checked=False,
                  containment_checked=False, shells=0, cavity_shells=0,
                  inside_out_shells=0, volume_m3=0.0)
    if not closed:
        report["reasons"].append("open_or_empty_boundary")
    if nonmanifold:
        report["reasons"].append("nonmanifold_edges")
    if conflicts:
        report["reasons"].append("inconsistent_face_orientation")
    if report["reasons"]:
        return report
    try:
        import open3d as o3d
        mesh = o3d.geometry.TriangleMesh(
            o3d.utility.Vector3dVector(np.asarray(V - V.mean(0), np.float64)),
            o3d.utility.Vector3iVector(np.asarray(F, np.int32)))
        report["vertex_manifold"] = bool(mesh.is_vertex_manifold())
        if not report["vertex_manifold"]:
            report["reasons"].append("nonmanifold_vertices")
            return report
        report["self_intersecting"] = bool(mesh.is_self_intersecting())
        report["intersection_checked"] = True
        if report["self_intersecting"]:
            report["reasons"].append("self_or_inter_shell_intersection")
            return report

        labels = shells(F, len(V))
        order = np.argsort(labels, kind="stable")
        groups = np.split(order, np.flatnonzero(np.diff(labels[order])) + 1)
        parts = [F[g] for g in groups]
        bounds = []
        samples = []
        volumes = []
        for part in parts:
            points = V[np.unique(part)]
            bounds.append((points.min(0), points.max(0)))
            samples.append(points[np.unique(np.array([0, len(points)//2, len(points)-1]))])
            # A local origin in signed_volume avoids cancellation for small shells
            # in components with distant, disconnected parts.
            _, inverse = np.unique(part, return_inverse=True)
            volumes.append(signed_volume(points, inverse.reshape(-1, 3)))
        report["shells"] = len(parts)
        depths = np.zeros(len(parts), dtype=np.int64)
        from .raycast import winding_inside
        for child, (lo, hi) in enumerate(bounds):
            for parent, (outer_lo, outer_hi) in enumerate(bounds):
                if child == parent or not (np.all(lo >= outer_lo) and np.all(hi <= outer_hi)):
                    continue
                inside = winding_inside(V, parts[parent], samples[child])
                if np.any(inside) and not np.all(inside):
                    report.update(valid_solid=None, status="unverified")
                    report["reasons"].append("inconsistent_shell_containment")
                    return report
                depths[child] += int(np.all(inside))
        report["containment_checked"] = True
        expected_sign = np.where(depths % 2 == 0, 1.0, -1.0)
        wrong = int(np.count_nonzero(np.asarray(volumes) * expected_sign <= 0))
        report.update(shell_depths=depths.tolist(), shell_volumes_m3=volumes,
                      cavity_shells=int(np.count_nonzero(depths % 2)),
                      inside_out_shells=wrong, volume_m3=float(np.sum(volumes)))
        if wrong:
            report["reasons"].append("shell_orientation_disagrees_with_nesting")
        if report["volume_m3"] <= 0:
            report["reasons"].append("nonpositive_material_volume")
        if not report["reasons"]:
            report.update(valid_solid=True, status="valid")
        return report
    except (ImportError, RuntimeError, ValueError, OverflowError) as exc:
        # An unavailable/failed check is not evidence of validity or invalidity.
        report.update(valid_solid=None, status="unverified", check_error=str(exc))
        report["reasons"].append("geometric_check_unavailable")
        return report
