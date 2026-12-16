"""Generate a labelled indoor point cloud and matching neutral submission."""
import argparse
import json
import os
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation"))

ROOM = (np.array([0.0, 0.0, 0.0]), np.array([6.0, 5.0, 3.0]))
# name, class, lo, hi, IFC entity, predefined type
ELEMENTS = [
    ("wall_s", "wall", (-0.2, -0.2, 0.0), (6.2, 0.0, 3.0), "IfcWall", None),
    ("wall_n", "wall", (-0.2, 5.0, 0.0), (6.2, 5.2, 3.0), "IfcWall", None),
    ("wall_w", "wall", (-0.2, 0.0, 0.0), (0.0, 5.0, 3.0), "IfcWall", None),
    ("wall_e", "wall", (6.0, 0.0, 0.0), (6.2, 5.0, 3.0), "IfcWall", None),
    ("floor", "floor", (-0.2, -0.2, -0.3), (6.2, 5.2, 0.0), "IfcSlab", "FLOOR"),
    ("ceiling", "ceiling", (-0.2, -0.2, 3.0), (6.2, 5.2, 3.3), "IfcCovering", "CEILING"),
    ("column", "column", (2.8, 2.3, 0.0), (3.2, 2.7, 3.0), "IfcColumn", None),
    ("door", "door", (5.96, 2.0, 0.0), (6.0, 3.0, 2.1), "IfcDoor", None),
    ("table", "furniture", (1.0, 3.5, 0.0), (2.0, 4.5, 0.75), "IfcFurniture", None),
]
CLASSES = [("wall", "IfcWall"), ("floor", "IfcSlab.FLOOR"), ("ceiling", "IfcCovering.CEILING"),
           ("column", "IfcColumn"), ("door", "IfcDoor"), ("furniture", "IfcFurniture"),
           ("clutter", "IfcBuildingElementProxy")]
LABEL_IDS = {"wall": 1, "floor": 2, "ceiling": 3, "column": 4, "door": 5, "furniture": 6}
SCORED = ["wall", "floor", "ceiling", "column", "door"]

BOX_F = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
                  [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])


def box(lo, hi):
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    V = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], dtype=np.float64)
    return V, BOX_F.copy()


def _inside_box(p, lo, hi, tol):
    return np.all((p >= np.asarray(lo) - tol) & (p <= np.asarray(hi) + tol), axis=1)


def make_cloud(spacing=0.015, noise=0.002, clutter=1500, seed=1):
    from scan2bim_eval.mesh import sample_surface
    rng = np.random.default_rng(seed)
    P, L, I = [], [], []
    for i, (name, cls, lo, hi, _, _) in enumerate(ELEMENTS):
        V, F = box(lo, hi)
        p, n, _ = sample_surface(V, F, spacing, rng)
        keep = _inside_box(p, ROOM[0], ROOM[1], 1e-3)
        for j, (_, _, lo2, hi2, _, _) in enumerate(ELEMENTS):
            if j != i:
                keep &= ~_inside_box(p, lo2, hi2, 1e-3)
        p, n = p[keep], n[keep]
        p = p + n * rng.normal(0, noise, (len(p), 1))
        P.append(p); L.append(np.full(len(p), LABEL_IDS[cls])); I.append(np.full(len(p), i))
    c = rng.uniform(ROOM[0] + 0.5, ROOM[1] - 0.5, (clutter, 3))
    P.append(c); L.append(np.zeros(clutter, dtype=int)); I.append(np.full(clutter, -1))
    return np.concatenate(P), np.concatenate(L).astype(np.int16), np.concatenate(I).astype(np.int32)


def _write_laz(path, xyz):
    import laspy
    h = laspy.LasHeader(point_format=3, version="1.2")
    h.scales = np.array([1e-4, 1e-4, 1e-4])
    h.offsets = np.array([0.0, 0.0, 0.0])
    las = laspy.LasData(h)
    las.x, las.y, las.z = xyz[:, 0], xyz[:, 1], xyz[:, 2]
    las.write(path)


def write_submission(folder, elements, classes=None, units="m", merge=None, extra=None):
    """Mesh-package submission from (name, lo, hi) boxes. classes: name -> class (None = unclassified, default =
    the element's GT class); merge: {new_name: [names]} put several boxes into one component."""
    from scan2bim_eval.objio import write_obj
    os.makedirs(folder, exist_ok=True)
    scale = {"m": 1.0, "mm": 1000.0}[units]
    boxes = {n: box(lo, hi) for n, lo, hi in elements}
    gt_cls = {e[0]: e[1] for e in ELEMENTS}
    groups = dict(merge or {})
    used = {n for v in groups.values() for n in v}
    for n, _, _ in elements:
        if n not in used:
            groups[n] = [n]
    objs, comps = [], []
    for cid, names in groups.items():
        Vs, Fs, off = [], [], 0
        for n in names:
            V, F = boxes[n]
            Vs.append(V * scale); Fs.append(F + off); off += len(V)
        objs.append((cid, np.concatenate(Vs), np.concatenate(Fs)))
        cls = (classes or {}).get(cid, gt_cls.get(names[0], "wall"))
        comps.append({"id": cid, "name": cid, "class": cls})
    write_obj(os.path.join(folder, "geometry.obj"), objs)
    m = {"format": "scan2bim-submission", "version": 1, "software": "synthetic", "units": units,
         "geometry": "geometry.obj", "components": comps}
    m.update(extra or {})
    with open(os.path.join(folder, "submission.json"), "w", encoding="utf-8") as f:
        json.dump(m, f, indent=1)
    return folder


def gt_boxes():
    return [(n, lo, hi) for n, _, lo, hi, _, _ in ELEMENTS]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new example directory")
    root = parser.parse_args().output
    root.mkdir(parents=True, exist_ok=False)
    scene = root / "scene"
    (scene / "input").mkdir(parents=True)
    (scene / "gt").mkdir()
    xyz, labels, _ = make_cloud(spacing=0.05)
    _write_laz(str(scene / "input/cloud.laz"), xyz)
    np.save(scene / "gt/labels_sem.npy", labels)
    documents = {
        "scene.json": {"dataset": "synth", "scene": "room", "frame": {"units": "m", "up": "+Z"}},
        "input/classes.json": {"classes": [{"name": name, "ifc": entity} for name, entity in CLASSES]},
        "gt/evaluator.json": {"label_map": {"0": None, **{str(v): k for k, v in LABEL_IDS.items()}},
                              "scoring": {"mode": "paper", "modes": {"paper": SCORED}}}
    }
    for name, data in documents.items():
        (scene / name).write_text(json.dumps(data, indent=2), encoding="utf-8")
    write_submission(root / "submission", gt_boxes())
    print("Created scene/ and submission/. The synthetic submission also serves as a known reference.")


if __name__ == "__main__":
    main()
