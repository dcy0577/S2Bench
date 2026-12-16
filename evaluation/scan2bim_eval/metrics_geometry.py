"""Point-to-surface distances, scan coverage and surface sampling utilities."""
import numpy as np
from scipy.spatial import cKDTree

from .mesh import sample_surface
from .raycast import MeshSet


def stats(d):
    d = np.asarray(d, dtype=np.float64)
    if not len(d):
        return {"n": 0, "mean": None, "median": None, "rms": None, "p95": None, "max": None}
    return {"n": int(len(d)), "mean": float(d.mean()), "median": float(np.median(d)),
            "rms": float(np.sqrt(np.mean(d * d))), "p95": float(np.percentile(d, 95)), "max": float(d.max())}


def prf(d_ref, d_model, thresholds):
    """P/R/F1@t of two surfaces (recall: reference side within t, precision: model side within t); used for the
    model surface vs a reference model's surface, never vs the cloud."""
    out = {}
    for t in thresholds:
        r = float((d_ref <= t).mean()) if len(d_ref) else None
        p = float((d_model <= t).mean()) if len(d_model) else None
        f = (2 * p * r / (p + r) if p is not None and r is not None and p + r > 0 else
             (0.0 if p is not None and r is not None else None))
        out["%g" % t] = {"precision": p, "recall": r, "f1": f}
    return out


def recall(d_cloud, thresholds):
    return {"%g" % t: (float((d_cloud <= t).mean()) if len(d_cloud) else None) for t in thresholds}


def chamfer(d_a, d_b):
    if not len(d_a) or not len(d_b):
        return None, None
    return (float(0.5 * (d_a.mean() + d_b.mean())), float(0.5 * (np.mean(d_a ** 2) + np.mean(d_b ** 2))))


class Samples:
    """Area-uniform surface samples of every component (one draw, shared by the component metrics), with the
    nearest cloud point of each sample (nn, -1 = none) and its distance (d_pt)."""

    def __init__(self, comps, spacing, max_samples, rng):
        """The configured spacing holds unless the model is too large (then it grows to fit max_samples)."""
        area = sum(float(c.report["area_m2"]) for c in comps)
        eff = spacing
        if area / (spacing * spacing) > max_samples:
            eff = float(np.sqrt(area / max_samples))
        P, O = [], []
        for i, c in enumerate(comps):
            p, _, _ = sample_surface(c.V, c.Fe, eff, rng)
            P.append(p); O.append(np.full(len(p), i, dtype=np.int64))
        self.P = np.concatenate(P) if P else np.zeros((0, 3))
        self.owner = np.concatenate(O) if O else np.zeros(0, dtype=np.int64)
        self.spacing = eff
        self.requested_spacing = spacing
        self.area = area
        self.nn = np.full(len(self.P), -1, dtype=np.int64)
        self.d_pt = np.full(len(self.P), np.inf)

    def locate(self, xyz):
        if len(self.P) and len(xyz):
            tree = cKDTree(xyz, balanced_tree=False, compact_nodes=False)
            self.d_pt, self.nn = tree.query(self.P, workers=-1)


def block(xyz, comps, cloud_sel, origin):
    """Cloud -> model distances of the selected cloud points (owner = nearest component)."""
    ms = MeshSet([(c.V, c.Fe) for c in comps], origin)
    d_c2m, own = ms.closest(xyz[cloud_sel])
    return {"d_c2m": d_c2m, "own": own, "cloud_idx": np.flatnonzero(cloud_sel)}


def imf(d):
    """Inliers of Model Fidelity (AstraLOD3, arXiv 2609.28061, eq. 9-11; LOD3 [33] there): mean cloud -> model
    distance over the points closer than mean + std of all distances. One-sided like completeness, but the tail (often
    unmodelled parts) is dropped, so it rewards a close fit of what was modelled; reported for comparison only."""
    d = np.asarray(d, dtype=np.float64)
    d = d[np.isfinite(d)]
    if not len(d):
        return {"value": None, "inlier_threshold": None, "inlier_share": None}
    thr = float(d.mean() + d.std())
    inl = d < thr
    return {"value": float(d[inl].mean()) if inl.any() else None, "inlier_threshold": thr,
            "inlier_share": float(inl.mean())}


def summarize_block(b, thresholds, holdout=None):
    d_c = b["d_c2m"]
    out = {"points": int(len(d_c)), "completeness": stats(d_c), "recall": recall(d_c, thresholds), "imf": imf(d_c)}
    if holdout is not None:
        h = holdout[b["cloud_idx"]]
        out["holdout"] = {"points": int(h.sum()), "completeness": stats(d_c[h]), "recall": recall(d_c[h], thresholds),
                          "imf": imf(d_c[h])}
    return out


def per_class(scene, comps, blk, cfg, origin):
    """Per scored class: completeness of its points to any component and to the components predicted as that class
    (inf = no such component; `unmatched` counts those points), with recall@t."""
    th = cfg["thresholds_m"]
    gt = scene.gt_cls[blk["cloud_idx"]]
    pred = np.array([scene.vocab.names.index(c.cls) if c.cls in scene.vocab else -1 for c in comps])
    out = {}
    for name in scene.scored:
        k = scene.vocab.names.index(name)
        pm = gt == k
        cm = pred == k
        pts_c = scene.xyz[blk["cloud_idx"][pm]]
        if cm.any() and len(pts_c):
            d_c, _ = MeshSet([(comps[i].V, comps[i].Fe) for i in np.flatnonzero(cm)], origin).closest(pts_c)
        else:
            d_c = np.full(len(pts_c), np.inf)
        out[name] = {"points": int(pm.sum()), "components": int(cm.sum()),
                     "completeness_any": stats(blk["d_c2m"][pm]), "recall_any": recall(blk["d_c2m"][pm], th),
                     "completeness_same_class": dict(stats(d_c[np.isfinite(d_c)]),
                                                     unmatched=int((~np.isfinite(d_c)).sum())),
                     "recall_same_class": recall(d_c, th)}
    return out
