"""Build standardized benchmark scenes from raw/ (layout: the README beside this file).

    python prepare.py japan_rc_bridges [--scene Bridge_1] [--root DIR]
    python prepare.py tum_facade

Per scene it writes
    input/cloud.laz          xyz + intensity + rgb only (labels never leave gt/ and input_labels/)
    input_labels/labels.npy  int16 semantic labels for the label-assisted ablation
    gt/labels_sem.npy        same labels, evaluator copy
    gt/labels_inst.npy       int32 instance ids, only where the dataset has instances
    gt/reference.*           reference model, if any (copied; alignment noted in scene.json)
    scene.json               provenance, raw->local offset, label names, counts, licence
Class specifications are written by classes.py. For the scan-only task, a method
receives only input/cloud.laz and input/classes.json.
"""
import argparse
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

import laspy
import numpy as np

DEFAULT_ROOT = os.environ.get("SCAN2BIM_DATA") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
SEVEN_ZIP = os.environ.get("SEVEN_ZIP") or shutil.which("7z") or "7z"
VOXEL = 0.01  # m; common benchmark resolution for every dataset (--voxel)

JAPAN_LABELS = {0: "abutment", 1: "girder", 2: "deck", 3: "parapet", 4: "others"}
TUM_LABELS = {0: "unassigned", 1: "wall", 2: "window", 3: "door", 4: "balcony", 5: "molding", 6: "deco",
              7: "column", 8: "arch", 9: "drainpipe", 10: "stairs", 11: "ground surface", 12: "terrain",
              13: "roof", 14: "blinds", 15: "outer ceiling surface", 16: "interior", 17: "other"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def source_name(path, root):
    """Record a portable source name even when the provider download is on another volume."""
    try:
        relative = os.path.relpath(path, root)
    except ValueError:
        return os.path.basename(path)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return os.path.basename(path)
    return relative.replace(os.sep, "/")


def write_scene(root, dataset, scene, xyz, offset, labels, label_names, *, intensity=None, rgb=None,
                inst=None, reference=None, raw_files=(), licence="", citation="", notes="", n_raw=None):
    """xyz: (N,3) float64 in raw coordinates; offset: subtracted to get the local frame."""
    d = os.path.join(root, "benchmark", dataset, scene)
    for sub in ("input", "input_labels", "gt"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    local = xyz - np.asarray(offset, dtype=np.float64)
    n_raw = n_raw or len(local)  # callers that pre-thin pass the raw count
    if VOXEL:  # one real point per voxel (no averaging, so labels stay exact); grid anchored at the local origin
        _, first = np.unique(voxel_keys(local, VOXEL), return_index=True)
        local, labels = local[first], labels[first]
        intensity = None if intensity is None else intensity[first]
        rgb = None if rgb is None else rgb[first]
        inst = None if inst is None else inst[first]

    hdr = laspy.LasHeader(point_format=2, version="1.2")      # xyz, intensity, rgb; no extra dims
    hdr.scales = np.array([0.001, 0.001, 0.001])
    hdr.offsets = np.floor(local.min(axis=0))
    out = laspy.LasData(hdr)
    out.x, out.y, out.z = local[:, 0], local[:, 1], local[:, 2]
    if intensity is not None:
        out.intensity = intensity
    if rgb is not None:
        out.red, out.green, out.blue = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    cloud = os.path.join(d, "input", "cloud.laz")
    out.write(cloud)

    lab = labels.astype(np.int16)
    np.save(os.path.join(d, "input_labels", "labels.npy"), lab)
    np.save(os.path.join(d, "gt", "labels_sem.npy"), lab)
    if inst is not None:
        np.save(os.path.join(d, "gt", "labels_inst.npy"), inst.astype(np.int32))
    ref_out = None
    if reference:
        ref_out = os.path.join("gt", "reference" + os.path.splitext(reference)[1])
        shutil.copyfile(reference, os.path.join(d, ref_out))

    u, c = np.unique(lab, return_counts=True)
    meta = {
        "dataset": dataset, "scene": scene, "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "points": int(len(lab)),
        "subsampling": {"voxel_m": VOXEL, "rule": "first real point per voxel, grid anchored at local origin",
                        "points_before": int(n_raw)} if VOXEL else None,
        "frame": {"units": "m", "up": "+Z", "local = raw - offset": [float(v) for v in offset]},
        "extent_m": [round(float(v), 3) for v in local.max(axis=0) - local.min(axis=0)],
        "has": {"rgb": rgb is not None, "intensity": intensity is not None, "instances": inst is not None,
                "reference_model": ref_out},
        "labels": {str(k): v for k, v in label_names.items()},
        "label_counts": {label_names.get(int(k), str(int(k))): int(n) for k, n in zip(u, c)},
        "raw_files": [source_name(p, root) for p in raw_files],
        "input_sha256": {"input/cloud.laz": sha256(cloud)},
        "licence": licence, "citation": citation, "notes": notes,
    }
    with open(os.path.join(d, "scene.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1, ensure_ascii=False)
    print(f"  {dataset}/{scene}: {len(lab):,} pts, extent {meta['extent_m']} m, labels {meta['label_counts']}")


def rgb_of(las):
    if "red" not in las.point_format.dimension_names:
        return None
    rgb = np.stack([las.red, las.green, las.blue], axis=1)
    return None if not rgb.any() else rgb


def japan_rc_bridges(root, only):
    for p in sorted(glob.glob(os.path.join(root, "raw", "japan_rc_bridges", "Bridge_*.las"))):
        scene = os.path.splitext(os.path.basename(p))[0]
        if only and scene not in only:
            continue
        las = laspy.read(p)
        xyz = np.stack([las.x, las.y, las.z], axis=1)
        write_scene(root, "japan_rc_bridges", scene, xyz, [0.0, 0.0, 0.0], np.asarray(las.classification),
                    JAPAN_LABELS, intensity=np.asarray(las.intensity), rgb=rgb_of(las), raw_files=[p],
                    licence="CC BY 4.0", citation="figshare 10.6084/m9.figshare.28091453",
                    notes="raw frame is already local (no georeference); semantic labels only")


def tum_facade(root, only):
    base = os.path.join(root, "raw", "tum_facade", "tum-facade")
    shift = {}
    for line in open(os.path.join(base, "SHIFT.txt"), encoding="utf-8", errors="replace").read().splitlines()[1:]:
        f = line.split()
        if len(f) >= 4:
            shift[f[0]] = [float(f[1]), float(f[2]), float(f[3])]
    ext = os.path.join(root, "extracted", "tum_facade")
    os.makedirs(ext, exist_ok=True)
    for a in sorted(glob.glob(os.path.join(base, "pointclouds", "annotatedGlobalCRS", "*.7z"))):
        scene = os.path.splitext(os.path.basename(a))[0]                  # DEBY_LOD2_<id>
        if only and scene not in only:
            continue
        las_path = os.path.join(ext, scene + ".las")
        if not os.path.exists(las_path):
            subprocess.run([SEVEN_ZIP, "x", "-y", "-o" + ext, a], check=True, stdout=subprocess.DEVNULL)
        las = laspy.read(las_path)
        xyz = np.stack([las.x, las.y, las.z], axis=1)
        bid = scene.split("_")[-1]
        gml = os.path.join(root, "raw", "tum2twin_lod3", f"DEBY_LOD3_{bid}.gml")
        write_scene(root, "tum_facade", scene, xyz, shift[scene], np.asarray(las.classification), TUM_LABELS,
                    intensity=np.asarray(las.intensity), rgb=rgb_of(las),
                    reference=gml if os.path.exists(gml) else None, raw_files=[a] + ([gml] if os.path.exists(gml) else []),
                    licence="CC BY 4.0 (TUM-FAÇADE); TUM2TWIN LoD3 see gitlab.lrz.de/tum-gis/tum2twin-datasets",
                    citation="Wysocki et al. 2023, TUM-FAÇADE, mediaTUM 1636761",
                    notes="raw = EPSG:25832 (UTM32N); offset = SHIFT.txt; reference .gml is in EPSG:25832 coordinates (subtract the "
                          "offset); XY roughly coincide but the .gml Z is ~46.5 m lower (cloud: likely ellipsoidal, gml: DHHN "
                          "normal heights) -- register before BIM-level evaluation")


CRAS_LABELS = dict(enumerate(
    "unassigned ceiling floor wall door window desk chair cabinet mobile_cabinet shelf vents water_tank bin box "
    "board computer screen printer vest switch paper_dispenser alcohol_dispenser cable phone robot water_kettle "
    "stairs ladder oil_heater divider hanger fan water_dispenser".split()))


def voxel_keys(xyz, voxel):
    """int64 key per point for a voxel grid anchored at 0 (coordinates must be > -1e5 and < 1e5 m)."""
    ijk = np.floor(xyz / voxel).astype(np.int64) + (1 << 20)
    return (ijk[:, 0] << 42) | (ijk[:, 1] << 21) | ijk[:, 2]


def cras_lab(root, only):
    """584.7 M-point ASCII inside the zip, streamed through 7z; pre-thinned per chunk on the VOXEL grid."""
    voxel = VOXEL or 0.001
    import pandas as pd
    zip_path = os.path.join(root, "raw", "cras_lab", "craslabannotated.zip")
    proc = subprocess.Popen([SEVEN_ZIP, "e", "-so", zip_path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    proc.stdout.readline(), proc.stdout.readline()                       # '//X Y Z ...' and the point count
    keep, seen = [], 0
    reader = pd.read_csv(proc.stdout, sep=r"\s+", header=None, chunksize=10_000_000, engine="c",
                         dtype={0: np.float64, 1: np.float64, 2: np.float64, 3: np.uint8, 4: np.uint8,
                                5: np.uint8, 6: np.float32, 7: np.float32})
    for chunk in reader:
        a = chunk.to_numpy()
        seen += len(a)
        k = voxel_keys(a[:, :3], voxel)
        _, first = np.unique(k, return_index=True)
        keep.append((k[first], a[first]))
        print(f"    {seen / 1e6:.0f} M read, {sum(len(x[0]) for x in keep) / 1e6:.0f} M kept", flush=True)
    proc.wait()
    k = np.concatenate([x[0] for x in keep])
    a = np.concatenate([x[1] for x in keep])
    del keep
    _, first = np.unique(k, return_index=True)
    a = a[first]
    xyz = a[:, :3]
    offset = np.floor(xyz.min(axis=0))
    write_scene(root, "cras_lab", "craslab", xyz, offset, np.rint(a[:, 7]).astype(np.int16), CRAS_LABELS, n_raw=seen,
                intensity=np.clip(a[:, 6] * 65535, 0, 65535).astype(np.uint16), rgb=a[:, 3:6].astype(np.uint16) * 257,
                reference=os.path.join(root, "raw", "cras_lab", "craslabbim.ifc"),
                raw_files=[zip_path, os.path.join(root, "raw", "cras_lab", "craslabbim.ifc")],
                licence="CC BY 4.0", citation="Zenodo 10.5281/zenodo.7948116 (CRAS labs, FEUP)",
                notes=f"voxel-subsampled from {seen:,} points: first real point per {voxel} m voxel (labels exact); "
                      "source IFC (Revit 2023, IFC2X3); use the registered model for evaluation")


# LivingBIM instance files are named <class>_<i>.txt with free-text classes; fix typos, keep the rest verbatim.
LIVINGBIM_FIX = {"celiing": "ceiling", "stairs": "stair", "watterbottle": "waterbottle", "utility": "utilities"}


def livingbim(root, only):
    """Labelled cloud = union of the S3DIS-style instance files <room>_Slices/S<k>/<class>_<i>.txt.

    Label ids are assigned over one vocabulary shared by all rooms (sorted class names), written to
    benchmark/livingbim/vocabulary.json; fragment id = running index over (slice, file), merged into physical
    instances by livingbim_merge_slices()."""
    import re
    import zipfile
    import pandas as pd
    zips = sorted(glob.glob(os.path.join(root, "raw", "livingbim", "*.zip")))
    inst_re = re.compile(r"[\\/](S\d+)[\\/]([A-Za-z]+)_(\d+)\.txt$")

    def cls_of(name):
        c = name.lower()
        return LIVINGBIM_FIX.get(c, c)

    vocab = sorted({cls_of(m.group(2)) for z in zips for n in zipfile.ZipFile(z).namelist()
                    for m in [inst_re.search(n)] if m})
    ids = {c: i for i, c in enumerate(vocab)}
    os.makedirs(os.path.join(root, "benchmark", "livingbim"), exist_ok=True)
    with open(os.path.join(root, "benchmark", "livingbim", "vocabulary.json"), "w", encoding="utf-8") as f:
        json.dump({"labels": dict(enumerate(vocab)), "typo_fixes": LIVINGBIM_FIX}, f, indent=1)

    for z in zips:
        scene = os.path.splitext(os.path.basename(z))[0]
        if only and scene not in only:
            continue
        zf = zipfile.ZipFile(z)
        op = zf.open
        if any(i.compress_type not in (0, 8, 12, 14) for i in zf.infolist()):  # e.g. Deflate64: let 7-Zip extract
            ext = os.path.join(root, "extracted", "livingbim", scene + "_zip")
            if not os.path.exists(os.path.join(ext, ".done")):
                subprocess.run([SEVEN_ZIP, "x", "-y", "-o" + ext, z], check=True, stdout=subprocess.DEVNULL)
                open(os.path.join(ext, ".done"), "w").close()
            op = lambda info: open(os.path.join(ext, *re.split(r"[\\/]", info.filename)), "rb")  # noqa: E731
        members = sorted((m.group(1), m.group(2), int(m.group(3)), i) for i in zf.infolist()
                         for m in [inst_re.search(i.filename)] if m)
        xyz, rgb, inten, lab, inst, table = [], [], [], [], [], []
        for k, (sl, c, idx, info) in enumerate(members):
            with op(info) as f:
                a = pd.read_csv(f, sep=r"\s+", header=None, engine="c",
                                usecols=range(7)).to_numpy() if info.file_size else np.zeros((0, 7))
            xyz.append(a[:, :3]); rgb.append(a[:, 3:6]); inten.append(a[:, 6])
            lab.append(np.full(len(a), ids[cls_of(c)], np.int16)); inst.append(np.full(len(a), k, np.int32))
            table.append({"instance": k, "slice": sl, "file": info.filename, "class": cls_of(c), "points": len(a)})
        xyz, rgb, inten = np.concatenate(xyz), np.concatenate(rgb), np.concatenate(inten)
        d = os.path.join(root, "benchmark", "livingbim", scene)
        ifc = [i for i in zf.namelist() if i.lower().endswith(".ifc")]
        ref = None
        if ifc:
            os.makedirs(os.path.join(root, "extracted", "livingbim"), exist_ok=True)
            ref = os.path.join(root, "extracted", "livingbim", scene + ".ifc")
            with op(zf.getinfo(ifc[0])) as src, open(ref, "wb") as dst:
                shutil.copyfileobj(src, dst)
        # intensity in the files is a negative reflectance-like number (about -2100..-1800); stored shifted, raw in scene.json
        write_scene(root, "livingbim", scene, xyz, [0.0, 0.0, 0.0], np.concatenate(lab), dict(enumerate(vocab)),
                    intensity=np.clip(inten + 4096, 0, 65535).astype(np.uint16),
                    rgb=np.clip(rgb, 0, 255).astype(np.uint16) * 257, inst=np.concatenate(inst), reference=ref,
                    raw_files=[z], licence="CC BY 4.0", citation="Zenodo 10.5281/zenodo.17934615 (LivingBIM v2)",
                    notes="points = union of instance files (the unlabelled full .pts is not used); intensity = raw + 4096; "
                          "source IFC in its native frame; use the registered model for evaluation")
        with open(os.path.join(d, "gt", "instances.json"), "w", encoding="utf-8") as f:
            json.dump(table, f, indent=0)
        livingbim_merge_slices(d)
        pano = [i for i in zf.infolist() if "_pano" in i.filename and not i.is_dir()]
        if pano:
            img_dir = os.path.join(d, "input", "images")
            os.makedirs(img_dir, exist_ok=True)
            for i in pano:  # panoramas + their pose files (position/orientation, same local frame)
                with op(i) as src, open(os.path.join(img_dir, os.path.basename(i.filename)), "wb") as dst:
                    shutil.copyfileobj(src, dst)


# Each LivingBIM room was cut into axis-parallel slices S<k> that were annotated one by one, so an element crossing
# a cut comes as one fragment (file) per slice. Merge rule (datasets/README.md, livingbim):
SLICE_TOUCH_M = 0.03     # two fragments touch when >= SLICE_TOUCH_MIN points of each lie within this of the other
SLICE_TOUCH_MIN = 3
SLICE_BAND_M = 0.15      # local plane fit on the points within this of the contact
SLICE_MAX_ANGLE = 20.0   # deg; two locally planar fragments meeting at a larger angle are different faces (a corner)


def _touch(a, b, r=SLICE_TOUCH_M):
    """(points of a within r of b, points of b within r of a) as boolean masks, or None if the boxes are apart."""
    from scipy.spatial import cKDTree
    lo, hi = np.maximum(a.min(0), b.min(0)) - r, np.minimum(a.max(0), b.max(0)) + r
    if np.any(lo > hi):
        return None
    ia = np.flatnonzero(np.all((a >= lo) & (a <= hi), axis=1))
    ib = np.flatnonzero(np.all((b >= lo) & (b <= hi), axis=1))
    if not len(ia) or not len(ib):
        return None
    ca, cb = np.zeros(len(a), bool), np.zeros(len(b), bool)
    ca[ia] = cKDTree(b[ib]).query(a[ia], distance_upper_bound=r)[0] <= r
    cb[ib] = cKDTree(a[ia]).query(b[ib], distance_upper_bound=r)[0] <= r
    return ca, cb


def _local_normal(p, contact, rng):
    """Normal of p near the contact if that part of p is planar (smallest PCA eigenvalue < 5 % of the middle one)."""
    from scipy.spatial import cKDTree
    box = np.all((p >= contact.min(0) - SLICE_BAND_M) & (p <= contact.max(0) + SLICE_BAND_M), axis=1)
    q = p[box]
    q = q[cKDTree(contact).query(q, distance_upper_bound=SLICE_BAND_M)[0] <= SLICE_BAND_M]
    if len(q) > 4000:
        q = q[rng.choice(len(q), 4000, replace=False)]
    if len(q) < 10:
        return None
    w, v = np.linalg.eigh(np.cov((q - q.mean(0)).T))
    return v[:, 0] if w[0] < 0.05 * w[1] else None


def livingbim_merge_slices(scene_dir):
    """Merge LivingBIM slice fragments into one instance id per physical element.

    Links: two fragments of the same class in different slices that touch (SLICE_TOUCH_*), unless both are locally
    planar at the contact and meet at more than SLICE_MAX_ANGLE (perpendicular faces at a corner on the cut).
    Links are applied strongest first (mutual contact points) and transitively, except that a link is skipped when
    it would join two fragments of the same slice that touch each other: the annotators split those on purpose
    (e.g. wall bands at different heights). Same-slice fragments that do not touch may join (a ring-shaped ceiling
    the cut divides into two pieces). Reads gt/labels_inst_fragments.npy and the fragments listed in
    gt/instances.json (or, straight after livingbim(), the per-file table and gt/labels_inst.npy); writes
    gt/labels_inst.npy, gt/instances.json and scene.json -> instance_merge. Idempotent."""
    gt = os.path.join(scene_dir, "gt")
    table = json.load(open(os.path.join(gt, "instances.json"), encoding="utf-8"))
    fpath = os.path.join(gt, "labels_inst_fragments.npy")
    if table and "fragments" not in table[0]:            # per-file table: labels_inst.npy holds fragment ids
        frags = [{"fragment": r["instance"], "slice": r["slice"], "file": r["file"], "class": r["class"],
                  "points_raw": r["points"]} for r in table]
        fl = np.load(os.path.join(gt, "labels_inst.npy"))
        assert fl.max() < 2 ** 15
        np.save(fpath, fl.astype(np.int16))
    else:
        frags = sorted((dict({"class": r["class"]}, **f) for r in table for f in r["fragments"]),
                       key=lambda f: f["fragment"])
    fl = np.load(fpath).astype(np.int64)
    las = laspy.read(os.path.join(scene_dir, "input", "cloud.laz"))
    xyz = np.stack([las.x, las.y, las.z], axis=1)
    if len(fl) != len(xyz):
        raise ValueError(f"{scene_dir}: {len(fl)} fragment labels for {len(xyz)} points")
    order = np.argsort(fl, kind="stable")
    ids = np.array([f["fragment"] for f in frags])
    lo, hi = np.searchsorted(fl[order], ids), np.searchsorted(fl[order], ids, side="right")
    pts = {k: xyz[order[a:b]] for k, a, b in zip(ids, lo, hi) if b > a}
    info = {f["fragment"]: f for f in frags}
    rng = np.random.default_rng(0)

    links, corners = [], 0
    keys = sorted(pts)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if info[a]["class"] != info[b]["class"] or info[a]["slice"] == info[b]["slice"]:
                continue
            t = _touch(pts[a], pts[b])
            if t is None or min(t[0].sum(), t[1].sum()) < SLICE_TOUCH_MIN:
                continue
            contact = np.vstack([pts[a][t[0]], pts[b][t[1]]])
            na, nb = _local_normal(pts[a], contact, rng), _local_normal(pts[b], contact, rng)
            if na is not None and nb is not None and np.degrees(np.arccos(min(1.0, abs(na @ nb)))) > SLICE_MAX_ANGLE:
                corners += 1
                continue
            links.append((-int(min(t[0].sum(), t[1].sum())), a, b))

    group = {k: [k] for k in keys}
    touching = {}

    def touch_in_slice(a, b):
        if (a, b) not in touching:
            t = _touch(pts[a], pts[b])
            touching[a, b] = t is not None and min(t[0].sum(), t[1].sum()) >= SLICE_TOUCH_MIN
        return touching[a, b]

    merged = split = 0
    for _, a, b in sorted(links):
        ga, gb = group[a], group[b]
        if ga is gb:
            continue
        if any(info[x]["slice"] == info[y]["slice"] and touch_in_slice(min(x, y), max(x, y)) for x in ga for y in gb):
            split += 1
            continue
        ga.extend(gb)
        for k in gb:
            group[k] = ga
        merged += 1

    groups = sorted({id(g): sorted(g) for g in group.values()}.values())
    lut = np.full(int(fl.max()) + 1, -1, np.int64)
    out = []
    for i, g in enumerate(groups):
        lut[g] = i
        out.append({"instance": i, "class": info[g[0]]["class"], "points": int(sum(len(pts[k]) for k in g)),
                    "slices": sorted({info[k]["slice"] for k in g}, key=lambda s: int(s[1:])),
                    "fragments": [{"fragment": int(k), "slice": info[k]["slice"], "file": info[k]["file"],
                                   "points_raw": info[k]["points_raw"], "points": len(pts[k])} for k in g]})
    empty = [{"fragment": int(f["fragment"]), "slice": f["slice"], "file": f["file"], "class": f["class"],
              "points_raw": f["points_raw"], "points": 0} for f in frags if f["fragment"] not in pts]
    if empty:   # no point left after the voxel thinning: kept in the table, no instance id
        out.append({"instance": -1, "class": None, "points": 0, "slices": [], "fragments": empty})
    inst = np.where(fl >= 0, lut[np.maximum(fl, 0)], -1)
    np.save(os.path.join(gt, "labels_inst.npy"), inst.astype(np.int32))
    with open(os.path.join(gt, "instances.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=0)
    sj = os.path.join(scene_dir, "scene.json")
    meta = json.load(open(sj, encoding="utf-8"))
    meta["instance_merge"] = {
        "rule": "S3DIS slice fragments of the same class that touch across a slice cut are one instance "
                "(datasets/README.md, livingbim); fragment ids in gt/labels_inst_fragments.npy",
        "params": {"touch_m": SLICE_TOUCH_M, "touch_min_points": SLICE_TOUCH_MIN, "plane_band_m": SLICE_BAND_M,
                   "max_angle_deg": SLICE_MAX_ANGLE},
        "fragments": len(frags), "fragments_empty_after_thinning": len(empty), "instances": len(groups),
        "links_merged": merged, "links_rejected": {"corner": corners, "split_within_slice": split}}
    json.dump(meta, open(sj, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    cnt = lambda c, rows: sum(r["class"] == c for r in rows)  # noqa: E731
    print(f"  livingbim/{meta['scene']}: {len(frags)} slice fragments -> {len(groups)} instances "
          f"({merged} links merged; rejected {corners} corner, {split} within-slice split); floor "
          f"{cnt('floor', frags)} -> {cnt('floor', out)}, ceiling {cnt('ceiling', frags)} -> {cnt('ceiling', out)}, "
          f"wall {cnt('wall', frags)} -> {cnt('wall', out)}", flush=True)
    return meta["instance_merge"]


# Label ids of the DeKH .npy files (HumanTech ontology, Kaufmann et al., EC3 2023; full id table not public).
# 4/8/11 (and 1 = slab, absent in DeKH) are confirmed by HumanTech's own IFC->label code:
# github.com/humantecheu/openbimxd, openbimxd/ifctolabel/ifctolabel.py (IfcSlab 1, IfcWall 4, IfcDoor 8,
# IfcWindow 11). 2/3 are inferred from geometry (z ~ 0 / at ceiling height, normal vertical) and fit the
# guideline's order slab, floor, ceiling, wall. Every other id stays "class_<id>" until the authors confirm it.
DEKH_LABELS = {1: "slab", 2: "floor", 3: "ceiling", 4: "wall", 8: "door", 11: "window"}
DEKH_CHUNK = 20_000_000


def dekh(root, only):
    """Buildings/<B>/[<floor>/]DeKH_*.laz + aligned float32 .npy labels; GT IFC per building
    (building A: one IFC for both floors); BIMStruct3D prediction IFC kept as gt/baseline_bimstruct3d.ifc.
    Scenes have 0.36-0.51 G points, so they are read in chunks and pre-thinned on the VOXEL grid."""
    base = os.path.join(root, "raw", "dekh", "Buildings")
    for laz in sorted(glob.glob(os.path.join(base, "**", "DeKH_*.laz"), recursive=True)):
        scene = os.path.splitext(os.path.basename(laz))[0]                 # DeKH_A_1st_floor, DeKH_B_ICU, ...
        if only and scene not in only:
            continue
        stem = os.path.splitext(laz)[0]
        labels_all = np.load(stem + ".npy", mmap_mode="r")
        keep, seen = [], 0
        with laspy.open(laz) as f:
            n = f.header.point_count
            if len(labels_all) != n:
                raise RuntimeError(f"{scene}: {len(labels_all)} labels for {n} points")
            offset = np.floor(f.header.mins)
            has_i = "intensity" in f.header.point_format.dimension_names
            for pts in f.chunk_iterator(DEKH_CHUNK):
                xyz = np.stack([pts.x, pts.y, pts.z], axis=1)
                lab = np.asarray(labels_all[seen:seen + len(xyz)])
                if not np.all(lab == np.rint(lab)):
                    raise RuntimeError(f"{scene}: non-integer labels in {stem}.npy")
                rgb = np.stack([pts.red, pts.green, pts.blue], axis=1)
                inten = np.asarray(pts.intensity) if has_i else np.zeros(len(xyz), np.uint16)
                seen += len(xyz)
                if VOXEL:
                    k = voxel_keys(xyz - offset, VOXEL)
                    _, first = np.unique(k, return_index=True)
                    xyz, lab, rgb, inten = xyz[first], lab[first], rgb[first], inten[first]
                keep.append((xyz, np.rint(lab).astype(np.int16), rgb, inten))
                print(f"    {scene}: {seen / 1e6:.0f}/{n / 1e6:.0f} M read, "
                      f"{sum(len(x[0]) for x in keep) / 1e6:.0f} M kept", flush=True)
        xyz, lab, rgb, inten = (np.concatenate([x[i] for x in keep]) for i in range(4))
        del keep
        building = scene.split("_")[1]
        gt_ifc = os.path.join(base, building, f"DeKH_{building}.ifc")
        if not os.path.exists(gt_ifc):
            gt_ifc = stem + ".ifc"
        pred = sorted(glob.glob(stem + "_pred_*.ifc"))
        names = {int(v): DEKH_LABELS.get(int(v), f"class_{int(v)}") for v in np.unique(lab)}
        write_scene(root, "dekh", scene, xyz, offset, lab, names, n_raw=n,
                    intensity=inten if has_i else None, rgb=None if not rgb.any() else rgb,
                    reference=gt_ifc if os.path.exists(gt_ifc) else None,
                    raw_files=[laz, stem + ".npy"] + ([gt_ifc] if os.path.exists(gt_ifc) else []) + pred,
                    licence="CC BY-NC-SA 4.0", citation="Chamseddine et al., BIMStruct3D, EC3 2026 (DeKH dataset)",
                    notes="labels from the aligned .npy (float32 -> int16); ids 4/8/11 confirmed by HumanTech's "
                          "openbimxd ifctolabel.py, 2/3 inferred from geometry, all other ids are placeholders "
                          "(class_<id>) -- the ontology id table (Kaufmann et al. 2023) is not public; building "
                          "A's GT IFC covers both floors (crop per storey); GT IFC is in the cloud's frame "
                          "(bboxes agree to ~0.1-0.3 m)")
        if pred:  # published baseline, evaluator side only
            shutil.copyfile(pred[-1], os.path.join(root, "benchmark", "dekh", scene, "gt", "baseline_bimstruct3d.ifc"))


# Table 2 of the STSD README (github.com/lichking2017/STSD, img/fig1.png); ids = LAS classification.
STSD_LABELS = {0: "tunnel wall", 1: "rail track", 2: "power track", 3: "walkway", 4: "pipe", 5: "cable",
               6: "attachment", 7: "person", 8: "big bolt hole", 9: "small bolt hole", 10: "signal line",
               11: "joint"}
STSD_TYPES = {"rec": "quasi-rectangular", "horse": "horseshoe", "round": "circular"}


def stsd(root, only, source=None):
    """One scene per ~10 m LAS segment (<type>-<line>-<section>_<part>.las, 264 in total), read from the zip.
    Projected channel images (H, intensity, Z) go to input/images, label images to gt/images."""
    import re
    import zipfile
    zip_path = source or os.path.join(root, "raw", "stsd", "STSD v 1.1.zip")
    zf = zipfile.ZipFile(zip_path)
    names = zf.namelist()
    for n in sorted(x for x in names if re.search(r"/las/[^/]+\.las$", x)):
        scene = os.path.splitext(n.split("/")[-1])[0]                     # e.g. rec-1-13_1
        if only and scene not in only:
            continue
        with zf.open(n) as f:
            las = laspy.read(f)
        xyz = np.stack([las.x, las.y, las.z], axis=1)
        kind = STSD_TYPES[scene.split("-")[0]]
        write_scene(root, "stsd", scene, xyz, np.floor(xyz.min(axis=0)), np.asarray(las.classification),
                    STSD_LABELS, intensity=np.asarray(las.intensity), rgb=rgb_of(las), raw_files=[zip_path],
                    licence="see the STSD data request terms (github.com/lichking2017/STSD)",
                    citation="STSD v1.1, subway tunnel segmentation dataset (github.com/lichking2017/STSD)",
                    notes=f"{kind} shield/subway tunnel, ~10 m segment, rail mobile mapping (rMMS); no rgb; "
                          "extra LAS dims inx/iny/inz/index2d (image unrolling) and gps_time (all 0) dropped; "
                          "no reference model, semantic labels only")
        d = os.path.join(root, "benchmark", "stsd", scene)
        for sub, side in (("H", "input"), ("intensity", "input"), ("z", "input"),
                          ("label", "gt"), ("label show", "gt")):
            for m in names:
                base = m.split("/")[-1]
                if f"/img/{sub}/" in m and base in (f"{scene}.png", f"{scene}_label_show.png"):
                    out = os.path.join(d, side, "images")
                    os.makedirs(out, exist_ok=True)
                    with zf.open(m) as src, open(os.path.join(out, f"{sub.replace(' ', '_')}.png"), "wb") as dst:
                        shutil.copyfileobj(src, dst)


# BIMNet data_organization.md; ids = last column of point_cloud/*.txt.
BIMNET_LABELS = {0: "wall", 1: "slab", 2: "beam", 3: "column", 4: "door", 5: "window", 6: "stair", 7: "railing",
                 8: "lighting", 9: "furniture", 10: "sanitary", 11: "equipment", 12: "object", 13: "other"}
# mat_pc2obj maps the cloud into the per-element OBJ frame (Y-up); the IFC is Z-up: ifc = (x, -z, y) of obj.
OBJ_TO_IFC = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], dtype=np.float64)


def bimnet(root, only, source=None):
    """raw/bimnet/BIMNet_release/ = the original BIMNet release folder:
    point_cloud/<split>/<Matterport id>[_<floor>].txt (x y z r g b label), ifc/<split>/<id>.ifc,
    mat_pc2obj/<split>/<id>.txt. Scene id = BIMNet's short id (first 3 characters of the Matterport id, lower
    case, + floor suffix). The cloud is moved into the IFC frame (OBJ_TO_IFC @ mat_pc2obj: translation only,
    except ac2 with a 1.15 deg yaw), so gt/reference.ifc is aligned with it."""
    import re
    import pandas as pd
    base = source or os.path.join(root, "raw", "bimnet", "BIMNet_release")
    clouds = sorted(glob.glob(os.path.join(base, "point_cloud", "*", "*.txt")))
    if not clouds:
        raise RuntimeError(f"no point clouds in {base}/point_cloud/<train|test>/ -- download them first")
    for txt in clouds:
        split = os.path.basename(os.path.dirname(txt))
        m = re.match(r"^([A-Za-z0-9]{3})[A-Za-z0-9]*?(_\d+)?\.txt$", os.path.basename(txt))
        scene = m.group(1).lower() + (m.group(2) or "")
        if only and scene not in only:
            continue
        mat = os.path.join(base, "mat_pc2obj", split, f"{scene}.txt")
        ifc = os.path.join(base, "ifc", split, f"{scene}.ifc")
        M = np.array([[float(v) for v in l.split()] for l in open(mat, encoding="utf-8").read().splitlines() if l.strip()])
        T = OBJ_TO_IFC @ M
        a = pd.read_csv(txt, sep=r"\s+", header=None, engine="c", usecols=range(7)).to_numpy()
        xyz = a[:, :3] @ T[:3, :3].T + T[:3, 3]
        offset = np.floor(xyz.min(axis=0))
        rgb = a[:, 3:6]
        rgb = (rgb * 255 if rgb.max() <= 1.0 else rgb).clip(0, 255).astype(np.uint16) * 257
        write_scene(root, "bimnet", scene, xyz, offset, np.rint(a[:, 6]).astype(np.int16), BIMNET_LABELS,
                    rgb=rgb, reference=ifc, raw_files=[txt, mat, ifc],
                    licence="Matterport3D Terms of Use for source data; MIT for BIMNet's own contribution. "
                            "Obtain Matterport3D approval and submit it to BIMNet to request access.",
                    citation="BIMNet, Automation in Construction 2025, "
                             "sciencedirect.com/science/article/pii/S0926580525001360",
                    notes=f"BIMNet {split} split; cloud transformed into the IFC frame with OBJ_TO_IFC @ mat_pc2obj = "
                          f"{np.round(T, 6).tolist()} (then local offset); reference.ifc is aligned with input/cloud.laz "
                          "after adding the offset; Revit-exported IFC2X3")


# README of github.com/mvg-inatech/3d_bridge_segmentation (class table; point counts match the release).
SEMANTIC_BRIDGE_LABELS = {0: "unlabeled", 1: "ground", 2: "high vegetation", 3: "abutment", 4: "superstructure",
                          5: "top surface", 6: "railing", 7: "traffic sign", 8: "pillar"}
SEMANTIC_BRIDGE_SENSORS = {"cb_faro": "Cambridge, FARO TLS", "fr_rtc": "Germany, Leica RTC360 TLS",
                           "fr_blk": "Germany, Leica BLK2GO handheld MLS (labels transferred from the TLS annotation)"}


def read_ply_blocks(f):
    """SemanticBridge PLY: binary LE, separate elements points (3 f4) / color (3 u1) / label (u1) of equal length."""
    hdr = b""
    while not hdr.endswith(b"end_header\n"):
        line = f.readline()
        if not line:
            raise RuntimeError("PLY header not terminated")
        hdr += line
    elems = [l.split() for l in hdr.split(b"\n") if l.startswith(b"element")]
    if [e[1] for e in elems] != [b"points", b"color", b"label"] or len({e[2] for e in elems}) != 1:
        raise RuntimeError(f"unexpected PLY layout: {elems}")
    n = int(elems[0][2])
    xyz = np.frombuffer(f.read(12 * n), "<f4").reshape(n, 3).astype(np.float64)
    rgb = np.frombuffer(f.read(3 * n), "u1").reshape(n, 3).astype(np.uint16) * 257
    lab = np.frombuffer(f.read(n), "u1").astype(np.int16)
    if len(lab) != n:
        raise RuntimeError("PLY truncated")
    return xyz, rgb, lab


def semantic_bridge(root, only):
    """tls_dataset.zip ({train,val}/bridge_<n>_{cb_faro,fr_rtc}.ply) and mls_data.zip ([val/]bridge_<n>_fr_blk.ply),
    read in place. One scene per file; bridges 13/17/19 exist as TLS and MLS scenes of the same structure."""
    import zipfile
    for zname in ("tls_dataset.zip", "mls_data.zip"):
        zip_path = os.path.join(root, "raw", "semantic_bridge", zname)
        zf = zipfile.ZipFile(zip_path)
        for n in sorted(x for x in zf.namelist() if x.endswith(".ply")):
            scene = os.path.splitext(n.split("/")[-1])[0]
            if only and scene not in only:
                continue
            with zf.open(n) as f:
                xyz, rgb, lab = read_ply_blocks(f)
            split = "test" if n.startswith("val/") or scene.split("_")[1] in ("1", "7", "13", "17", "19") else "train"
            sensor = SEMANTIC_BRIDGE_SENSORS["_".join(scene.split("_")[2:])]
            write_scene(root, "semantic_bridge", scene, xyz, np.floor(xyz.min(axis=0)), lab, SEMANTIC_BRIDGE_LABELS,
                        rgb=rgb, raw_files=[zip_path], licence="CC BY 4.0 (Zenodo 18738225; the HF mirror says CC BY-NC 4.0)",
                        citation="Kellner et al., SemanticBridge, Developments in the Built Environment 26 (2026) 100912",
                        notes=f"{sensor}; published split: {split}; release is already on a 1 cm voxel grid; local "
                              "frame, no georeference; no intensity; semantic labels only, no reference model")


# UGD ships one file per class and area (<class>.txt); ids are ours, in the order of the paper's class list.
UGD_LABELS = dict(enumerate("wall pillar ceiling floor door airduct cabletray pipe lamp firehydrant".split()))


def ugd(root, only):
    """UGD.zip: UGD_Scene<g>/Area_<a>/HMB_<a>/Anno[n]tations/<class>.txt (x y z r g b), S3DIS-style but one file
    per class (no instances). Scene = ugd<g>_area<a>. Files are up to 1.1 GB of text, so each is pre-thinned on
    the VOXEL grid (anchored at 0; the integer-metre offset keeps the grid) before write_scene."""
    import re
    import zipfile
    import pandas as pd
    voxel = VOXEL or 0.001
    zip_path = os.path.join(root, "raw", "ugd", "UGD.zip")
    zf = zipfile.ZipFile(zip_path)
    ids = {v: k for k, v in UGD_LABELS.items()}
    areas = {}
    for n in zf.namelist():
        m = re.match(r"UGD_Scene(\d)/Area_(\d+)/[^/]+/Ann[a-z]+/([a-z]+)\.txt$", n)
        if m:
            areas.setdefault(f"ugd{m.group(1)}_area{m.group(2)}", []).append((m.group(3), n))
    for scene, members in sorted(areas.items()):
        if only and scene not in only:
            continue
        keys, pts, lab, seen = [], [], [], 0
        for cls, n in sorted(members):
            with zf.open(n) as f:
                for chunk in pd.read_csv(f, sep=r"\s+", header=None, engine="c", usecols=range(6),
                                         chunksize=10_000_000, dtype=np.float64):
                    a = chunk.to_numpy()
                    seen += len(a)
                    k = voxel_keys(a[:, :3], voxel)
                    _, first = np.unique(k, return_index=True)
                    keys.append(k[first]); pts.append(a[first]); lab.append(np.full(len(first), ids[cls], np.int16))
            print(f"    {scene}/{cls}: {seen / 1e6:.0f} M read", flush=True)
        k, a, lab = np.concatenate(keys), np.concatenate(pts), np.concatenate(lab)
        del keys, pts
        _, first = np.unique(k, return_index=True)    # a voxel shared by two classes keeps the first class file's point
        a, lab = a[first], lab[first]
        write_scene(root, "ugd", scene, a[:, :3], np.floor(a[:, :3].min(axis=0)), lab, UGD_LABELS, n_raw=seen,
                    rgb=a[:, 3:6].clip(0, 255).astype(np.uint16) * 257, raw_files=[zip_path],
                    licence="CC BY 4.0", citation="Yue et al., UGD, Computer-Aided Civil and Infrastructure Engineering "
                                                  "2025, doi 10.1111/mice.70020 (Zenodo 10.5281/zenodo.15619435)",
                    notes=("garage 1: completed" if scene.startswith("ugd1") else "garage 2: under construction") +
                          " (Yue et al. 2025); TLS; points = union of the per-class files (no unlabelled points, no intensity); "
                          "label ids assigned here (UGD_LABELS); semantic only, no reference model")


# Mérizette et al., 3DSES (arXiv 2501.17534), Gold and Silver/Bronze class tables.
DSES_GOLD = dict(enumerate(["column", "components", "covering", "damper", "door", "exit sign", "fire terminal",
                            "furniture", "heater", "lamp", "outlet", "railing", "slab", "stair", "switch", "wall",
                            "window", "clutter"]))
DSES_SILVER = dict(enumerate(["column", "covering", "door", "exit sign", "heater", "lamp", "railing", "slab", "stair",
                              "wall", "window", "clutter"]))
DSES_CAD_SHIFT = [487000.0, 6772000.0, 0.0]   # scan frame = Lambert-93 (CAD) minus this (wall check in README)


def dses(root, only):
    """3DSES.zip: {Gold,Silver,Bronze}/S<n>.npy, float64 columns x y z r g b intensity label [pseudo_label]
    (Gold/Silver: col 7 = manual label, col 8 = CAD pseudo-label; Bronze: col 7 = pseudo-label only).
    One scene per scan, best tier wins (Gold > Silver > Bronze); 3DSES_test_area.zip (S170/S171/S180) has no
    labels (hidden for the Codabench challenge) and is skipped. All scans share one frame with the CAD OBJ
    (one mesh group per IFC class), which is copied once to benchmark/3dses/_reference_cad.obj and hard-linked
    into every scene's gt/."""
    import zipfile
    zip_path = os.path.join(root, "raw", "3dses", "3DSES.zip")
    obj = os.path.join(root, "raw", "3dses", "3DSES_cad_model.obj")
    zf = zipfile.ZipFile(zip_path)
    tiers = {}
    for tier in ("Bronze", "Silver", "Gold"):                         # later tiers overwrite earlier ones
        for n in zf.namelist():
            if n.startswith(tier + "/") and n.endswith(".npy"):
                tiers[os.path.splitext(n.split("/")[-1])[0]] = (tier, n)
    shared = os.path.join(root, "benchmark", "3dses", "_reference_cad.obj")
    if not os.path.exists(shared):
        os.makedirs(os.path.dirname(shared), exist_ok=True)
        shutil.copyfile(obj, shared)
    for scan, (tier, n) in sorted(tiers.items()):
        scene = f"{tier.lower()}_{scan}"
        if only and scene not in only and scan not in only:
            continue
        with zf.open(n) as f:
            a = np.load(f)
        names = DSES_GOLD if tier == "Gold" else DSES_SILVER
        xyz = a[:, :3]
        offset = np.floor(xyz.min(axis=0))
        write_scene(root, "3dses", scene, xyz, offset, np.rint(a[:, 7]).astype(np.int16), names,
                    intensity=(a[:, 6].clip(0, 1) * 65535).astype(np.uint16),
                    rgb=a[:, 3:6].clip(0, 255).astype(np.uint16) * 257, raw_files=[zip_path, obj],
                    licence="CC BY-SA 4.0", citation="Mérizette et al., 3DSES, arXiv 2501.17534 (Zenodo 13323342)",
                    notes=f"{tier} tier: " + {"Gold": "manual labels, 18 classes",
                                              "Silver": "manual labels, 12 classes",
                                              "Bronze": "CAD pseudo-labels only (~95 % OA), 12 classes"}[tier]
                          + "; single TLS station of a georeferenced multi-scan survey (all scans share one frame); "
                            f"gt/reference.obj = CAD model in Lambert-93: local = obj - {DSES_CAD_SHIFT} - offset; "
                            "one mesh group per IFC class (no instances)")
        d = os.path.join(root, "benchmark", "3dses", scene)
        if tier != "Bronze":                                          # evaluator copy of the CAD pseudo-labels
            np.save(os.path.join(d, "gt", "labels_pseudo.npy"), np.rint(a[:, 8]).astype(np.int16)[
                np.unique(voxel_keys(xyz - offset, VOXEL), return_index=True)[1]] if VOXEL else np.rint(a[:, 8]).astype(np.int16))
        ref = os.path.join(d, "gt", "reference.obj")
        if os.path.exists(ref):
            os.remove(ref)
        os.link(shared, ref)
        meta_path = os.path.join(d, "scene.json")
        meta = json.load(open(meta_path, encoding="utf-8"))
        meta["has"]["reference_model"] = "gt/reference.obj"
        meta["frame"]["reference_shift"] = DSES_CAD_SHIFT
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=1, ensure_ascii=False)


# ArCH classes as listed on Zenodo 14626611 (Pellis et al., Data in Brief 60, 2025).
HERITAGE_LABELS = dict(enumerate(["arch", "column", "moulding", "floor", "door/window", "wall", "stair", "vault",
                                  "roof", "other", "background"]))   # 10: documented for the label images


def heritage_arch(root, only):
    """<k>_<ID>.rar: <k>_<ID>/2_PointCloud/1_point_cloud.txt ('//X Y Z R G B label Nx Ny Nz'),
    2_PointCloud/2_transformation_matrix.txt, 1_Images/{1_RGB,2_labels,3_camera_info}/. The cloud is streamed out of
    the RAR with 7-Zip and pre-thinned on the VOXEL grid; photos + camera parameters + the transformation matrix go
    to input/images/, label images to gt/images/."""
    import pandas as pd
    voxel = VOXEL or 0.001
    for rar in sorted(glob.glob(os.path.join(root, "raw", "heritage_arch", "*.rar"))):
        scene = os.path.splitext(os.path.basename(rar))[0]           # 1_SC, 2_OSA, ...
        if only and scene not in only:
            continue
        proc = subprocess.Popen([SEVEN_ZIP, "e", "-so", rar, f"{scene}\\2_PointCloud\\1_point_cloud.txt"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        header = proc.stdout.readline().decode("ascii", "replace")
        if not header.startswith("//X Y Z R G B ") or len(header.split()) < 7:   # 1_SC: "Scalar_field"; 3_SS: no normals
            raise RuntimeError(f"{scene}: unexpected header {header!r}")
        keys, pts, seen = [], [], 0
        for chunk in pd.read_csv(proc.stdout, sep=r"\s+", header=None, engine="c", usecols=range(7),
                                 chunksize=10_000_000, dtype=np.float64):
            a = chunk.to_numpy()
            seen += len(a)
            k = voxel_keys(a[:, :3], voxel)
            _, first = np.unique(k, return_index=True)
            keys.append(k[first]); pts.append(a[first])
            print(f"    {scene}: {seen / 1e6:.0f} M read", flush=True)
        if proc.wait():
            raise RuntimeError(f"7-Zip failed on {rar}")
        k, a = np.concatenate(keys), np.concatenate(pts)
        del keys, pts
        a = a[np.unique(k, return_index=True)[1]]
        write_scene(root, "heritage_arch", scene, a[:, :3], np.floor(a[:, :3].min(axis=0)),
                    np.rint(a[:, 6]).astype(np.int16), HERITAGE_LABELS, n_raw=seen,
                    rgb=a[:, 3:6].clip(0, 255).astype(np.uint16) * 257, raw_files=[rar], licence="CC BY 4.0",
                    citation="Pellis et al., A photogrammetric image-point dataset for the semantic segmentation of "
                             "heritage buildings, Data in Brief 60 (2025) 111661 (Zenodo 10.5281/zenodo.14626611)",
                    notes="photogrammetric (SfM/MVS) cloud, scaled into a local metric frame by ICP to a TLS cloud; "
                          "label 10 'background' also occurs in the clouds (not a building element); normals in the "
                          "raw file not used; input/images/ = RGB photos, camera/ = interior + exterior orientation "
                          "and transformation_matrix.txt (3x4 similarity, scale ~1.3: photo frame -> raw cloud frame; "
                          "its inverse puts the cloud around the camera positions; checked on 5_CB); "
                          "gt/images/ = projected label images; semantic only, no reference model")
        d = os.path.join(root, "benchmark", "heritage_arch", scene)
        tmp = os.path.join(root, "extracted", "heritage_arch", scene)
        subprocess.run([SEVEN_ZIP, "x", "-y", "-o" + tmp, rar, f"{scene}\\1_Images\\*",
                        f"{scene}\\2_PointCloud\\2_transformation_matrix.txt"], check=True, stdout=subprocess.DEVNULL)
        src = os.path.join(tmp, scene)
        for sub, dst in (("1_RGB", os.path.join(d, "input", "images", "rgb")),
                         ("3_camera_info", os.path.join(d, "input", "images", "camera")),
                         ("2_labels", os.path.join(d, "gt", "images"))):
            if os.path.exists(dst):
                shutil.rmtree(dst)
            shutil.move(os.path.join(src, "1_Images", sub), dst)
        shutil.move(os.path.join(src, "2_PointCloud", "2_transformation_matrix.txt"),
                    os.path.join(d, "input", "images", "camera", "transformation_matrix.txt"))
        shutil.rmtree(tmp)


# S3DIS ReadMe: 12 building elements + clutter; ids ours, in the ReadMe's order (the usual S3DIS order). 17 files
# (areas 1, 2, 4, 6) are stairs_<i>.txt, not in the ReadMe; kept as their own class 13 (the common loaders, e.g.
# PointNet's indoor3d_util, fold them into clutter).
S3DIS_LABELS = dict(enumerate("ceiling floor wall beam column window door table chair sofa bookcase board clutter "
                              "stairs".split()))


def _s3dis_read(zf, info):
    """x y z r g b of one S3DIS txt member -> (n,6) float64 and the number of lines repaired. A few files carry
    stray control bytes inside numbers (ReadMe change log); those lines are cleaned to digits/sign/dot/space."""
    import io
    import re
    import pandas as pd
    raw = zf.read(info)
    try:
        return pd.read_csv(io.BytesIO(raw), sep=r"\s+", header=None, engine="c", usecols=range(6),
                           dtype=np.float64).to_numpy(), 0
    except (ValueError, pd.errors.ParserError):
        lines = raw.split(b"\n")
        bad = [i for i, l in enumerate(lines) if re.search(rb"[^0-9eE+\-. \t\r]", l)]
        for i in bad:
            lines[i] = re.sub(rb"[^0-9eE+\-. \t\r]", b"", lines[i])
        return pd.read_csv(io.BytesIO(b"\n".join(lines)), sep=r"\s+", header=None, engine="c", usecols=range(6),
                           dtype=np.float64).to_numpy(), len(bad)


def s3dis(root, only, source=None):
    """Stanford3dDataset_v1.2.zip (original version, area frame): Area_<a>/<room>/Annotations/<class>_<i>.txt
    (x y z r g b), one file per object instance; the room's own <room>.txt is the union of its files and is not read.
    One scene per area (area_<a>): all rooms in the area's frame, so a wall shared by two rooms has both faces.
    Instance id = running index over (room, file); gt/instances.json lists room, file and class per instance.
    Area_5/office_36 also has 'wall_3 (1).txt', a byte-identical copy of wall_3.txt: not matched, so skipped.
    Files are pre-thinned on the VOXEL grid (anchored at 0; the integer-metre offset keeps the grid)."""
    import re
    import zipfile
    voxel = VOXEL or 0.001
    zip_path = source or os.path.join(root, "raw", "s3dis", "Stanford3dDataset_v1.2.zip")
    zf = zipfile.ZipFile(zip_path)
    ids = {v: k for k, v in S3DIS_LABELS.items()}
    areas = {}
    for i in zf.infolist():
        m = re.search(r"(?:^|/)Area_(\d)/([^/]+)/Annotations/([A-Za-z]+)_(\d+)\.txt$", i.filename)
        if m and "__MACOSX" not in i.filename:
            areas.setdefault(f"area_{m.group(1)}", []).append((m.group(2), m.group(3), int(m.group(4)), i))
    for scene, members in sorted(areas.items()):
        if only and scene not in only:
            continue
        unknown = sorted({c for _, c, _, _ in members if c not in ids})
        if unknown:
            raise RuntimeError(f"{scene}: classes outside S3DIS_LABELS: {unknown}")
        keys, pts, lab, inst, table, seen, repaired = [], [], [], [], [], 0, []
        for k, (room, c, idx, info) in enumerate(sorted(members, key=lambda t: (t[0], t[1], t[2]))):
            a, nbad = _s3dis_read(zf, info)
            if nbad:
                repaired.append(f"{info.filename}: {nbad} line(s)")
            seen += len(a)
            kk = voxel_keys(a[:, :3], voxel)
            _, first = np.unique(kk, return_index=True)
            keys.append(kk[first]); pts.append(a[first])
            lab.append(np.full(len(first), ids[c], np.int16)); inst.append(np.full(len(first), k, np.int32))
            table.append({"instance": k, "room": room, "file": info.filename, "class": c, "points_raw": len(a)})
        print(f"    {scene}: {len(table)} instance files in {len({t['room'] for t in table})} rooms, "
              f"{seen / 1e6:.0f} M read", flush=True)
        k, a, lab, inst = (np.concatenate(x) for x in (keys, pts, lab, inst))
        del keys, pts
        _, first = np.unique(k, return_index=True)    # a voxel shared by two files keeps the first file's point
        a, lab, inst = a[first], lab[first], inst[first]
        write_scene(root, "s3dis", scene, a[:, :3], np.floor(a[:, :3].min(axis=0)), lab, S3DIS_LABELS, n_raw=seen,
                    rgb=a[:, 3:6].clip(0, 255).astype(np.uint16) * 257, inst=inst, raw_files=[zip_path],
                    licence="S3DIS terms of use (request form): non-commercial research and academic use only, "
                            "no redistribution in any format",
                    citation="Armeni et al., 3D Semantic Parsing of Large-Scale Indoor Spaces, CVPR 2016",
                    notes="Matterport RGB-D scans; original (non-rotated) version, all rooms of the area in one frame; "
                          "points = union of the per-instance annotation files (every point labelled, no intensity); "
                          "instances are per room (a wall between two rooms is one instance per room face); label "
                          "ids assigned here (S3DIS_LABELS); no reference model; buildings: 1 = areas 1, 3, 6 "
                          "(1 and 6 form a two-floor area), 2 = areas 2, 4, 3 = area 5 (ReadMe split)"
                          + (f"; repaired stray bytes: {'; '.join(repaired)}" if repaired else ""))
        d = os.path.join(root, "benchmark", "s3dis", scene)
        n_kept = np.bincount(inst, minlength=len(table))
        for t in table:
            t["points"] = int(n_kept[t["instance"]])
        with open(os.path.join(d, "gt", "instances.json"), "w", encoding="utf-8") as f:
            json.dump(table, f, indent=0)
        with open(os.path.join(d, "scene.json"), encoding="utf-8") as f:
            meta = json.load(f)
        meta["rooms"] = sorted({t["room"] for t in table})
        with open(os.path.join(d, "scene.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=1, ensure_ascii=False)


BSDTAR = os.environ.get("BSDTAR") or shutil.which("bsdtar") or "tar"   # libarchive with zstd (GNU tar from Git Bash has no zstd)
ROHBAU_PARTS = ("coord", "color", "intensity", "class", "instance", "sample_idx", "inv_sample_idx", "metadata")


def rohbau3d(root, only):
    """raw/rohbau3d/data/<component>/site_<s>.<component>.part<k>.tar.zst -> site_<s>/scene_<n>/<component>.npy.
    One scene per single-station scan (no poses between scans; scanner-local frame). Scans with > 15 M points were
    randomly subsampled for annotation: class/instance belong to coord[sample_idx] (inv_sample_idx propagates them to
    all points, approximately) -- only the exactly labelled subsample is used. Each site is extracted to
    extracted/rohbau3d/, processed and deleted again (the full set unpacks to several hundred GB)."""
    raw = os.path.join(root, "raw", "rohbau3d")
    reg = json.load(open(os.path.join(raw, "metadata", "class_registry.json"), encoding="utf-8"))
    names = {c["number"]: c["name"] for c in reg["classes"]}
    split = {sc: k for k, v in json.load(open(os.path.join(raw, "metadata", "data_split.json"), encoding="utf-8"))
             ["split"].items() for sites in [v["sites"]] for scs in sites.values() for sc in scs}
    listed = json.load(open(os.path.join(raw, "metadata", "pointcloud_file_list.json"), encoding="utf-8"))
    sites = sorted({os.path.basename(p).split(".")[0] for p in glob.glob(os.path.join(raw, "data", "class", "*.tar.zst"))})
    for site in sites:
        missing = [f for comp in ROHBAU_PARTS for f in listed.get(comp, []) if f.startswith(site + ".")
                   and not os.path.exists(os.path.join(raw, "data", comp, f))]
        if missing:
            print(f"  {site}: {len(missing)} archive(s) not downloaded yet ({missing[0]}, ...), skipped")
            continue
        todo = [sc for sc, _ in sorted(split.items()) if sc.startswith("scene_" + site[5:7])
                and (not only or sc in only or site in only)]
        if not todo:
            continue
        ext = os.path.join(root, "extracted", "rohbau3d")
        os.makedirs(ext, exist_ok=True)
        for comp in ROHBAU_PARTS:
            for a in sorted(glob.glob(os.path.join(raw, "data", comp, f"{site}.{comp}.part*.tar.zst"))):
                subprocess.run([BSDTAR, "-xf", a, "-C", ext], check=True)
        for sc in todo:
            d = os.path.join(ext, site, sc)
            if not os.path.isdir(d):
                print(f"  {site}/{sc}: not in the archives, skipped")
                continue
            xyz = np.load(os.path.join(d, "coord.npy")).astype(np.float64)
            lab = np.load(os.path.join(d, "class.npy")).astype(np.int16)
            inst = np.load(os.path.join(d, "instance.npy")).astype(np.int32)
            sel = np.load(os.path.join(d, "sample_idx.npy"))
            if not (len(xyz) == len(lab) == len(inst)):
                raise RuntimeError(f"{sc}: {len(xyz)} points, {len(lab)} labels, {len(inst)} instances")
            inv_path = os.path.join(d, "inv_sample_idx.npy")
            if len(sel) != len(xyz) and os.path.exists(inv_path):  # labels of unsampled points = their sample's label
                inv = np.load(inv_path)
                prop = float(np.mean(lab == lab[sel][inv]))
            else:
                prop = None
            inst[lab == 0] = -1                                        # instance of class None = no instance
            rgb = np.load(os.path.join(d, "color.npy")).astype(np.uint16) * 257
            inten = (np.load(os.path.join(d, "intensity.npy")).ravel().clip(0, 1) * 65535).astype(np.uint16)
            write_scene(root, "rohbau3d", f"{site}_{sc}", xyz, np.floor(xyz.min(axis=0)), lab, names,
                        intensity=inten, rgb=rgb, inst=inst, raw_files=glob.glob(os.path.join(raw, "data", "*", site + ".*")),
                        licence="CC BY 4.0", citation="Rauch & Braml, Rohbau3D, Sci Data 12, 1478 (2025); "
                                                      "open-data.unibw.de doi 10.60776/ZWJFI4",
                        notes=f"single-station TLS scan, scanner-local frame (no registration between the scans of a "
                              f"site); published split: {split[sc]}; "
                              + (f"annotated on a random subsample of {len(sel):,} of {len(xyz):,} points, the published "
                                 f"labels of the other points are propagated from it (agreement with inv_sample_idx: "
                                 f"{prop:.4f}); " if len(sel) != len(xyz) else "")
                              + "intensity = float 0..1 * 65535; normals not used")
            meta = json.load(open(os.path.join(d, "metadata.json"), encoding="utf-8"))
            with open(os.path.join(root, "benchmark", "rohbau3d", f"{site}_{sc}", "gt", "instances.json"), "w",
                      encoding="utf-8") as f:
                json.dump([{"instance": i["instanceNumber"], "class": i["className"], "class_id": i["classNumber"],
                            "points": i.get("contour", {}).get("pointCount")} for i in meta["instances"]], f, indent=0)
        shutil.rmtree(os.path.join(ext, site))


ADAPTERS = {"japan_rc_bridges": japan_rc_bridges, "tum_facade": tum_facade, "cras_lab": cras_lab,
            "livingbim": livingbim, "dekh": dekh, "stsd": stsd, "bimnet": bimnet, "semantic_bridge": semantic_bridge,
            "ugd": ugd, "rohbau3d": rohbau3d, "3dses": dses, "heritage_arch": heritage_arch, "s3dis": s3dis}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dataset", choices=sorted(ADAPTERS))
    ap.add_argument("--scene", action="append", default=[], help="only this scene (repeatable)")
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--voxel", type=float, default=VOXEL, help=f"subsampling voxel in m (default {VOXEL}; 0 = off)")
    ap.add_argument("--instances-only", action="store_true",
                    help="livingbim: only redo the slice-fragment merge of the prepared scenes (no raw data read)")
    a = ap.parse_args()
    if a.instances_only:
        if a.dataset != "livingbim":
            ap.error("--instances-only applies to livingbim only")
        for sj in sorted(glob.glob(os.path.join(a.root, "benchmark", "livingbim", "*", "scene.json"))):
            if not a.scene or os.path.basename(os.path.dirname(sj)) in a.scene:
                livingbim_merge_slices(os.path.dirname(sj))
        return 0
    globals()["VOXEL"] = a.voxel or None
    ADAPTERS[a.dataset](a.root, set(a.scene))
    return 0


if __name__ == "__main__":
    sys.exit(main())
