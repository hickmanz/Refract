"""LED models and emitters.

A library LED has one or more **channels** (die groups such as R, G, B or one white die). Each channel has a
luminous flux, a spectrum and an angular intensity pattern. A setup places LED instances on the CAD (an emitting
face of the LED body, or a free frame); a *state* then scales channel drive levels. Because light transport is
linear, every channel is traced once and states are linear combinations of the channel results.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..optical_mesh import triangle_normals_areas
from . import faceref, kernels, rayfile, spectral
from .scene import Scene, name_matches

THETA = np.radians(np.linspace(0.0, 180.0, 721))  # pattern grid, 0.25 degree


# -- pattern and spectrum tables ---------------------------------------------------------------------
def pattern_intensity(pattern: dict | None) -> np.ndarray:
    """Relative intensity I(theta) on THETA from a pattern description (axis-symmetric)."""
    if pattern is None:
        pattern = {"type": "lambertian", "exponent": 1.0}
    kind = pattern.get("type", "lambertian")
    if kind == "lambertian":
        m = float(pattern.get("exponent", 1.0))
        if m < 0:
            raise ValueError("pattern exponent must be >= 0")
        c = np.cos(THETA)
        return np.where(c > 0, c, 0.0) ** m
    if kind == "half_angle":  # cos^m with m from the half-intensity angle
        half = float(pattern.get("half_angle_deg", 60.0))
        if not 1.0 <= half < 89.0:
            raise ValueError("half angle must be between 1 and 89 degrees")
        m = np.log(0.5) / np.log(np.cos(np.radians(half)))
        c = np.cos(THETA)
        return np.where(c > 0, c, 0.0) ** m
    if kind == "table":
        ang = np.radians(np.asarray(pattern["angles"], dtype=np.float64))
        val = np.asarray(pattern["intensity"], dtype=np.float64)
        if len(ang) != len(val) or len(ang) < 2:
            raise ValueError("pattern table needs matching angles and intensity lists (at least 2 points)")
        order = np.argsort(ang)
        return np.clip(np.interp(THETA, ang[order], val[order], right=0.0), 0.0, None)
    raise ValueError(f"unknown pattern type {kind!r}")


def pattern_cdf(intensity: np.ndarray) -> np.ndarray:
    w = intensity * np.sin(THETA)
    cdf = np.concatenate([[0.0], np.cumsum(0.5 * (w[1:] + w[:-1]) * np.diff(THETA))])
    if cdf[-1] <= 0:
        raise ValueError("pattern has no intensity")
    return cdf / cdf[-1]


def spectrum_cdf(s: np.ndarray) -> np.ndarray:
    cdf = np.cumsum(s)
    return cdf / cdf[-1]


def validate_led(doc: dict) -> None:
    chans = doc.get("channels")
    if not chans:
        raise ValueError("an LED needs at least one channel")
    seen = set()
    for ch in chans:
        cid = str(ch.get("id", "")).strip()
        if not cid or "/" in cid or cid in seen:
            raise ValueError("channel ids must be unique, non-empty and contain no '/'")
        seen.add(cid)
        if float(ch.get("flux_lm", 0)) <= 0:
            raise ValueError(f"channel {cid}: luminous flux must be > 0")
        spectral.spectrum_on_grid(ch.get("spectrum"))
        pattern_cdf(pattern_intensity(ch.get("pattern")))
        src = ch.get("source")
        if src and src.get("type") == "rays":
            rayfile.weights_cdf(src.get("file"))
            shift = src.get("shift")
            if shift is not None and (len(shift) != 2 or not all(np.isfinite(float(v)) for v in shift)):
                raise ValueError(f"channel {cid}: the ray set shift must be two numbers (x, y in mm)")


def _ray_weights(rays: np.ndarray) -> np.ndarray:
    """Sampling CDF over the rays that leave the LED (forward hemisphere), weighted by flux."""
    w = np.where(rays[:, 5] > 1e-6, rays[:, 6].astype(np.float64), 0.0)
    if w.sum() <= 0:
        raise ValueError("The ray set has no rays pointing out of the LED (+z)")
    return np.cumsum(w) / w.sum()


# -- emitters --------------------------------------------------------------------------------------------
@dataclass
class ChannelSource:
    key: str  # "<led id>/<channel id>"
    led_id: str
    led_name: str
    channel_id: str
    channel_name: str
    flux_lm: float
    flux_w: float
    efficacy: float
    spec: np.ndarray  # normalised spectrum on the grid
    spec_cdf: np.ndarray
    pat_cdf: np.ndarray
    mode: int
    tri_v0: np.ndarray
    tri_e1: np.ndarray
    tri_e2: np.ndarray
    tri_cdf: np.ndarray
    rect_o: np.ndarray
    rect_u: np.ndarray
    rect_v: np.ndarray
    axis: np.ndarray
    ex: np.ndarray
    ey: np.ndarray
    start_body: int | None
    origin: np.ndarray = field(default_factory=lambda: np.zeros(3))
    rays: np.ndarray | None = None  # measured ray set (N x 8) when the channel has one
    rays_cdf: np.ndarray | None = None
    shift: tuple[float, float] = (0.0, 0.0)  # mm, taken off the ray x / y (recentres a ray set on its package)
    base_origin: np.ndarray | None = None  # the centre of the emitting face (``origin`` plus the placement nudge)


def _frame(axis: np.ndarray, up: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    if up is None or abs(float(np.dot(axis, up))) > 0.99:
        up = np.array([1.0, 0.0, 0.0]) if abs(axis[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    ex = np.cross(up, axis)
    ex /= np.linalg.norm(ex)
    ey = np.cross(axis, ex)
    return ex, ey


def _frame_x(axis: np.ndarray, xdir: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Right-handed frame (ex, ey) in the plane normal to ``axis`` with ex along ``xdir`` (None when xdir is along the axis)."""
    ex = xdir - float(np.dot(xdir, axis)) * axis
    n = float(np.linalg.norm(ex))
    if n < 1e-6:
        return None
    ex = ex / n
    return ex, np.cross(axis, ex)


_PREFER = np.array([0.5774, 0.5, 0.6446])  # picks one of several equal directions the same way every time


def _face_x_direction(verts: np.ndarray, tris: np.ndarray, area: np.ndarray, axis: np.ndarray) -> np.ndarray | None:
    """A direction in the plane of an emitting face to use as the LED's +X when nothing was picked: the long side of an
    elongated face, else the side direction of a rectangular outline (one of four, so rotations come in 90 degree steps).
    None for a face without such a direction (a round one)."""
    ex0, ey0 = _frame(axis, None)
    pts = verts[tris].reshape(-1, 3)
    # the second moment of the face area itself (exact for triangles, so it does not depend on how the face was cut)
    q = np.stack([verts[tris] @ ex0, verts[tris] @ ey0], axis=-1)  # (m, 3, 2)
    g = q.mean(axis=1)
    mu = (g * area[:, None]).sum(axis=0) / area.sum()
    own = np.einsum("m,mik,mil->kl", area / 12.0, q - g[:, None, :], q - g[:, None, :])
    off = np.einsum("m,mk,ml->kl", area, g - mu, g - mu)
    cov = (own + off) / area.sum()
    ev, evec = np.linalg.eigh(cov)
    if ev[1] > 1e-12 and np.sqrt(ev[1] / max(ev[0], 1e-12)) >= 1.1:
        c = evec[0, 1] * ex0 + evec[1, 1] * ey0
        return c if float(c @ _PREFER) >= 0 else -c
    # outline edges (the edges that belong to one triangle only), welded by position
    scale = max(float(np.ptp(pts, axis=0).max()), 1e-9)
    keys = np.round((pts - pts.min(axis=0)) / scale * 1e6).astype(np.int64)
    _, inv = np.unique(keys, axis=0, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    pos = np.zeros((int(inv.max()) + 1, 3))
    pos[inv] = pts
    t = inv.reshape(-1, 3)
    edges = np.sort(np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]), axis=1)
    uniq, counts = np.unique(edges, axis=0, return_counts=True)
    bnd = uniq[counts == 1]
    if len(bnd) < 3:
        return None
    d = pos[bnd[:, 1]] - pos[bnd[:, 0]]
    da, db = d @ ex0, d @ ey0
    ln = np.hypot(da, db)
    if ln.sum() <= 1e-12:
        return None
    z4 = (ln * np.exp(4j * np.arctan2(db, da))).sum() / ln.sum()
    if abs(z4) < 0.5:
        return None
    th = np.angle(z4) / 4.0
    cands = [np.cos(th + k * np.pi / 2) * ex0 + np.sin(th + k * np.pi / 2) * ey0 for k in range(4)]
    return max(cands, key=lambda c: float(c @ _PREFER))


def led_placements(setup: dict, opt_doc: dict, scene: Scene, opt: dict[str, np.ndarray], library: dict) -> list[dict]:
    """Resolve every LED placement of a setup to a concrete instance: [{led, doc, inst, body, tris/frame...}]."""
    out = []
    insts = opt_doc["instances"]
    for led in setup.get("leds", []):
        if led.get("enabled", True) is False:
            continue
        model = library["leds"].get(led.get("model"))
        if model is None:
            raise ValueError(f"LED {led.get('name', led.get('id'))!r}: model {led.get('model')!r} is not in the library")
        place = led.get("placement") or {}
        entry = {"led": led, "model": model, "inst": None, "tris": None, "frame": None, "start_body": None}
        if place.get("type", "face") == "face":
            matched = [i for i in insts if name_matches(place.get("part", ""), i)]
            if len(matched) != 1:
                raise ValueError(
                    f"LED {led.get('name', led.get('id'))!r}: part pattern {place.get('part')!r} matches {len(matched)} parts (it must match exactly one)"
                )
            inst = matched[0]
            if inst["ordinal"] not in scene.instance_to_body:
                raise ValueError(f"LED {led.get('name', led.get('id'))!r}: its part is disabled in the setup")
            t0, tn = inst["triOffset"], inst["triCount"]
            fidx = faceref.resolve_face(opt, inst, int(place["face"]), place.get("sig"), scene.diag, faceref.led_label(led), scene.warnings)
            sel = np.nonzero(opt["tri_face"][t0 : t0 + tn] == fidx)[0] + t0 if fidx is not None else np.zeros(0, dtype=int)
            if len(sel) == 0:
                raise ValueError(f"LED {led.get('name', led.get('id'))!r}: face {place.get('face')} does not exist on {inst['path']}")
            entry["inst"], entry["tris"] = inst, sel
            scene.resolved.setdefault("leds", {})[str(led.get("id", led.get("name")))] = {"instance": inst["id"], "face": int(fidx)}
            ref = place.get("orient_ref")
            if ref and ref.get("part"):  # a side face of the LED body: its outward normal is the LED's +X
                rm = [i for i in insts if name_matches(ref.get("part", ""), i)]
                label = faceref.led_label(led)
                rf = None
                if len(rm) == 1:
                    rf = faceref.resolve_face(opt, rm[0], ref.get("face"), ref.get("sig"), scene.diag, f"{label} (orientation face)", scene.warnings)
                if rf is None:
                    scene.warnings.append(f"{label}: the face that sets its orientation was not found; the LED's X direction is taken from its emitting face instead.")
                else:
                    entry["ref_normal"] = np.asarray(faceref.instance_face_sigs(opt, rm[0])[rf]["normal"], dtype=np.float64)
        elif place["type"] == "frame":
            entry["frame"] = place
        else:
            raise ValueError(f"unknown placement type {place['type']!r}")
        sb = place.get("start_body")
        if sb:
            m = [i for i in insts if name_matches(sb, i) and i["ordinal"] in scene.instance_to_body]
            if len(m) != 1:
                raise ValueError(f"LED {led.get('name', led.get('id'))!r}: start part {sb!r} must match exactly one enabled part")
            entry["start_body"] = scene.instance_to_body[m[0]["ordinal"]]
        out.append(entry)
    return out


def build_channel_sources(setup: dict, opt_doc: dict, scene: Scene, opt: dict[str, np.ndarray], library: dict) -> list[ChannelSource]:
    placements = led_placements(setup, opt_doc, scene, opt, library)
    sources: list[ChannelSource] = []
    ids = set()
    for pl in placements:
        led, model = pl["led"], pl["model"]
        lid = str(led.get("id") or led.get("name"))
        if lid in ids:
            raise ValueError(f"duplicate LED id {lid!r}")
        ids.add(lid)
        flip = bool(led.get("placement", {}).get("flip", False))
        has_rays = any((c.get("source") or {}).get("type") == "rays" for c in model["channels"])
        mode = 0
        dummy3 = np.zeros((1, 3))
        tri_v0 = tri_e1 = tri_e2 = dummy3
        tri_cdf = np.ones(1)
        rect_o = rect_u = rect_v = np.zeros(3)
        if pl["tris"] is not None:
            tris = opt["tris"][pl["tris"]]
            v = opt["verts"].astype(np.float64)
            nrm, area = triangle_normals_areas(v, tris)
            tri_v0, tri_e1, tri_e2 = v[tris[:, 0]], v[tris[:, 1]] - v[tris[:, 0]], v[tris[:, 2]] - v[tris[:, 0]]
            tri_cdf = np.cumsum(area) / area.sum()
            axis = (nrm * area[:, None]).sum(axis=0)
            axis /= np.linalg.norm(axis)
            origin = (v[tris].mean(axis=1) * area[:, None]).sum(axis=0) / area.sum()
            up = None
            xdir = pl.get("ref_normal")
            if xdir is None and has_rays:
                xdir = _face_x_direction(v, tris, area, axis)
        else:
            xdir = None
            fr = pl["frame"]
            origin = np.asarray(fr["origin"], dtype=np.float64)
            axis = np.asarray(fr["axis"], dtype=np.float64)
            axis = axis / np.linalg.norm(axis)
            up = np.asarray(fr["up"], dtype=np.float64) if fr.get("up") is not None else None
            shape = (model.get("emitter") or {}).get("shape", "rect")
            size = fr.get("size") or (model.get("emitter") or {}).get("size", [1.0, 1.0])
            ex0, ey0 = _frame(axis, up)
            rect_o, rect_u, rect_v = origin, ex0 * float(size[0]), ey0 * float(size[1])
            mode = 2 if shape in ("disc", "ellipse") else 1
        fx = _frame_x(axis, np.asarray(xdir, dtype=np.float64)) if (has_rays and xdir is not None) else None
        if fx is not None:  # a defined +X: flip turns the LED over about X (+X stays, the axis and +Y reverse)
            ex, ey = fx
            if flip:
                axis, ey = -axis, -ey
        else:
            if flip:
                axis = -axis
            ex, ey = _frame(axis, up)
        rot = np.radians(float(led.get("placement", {}).get("rotation_deg", 0.0)))
        if rot:
            ex, ey = np.cos(rot) * ex + np.sin(rot) * ey, -np.sin(rot) * ex + np.cos(rot) * ey
        base_origin = origin
        off = led.get("placement", {}).get("offset_mm")
        if off and (float(off[0]) or float(off[1])):  # a nudge along the LED's own x / y
            origin = origin + float(off[0]) * ex + float(off[1]) * ey
        scale = float(led.get("scale", 1.0))
        for ch in model["channels"]:
            spec = spectral.spectrum_on_grid(ch.get("spectrum"))
            eff = spectral.luminous_efficacy(spec)
            flux_lm = float(ch["flux_lm"]) * scale
            rays = rays_cdf = None
            shift = (0.0, 0.0)
            if (ch.get("source") or {}).get("type") == "rays":
                rays = rayfile.load(ch["source"]["file"])
                rays_cdf = rayfile.weights_cdf(ch["source"]["file"])
                sh = ch["source"].get("shift")
                if sh:
                    shift = (float(sh[0]), float(sh[1]))
                if np.isfinite(rays[:, 7]).all():
                    spec = spectral.spectrum_on_grid(ch["source"].get("spectrum") or ch.get("spectrum"))
                    eff = spectral.luminous_efficacy(spec)
            sources.append(
                ChannelSource(
                    key=f"{lid}/{ch['id']}",
                    led_id=lid,
                    led_name=str(led.get("name", lid)),
                    channel_id=str(ch["id"]),
                    channel_name=str(ch.get("name", ch["id"])),
                    flux_lm=flux_lm,
                    flux_w=flux_lm / eff,
                    efficacy=eff,
                    spec=spec,
                    spec_cdf=spectrum_cdf(spec),
                    pat_cdf=pattern_cdf(pattern_intensity(ch.get("pattern"))),
                    mode=mode,
                    tri_v0=np.ascontiguousarray(tri_v0),
                    tri_e1=np.ascontiguousarray(tri_e1),
                    tri_e2=np.ascontiguousarray(tri_e2),
                    tri_cdf=tri_cdf,
                    rect_o=rect_o,
                    rect_u=rect_u,
                    rect_v=rect_v,
                    axis=axis,
                    ex=ex,
                    ey=ey,
                    start_body=pl["start_body"],
                    origin=origin,
                    rays=rays,
                    rays_cdf=rays_cdf,
                    shift=shift,
                    base_origin=base_origin,
                )
            )
    if not sources:
        raise ValueError("The setup has no LEDs. Add at least one LED and place it on a part.")
    return sources


def emitter_extent(src: ChannelSource) -> list[float]:
    """Width and height (mm) of the emitting area along the LED's ``ex`` / ``ey`` axes, for drawing the LED marker."""
    if src.mode == 0:
        pts = np.concatenate([src.tri_v0, src.tri_v0 + src.tri_e1, src.tri_v0 + src.tri_e2], axis=0) - (src.base_origin if src.base_origin is not None else src.origin)
        a, b = pts @ src.ex, pts @ src.ey
        return [float(a.max() - a.min()), float(b.max() - b.min())]
    return [float(np.linalg.norm(src.rect_u)), float(np.linalg.norm(src.rect_v))]


def source_marker(src: ChannelSource, source_doc: dict | None) -> dict | None:
    """Where the bright spot and the footprint of a measured ray set lie in the model (after shift, rotation, flip and
    nudge), for the 3D marker: ``{spot, footprint: {center, half}}`` or None for a channel without a ray set."""
    if src.rays is None or not source_doc:
        return None
    sx, sy = src.shift

    def at(p) -> list[float]:
        return (src.origin + (float(p[0]) - sx) * src.ex + (float(p[1]) - sy) * src.ey).tolist()

    out: dict = {}
    if source_doc.get("spot"):
        out["spot"] = at(source_doc["spot"])
    fp = source_doc.get("footprint")
    if fp:
        out["footprint"] = {"center": at(fp["center"]), "half": [float(fp["half"][0]), float(fp["half"][1])]}
    return out or None


def _ray_uniform(seed: int, ids: np.ndarray) -> np.ndarray:
    """One uniform number in [0, 1) per ray id (splitmix64 of seed and id; independent of how the rays are batched)."""
    with np.errstate(over="ignore"):
        z = (np.uint64(int(seed) & 0xFFFFFFFFFFFFFFFF) * np.uint64(0xD6E8FEB86659FD93)) ^ (ids.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15) + np.uint64(7))
        z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        z = z ^ (z >> np.uint64(31))
    return (z >> np.uint64(11)).astype(np.float64) * 1.1102230246251565e-16


def emit(src: ChannelSource, n: int, seed: int, first_id: int, eps: float):
    """Rays first_id .. first_id + n - 1 of the channel's stream."""
    return emit_ids(src, np.arange(first_id, first_id + n, dtype=np.int64), seed, eps)


def emit_ids(src: ChannelSource, ids: np.ndarray, seed: int, eps: float):
    """The rays with the given numbers (ray k is always the same ray, whichever batch it is traced in)."""
    ids = np.ascontiguousarray(ids, dtype=np.int64)
    n = len(ids)
    o = np.empty((n, 3))
    d = np.empty((n, 3))
    lam = np.empty(n)
    rng = np.empty(n, dtype=np.uint64)
    kernels.emit_kernel(
        n, int(seed), ids,
        src.mode, src.tri_v0, src.tri_e1, src.tri_e2, src.tri_cdf, src.rect_o, src.rect_u, src.rect_v,
        src.axis, src.ex, src.ey, eps,
        THETA, src.pat_cdf, src.spec_cdf,
        o, d, lam, rng,
    )
    if src.rays is not None:
        idx = np.minimum(np.searchsorted(src.rays_cdf, _ray_uniform(seed, ids)), len(src.rays) - 1)
        s = src.rays[idx].astype(np.float64)
        sx, sy = src.shift
        o[:] = src.origin + (s[:, 0:1] - sx) * src.ex + (s[:, 1:2] - sy) * src.ey + s[:, 2:3] * src.axis + src.axis * eps
        d[:] = s[:, 3:4] * src.ex + s[:, 4:5] * src.ey + s[:, 5:6] * src.axis
        has = np.isfinite(s[:, 7])
        if has.any():  # a ray with a wavelength keeps it, the others take one from the LED spectrum
            lam[has] = np.clip(s[has, 7], spectral.LAM0, spectral.LAM0 + spectral.DLAM * (spectral.NL - 1))
    return o, d, lam, rng


# -- states ------------------------------------------------------------------------------------------------
def resolve_state_drive(state: dict, sources: list[ChannelSource]) -> dict[str, float]:
    """Drive level per channel key for one state. Keys of ``state['drive']`` are ``led/channel`` with ``*`` wildcards."""
    drive = state.get("drive") or {}
    out: dict[str, float] = {}
    for s in sources:
        best = None
        for pat, val in drive.items():
            led_p, _, ch_p = pat.partition("/")
            if not ch_p:
                ch_p = "*"
            ok_led = led_p in ("*", s.led_id)
            ok_ch = ch_p in ("*", s.channel_id)
            if ok_led and ok_ch:
                spec = (led_p != "*") * 2 + (ch_p != "*")
                if best is None or spec >= best[0]:
                    best = (spec, float(val))
        out[s.key] = best[1] if best else 0.0
    return out
