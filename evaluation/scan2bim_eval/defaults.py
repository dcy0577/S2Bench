"""Dataset defaults for scan scoring, semantic transfer and reading source references."""
import copy

DOMAIN = {
    "bimnet": "indoor", "dekh": "indoor", "livingbim": "indoor", "cras_lab": "indoor", "3dses": "indoor",
    "rohbau3d": "indoor", "ugd": "indoor", "s3dis": "indoor", "stsd": "tunnel", "tum_facade": "facade",
    "heritage_arch": "heritage", "japan_rc_bridges": "bridge", "semantic_bridge": "bridge",
}

# thresholds: cloud -> model recall distances; primary: headline recall; sampling: model surface sample spacing;
# assign: max point-to-surface distance at which a cloud point takes a component's class/instance;
# voxel: occupancy grid for volumetric IoU against reference models.
DOMAIN_DEFAULTS = {
    "indoor":   dict(thresholds_m=[0.02, 0.05, 0.10], primary_threshold_m=0.05, surface_sampling_m=0.02,
                     assign_max_m=0.10, voxel_m=0.05),
    "tunnel":   dict(thresholds_m=[0.02, 0.05, 0.10], primary_threshold_m=0.05, surface_sampling_m=0.02,
                     assign_max_m=0.10, voxel_m=0.05),
    "heritage": dict(thresholds_m=[0.02, 0.05, 0.10], primary_threshold_m=0.05, surface_sampling_m=0.02,
                     assign_max_m=0.10, voxel_m=0.05),
    "facade":   dict(thresholds_m=[0.05, 0.10, 0.20], primary_threshold_m=0.10, surface_sampling_m=0.05,
                     assign_max_m=0.20, voxel_m=0.10),
    "bridge":   dict(thresholds_m=[0.05, 0.10, 0.20], primary_threshold_m=0.10, surface_sampling_m=0.05,
                     assign_max_m=0.20, voxel_m=0.10),
}

# TUM-FAÇADE uses a 5 cm on-surface tolerance for semantic assignment.
# The paper reports scan coverage at 5 cm and reference surface F1 at 10 cm across domains.
DATASET_DEFAULTS = {
    "tum_facade": dict(thresholds_m=[0.10, 0.20, 0.40], primary_threshold_m=0.20, surface_tol_m=0.05),
}

COMMON = dict(
    max_samples=20_000_000,       # model surface samples; above it the spacing grows (reported)
    surface_tol_m=None,           # a cloud point within this of a surface lies on it (semantic transfer, contact
                                  # graph); None = smallest threshold
    support_tol_m=None,           # cloud points within this support a surface (reference elements observed, scan
                                  # evidence for unmatched components); None = largest threshold
    observed_tol_m=None,          # reference surface with a cloud point within this is observed; reference-side
                                  # recall / class IoU count observed surface only; None = primary threshold
    match_iou=[0.5, 0.25],        # component matching thresholds, first = primary
    min_instance_points=200,      # smaller GT instances are ignored (neither TP nor FN)
    seg_major=0.5,                # over/under-segmentation: share of the fragment inside the host
    seg_minor=0.1,                # ... and minimum share of the host covered by the fragment
    region_cell_m=0.5,            # evaluation region = cells with cloud points, dilated by one cell
    clash_voxel_m=0.02, clash_min_volume_m3=0.001, clash_min_fraction=0.01,
    dense_mesh_triangles=5000,    # a component with more triangles counts as a dense (scan-copy-like) mesh
    small_triangle_m2=0.01,       # triangles below this area count towards small_triangle_area_share
    ignored_classes=None,         # None = IGNORED_ALWAYS (+ IGNORED_CONTEXT outside mode "all"); a list overrides
                                  # both in every mode (points excluded like null labels)
    use_instance_labels=None,     # None = INSTANCE_LABELS_USABLE.get(dataset, True)
    min_reference_support=50,     # reference elements with fewer cloud points within support_tol_m are unobserved
    reference_class_map=None,     # None = REFERENCE_CLASS_MAP[dataset]; a dict here overrides it
    reference_kind=None,          # None = REFERENCE_KIND.get(dataset, "solid")
    seed=0,
)

# Catch-all annotation states are ignored in all modes. The paper also excludes
# the dataset-specific context classes below. The scored set comes from the scene protocol.
IGNORED_ALWAYS = {
    "bimnet": ["other"], "dekh": ["other"], "livingbim": ["clutter"], "3dses": ["clutter"],
    "tum_facade": ["other"], "heritage_arch": ["other"], "japan_rc_bridges": ["others"], "s3dis": ["clutter"],
}
_LIVINGBIM_KEEP = {"ceiling", "column", "door", "doorframe", "elevator", "floor", "platform", "railing", "stair",
                   "wall", "window"}
_CRAS_KEEP = {"ceiling", "floor", "wall", "door", "window", "stairs"}
IGNORED_CONTEXT = {
    "bimnet": ["lighting", "furniture", "sanitary", "equipment", "object"],
    "livingbim": "*except*", "cras_lab": "*except*",       # every other vocabulary class (resolved in scene.py)
    "stsd": ["person"],
    "tum_facade": ["terrain"],
    "semantic_bridge": ["ground", "high vegetation", "traffic sign"],
    "s3dis": ["table", "chair", "sofa", "bookcase", "board"],
}
IGNORED_EXCEPT = {"livingbim": _LIVINGBIM_KEEP, "cras_lab": _CRAS_KEEP}

# LivingBIM instance labels (slice fragments merged by datasets/prepare.py) follow the annotators' granularity, not
# BIM elements (walls split into bands / faces: L3_C110 has 21 wall instances, its IFC 5 walls): instance-label
# component metrics are disabled there; the reference models provide LivingBIM's component metrics.
# S3DIS instances are per room and a wall instance is one planar face: a wall between two rooms is two instances
# (one per face), a hallway wall one instance along several offices (area_3 hallway_1: 11.2 m), so a BIM wall solid cannot match them one-to-one: disabled as well (no reference
# model either, so S3DIS has no component metrics until an instance rule is annotated).
INSTANCE_LABELS_USABLE = {"livingbim": False, "s3dis": False}

# Reference model element -> evaluation class (instances for BIM-level metrics). Keys: IFC entity, optionally
# with ".PREDEFINEDTYPE" (subtypes match: IfcWall covers IfcWallStandardCase); CityGML feature/surface type; OBJ
# group. Unlisted elements are excluded from the reference comparison.
# Inline notes identify benchmark mapping conventions.
REFERENCE_CLASS_MAP = {
    "bimnet": {"IfcWall": "wall", "IfcCurtainWall": "wall",   # benchmark maps curtain walls to wall
               "IfcSlab": "slab", "IfcCovering.CEILING": "slab", "IfcBeam": "beam", "IfcColumn": "column",
               "IfcDoor": "door", "IfcWindow": "window", "IfcStair": "stair", "IfcStairFlight": "stair",
               "IfcRailing": "railing"},
    "dekh": {"IfcWall": "wall", "IfcDoor": "door", "IfcWindow": "window",
             "IfcCurtainWall": "window",                      # benchmark maps glazed façades to window
             "IfcSlab.FLOOR": "floor", "IfcSlab": "floor", "IfcCovering.CEILING": "ceiling",
             "IfcColumn": "other", "IfcStair": "other", "IfcRailing": "other"},
    "livingbim": {"IfcWall": "wall", "IfcSlab.FLOOR": "floor", "IfcCovering.CEILING": "ceiling",
                  "IfcDoor": "door", "IfcColumn": "column", "IfcStair": "stair", "IfcStairFlight": "stair",
                  "IfcRailing": "railing",
                  "IfcCurtainWall": "window"},                # README: windows are modelled as curtain walls
    "cras_lab": {"IfcWall": "wall", "IfcColumn": "wall",      # benchmark maps columns to wall in this vocabulary
                 "IfcSlab.FLOOR": "floor", "IfcCovering.CEILING": "ceiling", "IfcDoor": "door",
                 "IfcWindow": "window", "IfcStair": "stairs", "IfcStairFlight": "stairs",
                 "IfcSlab.LANDING": "stairs"},
    "tum_facade": {"WallSurface": "wall", "Window": "window", "Door": "door", "RoofSurface": "roof",
                   "GroundSurface": "ground surface", "OuterCeilingSurface": "outer ceiling surface"},
    "3dses_gold": {"IfcWall": "wall", "IfcSlab": "slab", "IfcCovering": "covering", "IfcDoor": "door",
                   "IfcWindow": "window", "IfcColumn": "column", "IfcStair": "stair", "IfcRailing": "railing",
                   "IfcLamp": "lamp", "IfcLightFixture": "exit sign", "IfcSpaceHeater": "heater",
                   "IfcOutlet": "outlet", "IfcSwitchingDevice": "switch", "IfcDamper": "damper",
                   "IfcFireSuppressionTerminal": "fire terminal", "IfcFurniture": "furniture",
                   "IfcBuildingElementProxy": "components"},
    "3dses_silver": {"IfcWall": "wall", "IfcOutlet": "wall", "IfcSwitchingDevice": "wall", "IfcSlab": "slab",
                     "IfcCovering": "covering", "IfcDoor": "door", "IfcWindow": "window", "IfcColumn": "column",
                     "IfcStair": "stair", "IfcRailing": "railing", "IfcLamp": "lamp",
                     "IfcLightFixture": "exit sign", "IfcSpaceHeater": "heater"},
}

# Reference representation: "solid" (closed elements, volumetric IoU) or "surface" (CityGML boundary surfaces,
# 3DSES meshes without instances: surface-voxel IoU, class level only for OBJ).
REFERENCE_KIND = {"tum_facade": "surface", "3dses": "surface"}


def defaults_for(dataset):
    """COMMON, then the domain's values, then the dataset's (each may override the one before)."""
    d = copy.deepcopy(COMMON)
    d.update(copy.deepcopy(DOMAIN_DEFAULTS[DOMAIN.get(dataset, "indoor")]))
    d.update(copy.deepcopy(DATASET_DEFAULTS.get(dataset, {})))
    d["domain"] = DOMAIN.get(dataset, "indoor")
    return d
