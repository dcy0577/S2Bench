# Source licenses and access requirements

Reviewed on 21 November 2026 against the provider records, data request forms and license texts linked below. Each entry covers the named version or source material. The S2Bench code license applies separately. A source notice for each source is in `notices/` of the dataset repository.

## How access works

The S2Bench dataset repository on Hugging Face is gated: accept the terms form on the dataset page to get access.

To respect upstream non-redistribution terms, the Hugging Face repository hosts:

- **85 complete scenes** (`benchmark/` + `reference_models/`, including `model.ifc`): all nine open-access CC sources (81 scenes) and DeKH (4 scenes, CC BY-NC-SA 4.0).
- **12 S2Bench-authored expert reference models** (`reference_models/s3dis/` and `reference_models/stsd/`, component-level BIM models with semantic classes — no upstream point clouds or labels).
- **Placeholder directories (`README.md`)** for S3DIS, STSD and BIMNet upstream data (`benchmark/s3dis/`, `benchmark/stsd/`, `benchmark/bimnet/` and `reference_models/bimnet/`). Obtain those provider downloads directly from their upstream pages and rebuild verified scenes locally with `datasets/rebuild.py`.
- **A placeholder (`benchmark/weilheim/README.md`)** for the six self-collected Weilheim bridge scenes, which are not hosted. To request them, write to changyu.du@tum.de.

| Source | Scenes | In Hugging Face repository | How to obtain upstream data |
| --- | ---: | --- | --- |
| Nine open-access CC sources | 81 | Complete (`benchmark/` + `reference_models/`) | Included directly (acknowledge source licenses in the form). |
| Weilheim | 6 | Placeholder `README.md` only | Self-collected by the S2Bench authors and not hosted. To request the scenes, write to changyu.du@tum.de. |
| DeKH | 4 | Complete (`benchmark/` + `reference_models/`) | Included directly under CC BY-NC-SA 4.0 (also available at `RPTU-FGMB/DeKH`). |
| S3DIS | 2 | `reference_models/s3dis/` only (expert geometry) | Register with Stanford and rebuild scans/labels with `datasets/rebuild.py s3dis`. |
| STSD | 10 | `reference_models/stsd/` only (expert geometry) | Request access from the STSD authors and rebuild scans/labels with `datasets/rebuild.py stsd`. |
| BIMNet / Matterport3D | 25 | Placeholder `README.md` only | Obtain Matterport3D + BIMNet approval and rebuild scans, labels and aligned IFCs with `datasets/rebuild.py bimnet`. |

Several sources allow noncommercial research only, so the repository as a whole is offered for noncommercial academic research. Each source's own terms continue to apply to its files after download, including attribution, ShareAlike and limits on further sharing.

## Responsibilities and disclaimer

The maintainers do not own the source datasets and cannot grant rights in them. Access to the repository is not a license. Your rights to the files of a source come only from that source's license or from the authorization its provider gave you, and you may use those files only within those terms. If you do not hold a valid authorization for a source, do not download or use its files.

By accepting the terms and downloading the data you declare that the information you entered in the access form is true, that you hold the provider authorization for every source you rebuild locally, and that you alone are responsible for complying with the terms of every source. You agree to hold the maintainers and their institution harmless from any claim that arises from your use of the data or from your breach of those terms.

The data, the reference models and all related material are provided as is, without warranty of any kind, including accuracy, completeness, fitness for a particular purpose and non-infringement. To the extent permitted by law, the maintainers and their institution accept no liability for any loss or damage that results from access to or use of the repository. The maintainers can withdraw access at any time. A rights holder who objects to material in the repository can contact the maintainers through the project page. The material will be reviewed and removed where the objection is justified.

This guide summarizes the source terms for convenience. It is not legal advice. The original license and provider texts prevail.

## Sources at a glance

| Source ID | Paper scenes | Source terms | Availability |
| --- | ---: | --- | --- |
| [`3dses`](#3dses) | 20 | CC BY-SA 4.0 | Hosted on HF |
| [`bimnet`](#bimnet) | 25 | Matterport academic-use EULA and a separately identified MIT component | Rebuild locally with `datasets/rebuild.py bimnet` |
| [`cras_lab`](#cras_lab) | 1 | CC BY 4.0 | Hosted on HF |
| [`dekh`](#dekh) | 4 | CC BY-NC-SA 4.0 | Hosted on HF |
| [`heritage_arch`](#heritage_arch) | 4 | CC BY 4.0 | Hosted on HF |
| [`japan_rc_bridges`](#japan_rc_bridges) | 8 | CC BY 4.0 | Hosted on HF |
| [`livingbim`](#livingbim) | 8 | CC BY 4.0 | Hosted on HF |
| [`rohbau3d`](#rohbau3d) | 6 | CC BY 4.0 | Hosted on HF |
| [`s3dis`](#s3dis) | 2 | Stanford registration terms | Expert `reference_models/` on HF; rebuild scans with `datasets/rebuild.py s3dis` |
| [`semantic_bridge`](#semantic_bridge) | 20 | Zenodo CC BY 4.0 / Hugging Face entry CC BY-NC 4.0 | Hosted on HF |
| [`stsd`](#stsd) | 10 | CC BY-NC-ND 3.0 in the data request form | Expert `reference_models/` on HF; rebuild scans with `datasets/rebuild.py stsd` |
| [`tum_facade`](#tum_facade) | 7 | FAÇADE v3 CC BY 4.0 / underlying MLS CC BY-NC-SA 4.0 / TUM2TWIN LoD3 repository CC BY 4.0 | Hosted on HF (noncommercial MLS terms apply) |
| [`ugd`](#ugd) | 7 | CC BY 4.0 | Hosted on HF |
| [`weilheim`](#weilheim) | 6 | Self-collected by the S2Bench authors | Not hosted; request by e-mail (changyu.du@tum.de) |

## Source details

<a id="3dses"></a>

### 3DSES

**Source credit.** Maxime Mérizette, Nicolas Audebert, Pierre Kervella and Jérôme Verdun. 3DSES: an indoor Lidar point cloud segmentation dataset with real and pseudo-labels from a 3D model.

**Terms and prerequisites.** Credit the creators, link the record and license, and describe changes. Use the same or a compatible license when distributing adaptations. Commercial use is permitted. No separate provider application is listed.

**In this repository.** All 20 scenes are included under CC BY-SA 4.0, with the source CAD references under `gt/`. Adaptations you share carry the same or a compatible license.

[Dataset and CAD record](https://zenodo.org/records/13323342) · [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)

<a id="bimnet"></a>

### BIMNet / Matterport3D

**Source credit.** Yudong Liu, Han Huang, Ge Gao, Ziyi Ke, Shengtao Li and Ming Gu, BIMNet (2025). Credit the underlying Matterport3D dataset by Angel Chang and co-authors.

**Terms and prerequisites.** Sign the Matterport3D academic EULA and submit it to the address on the official page. After Matterport approval, forward its reply to thubimnet@outlook.com and obtain BIMNet access. Matterport limits use to noncommercial academic purposes and prohibits attempts to identify the locations or owners. Preserve its notices and include its EULA or a link when distributing data or derived information. The BIMNet page identifies an MIT-covered contribution only.

**In this repository.** BIMNet scans, labels and provider IFCs are **not** hosted on Hugging Face due to Matterport3D / BIMNet non-redistribution terms; `benchmark/bimnet/README.md` and `reference_models/bimnet/README.md` provide rebuild instructions. Obtain Matterport3D and BIMNet authorization from the providers and run `python datasets/rebuild.py bimnet` to build and fingerprint-verify all 25 scenes (including `gt/reference_aligned.ifc`) locally.

[BIMNet instructions](https://thucbims.github.io/bimnet.thucbims.github.io/) · [Matterport3D application](https://niessner.github.io/Matterport/) · [Matterport EULA](https://kaldir.vc.in.tum.de/matterport/MP_TOS.pdf) · [MIT notice linked by BIMNet](https://raw.githubusercontent.com/vsislab/Matterport3D-Layout/master/LICENSE.txt)

<a id="cras_lab"></a>

### CRAS Labs

**Source credit.** Nuno Abreu, Rayssa Souza, Andry Pinto, Anibal Matos and Miguel Pires. Indoor point cloud dataset for BIM related applications.

**Terms and prerequisites.** Credit the creators and dataset, retain supplied notices, link the source and license, and identify changes. The license permits commercial use. No separate provider application is listed for this deposit.

**In this repository.** The scene is included under CC BY 4.0. Acknowledge the license and its attribution terms in the access form.

[Dataset record](https://zenodo.org/records/7948116) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

<a id="dekh"></a>

### DeKH

**Source credit.** RPTU Kaiserslautern-Landau, Fachgebiet Massivbau und Baukonstruktion. DeKH German Hospital Dataset. Use the citation to Chamseddine et al., BIMStruct3D, supplied on the dataset card.

**Terms and prerequisites.** The provider distributes the full dataset through its own Hugging Face page, which asks visitors to log in and accept the conditions shown by RPTU. The license is CC BY-NC-SA 4.0. Use the data for noncommercial purposes, credit and link the source and license, identify changes and license shared adaptations under the same or a compatible license.

**In this repository.** All four scenes are included under CC BY-NC-SA 4.0, with the registered source models under `gt/` and `reference_models/`. Use is noncommercial, and adaptations you share carry CC BY-NC-SA 4.0.

[Provider gate, license and citation](https://huggingface.co/datasets/RPTU-FGMB/DeKH) · [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)

<a id="heritage_arch"></a>

### Cultural Heritage

**Source credit.** Eugenio Pellis, Andrea Masiero, Michele Betti, Grazia Tucci and Pierre Grussenmeyer. Images&PointClouds Cultural Heritage Dataset.

**Terms and prerequisites.** Credit the creators and dataset, retain supplied notices, link the source and license, and identify changes. The license permits commercial use. No separate provider application is listed for this deposit.

**In this repository.** All four scenes are included under CC BY 4.0. Acknowledge the license and its attribution terms in the access form.

[Dataset record](https://zenodo.org/records/14626611) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

<a id="japan_rc_bridges"></a>

### Japan RC Bridges

**Source credit.** Pang-jo Chun, Chao Lin, Tatsuro Yamane, Shiori Kubo and Yu Chen. Point Cloud Dataset of Reinforced Concrete Bridges Captured with Matterport Pro3 Scanner in Japan.

**Terms and prerequisites.** Credit the creators and dataset, retain supplied notices, link the source and license, and identify changes. The license permits commercial use. No separate provider application is listed for this deposit.

**In this repository.** All eight scenes are included under CC BY 4.0. Acknowledge the license and its attribution terms in the access form.

[Figshare dataset](https://doi.org/10.6084/m9.figshare.28091453) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

<a id="livingbim"></a>

### LivingBIM

**Source credit.** Abdullah Alsuhaibani, Jennifer Rojas, Caitlin Leffel, Jong Won Ma and Fernanda Leite. LivingBIM Dataset, version 2.

**Terms and prerequisites.** Credit the creators and dataset, retain supplied notices, link the source and license, and identify changes. The license permits commercial use. No separate provider application is listed for this deposit.

**In this repository.** All eight scenes are included under CC BY 4.0, with the registered source models under `gt/`. Acknowledge the license and its attribution terms in the access form.

[Versioned dataset record](https://zenodo.org/records/17934615) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

<a id="rohbau3d"></a>

### Rohbau3D

**Source credit.** Lukas Rauch and Thomas Braml. Rohbau3D: A Shell Construction Site 3D Point Cloud Dataset.

**Terms and prerequisites.** Credit the creators and dataset, retain supplied notices, link the source and license, and identify changes. The license permits commercial use. No separate provider application is listed for this deposit.

**In this repository.** All six scenes are included under CC BY 4.0. Acknowledge the license and its attribution terms in the access form.

[University data deposit](https://doi.org/10.60776/ZWJFI4) · [Depositor-supplied rights metadata](https://api.datacite.org/dois/10.60776/ZWJFI4) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

<a id="s3dis"></a>

### Stanford Large-Scale 3D Indoor Spaces (S3DIS)

**Source credit.** Iro Armeni, Ozan Sener, Amir R. Zamir, Helen Jiang, Ioannis Brilakis, Martin Fischer and Silvio Savarese. 3D Semantic Parsing of Large-Scale Indoor Spaces (CVPR 2016).

**Terms and prerequisites.** Each user must obtain the data through Stanford’s registration form or another method authorized by the authors. The form restricts data and derivatives to noncommercial academic and research use and prohibits redistribution of the dataset in any format.

**In this repository.** S3DIS scans and labels are **not** hosted on Hugging Face due to Stanford's non-redistribution terms; `benchmark/s3dis/README.md` provides rebuild instructions. Register with Stanford and run `python datasets/rebuild.py s3dis` to build and fingerprint-verify `area_1` and `area_3` locally. The S2Bench-authored expert reference models (`reference_models/s3dis/`, component-level BIM models with semantic classes, containing no upstream point clouds or labels) are hosted for noncommercial academic research.

[Stanford registration and terms](https://docs.google.com/forms/d/e/1FAIpQLScDimvNMCGhy_rmBA2gHfDu3naktRm6A8BPwAWWDv-Uhm6Shw/viewform) · [Stanford dataset directory](https://cs.stanford.edu/groups/cvgl/resources.html)

<a id="semantic_bridge"></a>

### SemanticBridge

**Source credit.** Maximilian Kellner, Mariana Ferrandon Cervantes, Yuandong Pan, Ruodan Lu, Ioannis Brilakis and Alexander Reiterer. Real 3D point clouds of bridges. Retain underlying survey credits for the Cambridge scans when applicable.

**Terms and prerequisites.** Acknowledge the attribution terms of the record that supplied your copy. The S2Bench preparation recipe selects the Zenodo TLS and MLS archives. The author’s Hugging Face entry carries a noncommercial license. For a mirror-sourced copy, use its terms or obtain clarification for commercial use.

**In this repository.** All 20 scenes are included, prepared from the Zenodo record, under CC BY 4.0. The two source archive checksums are published on the record's Files tab.

[Zenodo files](https://zenodo.org/records/18738225) · [Zenodo rights metadata](https://zenodo.org/records/18738225/export/json) · [Author’s Hugging Face entry](https://huggingface.co/datasets/maxim0815/SemanticBridge) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)

<a id="stsd"></a>

### Subway Tunnel Segmentation Dataset (STSD)

**Source credit.** Hao Cui, Jian Li, Qingzhou Mao, Qingwu Hu, Cuijun Dong and Yiwen Tao. STSD: A Large-Scale Benchmark for Semantic Segmentation of Subway Tunnel Point Cloud.

**Terms and prerequisites.** Complete the authors’ data request form and accept attribution, noncommercial use and no distribution of adaptations. The project repository separately displays GPL-3.0. Its data form specifically governs the requested tunnel data.

**In this repository.** STSD scans and labels are **not** hosted on Hugging Face due to the provider's CC BY-NC-ND 3.0 terms; `benchmark/stsd/README.md` provides rebuild instructions. Request the archive from the STSD authors and run `python datasets/rebuild.py stsd` to build and fingerprint-verify all 10 scenes locally. The S2Bench-authored expert reference models (`reference_models/stsd/`, component-level BIM models with semantic classes, containing no upstream point clouds or labels) are hosted for noncommercial academic research.

[Authors’ dataset page](https://github.com/lichking2017/STSD) · [Data request and terms](https://docs.google.com/forms/d/1TJChwoanKUs9qZhckt_v5rv9QElYH0Dfx-_aD5ofsEQ/viewform?edit_requested=true) · [CC BY-NC-ND 3.0](https://creativecommons.org/licenses/by-nc-nd/3.0/)

<a id="tum_facade"></a>

### TUM-FAÇADE / TUM-MLS-2016 / TUM2TWIN

**Source credit.** TUM-FAÇADE v3 by Olaf Wysocki, Yue Tan, Jiarui Zhang and Uwe Stilla. TUM-MLS-2016 by Zhu et al., original MLS copyright Fraunhofer IOSB. Credit the TUM2TWIN team and underlying Bavarian LDBV building data for the LoD3 references as specified by the model source.

**Terms and prerequisites.** Credit each layer and identify changes. The v3 annotation deposit and the LoD3 model repository list CC BY 4.0. The original MLS provider separately marks the scans CC BY-NC-SA 4.0. For a package containing those scan coordinates, plan noncommercial use and retain ShareAlike for shared adaptations of that layer.

**In this repository.** All seven scenes are included, with the registered LoD3 references under `gt/`. The scans contain the original MLS coordinates, so the noncommercial and ShareAlike terms of that layer apply. A commercial use involving the original MLS scans requires separate rights.

[TUM-FAÇADE v3 deposit](https://mediatum.ub.tum.de/1636761?v=3) · [Original MLS copyright and terms](https://www.pf.bgu.tum.de/pub/testdaten.html) · [LoD3 provenance](https://tum2t.win/datasets/cm-buildings) · [TUM2TWIN repository license](https://gitlab.lrz.de/tum-gis/tum2twin-datasets/-/raw/main/LICENSE) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)

<a id="ugd"></a>

### Underground Garage Point Cloud Dataset (UGD)

**Source credit.** Hongzhe Yue, Qian Wang, Su Yang, Hai Fang, Jack C. P. Cheng and Mingyu Zhang, as credited in the deposit. Copyright (C) 2025 Yue Hongzhe and co-authors. Underground Garage Point Cloud Dataset (UGD).

**Terms and prerequisites.** Credit the creators and dataset, retain supplied notices, link the source and license, and identify changes. The license permits commercial use. No separate provider application is listed for this deposit. Preserve the copyright notice recorded by the depositors.

**In this repository.** All seven scenes are included under CC BY 4.0. Acknowledge the license and its attribution terms in the access form.

[Dataset and copyright notice](https://zenodo.org/records/15619435) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

<a id="weilheim"></a>

### Weilheim bridge surveys

**Source credit.** Self-collected bridge surveys by the S2Bench authors.

**Terms and prerequisites.** The six scenes are not hosted in the Hugging Face repository. To request them, write to changyu.du@tum.de. Please cite S2Bench when using these scenes.

**In this repository.** Not hosted. `benchmark/weilheim/README.md` is a placeholder. The survey photographs and engineering documents are not part of S2Bench.

## S2Bench reference models and changes

S2Bench selected scans, standardized their point representation and label vocabulary, and registered source geometry or prepared expert reference geometry as appropriate. Common-format exports under `reference_models/` include `geometry.obj`, `submission.json` and `model.ifc`. The reference models under `reference_models/` are distributed under the noncommercial academic terms of this repository and, where applicable, the conditions of their source. Keep source and S2Bench attribution, identify subsequent edits and preserve the applicable source notices. Shared adaptations of BY-SA and BY-NC-SA material carry the relevant ShareAlike license. An expert reconstruction can still be subject to the rights attached to its source data. The native Rhino and Blender originals of the expert models are not part of this repository.
