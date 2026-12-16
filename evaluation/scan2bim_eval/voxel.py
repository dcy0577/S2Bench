"""Voxel occupancy of components (surface voxels plus, for closed meshes, interior voxels) and the evaluation
region (cells near cloud points), for volumetric IoU, clash volumes and class-level agreement."""
import numpy as np

from .mesh import sample_surface, tri_areas_normals
from .raycast import Solid

OFF = 1 << 20          # 21 bits per axis: cells within +-2^20 of the origin (52 km at 5 cm); keys beyond would wrap
MAX_INTERIOR_CANDIDATES = 300_000_000
MAX_SURFACE_SAMPLES = 30_000_000
# the voxel grid is shifted by a fixed fraction of a voxel so that faces at round coordinates (synthetic models,
# axis-aligned elements) do not lie on voxel boundaries, where 1e-12 m changes the occupied layer
GRID_SHIFT = np.array([0.1371, 0.2843, 0.4159])


def pack(ijk):
    ijk = np.asarray(ijk, dtype=np.int64) + OFF
    return (ijk[:, 0] << 42) | (ijk[:, 1] << 21) | ijk[:, 2]


def unpack(keys):
    keys = np.asarray(keys, dtype=np.int64)
    return np.stack([(keys >> 42) & 0x1FFFFF, (keys >> 21) & 0x1FFFFF, keys & 0x1FFFFF], axis=1) - OFF


def isin_sorted(a, sorted_b):
    if not len(sorted_b):
        return np.zeros(len(a), dtype=bool)
    i = np.minimum(np.searchsorted(sorted_b, a), len(sorted_b) - 1)
    return sorted_b[i] == a


class Region:
    """Cells of size `cell` that contain cloud points, dilated by one cell (26-neighbourhood)."""

    def __init__(self, xyz, cell):
        self.cell = float(cell)
        base = np.unique(pack(np.floor(xyz / cell)))
        ijk = unpack(base)
        off = np.array([(a, b, c) for a in (-1, 0, 1) for b in (-1, 0, 1) for c in (-1, 0, 1)])
        self.keys = np.unique(np.concatenate([pack(ijk + o) for o in off]))

        ijk = unpack(self.keys)
        self.lo, self.hi = ijk.min(0) * self.cell, (ijk.max(0) + 1) * self.cell

    def contains(self, pts):
        pts = np.asarray(pts)
        out = ((pts >= self.lo) & (pts < self.hi)).all(1)     # outside the box: never (and no wrapped keys)
        out[out] = isin_sorted(pack(np.floor(pts[out] / self.cell)), self.keys)
        return out


def _edge_points(V, F, step):
    E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    a, b = V[E[:, 0]], V[E[:, 1]]
    L = np.linalg.norm(b - a, axis=1)
    step = max(step, float(L.sum()) / MAX_SURFACE_SAMPLES)
    n = np.maximum(1, np.ceil(L / step).astype(np.int64))
    idx = np.repeat(np.arange(len(E)), n + 1)
    t = (np.arange(len(idx)) - np.repeat(np.cumsum(n + 1) - (n + 1), n + 1)) / np.repeat(n, n + 1)
    return a[idx] + t[:, None] * (b - a)[idx]


def voxelize(V, F, closed, vox, rng, origin, region=None, warns=None):
    """Sorted unique voxel keys occupied by a component: voxels touched by its surface (dense deterministic
    samples: area samples at vox/4 with a fixed seed, plus every edge at vox/4) and, for closed meshes, voxels whose
    centre is inside. Voxel of p = floor(p / vox - GRID_SHIFT). Identical geometry gives identical voxels.
    Surface samples come from the triangles near the region only; the inside test always uses the whole mesh (a
    clipped mesh is open, and rays leaving through a dropped face would flip the parity)."""
    F_all = F
    if region is not None and len(F):
        T = V[F]
        F = F[(T.min(1) <= region.hi).all(1) & (T.max(1) >= region.lo).all(1)]   # triangles near the scan only
    if not len(F):
        return np.zeros(0, dtype=np.int64)
    used, inv = np.unique(F, return_inverse=True)
    Vs, Fs = V[used], inv.reshape(-1, 3)
    step = vox / 4.0
    area = float(tri_areas_normals(Vs, Fs)[0].sum())
    if area / step ** 2 > MAX_SURFACE_SAMPLES:
        step = float(np.sqrt(area / MAX_SURFACE_SAMPLES))
        if warns is not None:
            warns.append("voxelization of a %.0f m2 component coarsened to %.3f m samples" % (area, step))
    p, _, _ = sample_surface(Vs, Fs, step, np.random.default_rng(12345))
    pts = np.concatenate([p, Vs, _edge_points(Vs, Fs, max(step, vox / 4.0))])
    ijk = np.floor(pts / vox - GRID_SHIFT)
    if region is not None:
        pts_ok = ((pts >= region.lo - vox) & (pts <= region.hi + vox)).all(1)
    else:
        pts_ok = (np.abs(ijk) < OFF - 1).all(1)
    surf = np.unique(pack(ijk[pts_ok]))
    del pts, p, ijk
    if region is not None and len(surf):
        keep = np.zeros(len(surf), dtype=bool)
        for s in range(0, len(surf), 5_000_000):
            keep[s:s + 5_000_000] = region.contains((unpack(surf[s:s + 5_000_000]) + 0.5 + GRID_SHIFT) * vox)
        surf = surf[keep]
    parts = [surf]
    if closed:
        lo_m, hi_m = V.min(0), V.max(0)
        if region is not None:                       # interior candidates only where the scan is
            lo_m, hi_m = np.maximum(lo_m, region.lo), np.minimum(hi_m, region.hi)
        if np.all(hi_m >= lo_m):
            lo = np.floor(lo_m / vox - GRID_SHIFT).astype(np.int64)
            hi = np.floor(hi_m / vox - GRID_SHIFT).astype(np.int64)
            dims = hi - lo + 1
            if int(np.prod(dims)) > MAX_INTERIOR_CANDIDATES:
                if warns is not None:
                    warns.append("component too large for interior voxelization (%d cells); surface voxels only"
                                 % int(np.prod(dims)))
            else:
                solid = Solid(V, F_all, origin)
                gi, gj = np.meshgrid(np.arange(lo[0], hi[0] + 1), np.arange(lo[1], hi[1] + 1), indexing="ij")
                gi, gj = gi.ravel(), gj.ravel()
                step = max(1, int(8_000_000 // max(1, len(gi))))
                for k0 in range(lo[2], hi[2] + 1, step):
                    ks = np.arange(k0, min(hi[2] + 1, k0 + step))
                    ijk = np.stack([np.tile(gi, len(ks)), np.tile(gj, len(ks)), np.repeat(ks, len(gi))], axis=1)
                    ctr = (ijk + 0.5 + GRID_SHIFT) * vox
                    if region is not None:
                        keep = region.contains(ctr)
                        ijk, ctr = ijk[keep], ctr[keep]
                    if len(ctr):
                        parts.append(pack(ijk[solid.inside(ctr)]))
    return np.unique(np.concatenate(parts))


def touches_region(V, F, region, rng, cap=200_000):
    """True if any part of the mesh lies in the region (vertices, edge points and surface samples at half a
    cell), decided from the geometry itself, not from metric samples."""
    if not len(F):
        return False
    T = V[F]
    F = F[(T.min(1) <= region.hi).all(1) & (T.max(1) >= region.lo).all(1)]
    if not len(F):
        return False
    used, inv = np.unique(F, return_inverse=True)
    Vs, Fs = V[used], inv.reshape(-1, 3)
    if region.contains(Vs).any():
        return True
    step = region.cell / 2
    if region.contains(_edge_points(Vs, Fs, step)).any():
        return True
    return bool(region.contains(sample_surface(Vs, Fs, step, rng, max_samples=cap)[0]).any())
