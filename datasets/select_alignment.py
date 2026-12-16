"""Fix which reference-model alignment the evaluator uses, per scene, and record it in the metadata.

    python select_alignment.py [--root DIR]

Policy: for published alignments graded "check" by alignment_summary.py
(a free ICP fit moves them >= 5 cm: all DeKH scenes and 7 BIMNet scans) the refined fit is used; every other
published alignment is kept; estimated alignments (CRAS, LivingBIM, TUM) are used as estimated. LivingBIM
L2_C102 keeps its estimate but stays graded "unreliable".

After this script, in every scene with a reference model:
  gt/reference_aligned.<ext>             the model the evaluator uses (in the input/cloud.laz frame)
  gt/reference_aligned_published.<ext>   published alignment (DeKH, BIMNet only)
  gt/reference_aligned_refined.<ext>     free ICP refinement of it (DeKH, BIMNet only)
  gt/reference_to_cloud.json             + "alignment_used": choice, matrix, metrics, policy
  scene.json                             + "reference_alignment": the same choice, short form
  gt/alignment_overlay.png               overlay of the model actually used
Idempotent: re-running does not rename twice.
"""
import argparse
import glob
import json
import os
import shutil
import sys

import numpy as np
from scipy.spatial import cKDTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import register as rg  # noqa: E402

POLICY = ("refined free-ICP fit for published alignments graded 'check' (free fit moves them >= 5 cm); "
          "published alignment otherwise; estimated alignment where the dataset has none")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=rg.DEFAULT_ROOT)
    a = ap.parse_args()
    rows = []
    for f in sorted(glob.glob(os.path.join(a.root, "benchmark", "*", "*", "gt", "reference_to_cloud.json"))):
        r = json.load(open(f, encoding="utf-8"))
        gt = os.path.dirname(f)
        scene_dir = os.path.dirname(gt)
        key = f"{r['dataset']}/{r['scene']}"
        ext = ".gml" if r["reference"].endswith(".gml") else ".ifc"
        cur = os.path.join(gt, "reference_aligned" + ext)
        pub = os.path.join(gt, "reference_aligned_published" + ext)
        ref = os.path.join(gt, "reference_aligned_refined" + ext)
        grade = r["quality"]["grade"]
        if r["mode"] == "published":
            if not os.path.exists(pub):                       # first run: the current file is the published one
                shutil.copyfile(cur, pub)
                if os.path.exists(os.path.join(gt, "alignment_overlay.png")):
                    shutil.copyfile(os.path.join(gt, "alignment_overlay.png"),
                                    os.path.join(gt, "alignment_overlay_published.png"))
            choice = "refined" if grade == "check" else "published"
            shutil.copyfile(ref if choice == "refined" else pub, cur)
            matrix = r["matrix_reference_to_cloud_refined"] if choice == "refined" else r["matrix_reference_to_cloud"]
            expected = r["check_written_refined_model"] if choice == "refined" else r["check_written_model"]
        else:
            choice, matrix, expected = "estimated", r["matrix_reference_to_cloud"], r["check_written_model"]
        # verify the file the evaluator will read, against the untouched cloud
        m, xyz, cls = rg.load_cloud(scene_dir)
        st = np.isin(cls, list(rg.STRUCT))
        sx = xyz[st][rg.voxel_sub(xyz[st], 0.05)]
        vp, vn, _ = rg.gml_samples(cur, 0.05) if ext == ".gml" else rg.ifc_samples(cur, 0.05)
        got = rg.stats(rg.score(sx, cKDTree(vp), vn, np.eye(4)))
        if abs(got["within_5cm"] - expected["within_5cm"]) > 0.02:
            raise RuntimeError(f"{key}: chosen model scores {got['within_5cm']} but {expected['within_5cm']} was expected")
        if choice != "published" or not os.path.exists(os.path.join(gt, "alignment_overlay.png")):
            rg.overlay(os.path.join(gt, "alignment_overlay.png"), sx, vp,
                       f"{key}: {choice} alignment (used by the evaluator) | structural pts within 5 cm: "
                       f"{got['within_5cm']:.0%}, median {got['median_cm']} cm")
        r["alignment_used"] = {"choice": choice, "grade": grade, "file": f"gt/reference_aligned{ext}",
                               "matrix_reference_to_cloud": matrix, "metrics": got, "policy": POLICY}
        json.dump(r, open(f, "w", encoding="utf-8"), indent=1)
        sj = os.path.join(scene_dir, "scene.json")
        meta = json.load(open(sj, encoding="utf-8"))
        meta["reference_alignment"] = {"choice": choice, "grade": grade, "model": f"gt/reference_aligned{ext}",
                                       "details": "gt/reference_to_cloud.json -> alignment_used",
                                       "within_5cm": got["within_5cm"], "median_cm": got["median_cm"]}
        json.dump(meta, open(sj, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
        rows.append((key, choice, grade, got["within_5cm"], got["median_cm"]))
        print(f"{key:30s} {choice:9s} {grade:14s} 5cm {got['within_5cm']:.2f} med {got['median_cm']} cm", flush=True)
    summ = os.path.join(a.root, "benchmark", "alignment_summary.json")
    s = json.load(open(summ, encoding="utf-8"))
    used = {k: (c, w, med) for k, c, _, w, med in rows}
    for row in s["scenes"]:
        c, w, med = used[row["scene"]]
        row["used"] = c
        row["used_within_5cm"] = w
        row["used_median_cm"] = med
    s["policy"] = POLICY
    json.dump(s, open(summ, "w", encoding="utf-8"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
