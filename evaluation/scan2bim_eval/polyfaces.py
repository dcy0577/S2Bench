"""Planar polygon faces from a triangle mesh, for IfcPolygonalFaceSet bodies (ifc_export).

Edge-adjacent, consistently oriented, coplanar triangles merge into one face (outer loop plus holes). The faces cover
exactly the input triangles with the input vertices, so the surface is unchanged; only the face partition, i.e. the
edges a viewer draws, changes: a box gets its six faces back instead of twelve triangles.
"""
import numpy as np

from .mesh import tri_areas_normals

PLANE_TOL_M = 1e-5                          # vertex-to-plane distance within one face (OBJ coordinates: 1e-6 m)
COS_MAX_ANGLE = float(np.cos(np.radians(1.0)))
AREA_RTOL = 1e-6


def _labels(V, F, N, tol):
    """Face label per triangle: connected components over edges used by exactly two triangles in opposite
    directions whose normals agree within 1 degree and whose four vertices are coplanar within tol (height of their
    tetrahedron over its largest face: extrapolating one sliver triangle's plane would exaggerate rounding)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    m = len(F)
    d = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    opp = np.concatenate([F[:, 2], F[:, 0], F[:, 1]])
    tri = np.tile(np.arange(m), 3)
    _, inv, cnt = np.unique(np.sort(d, axis=1), axis=0, return_inverse=True, return_counts=True)
    inv = inv.reshape(-1)
    two = np.flatnonzero(cnt[inv] == 2)
    if not len(two):
        return np.arange(m)
    i, j = two[np.argsort(inv[two], kind="stable")].reshape(-1, 2).T
    ti, tj = tri[i], tri[j]
    ok = (d[i, 0] == d[j, 1]) & (d[i, 1] == d[j, 0]) & ((N[ti] * N[tj]).sum(1) >= COS_MAX_ANGLE)
    a, b, p, q = V[d[i, 0]], V[d[i, 1]], V[opp[i]], V[opp[j]]
    vol6 = np.abs(np.einsum("ij,ij->i", b - a, np.cross(p - a, q - a)))
    face2 = np.max([np.linalg.norm(np.cross(x, y), axis=1) for x, y in
                    ((b - a, p - a), (b - a, q - a), (p - a, q - a), (p - b, q - b))], axis=0)
    ok &= vol6 <= tol * face2
    A = coo_matrix((np.ones(int(ok.sum())), (ti[ok], tj[ok])), shape=(m, m))
    return connected_components(A, directed=False)[1]


def _region(V, F, T, area, N, tol):
    """(outer, holes) of the planar region made of triangles T, or None if it is not one face: not planar within
    tol, a vertex where the boundary touches itself, or loops that do not tile the triangles' area."""
    n = (N[T] * area[T, None]).sum(0)
    n /= np.linalg.norm(n)
    vs = np.unique(F[T])
    c = V[vs].mean(0)
    if np.abs((V[vs] - c) @ n).max() > tol:
        return None
    E = np.concatenate([F[T][:, [0, 1]], F[T][:, [1, 2]], F[T][:, [2, 0]]])
    nv = int(vs.max()) + 1
    key, rev = E[:, 0] * nv + E[:, 1], E[:, 1] * nv + E[:, 0]
    if len(np.unique(key)) != len(key):
        return None
    B = E[~np.isin(rev, key)]
    if len(np.unique(B[:, 0])) != len(B):
        return None
    nxt = dict(zip(B[:, 0].tolist(), B[:, 1].tolist()))
    e1 = np.cross(n, [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0])
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(n, e1)
    loops, seen = [], set()
    for s in B[:, 0].tolist():
        if s in seen:
            continue
        loop, v = [], s
        while v is not None and v not in seen:
            seen.add(v)
            loop.append(v)
            v = nxt.get(v)
        if v != s:
            return None
        P = (V[loop] - c) @ np.stack([e1, e2], 1)
        a = 0.5 * float(np.dot(P[:, 0], np.roll(P[:, 1], -1)) - np.dot(np.roll(P[:, 0], -1), P[:, 1]))
        loops.append((a, loop))
    outer = [lp for a, lp in loops if a > 0]
    if len(outer) != 1:
        return None
    Q = (V[F[T]] - c) @ np.stack([e1, e2], 1)
    tri_a = 0.5 * ((Q[:, 1, 0] - Q[:, 0, 0]) * (Q[:, 2, 1] - Q[:, 0, 1])
                   - (Q[:, 2, 0] - Q[:, 0, 0]) * (Q[:, 1, 1] - Q[:, 0, 1]))
    net = sum(a for a, _ in loops)
    if (tri_a <= 0).any() or abs(net - tri_a.sum()) > AREA_RTOL * tri_a.sum():
        return None
    return outer[0], [lp for a, lp in loops if a <= 0]


def planar_faces(V, F, tol=PLANE_TOL_M, max_ratio=None):
    """Faces [(outer, holes)] covering the triangles F (0-based indices into V): outer = vertex indices
    counter-clockwise seen from the triangles' normal side, holes = loops in the opposite direction. Triangles that
    merge with nothing, and regions that are not one planar face, stay triangles. max_ratio: return None when the
    merge would keep more than this share of the triangle count (nothing worth a polygon face set)."""
    V = np.asarray(V, dtype=np.float64)
    F = np.asarray(F, dtype=np.int64).reshape(-1, 3)
    if not len(F):
        return []
    area, N = tri_areas_normals(V, F)
    lab = _labels(V, F, N, tol)
    if max_ratio is not None and lab.max() + 1 > max_ratio * len(F):
        return None
    order = np.argsort(lab, kind="stable")
    groups = np.split(order, np.flatnonzero(np.diff(lab[order])) + 1)
    faces = []
    for T in sorted(groups, key=lambda g: int(g[0])):
        face = _region(V, F, T, area, N, tol) if len(T) > 1 else None
        if face is None:
            faces += [(F[t].tolist(), []) for t in T]
        else:
            faces.append(face)
    return faces
