# S2Bench

Reconstruction harness, evaluation code and main-table results for *From Point Clouds to Engineering Models: Benchmarking Agentic 3D Reconstruction in the Built Environment*.

<p>
<a href="https://arxiv.org/abs/2611.28197"><img alt="Paper: arXiv 2611.28197" height="36" src="https://img.shields.io/badge/arXiv-2611.28197-b31b1b?style=for-the-badge&amp;logo=arxiv&amp;logoColor=white"></a>
<a href="https://tumcms.github.io/S2Bench.github.io/"><img alt="Project page" height="36" src="https://img.shields.io/badge/Project-Page-1f6feb?style=for-the-badge&amp;logo=githubpages&amp;logoColor=white"></a>
<a href="https://huggingface.co/datasets/dcy0577/S2Bench"><img alt="Dataset on Hugging Face" height="36" src="https://img.shields.io/badge/Dataset-Hugging%20Face-FFD21E?style=for-the-badge&amp;logo=huggingface"></a>
<a href="#citation"><img alt="BibTeX" height="36" src="https://img.shields.io/badge/BibTeX-Cite-2ea44f?style=for-the-badge&amp;logo=latex&amp;logoColor=white"></a>
</p>

**S2Bench reframes scene-level Scan-to-BIM as an agentic 3D coding task.** A coding agent receives a raw point cloud and a class vocabulary. It decides on its own how to measure, decompose and model the scene, then writes and revises code in a live CAD/BIM kernel until the model fits the scan. The result is an engineering model in which every component has a stable identity and a semantic class. The task needs no fixed pipeline, no per-domain configuration and no task-specific training.

**One setup generalizes across the built environment.** The same prompt, manual and tools reconstruct all 128 real-world scans from 14 sources: interiors, bridges, tunnels, facades and heritage structures, from single rooms to long-span bridges and historic vaults. Across all scenes, the best agent places a modeled surface within 5 cm of 95.6% of the scan points, and it exceeds 90% in four of the five domains. On interiors it reaches 98.5%, where a heuristic pipeline designed for interiors reaches 55.1%. On six held-out bridges that no public dataset contains, it reaches 94.4%, level with its 93.9% on the public bridges.

**A hard benchmark with clear headroom.** S2Bench scores every model on three axes: geometric fidelity to the scan and the reference surfaces, semantic accuracy of the component classes, and conformance to nine engineering rules. The paper analyzes 1,028 reconstructions. The best mIoU is 63.2% and the best engineering pass rate is 37.5%, so semantics and construction logic remain open for the next generation of agents.

![S2Bench reconstruction framework showing the shared modeling environment, a single agent revising its model, and a lead agent integrating work from three parallel workers.](assets/reconstruction-framework.webp)

The two timelines follow a single agent and a team as they reconstruct the same scan in Rhino. Both have 45 minutes to measure the scan, revise their code and check the resulting geometry. Illustration by Du et al. (2026), licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).

## A reconstruction harness for coding agents

S2Bench is more than a dataset and a scorer. This repository contains the complete agent-side harness of the paper. It runs on top of any coding agent that can execute shell commands and read images. The paper used it with Codex, Claude Code and Pi.

- **Closed-loop modeling in a live CAD document.** One command, `python tools/rh.py`, connects the agent to Rhino 8. The agent measures the scan in Python, writes model scripts and reads a structured report after every run. The report lists execution errors, automatic validity and duplicate checks, and the agent's own `validate()` assertions on solids, contact, clashes, connectivity and support. Every run also returns rendered views, with the scan overlaid on request. [Toolkit manual](modeling/MANUAL.md)
- **Parallel asynchronous teams.** A lead agent delegates work to up to three helpers, keeps modeling and merges their versioned proposals into one model. Each helper works in its own workspace and Rhino process, and stale proposals are rejected. In the paper, working as a team lifts the smaller GPT-6.1 Terra from 72.7 to 89.8 R5 and nearly doubles its engineering pass rate, from 10.9 to 21.1 ECR, with the largest gains on large scenes. [Team interfaces](modeling/instructions/team_tools.md)
- **Isolated workspaces.** `modeling/stage.py` builds a workspace that holds only the scan, the class vocabulary, the instructions and the tools. Labels, references and the engineering checker stay outside the agent's reach.

[Run the harness on a scene](#reconstruct-a-scene-in-rhino)

## Reproduce the main table

Run from the repository root with Python 3.10. This command uses only the standard library.

```sh
python results/main_table.py
```

The CSV output reproduces the seven rows of the manuscript's **Main results** table, including all five domain breakdowns. For example, the overall Sol row is 95.6 R5, 63.2 mIoU, 71.9 surface F1 and 27.3 ECR, all in percent. Each scene contributes equally. Failed deliveries contribute zero to R5, mIoU and ECR. Surface F1 averages valid submissions.

The script reads per-scene scores for the 122 scenes from public sources and sufficient statistics for the six self-collected Weilheim bridges. The Cloud2BIM row covers 73 interiors and uses mIoU over the classes the baseline can produce. Its scores come from the released configuration at revision `cfb10b09`. [Cloud2BIM upstream](https://github.com/VaclavNezerka/Cloud2BIM/tree/cfb10b09ee7a53ac348c65b7e8f0ce8728f9852e)

## Score a synthetic room

The example generates a noisy, labelled scan of a room with four walls, a floor, a ceiling, a column, a door and a table. Its box model provides both a submission and a known reference. Evaluation runs offline and requires no Rhino installation or model-provider account. Use **Python 3.10** (the compiled engineering checker requires CPython 3.10 on 64-bit Windows or 64-bit Linux; macOS users need a Linux container to run `engineering.py`).

```sh
python -m venv .venv
```

Activate the environment with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` in a POSIX shell.

```sh
python -m pip install -r requirements.txt
python examples/make_room.py demo
python evaluation/evaluate.py scan --scene demo/scene --submission demo/submission
python evaluation/evaluate.py surface --scene demo/scene --submission demo/submission --reference demo/submission
```

Expected results are R5 = 1.0, mIoU ≈ 0.999 and reference surface F1 = 1.0. The scan command returns scores on a 0–1 scale and an IoU for each scored class. The surface command also returns precision, recall and the region used. The example generator requires a new output directory. Run `python -m unittest discover -s tests` to verify the public protocol digests and main-table aggregation.

## Evaluate a benchmark submission

Use a prepared scene and a submission in its coordinate frame (metres, Z up). A neutral submission is a directory containing `geometry.obj` and `submission.json`. Each OBJ object has a distinct ID matching a manifest entry such as `{"id":"wall_01","class":"wall"}`. The manifest declares `format: scan2bim-submission`, `version: 1`, the geometry filename, units and a `components` array. The readers also accept IFC. [Scene preparation, input layout and data access](datasets/README.md)

| Quantity | Paper definition | Entry point |
| --- | --- | --- |
| R5 | Fraction of scan points in scored classes within 5 cm of a submitted surface | `evaluate.py scan` |
| mIoU | Mean point IoU over scored classes with nonempty union, after nearest-surface and bounded-containment assignment | `evaluate.py scan` |
| Surface F1 | Harmonic mean of area-weighted surface precision and recall at 10 cm, in the shared region and reference-supported task classes | `evaluate.py surface` |
| ECR | Fraction of scenes whose submitted models pass the frozen engineering checks | `engineering.py` returns the scene verdict |

After accepting the dataset terms on Hugging Face, install `huggingface_hub` and download one scene or the hosted dataset release into `data/` (use `huggingface-cli login` / `huggingface-cli download` on older `huggingface_hub` versions):

```sh
python -m pip install huggingface_hub
hf auth login
hf download dcy0577/S2Bench --repo-type dataset --local-dir data --include "*/japan_rc_bridges/Bridge_1/*"
```

The pattern matches the scene under both `benchmark/` and `reference_models/`. Omit `--include` to download everything the repository hosts (85 complete scenes and the S3DIS and STSD reference models).

Score a submission against the downloaded scene (`evaluate.py --scene` takes the scene directory path; `engineering.py --scene` takes the `<dataset>/<scene>` ID from `benchmark/scenes.csv`):

```sh
python evaluation/evaluate.py scan --scene data/benchmark/japan_rc_bridges/Bridge_1 --submission submission
python evaluation/evaluate.py surface --scene data/benchmark/japan_rc_bridges/Bridge_1 --submission submission --reference data/reference_models/japan_rc_bridges/Bridge_1
python evaluation/engineering.py --scene japan_rc_bridges/Bridge_1 --submission submission
```

For a scene with a registered source reference (65 scenes), omit `--reference` to read the aligned model from `gt/`. For an expert reference (63 scenes), supply its `reference_models/<dataset>/<scene>` mesh package. The Hugging Face repository hosts 57 of these packages; the six Weilheim packages are on request.

The engineering checker is distributed as a compiled module for CPython 3.10 on 64-bit Windows and 64-bit Linux (`evaluation/model_checker.*`). Its source is not part of this repository. The module contains the frozen engineering protocol of all 128 scenes, and `benchmark/scenes.csv` records the digest of each one. The checker reads the submitted model and needs no scan, label or reference. Install the pinned requirements and run the command with Python 3.10.

The engineering command uses the delivered model and the selected scene protocol. It checks the protocol digest and reports the scene verdict, applicable rule counts and unit pass rates (`q`). In paper order, T01–T09 cover representation, duplicates, connectivity, wall junctions, beam supports, column bases, support paths, material interference and opening clearance. An invalid delivery, a submission over 2.5 million triangles or a check exceeding 3,600 seconds receives zero credit on every applicable rule. Its unmeasured unit counts are reported as `null`.

When the verdict is not `PASS`, the `reasons` list names every cause. An `input` entry reports a problem with the delivery itself, such as components without a valid representation or a duplicate component ID. A `coverage` entry reports a required role or a required rule scope that the model does not contain. A `rule` entry reports the number of failed units. `input_conformance` and `coverage_conformance` give the state of the first two groups. A wrong scene ID, an unsupported Python version or a missing dependency ends the command with exit code 2 and a one-line message.

For a measured rule, `q` is the fraction of evaluated units that pass. Blocked and unresolved units receive zero credit. When a rule checks different kinds of units within one scene, it averages their pass rates with equal weight. An applicable rule with no units receives zero. For the scene verdict, an empty required scope fails the scene. An empty conditional scope can receive zero on that rule while the scene passes its required checks.

## Reconstruct a scene in Rhino

Live modeling requires Windows, Rhino 8 (using its built-in `RhinoCode` script server, launched automatically by `tools/rh.py start`), and Python 3.10 on the host. The harness runs on top of a coding agent CLI that you supply. The paper used Codex (Sol, Terra and the Terra team), Claude Code (Opus) and Pi (Kimi and Qwen), with high reasoning effort, a 45-minute wall-clock budget and a five-minute warning. The experiment host supplies the deadline and warning to the lead agent. This repository supplies the modeling tools, task prompt and team coordination code.

Install the modeling dependencies in the environment used by the agents. Stage a fresh workspace with just the cloud, vocabulary, instructions and modeling tools. Keep evaluator inputs outside the agent's accessible workspace.

```sh
python -m pip install -r modeling/requirements.txt
python modeling/stage.py --scene demo/scene --out workspaces/room
cd workspaces/room
python tools/rh.py start --new
python tools/rh.py run models/example_pavilion.py
```

The pavilion tests the CAD connection. For a scored run, start with a fresh workspace and an empty Rhino document. Give the agent `TASK.md` as its prompt. Staging writes the tool manual as `AGENTS.md` for Codex and Pi. For Claude Code, add `--harness claude` to the staging command to write `CLAUDE.md`. The experiment host enforces the deadline and disables network access, external tools and user memory. The agent measures the scan, writes scripts under `models/`, inspects rendered views and saves its report. After the run, save and export the final document from the workspace.

```sh
python tools/rh.py save output/model.3dm
python tools/rh.py export output/submission
```

From the repository root, convert the neutral submission to IFC4 with the same class vocabulary.

```sh
python evaluation/evaluate.py to-ifc workspaces/room/output/submission --classes workspaces/room/input/classes.json
```

For the asynchronous team, add `--team` to the staging command and give the lead `COORDINATOR.md` and `instructions/common.md` alongside the global task. Staging starts the shared 45-minute worker clock. The lead uses its harness to launch up to three helpers. Each helper gets its own workspace and Rhino process. Proposals bind candidate artifacts to their hashes and base revisions. The lead accepts current revisions, imports the selected components into its own document, checks the interfaces and exports the final model. [Task, proposal and integration commands](modeling/instructions/team_tools.md)

## Release scope and license

The scene index covers all 128 paper scenes (65 with registered source references and 63 with expert references) and identifies the 22-scene ablation subset, reference type and applicable engineering rules. The [Hugging Face dataset repository](https://huggingface.co/datasets/dcy0577/S2Bench) hosts **85 complete scenes** (the nine open-access CC sources and DeKH under CC BY-NC-SA 4.0, each with scans, labels, OBJ/JSON packages and `model.ifc`) plus the **12 S2Bench-authored expert reference models** for S3DIS and STSD (`reference_models/s3dis/` and `reference_models/stsd/`, component-level BIM models with semantic classes). Upstream scans and labels for S3DIS, STSD and BIMNet (37 scenes) are not hosted on Hugging Face due to provider non-redistribution terms; obtain them from their providers and rebuild verified scenes locally with `datasets/rebuild.py`. The six self-collected Weilheim bridge scenes are not hosted; to request them, write to changyu.du@tum.de. You can also prepare the nine open-access public sources (81 scenes) locally with `datasets/prepare.py`. The bundled scores reproduce the main table offline. [Scene index](benchmark/scenes.csv) · [Dataset sources](datasets/README.md) · [Access guide](datasets/DATA_ACCESS.md)

The project source code is available under the MIT License. The compiled engineering checker is provided for evaluating S2Bench submissions. Each external dataset, software dependency and CAD product retains its own terms. [MIT License](LICENSE)

## Citation

If you use S2Bench in your research, please cite the paper.

~~~bibtex
@article{du2026s2bench,
  title         = {From Point Clouds to Engineering Models: Benchmarking Agentic
                   {3D} Reconstruction in the Built Environment},
  author        = {Du, Changyu and Nousias, Stavros and Ahmed, Syed Salman and
                   Dietmair, Kai and Alrabab'h, Mohammad and Borrmann, Andr{\'e}},
  journal       = {arXiv preprint arXiv:2611.28197},
  year          = {2026},
  eprint        = {2611.28197},
  archivePrefix = {arXiv},
  primaryClass  = {cs.AI},
  url           = {https://arxiv.org/abs/2611.28197}
}
~~~

## Acknowledgements

S2Bench builds on point clouds, labels and models released by the projects below. We thank their authors. Please cite the sources you use together with S2Bench.

- 3DSES: [paper](https://arxiv.org/abs/2501.17534) · [data](https://zenodo.org/records/13323342)
- BIMNet: [paper](https://doi.org/10.1016/j.autcon.2025.106096) · [data](https://thucbims.github.io/bimnet.thucbims.github.io/). Its scans come from Matterport3D: [paper](https://arxiv.org/abs/1709.06158) · [data](https://niessner.github.io/Matterport/)
- CRAS Labs: [paper](https://doi.org/10.3390/data8060101) · [data](https://zenodo.org/records/7948116)
- DeKH: [paper](https://arxiv.org/abs/2604.24311) · [data](https://huggingface.co/datasets/RPTU-FGMB/DeKH)
- LivingBIM: [data](https://doi.org/10.5281/zenodo.17934615)
- Rohbau3D: [paper](https://doi.org/10.1038/s41597-025-05827-7) · [data](https://doi.org/10.60776/ZWJFI4)
- S3DIS: [paper](https://doi.org/10.1109/CVPR.2016.170) · [data](https://cs.stanford.edu/groups/cvgl/resources.html)
- UGD: [paper](https://doi.org/10.1111/mice.70020) · [data](https://zenodo.org/records/15619435)
- Japan RC Bridges: [data](https://doi.org/10.6084/m9.figshare.28091453)
- SemanticBridge: [paper](https://doi.org/10.1016/j.dibe.2026.100912) · [data](https://zenodo.org/records/18738225)
- STSD: [paper](https://doi.org/10.1016/j.tust.2024.105829) · [data](https://github.com/lichking2017/STSD)
- TUM-FAÇADE: [paper](https://doi.org/10.5194/isprs-archives-XLVI-2-W1-2022-529-2022) · [data](https://mediatum.ub.tum.de/1636761?v=3). Its scans come from TUM-MLS-2016: [paper](https://doi.org/10.3390/rs12111875) · [data](https://www.pf.bgu.tum.de/pub/testdaten.html). Its LoD3 models come from TUM2TWIN: [paper](https://arxiv.org/abs/2505.07396) · [data](https://tum2t.win/datasets/cm-buildings)
- Cultural Heritage: [paper](https://doi.org/10.1016/j.dib.2025.111661) · [data](https://zenodo.org/records/14626611)
