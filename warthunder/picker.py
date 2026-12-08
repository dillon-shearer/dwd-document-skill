import argparse
import base64
import io
import json
import re
from pathlib import Path

import numpy as np
from PIL import Image

import fit
import livery

HERE = Path(__file__).resolve().parent
ART = HERE / "liveries" / "dragon-crew"

PLANES = [
    {"id": "mig-21_bison", "name": "MiG-21 Bison", "intake": [6.0, 0.05], "stores": [{"model": "su_490l_drop_tank", "under": "mig_21_bison_pylon"}]},
    {"id": "f-5e_fcu_thailand", "name": "F-5E FCU", "intake": [2.3, 0.1]},
    {"id": "su_30mkk", "name": "Su-30MKK", "intake": [4.6, -0.75]},
    {"id": "saab_jas39c_south_africa", "name": "Gripen C", "intake": [3.3, 0.0]},
]

PREVIEW = {
    "saab_jas39c_south_africa": {
        "model": "saab_jas39c",
        "prefix": "saab_jas39c",
        "fin_badge": {"center": [-3.95, 1.75], "height": 0.5, "max_offset": 0.2},
        "lettering": {"text": "0OPS", "slashed_zero": True, "center": None, "height": 0.14, "max_offset": 0.7},
        "kill_marks": {"count": 5, "start": None, "height": 0.09, "gap": 0.03, "max_offset": 0.7},
        "accents": [
            {"what": "nose cone", "min": [7.6, -0.6, -0.6], "max": [9.0, 0.6, 0.6]},
            {"what": "pitot boom", "min": [9.0, -0.1, -0.2], "max": [9.3, 0.1, 0.2]},
        ],
        "keep": [],
    }
}

DROP = ("interior", "seat", "_inside", "gunfire", "jet_flame", "propmask", "headlight", "mesh1", "f_16c_block_50")
STORE = ("pod", "tank", "container", "gpu_")


def gltf_prims(gltf):
    g = json.loads(gltf.read_text(encoding="utf-8"))
    buf = (gltf.parent / g["buffers"][0]["uri"]).read_bytes()

    def acc(i):
        a = g["accessors"][i]
        bv = g["bufferViews"][a["bufferView"]]
        n = livery.NC[a["type"]]
        dt = np.dtype(livery.CT[a["componentType"]])
        off = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
        stride = bv.get("byteStride", 0)
        if stride and stride != n * dt.itemsize:
            raw = np.frombuffer(buf, np.uint8, count=stride * a["count"], offset=off).reshape(-1, stride)
            return raw[:, :n * dt.itemsize].copy().view(dt).reshape(a["count"], n)
        return np.frombuffer(buf, dt, count=a["count"] * n, offset=off).reshape(a["count"], n)

    for pr in g["meshes"][0]["primitives"]:
        mat = g["materials"][pr["material"]] if "material" in pr else {}
        t = mat.get("pbrMetallicRoughness", {}).get("baseColorTexture")
        tex = Path(g["images"][g["textures"][t["index"]]["source"]]["uri"]).stem.lower() if t else ""
        p = acc(pr["attributes"]["POSITION"]).astype(np.float64)
        n = acc(pr["attributes"]["NORMAL"]).astype(np.float64)
        uv = acc(pr["attributes"]["TEXCOORD_0"]).astype(np.float64) if "TEXCOORD_0" in pr["attributes"] else np.zeros((len(p), 2))
        p = np.stack([p[:, 0], -p[:, 2], p[:, 1]], 1)
        n = np.stack([n[:, 0], -n[:, 2], n[:, 1]], 1)
        yield tex, mat.get("name", ""), p, n, uv, acc(pr["indices"]).ravel().astype(np.int64)


def in_box(pts, box):
    return bool(np.all(pts.min(0) >= box["min"]) and np.all(pts.max(0) <= box["max"]))


def simplify(p, n, uv, idx, target):
    import pyfqmr
    from scipy.spatial import cKDTree
    t = idx.reshape(-1, 3)
    if len(t) <= target:
        return p, n, uv, t
    _, first, weld = np.unique(np.rint(p * 1e4).astype(np.int64), axis=0, return_index=True, return_inverse=True)
    s = pyfqmr.Simplify()
    s.setMesh(p[first], weld.ravel()[t].astype(np.int32))
    s.simplify_mesh(target_count=int(target), aggressiveness=7, preserve_border=False, verbose=False)
    q, f, _ = s.getMesh()
    f = f.astype(np.int64)
    fn = np.cross(q[f[:, 1]] - q[f[:, 0]], q[f[:, 2]] - q[f[:, 0]])
    vn = np.zeros_like(q)
    for k in range(3):
        np.add.at(vn, f[:, k], fn)
    vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-12)
    _, near = cKDTree(np.concatenate([p, n * 0.05], 1)).query(np.concatenate([q, vn * 0.05], 1))
    return q, n[near], uv[near], f


def plane_mesh(cfg, extra_stores):
    model = cfg["model"]
    prefix = cfg["prefix"].lower()
    gltf = HERE / "models" / model / f"{model}.gltf"
    parts, canopy = [], []
    for tex, mname, p, n, uv, idx in gltf_prims(gltf):
        if tex.startswith(DROP) or any(d in tex for d in DROP):
            continue
        if not tex:
            if "glass" not in mname:
                continue
            kind = 1
            q = p[idx]
            if len(idx) >= 300 and q[:, 0].mean() > 0 and q[:, 2].max() > 0.2 and np.ptp(q[:, 1]) < 1.2:
                canopy.append(q)
        elif tex == f"{prefix}_c":
            kind = 0
            if any(in_box(p[idx], b) for b in cfg.get("keep", [])):
                kind = 3
            for b in cfg.get("accents", []):
                if b.get("whole") and in_box(p[idx], b):
                    kind = 5 if b.get("color") else 4
        else:
            kind = 2 if any(s in tex for s in STORE) else 5
        parts.append([kind, tex, p, n, uv, idx])
    for st in extra_stores:
        under = [q for q in parts if q[1] == st["under"] + "_c"]
        if not under:
            continue
        host = min(under, key=lambda q: abs(q[2][q[5]][:, 1].mean()))
        hp = host[2][host[5]]
        for tex, mname, p, n, uv, idx in gltf_prims(HERE / "models" / st["model"] / f"{st['model']}.gltf"):
            if not tex:
                continue
            sp = p[idx]
            off = np.array([(hp[:, 0].min() + hp[:, 0].max()) / 2 - (sp[:, 0].min() + sp[:, 0].max()) / 2, hp[:, 1].mean() - (sp[:, 1].min() + sp[:, 1].max()) / 2, hp[:, 2].min() - sp[:, 2].max()])
            parts.append([2, tex, p + off, n, uv, idx])
    allp = np.concatenate([q[2] for q in parts if q[0] == 0])
    scale = float(allp[:, 0].max() - allp[:, 0].min()) / 15.0
    groups = {}
    for kind, tex, p, n, uv, idx in parts:
        if kind == 2:
            q = p[idx]
            x0, x1 = q[:, 0].min(), q[:, 0].max()
            uv = np.stack([(p[:, 0] - x0) / max(x1 - x0, 1e-6), np.zeros(len(p))], 1)
        elif kind not in (0, 4):
            uv = np.zeros((len(p), 2))
        g = groups.setdefault(kind, [[], [], [], [], 0])
        g[0].append(p)
        g[1].append(n)
        g[2].append(uv)
        g[3].append(idx + g[4])
        g[4] += len(p)
    P, Nn, UV, K, T = [], [], [], [], []
    base = 0
    for kind in sorted(groups):
        p, n, uv, idx = (np.concatenate(a) for a in groups[kind][:4])
        tris = len(idx) // 3
        target = {0: 60000 * scale, 1: 1500, 2: 6000, 3: 1500, 4: 3000, 5: 8000 * scale}[kind]
        cp, cn, cu, ct = simplify(p, n, uv, idx, target)
        P.append(cp)
        Nn.append(cn / np.maximum(np.linalg.norm(cn, axis=1, keepdims=True), 1e-9))
        UV.append(cu)
        K.append(np.full(len(cp), kind, np.int16))
        T.append(ct + base)
        base += len(cp)
    P, Nn, UV, K, T = (np.concatenate(a) for a in (P, Nn, UV, K, T))
    lo, hi = P.min(0), P.max(0)
    q = np.rint((P - lo) / (hi - lo) * 65534 - 32767).astype(np.int16)
    pos = np.concatenate([q, K[:, None]], 1).astype(np.int16)
    nrm = np.concatenate([np.rint(Nn * 127), np.zeros((len(Nn), 1))], 1).astype(np.int8)
    uvq = np.rint(np.clip(UV, 0, 1) * 65535).astype(np.uint16)
    top = max((q[:, 2].max() for q in canopy), default=0)
    canopy = [q for q in canopy if q[:, 2].max() > top - 0.25]
    canopy_x = float(np.concatenate(canopy)[:, 0].min()) if canopy else None
    sill = float(np.concatenate(canopy)[:, 2].min()) if canopy else 0.0
    return {
        "lo": lo.round(4).tolist(),
        "hi": hi.round(4).tolist(),
        "count": int(len(T)),
        "pos": b64(pos),
        "nrm": b64(nrm),
        "uv": b64(uvq),
        "idx": b64(T.astype(np.uint32)),
    }, canopy_x, sill


def b64(a):
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


def line_map(cfg, size=1024):
    model_dir = HERE / "models" / cfg["model"]
    stem = (cfg.get("normal") or f"{cfg['prefix']}_n").lower()
    png = model_dir / f"{stem}_normal.png"
    if not png.exists():
        found = sorted(model_dir.glob(f"{cfg['prefix'].lower()}*_n_normal.png"))
        if not found:
            return ""
        png = found[0]
    line = livery.panel_lines(png, (size, size))
    img = Image.fromarray(np.clip(line * 255, 0, 255).astype(np.uint8))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def wing_gaps(cfg, ol):
    w = ol["wing"]
    st = sorted(w["st"])
    ys, te = [r[0] for r in st], [r[2] for r in st]
    root, tip = w["root"], w["tip"]
    ends = []
    for tex, _, p, _, _, idx in gltf_prims(HERE / "models" / cfg["model"] / f"{cfg['model']}.gltf"):
        if tex != f"{cfg['prefix'].lower()}_c" or not len(idx):
            continue
        q = p[idx]
        if q[:, 1].min() * q[:, 1].max() < 0:
            continue
        ay = np.abs(q[:, 1])
        if ay.min() < root - 0.05 or ay.max() > tip + 0.05 or np.ptp(ay) < 0.3 or np.ptp(q[:, 0]) > 1.2:
            continue
        if abs(q[:, 0].min() - float(np.interp((ay.min() + ay.max()) / 2, ys, te))) > 0.25:
            continue
        ends += [round(float(ay.min()), 3), round(float(ay.max()), 3)]
    return sorted(set(ends))


def plane_data(spec):
    jet_file = HERE / "jets" / f"{spec['id']}.json"
    if jet_file.exists():
        cfg = json.loads(jet_file.read_text(encoding="utf-8"))
        source = "jets/" + jet_file.name
    else:
        cfg = PREVIEW[spec["id"]]
        source = "picker.py preview placement"
    mesh, canopy_x, sill = plane_mesh(cfg, spec.get("stores", []))
    P, N, _, _, _ = livery.load_mesh(HERE / "models" / cfg["model"] / f"{cfg['model']}.gltf", f"{cfg['prefix'].lower()}_c")
    fin_y = cfg.get("fin_badge", {}).get("y")
    ol = fit.outline(P, N, fin_y=fin_y, canopy_x=canopy_x)
    lt = cfg.get("lettering")
    if lt and lt.get("center") is None:
        spot = fit.side_spot(P, N, (1.2, 0.6), (canopy_x + 0.9, sill - 0.25))
        lt["center"] = spot
        cfg["kill_marks"]["start"] = [round(spot[0] + 0.3, 3), round(spot[1] + 0.18, 3)]
    em = next(iter(cfg.get("emblems", [])), None)
    if em is None:
        w = ol["wing"]
        length = round(0.645 * (w["tip"]) / 0.94, 3)
        tip_le = w["le_line"][0] * (0.94 * length) + w["le_line"][1]
        cx = round(tip_le - 0.15 - 0.37 * length + 0.5 * length, 3)
        em = {"svg": "dragon", "center": [cx, 0.0], "length": length, "bands": ol["bands"], "min_facing": 0.93}
    meta = {
        "source": source,
        "outline": ol,
        "canopy_x": canopy_x,
        "intake": spec.get("intake"),
        "fin_badge": cfg.get("fin_badge"),
        "lettering": cfg.get("lettering"),
        "kill_marks": cfg.get("kill_marks"),
        "wingtips": cfg.get("wingtips") or auto_tips(ol),
        "accents": [a for a in cfg.get("accents", []) if not a.get("whole")],
        "wing_gaps": wing_gaps(cfg, ol),
        "nozzle": next((k for k in cfg.get("keep", []) if "nozzle" in k.get("what", "")), None),
        "dragon": {"center": em["center"], "length": em["length"], "bands": em.get("bands", ol["bands"])},
    }
    return {"id": spec["id"], "name": spec["name"], "mesh": mesh, "lines": line_map(cfg), "meta": meta}


def auto_tips(ol):
    tips = []
    w = ol["wing"]
    xs = [s[1] for s in w["st"]] + [s[2] for s in w["st"]]
    tips.append({"what": "wingtips", "tip": w["tip"], "width": 0.3, "x": [min(xs) - 0.2, max(xs) + 0.2], "z": [w["tip_z"] - 0.12, w["tip_z"] + 0.12]})
    for key, what in (("rear", "tailplane tips"), ("front", "canard tips")):
        s = ol.get(key)
        if s:
            xs = [q[1] for q in s["st"]] + [q[2] for q in s["st"]]
            tips.append({"what": what, "tip": s["tip"], "width": 0.2, "x": [min(xs) - 0.1, max(xs) + 0.1], "z": [-9, 9]})
    return tips


def art():
    out = {}
    for name in ("dragon", "devil", "insignia", "kill"):
        out[name] = (ART / f"{name}.svg").read_text(encoding="utf-8").replace(' xmlns="http://www.w3.org/2000/svg"', "")
    return out


def main():
    p = argparse.ArgumentParser(prog="picker.py", description="Build the Dragon Crew design picker: picker.html with the four planes' meshes and the model's art inlined into one file.")
    p.add_argument("--out", default=str(HERE / "out" / "picker" / "dragon-crew-picker.html"), help="output HTML file")
    p.add_argument("--planes", nargs="*", help="plane ids to include; default all four")
    a = p.parse_args()
    planes = [s for s in PLANES if not a.planes or s["id"] in a.planes]
    data = []
    for spec in planes:
        print(f"{spec['id']}: packing mesh", flush=True)
        d = plane_data(spec)
        print(f"  {d['mesh']['count']} triangles, outline from {d['meta']['source']}", flush=True)
        data.append(d)
    html = (HERE / "picker.html").read_text(encoding="utf-8")
    blob = "window.PLANES = " + json.dumps(data, separators=(",", ":")) + ";\nwindow.ART = " + json.dumps(art()) + ";"
    html = html.replace("window.PLANES = [];\nwindow.ART = null;", blob, 1)
    if re.search(r"https?://", html):
        raise SystemExit("picker.html must not load anything over http or https")
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="ascii", newline="\n")
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
