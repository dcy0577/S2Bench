"""Score one reconstruction in the scene's metric coordinate frame."""
import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

from scan2bim_eval.ifc_export import add_parser as add_ifc_parser
from scan2bim_eval.metrics_geometry import block
from scan2bim_eval.metrics_semantic import semantic, transfer
from scan2bim_eval.prepare_mesh import _prepare
from scan2bim_eval.scene import load_scene
from scan2bim_eval.submission import SubmissionError, load_submission


def scan_metrics(scene, components):
    prepared = _prepare([c for c in components if len(c.F)])
    prepared = [c for c in prepared if len(c.Fe)]
    if not prepared:
        raise SubmissionError("Submission contains no valid triangles")
    origin = (scene.xyz.min(0) + scene.xyz.max(0)) / 2
    nearest = block(scene.xyz, prepared, np.ones(len(scene.xyz), dtype=bool), origin)
    distances = nearest["d_c2m"]
    eligible = np.isin(scene.gt_cls, [scene.vocab.names.index(c) for c in scene.scored])
    owners, _ = transfer(scene, prepared, distances, nearest["own"], scene.config, origin)
    scores, _ = semantic(scene, prepared, owners)
    return dict(r5=float(np.mean(distances[eligible] <= 0.05)) if eligible.any() else None,
                miou=scores["all"]["miou"], per_class_iou=scores["all"]["iou"])


def score_scan(args):
    scene = load_scene(args.scene, mode="paper")
    try:
        sub = load_submission(str(args.submission), scene.vocab)
        scores = scan_metrics(scene, sub.components)
    except SubmissionError as exc:
        print(json.dumps(dict(valid=False, r5=0.0, miou=0.0, error=str(exc))))
        return 1
    print(json.dumps(dict(valid=True, **scores), indent=2, allow_nan=False))
    return 0


def score_surface(args):
    from surface import surface_agreement
    scene = load_scene(args.scene, mode="paper")
    result = surface_agreement(scene, args.submission, args.reference)
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True)
    scan = modes.add_parser("scan", help="scan coverage at 5 cm and semantic mIoU")
    surface = modes.add_parser("surface", help="reference surface agreement at 10 cm")
    for mode in (scan, surface):
        mode.add_argument("--scene", required=True, type=Path)
        mode.add_argument("--submission", required=True, type=Path)
    surface.add_argument("--reference", type=Path, help="expert mesh package in the scene frame")
    scan.set_defaults(func=score_scan)
    surface.set_defaults(func=score_surface)
    add_ifc_parser(modes)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
