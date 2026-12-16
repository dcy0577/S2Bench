"""Presentation of a Rhino submission, read from its model.3dm with rhino3dm (no Rhino needed): per component the
colour Rhino draws it with, its render material, its layer and its object user text. Only the IFC deliverable uses
it (ifc_export); the evaluator never reads the .3dm."""
import os


def _material_index(a, layer):
    """Render material index of an object (-1 = Rhino's default material). Material from parent = from layer for
    top-level objects, which every component is (block instances are exported as one component)."""
    import rhino3dm as r
    if a.MaterialSource == r.ObjectMaterialSource.MaterialFromObject:
        return a.MaterialIndex
    return layer.RenderMaterialIndex if layer is not None else -1


def load_presentation(path, components):
    """({component id: {"color": (r, g, b), "transparency": 0..1, "material": name | None, "layer": full path | None,
    "object_id": guid, "user_text": {key: value}}}, warnings) for the components whose manifest source_id is an
    object of the .3dm. Colour = the object's display colour (by layer / object / material / parent, as Rhino
    resolves it); transparency comes from its render material."""
    import rhino3dm as r
    f = r.File3dm.Read(path)
    if f is None:
        raise ValueError("rhino3dm cannot read %s" % path)
    objs = {str(o.Attributes.Id): o for o in f.Objects}
    out, missing = {}, []
    for c in components:
        sid = str((c.meta or {}).get("source_id") or "")
        o = objs.get(sid)
        if o is None:
            missing.append(c.id)
            continue
        a = o.Attributes
        lay = f.Layers.FindIndex(a.LayerIndex)
        mi = _material_index(a, lay)
        mat = f.Materials.FindIndex(mi) if mi >= 0 else None
        out[c.id] = {"color": tuple(int(x) for x in a.DrawColor(f)[:3]),
                     "transparency": float(mat.Transparency) if mat is not None else 0.0,
                     "material": (mat.Name or "material %d" % mi) if mat is not None else None,
                     "layer": lay.FullPath if lay is not None else None,
                     "object_id": sid, "user_text": {str(k): str(v) for k, v in a.GetUserStrings()}}
    warns = ["%s: %d component(s) without an object in the .3dm (no colour, layer or user text): %s"
             % (os.path.basename(path), len(missing), ", ".join(missing[:20]))] if missing else []
    return out, warns
