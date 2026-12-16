"""Triangle-mesh utilities: cleaning, welding, closedness, volume, area-uniform surface sampling."""
import numpy as np

WELD_M = 1e-6          # vertices closer than this (after rounding) are one vertex for topology checks
MIN_AREA_M2 = 1e-12
MAX_COORD_M = 1e8      # absurd vertices (overflow); voxel and region keys are range-checked separately (voxel.py)


def tri_areas_normals(V, F):
    a, b, c = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    cr = np.cross(b - a, c - a)
    dbl = np.linalg.norm(cr, axis=1)
    n = np.zeros_like(cr)
    ok = dbl > 0
    n[ok] = cr[ok] / dbl[ok, None]
    return 0.5 * dbl, n


def clean(V, F):
    """Drop triangles with non-finite or absurd vertices (|coordinate| >= MAX_COORD_M, e.g. Rhino's UnsetValue) and
    degenerate triangles. Returns (V, F, n_dropped)."""
    V = np.asarray(V, dtype=np.float64).reshape(-1, 3)
    F = np.asarray(F, dtype=np.int64).reshape(-1, 3)
    if not len(F):
        return V, F, 0
    finite = np.isfinite(V).all(1) & (np.abs(V) < MAX_COORD_M).all(1)
    keep = finite[F].all(1)
    F2 = F[keep]
    area, _ = tri_areas_normals(V, F2)
    F2 = F2[np.isfinite(area) & (area > MIN_AREA_M2)]
    return V, F2, int(len(F) - len(F2))


def weld(V, F, tol=WELD_M):
    """Merge vertices that coincide within tol; drop triangles that collapse. Returns (V, F)."""
    if not len(V):
        return V, F
    key = np.round(V / tol).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    F2 = inv[F]
    ok = (F2[:, 0] != F2[:, 1]) & (F2[:, 1] != F2[:, 2]) & (F2[:, 0] != F2[:, 2])
    return V[first], F2[ok]


def topology(F):
    """Edge statistics of a welded mesh: (boundary_edges, nonmanifold_edges, orientation_conflicts).
    boundary = an edge used an odd number of times; non-manifold = used more than twice (several closed shells
    touching along an edge are still watertight); orientation conflict = an edge not used equally often in both
    directions."""
    if not len(F):
        return 0, 0, 0
    d = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    fwd = d[:, 0] < d[:, 1]
    u = np.sort(d, axis=1)
    _, inv, cnt = np.unique(u, axis=0, return_inverse=True, return_counts=True)
    nf = np.bincount(inv.reshape(-1), weights=fwd, minlength=len(cnt))
    return int((cnt % 2 == 1).sum()), int((cnt > 2).sum()), int((2 * nf != cnt).sum())


def signed_volume(V, F):
    if not len(F):
        return 0.0
    a, b, c = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    o = V.mean(0)            # shift for numerical stability
    return float(np.einsum("ij,ij->i", a - o, np.cross(b - o, c - o)).sum() / 6.0)


def shells(Fw, nv):
    """Shell label per triangle of a welded mesh: triangles are connected only across edges used exactly twice,
    so solids touching at a vertex or along an edge (non-manifold) are separate shells -- needed for per-shell
    orientation and ray-parity inside tests."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    if not len(Fw):
        return np.zeros(0, dtype=np.int64)
    m = len(Fw)
    d = np.concatenate([Fw[:, [0, 1]], Fw[:, [1, 2]], Fw[:, [2, 0]]])
    tri = np.tile(np.arange(m), 3)
    _, inv, cnt = np.unique(np.sort(d, axis=1), axis=0, return_inverse=True, return_counts=True)
    inv = inv.reshape(-1)
    two = cnt[inv] == 2
    order = np.argsort(inv[two], kind="stable")
    t2 = tri[two][order].reshape(-1, 2)                     # the two triangles of every manifold edge
    A = coo_matrix((np.ones(len(t2)), (t2[:, 0], t2[:, 1])), shape=(m, m))
    _, lab = connected_components(A, directed=False)
    return np.unique(lab, return_inverse=True)[1].reshape(-1)


def _tri_volumes(V, F):
    a, b, c = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    o = V.mean(0)
    return np.einsum("ij,ij->i", a - o, np.cross(b - o, c - o)) / 6.0


def shell_volumes(V, F):
    """Signed volume per connected shell of a (welded) mesh, and the shell label per triangle."""
    if not len(F):
        return np.zeros(0), np.zeros(0, dtype=np.int64)
    lab = shells(F, len(V))
    return np.bincount(lab, weights=_tri_volumes(V, F)), lab


def mesh_report(V, F):
    """Closedness / orientation / size of one component (for checks and BIM-quality metrics). A closed component
    may consist of several shells; it is outward oriented only if every shell has a positive volume."""
    V0, F0, dropped = clean(V, F)
    used, inv = np.unique(F0, return_inverse=True)
    V0, F0 = V0[used], inv.reshape(-1, 3)
    Vw, Fw = weld(V0, F0)
    bnd, nonman, conflicts = topology(Fw)
    area = float(tri_areas_normals(V0, F0)[0].sum()) if len(F0) else 0.0
    closed = bool(len(Fw) >= 4 and bnd == 0)
    vol, neg = 0.0, 0
    n_shells = int(shells(Fw, len(Vw)).max()) + 1 if len(Fw) else 0
    if closed:
        sv, _ = shell_volumes(Vw, Fw)
        vol, neg = float(sv.sum()), int((sv < 0).sum())
    return {"triangles": int(len(F)), "degenerate": dropped, "area_m2": area, "closed": closed,
            "oriented": bool(closed and conflicts == 0), "boundary_edges": bnd, "nonmanifold_edges": nonman,
            "orientation_conflicts": conflicts, "volume_m3": vol, "shells": n_shells, "inside_out_shells": neg}


def remove_internal_faces(V, F):
    """Drop coincident triangle pairs of opposite orientation (internal faces between shells of one component, e.g.
    stacked boxes) and keep one of same-orientation duplicates; the rest is the boundary of the union."""
    if not len(F):
        return F
    _, inv = np.unique(np.round(V / WELD_M).astype(np.int64), axis=0, return_inverse=True)
    W = inv.reshape(-1)[F]
    key = np.sort(W, axis=1)
    _, grp, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    grp = grp.reshape(-1)
    if (cnt == 1).all():
        return F
    # orientation sign relative to the sorted key: even permutation of the sorted triplet = +1
    r = np.argsort(W, axis=1)
    sign = np.where(((r[:, 0] - r[:, 1]) * (r[:, 1] - r[:, 2]) * (r[:, 2] - r[:, 0])) > 0, 1, -1)
    net = np.bincount(grp, weights=sign, minlength=len(cnt))
    keep = np.ones(len(F), dtype=bool)
    for g in np.flatnonzero(cnt > 1):
        idx = np.flatnonzero(grp == g)
        keep[idx] = False
        n = int(net[g])
        if n:                                       # leftover orientation: keep one face of that sign
            keep[idx[np.flatnonzero(sign[idx] == np.sign(n))[0]]] = True
    if not keep.any():                              # a two-sided sheet: nothing is internal, keep one side
        keep[np.unique(grp, return_index=True)[1]] = True
    return F[keep]


def orient_outward(V, F):
    """Faces with every closed shell flipped to positive volume (evaluation copy; the report keeps the original)."""
    if not len(F):
        return F
    _, inv = np.unique(np.round(V / WELD_M).astype(np.int64), axis=0, return_inverse=True)
    lab = shells(inv.reshape(-1)[F], int(inv.max()) + 1)
    sv = np.bincount(lab, weights=_tri_volumes(V, F))
    F = F.copy()
    m = sv[lab] < 0
    F[m] = F[m][:, [0, 2, 1]]
    return F


def sample_surface(V, F, spacing, rng, max_samples=None):
    """Area-uniform samples with density 1/spacing^2 (systematic sampling along the cumulative area, uniform
    position inside each triangle). Returns (points, normals, triangle index)."""
    if not len(F):
        return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, dtype=np.int64)
    area, nrm = tri_areas_normals(V, F)
    total = float(area.sum())
    step = spacing * spacing
    n = int(np.floor(total / step + rng.random()))
    if max_samples is not None and n > max_samples:
        n = int(max_samples)
        step = total / n
    if n == 0:
        return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, dtype=np.int64)
    pos = (np.arange(n) + rng.random()) * (total / n)
    cum = np.cumsum(area)
    tri = np.minimum(np.searchsorted(cum, pos, side="right"), len(F) - 1)
    u = rng.random((n, 2))
    flip = u.sum(1) > 1
    u[flip] = 1 - u[flip]
    a, b, c = V[F[tri, 0]], V[F[tri, 1]], V[F[tri, 2]]
    p = a + u[:, :1] * (b - a) + u[:, 1:] * (c - a)
    return p, nrm[tri], tri
