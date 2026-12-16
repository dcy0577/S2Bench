"""Load a neutral mesh package or IFC submission into a list of components.

Form A: folder with submission.json + geometry.obj. Form B: an .ifc file, or a folder whose submission.json names
an .ifc as its geometry. Nothing in a submission is executed; files are parsed as data only.
"""
import json
import os
from dataclasses import dataclass, field

import numpy as np

from .ifcio import PSET_NAMES
from .mesh import MAX_COORD_M
from .vocab import Vocabulary, norm

UNITS = {"m": 1.0, "meter": 1.0, "metre": 1.0, "meters": 1.0, "metres": 1.0,
         "mm": 1e-3, "millimeter": 1e-3, "millimetre": 1e-3, "millimeters": 1e-3, "millimetres": 1e-3,
         "cm": 1e-2, "centimeter": 1e-2, "centimetre": 1e-2, "centimeters": 1e-2, "centimetres": 1e-2, "dm": 0.1,
         "in": 0.0254, "inch": 0.0254, "inches": 0.0254, "ft": 0.3048, "foot": 0.3048, "feet": 0.3048}
FORMAT = "scan2bim-submission"
UNCLASSIFIED = "(unclassified)"                  # explicit "no class" tag (written by ifc_export for IFC)


class SubmissionError(Exception):
    """The submission cannot be read at all (no file, unparsable manifest, no geometry)."""


@dataclass
class Component:
    id: str
    name: str
    cls: str = None              # canonical vocabulary class, None = unclassified
    cls_raw: str = None          # tag value as written by the agent/exporter
    cls_source: str = "none"     # manifest | pset | classification | aggregate | entity | layer | ... | none
    ifc_entity: str = None
    V: np.ndarray = None
    F: np.ndarray = None
    meta: dict = field(default_factory=dict)


@dataclass
class Submission:
    path: str
    form: str                    # "mesh-package" | "ifc"
    components: list
    software: str = None
    exporter: str = None
    units: str = "m"
    manifest: dict = field(default_factory=dict)
    agent: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    info: dict = field(default_factory=dict)


def _apply_class(c, raw, source, vocab, warns):
    c.cls_raw = None if raw is None else str(raw)
    if raw is None or str(raw).strip() == "" or norm(raw) == norm(UNCLASSIFIED):
        c.cls, c.cls_source = None, "none"
        return
    if vocab is None:
        c.cls, c.cls_source = str(raw).strip(), source
        return
    name = vocab.resolve(raw)
    if name is None:
        warns.append("component %s: class %r is not in the vocabulary -> unclassified" % (c.id, raw))
        c.cls, c.cls_source = None, "invalid"
    else:
        c.cls, c.cls_source = name, source


def _read_manifest(folder):
    p = os.path.join(folder, "submission.json")
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8-sig") as f:
            m = json.load(f)
    except (OSError, ValueError) as e:
        raise SubmissionError("submission.json: %s" % e)
    if not isinstance(m, dict):
        raise SubmissionError("submission.json must hold a JSON object")
    if m.get("format") not in (None, FORMAT):
        raise SubmissionError("submission.json: format %r, expected %r" % (m.get("format"), FORMAT))
    comps = m.get("components", [])
    if not isinstance(comps, list) or not all(isinstance(c, dict) and c.get("id") is not None for c in comps):
        raise SubmissionError("submission.json: 'components' must be a list of objects with an 'id'")
    return m


def load_submission(path, vocab=None, class_fallback="entity"):
    """path: submission folder, or an .ifc file. vocab: Vocabulary (None = keep raw class strings)."""
    if isinstance(vocab, str):
        vocab = Vocabulary.load(vocab)
    path = os.path.abspath(path)
    if os.path.isfile(path) and path.lower().endswith(".ifc"):
        return _load_ifc(path, path, {}, vocab, class_fallback)
    if not os.path.isdir(path):
        raise SubmissionError("no such submission folder or .ifc file: %s" % path)
    m = _read_manifest(path)
    if m is None:
        ifcs = sorted(x for x in os.listdir(path) if x.lower().endswith(".ifc"))
        if len(ifcs) == 1:
            return _load_ifc(os.path.join(path, ifcs[0]), path, {}, vocab, class_fallback)
        raise SubmissionError("%s: no submission.json (and not exactly one .ifc file)" % path)
    geom = m.get("geometry") or "geometry.obj"
    if not isinstance(geom, str):
        raise SubmissionError("submission.json: 'geometry' must be a file name")
    gpath = os.path.realpath(os.path.join(path, geom))
    try:
        inside = os.path.commonpath([gpath, os.path.realpath(path)]) == os.path.realpath(path)
    except ValueError:                       # other drive / UNC
        inside = False
    if not inside:
        raise SubmissionError("geometry %r points outside the submission folder" % geom)
    if not os.path.isfile(gpath):
        raise SubmissionError("geometry file missing: %s" % gpath)
    if gpath.lower().endswith(".ifc"):
        return _load_ifc(gpath, path, m, vocab, class_fallback)
    if not gpath.lower().endswith(".obj"):
        raise SubmissionError("geometry must be .obj or .ifc, got %s" % geom)
    return _load_obj(gpath, path, m, vocab)


def _load_obj(gpath, folder, m, vocab):
    from .objio import read_obj
    warns = []
    units = str(m.get("units") or "m").strip().lower()
    if units not in UNITS:
        raise SubmissionError("submission.json: unknown units %r (use one of %s)" % (units, sorted(set(UNITS))))
    scale = UNITS[units]
    try:
        V, objs, w = read_obj(gpath)
    except ValueError as e:
        raise SubmissionError(str(e))
    except MemoryError:
        raise SubmissionError("geometry too large to load (%.1f GB OBJ)" % (os.path.getsize(gpath) / 2 ** 30))
    warns += w
    entries = {}
    for e in m.get("components", []):
        cid = str(e["id"])
        if cid in entries:
            warns.append("submission.json: duplicate component id %r (first entry kept)" % cid)
            continue
        entries[cid] = e
    faces = {}
    order = []
    for name, F in objs:
        if name in faces:
            warns.append("OBJ object %r appears more than once; parts merged" % name)
            faces[name] = np.concatenate([faces[name], F])
        else:
            faces[name] = F
            order.append(name)
    comps = []
    for name in order:
        F = faces[name]
        used = np.unique(F) if len(F) else np.zeros(0, dtype=np.int64)
        remap = np.full(len(V), -1, dtype=np.int64)
        remap[used] = np.arange(len(used))
        e = entries.get(name)
        c = Component(id=name, name=str((e or {}).get("name") or name), V=V[used] * scale,
                      F=remap[F] if len(F) else F)
        if e is None:
            warns.append("OBJ object %r has no entry in submission.json -> unclassified" % name)
        else:
            src = e.get("class_source")
            _apply_class(c, e.get("class"), "manifest:%s" % src if src else "manifest", vocab, warns)
            ie = e.get("ifc_entity")
            c.ifc_entity = ie.strip() if isinstance(ie, str) and ie.strip() else None
            c.meta = {k: v for k, v in e.items() if k not in ("id", "name", "class", "observed", "ifc_entity")}
        comps.append(c)
    n_obs = sum(1 for e in entries.values() if "observed" in e)
    if n_obs:
        warns.append("%d component(s) carry 'observed', which is not part of the format (the evaluator decides "
                     "visibility itself): ignored" % n_obs)
    for cid in entries:
        if cid not in faces:
            warns.append("submission.json component %r has no OBJ object (no geometry)" % cid)
    return Submission(path=folder, form="mesh-package", components=comps, software=m.get("software"),
                      exporter=m.get("exporter"), units=units, manifest={k: v for k, v in m.items()
                                                                        if k != "components"},
                      agent=_agent(m, warns), warnings=warns, info={"geometry": os.path.basename(gpath)})


def _agent(m, warns):
    a = m.get("agent")
    if a is None:
        return {}
    if not isinstance(a, dict):
        warns.append("submission.json: 'agent' must be an object, ignored")
        return {}
    return a


def _pset_tag(psets, key):
    for pname, props in (psets or {}).items():
        if norm(pname) in PSET_NAMES and isinstance(props, dict):
            for k, v in props.items():
                if norm(k) == key and v not in (None, ""):
                    return v
    return None


def _load_ifc(ifc_path, folder, m, vocab, class_fallback):
    from .ifcio import load_ifc
    warns = []
    try:
        els, info = load_ifc(ifc_path)
    except Exception as e:  # noqa: BLE001 -- ifcopenshell raises various types on broken files
        raise SubmissionError("cannot read IFC %s: %s" % (ifc_path, e))
    warns += info.pop("warnings", [])
    by_guid = {e["guid"]: e for e in els}
    over = {str(c["id"]): c for c in (m or {}).get("components", [])}
    for gid in over:
        if gid not in by_guid:
            warns.append("submission.json component %r is not a GlobalId in the IFC" % gid)
    n_obs = sum(1 for e in els
                if "observed" in over.get(e["guid"], {}) or _pset_tag(e["psets"], "observed") is not None)
    if n_obs:
        warns.append("%d IFC element(s) carry 'observed' (manifest or Scan2BIM pset), which is not part of the format "
                     "(the evaluator decides visibility itself): ignored" % n_obs)

    # explicit tag per element: manifest > Scan2BIM pset > classification reference
    for e in els:
        o = over.get(e["guid"])
        if o is not None and o.get("class") not in (None, ""):
            e["_tag"], e["_src"] = o.get("class"), "manifest"
        elif _pset_tag(e["psets"], "class") is not None:  # Class = "(unclassified)" is an explicit "no class"
            t = _pset_tag(e["psets"], "class")
            e["_tag"], e["_src"] = (UNCLASSIFIED, "none") if norm(t) == norm(UNCLASSIFIED) else (t, "pset")
        else:
            hit = next((r for r in e["class_refs"] if vocab is not None and vocab.resolve(r)), None)
            e["_tag"], e["_src"] = (hit, "classification") if hit else (None, None)

    # component unit: an element with its own tag stands alone; an untagged element joins the nearest tagged
    # aggregate ancestor. Without tagged ancestors, with the entity fallback, it is grouped like the reference
    # loader groups reference elements: an element whose entity maps to a class joins ancestors of the same class
    # only (a stair and its flights; a door in a curtain wall stays a door), an unmapped part joins its nearest
    # mapped ancestor; otherwise untagged parts join their top-most aggregate ancestor (a curtain wall = its plates)
    fb = {}

    def fb_cls(x):
        if x["guid"] not in fb:
            use = class_fallback == "entity" and vocab is not None
            fb[x["guid"]] = vocab.from_ifc(x["_el"])[0] if use else None
        return fb[x["guid"]]

    def ancestors(e):
        cur, seen = e, set()
        while cur["parent"] and cur["parent"] in by_guid and cur["guid"] not in seen:
            seen.add(cur["guid"])
            cur = by_guid[cur["parent"]]
            yield cur

    def tag_cls(x):
        t = x["_tag"]
        if t is None or t == UNCLASSIFIED or vocab is None:
            return t
        return vocab.resolve(t) or t

    def unit_of(e):
        if e["_tag"] is not None:                  # tagged: joins tagged ancestors of the same class (a stair
            if e["_tag"] == UNCLASSIFIED:          # and its tagged flights), never one of another class
                return e["guid"]
            head = e
            for a in ancestors(e):
                if a["_tag"] is None:
                    continue
                if tag_cls(a) == tag_cls(e):
                    head = a
                else:
                    break
            return head["guid"]
        anc = list(ancestors(e))
        tagged = next((a for a in anc if a["_tag"] is not None), None)
        if tagged is not None:
            return unit_of(tagged)
        if not anc:
            return e["guid"]
        own = fb_cls(e)
        if own is not None:
            head = e
            for a in anc:
                if fb_cls(a) == own:
                    head = a
                elif fb_cls(a) is not None:
                    break
            return head["guid"]
        mapped = next((a for a in anc if fb_cls(a) is not None), None)
        return unit_of(mapped) if mapped is not None else anc[-1]["guid"]

    units = {}
    for e in els:
        units.setdefault(unit_of(e), []).append(e)
    comps, n_amb = [], 0
    for gid, members in units.items():
        head = by_guid[gid]
        Vs, Fs, off = [], [], 0
        for e in members:
            if len(e["F"]):
                Vs.append(e["V"]); Fs.append(e["F"] + off); off += len(e["V"])
        if not Fs:
            continue
        c = Component(id=gid, name=str(head["name"] or gid), V=np.concatenate(Vs), F=np.concatenate(Fs))
        if head["_tag"] == UNCLASSIFIED:
            c.cls, c.cls_raw, c.cls_source = None, None, "none"
        elif head["_tag"] is not None:
            _apply_class(c, head["_tag"], head["_src"], vocab, warns)
            if len(members) > 1 and any(x is not head for x in members):
                c.meta["merged_children"] = sum(1 for x in members if x is not head)
        elif class_fallback == "entity" and vocab is not None:
            name, amb = vocab.from_ifc(head["_el"])
            if name is None:   # aggregate without a mapping: use the children's mapping if they agree
                kids = {vocab.from_ifc(x["_el"])[0] for x in members if x is not head}
                if len(kids) == 1 and None not in kids:
                    name = kids.pop()
            n_amb += amb
            c.cls, c.cls_raw = name, head["entity"]
            c.cls_source = "entity" if name else ("ambiguous" if amb else "none")
        pre = head["predefined"]
        c.ifc_entity = head["entity"] + ("." + pre if pre and pre not in ("NOTDEFINED", "USERDEFINED") else "")
        c.meta.update(rep_types=sorted({t for x in members for t in x["rep_types"]}), step_id=head["step_id"],
                      members=len(members))
        comps.append(c)
    if n_amb:
        warns.append("%d element(s): IFC entity maps to several classes -> unclassified" % n_amb)
    info.update(form="ifc", class_fallback=class_fallback)
    return Submission(path=folder, form="ifc", components=comps, software=(m or {}).get("software"),
                      exporter=(m or {}).get("exporter"), units="m",
                      manifest={k: v for k, v in (m or {}).items() if k != "components"},
                      agent=_agent(m or {}, warns), info=info, warnings=warns)


def summarize(sub):
    """Plain-dict summary used by `check` and copied into the results."""
    from collections import Counter
    per_cls = Counter(c.cls or "(unclassified)" for c in sub.components)
    src = Counter(c.cls_source for c in sub.components)
    nonempty = [c for c in sub.components if len(c.F)]
    allv = np.concatenate([c.V for c in nonempty]) if nonempty else np.zeros((0, 3))
    allv = allv[np.isfinite(allv).all(1) & (np.abs(allv) < MAX_COORD_M).all(1)]       # as mesh.clean keeps them
    bbox = [(allv.min(0).round(3) + 0.0).tolist(), (allv.max(0).round(3) + 0.0).tolist()] if len(allv) else None
    return {
        "path": sub.path, "form": sub.form, "software": sub.software, "exporter": sub.exporter, "units": sub.units,
        "components": len(sub.components), "empty_components": len(sub.components) - len(nonempty),
        "triangles": int(sum(len(c.F) for c in sub.components)),
        "classes": dict(sorted(per_cls.items())), "class_sources": dict(sorted(src.items())),
        "bbox_m": bbox, "warnings": len(sub.warnings),
    }
