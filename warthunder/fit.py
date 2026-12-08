import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

import livery

HERE = Path(__file__).resolve().parent


def top_map(P, N, cell, samples=40):
    fn = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    fn *= np.where((fn * N.sum(1)).sum(1) < 0, -1.0, 1.0)[:, None]
    rng = np.random.default_rng(0)
    pts = np.concatenate([np.einsum("fk,fkc->fc", rng.dirichlet([1, 1, 1], len(P)), P) for _ in range(samples)])
    fz = np.tile(fn[:, 2], samples)
    key = np.floor(pts[:, :2] / cell).astype(np.int64)
    order = np.lexsort((pts[:, 2], key[:, 1], key[:, 0]))
    key, z, fz = key[order], pts[order, 2], fz[order]
    last = np.ones(len(key), bool)
    last[:-1] = np.any(key[1:] != key[:-1], axis=1)
    return key[last], z[last], fz[last]


def top_raster(P, N, cell=0.02, sign=1.0):
    pts = P.reshape(-1, 3)
    lo, hi = pts.min(0) - cell, pts.max(0) + cell
    W, H = int(np.ceil((hi[0] - lo[0]) / cell)), int(np.ceil((hi[1] - lo[1]) / cell))
    U = np.stack([(P[..., 0] - lo[0]) / (W * cell), (P[..., 1] - lo[1]) / (H * cell)], -1)
    tri, pix, bary = livery.rasterize(U, W, H)
    z = np.einsum("fk,fk->f", bary, P[tri, :, 2]) * sign
    fn = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    fn *= np.where((fn * N.sum(1)).sum(1) < 0, -1.0, 1.0)[:, None]
    order = np.lexsort((z, pix))
    pix, z, tri = pix[order], z[order], tri[order]
    last = np.ones(len(pix), bool)
    last[:-1] = pix[1:] != pix[:-1]
    hz = np.full(W * H, np.nan)
    fz = np.zeros(W * H)
    hz[pix[last]] = z[last] * sign
    fz[pix[last]] = fn[tri[last], 2] * sign
    return lo[:2], cell, hz.reshape(H, W), fz.reshape(H, W)



def spine_strip(P, N, cell=0.04, facing=0.5, cap=0.6, bridge=1.2):
    from scipy.ndimage import median_filter
    lo, cell, hz, fz = top_raster(P, N, cell)
    H, W = hz.shape
    j0 = int(round(-lo[1] / cell))
    half = np.zeros(W)
    for i in range(W):
        js = [j for j in range(j0 - 3, j0 + 4) if 0 <= j < H and fz[j, i] > facing]
        if not js:
            continue
        side = []
        for sg in (1, -1):
            j = max(js) if sg > 0 else min(js)
            zl = hz[j, i]
            while 0 <= j + sg < H and fz[j + sg, i] > facing and abs(hz[j + sg, i] - zl) < 2.0 * cell and abs(j + sg - j0) * cell < cap:
                j += sg
                zl = hz[j, i]
            side.append(abs(j - j0) * cell)
        half[i] = min(side)
    half = median_filter(half, size=7)
    on = np.nonzero(half >= 2 * cell)[0]
    for a, b in zip(on[:-1], on[1:]):
        if 1 < b - a <= bridge / cell:
            half[a + 1:b] = np.minimum(half[a], half[b])
    xs = lo[0] + (np.arange(W) + 0.5) * cell
    return [[round(float(x), 3), round(float(h), 3)] for x, h in zip(xs, half) if h >= 2 * cell]


def runs_of(row, gap=2, min_len=5):
    xs = np.nonzero(row)[0]
    out = []
    for x in xs:
        if out and x - out[-1][1] <= gap:
            out[-1][1] = x
        else:
            out.append([x, x])
    return [r for r in out if r[1] - r[0] >= min_len]


def surface_stations(fz, lo, cell, pick, y_min, facing=0.5):
    H, W = fz.shape
    st, prev = [], None
    for j in range(H - 1, -1, -1):
        y = lo[1] + (j + 0.5) * cell
        if y < y_min:
            break
        runs = [(lo[0] + a * cell, lo[0] + (b + 1) * cell) for a, b in runs_of(fz[j] > facing)]
        runs = pick(runs, prev)
        if runs is None:
            if prev is not None and st and y < st[0][0] - 0.3:
                break
            continue
        prev = runs
        st.append([round(y, 3), round(runs[1], 3), round(runs[0], 3)])
    return st


def outline(P, N, cell=0.02, fin_y=None, canopy_x=None):
    lo, cell, hz, fz = top_raster(P, N, cell)
    H, W = fz.shape
    j0 = int(np.floor((0 - lo[1]) / cell))
    xs = lo[0] + (np.arange(W) + 0.5) * cell
    if canopy_x is not None:
        i = int(np.floor((canopy_x - 0.05 - lo[0]) / cell))
        first, last, zl, miss = None, None, None, 0
        while i >= 0 and miss <= 30:
            z = hz[j0, i]
            wide = abs(hz[j0 - 3, i] - z) < 0.08 and abs(hz[j0 + 3, i] - z) < 0.08
            if fz[j0, i] > 0.5 and wide and (zl is None or abs(z - zl) < 0.012 * (miss + 1) + 0.008):
                first = i if first is None else first
                last, zl, miss = i, z, 0
            elif first is not None:
                miss += 1
            i -= 1
        spine = [last, first]
    else:
        runs = runs_of(fz[j0] > 0.8, gap=3, min_len=10)
        spine = max(runs, key=lambda r: r[1] - r[0])
    s_front, s_back = float(xs[spine[1]]), float(xs[spine[0]])
    ztop = float(np.nanmax(hz[j0, spine[0]:spine[1] + 1]))

    def longest(runs, prev):
        if not runs:
            return None
        if prev is None:
            return max(runs, key=lambda r: r[1] - r[0])
        ov = [min(r[1], prev[1]) - max(r[0], prev[0]) for r in runs]
        k = int(np.argmax(ov))
        return runs[k] if ov[k] > 0 else None

    wing = surface_stations(fz, lo, cell, longest, 0.1)
    tip = wing[0][0]
    zmid = []
    for y, le, te in wing:
        j = int(np.floor((y - lo[1]) / cell))
        zmid.append(hz[j, int(np.floor(((le + te) / 2 - lo[0]) / cell))])
    zmid = np.array(zmid)
    ys = np.array([s[0] for s in wing])
    outer = ys > tip * 0.5
    c1, c0 = np.polyfit(ys[outer], zmid[outer], 1)
    dev = np.abs(zmid - (c0 + c1 * ys)) > 0.06
    dev |= np.isnan(zmid)
    k = 0
    while k < len(wing) and not dev[k:k + 8].all():
        k += 1
    root = round(float(ys[k - 1]), 3)
    wing = [s for s in wing if s[0] >= root]
    st = np.array(wing)
    outer = st[:, 0] > tip * 0.45
    a, b = np.polyfit(st[outer, 0], st[outer, 1], 1)
    fitted = [[y, round(min(le, a * y + b), 3), te] for y, le, te in wing]

    half = []
    for x in np.arange(np.ceil(s_back * 10) / 10, s_front, 0.1):
        c = int(np.floor((x - lo[0]) / cell))
        w = 0
        while j0 + w < H and fz[j0 + w, c] > 0.93:
            w += 1
        half.append([round(float(x), 2), round(w * cell, 3)])
    spine_half = round(float(np.median([h for _, h in half])), 3) if half else 0.1

    wmap = {s[0]: s for s in wing}

    def side(front):
        blocks = []
        for j in range(H - 1, j0, -1):
            y = round(lo[1] + (j + 0.5) * cell, 3)
            w = wmap.get(y)
            if w is None or y < spine_half + 0.1:
                continue
            rs = [(lo[0] + p * cell, lo[0] + (q + 1) * cell) for p, q in runs_of(fz[j] > 0.5)]
            rs = [r for r in rs if (r[0] > w[1] + 0.1 if front else r[1] < w[2] - 0.1)]
            if not rs:
                continue
            r = max(rs, key=lambda r: r[1] - r[0])
            if not blocks or blocks[-1][-1][0] - y > 0.1:
                blocks.append([])
            blocks[-1].append([y, round(r[1], 3), round(r[0], 3)])
        st = max(blocks, key=len) if blocks else []
        if len(st) < 10:
            return None
        return {"tip": st[0][0], "root": st[-1][0], "st": st[::2]}

    Q = P[:, :, [0, 2, 1]] * np.array([1.0, 1.0, -1.0])
    M = N[:, :, [0, 2, 1]] * np.array([1.0, 1.0, -1.0])
    slo, _, sy, sf = top_raster(Q, M, cell)
    fy = None if fin_y is None else -abs(float(fin_y))
    if fy is None:
        band = sy[int((ztop + 0.4 - slo[1]) / cell):]
        fy = float(np.nanmedian(np.where(sf[int((ztop + 0.4 - slo[1]) / cell):] > 0.8, -band, np.nan)))
    fin = []
    for j in range(int((ztop + 0.3 - slo[1]) / cell), sy.shape[0], 5):
        z = slo[1] + (j + 0.5) * cell
        on = (sf[j] > 0.8) & (np.abs(-sy[j] - fy) < 0.25)
        rs = runs_of(on, gap=3, min_len=10)
        if rs:
            r = min(rs, key=lambda r: r[0])
            fin.append([round(float(z), 2), round(float(slo[0] + (r[1] + 1) * cell), 3), round(float(slo[0] + r[0] * cell), 3)])
    if fin and abs(fy) < 0.3:
        s_back = max(s_back, min(f[1] for f in fin[:3]) + 0.05)
    pts = P.reshape(-1, 3)
    return {
        "bounds": [[round(float(v), 3) for v in pts.min(0)], [round(float(v), 3) for v in pts.max(0)]],
        "spine": {"front": round(s_front, 3), "back": round(s_back, 3), "z": round(ztop, 3), "half": spine_half},
        "bands": [[0, spine_half], [root, 9]],
        "wing": {"root": root, "tip": tip, "tip_z": round(float(np.nanmedian(zmid[:10])), 3), "le_line": [round(float(a), 4), round(float(b), 4)], "st": fitted[::2]},
        "front": side(True),
        "rear": side(False),
        "fin": {"y": round(abs(fy), 3), "st": fin},
    }

def side_spot(P, N, size, target, cell=0.02, facing=0.8, depth=0.12):
    from scipy.ndimage import maximum_filter, minimum_filter, uniform_filter
    Q = P[:, :, [0, 2, 1]] * np.array([1.0, 1.0, -1.0])
    M = N[:, :, [0, 2, 1]] * np.array([1.0, 1.0, -1.0])
    lo, cell, hd, f = top_raster(Q, M, cell)
    w, h = max(3, int(size[0] / cell)) | 1, max(3, int(size[1] / cell)) | 1
    ok = (f > facing) & ~np.isnan(hd)
    full = uniform_filter(ok.astype(float), (h, w), mode="constant") > 0.999
    d = np.where(np.isnan(hd), 0.0, hd)
    flat = maximum_filter(d, (h, w)) - minimum_filter(d, (h, w)) < depth
    good = full & flat
    if not good.any():
        return None
    jj, ii = np.nonzero(good)
    x = lo[0] + (ii + 0.5) * cell
    z = lo[1] + (jj + 0.5) * cell
    k = int(np.argmin((x - target[0]) ** 2 + 4 * (z - target[1]) ** 2))
    return [round(float(x[k]), 3), round(float(z[k]), 3)]


def main():
    p = argparse.ArgumentParser(prog="fit.py", description="Show where a top-view emblem can go on a jet: flat spine, wing leading edge, and a top-view preview of the emblem.")
    p.add_argument("jet", help="warthunder/jets/<jet>.json")
    p.add_argument("--livery", default="dragon-crew", help="livery model: warthunder/liveries/<livery>/")
    p.add_argument("--svg", help="emblem SVG to preview instead of the one in the jet file")
    p.add_argument("--center", type=float, nargs=2, help="emblem center X Y instead of the jet file's")
    p.add_argument("--length", type=float, help="emblem length instead of the jet file's")
    p.add_argument("--facing", type=float, default=0.93, help="flat means the face normal points up by more than this")
    p.add_argument("--out", default=str(HERE / "out" / "fit"), help="folder for <jet>_top.png")
    a = p.parse_args()

    cfg = json.loads((HERE / "jets" / f"{a.jet}.json").read_text(encoding="utf-8"))
    gltf = HERE / "models" / cfg["model"] / f"{cfg['model']}.gltf"
    P, N, _, _, _ = livery.load_mesh(gltf, f"{cfg['prefix'].lower()}_c")
    cell = 0.02
    key, z, fz = top_map(P, N, cell)
    flat = fz > a.facing
    lo, hi = P.reshape(-1, 3).min(0), P.reshape(-1, 3).max(0)
    print(f"mesh X {lo[0]:.2f} to {hi[0]:.2f}, Y {lo[1]:.2f} to {hi[1]:.2f}, Z {lo[2]:.2f} to {hi[2]:.2f} m")

    cells = {(int(k[0]), int(k[1])): f for k, f in zip(key, flat)}
    print("\nflat spine half-width (m) by X station (facing > %.2f, contiguous from the centerline):" % a.facing)
    for xs in np.arange(np.floor(lo[0] * 10) / 10, hi[0], 0.2):
        kx = int(np.floor(xs / cell))
        w = 0
        while cells.get((kx, w)) or cells.get((kx, w + 1)):
            w += 1
        if w:
            print(f"  X {xs:6.2f}: {w * cell:.2f}")

    print("\nforemost flat top surface (m) by Y station, beyond 0.4 m (a wing leading edge on a wing):")
    for ys in np.arange(0.4, hi[1], 0.2):
        ky = int(np.floor(ys / cell))
        xs = [kx for (kx, kyy), f in cells.items() if kyy == ky and f]
        if xs:
            print(f"  Y {ys:5.2f}: X {(max(xs) + 1) * cell:6.2f} front, {min(xs) * cell:6.2f} back")

    em = next((e for e in cfg.get("emblems", [])), None)
    svg = Path(a.svg) if a.svg else (HERE / "liveries" / a.livery / f"{em['svg']}.svg" if em else None)
    S = 100
    W, H = int((hi[0] - lo[0] + 0.4) * S), int((2 * max(abs(lo[1]), hi[1]) + 0.4) * S)
    x0, ymid = lo[0] - 0.2, H / 2

    def to_px(x, y):
        return (x - x0) * S, ymid - y * S

    img = np.full((H, W, 3), 128, np.uint8)
    u = ((key[:, 0] + 0.5) * cell - x0) * S
    v = ymid - (key[:, 1] + 0.5) * cell * S
    ok = (u >= 0) & (u < W - 1) & (v >= 0) & (v < H - 1)
    shade = np.where(fz > a.facing, 40, np.where(fz > 0.7, 75, 105)).astype(np.uint8)
    for du in (0, 1):
        for dv in (0, 1):
            img[v[ok].astype(int) + dv, u[ok].astype(int) + du] = shade[ok, None]
    if svg is not None:
        shape = livery.load_shape(svg, "emblem")
        smin, smax = shape.min(0), shape.max(0)
        cx, cy = a.center if a.center else em["center"]
        length = a.length if a.length else em["length"]
        scale = length / (smax[1] - smin[1])
        mid = (smin + smax) / 2
        m = Image.new("L", (W, H), 0)
        ImageDraw.Draw(m).polygon([to_px(cx - (sy - mid[1]) * scale, cy - (sx - mid[0]) * scale) for sx, sy in shape], fill=255)
        mask = np.asarray(m) > 0
        if em and em.get("bands"):
            yy = np.abs(ymid - np.arange(H)) / S
            keep = np.zeros(H, bool)
            for b0, b1 in em["bands"]:
                keep |= (yy >= b0) & (yy <= b1)
            mask &= keep[:, None]
        img[mask] = 240
        print(f"\nemblem {svg.name}: center {cx}, {cy}, length {length} m, X {cx - length / 2:.2f} to {cx + length / 2:.2f}")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    Image.fromarray(img).save(out / f"{a.jet}_top.png")
    print(f"\nwrote {out / (a.jet + '_top.png')}: nose to the right, dark = flat top, mid = curved, light = steep; white = emblem after bands")


if __name__ == "__main__":
    main()
