"""Area-weighted reference surface agreement in the shared task region."""
import hashlib
import math
from collections import defaultdict

import numpy as np

THRESHOLDS = (0.015, 0.05, 0.10, 0.20, 0.40)
SPACING = 0.02
MAX_SAMPLES = 2_000_000
MIN_CLASS_SAMPLES = 64
PAD = 0.5
CELL = 0.5

def prf(precision_hits, prediction_count, recall_hits, reference_count):
    p = precision_hits / prediction_count if prediction_count else None
    r = recall_hits / reference_count if reference_count else None
    if reference_count and not prediction_count:
        f = 0.0
    elif p is not None and r is not None:
        f = 2 * p * r / (p + r) if p + r else 0.0
    else:
        f = None
    return dict(precision=p, recall=r, f1=f)


def score_distances(reference, prediction, thresholds=THRESHOLDS):
    """Inputs are fixed-K class dictionaries, including missing predictions.

    Each item has d_any, d_same, and sample_weight (constant area/sample).
    Predictions outside K must be excluded before calling this function.
    """
    classes = sorted(reference)
    result = {}
    for t in thresholds:
        per = {}
        ghp = gnp = ghr = gnr = 0.0
        for c in classes:
            a = reference[c]
            b = prediction.get(c, dict(d_any=np.empty(0), d_same=np.empty(0), sample_weight=0.0))
            nr, npred = len(a["d_any"]), len(b["d_any"])
            wr, wp = a["sample_weight"], b["sample_weight"]
            ghp += float(np.count_nonzero(b["d_any"] <= t)) * wp
            gnp += npred * wp
            ghr += float(np.count_nonzero(a["d_any"] <= t)) * wr
            gnr += nr * wr
            per[c] = prf(int(np.count_nonzero(b["d_same"] <= t)), npred,
                         int(np.count_nonzero(a["d_same"] <= t)), nr)
        macro = {}
        for k in ("precision", "recall", "f1"):
            vals = [v[k] for v in per.values() if v[k] is not None]
            # Missing predicted classes have semantic recall/F1 zero; their
            # undefined precision is shown as zero in the fixed-K macro mean.
            if k == "precision":
                vals = [v[k] if v[k] is not None else 0.0 for v in per.values()]
            macro[k] = float(np.mean(vals)) if vals else None
        result[f"{t:g}"] = dict(geometry=prf(ghp, gnp, ghr, gnr), semantic_macro=macro, per_class=per)
    return result


def seed(scene, side, cls):
    return int.from_bytes(hashlib.sha256(f"20261107|{scene}|{side}|{cls}".encode()).digest()[:8], "little")


def compact(V, F):
    from scan2bim_eval.mesh import clean
    V, F, dropped = clean(V, F)
    if not len(F):
        return np.empty((0, 3)), np.empty((0, 3), dtype=np.int64), dropped
    u, inv = np.unique(F, return_inverse=True)
    return V[u], inv.reshape(-1, 3), dropped


def combine(parts):
    vs, fs, off = [], [], 0
    for V, F in parts:
        if not len(F):
            continue
        vs.append(V)
        fs.append(F + off)
        off += len(V)
    return (np.concatenate(vs), np.concatenate(fs)) if vs else (np.empty((0, 3)), np.empty((0, 3), dtype=np.int64))


def scoped_meshes(elements, lo, hi):
    """Coarse triangle prefilter only; exact scope membership is sample based."""
    from scan2bim_eval.mesh import tri_areas_normals
    groups = defaultdict(list)
    totals = defaultdict(float)
    dropped = 0
    for e in elements:
        c = e["cls"]
        if c is None:
            continue
        V, F, nbad = compact(e["V"], e["F"])
        dropped += nbad
        if not len(F):
            continue
        totals[c] += float(tri_areas_normals(V, F)[0].sum())
        T = V[F]
        keep = (T.min(1) <= hi + max(THRESHOLDS)).all(1) & (T.max(1) >= lo - max(THRESHOLDS)).all(1)
        if keep.any():
            V, F, _ = compact(V, F[keep])
            groups[c].append((V, F))
    return {c: combine(ps) for c, ps in groups.items()}, dict(totals), dropped


def sample_groups(groups, scene, side):
    from scan2bim_eval.mesh import sample_surface, tri_areas_normals
    areas = {c: float(tri_areas_normals(*mesh)[0].sum()) for c, mesh in groups.items()}
    total = sum(areas.values())
    density = min(1 / SPACING ** 2, MAX_SAMPLES / total) if total else 0.0
    result = {}
    for c in sorted(groups):
        area = areas[c]
        if not area:
            continue
        n = max(MIN_CLASS_SAMPLES, int(math.ceil(area * density)))
        spacing = math.sqrt(area / n)
        P, _, _ = sample_surface(*groups[c], spacing, np.random.default_rng(seed(scene, side, c)))
        result[c] = dict(P=P, sample_weight=area / len(P), candidate_area_m2=area)
    return result


def raw_reference(scene):
    from scan2bim_eval.defaults import REFERENCE_CLASS_MAP
    from scan2bim_eval.reference import _ifc_elements, _gml_elements
    from scan2bim_eval.objio import read_obj
    ref = scene.reference
    mapping = scene.config.get("reference_class_map") or REFERENCE_CLASS_MAP[ref["class_map_key"]]
    if ref["format"] == "ifc":
        elements, info = _ifc_elements(ref["path"], mapping)
    elif ref["format"] == "gml":
        elements, info = _gml_elements(ref["path"], mapping)
    else:
        V, objects, warnings = read_obj(ref["path"])
        V -= np.asarray(ref["shift"])
        elements = [dict(id=f"{i}:{name}", type=name.split(".")[0], cls=mapping.get(name.split(".")[0]), V=V, F=F)
                    for i, (name, F) in enumerate(objects)]
        info = dict(groups=len(elements), warnings=warnings)
    scored = set(scene.scored)
    for e in elements:
        e["cls"] = scene.vocab.resolve(e["cls"]) if e["cls"] else None
        if e["cls"] not in scored:
            e["cls"] = None
    return elements, info


def make_masks(scene):
    from scan2bim_eval.voxel import Region
    lo, hi = scene.xyz.min(0) - PAD, scene.xyz.max(0) + PAD
    masks = {"scan_bbox": lambda p: ((p >= lo) & (p <= hi)).all(1)}
    region = None
    if scene.dataset == "3dses":
        region = Region(scene.xyz, CELL)
        masks["scan_cells"] = region.contains
    return lo, hi, masks, region


def restrict_samples(samples, mask, classes=None):
    out = {}
    for c, a in samples.items():
        if classes is not None and c not in classes:
            continue
        keep = mask(a["P"])
        if keep.any():
            out[c] = dict(P=a["P"][keep], sample_weight=a["sample_weight"],
                          candidate_area_m2=a["candidate_area_m2"])
    return out


def distance_stats(d):
    d = np.asarray(d)
    if not len(d):
        return dict(n=0, mean_m=None, median_m=None, p95_m=None)
    ordered = np.sort(d)
    def quantile(q):
        position = q * (len(ordered) - 1)
        left, right = math.floor(position), math.ceil(position)
        if not np.isfinite(ordered[[left, right]]).all():
            return None
        return float(ordered[left] + (ordered[right] - ordered[left]) * (position - left))
    return dict(n=len(d), mean_m=float(d.mean()) if np.isfinite(d).all() else None,
                median_m=quantile(.5), p95_m=quantile(.95))


def compare(reference_meshes, reference_samples, prediction_meshes, prediction_samples, origin, masks):
    from scan2bim_eval.raycast import MeshSet
    results = {}
    for scope, mask in masks.items():
        ref = restrict_samples(reference_samples, mask)
        K = set(ref)
        pred = restrict_samples(prediction_samples, mask, K)
        rs = MeshSet([reference_meshes[c] for c in sorted(K)], origin)
        ps = MeshSet([prediction_meshes[c] for c in sorted(K) if c in prediction_meshes], origin)
        for c, a in ref.items():
            a["d_any"] = ps.closest(a["P"])[0]
            pcs = MeshSet([prediction_meshes[c]] if c in prediction_meshes else [], origin)
            a["d_same"] = pcs.closest(a["P"])[0]
        for c, b in pred.items():
            b["d_any"] = rs.closest(b["P"])[0]
            rcs = MeshSet([reference_meshes[c]], origin)
            b["d_same"] = rcs.closest(b["P"])[0]
        metrics = score_distances(ref, pred)
        areas = {c: dict(reference_m2=len(a["P"]) * a["sample_weight"],
                         prediction_m2=len(pred[c]["P"]) * pred[c]["sample_weight"] if c in pred else 0.0,
                         reference_samples=len(a["P"]), prediction_samples=len(pred[c]["P"]) if c in pred else 0,
                         reference_to_prediction=distance_stats(a["d_any"]),
                         prediction_to_reference=distance_stats(pred[c]["d_any"]) if c in pred else distance_stats([]))
                 for c, a in ref.items()}
        results[scope] = dict(classes=sorted(K), areas=areas, metrics=metrics,
            reference_area_m2=sum(a["reference_m2"] for a in areas.values()),
            prediction_area_m2=sum(a["prediction_m2"] for a in areas.values()))
    return results


def surface_agreement(scene, submission, expert_reference=None):
    """Use the same samples, class restriction and primary region as the paper."""
    from scan2bim_eval.submission import load_submission

    scene_id = f"{scene.dataset}/{scene.name}"
    if scene_id == "livingbim/L2_C102" or (scene.meta.get("reference_alignment") or {}).get("grade") == "unreliable":
        return dict(scene=scene_id, surface_f1=None, reason="unreliable reference alignment")
    if expert_reference is None:
        if scene.reference is None:
            raise ValueError("Supply an aligned source reference in gt/ or an expert mesh with --reference")
        elements, _ = raw_reference(scene)
    else:
        reference = load_submission(str(expert_reference), scene.vocab)
        elements = [dict(cls=c.cls, V=c.V, F=c.F) for c in reference.components if c.cls in scene.scored]
    lo, hi, masks, _ = make_masks(scene)
    ref_meshes, _, _ = scoped_meshes(elements, lo, hi)
    ref_samples = sample_groups(ref_meshes, scene_id, "reference")
    classes = set().union(*(restrict_samples(ref_samples, mask) for mask in masks.values()))
    sub = load_submission(str(submission), scene.vocab)
    eligible = [dict(cls=c.cls, V=c.V, F=c.F) for c in sub.components if c.cls in classes]
    pred_meshes, _, _ = scoped_meshes(eligible, lo, hi)
    pred_samples = sample_groups(pred_meshes, scene_id, "prediction")
    scope = "scan_cells" if scene.dataset == "3dses" else "scan_bbox"
    origin = (scene.xyz.min(0) + scene.xyz.max(0)) / 2
    report = compare(ref_meshes, ref_samples, pred_meshes, pred_samples, origin, {scope: masks[scope]})
    score = report[scope]["metrics"]["0.1"]["geometry"]
    return dict(scene=scene_id, scope=scope, threshold_m=0.10, precision=score["precision"],
                recall=score["recall"], surface_f1=score["f1"])
