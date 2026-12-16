"""Build and verify the S2Bench v1 paper scenes from an authorized provider download."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

HERE = Path(__file__).resolve().parent
PROVIDERS = ("s3dis", "stsd", "bimnet")
SCENE_FILES = (
    "scene.json", "input/cloud.laz", "input/classes.json",
    "gt/labels_sem.npy", "gt/evaluator.json",
)


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def decoded_digest(path):
    """Hash point format, scales, offsets and ordered point records across LAZ encodings."""
    import laspy
    import numpy as np

    digest = hashlib.sha256()
    with laspy.open(path) as reader:
        digest.update(bytes([reader.header.point_format.id]))
        for field in (reader.header.scales, reader.header.offsets):
            digest.update(np.asarray(field, dtype="<f8").tobytes())
        for points in reader.chunk_iterator(250_000):
            digest.update(points.array.tobytes())
    return digest.hexdigest()


def verify_scene(scene, expected):
    import laspy

    cloud = scene / "input/cloud.laz"
    label_file = scene / "gt/labels_sem.npy"
    with laspy.open(cloud) as reader:
        count = reader.header.point_count
    if count != int(expected["points"]):
        raise ValueError(f"{scene.name}: the scan point count differs from release v1.")
    if file_digest(label_file) != expected["labels_sha256"]:
        raise ValueError(f"{scene.name}: the ordered labels differ from release v1.")
    if file_digest(cloud) != expected["laz_sha256"]:
        if decoded_digest(cloud) != expected["decoded_las_sha256"]:
            raise ValueError(f"{scene.name}: the ordered scan records differ from release v1.")
    print(f"{scene.name}: verified {count:,} points and labels.", flush=True)


def rebuild(dataset, source, output, selected):
    sys.path.insert(0, str(HERE))
    import classes
    import prepare

    with (HERE / "paper-scenes.csv").open(encoding="utf-8", newline="") as stream:
        records = {r["scene"]: r for r in csv.DictReader(stream) if r["dataset"] == dataset}
    names = sorted(set(selected) if selected else records)
    unknown = sorted(set(names) - records.keys())
    if unknown:
        raise ValueError(f"Unknown paper scenes for {dataset}: {', '.join(unknown)}. Choices: {', '.join(records)}")
    valid_source = source.is_dir() if dataset == "bimnet" else source.is_file()
    if not valid_source:
        kind = "BIMNet_release directory" if dataset == "bimnet" else "provider ZIP file"
        raise ValueError(f"Supply an existing {kind} using --source.")
    if output.exists():
        raise ValueError(f"Choose a new output directory. Already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    # Keeping the temporary files beside the destination allows a same-volume final rename.
    with TemporaryDirectory(prefix=".s2bench-build-", dir=output.parent) as temporary:
        work = Path(temporary) / "work"
        ready = Path(temporary) / "ready"
        prepare.ADAPTERS[dataset](str(work), set(names), str(source))
        scenes = work / "benchmark" / dataset
        missing = [n for n in names if not (scenes / n / "scene.json").is_file()]
        if missing:
            raise ValueError(f"The provider download did not contain these scenes: {', '.join(missing)}")
        classes.write(str(work), dataset)
        if dataset == "bimnet":
            steps = (("register.py", ["bimnet"]), ("alignment_summary.py", []), ("select_alignment.py", []))
            for script, args in steps:
                subprocess.run([sys.executable, "-B", str(HERE / script), *args, "--root", str(work)], check=True)
        for name in names:
            scene = scenes / name
            verify_scene(scene, records[name])
            include = list(SCENE_FILES)
            if dataset == "bimnet":
                include.append("gt/reference_aligned.ifc")
            meta_path = scene / "scene.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["has"]["instances"] = False
            meta["has"]["reference_model"] = "gt/reference_aligned.ifc" if dataset == "bimnet" else None
            for key in ("images", "metadata"):
                if key in meta["has"]:
                    meta["has"][key] = 0
            if "reference_alignment" in meta:
                meta["reference_alignment"].pop("details", None)
            meta.pop("notes", None)
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            for filename in include:
                target = ready / "benchmark" / dataset / name / filename
                target.parent.mkdir(parents=True, exist_ok=True)
                (scene / filename).rename(target)
        if output.exists():
            raise FileExistsError(output)
        ready.rename(output)
    print(f"Prepared {len(names)} scene(s) under {output / 'benchmark' / dataset}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=PROVIDERS)
    parser.add_argument("--source", required=True, type=Path, help="Original provider ZIP or BIMNet_release directory")
    parser.add_argument("--output", required=True, type=Path, help="New evaluation directory for the result")
    parser.add_argument("--scene", action="append", default=[], help="One paper scene, repeatable. Default: the entire paper subset")
    args = parser.parse_args()
    try:
        rebuild(args.dataset, args.source.expanduser().resolve(), args.output.expanduser().resolve(), args.scene)
    except ImportError as exc:
        parser.exit(1, f"Missing preparation dependency. Install the pinned requirements. {exc}\n")
    except (OSError, ValueError, RuntimeError, BadZipFile, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Rebuild failed: {exc}\n")


if __name__ == "__main__":
    main()
