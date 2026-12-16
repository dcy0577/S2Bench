"""Aligned source reference readers."""
import xml.etree.ElementTree as ET

import numpy as np

GML_SEM = ("WallSurface", "RoofSurface", "GroundSurface", "ClosureSurface", "OuterCeilingSurface",
           "OuterFloorSurface", "Window", "Door", "BuildingInstallation")


def _map_ifc(el, mapping):
    """Best mapping entry for an ifcopenshell element (same scoring as Vocabulary.from_ifc)."""
    best, out = None, None
    pre = getattr(el, "PredefinedType", None)
    for key, cls in mapping.items():
        ent, _, mpre = key.partition(".")
        try:
            if not el.is_a(ent):
                continue
        except Exception:  # noqa: BLE001
            continue
        if mpre and (pre or "").upper() != mpre.upper():
            continue
        s = (2 if el.is_a().lower() == ent.lower() else 1) + (1 if mpre else 0)
        if best is None or s > best:
            best, out = s, cls
    return out


def _ifc_elements(path, mapping):
    """Reference instances: a mapped element joins mapped aggregate ancestors of the SAME class (a stair and its
    flights), never one of another class (a door in a curtain wall stays a door); an unmapped part joins its
    nearest mapped ancestor (curtain-wall plates), else its top-most aggregate (a beam grid), with class None."""
    from .ifcio import load_ifc
    els, info = load_ifc(path)
    by = {e["guid"]: e for e in els}
    for e in els:
        e["_cls"] = _map_ifc(e["_el"], mapping)

    def ancestors(e):
        cur, seen = e, set()
        while cur["parent"] in by and cur["guid"] not in seen:
            seen.add(cur["guid"])
            cur = by[cur["parent"]]
            yield cur

    memo = {}

    def head(e):
        if e["guid"] in memo:
            return memo[e["guid"]]
        h = e
        if e["_cls"]:
            for a in ancestors(e):
                if a["_cls"] == e["_cls"]:
                    h = a
                elif a["_cls"]:
                    break
        else:                                       # unmapped: nearest mapped ancestor, else top-most ancestor
            anc = list(ancestors(e))                # (as submission.py groups untagged parts)
            a = next((a for a in anc if a["_cls"]), None)
            h = head(a) if a is not None else (anc[-1] if anc else e)
        memo[e["guid"]] = h
        return h

    out = {}
    for e in els:
        h = head(e)
        d = out.setdefault(h["guid"], {"id": h["guid"], "type": h["entity"], "cls": h["_cls"], "parts": []})
        if len(e["F"]):
            d["parts"].append((e["V"], e["F"]))
    res = []
    for d in out.values():
        if not d["parts"]:
            continue
        off, Vs, Fs = 0, [], []
        for V, F in d["parts"]:
            Vs.append(V); Fs.append(F + off); off += len(V)
        res.append({"id": d["id"], "type": d["type"], "cls": d["cls"], "V": np.concatenate(Vs),
                    "F": np.concatenate(Fs)})
    return res, info


def _gml_elements(path, mapping):
    import shapely
    from shapely.geometry import Polygon
    feats = {}
    stack = []
    for ev, el in ET.iterparse(path, events=("start", "end")):
        tag = el.tag.rsplit("}", 1)[-1]
        if ev == "start":
            gid = next((v for k, v in el.attrib.items() if k.rsplit("}", 1)[-1] == "id"), None)
            stack.append((tag, gid))
            continue
        stack.pop()
        if tag != "Polygon":
            continue
        sem = next(((t, g) for t, g in reversed(stack) if t in GML_SEM), None)
        if sem is None:
            el.clear()
            continue
        rings = {"exterior": [], "interior": []}
        for r in el.iter():
            rt = r.tag.rsplit("}", 1)[-1]
            if rt not in rings:
                continue
            pl = [x for x in r.iter() if x.tag.rsplit("}", 1)[-1] == "posList"]
            if pl:
                xyz = np.array(pl[0].text.split(), dtype=np.float64).reshape(-1, 3)
            else:
                xyz = np.array([x.text.split() for x in r.iter() if x.tag.rsplit("}", 1)[-1] == "pos"],
                               dtype=np.float64)
            rings[rt].append(xyz)
        el.clear()
        if not rings["exterior"] or len(rings["exterior"][0]) < 3:
            continue
        ext = rings["exterior"][0]
        o = ext.mean(0)
        _, _, vt = np.linalg.svd(ext - o, full_matrices=False)
        e1, e2 = vt[0], vt[1]
        to2 = lambda x: np.stack([(x - o) @ e1, (x - o) @ e2], 1)  # noqa: E731
        try:
            poly = Polygon(to2(ext), [to2(h) for h in rings["interior"] if len(h) >= 3])
            if not poly.is_valid:
                poly = poly.buffer(0)
            tris = shapely.get_parts(shapely.constrained_delaunay_triangles(poly))
        except Exception:  # noqa: BLE001 -- degenerate ring
            continue
        key = sem[1] or "%s_%d" % (sem[0], len(feats))
        f = feats.setdefault(key, {"id": key, "type": sem[0], "cls": mapping.get(sem[0]), "tris": []})
        for tri in tris:
            q = np.array(tri.exterior.coords)[:3]
            f["tris"].append(o + q[:, :1] * e1 + q[:, 1:] * e2)
    res = []
    for f in feats.values():
        if f["tris"]:
            T = np.array(f["tris"])
            res.append({"id": f["id"], "type": f["type"], "cls": f["cls"], "V": T.reshape(-1, 3),
                        "F": np.arange(len(T) * 3).reshape(-1, 3)})
    return res, {"features": len(res)}
