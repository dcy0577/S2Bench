"""Point-level semantics: model classes transferred back to the cloud.

A cloud point takes, in this order: the component whose surface is nearest, if within surface_tol_m (on it);
the smallest closed component that contains it, if within 2 x assign_max_m of its surface (a point inside a
too-thick wall or column belongs to it even if a floor surface is a few cm away); the nearest component within
assign_max_m; otherwise it stays unassigned. The component's class becomes the point's prediction (unclassified
components predict nothing). Points whose label is an annotation state (label_map null) or an ignored class are
excluded. Points of classes that are neither scored nor ignored (e.g. floor in a mode that scores walls and doors)
count only as false positives of the scored class they are given; OA and the unassigned / unclassified shares are
taken over points of scored classes, like mAcc and the "modeled" geometry block.
"""
import numpy as np

from .raycast import MeshSet

UNASSIGNED, UNCLASSIFIED = "(unassigned)", "(unclassified)"


def transfer(scene, comps, d_c2m, own, cfg, origin):
    """Component index per cloud point (-1 = none) and how the assignment was made (d_c2m/own: nearest component
    surface per point)."""
    comp = np.where(d_c2m <= cfg["surface_tol_m"], own, -1).astype(np.int64)
    far = np.flatnonzero(comp < 0)
    closed = np.flatnonzero([c.report["closed"] for c in comps])
    n_inside = 0
    if len(far) and len(closed):
        ms = MeshSet([(comps[i].V, comps[i].Fe) for i in closed], origin, ids=closed, shells=True)
        pi, ci = ms.containing(scene.xyz[far], max_dist=2 * cfg["assign_max_m"])
        # containment counts only near the containing solid's surface (2 x assign_max_m): a too-thick element
        # keeps its points, a crude box drawn around everything does not
        if len(pi):
            near = np.zeros(len(pi), dtype=bool)
            order = np.argsort(ci, kind="stable")
            for grp in np.split(order, np.flatnonzero(np.diff(ci[order])) + 1):
                c = ci[grp[0]]
                d, _ = MeshSet([(comps[c].V, comps[c].Fe)], origin).closest(scene.xyz[far[pi[grp]]])
                near[grp[d <= 2 * cfg["assign_max_m"]]] = True
            pi, ci = pi[near], ci[near]
        if len(pi):
            vol = np.array([abs(c.report["volume_m3"]) for c in comps])
            order = np.lexsort((vol[ci], pi))        # per point: smallest volume first
            pi, ci = pi[order], ci[order]
            first = np.r_[True, pi[1:] != pi[:-1]]
            comp[far[pi[first]]] = ci[first]
            n_inside = int(first.sum())
    rest = (comp < 0) & (d_c2m <= cfg["assign_max_m"])
    comp[rest] = own[rest]
    how = {"on_surface": int((d_c2m <= cfg["surface_tol_m"]).sum()), "by_containment": n_inside,
           "near_surface": int(rest.sum()), "unassigned": int((comp < 0).sum())}
    if len(far) and len(closed) and ms.approximated:
        how["inside_test_approximated"] = [comps[i].id for i in ms.approximated]
    return comp, how


def semantic(scene, comps, comp_of_point):
    names = scene.vocab.names
    K = len(names)
    ccls = np.array([names.index(c.cls) if c.cls in scene.vocab else K + 1 for c in comps] + [K], dtype=np.int64)
    pred = ccls[comp_of_point]                 # comp -1 -> last entry = K (unassigned)
    valid = scene.valid
    out = {"mode": scene.mode, "scored_classes": list(scene.scored),
           "all": _scores(scene, scene.gt_cls[valid].astype(np.int64), pred[valid], K)}
    if scene.holdout is not None:
        h = valid & scene.holdout
        out["holdout"] = _scores(scene, scene.gt_cls[h].astype(np.int64), pred[h], K)
    return out, pred


def _scores(scene, gt, pred, K):
    names = scene.vocab.names
    cm = np.bincount(gt * (K + 2) + pred, minlength=K * (K + 2)).reshape(K, K + 2)
    sk = [names.index(c) for c in scene.scored]
    total = int(cm[sk].sum())                  # points of scored classes (OA and share denominators)
    iou, acc, prec = {}, {}, {}
    for name in scene.scored:
        k = names.index(name)
        tp = int(cm[k, k])
        fn = int(cm[k].sum()) - tp
        fp = int(cm[:, k].sum()) - tp
        if tp + fp + fn == 0:
            continue                       # class neither present nor predicted: not part of the mean
        iou[name] = tp / (tp + fp + fn)
        if tp + fn:
            acc[name] = tp / (tp + fn)     # per-class accuracy = point recall of the class
        prec[name] = tp / (tp + fp) if tp + fp else None
    cols = names + [UNASSIGNED, UNCLASSIFIED]
    conf = {names[r]: {cols[c]: int(cm[r, c]) for c in np.flatnonzero(cm[r])} for r in range(K) if cm[r].any()}
    return {"points": total, "points_unscored_classes": int(cm.sum()) - total,
            "iou": iou, "acc": acc, "precision": prec,
            "miou": float(np.mean(list(iou.values()))) if iou else None,
            "macc": float(np.mean(list(acc.values()))) if acc else None,
            "oa": float(cm[sk, sk].sum() / total) if total else None,
            "unassigned_share": float(cm[sk, K].sum() / total) if total else None,
            "unclassified_share": float(cm[sk, K + 1].sum() / total) if total else None,
            "confusion": conf}
