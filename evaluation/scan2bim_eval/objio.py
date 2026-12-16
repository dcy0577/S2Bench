"""Minimal, dependency-free Wavefront OBJ reader/writer for submissions (one OBJ object per component)."""
import numpy as np


def read_obj(path):
    """Return (V (n,3) float64, [(object name, F (m,3) int64), ...] in file order, warnings).

    Objects are delimited by `o` lines; files without any `o` line are split by `g` lines instead. Faces with
    more than 3 vertices are fan-triangulated. Indices are 1-based, negative = relative to the current end.
    Streams the file into typed arrays (about 50 bytes per triangle)."""
    from array import array
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        use_o = any(line.startswith(("o ", "o\t")) for line in fh)
    verts = array("d")
    objs, warns = [], []
    cur = None
    pending = ""
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        for ln, raw in enumerate(fh, 1):
            line = pending + raw.strip()
            if line.endswith("\\"):
                pending = line[:-1] + " "
                continue
            pending = ""
            if not line or line[0] == "#":
                continue
            tok = line.split()
            key = tok[0]
            if key == "v":
                try:
                    verts.extend((float(tok[1]), float(tok[2]), float(tok[3])))
                except (IndexError, ValueError):
                    raise ValueError("%s:%d: bad vertex line %r" % (path, ln, raw.strip()))
            elif key == "f":
                if cur is None:
                    cur = array("q")
                    objs.append(("__unnamed__", cur))
                n = len(verts) // 3
                idx = []
                for t in tok[1:]:
                    try:
                        i = int(t.split("/", 1)[0])
                    except ValueError:
                        raise ValueError("%s:%d: bad face index %r" % (path, ln, t))
                    idx.append(i - 1 if i > 0 else n + i)
                if len(idx) < 3:
                    warns.append("line %d: face with %d vertices skipped" % (ln, len(idx)))
                    continue
                for k in range(1, len(idx) - 1):
                    cur.extend((idx[0], idx[k], idx[k + 1]))
            elif (key == "o" and use_o) or (key == "g" and not use_o):
                cur = array("q")
                objs.append((line[1:].strip() or "__unnamed__", cur))
    V = np.frombuffer(verts, dtype=np.float64).reshape(-1, 3).copy() if len(verts) else np.zeros((0, 3))
    out = []
    for name, faces in objs:
        F = (np.frombuffer(faces, dtype=np.int64).reshape(-1, 3).copy() if len(faces)
             else np.zeros((0, 3), dtype=np.int64))
        if len(F) and (F.min() < 0 or F.max() >= len(V)):
            raise ValueError("%s: object %r references a vertex index out of range" % (path, name))
        out.append((name, F))
    return V, out, warns


def write_obj(path, components, header=None):
    """components: iterable of (name, V (n,3), F (m,3) 0-based). Names must not contain whitespace."""
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        if header:
            for h in str(header).splitlines():
                fh.write("# %s\n" % h)
        off = 0
        for name, V, F in components:
            if any(c.isspace() for c in name):
                raise ValueError("OBJ object name %r contains whitespace" % name)
            V = np.asarray(V, dtype=np.float64).reshape(-1, 3)
            F = np.asarray(F, dtype=np.int64).reshape(-1, 3)
            fh.write("o %s\n" % name)
            fh.write("".join("v %.6f %.6f %.6f\n" % tuple(p) for p in V))
            fh.write("".join("f %d %d %d\n" % tuple(t) for t in (F + off + 1)))
            off += len(V)
