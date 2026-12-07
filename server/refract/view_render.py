"""Server-side 3D snapshots of a revision / run for an AI agent (or anyone without the 3D viewer).

Pure numpy + Pillow: an orthographic camera, a vectorised z-buffer rasteriser (fragment generation per triangle size class,
last-write-wins resolve after a depth sort), flat Lambert shading, ~35 % translucent volume parts (light pipes), parts coloured by
ROLE or painted with a per-CAD-face light quantity, optional ray paths, a section plane, an axes gizmo, a scale bar, a legend and
a title. ``render_view`` returns the image and a JSON-able ``info`` dict with the exact world <-> pixel mapping.

World convention: model coordinates in mm (as in optical.json). The named cameras assume ``up`` = +Z by default (``up=y`` gives
the Y-up convention); the axes gizmo always shows the real world axes (x red, y green, z blue).
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw, ImageFont

BG = (241, 242, 245)
INK = (30, 34, 42)
NEUTRAL = (186, 189, 196)  # faces without recorded light in a paint mode
HL_COLOR = (255, 0, 200)
MAX_SIZE = 1600
MIN_SIZE = 160
ROLE_COLORS: dict[str, tuple[int, int, int]] = {
    "lightguide": (88, 168, 255),
    "led": (255, 186, 0),
    "reflector": (222, 226, 234),
    "pcb": (46, 160, 96),
    "absorber": (92, 96, 106),
    "other": (156, 160, 170),
    "excluded": (200, 200, 205),
}
ROLE_LABEL = {
    "lightguide": "light guide / pipe (transparent)",
    "led": "LED",
    "reflector": "reflector / white surface",
    "pcb": "PCB / board",
    "absorber": "absorber / black housing",
    "other": "other opaque part",
    "excluded": "not in the simulation",
}
ROLE_ALPHA = {"lightguide": 0.35, "excluded": 0.18}
PAINT_MODES = ("roles", "absorbed", "incident", "reflected", "transmitted", "none")
CAMERAS = ("iso", "top", "bottom", "front", "back", "left", "right", "axis")
INFERNO = np.array(
    [(0, 0, 4), (31, 12, 72), (85, 15, 109), (136, 34, 106), (186, 54, 85), (227, 89, 51), (249, 140, 10), (249, 201, 50), (252, 255, 164)], dtype=np.float64
)
EVENT_ABSORBED, EVENT_EXIT = 7, 8


class ViewError(ValueError):
    """A bad request parameter (the routes turn it into HTTP 400)."""


# -- geometry (cached per revision / run) -------------------------------------------------------------------------
@dataclass
class Geometry:
    key: tuple
    verts: np.ndarray  # (nv, 3) float32, mm, part offsets applied
    tris: np.ndarray  # (nt, 3) int32
    tri_inst: np.ndarray  # (nt,) int32 ordinal of the instance
    tri_face: np.ndarray  # (nt,) int32 CAD face
    tri_n: np.ndarray  # (nt, 3) float32 unit normals
    insts: list[dict]  # id, path, name, display, bbox, role, translucent, closed, enabled
    title: str = ""
    detectors: list[dict] = field(default_factory=list)  # {id, name, corners}
    _proj: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)


_GEOM_CACHE: dict[tuple, Geometry] = {}
_GEOM_LOCK = threading.Lock()


def classify_role(inst: dict, part: dict, library: dict, led_rules: list[str]) -> str:
    """The role of a part: led, lightguide (a closed volume material), pcb, reflector, absorber or other."""
    from . import library as lib
    from .engine.scene import name_matches

    if not part.get("enabled", True):
        return "excluded"
    fin = str(part.get("finish") or "").lower()
    mid = part.get("material")
    mdoc = (library.get("materials") or {}).get(mid) if mid else None
    mname = str(mid or "").lower()
    if fin.startswith("led") or "led_package" in fin:
        return "led"
    for pat in led_rules:
        try:
            if name_matches(pat, inst):
                return "led"
        except Exception:  # noqa: BLE001 - odd characters in a pattern
            pass
    if mid and mdoc and not lib.is_surface_material(mdoc) and inst.get("closed", True):
        return "lightguide"
    if "pcb" in mname or "fr4" in mname or "solder" in fin:
        return "pcb"
    if any(k in fin or k in mname for k in ("white", "mirror", "silver", "alumin", "specular", "reflect", "chrome", "pet", "lambert")):
        return "reflector"
    if "black" in fin or "black" in mname or "absorb" in fin:
        return "absorber"
    return "other"


def load_geometry(rid: str, runid: str | None = None) -> Geometry:
    """Optical mesh of a revision with the part offsets (and roles) of a run, or of the revision's variant setup. Cached."""
    key = (rid, runid or "")
    with _GEOM_LOCK:
        hit = _GEOM_CACHE.get(key)
        if hit is not None:
            return hit
    from . import library as lib
    from . import store
    from .engine.scene import apply_part_offsets, resolve_part
    from .optical_mesh import load_optical, triangle_normals_areas

    mdir = store.rev_dir(rid)
    doc = store.read_json(mdir / "optical.json")
    if doc is None or not (mdir / "optical.npz").exists():
        raise FileNotFoundError("The optical mesh is not ready yet")
    opt = load_optical(mdir / "optical.npz")
    detectors: list[dict] = []
    title = ""
    meta = store.read_json(mdir / "meta.json") or {}
    if runid:
        rdir = store.run_dir(rid, runid)
        run = store.read_json(rdir / "run.json") or {}
        setup = store.read_json(rdir / "setup.json") or run.get("setup") or {}
        library = store.read_json(rdir / "library.json") or lib.get_library()
        scene = store.read_json(rdir / "scene.json") or {}
        detectors = [{"id": d.get("id"), "name": d.get("name"), "corners": d.get("corners")} for d in scene.get("detectors", []) if d.get("corners")]
        title = f"{run.get('name') or runid} of {meta.get('filename') or rid}"
    else:
        try:
            setup = store.load_setup_for_rev(meta) or {} if meta else {}
        except Exception:  # noqa: BLE001 - a revision without a project setup is still drawable
            setup = {}
        library = lib.get_library()
        title = f"{meta.get('filename') or rid} (revision {rid})"
    opt, doc = apply_part_offsets(opt, doc, setup)
    rules = setup.get("parts") or []
    led_rules = [str((led.get("placement") or {}).get("part") or "") for led in setup.get("leds", []) if (led.get("placement") or {}).get("part")]
    insts = []
    for inst in doc["instances"]:
        part = resolve_part(inst, rules) if rules else {"enabled": True, "material": None, "finish": "black"}
        role = classify_role(inst, part, library, led_rules) if rules else "other"
        name = str(inst.get("name") or inst.get("path"))
        insts.append(
            {
                "id": inst["id"], "path": inst["path"], "name": name, "partName": inst.get("partName") or "",
                "display": name, "bbox": inst["bbox"], "role": role, "closed": bool(inst.get("closed")),
                "translucent": role in ROLE_ALPHA, "enabled": role != "excluded",
                "ordinal": int(inst["ordinal"]), "faceCount": int(inst.get("faceCount") or 0),
            }
        )
    verts = np.ascontiguousarray(opt["verts"], dtype=np.float32)
    tris = np.ascontiguousarray(opt["tris"], dtype=np.int32)
    nrm, _ = triangle_normals_areas(verts.astype(np.float64), tris)
    geom = Geometry(
        key=key, verts=verts, tris=tris, tri_inst=np.ascontiguousarray(opt["tri_inst"], dtype=np.int32),
        tri_face=np.ascontiguousarray(opt["tri_face"], dtype=np.int32), tri_n=nrm.astype(np.float32), insts=insts, title=title, detectors=detectors,
    )
    # instance ordinals index ``insts`` (optical.json lists them in ordinal order)
    if any(i["ordinal"] != n for n, i in enumerate(insts)):
        raise RuntimeError("optical.json instances are not in ordinal order")
    with _GEOM_LOCK:
        if len(_GEOM_CACHE) >= 3:
            _GEOM_CACHE.pop(next(iter(_GEOM_CACHE)))
        _GEOM_CACHE[key] = geom
    return geom


def face_values(geom: Geometry, faces: list[dict], field_: str = "density") -> np.ndarray:
    """Per-triangle value of a list of ``{instance, face, <field_>}`` entries (NaN where a face has none)."""
    out = np.full(len(geom.tris), np.nan, dtype=np.float32)
    if not faces:
        return out
    ord_of = {i["id"]: i["ordinal"] for i in geom.insts}
    rows = [(ord_of[f["instance"]], int(f["face"]), float(f[field_])) for f in faces if f["instance"] in ord_of]
    if not rows:
        return out
    k = np.array([r[0] * (1 << 24) + r[1] for r in rows], dtype=np.int64)
    v = np.array([r[2] for r in rows], dtype=np.float32)
    order = np.argsort(k)
    k, v = k[order], v[order]
    tk = geom.tri_inst.astype(np.int64) * (1 << 24) + geom.tri_face.astype(np.int64)
    pos = np.clip(np.searchsorted(k, tk), 0, len(k) - 1)
    hit = k[pos] == tk
    out[hit] = v[pos[hit]]
    return out


# -- camera -----------------------------------------------------------------------------------------------------------
def _unit(v) -> np.ndarray:
    v = np.asarray(v, dtype=np.float64)
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        raise ViewError("degenerate camera direction")
    return v / n


_UP_BASIS = {  # right-handed (a, b, c) with c = up: eye = a cos(el) cos(az) + b cos(el) sin(az) + c sin(el); "front" is the eye at -b
    "z": (np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), np.array([0, 0, 1.0])),
    "y": (np.array([1.0, 0, 0]), np.array([0, 0, -1.0]), np.array([0, 1.0, 0])),
    "x": (np.array([0, 1.0, 0]), np.array([0, 0, 1.0]), np.array([1.0, 0, 0])),
}
_PRESETS = {  # azimuth, elevation (deg), in the (a, b, c) frame; front = eye at -b
    "iso": (-45.0, 35.264),
    "front": (-90.0, 0.0),
    "back": (90.0, 0.0),
    "right": (0.0, 0.0),
    "left": (180.0, 0.0),
    "top": (-90.0, 90.0),
    "bottom": (-90.0, -90.0),
}


@dataclass
class Camera:
    name: str
    direction: np.ndarray  # unit, the way the camera looks
    up: np.ndarray  # unit screen-up (perpendicular to direction)
    right: np.ndarray
    azimuth: float | None = None
    elevation: float | None = None
    up_axis: str = "z"


def make_camera(name: str | None, azimuth: float | None, elevation: float | None, up_axis: str, bounds: np.ndarray) -> Camera:
    up_axis = (up_axis or "z").lower()
    if up_axis not in _UP_BASIS:
        raise ViewError("up must be x, y or z")
    a, b, c = _UP_BASIS[up_axis]
    if azimuth is not None or elevation is not None:
        az, el, label = float(azimuth or 0.0), float(elevation if elevation is not None else 20.0), "custom"
        if not (math.isfinite(az) and math.isfinite(el)):
            raise ViewError("azimuth and elevation must be finite numbers")
        if not -90.0 <= el <= 90.0:
            raise ViewError("elevation must be between -90 and 90 degrees")
        eye = a * math.cos(math.radians(el)) * math.cos(math.radians(az)) + b * math.cos(math.radians(el)) * math.sin(math.radians(az)) + c * math.sin(math.radians(el))
        d = -_unit(eye)
    else:
        label = (name or "iso").lower()
        if label not in CAMERAS:
            raise ViewError(f"camera must be one of {', '.join(CAMERAS)} (or give azimuth and elevation)")
        if label == "axis":
            ext = bounds[1] - bounds[0]
            k = int(np.argmax(ext))
            d = np.zeros(3)
            d[k] = 1.0  # from the low end towards the high end of the long axis
            az = el = None
        else:
            az, el = _PRESETS[label]
            eye = a * math.cos(math.radians(el)) * math.cos(math.radians(az)) + b * math.cos(math.radians(el)) * math.sin(math.radians(az)) + c * math.sin(math.radians(el))
            d = -_unit(eye)
    # screen up: the world up axis, or the 'b' axis flipped appropriately when looking straight along it
    up_ref = c
    if abs(float(np.dot(d, up_ref))) > 0.999:
        up_ref = b if d[np.argmax(np.abs(c))] < 0 else -b  # top: +b ... bottom: -b ... (looking down: up is +b)
        if label == "axis":
            up_ref = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.9 else np.array([0.0, 0.0, 1.0])
    right = _unit(np.cross(d, up_ref))
    up = _unit(np.cross(right, d))
    return Camera(label, d, up, right, az, el, up_axis)


# -- rasteriser -------------------------------------------------------------------------------------------------------
def _fragments(X: np.ndarray, Y: np.ndarray, Z: np.ndarray, ids: np.ndarray, W: int, H: int, sd: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Pixel index, depth and triangle id of every pixel centre covered by a triangle (X, Y, Z are (n, 3), pixel units).

    Scan conversion, vectorised: (triangle, pixel row) pairs are expanded first, the x span of every pair comes from the
    triangle edges, then the covered pixels of every span are expanded. Depth and clip distance are linear in the pixel position.
    """
    X, Y, Z = X.astype(np.float64), Y.astype(np.float64), Z.astype(np.float64)
    x0, x1, x2 = X[:, 0], X[:, 1], X[:, 2]
    y0, y1, y2 = Y[:, 0], Y[:, 1], Y[:, 2]
    det = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    iy0 = np.maximum(np.ceil(Y.min(axis=1) - 0.5), 0).astype(np.int64)
    iy1 = np.minimum(np.floor(Y.max(axis=1) - 0.5), H - 1).astype(np.int64)
    ok = (np.abs(det) > 1e-9) & (iy1 >= iy0) & (X.max(axis=1) >= 0) & (X.min(axis=1) <= W)
    tri = np.nonzero(ok)[0]
    if not len(tri):
        return np.zeros(0, np.int32), np.zeros(0, np.float32), np.zeros(0, np.int32)
    d = det[tri]
    A0, B0 = (y1[tri] - y2[tri]) / d, (x2[tri] - x1[tri]) / d
    A1, B1 = (y2[tri] - y0[tri]) / d, (x0[tri] - x2[tri]) / d

    def plane(V: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        d02, d12 = V[tri, 0] - V[tri, 2], V[tri, 1] - V[tri, 2]
        return A0 * d02 + A1 * d12, B0 * d02 + B1 * d12, V[tri, 2]

    gz = plane(Z)
    gs = plane(sd) if sd is not None else None
    rows = (iy1[tri] - iy0[tri] + 1)
    outs_p, outs_z, outs_t = [], [], []
    # chunk the triangles so that the (triangle, row) pairs stay below ~1.5 M
    cum = np.cumsum(rows)
    start = 0
    while start < len(tri):
        base = cum[start - 1] if start else 0
        end = int(np.searchsorted(cum, base + 1_500_000, side="right"))
        end = max(end, start + 1)
        sl = slice(start, end)
        start = end
        r = rows[sl]
        n_pairs = int(r.sum())
        loc = np.repeat(np.arange(sl.start, sl.stop), r)  # index into ``tri``
        off = np.arange(n_pairs) - np.repeat(np.cumsum(r) - r, r)
        t_g = tri[loc]
        yc = iy0[t_g] + off + 0.5
        xl = np.full(n_pairs, np.inf)
        xr = np.full(n_pairs, -np.inf)
        for a, b in ((0, 1), (1, 2), (2, 0)):
            xa, xb, ya, yb = X[t_g, a], X[t_g, b], Y[t_g, a], Y[t_g, b]
            hit = ((ya <= yc) & (yc < yb)) | ((yb <= yc) & (yc < ya))
            dy = np.where(hit, yb - ya, 1.0)
            xi = xa + (yc - ya) * (xb - xa) / dy
            xl = np.where(hit, np.minimum(xl, xi), xl)
            xr = np.where(hit, np.maximum(xr, xi), xr)
        ia = np.maximum(np.ceil(xl - 0.5), 0)
        ib = np.minimum(np.floor(xr - 0.5), W - 1)
        cnt = np.where(np.isfinite(xl) & (ib >= ia), ib - ia + 1, 0).astype(np.int64)
        if not cnt.any():
            continue
        # expand in sub-chunks of pairs so that the fragment arrays stay bounded
        cc = np.cumsum(cnt)
        s2 = 0
        while s2 < n_pairs:
            b2 = cc[s2 - 1] if s2 else 0
            e2 = max(int(np.searchsorted(cc, b2 + 3_000_000, side="right")), s2 + 1)
            c = cnt[s2:e2]
            tot = int(c.sum())
            if tot:
                pr = np.repeat(np.arange(s2, e2), c)
                px = ia[pr] + (np.arange(tot) - np.repeat(np.cumsum(c) - c, c)) + 0.5
                py = yc[pr]
                lt = loc[pr]
                tg = t_g[pr]
                z = gz[2][lt] + (px - x2[tg]) * gz[0][lt] + (py - y2[tg]) * gz[1][lt]
                if gs is not None:
                    sv = gs[2][lt] + (px - x2[tg]) * gs[0][lt] + (py - y2[tg]) * gs[1][lt]
                    k = sv >= 0
                    px, py, z, tg = px[k], py[k], z[k], tg[k]
                outs_p.append((np.floor(py).astype(np.int64) * W + np.floor(px).astype(np.int64)).astype(np.int32))
                outs_z.append(z.astype(np.float32))
                outs_t.append(ids[tg].astype(np.int32))
            s2 = e2
    if not outs_p:
        return np.zeros(0, np.int32), np.zeros(0, np.float32), np.zeros(0, np.int32)
    return np.concatenate(outs_p), np.concatenate(outs_z), np.concatenate(outs_t)

def _ring(mask: np.ndarray, r: int) -> np.ndarray:
    """The pixels within ``r`` of a mask but not in it."""
    dil = mask.copy()
    for _ in range(r):
        d2 = dil.copy()
        d2[1:] |= dil[:-1]
        d2[:-1] |= dil[1:]
        d2[:, 1:] |= dil[:, :-1]
        d2[:, :-1] |= dil[:, 1:]
        dil = d2
    return dil & ~mask

def _nice(v: float) -> float:
    e = 10 ** math.floor(math.log10(max(v, 1e-12)))
    for m in (1, 2, 5, 10):
        if m * e >= v:
            return m * e
    return 10 * e


def _font(size: int) -> ImageFont.ImageFont:
    for name in ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _ramp(t: np.ndarray) -> np.ndarray:
    t = (0.1 + 0.9 * np.clip(t, 0.0, 1.0)) * (len(INFERNO) - 1)  # (skips the black end: painted faces stay distinct from dark parts)
    i = np.minimum(t.astype(np.int64), len(INFERNO) - 2)
    f = (t - i)[..., None]
    return INFERNO[i] * (1 - f) + INFERNO[i + 1] * f


def _fmt(v: float) -> str:
    if v == 0:
        return "0"
    if abs(v) >= 1000 or abs(v) < 0.01:
        return f"{v:.1e}".replace("e-0", "e-").replace("e+0", "e+")
    return f"{v:.3g}"


def parse_section(text: str | None) -> tuple[int, float, float] | None:
    if not text:
        return None
    parts = str(text).split(":")
    if len(parts) != 3 or parts[0].lower() not in ("x", "y", "z") or parts[2] not in ("+", "-", " "):
        raise ViewError("section must look like axis:position_mm:keep, e.g. z:-40:+ (axis x|y|z, keep '+' or '-')")
    try:
        pos = float(parts[1])
    except ValueError:
        raise ViewError("section position must be a number (mm)") from None
    if not math.isfinite(pos):
        raise ViewError("section position must be finite")
    return "xyz".index(parts[0].lower()), pos, -1.0 if parts[2] == "-" else 1.0  # '+' (or an unescaped space) keeps the high side


def _match(parts: list[str] | None, inst: dict) -> bool:
    if not parts:
        return False
    hay = f"{inst['path']}\n{inst['name']}\n{inst['partName']}".lower()
    return any(p and p in hay for p in parts)


def _split(text: str | None) -> list[str] | None:
    if text is None:
        return None
    out = [s.strip().lower() for s in str(text).split(",") if s.strip()]
    return out or None


# -- the renderer -----------------------------------------------------------------------------------------------------
def render_view(
    geom: Geometry,
    *,
    camera: str | None = "iso",
    azimuth: float | None = None,
    elevation: float | None = None,
    up: str = "z",
    paint: str = "roles",
    values: dict | None = None,  # {"quantity", "tri": per-triangle value (NaN none), "unit", "scale": log|linear, "total", "state"}
    parts: str | None = None,
    hide: str | None = None,
    highlight: str | None = None,
    section: str | None = None,
    rays: list[dict] | None = None,  # {"points": (n,3), "color": (r,g,b)}
    ray_note: str = "",
    width: int = 960,
    height: int = 640,
    labels: bool = False,
    frame: str = "shown",
    at: list[tuple[float, float]] | None = None,
    detectors: bool = True,
    title: str | None = None,
) -> tuple[Image.Image, dict]:
    t_start = time.perf_counter()
    if paint not in PAINT_MODES:
        raise ViewError(f"paint must be one of {', '.join(PAINT_MODES)}")
    if frame not in ("shown", "all"):
        raise ViewError("frame must be shown or all")
    if not (MIN_SIZE <= width <= MAX_SIZE and MIN_SIZE <= height <= MAX_SIZE):
        raise ViewError(f"width and height must be between {MIN_SIZE} and {MAX_SIZE}")
    sect = parse_section(section)
    insts = geom.insts
    n_inst = len(insts)

    # parts shown
    show_f, hide_f = _split(parts), _split(hide)
    show = np.ones(n_inst, dtype=bool)
    if show_f:
        show = np.array([_match(show_f, i) for i in insts])
        if not show.any():
            raise ViewError(f"no part matches parts={parts!r}")
    if hide_f:
        show &= ~np.array([_match(hide_f, i) for i in insts])
    if not show.any():
        raise ViewError("every part is hidden")

    hl_face = None
    hl_inst = np.zeros(n_inst, dtype=bool)
    if highlight:
        hs = str(highlight)
        if "#" in hs:
            hs, fs = hs.rsplit("#", 1)
            try:
                hl_face = int(fs)
            except ValueError:
                raise ViewError("highlight must be a part substring or part#face (face number)") from None
        hl_inst = np.array([_match([hs.strip().lower()], i) for i in insts])
        if not hl_inst.any():
            raise ViewError(f"no part matches highlight={highlight!r}")
        show |= hl_inst  # a highlighted part is always drawn

    # bounds
    bb = np.array([i["bbox"] for i in insts], dtype=np.float64)
    sel_b = show if frame == "shown" else np.ones(n_inst, dtype=bool)
    bounds = np.array([bb[sel_b, 0].min(axis=0), bb[sel_b, 1].max(axis=0)])
    if sect is not None and frame == "shown":
        ax, pos, sign = sect
        if sign > 0:
            bounds[0, ax] = max(bounds[0, ax], min(pos, bounds[1, ax]))
        else:
            bounds[1, ax] = min(bounds[1, ax], max(pos, bounds[0, ax]))
    cam = make_camera(camera, azimuth, elevation, up, bounds)
    center_w = (bounds[0] + bounds[1]) / 2.0
    corners = np.array([[bounds[i][0], bounds[j][1], bounds[k][2]] for i in (0, 1) for j in (0, 1) for k in (0, 1)])
    cu = (corners - center_w) @ cam.right
    cv = (corners - center_w) @ cam.up
    ext_u, ext_v = max(float(cu.max() - cu.min()), 1e-6), max(float(cv.max() - cv.min()), 1e-6)
    mid_u, mid_v = float((cu.max() + cu.min()) / 2), float((cv.max() + cv.min()) / 2)

    # layout
    title_h = 28
    legend_w = 190 if paint != "none" else 0
    foot_h = 34
    x0p, y0p = 10, title_h + 6
    x1p, y1p = width - legend_w - 10, height - foot_h
    if x1p - x0p < 80 or y1p - y0p < 80:
        raise ViewError("image too small for the legend; increase width/height")
    scale = min((x1p - x0p) / (ext_u * 1.06), (y1p - y0p) / (ext_v * 1.06))
    ss = 2 if len(geom.tris) <= 250_000 and width * height <= 1_300_000 else 1
    cx, cy = (x0p + x1p) / 2.0, (y0p + y1p) / 2.0
    # world point P -> u = (P - C).right, v = (P - C).up, z = (P - C).dir ; px = cx + s (u - mid_u), py = cy - s (v - mid_v)
    Wd, Hd = width * ss, height * ss
    S = scale * ss

    def project(P: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        q = P - center_w
        u, v, z = q @ cam.right, q @ cam.up, q @ cam.direction
        return (cx * ss + S * (u - mid_u)), (cy * ss - S * (v - mid_v)), z

    pkey = (geom.key, tuple(np.round(cam.direction, 6)), tuple(np.round(cam.up, 6)), tuple(np.round(center_w, 4)), round(scale, 5), ss, width, height, round(mid_u, 4), round(mid_v, 4))
    with geom._lock:  # noqa: SLF001
        proj = geom._proj.get(pkey)  # noqa: SLF001
    if proj is None:
        sx, sy, sz = project(geom.verts.astype(np.float64))
        proj = (sx, sy, sz)
        with geom._lock:  # noqa: SLF001
            if len(geom._proj) >= 4:  # noqa: SLF001
                geom._proj.pop(next(iter(geom._proj)))  # noqa: SLF001
            geom._proj[pkey] = proj  # noqa: SLF001
    sx, sy, sz = proj

    # triangles to draw
    tri_show = show[geom.tri_inst]
    T = geom.tris
    sel = np.nonzero(tri_show)[0]
    if sect is not None:
        ax, pos, sign = sect
        vsd = sign * (geom.verts[:, ax].astype(np.float64) - pos)
        tsd = vsd[T[sel]]
        keep = tsd.max(axis=1) >= 0
        sel, tsd = sel[keep], tsd[keep]
        strad = tsd.min(axis=1) < 0
        sd_all = np.where(strad[:, None], tsd, 1.0)
    else:
        sd_all = None
    Tn = T[sel]
    X, Y, Z = sx[Tn], sy[Tn], sz[Tn]
    # cull what is off screen
    onscreen = (X.max(axis=1) >= 0) & (X.min(axis=1) <= Wd) & (Y.max(axis=1) >= 0) & (Y.min(axis=1) <= Hd)
    sel_i = np.nonzero(onscreen)[0]
    sel = sel[sel_i]
    X, Y, Z = X[sel_i], Y[sel_i], Z[sel_i]
    if sd_all is not None:
        sd_all = sd_all[sel_i]

    # colours
    tri_inst = geom.tri_inst[sel]
    role_col = np.array([ROLE_COLORS[i["role"]] for i in insts], dtype=np.float32)
    alpha_inst = np.array([ROLE_ALPHA.get(i["role"], 1.0) for i in insts], dtype=np.float32)
    n_w = geom.tri_n[sel]
    nd = n_w @ cam.direction.astype(np.float32)
    head = np.abs(nd)
    ldir = _unit(-cam.direction * 0.7 + cam.up * 0.55 - cam.right * 0.35).astype(np.float32)
    shade = np.clip(0.34 + 0.46 * head + 0.34 * np.abs(n_w @ ldir), 0.0, 1.12)
    legend_info = None
    paint_total = None
    if paint == "roles":
        base = role_col[tri_inst]
        alpha = alpha_inst[tri_inst]
    elif paint == "none":
        translucent_inst = np.array([i["translucent"] for i in insts])
        base = np.broadcast_to(np.array([176, 180, 190], dtype=np.float32), (len(sel), 3)).copy()
        base[translucent_inst[tri_inst]] = np.array([140, 175, 215], dtype=np.float32)
        alpha = alpha_inst[tri_inst]
    else:
        if values is None or values.get("tri") is None:
            raise ViewError(f"paint={paint} needs a run with analysis data")
        tv = values["tri"][sel]
        has = np.isfinite(tv) & (tv > 0)
        vmax = float(np.nanmax(values["tri"])) if np.isfinite(values["tri"]).any() else 0.0
        scale_kind = values.get("scale", "log")
        if scale_kind == "log" and vmax > 0:
            vmin = vmax * 1e-3
            t = np.log10(np.maximum(tv, 1e-30) / vmin) / math.log10(vmax / vmin)
        else:
            vmin = 0.0
            t = tv / vmax if vmax > 0 else np.zeros_like(tv)
        base = np.broadcast_to(np.array(NEUTRAL, dtype=np.float32), (len(sel), 3)).copy()
        base[has] = _ramp(np.nan_to_num(t[has])).astype(np.float32)
        a_part = alpha_inst[tri_inst]
        alpha = np.where(has & (a_part < 1.0), 0.7, a_part).astype(np.float32)
        shade = np.where(has, 0.62 + 0.38 * shade, shade)  # painted faces keep their ramp colour visible
        legend_info = {"min": vmin, "max": vmax, "unit": values["unit"], "scale": scale_kind, "quantity": paint}
        paint_total = values.get("total")
    # highlight
    hl_tri = np.zeros(len(sel), dtype=bool)
    if hl_inst.any():
        hl_tri = hl_inst[tri_inst]
        if hl_face is not None:
            face_hit = hl_tri & (geom.tri_face[sel] == hl_face)
            base[face_hit] = np.array(HL_COLOR, dtype=np.float32)
            shade = np.where(face_hit, 0.9 + 0.1 * shade, shade)
            alpha = np.where(face_hit, 1.0, alpha)
            hl_tri = face_hit
    col = np.clip(base * shade[:, None], 0, 255)

    # translucent triangles that face away are culled when the part is a closed solid
    closed_inst = np.array([i["closed"] for i in insts])
    transl = alpha < 0.999
    back = (nd > 0) & closed_inst[tri_inst]
    drop = transl & back
    live = np.nonzero(~drop)[0]
    X, Y, Z, col, alpha, tri_inst_l, sel_l, hl_tri = X[live], Y[live], Z[live], col[live], alpha[live], tri_inst[live], sel[live], hl_tri[live]
    if sd_all is not None:
        sd_all = sd_all[live]
    transl = alpha < 0.999

    # rasterise: opaque
    npix = Wd * Hd
    idx_o = np.nonzero(~transl)[0]
    po, zo, to = _fragments(X[idx_o], Y[idx_o], Z[idx_o], idx_o, Wd, Hd, sd_all[idx_o] if sd_all is not None else None)
    zbuf = np.full(npix, np.inf, dtype=np.float32)
    win = np.full(npix, -1, dtype=np.int64)
    if len(po):
        order = np.argsort(-zo, kind="stable")
        po, zo, to = po[order], zo[order], to[order]
        win[po] = np.arange(len(po))
        covered = np.nonzero(win >= 0)[0]
        wf = win[covered]
        zbuf[covered] = zo[wf]
        tri_o = np.full(npix, -1, dtype=np.int64)
        tri_o[covered] = to[wf]
    else:
        tri_o = np.full(npix, -1, dtype=np.int64)
    img = np.empty((npix, 3), dtype=np.float32)
    img[:] = np.array(BG, dtype=np.float32)
    got = tri_o >= 0
    img[got] = col[tri_o[got]]
    front_tri = tri_o.copy()  # nearest triangle of any kind (index into the live arrays)
    front_z = zbuf.copy()
    hl_mask = np.zeros(npix, dtype=bool)
    hl_mask[got] = hl_tri[tri_o[got]]

    # translucent layers
    idx_t = np.nonzero(transl)[0]
    if len(idx_t):
        pt, zt, tt = _fragments(X[idx_t], Y[idx_t], Z[idx_t], idx_t, Wd, Hd, sd_all[idx_t] if sd_all is not None else None)
        vis = zt < zbuf[pt]
        pt, zt, tt = pt[vis], zt[vis], tt[vis]
        if len(pt):
            order = np.lexsort((-zt, pt))  # by pixel, far to near
            pt, zt, tt = pt[order], zt[order], tt[order]
            starts = np.r_[True, pt[1:] != pt[:-1]]
            gid = np.cumsum(starts) - 1
            first = np.nonzero(starts)[0]
            ends = np.r_[first[1:], len(pt)] - 1
            rank_end = ends[gid] - np.arange(len(pt))
            keep = rank_end < 6
            pt, zt, tt, rank_end = pt[keep], zt[keep], tt[keep], rank_end[keep]
            for L in range(5, -1, -1):
                m = rank_end == L
                if not m.any():
                    continue
                p, tr = pt[m], tt[m]
                a = alpha[tr][:, None]
                img[p] = img[p] * (1 - a) + col[tr] * a
            nearest = rank_end == 0
            front_tri[pt[nearest]] = tt[nearest]
            front_z[pt[nearest]] = zt[nearest]
            hl_mask[pt[nearest]] = hl_tri[tt[nearest]]

    img = img.reshape(Hd, Wd, 3)
    inst_buf = np.where(front_tri >= 0, tri_inst_l[np.clip(front_tri, 0, None)], -1).reshape(Hd, Wd) if len(tri_inst_l) else np.full((Hd, Wd), -1)
    # thin dark edges where the visible part changes
    edge = np.zeros((Hd, Wd), dtype=bool)
    edge[:, :-1] |= inst_buf[:, :-1] != inst_buf[:, 1:]
    edge[:-1, :] |= inst_buf[:-1, :] != inst_buf[1:, :]
    img[edge] *= 0.55
    # highlight outline (solid where the part is visible, faint "x-ray" outline where something is in front of it)
    hlm = hl_mask.reshape(Hd, Wd)
    hl_pixels = int(hlm.sum()) // (ss * ss)
    xray_info: dict[int, tuple[float, float]] = {}
    if hl_tri.any():
        ih = np.nonzero(hl_tri)[0]
        hp, _hz, ht = _fragments(X[ih], Y[ih], Z[ih], ih, Wd, Hd, sd_all[ih] if sd_all is not None else None)
        allm = np.zeros(npix, dtype=bool)
        allm[hp] = True
        allm = allm.reshape(Hd, Wd)
        r = max(1, int(round(1.5 * ss)))
        ring_x = _ring(allm, r) & ~_ring(hlm, r) & ~hlm
        img[ring_x] = img[ring_x] * 0.4 + np.array(HL_COLOR, dtype=np.float32) * 0.6
        if hlm.any():
            img[_ring(hlm, r)] = np.array(HL_COLOR, dtype=np.float32)
        if len(hp):
            hi = tri_inst_l[ht]
            yy, xx = np.divmod(hp.astype(np.int64), Wd)
            for k in np.unique(hi):
                m = hi == k
                xray_info[int(k)] = (float(xx[m].mean()) / ss, float(yy[m].mean()) / ss)
    pil = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), "RGB").convert("RGBA")

    # overlays at supersampled resolution: detectors, rays
    ov = Image.new("RGBA", pil.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(ov)
    lw = max(1, int(round(1.2 * ss)))
    drawn_rays = 0
    polylines = [(r["points"], r["color"], True) for r in (rays or [])]
    if detectors:
        for d in geom.detectors:
            c = np.asarray(d["corners"], dtype=np.float64)
            polylines.append((np.vstack([c, c[:1]]), (20, 170, 90), False))
    if polylines:
        zf = front_z
        bias = 0.004 * max(ext_u, ext_v) + 0.2
        for pts_, rgb_, is_ray in polylines:
            P = np.asarray(pts_, dtype=np.float64)
            if len(P) < 2:
                continue
            a, b = P[:-1], P[1:]
            L = np.linalg.norm(b - a, axis=1)
            n_sub = np.clip(np.ceil(L * S / 3.0), 1, 64).astype(int)
            tt_ = np.concatenate([(np.arange(n) + 0.5) / n for n in n_sub])
            si = np.repeat(np.arange(len(a)), n_sub)
            p0 = a[si] + (b[si] - a[si]) * ((tt_ - 0.5 / n_sub[si]))[:, None]
            p1 = a[si] + (b[si] - a[si]) * ((tt_ + 0.5 / n_sub[si]))[:, None]
            pm = (p0 + p1) / 2
            qx, qy, qz = project(np.vstack([p0, p1, pm]))
            m = len(p0)
            mx, my, mz = qx[2 * m :], qy[2 * m :], qz[2 * m :]
            ix, iy = np.clip(mx.astype(int), 0, Wd - 1), np.clip(my.astype(int), 0, Hd - 1)
            seen = mz <= zf[iy * Wd + ix] + bias
            rgb = tuple(int(c_) for c_ in rgb_)
            for k in range(m):
                col_a = (*rgb, 235) if seen[k] else (*rgb, 55)
                dr.line([(float(qx[k]), float(qy[k])), (float(qx[m + k]), float(qy[m + k]))], fill=col_a, width=lw)
            drawn_rays += 1 if is_ray else 0
    pil = Image.alpha_composite(pil, ov)
    out = pil.convert("RGB").resize((width, height), Image.LANCZOS) if ss > 1 else pil.convert("RGB")

    # visible parts, label positions, pixel queries
    inst_final = inst_buf[::ss, ::ss] if ss > 1 else inst_buf
    # use the centre sample of every output pixel for statistics (cheap and unbiased enough)
    flat = inst_final.reshape(-1)
    vis_mask = flat >= 0
    counts = np.bincount(flat[vis_mask], minlength=n_inst)
    ys, xs = np.divmod(np.nonzero(vis_mask)[0], width)
    sum_x = np.bincount(flat[vis_mask], weights=xs, minlength=n_inst)
    sum_y = np.bincount(flat[vis_mask], weights=ys, minlength=n_inst)
    vis_parts = []
    for i in np.argsort(-counts):
        if counts[i] <= 0:
            break
        info_i = insts[int(i)]
        mxp, myp = sum_x[i] / counts[i], sum_y[i] / counts[i]
        # a visible pixel of the part closest to its mean (so that the point lies on the part)
        sel_pix = np.nonzero(flat == i)[0]
        py_, px_ = np.divmod(sel_pix, width)
        j = int(np.argmin((px_ - mxp) ** 2 + (py_ - myp) ** 2))
        vis_parts.append(
            {
                "path": info_i["path"], "name": info_i["name"], "role": info_i["role"], "visiblePixels": int(counts[i]),
                "pixel": [int(px_[j]), int(py_[j])], "bboxPixel": [int(px_.min()), int(py_.min()), int(px_.max()), int(py_.max())],
            }
        )

    # decorations (final resolution)
    draw = ImageDraw.Draw(out)
    f_small, f_mid = _font(12), _font(14)
    # labels
    labelled: list[dict] = []
    if labels:
        want: list[dict] = []
        if hl_inst.any():
            path_ord = {i["path"]: n for n, i in enumerate(insts)}
            want = [p for p in vis_parts if hl_inst[path_ord[p["path"]]]][:12]
            seen_o = {path_ord[p["path"]] for p in want}
            for k_, (hx_, hy_) in xray_info.items():
                if k_ not in seen_o and len(want) < 12:
                    want.append({"path": insts[k_]["path"], "name": "(hidden) " + insts[k_]["name"], "role": insts[k_]["role"], "visiblePixels": 0, "pixel": [int(hx_), int(hy_)]})
        else:
            by_role: dict[str, list[dict]] = {}
            for p in vis_parts:
                by_role.setdefault(p["role"], []).append(p)
            for rnd in range(3):
                for role in ("lightguide", "reflector", "pcb", "led", "absorber", "other"):
                    lst = by_role.get(role, [])
                    if rnd < len(lst) and len(want) < 12 and lst[rnd]["visiblePixels"] > 40:
                        want.append(lst[rnd])
        placed: list[tuple[int, int, int, int]] = []
        for p in want[:12]:
            text = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in p["name"])
            if sum(ch.isalnum() for ch in text) < 3:  # (names that the font cannot show)
                text = "part " + p["path"].rsplit("/", 1)[-1][-6:].encode("ascii", "replace").decode()
            text = text if len(text) <= 30 else text[:28] + ".."
            tw = draw.textlength(text, font=f_small)
            lx, ly = p["pixel"][0] + 8, p["pixel"][1] - 18
            for _ in range(14):
                box = (int(lx), int(ly), int(lx + tw + 6), int(ly + 15))
                if not any(box[0] < b[2] and box[2] > b[0] and box[1] < b[3] and box[3] > b[1] for b in placed):
                    break
                ly += 16
            lx = min(max(lx, 2), width - tw - 8)
            ly = min(max(ly, title_h), height - 18)
            box = (int(lx), int(ly), int(lx + tw + 6), int(ly + 15))
            placed.append(box)
            draw.line([(p["pixel"][0], p["pixel"][1]), (box[0], box[1] + 8)], fill=(40, 40, 40), width=1)
            draw.ellipse([p["pixel"][0] - 2, p["pixel"][1] - 2, p["pixel"][0] + 2, p["pixel"][1] + 2], fill=(255, 255, 255), outline=(40, 40, 40))
            draw.rectangle(box, fill=(255, 255, 255), outline=(120, 120, 120))
            draw.text((box[0] + 3, box[1] + 1), text, fill=INK, font=f_small)
            labelled.append({"path": p["path"], "name": p["name"], "pixel": p["pixel"], "role": p["role"]})

    # pixel queries: world point of the surface seen at a pixel
    queries = []
    for qx_, qy_ in at or []:
        ix, iy = int(round(qx_)), int(round(qy_))
        if not (0 <= ix < width and 0 <= iy < height):
            queries.append({"pixel": [qx_, qy_], "error": "outside the image"})
            continue
        k = (iy * ss + ss // 2) * Wd + (ix * ss + ss // 2)
        tri_k = int(front_tri[k])
        if tri_k < 0:
            queries.append({"pixel": [ix, iy], "hit": None})
            continue
        z = float(front_z[k])
        u = (ix + 0.5 - cx) / scale + mid_u
        v = -((iy + 0.5 - cy) / scale) + mid_v
        world = center_w + u * cam.right + v * cam.up + z * cam.direction
        g = int(sel_l[tri_k])
        inst_k = insts[int(geom.tri_inst[g])]
        q = {"pixel": [ix, iy], "world": [round(float(c_), 3) for c_ in world], "part": inst_k["path"], "face": int(geom.tri_face[g]), "role": inst_k["role"]}
        if values is not None and values.get("tri") is not None and np.isfinite(values["tri"][g]):
            q["value"] = float(values["tri"][g]) * 100.0
            q["unit"] = "% of emitted flux per mm2"
        queries.append(q)

    # title, gizmo, scale bar, legend
    ttl = title or geom.title
    sub = f"{cam.name} view   paint: {paint}" + (f" ({values['state']})" if values and values.get("state") and paint not in ("roles", "none") else "")
    draw.rectangle([0, 0, width, title_h], fill=(255, 255, 255))
    draw.line([(0, title_h), (width, title_h)], fill=(210, 212, 218))
    draw.text((8, 6), f"{ttl}   |   {sub}   |   parts {int(show.sum())}/{n_inst}" + (f"   |   {ray_note}" if ray_note else "") + (f"   |   section {section}" if section else ""), fill=INK, font=f_mid)
    # gizmo
    gx, gy = 48, title_h + 50
    for ax_i, (name, colr) in sorted(enumerate((("x", (220, 40, 40)), ("y", (30, 170, 60)), ("z", (40, 90, 230)))), key=lambda e: -float(np.eye(3)[e[0]] @ cam.direction)):
        e = np.eye(3)[ax_i]
        ex, ey = float(e @ cam.right), -float(e @ cam.up)
        ln = 34.0
        tipx, tipy = gx + ex * ln, gy + ey * ln
        draw.line([(gx, gy), (tipx, tipy)], fill=colr, width=3)
        if abs(float(e @ cam.direction)) > 0.98:  # pointing away from the viewer (cross) or at it (dot)
            draw.ellipse([gx - 6, gy - 6, gx + 6, gy + 6], outline=colr, width=2)
            if float(e @ cam.direction) > 0:
                draw.line([(gx - 4, gy - 4), (gx + 4, gy + 4)], fill=colr, width=2)
                draw.line([(gx - 4, gy + 4), (gx + 4, gy - 4)], fill=colr, width=2)
            else:
                draw.ellipse([gx - 2, gy - 2, gx + 2, gy + 2], fill=colr)
        draw.text((tipx + (6 if ex >= 0 else -14), tipy + (-6)), name, fill=colr, font=f_mid)
    # scale bar
    bar_mm = _nice(0.22 * (x1p - x0p) / scale)
    bar_px = bar_mm * scale
    bx, by = x0p + 6, height - 14
    draw.line([(bx, by), (bx + bar_px, by)], fill=INK, width=3)
    draw.line([(bx, by - 5), (bx, by + 5)], fill=INK, width=2)
    draw.line([(bx + bar_px, by - 5), (bx + bar_px, by + 5)], fill=INK, width=2)
    draw.text((bx + bar_px + 8, by - 8), f"{_fmt(bar_mm)} mm  ({scale:.2f} px/mm, orthographic)", fill=INK, font=f_small)
    # legend
    lx0 = width - legend_w + 6
    if paint == "roles":
        used = {}
        for p in vis_parts:
            used[p["role"]] = used.get(p["role"], 0) + 1
        draw.text((lx0, title_h + 10), "Part roles (visible)", fill=INK, font=f_mid)
        yy = title_h + 34
        for role in ROLE_COLORS:
            if role in used:
                draw.rectangle([lx0, yy, lx0 + 16, yy + 14], fill=ROLE_COLORS[role], outline=(80, 80, 80))
                draw.text((lx0 + 22, yy), f"{ROLE_LABEL[role].split(' (')[0]} x{used[role]}", fill=INK, font=f_small)
                yy += 22
        if hl_inst.any():
            draw.rectangle([lx0, yy, lx0 + 16, yy + 14], outline=HL_COLOR, width=3)
            draw.text((lx0 + 22, yy), "highlight", fill=INK, font=f_small)
    elif paint != "none" and legend_info is not None:
        draw.text((lx0, title_h + 8), paint, fill=INK, font=f_mid)
        draw.text((lx0, title_h + 26), "% of emitted flux / mm2", fill=INK, font=f_small)
        bar_x, bar_y0, bar_h, bar_w = lx0 + 4, title_h + 56, int((height - title_h) * 0.5), 18
        grad = _ramp(np.linspace(1, 0, bar_h)).astype(np.uint8)
        draw.rectangle([bar_x - 1, bar_y0 - 1, bar_x + bar_w, bar_y0 + bar_h], outline=(80, 80, 80))
        for k in range(bar_h):
            draw.line([(bar_x, bar_y0 + k), (bar_x + bar_w - 1, bar_y0 + k)], fill=tuple(int(c_) for c_ in grad[k]))
        vmax, vmin = legend_info["max"], legend_info["min"]
        if vmax > 0:
            if legend_info["scale"] == "log":
                tick_vals = [vmax / (10**k) for k in range(0, 4)]
                frac = [1 - k / 3 for k in range(0, 4)][::1]
                frac = [1.0, 2 / 3, 1 / 3, 0.0]
            else:
                tick_vals = [vmax * f for f in (1, 0.75, 0.5, 0.25, 0)]
                frac = [1, 0.75, 0.5, 0.25, 0]
            for tv_, fr in zip(tick_vals, frac):
                ty = bar_y0 + (1 - fr) * bar_h
                draw.line([(bar_x + bar_w, ty), (bar_x + bar_w + 5, ty)], fill=INK)
                draw.text((bar_x + bar_w + 8, ty - 7), _fmt(tv_ * 100.0), fill=INK, font=f_small)
        yy = bar_y0 + bar_h + 12
        draw.text((lx0, yy), f"{legend_info['scale']} scale", fill=INK, font=f_small)
        draw.rectangle([lx0, yy + 20, lx0 + 14, yy + 32], fill=NEUTRAL, outline=(80, 80, 80))
        draw.text((lx0 + 20, yy + 19), "no light recorded", fill=INK, font=f_small)
        if paint_total is not None:
            draw.text((lx0, yy + 40), f"total {_fmt(paint_total * 100)} % of emitted", fill=INK, font=f_small)

    info = {
        "camera": {
            "name": cam.name, "projection": "orthographic",
            "direction": [round(float(c_), 6) for c_ in cam.direction], "up": [round(float(c_), 6) for c_ in cam.up], "right": [round(float(c_), 6) for c_ in cam.right],
            "azimuthDeg": cam.azimuth, "elevationDeg": cam.elevation, "upAxis": cam.up_axis,
            "orthoScale": {"pxPerMm": round(scale, 5), "visibleWidthMm": round((x1p - x0p) / scale, 3), "visibleHeightMm": round((y1p - y0p) / scale, 3)},
        },
        "imageSize": {"width": width, "height": height},
        "plotArea": {"x0": x0p, "y0": y0p, "x1": x1p, "y1": y1p},
        "bounds": {
            "min": [round(float(c_), 3) for c_ in bounds[0]], "max": [round(float(c_), 3) for c_ in bounds[1]],
            "size": [round(float(c_), 3) for c_ in bounds[1] - bounds[0]], "center": [round(float(c_), 3) for c_ in center_w],
            "longAxis": "xyz"[int(np.argmax(bounds[1] - bounds[0]))], "units": "mm",
        },
        "legend": ({"quantity": legend_info["quantity"], "min": legend_info["min"] * 100, "max": legend_info["max"] * 100, "unit": "% of emitted flux per mm2", "scale": legend_info["scale"]} if legend_info else None),
        "mapping": {
            "frameCenterWorld": [round(float(c_), 4) for c_ in center_w],
            "principalPixel": [round(cx - scale * mid_u, 3), round(cy + scale * mid_v, 3)],
            "worldToPixel": "u=(P-C).right ; v=(P-C).up ; px = px0 + s*u ; py = py0 - s*v   with C=frameCenterWorld, px0,py0=principalPixel, s=orthoScale.pxPerMm",
            "pixelToWorld": "u=(px-px0)/s ; v=(py0-py)/s ; the point lies on the line P = C + u*right + v*up + t*direction (t = depth, any value). The surface seen at a pixel is the first hit along it; pass at=px,py to get it.",
            "frameCenterPixel": [round(cx, 3), round(cy, 3)],
        },
        "paint": paint, "state": values.get("state") if values else None,
        "partsShown": {"shown": int(show.sum()), "total": n_inst},
        "section": section or None,
        "rays": {"drawn": drawn_rays, "note": ray_note},
        "visibleParts": vis_parts[:60],
        "labelledParts": labelled,
        "highlight": ({"match": highlight, "visiblePixels": hl_pixels} if hl_inst.any() else None),
        "queries": queries,
        "triangles": int(len(sel_l)),
        "supersample": ss,
        "renderSeconds": round(time.perf_counter() - t_start, 3),
    }
    return out, info
