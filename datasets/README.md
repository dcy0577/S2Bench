# Benchmark data

S2Bench evaluates **128 scenes** across 14 sources: 122 scenes from 13 public datasets and six self-collected Weilheim bridge surveys. The index lists all 128 scenes, their domains, reference types, membership in `core22`, applicable paper rules and frozen contract digests. Sixty-five scenes use a registered source model and 63 use a newly curated expert model. [Scene index](../benchmark/scenes.csv)

The [S2Bench dataset repository](https://huggingface.co/datasets/dcy0577/S2Bench) on Hugging Face hosts **85 complete scenes** (all nine open-access CC sources and DeKH) under `benchmark/<dataset>/<scene>/` and `reference_models/<dataset>/<scene>/` (`geometry.obj`, `submission.json` and `model.ifc`), plus the **12 S2Bench-authored expert reference models** for S3DIS and STSD (`reference_models/s3dis/` and `reference_models/stsd/`, component-level BIM models with semantic classes). Upstream scans and labels for S3DIS, STSD and BIMNet (37 scenes) are not hosted on Hugging Face due to provider terms; obtain those downloads directly from their providers (see the [access guide](DATA_ACCESS.md)) and rebuild verified scenes locally with `datasets/rebuild.py` below. The six self-collected Weilheim bridge scenes are not hosted; to request them, write to changyu.du@tum.de. For local preprocessing of the nine open-access sources without downloading from Hugging Face, obtain the upstream files listed below under their source terms. The expert reference package (distributed in the Hugging Face repository for 57 of the 63 expert-reference scenes; the six Weilheim scenes are on request) is needed to recompute surface agreement for an expert-reference scene; its scan coverage, semantic score and engineering checks can be computed independently of that geometry.

BIMNet requires applicants to obtain Matterport3D approval first and then forward that approval to the BIMNet team to request dataset access. [BIMNet download instructions and license](https://thucbims.github.io/bimnet.thucbims.github.io/)

| Source | Scenes | Expected input under `data/raw/` | Provider |
| --- | ---: | --- | --- |
| 3DSES | 20 | `3dses/3DSES.zip` and `3dses/3DSES_cad_model.obj` | [Zenodo](https://doi.org/10.5281/zenodo.13323342) |
| BIMNet | 25 | `bimnet/BIMNet_release/` with the original point clouds, models and transforms | [BIMNet](https://thucbims.github.io/bimnet.thucbims.github.io/) |
| CRAS Labs | 1 | `cras_lab/craslabannotated.zip` and `cras_lab/craslabbim.ifc` | [Zenodo](https://doi.org/10.5281/zenodo.7948116) |
| DeKH | 4 | `dekh/Buildings/` with LAZ scans, labels and models | [DeKH](https://huggingface.co/datasets/RPTU-FGMB/DeKH) |
| LivingBIM | 8 | Original ZIP archives in `livingbim/` | [Zenodo](https://zenodo.org/records/17934615) |
| Rohbau3D | 6 | `rohbau3d/data/<component>/` with the site archives and the dataset metadata | [Dataverse](https://doi.org/10.60776/ZWJFI4) |
| S3DIS | 2 | `s3dis/Stanford3dDataset_v1.2.zip` | [Stanford](https://cs.stanford.edu/groups/cvgl/resources.html) |
| UGD | 7 | `ugd/UGD.zip` | [Zenodo](https://doi.org/10.5281/zenodo.15619435) |
| Japan RC Bridges | 8 | `japan_rc_bridges/Bridge_*.las` | [Figshare](https://doi.org/10.6084/m9.figshare.28091453) |
| SemanticBridge | 20 | `semantic_bridge/tls_dataset.zip` and `semantic_bridge/mls_data.zip` | [Zenodo](https://zenodo.org/records/18738225) |
| STSD | 10 | `stsd/STSD v 1.1.zip` | [STSD](https://github.com/lichking2017/STSD) |
| TUM-FAÇADE | 7 | `tum_facade/tum-facade/` and the corresponding LoD3 GML files under `tum2twin_lod3/` | [mediaTUM](https://mediatum.ub.tum.de/node?id=1636761) · [TUM2TWIN](https://gitlab.lrz.de/tum-gis/tum2twin-datasets) |
| Cultural Heritage | 4 | Original scene RAR archives in `heritage_arch/` | [Zenodo](https://doi.org/10.5281/zenodo.14626611) |

## Prepare a scene

From the repository root, place the Japan RC Bridges LAS file in `data/raw/japan_rc_bridges/Bridge_1.las`. The following commands prepare that scene.

```sh
python datasets/prepare.py japan_rc_bridges --root data --scene Bridge_1
python datasets/classes.py japan_rc_bridges --root data
```

The first command downsamples at 1 cm, keeping one measured point and its corresponding labels per occupied voxel. The second writes the vocabulary and evaluator class mapping. For other datasets, substitute the dataset ID and the part of the indexed scene name after the slash. Omit `--scene` to prepare all available scenes from a source. Some adapters extract archives with `7z` or a zstd-capable `tar`; these executables can be set with `SEVEN_ZIP` and `BSDTAR`.

The prepared files share one scene directory.

```text
data/benchmark/japan_rc_bridges/Bridge_1/
  scene.json                 Dataset, frame, provenance and point count
  input/cloud.laz            Metric coordinates, available RGB and intensity
  input/classes.json         Agent-visible vocabulary and IFC mapping
  gt/labels_sem.npy          Semantic labels in the same order as the cloud
  gt/evaluator.json          Label mapping and scored classes
```

Instance annotations and source reference models are also written when available. For CRAS Labs, LivingBIM, DeKH, BIMNet and TUM-FAÇADE, register each prepared dataset's source models, then grade and select the alignments. This example registers LivingBIM.

```sh
python datasets/register.py livingbim --root data
python datasets/alignment_summary.py --root data
python datasets/select_alignment.py --root data
```

The 3DSES adapter uses the source CAD OBJ and its frame shift. The frozen engineering contract of each scene is part of the compiled checker. Only `input/cloud.laz` and `input/classes.json` are staged into the agent workspace for the scan-only task.

## Rebuild and verify S3DIS, STSD and BIMNet scenes

The Hugging Face repository does not host the scans and labels of these three sources. Rebuild them locally from your own provider download. The rebuild command prepares the paper scenes of one source, reading the provider archive in place. It compares each scene's point count, ordered labels and scan records with the release fingerprints before it writes the output. The output directory must be new. [Release fingerprints](paper-scenes.csv)

```sh
python datasets/rebuild.py s3dis --source downloads/Stanford3dDataset_v1.2.zip --output local-data/s3dis --scene area_1
python datasets/rebuild.py stsd --source "downloads/STSD v 1.1.zip" --output local-data/stsd
python datasets/rebuild.py bimnet --source downloads/BIMNet_release --output local-data/bimnet
```

Repeat `--scene` to select several scenes, or omit it to build the paper subset of that source. For BIMNet, the command also registers the provider IFC, grades the fit and selects the alignment used by the evaluator. A mismatch stops the run and names the scene.

S3DIS and STSD use expert references, which the Hugging Face repository hosts. Download them and pass the scene's reference directory to the surface evaluation. BIMNet needs no download, because the rebuild writes its source reference to `gt/reference_aligned.ifc`.

```sh
hf download dcy0577/S2Bench --repo-type dataset --local-dir data --include "reference_models/s3dis/*"
python evaluation/evaluate.py surface --scene local-data/s3dis/benchmark/s3dis/area_1 --submission submission --reference data/reference_models/s3dis/area_1
```
