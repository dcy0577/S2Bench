"""Build the dataset-level class vocabulary and the evaluator label mapping.

    python classes.py [DATASET ...] [--root DIR]

The agent receives input/classes.json. The evaluator reads gt/evaluator.json,
which maps point labels and selects the paper scoring classes. 3DSES uses a
separate vocabulary for each annotation tier. Sources are listed in the accompanying documentation.
"""
import argparse
import glob
import json
import os
import sys

DEFAULT_ROOT = os.environ.get("SCAN2BIM_DATA") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
# Agent-visible text: neutral (no dataset name, no software-specific API, no mention of the evaluation), so the file
# is copied into agent workspaces verbatim for every software condition.
USAGE = ("Class specification of this task. Give every modelled component exactly one class name from this list. "
         "'ifc' is the IFC entity (and predefined type) the class maps to. A 'definition', where given, follows the "
         "annotation rules of the data and says what the class includes and excludes; a class without one has its "
         "usual meaning.")
# Class definitions follow the cited provider materials. Omit a definition when none is supplied.

# Shared definitions / IFC mappings; a dataset entry may override them.
IFC = {
    "wall": "IfcWall", "floor": "IfcSlab.FLOOR", "ceiling": "IfcCovering.CEILING", "slab": "IfcSlab",
    "column": "IfcColumn", "beam": "IfcBeam", "door": "IfcDoor", "window": "IfcWindow", "stair": "IfcStair",
    "stairs": "IfcStair", "railing": "IfcRailing", "covering": "IfcCovering.CEILING", "lamp": "IfcLamp",
    "light": "IfcLightFixture", "lighting": "IfcLightFixture", "heater": "IfcSpaceHeater", "outlet": "IfcOutlet",
    "switch": "IfcSwitchingDevice", "furniture": "IfcFurniture", "clutter": "IfcBuildingElementProxy",
    "other": "IfcBuildingElementProxy", "object": "IfcBuildingElementProxy", "pipe": "IfcPipeSegment",
    "person": None,
}


def cls(name, ifc=None, definition=None):
    d = {"name": name, "ifc": ifc if ifc is not None else IFC.get(name, "IfcBuildingElementProxy")}
    if definition:
        d["definition"] = definition
    return d


FURN = "IfcFurniture"
LIVINGBIM_IFC = {
    "wall": "IfcWall", "floor": "IfcSlab.FLOOR", "ceiling": "IfcCovering.CEILING", "door": "IfcDoor",
    "doorframe": "IfcDoor", "window": "IfcWindow", "column": "IfcColumn", "stair": "IfcStair", "railing": "IfcRailing",
    "elevator": "IfcTransportElement.ELEVATOR", "platform": "IfcSlab", "light": "IfcLightFixture",
    "vent": "IfcAirTerminal", "outlet": "IfcOutlet", "alarm": "IfcAlarm", "thermostat": "IfcUnitaryControlElement",
    "utilities": "IfcDistributionElement", "utilitybox": "IfcDistributionElement", "wires": "IfcCableSegment",
    "waterfountain": "IfcSanitaryTerminal", "chair": FURN, "table": FURN, "desk": FURN, "bench": FURN, "sofa": FURN,
    "storage": FURN, "cabinet": FURN, "shelves": FURN, "bookshelf": FURN, "curtain": "IfcCovering",
    "person": None, "button": "IfcSwitchingDevice", "projector": "IfcAudioVisualAppliance",
    "tv": "IfcAudioVisualAppliance", "computer": "IfcCommunicationsAppliance",
}

# 3DSES supplementary Table 7 (Gold); Table 8 (Silver) uses the same wording for the shared classes.
D3 = {
    "column": "vertical structural element that supports weight, typically made of concrete, or metal",
    "components": "building equipment excluding furniture (e.g. trash bin, hotspot wifi, electronics, etc.)",
    "covering": "upper interior element of a room (e.g. suspended ceiling)",
    "damper": "smoke detectors",
    "door": "moving building element that provides access for people to pass through",
    "exit sign": "building element that indicates emergency exit, typically with green lighting",
    "fire terminal": "building equipment for fire safety, that provides fluid to suppress fire or that triggers "
                     "audible alarms",
    "furniture": "common furnishings such as chairs, tables, etc.",
    "heater": "building element that provides heat, includes the pipes",
    "lamp": "building element that provides artificial light",
    "outlet": "utility element that provides access to electrical power",
    "railing": "frame assembly adjacent to some boundaries or human circulations (e.g. stairs)",
    "slab": "structural element providing the lower support (often made in concrete)",
    "stair": "structural element that allows moving between floors",
    "switch": "utility element that controls the flow of electricity, typically to a lamp",
    "wall": "vertical structural element, often made of stone or concrete, that divides or encloses a space",
    "window": "building element that provides natural light and/or fresh air",
    "clutter": "all elements that are unrelated to the building structure and equipment, e.g. clothes, plants, "
               "small office supplies, persons; every point that belongs to no other class",
}

# ---------------------------------------------------------------------------------------------------------------
# Per dataset: vocabulary (agent side), raw label name -> class, annotation states (null), scoring sets.
# scoring sets: paper_bim = classes evaluated in a published BIM/geometry reconstruction on this data,
# paper_seg = classes in the published segmentation evaluation, reference_model = classes the reference model
# contains. The `paper` mode = the set named by `default` if given, else paper_bim, else paper_seg, else the
# fallback; the `all` mode = the whole vocabulary. Annotation states are never scored.
# ---------------------------------------------------------------------------------------------------------------
SPEC = {
    "bimnet": dict(
        vocab=[cls("wall", definition="wall, including pictures hung on it"),
               cls("slab", definition="floor and ceiling surfaces (one class)"),
               cls("beam"), cls("column"), cls("door"), cls("window", definition="window incl. blinds"),
               cls("stair"), cls("railing"), cls("lighting"), cls("furniture"),
               cls("sanitary", "IfcSanitaryTerminal"), cls("equipment", "IfcElectricAppliance"),
               cls("object", definition="other building objects (IfcBuildingElementProxy)"),
               cls("other", None, "anything not covered above (void, misc.)")],
        states=[],
        scoring=dict(paper_bim=["wall", "door", "window"],
                     paper_seg=["wall", "slab", "beam", "column", "door", "window", "stair", "railing", "lighting",
                                "furniture", "sanitary", "equipment", "object", "other"],
                     reference_model=["wall", "column", "beam", "slab", "door", "window", "stair", "railing"]),
        default="reference_model",
        definitions="BIMNet paper, Table 3 (class-to-IFC mapping)",
        source="BIMNet, Automation in Construction 2025 (S0926580525001360): GT BIM has 8 classes; reconstruction "
               "baseline tables report wall/door/window; segmentation mIoU over all 14"),
    "dekh": dict(
        vocab=[cls("floor", definition="the bottom horizontal enclosing element of spaces; inclined surfaces are not "
                                       "floor"),
               cls("ceiling", definition="the top horizontal enclosing element of spaces, including suspended ceilings "
                                         "and coverings of structural elements"),
               cls("wall", definition="a vertical construction that bounds or subdivides spaces, up to the ceiling or "
                                      "bottom slab surface; includes larger glass areas, skirting boards and attached "
                                      "objects without a class of their own (pictures, light switches)"),
               cls("door", definition="a lining and one or several panels (the lining is part of the door); fixed "
                                      "glass or panels beside the leaf are door if their area is at most 1.5 times "
                                      "the leaf area, otherwise wall"),
               cls("window", definition="provides natural light and fresh air, incl. skylights; without a visible "
                                        "lining only the panel is window; openings and voids are not annotated"),
               cls("other", None, "every other object (columns, lamps, furniture, equipment, ...)")],
        definitions="Kaufmann et al., EC3 2023 (doi 10.35490/EC3.2023.241), 'Annotation Guidelines' (the guideline "
                    "the labels follow, per BIMStruct3D); 'other' is this benchmark's merge of the unnamed ids",
        rename={"class_%d" % i: "other" for i in (5, 7, 14, 18, 25, 26, 202, 203, 206, 213)},
        states=["class_0"],
        scoring=dict(paper_bim=["wall", "door"], paper_seg=None,
                     reference_model=["wall", "door", "window", "floor", "ceiling"]),
        source="BIMStruct3D (arXiv 2604.24311): models wall/door/column, evaluates wall + door on DeKH; label ids "
               "outside 2/3/4/8/11 map to 'other', except id 0, which the benchmark treats as an annotation state"),
    "3dses_gold": dict(
        vocab=[cls("column", definition=D3["column"]),
               cls("components", "IfcBuildingElementProxy", D3["components"]),
               cls("covering", definition=D3["covering"]),
               cls("damper", "IfcDamper", D3["damper"]), cls("door", definition=D3["door"]),
               cls("exit sign", "IfcLightFixture.SECURITYLIGHTING", D3["exit sign"]),
               cls("fire terminal", "IfcFireSuppressionTerminal", D3["fire terminal"]),
               cls("furniture", definition=D3["furniture"]), cls("heater", definition=D3["heater"]),
               cls("lamp", definition=D3["lamp"]), cls("outlet", definition=D3["outlet"]),
               cls("railing", definition=D3["railing"]), cls("slab", definition=D3["slab"]),
               cls("stair", definition=D3["stair"]), cls("switch", definition=D3["switch"]),
               cls("wall", definition=D3["wall"]), cls("window", definition=D3["window"]),
               cls("clutter", None, D3["clutter"])],
        definitions="3DSES arXiv 2501.17534, supplementary Table 7 (verbatim)",
        states=[],
        scoring=dict(paper_bim=None,
                     paper_seg=["column", "components", "covering", "damper", "door", "exit sign", "fire terminal",
                                "furniture", "heater", "lamp", "outlet", "railing", "slab", "stair", "switch", "wall",
                                "window", "clutter"],
                     reference_model=["column", "components", "covering", "damper", "door", "exit sign",
                                      "fire terminal", "furniture", "heater", "lamp", "outlet", "railing", "slab",
                                      "stair", "switch", "wall", "window"]),
        source="3DSES (arXiv 2501.17534), Table 7; segmentation scores all 18 classes; CAD has 17 IFC groups"),
    "3dses_silver": dict(
        vocab=[cls("column", definition=D3["column"]),
               cls("covering", definition=D3["covering"] + "; includes smoke detectors mounted on it"),
               cls("door", definition=D3["door"]),
               cls("exit sign", "IfcLightFixture.SECURITYLIGHTING", D3["exit sign"]),
               cls("heater", definition=D3["heater"]), cls("lamp", definition=D3["lamp"]),
               cls("railing", definition=D3["railing"]), cls("slab", definition=D3["slab"]),
               cls("stair", definition=D3["stair"]),
               cls("wall", definition=D3["wall"] + "; includes the power outlets, switches and fire alarms mounted "
                                                   "on it"),
               cls("window", definition=D3["window"]),
               cls("clutter", None, D3["clutter"] + "; also furniture, building equipment (bins, wifi hotspots, "
                                                    "electronics), fire extinguishers and smoke detectors that do "
                                                    "not sit on the ceiling")],
        definitions="Table 7 wording (Table 8 repeats it) + the Gold -> Silver merges of supplementary §7: outlet, "
                    "switch -> wall; damper -> covering or clutter; fire terminal -> wall or clutter; components, "
                    "furniture -> clutter",
        states=[],
        scoring=dict(paper_bim=None,
                     paper_seg=["column", "covering", "door", "exit sign", "heater", "lamp", "railing", "slab",
                                "stair", "wall", "window", "clutter"],
                     reference_model=["column", "covering", "door", "exit sign", "heater", "lamp", "railing",
                                      "slab", "stair", "wall", "window"]),
        source="3DSES (arXiv 2501.17534), Table 8 (Silver/Bronze 12 classes)"),
    "livingbim": dict(
        vocab=None,                                   # = vocabulary.json minus states, IFC from LIVINGBIM_IFC
        states=["unknown"],
        scoring=dict(paper_bim=None, paper_seg=None,
                     reference_model=["wall", "floor", "ceiling", "door", "column", "stair", "railing"]),
        fallback="reference_model",
        source="S2Bench scores the structural and opening classes present in the LivingBIM as-designed IFC."),
    "cras_lab": dict(
        vocab=None,                                   # = CRAS label names minus states
        states=["unassigned"],
        scoring=dict(paper_bim=None, paper_seg=None,
                     reference_model=["ceiling", "floor", "wall", "door", "window", "stairs"]),
        fallback="reference_model",
        source="S2Bench scores the structural and opening classes of the CRAS Labs as-built IFC (Data 2023, 8(6), 101)."),
    "tum_facade": dict(
        vocab=[cls("wall", "IfcWall", "walls excluding any decorative elements (CityGML WallSurface)"),
               cls("window", "IfcWindow", "windows excluding any decorative elements (CityGML Window)"),
               cls("door", "IfcDoor", "including garage doors (CityGML Door)"),
               cls("balcony", "IfcSlab.BALCONY", "excluding pillars and other supportive structures"),
               cls("molding", "IfcCovering.MOLDING", "decorative static elements adhering to a building (e.g. "
                                                     "cornices)"),
               cls("deco", "IfcBuildingElementProxy", "decorative elements mounted to a building (e.g. flags, "
                                                      "gargoyles, lights)"),
               cls("column", "IfcColumn", "excluding cornices (cornices are molding)"),
               cls("arch", "IfcBuildingElementProxy", "only surfaces oriented downwards"),
               cls("drainpipe", "IfcPipeSegment", "pipes and rain gutters of a building"),
               cls("stairs", "IfcStair", "stairs excluding support structures (e.g. poles)"),
               cls("ground surface", "IfcSlab.BASESLAB", "any other ground surfaces inside a building envelope "
                                                         "(CityGML GroundSurface)"),
               cls("terrain", "IfcGeographicElement.TERRAIN", "any other ground surfaces outside a building envelope "
                                                              "(e.g. sidewalks)"),
               cls("roof", "IfcRoof", "any surfaces relating to a roof structure, incl. dormers (CityGML "
                                      "RoofSurface)"),
               cls("blinds", "IfcShadingDevice", "window closures, open or closed"),
               cls("outer ceiling surface", "IfcSlab", "ceilings within a building (CityGML OuterCeilingSurface)"),
               cls("other", "IfcBuildingElementProxy", "any other elements")],
        definitions="Wysocki et al. 2022, ISPRS Archives XLVI-2/W1-2022-529, Table 1 (verbatim descriptions + "
                    "CityGML class)",
        states=["unassigned", "interior"],            # interior = laser reflections inside the building
        scoring=dict(paper_bim=["window", "door"], paper_seg=None,
                     reference_model=["wall", "window", "door", "roof", "ground surface", "outer ceiling surface"]),
        default="reference_model",
        source="Scan2LoD3 (arXiv 2305.06314) reconstructs/evaluates windows and doors; the dataset paper has no "
               "segmentation experiment; LoD3 CityGML holds WallSurface/Window/Door/Roof/Ground/OuterCeiling"),
    "heritage_arch": dict(
        vocab=[cls("arch", "IfcBuildingElementProxy", "arches on the facade and arches dividing one vault from "
                                                      "another, but only if they jut out"),
               cls("column", definition="only stand-alone columns or pillars, with circular or square section; "
                                        "half-columns and half-pilasters leaning on walls are moulding"),
               cls("moulding", "IfcCovering.MOLDING", "stuccos and all other mouldings (around windows and doors, "
                                                      "decorative mouldings, cornices, eaves): everything that "
                                                      "protrudes from the masonry, incl. half-columns and "
                                                      "half-pilasters"),
               cls("floor", definition="CityGML FloorSurface"),
               cls("door/window", "IfcDoor|IfcWindow", "doors and windows (one class); their surrounding mouldings "
                                                       "are moulding"),
               cls("wall", definition="CityGML WallSurface"),
               cls("stair"),
               cls("vault", "IfcBuildingElementProxy", "every type of vault (barrel, cross, dome, ...); vaults "
                                                       "divided by a protruding arch are split at the arch"),
               cls("roof", "IfcRoof", "CityGML RoofSurface"),
               cls("other", "IfcBuildingElementProxy", "everything that does not fall within the other classes but "
                                                       "is part of or adjacent to the building, e.g. downpipes, "
                                                       "benches, balustrades, paintings, altars, statues, "
                                                       "waterspouts")],
        definitions="ArCH guidelines: Matrone et al. 2020, ISPRS Archives XLIII-B2-2020-1419, §3, §4.1 and Fig. 3 "
                    "(class taxonomy: floor/wall/roof -> CityGML surfaces); Pellis et al. 2025, Data in Brief "
                    "60:111661, §3 ('other'). floor, wall, stair, roof have no text definition there",
        states=["background"],
        scoring=dict(paper_bim=None,
                     paper_seg=["arch", "column", "moulding", "floor", "door/window", "wall", "stair", "vault", "roof"],
                     reference_model=None),
        source="ArCH benchmark (Matrone et al. 2020): 'other' recommended to be excluded; Pellis 2022 drops "
               "background points"),
    "japan_rc_bridges": dict(
        vocab=[cls("abutment", "IfcBridgePart.ABUTMENT"), cls("girder", "IfcBeam.GIRDER_SEGMENT"),
               cls("deck", "IfcSlab"), cls("parapet", "IfcWall.PARAPET"),
               cls("others", "IfcGeographicElement", "all remaining elements that do not belong to the other four "
                                                     "classes, such as vegetation, utilities, drainage components, "
                                                     "surrounding terrain and other non-structural or auxiliary "
                                                     "objects")],
        definitions="Figshare 28091453, dataset description for the class others",
        states=[],
        scoring=dict(paper_bim=None, paper_seg=["abutment", "girder", "deck", "parapet", "others"],
                     reference_model=None),
        source="Lin et al., CACAIE 2025 (doi 10.1111/mice.13422): all 5 classes, 'others' reported separately"),
    "semantic_bridge": dict(
        vocab=[cls("ground", "IfcGeographicElement.TERRAIN",
                   "the low-lying surroundings of the bridge, including roads, grass and other types of horizontally "
                   "spreading vegetation, including soil"),
               cls("high vegetation", "IfcGeographicElement.VEGETATION",
                   "bushes, shrubs, foliage and other vegetation that can be clearly identified"),
               cls("abutment", "IfcBridgePart.ABUTMENT",
                   "the structure that connects the deck of the bridge to the ground at the ends of a span"),
               cls("superstructure", "IfcBridgePart.SUPERSTRUCTURE",
                   "solely the spanning elements, excluding the top surface"),
               cls("top surface", "IfcSlab", "the deck: the whole upper part of the bridge (a road or a railway); it "
                                             "ends on top of the abutment"),
               cls("railing", "IfcRailing.GUARDRAIL", "all structures designed to provide support, safety and "
                                                      "guidance for people and vehicles, including traffic barriers"),
               cls("traffic sign", "IfcSign", "traffic signs and other objects relevant to the road system, "
                                              "including their mounting; includes street lighting"),
               cls("pillar", "IfcColumn.PIERSTEM", "the support of the superstructure without the abutment; can have "
                                                   "different shapes")],
        definitions="SemanticBridge, arXiv 2512.15369 (preprint of DIBE 2026), Table 4 'Class definitions' "
                    "(verbatim; id 5 is 'Deck' there)",
        states=["unlabeled"],
        scoring=dict(paper_bim=None,
                     paper_seg=["ground", "high vegetation", "abutment", "superstructure", "top surface", "railing",
                                "traffic sign", "pillar"],
                     reference_model=None),
        source="SemanticBridge (DIBE 2026): mIoU over all 9 ids incl. 'unlabeled' (dropped here: annotation state). "
               "Cambridge bridges, Lu & Brilakis 2019: slab/pier/pier cap/girder -> IFC (not this label scheme)"),
    "rohbau3d": dict(
        vocab=[cls("Ceiling", "IfcSlab"), cls("Slanted Ceiling", "IfcSlab"),
               cls("Ceiling Cutout", "IfcOpeningElement"),
               cls("Floor", "IfcSlab.FLOOR"), cls("Wall", "IfcWall"), cls("Drywall", "IfcWall.PARTITIONING"),
               cls("Wall Cutout", "IfcOpeningElement"), cls("Parapet", "IfcWall.PARAPET"),
               cls("Beam", "IfcBeam"), cls("Column", "IfcColumn"), cls("Staircase", "IfcStair"),
               cls("Window Cutout", "IfcOpeningElement"),
               cls("Window", "IfcWindow"), cls("Door Rough Opening", "IfcOpeningElement"),
               cls("Facade Element", "IfcBuildingElementProxy"), cls("Elevator Doors", "IfcDoor"),
               # the expansion of the abbreviation, not a definition
               cls("TGA", "IfcDistributionElement", "building services (Technische Gebäudeausrüstung, MEP)")],
        definitions="Rohbau3D Dataverse v4.0 class registry and Scientific Data (2025); cutout categories use the source names",
        states=["None"],
        scoring=dict(paper_bim=None, paper_seg=None, reference_model=None),
        fallback="all",
        source="S2Bench scores the 17 foreground classes in the Rohbau3D Dataverse v4.0 labels. 'None' is background."),
    "ugd": dict(
        vocab=[cls("wall"), cls("pillar", "IfcColumn"), cls("ceiling", "IfcSlab"), cls("floor"), cls("door"),
               cls("airduct", "IfcDuctSegment"), cls("cabletray", "IfcCableCarrierSegment.CABLETRAYSEGMENT"),
               cls("pipe"), cls("lamp", "IfcLightFixture"), cls("firehydrant", "IfcFireSuppressionTerminal")],
        states=[],
        scoring=dict(paper_bim=None,
                     paper_seg=["wall", "pillar", "ceiling", "floor", "door", "airduct", "cabletray", "pipe", "lamp",
                                "firehydrant"],
                     reference_model=None),
        source="Yue et al., CACAIE 2025 (doi 10.1111/mice.70020): all 10 classes in mIoU"),
    "s3dis": dict(
        vocab=[cls("ceiling"), cls("floor"), cls("wall"), cls("beam"), cls("column"), cls("window"), cls("door"),
               cls("table", "IfcFurniture.TABLE"), cls("chair", "IfcFurniture.CHAIR"),
               cls("sofa", "IfcFurniture.SOFA"), cls("bookcase", "IfcFurniture.SHELF"),
               cls("board", "IfcFurniture"), cls("stairs"),
               cls("clutter", None, "all other elements: everything that is none of the other classes")],
        definitions="S3DIS ReadMe / Armeni et al. CVPR 2016: structural elements (ceiling, floor, wall, beam, column, "
                    "window, door), furniture (table, chair, sofa, bookcase, board), clutter = all other elements; "
                    "no per-class definitions; stairs (17 files) is not in the ReadMe",
        states=[],
        scoring=dict(paper_bim=None,
                     paper_seg=["ceiling", "floor", "wall", "beam", "column", "window", "door", "table", "chair",
                                "sofa", "bookcase", "board", "clutter"],
                     reference_model=None),
        source="Armeni et al., CVPR 2016 and the S3DIS segmentation benchmark (PointNet onwards): mIoU over the 13 "
               "ReadMe classes; the common loaders fold stairs into clutter, here it is its own class (scored in "
               "mode all only)"),
    "stsd": dict(
        vocab=[cls("tunnel wall", "IfcWall", "the default class: every point that belongs to no other class"),
               cls("rail track", "IfcRail", "at the lower part of the tunnel"),
               cls("power track", "IfcRail.CONDUCTORRAIL", "located next to, or on the tunnel wall directly above, "
                                                           "the rail tracks"),
               cls("walkway", "IfcSlab", "middle part of the tunnel, on one side"),
               cls("pipe", "IfcPipeSegment", "about 20 cm in diameter, on one side"),
               cls("cable", "IfcCableSegment", "cable wires on the tunnel wall"),
               cls("attachment", "IfcDiscreteAccessory", "attachment equipment on the tunnel wall"),
               cls("person", None),
               cls("big bolt hole", "IfcVoidingFeature", "rectangular, only in quasi-rectangular tunnels"),
               cls("small bolt hole", "IfcVoidingFeature", "triangular, in quasi-rectangular and circular tunnels"),
               cls("signal line", "IfcCableSegment", "located next to the rail tracks"),
               cls("joint", "IfcVoidingFeature", "joints between shield tunnel segments")],
        definitions="STSD paper Table 2 'Annotation details' (as reproduced in github.com/lichking2017/STSD)",
        states=[],
        scoring=dict(paper_bim=None,
                     paper_seg=["tunnel wall", "rail track", "power track", "walkway", "pipe", "cable", "attachment",
                                "person", "big bolt hole", "small bolt hole", "signal line", "joint"],
                     reference_model=None),
        source="STSD (TUST 2024, doi 10.1016/j.tust.2024.105829): all 12 classes in mIoU"),

}


def spec_key(dataset, scene):
    if dataset == "3dses":
        return "3dses_gold" if scene.startswith("gold_") else "3dses_silver"
    return dataset


def vocabulary(key, scene_metas):
    s = SPEC[key]
    if s["vocab"] is not None:
        return s["vocab"]
    names = sorted({n for m in scene_metas for n in m["labels"].values()} - set(s["states"]))
    table = LIVINGBIM_IFC if key == "livingbim" else {}
    return [cls(n, table.get(n, IFC.get(n, "IfcFurniture" if key == "cras_lab" and n in CRAS_FURN else None)))
            for n in names]


CRAS_FURN = {"desk", "chair", "cabinet", "mobile_cabinet", "shelf", "divider", "hanger"}


def scoring(s, vocab_names):
    sets = dict(s["scoring"])
    if s.get("default"):                              # explicit choice overrides the paper-first rule
        default, basis = sets[s["default"]], s["default"]
    else:
        default = sets.get("paper_bim") or sets.get("paper_seg")
        basis = "paper_bim" if sets.get("paper_bim") else "paper_seg" if sets.get("paper_seg") else s.get("fallback")
    if default is None:
        default = vocab_names if s.get("fallback") == "all" else sets[s["fallback"]]
    for k, v in list(sets.items()) + [("paper", default)]:
        if v is not None:
            bad = [c for c in v if c not in vocab_names]
            if bad:
                raise RuntimeError(f"scoring set {k} has classes outside the vocabulary: {bad}")
    return {"mode": "paper", "per_class": True, "modes": {"all": list(vocab_names), "paper": default},
            "paper_basis": basis, "sets": sets}


def write(root, dataset):
    metas = {}
    for sj in sorted(glob.glob(os.path.join(root, "benchmark", dataset, "*", "scene.json"))):
        metas[os.path.dirname(sj)] = json.load(open(sj, encoding="utf-8"))
    groups = {}
    for d, m in metas.items():
        groups.setdefault(spec_key(dataset, m["scene"]), []).append((d, m))
    for key, items in groups.items():
        s = SPEC[key]
        vocab = vocabulary(key, [m for _, m in items])
        names = [c["name"] for c in vocab]
        sc = scoring(s, names)
        rename = s.get("rename", {})
        for d, m in items:
            label_map = {}
            for i, n in m["labels"].items():
                n2 = rename.get(n, n)
                if n in s["states"]:
                    label_map[i] = None
                elif n2 in names:
                    label_map[i] = n2
                else:
                    raise RuntimeError(f"{dataset}/{m['scene']}: label {i}={n!r} has no vocabulary class")
            spec = {"usage": USAGE, "classes": vocab}
            with open(os.path.join(d, "input", "classes.json"), "w", encoding="utf-8") as f:
                json.dump(spec, f, indent=1, ensure_ascii=False)
            ev = {"dataset": dataset, "scene": m["scene"], "label_file": "gt/labels_sem.npy",
                  "label_map": label_map,
                  "ignored_states": sorted({m["labels"][i] for i, v in label_map.items() if v is None}),
                  "scoring": sc, "scoring_source": s["source"],
                  "thresholds_m": None, "surface_sampling_m": None}
            with open(os.path.join(d, "gt", "evaluator.json"), "w", encoding="utf-8") as f:
                json.dump(ev, f, indent=1, ensure_ascii=False)
        print(f"  {dataset}[{key}]: {len(items)} scenes, all = {len(names)} classes, "
              f"paper ({sc['paper_basis']}) = {sc['modes']['paper']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("datasets", nargs="*")
    ap.add_argument("--root", default=DEFAULT_ROOT)
    a = ap.parse_args()
    known = sorted({k.split("_gold")[0].split("_silver")[0] for k in SPEC})
    for ds in a.datasets or known:
        if not glob.glob(os.path.join(a.root, "benchmark", ds, "*", "scene.json")):
            raise SystemExit(f"no prepared scenes for {ds}")
        write(a.root, ds)
    return 0


if __name__ == "__main__":
    sys.exit(main())
