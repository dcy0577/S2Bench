"""Grade every scene's reference-model alignment and write benchmark/alignment_summary.json.

    python alignment_summary.py

Reads gt/reference_to_cloud.json (written by register.py), adds per-class residuals of the written model
(gt/reference_aligned.*) and a grade, and collects all scenes into one table:
  good            estimated or published alignment that a free ICP fit would move < 5 cm, and the scanned floor
                  and ceiling agree with the model (register.horizontal_problems)
  check           published alignment that a free ICP fit moves >= 5 cm (see *_refined files), or floor / ceiling
                  disagree with the model
  lod3-tolerance  TUM facades: residual ~5-12 cm after ICP convergence, attributed to LoD3 generalisation
  unreliable      reference model does not represent the scanned space (manual finding, see MANUAL)
Floor and ceiling residuals are measured against model faces of their own facing only (floor -> up-facing,
ceiling -> down-facing), so a floor lying on a slab's underside no longer counts as agreement.
"""
import glob
import json
import os
import sys

import numpy as np
from scipy.spatial import cKDTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import register as rg  # noqa: E402

# Alignment grades from visual and semantic review of the registered reference models.
MANUAL = {
    "livingbim/L2_C102": ("unreliable", "IFC covers only part of the room (2 of 4 walls, one glazed side, a stair); "
                                        "door positions match no yaw candidate; do not use for BIM-level metrics"),
}
YAW_CHECK = {"livingbim/L1_C106": "wall-class agreement 0.77 (best of 4 yaw candidates)",
             "livingbim/L1_CR102": "wall-class agreement 0.72 (best of 4)",
             "livingbim/L3_C102": "wall 0.56 + door 0.18 agreement (best of 4)",
             "livingbim/L3_C110": "door agreement 0.75 (0 for the other 3 candidates)"}


def per_class(scene_dir, model):
    m, xyz, cls = rg.load_cloud(scene_dir)
    st = np.isin(cls, list(rg.STRUCT))
    x, c = xyz[st], cls[st]
    i = rg.voxel_sub(x, 0.05)
    x, c = x[i], c[i]
    vp, vn, _ = rg.gml_samples(model, 0.05) if model.endswith(".gml") else rg.ifc_samples(model, 0.05)
    tree = cKDTree(vp)
    hz = rg.horizontal_check(x, c, tree, vn)
    out = {}
    for k in sorted(set(c)):
        sel = c == k
        if sel.sum() >= 200:
            s = hz.get(k) or rg.stats(rg.score(x[sel], tree, vn, np.eye(4)))
            out[k] = {"n": int(sel.sum()), "matched_50cm": s["matched_within_50cm"], "median_cm": s["median_cm"],
                      "within_5cm": s["within_5cm"]}
            if k in hz:
                out[k].update(facing="up" if k == "floor" else "down", dz_cm=s["dz_cm"])
    return out, hz


def main(root=rg.DEFAULT_ROOT):
    rows = []
    for f in sorted(glob.glob(os.path.join(root, "benchmark", "*", "*", "gt", "reference_to_cloud.json"))):
        r = json.load(open(f, encoding="utf-8"))
        key = f"{r['dataset']}/{r['scene']}"
        gt = os.path.dirname(f)
        model = next(iter(glob.glob(os.path.join(gt, "reference_aligned.*"))))
        pcs, hz = per_class(os.path.dirname(gt), model)
        bad = rg.horizontal_problems(hz)
        if key in MANUAL:
            grade, why = MANUAL[key]
        elif r["mode"] == "published":
            mv = r["free_icp_would_move"]
            t = float(np.linalg.norm(mv["translation_m"]))
            grade = "good" if t < 0.05 and not bad else "check"
            why = (f"published alignment; a free ICP fit would move it {t * 100:.1f} cm / {mv['yaw_deg']} deg "
                   f"(within 5 cm {r['published']['within_5cm']} -> {mv['after']['within_5cm']}; "
                   "see reference_aligned_refined.*)" + "".join("; " + b for b in bad))
        elif r["dataset"] == "tum_facade":
            grade = "lod3-tolerance"
            why = (f"estimated; ICP converged, wall median {pcs.get('wall', {}).get('median_cm')} cm -- most likely LoD3 "
                   "generalisation of facade relief (not proven); windows/doors deviate more")
        else:
            grade = "check" if bad else "good"
            fl, ce = hz.get("floor", {}), hz.get("ceiling", {})
            why = "; ".join(bad) if bad else (
                f"estimated; floor median {fl.get('median_cm')} cm (height offset {fl.get('dz_cm')} cm); ceiling "
                + (f"median {ce['median_cm']} cm (offset {ce['dz_cm']} cm)" if ce.get("matched_within_50cm", 0) >= 0.5
                   else f"not modelled ({ce.get('matched_within_50cm', 0):.0%} near a down-facing face)" if ce
                   else "not scanned"))
            why += "; " + YAW_CHECK.get(key, f"yaw margin to runner-up {r.get('margin_to_runner_up')}")
        r["quality"] = {"grade": grade, "why": why, "per_class": pcs}
        json.dump(r, open(f, "w", encoding="utf-8"), indent=1)
        w = r["check_written_model"]
        row = {"scene": key, "source": r["source"].split()[0], "grade": grade, "within_5cm": w["within_5cm"],
               "median_cm": w["median_cm"], "matched_50cm": w["matched_within_50cm"], "why": why}
        if "check_written_refined_model" in r:
            row["refined_within_5cm"] = r["check_written_refined_model"]["within_5cm"]
        rows.append(row)
        print(f"{key:30s} {row['source']:9s} {grade:14s} 5cm {row['within_5cm']:.2f}"
              + (f" (refined {row['refined_within_5cm']:.2f})" if "refined_within_5cm" in row else "")
              + f" med {row['median_cm']} cm", flush=True)
    json.dump({"convention": "gt/reference_to_cloud.json: 4x4 reference model (m) -> input/cloud.laz; "
                             "gt/reference_aligned.* = model in the cloud frame; *_refined = free ICP fit of a "
                             "published alignment (offered, not applied)", "scenes": rows},
              open(os.path.join(root, "benchmark", "alignment_summary.json"), "w", encoding="utf-8"), indent=1)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=rg.DEFAULT_ROOT)
    sys.exit(main(parser.parse_args().root))
