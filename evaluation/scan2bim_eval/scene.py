"""Benchmark scene (datasets/README.md layout): evaluation cloud, labels, instances, reference, configuration."""
import copy
import json
import os
from dataclasses import dataclass, field

import numpy as np

from .defaults import IGNORED_ALWAYS, IGNORED_CONTEXT, IGNORED_EXCEPT, INSTANCE_LABELS_USABLE, defaults_for
from .vocab import Vocabulary

CONFIG_KEYS_FROM_EVALUATOR_JSON = ("thresholds_m", "primary_threshold_m", "surface_sampling_m", "assign_max_m",
                                   "voxel_m", "min_instance_points", "match_iou", "surface_tol_m")
# derived from the dataset / scene: accepted in a configuration (e.g. one copied from a results.json) only unchanged
INFO_KEYS = ("domain", "cloud_file")
NUMBER_OR_NONE = ("surface_tol_m", "support_tol_m", "observed_tol_m")
CHOICES = {"reference_kind": (None, "solid", "surface")}


@dataclass
class Scene:
    dir: str
    dataset: str
    name: str
    meta: dict
    vocab: Vocabulary
    xyz: np.ndarray                  # (n,3) float64, input/cloud.laz in paper mode
    gt_cls: np.ndarray               # (n,) int16 index into vocab.names; -1 = annotation state / unmapped
    scored: list                     # class names scored in the selected mode (minus ignored classes)
    mode: str
    config: dict
    inst: np.ndarray = None          # (n,) int64 instance id, -1 = none
    holdout: np.ndarray = None       # (n,) bool, spatially held-out points
    reference: dict = None           # {"path", "kind", "format", "shift", "class_map_key"} or None
    notes: list = field(default_factory=list)

    @property
    def valid(self):
        """Points that are ground truth for semantics/components: labelled and not of an ignored class."""
        if getattr(self, "_valid", None) is None:
            ign = [self.vocab.names.index(c) for c in self.config["ignored_classes"]]
            self._valid = (self.gt_cls >= 0) & ~np.isin(self.gt_cls, ign)
        return self._valid


def _read_cloud(path):
    import laspy
    las = laspy.read(path)
    return np.stack([np.asarray(las.x), np.asarray(las.y), np.asarray(las.z)], axis=1).astype(np.float64)


def _json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _check_types(cfg, default):
    """Configuration values have the type of their default (numbers, lists of numbers, flags, choices), so a
    mistyped value fails here, before the scene is loaded, and names its key."""
    def num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    for k, d in default.items():
        if k in INFO_KEYS:
            continue
        v = cfg[k]
        if k in CHOICES:
            ok = v in CHOICES[k]
        elif k in NUMBER_OR_NONE:
            ok = v is None or num(v)
        elif k == "ignored_classes":
            ok = v is None or (isinstance(v, list) and all(isinstance(x, str) for x in v))
        elif k == "reference_class_map":
            ok = v is None or isinstance(v, dict)
        elif k == "use_instance_labels":
            ok = v is None or isinstance(v, bool)
        elif isinstance(d, bool):
            ok = isinstance(v, bool)
        elif isinstance(d, int):
            ok = isinstance(v, int) and not isinstance(v, bool)
        elif isinstance(d, float):
            ok = num(v)
        elif isinstance(d, list):
            ok = isinstance(v, list) and all(num(x) for x in v) and len(v) > 0
        else:
            ok = True
        if not ok:
            want = ("one of %s" % (CHOICES[k],) if k in CHOICES else "a number or null" if k in NUMBER_OR_NONE
                    else "a list of class names or null" if k == "ignored_classes"
                    else "an object or null" if k == "reference_class_map"
                    else "true, false or null" if k == "use_instance_labels"
                    else "true or false" if isinstance(d, bool) else "an integer" if isinstance(d, int)
                    else "a number" if isinstance(d, float) else "a list of numbers")
            raise ValueError("config key %r must be %s, got %r" % (k, want, v))


def load_scene(scene_dir, mode=None, overrides=None, holdout_mask=None):
    scene_dir = os.path.abspath(scene_dir)
    meta = _json(os.path.join(scene_dir, "scene.json"))
    ev = _json(os.path.join(scene_dir, "gt", "evaluator.json"))
    vocab = Vocabulary.load(os.path.join(scene_dir, "input", "classes.json"))
    dataset = meta.get("dataset") or ev.get("dataset")
    notes = []

    cfg = defaults_for(dataset)
    default = copy.deepcopy(cfg)
    known = sorted(k for k in cfg if k not in INFO_KEYS)
    for k in CONFIG_KEYS_FROM_EVALUATOR_JSON:
        if ev.get(k) is not None:
            cfg[k] = copy.deepcopy(ev[k])
    for k, v in ev.items():
        if k in known and k not in CONFIG_KEYS_FROM_EVALUATOR_JSON and v is not None:
            raise ValueError("config key %r at the top level of gt/evaluator.json: put it in the 'evaluation' block" % k)
    for src, items in (("gt/evaluator.json 'evaluation'", ev.get("evaluation") or {}), ("override", overrides or {})):
        if not isinstance(items, dict):
            raise ValueError("%s must be a JSON object, got %r" % (src, items))
        for k, v in items.items():
            if k == "domain" and v != cfg["domain"]:
                raise ValueError("'domain' follows the dataset (%r here) and cannot be set (%s)" % (cfg["domain"], src))
            if k in INFO_KEYS:
                continue
            if k not in known:
                raise ValueError("unknown config key %r in %s (known: %s)" % (k, src, ", ".join(known)))
            cfg[k] = copy.deepcopy(v)
    _check_types(cfg, default)
    cfg["thresholds_m"] = sorted(float(t) for t in cfg["thresholds_m"])
    if cfg["primary_threshold_m"] not in cfg["thresholds_m"]:
        cfg["thresholds_m"] = sorted(cfg["thresholds_m"] + [float(cfg["primary_threshold_m"])])
    if cfg.get("surface_tol_m") is None:
        cfg["surface_tol_m"] = cfg["thresholds_m"][0]

    scoring = ev.get("scoring") or {}
    mode = mode or scoring.get("mode") or "all"
    cloud_path = os.path.join(scene_dir, "gt", "eval_cloud.laz")
    if mode == "paper" or not os.path.isfile(cloud_path):
        cloud_path = os.path.join(scene_dir, "input", "cloud.laz")
    xyz = _read_cloud(cloud_path)
    n = len(xyz)

    labels = np.load(os.path.join(scene_dir, ev.get("label_file", "gt/labels_sem.npy")), allow_pickle=False)
    if len(labels) != n:
        raise ValueError("labels (%d) and evaluation cloud (%d) differ in length" % (len(labels), n))
    lut_ids, lut_cls, unmapped = [], [], []
    for k, name in ev["label_map"].items():
        lut_ids.append(int(k))
        if name is None:
            lut_cls.append(-1)
            continue
        c = vocab.resolve(name)
        if c is None:
            unmapped.append(name)
            lut_cls.append(-1)
        else:
            lut_cls.append(vocab.names.index(c))
    if unmapped:
        notes.append("label_map classes not in the vocabulary (ignored): %s" % sorted(set(unmapped)))
    lab = labels.astype(np.int64)
    lo_id = min(lut_ids + [int(lab.min()) if n else 0, 0])     # label ids may be negative (e.g. -1 = unlabelled)
    lut = np.full(int(max(lut_ids + [int(lab.max()) if n else 0])) - lo_id + 1, -1, dtype=np.int16)
    lut[np.array(lut_ids, dtype=np.int64) - lo_id] = np.array(lut_cls, dtype=np.int16)
    gt_cls = lut[lab - lo_id] if n else np.full(0, -1, dtype=np.int16)
    present = set(np.unique(lab).tolist()) - set(lut_ids)
    if present:
        notes.append("label ids without label_map entry (ignored): %s" % sorted(present)[:20])

    modes = scoring.get("modes") or {"all": list(vocab.names)}
    if mode not in modes:
        raise ValueError("scoring mode %r not in gt/evaluator.json (have %s)" % (mode, sorted(modes)))
    ign_spec = cfg.get("ignored_classes")
    if ign_spec is None:
        ign_spec = list(IGNORED_ALWAYS.get(dataset, []))
        ctx = IGNORED_CONTEXT.get(dataset, []) if mode != "all" else []
        if ctx == "*except*":
            keep = {vocab.resolve(k) for k in IGNORED_EXCEPT[dataset]}
            ctx = [n for n in vocab.names if n not in keep]
        ign_spec += ctx
    ignored = []
    for c in ign_spec:
        r = vocab.resolve(c)
        if r is None:
            notes.append("ignored class %r is not in the vocabulary (dropped)" % c)
        elif r not in ignored:
            ignored.append(r)
    cfg["ignored_classes"] = ignored
    scored, dropped = [], []
    for c in modes[mode]:
        r = vocab.resolve(c)
        if r is None:
            notes.append("scored class %r is not in the vocabulary (dropped)" % c)
        elif r in ignored:
            dropped.append(r)
        elif r not in scored:
            scored.append(r)
    if dropped:
        notes.append("ignored classes removed from scoring mode %r: %s" % (mode, dropped))
    if cfg.get("use_instance_labels") is None:
        cfg["use_instance_labels"] = INSTANCE_LABELS_USABLE.get(dataset, True)
    if cfg.get("support_tol_m") is None:
        cfg["support_tol_m"] = cfg["thresholds_m"][-1]
    if cfg.get("observed_tol_m") is None:
        cfg["observed_tol_m"] = float(cfg["primary_threshold_m"])

    inst = None
    ip = os.path.join(scene_dir, "gt", "labels_inst.npy")
    if os.path.isfile(ip) and not cfg["use_instance_labels"]:
        notes.append("instance labels not used for component metrics (use_instance_labels false)")
    elif os.path.isfile(ip):
        inst = np.load(ip, allow_pickle=False).astype(np.int64)
        if len(inst) != n:
            raise ValueError("labels_inst (%d) and evaluation cloud (%d) differ in length" % (len(inst), n))

    hold = None
    if holdout_mask and not os.path.isfile(holdout_mask):
        raise ValueError("holdout mask not found: %s" % holdout_mask)
    hp = holdout_mask or os.path.join(scene_dir, "gt", "holdout_mask.npy")
    if os.path.isfile(hp):
        hold = np.load(hp, allow_pickle=False).astype(bool)
        if len(hold) != n:
            raise ValueError("holdout mask (%d) and evaluation cloud (%d) differ in length" % (len(hold), n))

    reference = _find_reference(scene_dir, dataset, meta, notes)
    sc = Scene(dir=scene_dir, dataset=dataset, name=meta.get("scene") or os.path.basename(scene_dir), meta=meta,
               vocab=vocab, xyz=xyz, gt_cls=gt_cls, scored=scored, mode=mode, config=cfg, inst=inst,
               holdout=hold, reference=reference, notes=notes)
    sc.config["cloud_file"] = os.path.relpath(cloud_path, scene_dir)
    return sc


def _find_reference(scene_dir, dataset, meta, notes):
    gt = os.path.join(scene_dir, "gt")
    grade = (meta.get("reference_alignment") or {}).get("grade")
    if grade == "unreliable":
        notes.append("reference alignment graded 'unreliable': BIM-level reference metrics skipped")
        return None
    for fn, fmt in (("reference_aligned.ifc", "ifc"), ("reference_aligned.gml", "gml")):
        p = os.path.join(gt, fn)
        if os.path.isfile(p):
            return {"path": p, "format": fmt, "shift": [0.0, 0.0, 0.0], "class_map_key": dataset,
                    "alignment_grade": grade}
    p = os.path.join(gt, "reference.obj")
    if os.path.isfile(p):
        fr = meta.get("frame") or {}
        shift = np.add(fr.get("reference_shift") or [0, 0, 0], fr.get("local = raw - offset") or [0, 0, 0])
        key = dataset
        if dataset == "3dses":
            key = "3dses_gold" if str(meta.get("scene", "")).startswith("gold") else "3dses_silver"
        return {"path": p, "format": "obj", "shift": [float(s) for s in shift], "class_map_key": key,
                "alignment_grade": grade}
    return None
