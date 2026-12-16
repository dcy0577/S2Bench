"""Exact point-to-mesh queries with Open3D (Embree): closest surface point, first ray hit, inside tests.

Open3D works in float32, so every scene is shifted by a common origin (the cloud centre) first; distances are
then re-computed in float64 from the returned closest points (sub-0.1 mm at 100 m scale).
"""
import os

import numpy as np
import open3d as o3d

INVALID = o3d.t.geometry.RaycastingScene.INVALID_ID
CHUNK = 2_000_000
# fixed, non-axis-aligned directions for parity tests (axis-aligned rays graze axis-aligned BIM faces/edges)
DIRS = np.array([[0.0123, 0.0317, 1.0], [0.8137, -0.4529, 0.3647], [-0.3271, 0.8611, -0.3891]])
DIRS /= np.linalg.norm(DIRS, axis=1, keepdims=True)


def _t(a, dtype=np.float32):
    return o3d.core.Tensor(np.ascontiguousarray(a, dtype=dtype))


class MeshSet:
    """Several meshes in one ray-casting scene; query results are reported as caller-side ids."""

    def __init__(self, meshes, origin, ids=None, shells=False):
        """shells=True adds every connected shell of a mesh as its own geometry (same owner): inside tests then
        count ray parity per shell, which stays correct where shells of one component share coincident faces
        (Embree reports one hit there, which breaks parity over the whole mesh)."""
        self.origin = np.asarray(origin, dtype=np.float64)
        self.scene = o3d.t.geometry.RaycastingScene()
        gids, owners = [], []
        self.winding = []          # (owner, V, F, lo, hi): non-manifold meshes, inside test by winding number
        self.approximated = []     # owners whose winding test exceeded WINDING_MAX_WORK (ray-vote fallback)
        skip = set()
        for i, (V, F) in enumerate(meshes):
            if F is None or not len(F):
                continue
            own = i if ids is None else ids[i]
            parts = [F]
            if shells:
                parts = split_shells(V, F)
                # Proper inward cavity shells describe empty space. Whole-mesh
                # parity preserves nested voids; union-of-shell parity fills them.
                from .mesh import signed_volume
                if len(parts) > 1 and any(signed_volume(V, part) < 0 for part in parts):
                    parts = [F]
                if _needs_winding(V, F) and len(F) <= WINDING_MAX_TRIANGLES:
                    V = np.asarray(V, dtype=np.float64)
                    self.winding.append((own, V, F, V.min(0), V.max(0)))
                    parts = [F]
            for Fs in parts:
                g = self.scene.add_triangles(_t(np.asarray(V) - self.origin), _t(Fs, np.uint32))
                gids.append(g)
                owners.append(own)
                if self.winding and self.winding[-1][0] == own and self.winding[-1][2] is F:
                    skip.add(g)
        self.n = len(gids)
        self.lut = np.full((max(gids) + 1) if gids else 1, -1, dtype=np.int64)
        if gids:
            self.lut[np.array(gids)] = np.array(owners, dtype=np.int64)
        self.parity_lut = self.lut.copy()          # geometries whose inside test is ray parity
        if skip:
            self.parity_lut[np.array(sorted(skip))] = -1

    def _owner(self, gid):
        gid = gid.astype(np.int64)
        out = np.full(len(gid), -1, dtype=np.int64)
        ok = (gid != INVALID) & (gid < len(self.lut))
        out[ok] = self.lut[gid[ok]]
        return out

    def closest(self, pts, return_points=False):
        """Unsigned distance to the nearest surface (float64) and the owner id of that surface (-1 = none); optionally
        the closest points."""
        n = len(pts)
        d = np.full(n, np.inf)
        own = np.full(n, -1, dtype=np.int64)
        cps = np.full((n, 3), np.nan) if return_points else None
        if self.n and n:
            for s in range(0, n, CHUNK):
                q = np.asarray(pts[s:s + CHUNK], dtype=np.float64) - self.origin
                r = self.scene.compute_closest_points(_t(q))
                cp = r["points"].numpy().astype(np.float64)
                d[s:s + CHUNK] = np.linalg.norm(cp - q, axis=1)
                own[s:s + CHUNK] = self._owner(r["geometry_ids"].numpy())
                if return_points:
                    cps[s:s + CHUNK] = cp + self.origin
        return (d, own, cps) if return_points else (d, own)

    def first_hit(self, origins, dirs):
        """Distance along unit dirs to the first surface hit (inf = none) and its owner id."""
        n = len(origins)
        t = np.full(n, np.inf)
        own = np.full(n, -1, dtype=np.int64)
        if not self.n or not n:
            return t, own
        for s in range(0, n, CHUNK):
            o = np.asarray(origins[s:s + CHUNK], dtype=np.float64) - self.origin
            r = self.scene.cast_rays(_t(np.concatenate([o, dirs[s:s + CHUNK]], axis=1)))
            t[s:s + CHUNK] = r["t_hit"].numpy()
            own[s:s + CHUNK] = self._owner(r["geometry_ids"].numpy())
        return t, own

    def containing(self, pts, chunk=400_000, max_dist=None):
        """(point index, owner id) pairs for every mesh that contains the point: per-mesh ray parity in three
        fixed directions, majority vote (robust to overlapping solids; only meaningful for closed meshes).
        max_dist: the caller keeps only points within this distance of the containing mesh's surface; the slow
        winding-number meshes then test only those (10 M points of a scene inside a 9 k-triangle terrain's bbox
        took hours otherwise)."""
        pi_all, ow_all = [], []
        if not self.n or not len(pts):
            return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
        m = len(self.lut) + 1
        for s in range(0, len(pts), chunk):
            q = np.asarray(pts[s:s + chunk], dtype=np.float64) - self.origin
            odd = []
            for d in DIRS:
                lx = self.scene.list_intersections(_t(np.concatenate([q, np.tile(d, (len(q), 1))], axis=1)))
                rid = lx["ray_ids"].numpy().astype(np.int64)
                gid = lx["geometry_ids"].numpy().astype(np.int64)
                ok = (gid != INVALID) & (gid < len(self.lut))
                ok[ok] = self.parity_lut[gid[ok]] >= 0
                key, cnt = np.unique(rid[ok] * m + gid[ok], return_counts=True)     # parity per geometry
                odd.append(key[cnt % 2 == 1])
            key, votes = np.unique(np.concatenate(odd), return_counts=True)
            ks = key[votes >= 2]
            if len(ks):
                pk = np.unique((ks // m) * (int(self.lut.max()) + 2) + self.lut[ks % m])
                pi_all.append(pk // (int(self.lut.max()) + 2) + s)
                ow_all.append(pk % (int(self.lut.max()) + 2))
        P = np.asarray(pts, dtype=np.float64)
        for own, V, F, lo, hi in self.winding:
            cand = np.flatnonzero(((P >= lo) & (P <= hi)).all(1))
            if len(cand) and max_dist is not None:          # + 1 mm: float32 prefilter vs the caller's float64
                cand = cand[surface_distance(V, F, P[cand], self.origin) <= max_dist + 1e-3]
            if len(cand):
                inside, approx = nonmanifold_inside(V, F, P[cand], self.origin)
                if approx:
                    self.approximated.append(own)
                ins = cand[inside]
                pi_all.append(ins)
                ow_all.append(np.full(len(ins), own, dtype=np.int64))
        if not pi_all:
            return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
        pi, ow = np.concatenate(pi_all), np.concatenate(ow_all)
        if self.winding:                            # a point can come from both paths only for distinct owners
            key = np.unique(pi * (int(self.lut.max()) + 2) + ow)
            pi, ow = key // (int(self.lut.max()) + 2), key % (int(self.lut.max()) + 2)
        return pi, ow


WINDING_MAX_TRIANGLES = 20_000
WINDING_MAX_WORK = 5e8        # point x triangle pairs of one exact winding test (~20 s in threads; clash
                              # checks call it once per overlapping pair)


def _needs_winding(V, F):
    """True for closed meshes whose shells are not all closed 2-manifolds (solids sharing faces or edges with
    different triangulations): ray parity is unreliable there, the generalized winding number is not."""
    from .mesh import WELD_M, topology
    _, inv = np.unique(np.round(np.asarray(V) / WELD_M).astype(np.int64), axis=0, return_inverse=True)
    bnd, nonman, _ = topology(inv.reshape(-1)[F])
    return nonman > 0


def surface_distance(V, F, pts, origin, chunk=CHUNK):
    """Unsigned distance of every point to one mesh (float32 Embree query, enough for a prefilter)."""
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(_t(np.asarray(V, dtype=np.float64) - origin), _t(F, np.uint32))
    q = np.asarray(pts, dtype=np.float64) - origin
    return np.concatenate([scene.compute_distance(_t(q[s:s + chunk])).numpy()
                           for s in range(0, len(q), chunk)]) if len(q) else np.zeros(0)


def nonmanifold_inside(V, F, pts, origin):
    """Inside test of one non-manifold closed mesh: the exact winding number while points x triangles stays within
    WINDING_MAX_WORK. For larger inputs, use six parity rays and resolve disagreements by winding number
    when the remaining work fits the budget. Returns the inside mask and whether the approximation was used."""
    pts = np.asarray(pts, dtype=np.float64)
    if len(pts) * len(F) <= WINDING_MAX_WORK:
        return winding_inside(V, F, pts), False
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(_t(np.asarray(V, dtype=np.float64) - origin), _t(F, np.uint32))
    q = pts - origin
    votes = np.zeros(len(q), dtype=np.int64)
    for d in np.concatenate([DIRS, -DIRS]):
        for s in range(0, len(q), CHUNK):
            r = _t(np.concatenate([q[s:s + CHUNK], np.tile(d, (len(q[s:s + CHUNK]), 1))], axis=1))
            votes[s:s + CHUNK] += scene.count_intersections(r).numpy().astype(np.int64) % 2
    out = votes >= 4
    amb = np.flatnonzero((votes > 0) & (votes < 6))
    if len(amb) and len(amb) * len(F) <= WINDING_MAX_WORK:
        out[amb] = winding_inside(V, F, pts[amb])
    return out, True


def winding_inside(V, F, pts, budget=8_000_000, block=4_000):
    """Generalized winding number |w| >= 0.5 (Van Oosterom-Strackee solid angles): inside test that stays correct
    for overlapping, touching and face-sharing shells of one closed, consistently oriented component.
    O(points x triangles); blocks of points run in threads (numpy releases the GIL: ~3.5x)."""
    if len(pts) > block:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(min(16, os.cpu_count() or 1)) as ex:
            # 1 M pairs per step and thread: 16 threads at 8 M each held ~18 GB
            return np.concatenate(list(ex.map(lambda s: winding_inside(V, F, pts[s:s + block], 1_000_000, block),
                                              range(0, len(pts), block))))
    out = np.zeros(len(pts), dtype=bool)
    A, B, C = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    step = max(1, budget // max(1, len(F)))
    for s in range(0, len(pts), step):
        p = pts[s:s + step, None, :]
        a, b, c = A[None] - p, B[None] - p, C[None] - p
        la, lb, lc = (np.linalg.norm(x, axis=2) for x in (a, b, c))
        det = np.einsum("nmi,nmi->nm", a, np.cross(b, c))
        den = (la * lb * lc + np.einsum("nmi,nmi->nm", a, b) * lc + np.einsum("nmi,nmi->nm", a, c) * lb
               + np.einsum("nmi,nmi->nm", b, c) * la)
        w = (2 * np.arctan2(det, den)).sum(1) / (4 * np.pi)
        out[s:s + step] = np.abs(w) >= 0.5
    return out


def split_shells(V, F):
    """Face arrays of the connected shells of a mesh (vertices welded for connectivity)."""
    from .mesh import WELD_M, shells
    _, inv = np.unique(np.round(np.asarray(V) / WELD_M).astype(np.int64), axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    lab = shells(inv[F], int(inv.max()) + 1)
    if not len(lab) or lab.max() == 0:
        return [F]
    order = np.argsort(lab, kind="stable")
    return np.split(F[order], np.flatnonzero(np.diff(lab[order])) + 1)


class Solid:
    """Inside tests against ONE closed mesh, built once and reused: Embree occupancy for a single shell, per-shell
    parity (MeshSet.containing) when the mesh has several shells."""

    def __init__(self, V, F, origin):
        self.origin = np.asarray(origin, dtype=np.float64)
        parts = split_shells(V, F)
        self.multi = len(parts) > 1 or _needs_winding(V, F)
        self.slow = False                           # inside test by winding number (O(points x triangles))
        if self.multi:
            self.ms = MeshSet([(V, F)], origin, shells=True)
            self.slow = bool(self.ms.winding)
        else:
            self.sc = o3d.t.geometry.RaycastingScene()
            self.sc.add_triangles(_t(np.asarray(V) - self.origin), _t(F, np.uint32))

    def inside(self, pts, chunk=4_000_000):
        out = np.zeros(len(pts), dtype=bool)
        if self.multi:
            pi, _ = self.ms.containing(pts)
            out[pi] = True
            return out
        for s in range(0, len(pts), chunk):
            q = np.asarray(pts[s:s + chunk], dtype=np.float64) - self.origin
            out[s:s + chunk] = self.sc.compute_occupancy(_t(q), nsamples=3).numpy() > 0.5
        return out


def occupancy(V, F, pts, origin):
    """Inside test against ONE closed mesh (bool per point): inside any of its shells, 3-ray majority vote."""
    return Solid(V, F, origin).inside(pts)
