import argparse
import base64
import io
import json
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

import livery
import picker

HERE = Path(__file__).resolve().parent
ART = HERE / "liveries" / "dragon-crew"
CHROME = [Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"), Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")]
BLENDER = Path(r"C:\Program Files\Blender Foundation\Blender 5.0\blender.exe")
LAYERS = ("top", "bottom", "left", "right")

EXPORT_JS = """
<script>
window.exportDecals = function (design, res) {
  if (!ARTP.shield) loadArt();
  Object.assign(S, PRESETS.devil);
  Object.keys(design.selections || {}).forEach(k => { if (KEYS.indexOf(k) >= 0) S[k] = design.selections[k]; });
  const pl = PLANES[0];
  const src = buildDecals.toString();
  if ((src.match(/2048/g) || []).length !== 2) throw new Error("buildDecals no longer sizes its canvases with 2048");
  const build = (0, eval)("(" + src.replace(/2048/g, String(res)) + ")");
  const r = build(pl);
  const spec = sp => ({ hex: sp.hex, rough: sp.rough, metal: sp.metal });
  return JSON.stringify({
    bounds: r.bounds,
    k: r.painters[0].k,
    base: spec(baseSpec()),
    nose: spec(ref(S["tips.nose_color"])),
    pitot: spec(ref(S["tips.pitot_color"])),
    nozzle: spec(ref(S["tips.nozzle_color"])),
    store: spec(ref(S["stores.color"])),
    panel: { hidden: 0, faint: 2, current: 5, strong: 14, inked: -9 }[S["base.panel_lines"]],
    weathering: parseFloat(S["base.weathering"]),
    selections: S,
    layers: r.painters.map(p => ({ name: p.proj.name, w: p.proj.w, h: p.proj.h, c: p.c.toDataURL("image/png"), m: p.m.toDataURL("image/png") }))
  });
};
</script>
</body>"""

UNSUPPORTED = {
    "base.texture": "none",
    "base.fade": "none",
    "tips.wing": "off",
    "tips.tail": "off",
    "tips.nose_pattern": "solid",
    "tips.nose_width": 1,
    "extras.antiglare": "none",
}


def log(msg):
    livery.log(msg)


def find_chrome():
    for c in CHROME:
        if c.exists():
            return c
    raise SystemExit("no Chrome or Edge found for the headless picker export")


def cdp_eval(ws, expr, msg_id):
    ws.send(json.dumps({"id": msg_id, "method": "Runtime.evaluate", "params": {"expression": expr, "returnByValue": True}}))
    while True:
        r = json.loads(ws.recv())
        if r.get("id") == msg_id:
            res = r.get("result", {})
            if "exceptionDetails" in res:
                raise SystemExit("picker export failed: " + json.dumps(res["exceptionDetails"])[:2000])
            return res.get("result", {}).get("value")


def export_layers(jet, design, work, res):
    import websocket
    spec = next((p for p in picker.PLANES if p["id"] == jet), {"id": jet, "name": jet})
    log(f"{jet}: packing the picker plane data")
    data = picker.plane_data(spec)
    html = (HERE / "picker.html").read_text(encoding="utf-8")
    blob = "window.PLANES = " + json.dumps([data], separators=(",", ":")) + ";\nwindow.ART = " + json.dumps(picker.art()) + ";"
    html = html.replace("window.PLANES = [];\nwindow.ART = null;", blob, 1)
    if html.count("</body>") != 1:
        raise SystemExit("picker.html: expected one </body>")
    html = html.replace("</body>", EXPORT_JS.strip(), 1)
    page = work / "export.html"
    page.write_text(html, encoding="ascii", newline="\n")
    profile = Path(tempfile.mkdtemp(prefix="design-chrome-", dir=work))
    proc = subprocess.Popen([str(find_chrome()), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                             "--disable-extensions", "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        port_file = profile / "DevToolsActivePort"
        t0 = time.time()
        while not port_file.exists() or not port_file.read_text().strip():
            if time.time() - t0 > 60:
                raise SystemExit("headless Chrome did not start")
            time.sleep(0.2)
        port = port_file.read_text().split()[0]
        pages = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list").read())
        ws_url = next(p["webSocketDebuggerUrl"] for p in pages if p.get("type") == "page")
        ws = websocket.create_connection(ws_url, max_size=None, timeout=600)
        ws.send(json.dumps({"id": 1, "method": "Page.navigate", "params": {"url": page.resolve().as_uri()}}))
        t0 = time.time()
        n = 10
        while True:
            n += 1
            try:
                ok = cdp_eval(ws, "typeof window.exportDecals === 'function' && document.readyState === 'complete' && !!window.picker", n)
            except (SystemExit, websocket.WebSocketException):
                ok = False
            if ok:
                break
            if time.time() - t0 > 120:
                raise SystemExit("the picker page did not load in headless Chrome")
            time.sleep(0.3)
        log(f"{jet}: picker loaded in headless Chrome, drawing the design at {res} px")
        out = cdp_eval(ws, f"window.exportDecals({json.dumps(design)}, {res})", n + 1)
        msg = cdp_eval(ws, "document.getElementById('msg').textContent", n + 2)
        ws.close()
    finally:
        proc.terminate()
        try:
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)
    if msg and msg.startswith("Error"):
        log(f"{jet}: picker page message: {msg}")
    ex = json.loads(out)
    layers = []
    for L in ex.pop("layers"):
        imgs = {}
        for key in ("c", "m"):
            raw = base64.b64decode(L[key].split(",", 1)[1])
            (work / f"{L['name']}_{key}.png").write_bytes(raw)
            imgs[key] = np.asarray(Image.open(io.BytesIO(raw)).convert("RGBA"))
        layers.append({"name": L["name"], "c": imgs["c"], "m": imgs["m"]})
    (work / "export.json").write_text(json.dumps(ex, indent=1, sort_keys=True), encoding="ascii", newline="\n")
    return ex, layers


def project(pos, k, b, kk):
    lo, hi = b["lo"], b["hi"]
    x, y, z = pos[:, 0], pos[:, 1], pos[:, 2]
    if k == 0:
        return (hi[1] - y) * kk, (hi[0] - x) * kk, hi[2] - z
    if k == 1:
        return (y - lo[1]) * kk, (hi[0] - x) * kk, z - lo[2]
    if k == 2:
        return (x - lo[0]) * kk, (hi[2] - z) * kk, y - lo[1]
    return (hi[0] - x) * kk, (hi[2] - z) * kk, hi[1] - y


def face_normals(P, N):
    fn = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    fn *= np.where((fn * N.sum(1)).sum(1) < 0, -1.0, 1.0)[:, None]
    return fn.astype(np.float32)


def depth_maps(P, ex, layers):
    b, kk = ex["bounds"], ex["k"]
    flat = P.reshape(-1, 3)
    out = []
    for k, L in enumerate(layers):
        h, w = L["m"].shape[:2]
        zw, zh = max(1, w // 2), max(1, h // 2)
        u, v, d = project(flat, k, b, kk)
        U = np.stack([u / w, v / h], 1).reshape(-1, 3, 2)
        tri, pix, bary = livery.rasterize(U, zw, zh)
        dd = np.einsum("fk,fk->f", bary, d.reshape(-1, 3)[tri])
        zb = np.full(zw * zh, np.inf, np.float32)
        np.minimum.at(zb, pix, dd.astype(np.float32))
        out.append((zb.reshape(zh, zw), zw / w, zh / h))
    return out


def sample(img, u, v):
    coords = [v - 0.5, u - 0.5]
    return np.stack([ndimage.map_coordinates(img[..., c], coords, order=1, mode="constant", cval=0, output=np.float32) for c in range(4)], 1) / 255.0


def apply_layers(pos, ng, ex, layers, depths, col, rough, metal, cover, painted, chunk=2_000_000):
    b, kk = ex["bounds"], ex["k"]
    for k, L in enumerate(layers):
        h, w = L["m"].shape[:2]
        zb, sx, sy = depths[k]
        fac = (ng[:, 2], -ng[:, 2], -ng[:, 1], ng[:, 1])[k]
        hit = 0
        for i in range(0, len(pos), chunk):
            sl = slice(i, i + chunk)
            u, v, d = project(pos[sl], k, b, kk)
            inside = np.nonzero((u >= 0) & (v >= 0) & (u <= w) & (v <= h))[0]
            if not len(inside):
                continue
            u, v, d = u[inside], v[inside], d[inside]
            zi = np.clip((v * sy).astype(np.int64), 0, zb.shape[0] - 1)
            zj = np.clip((u * sx).astype(np.int64), 0, zb.shape[1] - 1)
            m = sample(L["m"], u, v)
            ok = (m[:, 3] >= 0.004) & (fac[sl][inside] >= m[:, 2] - 0.01) & (d <= zb[zi, zj] + 0.03)
            sel = inside[ok]
            if not len(sel):
                continue
            m = m[ok]
            c = sample(L["c"], u[ok], v[ok])
            g = sel + i
            col[g] += (c[:, :3] * 255.0 - col[g]) * c[:, 3:4]
            rough[g] += (m[:, 0] - rough[g]) * m[:, 3]
            metal[g] += (m[:, 1] - metal[g]) * m[:, 3]
            cover[g] = np.maximum(cover[g], c[:, 3])
            painted[k][g] = np.maximum(painted[k][g], np.maximum(c[:, 3], m[:, 3]))
            hit += int((c[:, 3] > 0.5).sum())
        log(f"  {L['name']} layer: {hit} fragments painted")


def splat(pix, n_px, H, W, *chans):
    cnt = np.bincount(pix, minlength=n_px).astype(np.float32)
    covered = cnt > 0
    out = []
    for ch in chans:
        a = np.bincount(pix, weights=ch, minlength=n_px).astype(np.float32)
        a[covered] /= cnt[covered]
        out.append(a)
    _, (iy, ix) = ndimage.distance_transform_edt(~covered.reshape(H, W), return_indices=True)
    return [a.reshape(H, W)[iy, ix] for a in out], covered


def game_channels(model_dir, normal_png, size):
    n = Image.open(model_dir / normal_png).convert("RGB")
    mr_path = model_dir / normal_png.replace("_normal.png", "_metal_rough.png")
    mr = Image.open(mr_path).convert("RGB") if mr_path.exists() else None
    n = np.asarray(n.resize(size, Image.BILINEAR))
    if mr is not None:
        mr = np.asarray(mr.resize(size, Image.BILINEAR))
        smooth, metal = 255 - mr[..., 1], mr[..., 2]
    else:
        smooth = metal = np.zeros(n.shape[:2], np.uint8)
    return n, smooth, metal


def write_normal(model_dir, normal_png, size, rough, metal, keep_mask, path, mode="RGBA"):
    n, g_smooth, g_metal = game_channels(model_dir, normal_png, size)
    R = np.clip(np.rint((1.0 - rough) * 255), 0, 255).astype(np.uint8)
    B = np.clip(np.rint(metal * 255), 0, 255).astype(np.uint8)
    if keep_mask is not None and keep_mask.any():
        R[keep_mask] = g_smooth[keep_mask]
        B[keep_mask] = g_metal[keep_mask]
    out = np.stack([R, (255 - n[..., 1]).astype(np.uint8), B, n[..., 0]], -1)
    livery.save_like(out, mode, path)


def weathering(img, size):
    rgb = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    lum = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    n = rgb.shape[0]
    hp = lum - ndimage.gaussian_filter(lum, n / 340.0)
    mx, mn = rgb.max(-1), rgb.min(-1)
    marks = (np.abs(hp) > 0.04) | ((mx - mn) / np.maximum(mx, 1e-3) > 0.18) | (lum > 0.8)
    marks = ndimage.binary_dilation(marks, iterations=max(3, n // 400))
    hp = np.clip(hp, -0.04, 0.04)
    hp[marks] = 0
    return np.asarray(Image.fromarray(hp).resize(size, Image.BILINEAR), dtype=np.float32)


def check_design(sel):
    bad = [f"{k} {sel.get(k)!r}" for k, v in UNSUPPORTED.items() if str(sel.get(k)) != str(v)]
    if sel.get("stores.style") not in ("plain", "noses"):
        bad.append(f"stores.style {sel.get('stores.style')!r}")
    if bad:
        raise SystemExit("design.py does not build these picker selections yet: " + ", ".join(bad))


def bake_main(cfg, ex, layers, tmpl, game_c, model_dir, gltf, prefix):
    P, N, U, prim, normal_png = livery.load_mesh(gltf, f"{prefix}_c")
    H, W = tmpl.shape[:2]
    tri, pix, bary = livery.rasterize(U, W, H)
    log(f"{prefix}: {len(P)} triangles, {len(pix)} fragments on {len(np.unique(pix))} texels")
    pos = np.einsum("fk,fkc->fc", bary, P[tri].astype(np.float32))
    ng = face_normals(P, N)[tri]
    del bary
    n = len(pix)
    base = livery.hex_rgb(ex["base"]["hex"])
    col = np.repeat(base[None, :], n, 0)
    rough = np.full(n, ex["base"]["rough"], np.float32)
    metal = np.full(n, ex["base"]["metal"], np.float32)
    cover = np.zeros(n, np.float32)
    painted = [np.zeros(n, np.float32) for _ in layers]
    depths = depth_maps(P, ex, layers)
    apply_layers(pos, ng, ex, layers, depths, col, rough, metal, cover, painted)
    del ng

    acc = cfg.get("accents", [])
    nb = next((a for a in acc if "nose" in a.get("what", "")), None)
    pb = next((a for a in acc if "pitot" in a.get("what", "")), None)
    sel = ex["selections"]
    for box, on, sp, what in ((nb, sel["tips.nose"] == "on", ex["nose"], "nose cone"), (pb, sel["tips.pitot"] == "on", ex["pitot"], "pitot")):
        if box is None or not on:
            continue
        lo_b, hi_b = np.array(box["min"], np.float32), np.array(box["max"], np.float32)
        if box.get("whole"):
            ids = [p_id for p_id in np.unique(prim) if picker.in_box(P[prim == p_id].reshape(-1, 3), box)]
            a = np.isin(prim[tri], ids)
        else:
            a = np.all((pos >= lo_b) & (pos <= hi_b), 1)
        if what == "nose cone" and not box.get("whole"):
            xs = min(box["max"][0], pb["min"][0]) if pb else box["max"][0]
            a &= pos[:, 0] >= xs + 0.01 - (xs - box["min"][0]) * float(sel["tips.nose_width"])
        col[a] = livery.hex_rgb(sp["hex"])
        rough[a] = sp["rough"]
        metal[a] = sp["metal"]
        cover[a] = 1.0
        log(f"{prefix}: {what}, {int(a.sum())} fragments")

    keep = np.zeros(n, bool)
    if cfg.get("keep"):
        kept = []
        for p_id in np.unique(prim):
            pts = P[prim == p_id].reshape(-1, 3)
            if any(np.all(pts.min(0) >= bx["min"]) and np.all(pts.max(0) <= bx["max"]) for bx in cfg["keep"]):
                kept.append(p_id)
        keep = np.isin(prim[tri], kept)
        col[keep] = tmpl[pix[keep] // W, pix[keep] % W, :3]
        cover[keep] = 1.0
        log(f"{prefix}: {len(kept)} parts left as the game has them")
        nz = next((bx for bx in cfg["keep"] if "nozzle" in bx.get("what", "")), None)
        if nz is not None and sel.get("tips.nozzle") == "on":
            lo_b, hi_b = np.array(nz["min"], np.float32), np.array(nz["max"], np.float32)
            a = keep & np.all((pos >= lo_b) & (pos <= hi_b), 1)
            col[a] = livery.hex_rgb(ex["nozzle"]["hex"])
            rough[a] = ex["nozzle"]["rough"]
            metal[a] = ex["nozzle"]["metal"]
            keep &= ~a
            log(f"{prefix}: exhaust nozzle painted, {int(a.sum())} fragments")

    side = (painted[2] > 0.01) & ~keep, (painted[3] > 0.01) & ~keep
    shared = np.intersect1d(pix[side[0]], pix[side[1]])
    if len(shared):
        drop = np.isin(pix, shared) & (side[0] | side[1])
        at = pos[drop]
        where = f"X {at[:, 0].min():.2f} to {at[:, 0].max():.2f}, Z {at[:, 2].min():.2f} to {at[:, 2].max():.2f}"
        total = len(np.union1d(pix[side[0]], pix[side[1]]))
        if len(shared) > 0.02 * total:
            raise SystemExit(f"{prefix}: {len(shared)} of {total} side-marking texels are shared by both sides (mirrored UVs) at {where}; move the marking")
        col[drop] = base
        rough[drop] = ex["base"]["rough"]
        metal[drop] = ex["base"]["metal"]
        cover[drop] = 0.0
        log(f"{prefix}: {len(shared)} of {total} side-marking texels are shared by both sides (mirrored UVs) at {where}; left plain base there")
    tb = np.intersect1d(pix[(painted[0] > 0.01) & ~keep], pix[(painted[1] > 0.01) & ~keep])
    log(f"{prefix}: {len(tb)} texels take both top and bottom paint (shared UVs)")

    n_px = W * H
    (r_, g_, b_, ro, me, cv, kp), covered = splat(pix, n_px, H, W, col[:, 0], col[:, 1], col[:, 2], rough, metal, cover, keep.astype(np.float32))
    del pos, col, rough, metal, cover, tri
    lines = livery.panel_lines(model_dir / normal_png, (W, H)) if normal_png else np.zeros((H, W), np.float32)
    weather = weathering(Image.open(game_c), (W, H))
    detail = (lines * float(ex["panel"]) + weather * 255.0 * float(ex["weathering"])) * (1.0 - cv)
    rgb = np.stack([r_, g_, b_], -1) + detail[..., None]
    out = tmpl.copy()
    out[..., :3] = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
    return out, ro, me, kp > 0.5, normal_png


def model_xrange(model):
    xs = [p[idx][:, 0] for _, _, p, _, _, idx in picker.gltf_prims(HERE / "models" / model / f"{model}.gltf") if len(idx)]
    xs = np.concatenate(xs)
    return float(xs.min()), float(xs.max())


def bake_part(part, cfg, ex, dest):
    stem = part["name"].lower()
    models = part["model"] if isinstance(part["model"], list) else [part["model"]]
    tex = part.get("tex", f"{stem}_c").lower()
    is_store = part.get("store", models[0] != cfg["model"]) and ex["selections"]["stores.style"] == "noses"
    meshes, normal_png = [], None
    for m in models:
        g = HERE / "models" / m / f"{m}.gltf"
        if not g.exists():
            raise SystemExit(f"part {stem}: missing mesh {g}; extract it first (see README)")
        P, N, U, prim, nrm = livery.load_mesh(g, tex)
        normal_png = normal_png or nrm
        if is_store:
            x0, x1 = model_xrange(m) if m != cfg["model"] else (float(P[..., 0].min()), float(P[..., 0].max()))
            s = (P[..., 0] - x0) / max(x1 - x0, 1e-6)
        else:
            s = np.zeros(P.shape[:2])
        meshes.append((P, U, s))
    model_dir = HERE / "models" / models[0]
    src = model_dir / f"{tex}.png"
    if not src.exists():
        raise SystemExit(f"part {stem}: missing {src}")
    img = Image.open(src)
    img.load()
    W, H = img.size
    U = np.concatenate([m[1] for m in meshes])
    S = np.concatenate([m[2] for m in meshes]).astype(np.float32)
    tri, pix, bary = livery.rasterize(U, W, H)
    s = np.einsum("fk,fk->f", bary, S[tri])
    n = len(pix)
    base, st = ex["base"], ex["store"]
    a = np.clip((s - 0.86) / 0.005, 0, 1) if is_store else np.zeros(n, np.float32)
    a = (a * a * (3 - 2 * a)).astype(np.float32)
    bc, sc = livery.hex_rgb(base["hex"]), livery.hex_rgb(st["hex"])
    col = bc[None, :] + (sc - bc)[None, :] * a[:, None]
    rough = base["rough"] + (st["rough"] - base["rough"]) * a
    metal = base["metal"] + (st["metal"] - base["metal"]) * a
    (r_, g_, b_, ro, me, cv), _ = splat(pix, W * H, H, W, col[:, 0], col[:, 1], col[:, 2], rough, metal, a)
    lines = livery.panel_lines(model_dir / normal_png, (W, H)) if normal_png and (model_dir / normal_png).exists() else np.zeros((H, W), np.float32)
    weather = weathering(img, (W, H))
    detail = (lines * float(ex["panel"]) + weather * 255.0 * float(ex["weathering"])) * (1.0 - cv)
    out = np.asarray(img.convert("RGBA")).copy()
    out[..., :3] = np.clip(np.rint(np.stack([r_, g_, b_], -1) + detail[..., None]), 0, 255).astype(np.uint8)
    livery.save_like(out, "RGBA", dest / f"{stem}.tga")
    entries = [f'replace_tex{{\n  from:t="{tex}*"\n  to:t="{stem}.tga"\n}}\n']
    what = f"store, red nose on {int((a > 0.5).sum())} fragments" if is_store else "plain base"
    if normal_png and (model_dir / normal_png).exists():
        ntex = normal_png[:-len("_normal.png")]
        write_normal(model_dir, normal_png, (W, H), ro, me, None, dest / f"{ntex}.tga")
        entries.append(f'replace_tex{{\n  from:t="{ntex}*"\n  to:t="{ntex}.tga"\n}}\n')
    log(f"part {stem} ({', '.join(models)}): {what}, no tip or fin box")
    return entries


def build(jet, design_path, out_root, work_root):
    cfg = json.loads((HERE / "jets" / f"{jet}.json").read_text(encoding="utf-8"))
    design = json.loads(design_path.read_text(encoding="utf-8"))
    check_design(design["selections"])
    name = design["selections"]["scope.name"].replace("[plane_name]", jet).replace("{jet}", jet)
    if name.lower().startswith("template_"):
        raise SystemExit("the skin name must not start with template_")
    prefix = cfg["prefix"].lower()
    model_dir = HERE / "models" / cfg["model"]
    gltf = model_dir / f"{cfg['model']}.gltf"
    tdir = HERE / "templates" / jet
    if not gltf.exists():
        raise SystemExit(f"missing mesh {gltf}; extract it first (see README)")
    if not tdir.exists():
        raise SystemExit(f"missing template folder {tdir}; copy it from UserSkins/template_{jet}")
    blk, color_path, normal_path = livery.template_files(tdir, prefix, cfg.get("normal"))
    work = work_root / jet
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    dest = out_root / name
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    tmpl_img = Image.open(color_path)
    tmpl_img.load()
    game_c = model_dir / f"{prefix}_c.png"
    game_img = Image.open(game_c)
    size = tuple(int(v) for v in cfg.get("size", tmpl_img.size))
    size = (max(size[0], game_img.size[0], tmpl_img.size[0]), max(size[1], game_img.size[1], tmpl_img.size[1]))
    tmpl = np.asarray(game_img.convert("RGBA").resize(size, Image.BILINEAR)).copy()
    tmpl[..., 3] = np.asarray(tmpl_img.convert("RGBA").resize(size, Image.NEAREST))[..., 3]
    log(f"template {color_path.name} {tmpl_img.size[0]}x{tmpl_img.size[1]}: building at {size[0]}x{size[1]} on {game_c.name}")

    P, N, U, _, _ = livery.load_mesh(gltf, f"{prefix}_c")
    tsz = float(np.median(livery.texel_size(P, U, size[0], size[1])))
    lo, hi = P.reshape(-1, 3).min(0), P.reshape(-1, 3).max(0)
    res = int(np.ceil((max(hi[0] - lo[0], hi[1] - lo[1]) + 0.6) / tsz))
    del P, N, U
    ex, layers = export_layers(jet, design, work, res)
    log(f"{jet}: decal layers at {ex['k']:.1f} px/m (texel {tsz * 1000:.1f} mm)")

    out, rough, metal, keep, normal_png = bake_main(cfg, ex, layers, tmpl, game_c, model_dir, gltf, prefix)
    livery.save_like(out, tmpl_img.mode, dest / color_path.name)
    del out
    nimg = Image.open(normal_path)
    write_normal(model_dir, normal_png, size, rough, metal, keep, dest / normal_path.name, nimg.mode)
    log(f"{normal_path.name}: game normal map with the design's smoothness and metalness at {size[0]}x{size[1]}")
    del rough, metal, keep, layers

    extra = []
    for part in cfg.get("parts", []):
        if isinstance(part, str):
            part = {"name": part, "model": cfg["model"]}
        extra += bake_part(part, cfg, ex, dest)
    text = blk.read_text(encoding="utf-8", errors="replace")
    if extra:
        text = text.rstrip("\n") + "\n\n" + "\n".join(extra)
    (dest / blk.name).write_text(text, encoding="utf-8", newline="\n")
    log(f"wrote {dest}")
    return dest, name, cfg


def render(cfg, skin, out):
    if not BLENDER.exists():
        raise SystemExit(f"no Blender at {BLENDER}")
    gltf = HERE / "models" / cfg["model"] / f"{cfg['model']}.gltf"
    cmd = [str(BLENDER), "-b", "-t", "4", "--python-exit-code", "1", "--python", str(HERE / "render.py"), "--",
           "--mesh", str(gltf), "--skin", str(skin), "--out", str(out), "--sheet"]
    log("rendering: " + " ".join(cmd))
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    if r.returncode != 0:
        print(r.stdout[-4000:])
        raise SystemExit(f"render failed with exit code {r.returncode}")
    log(f"wrote {out / 'contact_sheet.png'}")


def main():
    p = argparse.ArgumentParser(prog="design.py", description="Build a picker design (default: the jet file's design, e.g. the locked Devil Company JSON) for one jet, render it and write the contact sheet.")
    p.add_argument("jet", help="jet name: warthunder/jets/<jet>.json and warthunder/templates/<jet>/")
    p.add_argument("--design", help="picker JSON: a name in warthunder/liveries/dragon-crew/ or a path; default the jet file's design")
    p.add_argument("--out", default=str(HERE / "out" / "skins"), help="parent folder for the skin")
    p.add_argument("--renders", default=str(HERE / "out" / "renders"), help="parent folder for the renders and contact sheet")
    p.add_argument("--no-render", action="store_true", help="build the skin only")
    p.add_argument("--install", action="store_true", help="also copy the skin to War Thunder's UserSkins")
    a = p.parse_args()
    cfg = json.loads((HERE / "jets" / f"{a.jet}.json").read_text(encoding="utf-8"))
    d = a.design or cfg.get("design")
    if not d:
        raise SystemExit(f"jets/{a.jet}.json names no design; pass --design")
    design_path = Path(d) if Path(d).suffix == ".json" else ART / f"{d}.json"
    dest, name, cfg = build(a.jet, design_path, Path(a.out).resolve(), HERE / "out" / "design")
    if not a.no_render:
        render(cfg, dest, Path(a.renders).resolve() / a.jet)
    if a.install:
        livery.install(dest, name)


if __name__ == "__main__":
    main()
