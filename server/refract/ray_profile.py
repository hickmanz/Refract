"""Where along the design does the light go: a spatial profile of a run, from a sample of exactly replayed rays.

A weighted sample of the rays of a run is traced again (the run's own solver, seed and ray numbers: the paths are the ones of
the run) and every event of every path is binned along one axis of the model: where the light enters the light pipe, where it
leaves the pipe through a side wall, where it crosses the exit surface and where, and in which body, it is absorbed.

What the replay output supports (no kernel change)
--------------------------------------------------
Per vertex: the position, the CAD face that was hit (-> body through ``scene.gface_body``), the event and the weight the ray
carries after the event. The medium a ray is in is not recorded, so it is rebuilt from the events: a dielectric transmission
(``EV_TRANS``) toggles the body that owns the face (a closed transparent body is entered or left), reflections do not. A
consuming exit surface (``EV_EXIT`` on a detector of kind exit) is a reflection that tallies the transmitted part, so the
crossing flux is the weight lost at the vertex. A pass-through exit surface decides stochastically; the side the ray went to is
read from the face normal (one extra ray cast for these rare vertices).

Absorption is the weight a ray loses between two vertices: at a medium event (scatter, transmission, Fresnel / TIR reflection)
it is volume absorption of the medium the ray was in; at an opaque hit (diffuse / specular / absorbed) it is surface absorption
of the body that was hit (volume loss on that last piece is folded in); the weight of an ``EV_ABS`` vertex is zero afterwards.

Not derivable: the split of a consuming exit's loss between its Fresnel transmission and the volume absorption on the last
straight piece; the absorbing body of a path that was cut at the replay point cap (the flux left at the cut is reported
instead); the exact point of a volume absorption along a straight piece (spread evenly along it).
"""

from __future__ import annotations

import numpy as np

from .engine import kernels
from .engine.replay import replay_arrays

CHUNK = 2500
MAX_POINTS = 512
SD = int(kernels.SD)
SUB = 8  # a volume absorption on a straight piece is spread evenly over this many points of it
NFIRST = 4  # distinct bodies remembered per ray, in the order they were first hit
TOP_BODIES = 8
TOP_AT = 5

_SURFACE_EVENTS = (kernels.EV_TRANS, kernels.EV_FRES, kernels.EV_TIR, kernels.EV_EXIT, kernels.EV_SPEC, kernels.EV_DIFF, kernels.EV_ABS)


def _det_tables(scene) -> tuple[np.ndarray, np.ndarray]:
    """Per CAD face: the detector it belongs to (-1 none); per detector: its kind (0 exit, 1 receiver, 2 pass-through exit)."""
    ngf = len(scene.gface_body)
    det_of = np.full(ngf, -1, dtype=np.int32)
    for k, d in enumerate(scene.detectors):
        det_of[np.unique(scene.tri_gface[d.tri_ids]).astype(np.int64)] = k
    kind = np.asarray(scene.det_kind, dtype=np.int32) if len(scene.detectors) else np.zeros(1, dtype=np.int32)
    return det_of, kind


class _Acc:
    """Collects the events of the chunks as column lists."""

    def __init__(self, names):
        self.cols = {n: [] for n in names}

    def add(self, **kw):
        for k, v in kw.items():
            self.cols[k].append(np.asarray(v))

    def done(self, dtypes: dict) -> dict:
        out = {}
        for k, parts in self.cols.items():
            dt = dtypes.get(k, np.float32)
            out[k] = np.concatenate(parts).astype(dt) if parts else np.zeros((0,) + ((3,) if k in ("p0", "p1", "pos") else ()), dtype=dt)
        return out


def _process_chunk(scene, src, buf, pn, aux, scale, ray0, det_of, det_kind, ab, cr, med_len, rays_acc, ch, rid):
    """Walk the replayed paths of one chunk (vectorised over the rays, one vertex index at a time) and collect the events."""
    m, P = buf.shape[0], buf.shape[1]
    gf = aux[:, :, 0].astype(np.int64)
    ev = aux[:, :, 1].astype(np.int64)
    w = aux[:, :, 2]
    gbody = np.asarray(scene.gface_body, dtype=np.int64)
    ngf = len(gbody)
    sb = src.start_body
    stack = np.full((m, SD), -1, dtype=np.int64)
    depth = np.zeros(m, dtype=np.int64)
    if sb is not None:
        stack[:, 0] = sb
        depth[:] = 1
    refl = np.zeros(m, dtype=np.int32)
    first = np.full((m, NFIRST), -1, dtype=np.int32)
    ray_ids = ray0 + np.arange(m)
    sc = float(scale)

    if sb is not None:  # the ray starts inside this body: it "enters" it at the source
        cr.add(ray=ray_ids, k=np.zeros(m), pos=buf[:, 0], flux=np.full(m, sc), body=np.full(m, int(sb)), enter=np.ones(m), det=np.full(m, -1))

    for k in range(1, P):
        act = np.nonzero(k < pn)[0]
        if not len(act):
            break
        e, g = ev[act, k], gf[act, k]
        wp, wk = w[act, k - 1].astype(np.float64), w[act, k].astype(np.float64)
        p0, p1 = buf[act, k - 1], buf[act, k]
        dep = depth[act]
        top = np.where(dep > 0, stack[act, np.clip(dep - 1, 0, SD - 1)], -1)
        seg = np.linalg.norm(p1 - p0, axis=1)
        inm = top >= 0
        if inm.any():
            np.add.at(med_len, top[inm], wp[inm] * seg[inm] * sc)
        gcl = np.clip(g, 0, ngf - 1)
        hit_ok = (g >= 0) & np.isin(e, _SURFACE_EVENTS)
        hb = np.where(hit_ok, gbody[gcl], -1)
        det = np.where(hit_ok, det_of[gcl], -1)
        dk = np.where(det >= 0, det_kind[np.clip(det, 0, len(det_kind) - 1)], -1)

        is_exit = e == kernels.EV_EXIT
        forced = is_exit & (dk == 0)
        thru = is_exit & (dk == 2)
        rcv_like = is_exit & ~forced & ~thru  # a receiver hit (opaque finish) or an exit with no known detector
        trans = e == kernels.EV_TRANS

        # side a pass-through exit sent the ray to: read from the face normal (a ray cast of the incoming piece)
        thru_out = np.zeros(len(act), dtype=bool)
        ti = np.nonzero(thru & (k + 1 < pn[act]))[0]
        if len(ti):
            d_in = p1[ti] - p0[ti]
            ln = np.linalg.norm(d_in, axis=1)
            good = ln > 1e-9
            d_in = d_in / np.where(good, ln, 1.0)[:, None]
            back = np.minimum(0.5 * ln, max(50.0 * float(scene.eps), 1e-3))
            org = (p1[ti] - d_in * back[:, None]).astype(np.float32)
            prim, _ = scene.intersect(org, d_in.astype(np.float32))
            d_out = buf[act[ti], k + 1] - p1[ti]
            lo = np.linalg.norm(d_out, axis=1)
            d_out = d_out / np.where(lo > 1e-12, lo, 1.0)[:, None]
            n = np.asarray(scene.tri_n)[np.clip(prim, 0, None)]
            same = np.sign(np.einsum("ij,ij->i", d_in, n)) == np.sign(np.einsum("ij,ij->i", d_out, n))
            thru_out[ti] = same & good & (prim >= 0) & (lo > 1e-12)
        toggle = trans | thru_out

        # --- membership change: entering / leaving a closed transparent body -------------------------------------
        ti2 = np.nonzero(toggle & (hb >= 0))[0]
        entering_arr = np.zeros(len(act), dtype=bool)
        if len(ti2):
            rows = act[ti2]
            inside = (stack[rows] == hb[ti2][:, None]).any(axis=1)
            entering_arr[ti2] = ~inside
            # leave: remove the body from the stack, entering: push it
            for j in np.nonzero(inside)[0]:
                r = rows[j]
                pos = int(np.argmax(stack[r] == hb[ti2][j]))
                stack[r, pos:SD - 1] = stack[r, pos + 1:SD]
                stack[r, SD - 1] = -1
                depth[r] -= 1
            ent = np.nonzero(~inside & (depth[rows] < SD))[0]
            if len(ent):
                stack[rows[ent], depth[rows[ent]]] = hb[ti2][ent]
                depth[rows[ent]] += 1
        # crossing events: transmissions through a face (flux = weight), consuming exits (flux = weight lost at the vertex)
        cross = (toggle & (hb >= 0)) | forced
        ci = np.nonzero(cross)[0]
        if len(ci):
            flux = np.where(forced[ci], np.maximum(wp[ci] - wk[ci], 0.0), wk[ci]) * sc
            cr.add(ray=ray_ids[act[ci]], k=np.full(len(ci), k), pos=p1[ci], flux=flux, body=hb[ci], enter=entering_arr[ci] & ~forced[ci],
                   det=np.where((dk[ci] == 0) | (dk[ci] == 2), det[ci], -1))

        # --- absorption: weight lost between the previous vertex and this one -------------------------------------
        drop = np.maximum(wp - wk, 0.0) * sc
        surf = (e == kernels.EV_ABS) | (e == kernels.EV_DIFF) | (e == kernels.EV_SPEC) | rcv_like
        fl = np.where(e == kernels.EV_ABS, wp * sc, drop)
        vol = ((e == kernels.EV_SCAT) | trans | (e == kernels.EV_FRES) | (e == kernels.EV_TIR) | thru) & inm
        si = np.nonzero(surf & (hb >= 0) & (fl > 0))[0]
        if len(si):
            ab.add(ray=ray_ids[act[si]], p0=p1[si], p1=p1[si], flux=fl[si], body=hb[si], vol=np.zeros(len(si)), refl=refl[act[si]])
        vi = np.nonzero(vol & (drop > 0))[0]
        if len(vi):
            ab.add(ray=ray_ids[act[vi]], p0=p0[vi], p1=p1[vi], flux=drop[vi], body=top[vi], vol=np.ones(len(vi)), refl=refl[act[vi]])

        # --- bookkeeping after the vertex -------------------------------------------------------------------------
        is_refl = (e == kernels.EV_TIR) | (e == kernels.EV_FRES) | (e == kernels.EV_SPEC) | (e == kernels.EV_DIFF) | forced | (thru & ~thru_out)
        refl[act[is_refl]] += 1
        sh = np.nonzero(hb >= 0)[0]
        if len(sh):
            rows, b = act[sh], hb[sh]
            have = (first[rows] == b[:, None]).any(axis=1)
            cnt = (first[rows] >= 0).sum(axis=1)
            add = np.nonzero(~have & (cnt < NFIRST))[0]
            first[rows[add], cnt[add]] = b[add]

    last = np.clip(pn - 1, 0, P - 1)
    last_ev = ev[np.arange(m), last]
    trunc = (pn >= P) & (last_ev != kernels.EV_ABS) & (last_ev != kernels.EV_END)
    rays_acc.add(ray=ray_ids, first=first, trunc=trunc, left=np.where(trunc, w[np.arange(m), last] * sc, 0.0), scale=np.full(m, sc), ch=np.full(m, ch), rid=rid)


def build_events(ra, scene, srcs, state: str, count: int, seed: int, max_points: int = MAX_POINTS) -> dict:
    """Replay a flux-weighted sample of the rays of a state and collect the events (see the module text). Cached by the route."""
    wch = np.asarray(ra._wch(state), dtype=np.float64)
    flux_w = max(ra._flux_w(state), 1e-30)
    n_rays = int(ra.meta["nRays"])
    chans = ra.meta["channels"]
    rng = np.random.default_rng(seed)
    total_w = float(wch.sum())
    det_of, det_kind = _det_tables(scene)
    ab = _Acc(("ray", "p0", "p1", "flux", "body", "vol", "refl"))
    cr = _Acc(("ray", "k", "pos", "flux", "body", "enter", "det"))
    rays = _Acc(("ray", "first", "trunc", "left", "scale", "ch", "rid"))
    med_len = np.zeros(len(scene.bodies))
    used = 0
    sampled_flux = 0.0
    start_bodies: set[int] = set()
    if total_w > 0:
        for ci, meta in enumerate(chans):
            if wch[ci] <= 0:
                continue
            n_c = min(int(max(1, round(count * wch[ci] / total_w))), n_rays)
            ids = np.sort(rng.choice(n_rays, size=n_c, replace=False)) if n_c < n_rays else np.arange(n_rays)
            scale = wch[ci] * (n_rays / n_c) / flux_w  # one sampled ray stands for n_rays/n_c rays of this channel
            sampled_flux += wch[ci] * n_c / flux_w  # (wch: W per emitted ray)
            src = srcs[meta["key"]]
            if src.start_body is not None:
                start_bodies.add(int(src.start_body))
            for a in range(0, n_c, CHUNK):
                _, buf, pn, aux = replay_arrays(scene, src, meta["seed"], ids[a:a + CHUNK], ra.meta["rrThreshold"], ra.meta["maxBounces"], max_points, ra.meta.get("solver", "cpu"))
                _process_chunk(scene, src, buf, pn, aux, scale, used, det_of, det_kind, ab, cr, med_len, rays, ci, ids[a:a + CHUNK])
                used += len(buf)
    dt = {"ray": np.int64, "body": np.int32, "refl": np.int32, "k": np.int32, "det": np.int32, "vol": np.int8, "enter": np.int8, "first": np.int32, "trunc": np.int8, "scale": np.float64, "ch": np.int32, "rid": np.int64, "flux": np.float64}
    out = {"abs": ab.done(dt), "cross": cr.done(dt), "rays": rays.done(dt), "medLen": med_len, "nRays": used, "sampledFlux": float(sampled_flux),
           "startBodies": sorted(start_bodies), "maxPoints": max_points}
    # the outcome the ray log recorded for the cut paths (body unknown): what share of the unresolved flux ends absorbed / exits / escapes
    out["truncOutcome"] = _trunc_outcomes(ra, out["rays"])
    return out


def _trunc_outcomes(ra, R: dict) -> dict | None:
    """Flux still carried at the cut, by the outcome the ray log recorded for those rays (the absorbing body is not in the log)."""
    from .analysis import OUTCOMES

    trunc = R["trunc"].astype(bool)
    if not trunc.any() or "end_rid" not in ra._z.files:
        return None
    key = ra.arr("end_ch").astype(np.int64) * (1 << 40) + ra.arr("end_rid").astype(np.int64)
    o = np.argsort(key)
    skey, sout = key[o], ra.arr("end_out")[o]
    want = R["ch"][trunc].astype(np.int64) * (1 << 40) + R["rid"][trunc].astype(np.int64)
    pos = np.clip(np.searchsorted(skey, want), 0, len(skey) - 1)
    found = skey[pos] == want
    out = sout[pos]
    left = R["left"][trunc]
    res = {"unknown": float(left[~found].sum())}
    seen = np.zeros(len(left), dtype=bool)
    for name in ("absorbed", "escaped", "lost"):
        sel = found & np.isin(out, OUTCOMES[name])
        res[name] = float(left[sel].sum())
        seen |= sel
    res["other"] = float(left[found & ~seen].sum())
    return res


def pick_pipe(scene, ev: dict, path: str | None = None) -> int | None:
    """The light pipe: the named body, else the transparent body that carries the most flux x length."""
    if path:
        for b in scene.bodies:
            if b["path"] == path or b["name"] == path:
                return int(b["index"])
        raise KeyError(f"No body with the path {path!r}")
    cand = [int(b["index"]) for b in scene.bodies if b.get("transparent")]
    if not cand:
        return None
    ml = ev["medLen"]
    best = max(cand, key=lambda i: ml[i])
    if ml[best] > 0:
        return best
    return max(cand, key=lambda i: _aabb_volume(scene, i))


def _body_pts(scene, body: int) -> np.ndarray:
    tris = np.nonzero(np.asarray(scene.tri_body) == body)[0]
    if not len(tris):
        return np.zeros((0, 3))
    return np.asarray(scene.V, dtype=np.float64)[np.asarray(scene.T)[tris].reshape(-1)]


def _aabb_volume(scene, body: int) -> float:
    p = _body_pts(scene, body)
    return float(np.prod(p.max(axis=0) - p.min(axis=0))) if len(p) else 0.0


def _wquant(x: np.ndarray, w: np.ndarray, q: float) -> float:
    o = np.argsort(x)
    cw = np.cumsum(w[o])
    if cw[-1] <= 0:
        return float(np.median(x))
    return float(x[o][min(np.searchsorted(cw, q * cw[-1]), len(x) - 1)])


def _r(x: float, n: int = 5) -> float:
    return float(round(float(x), n))


def profile(scene, ev: dict, axis: str = "auto", bins: int = 12, pipe: str | None = None) -> dict:
    """The profile along an axis. Fractions are of the flux the LEDs emit."""
    bins = int(np.clip(bins, 2, 200))
    notes: list[str] = []
    pipe_i = pick_pipe(scene, ev, pipe)
    if pipe_i is not None:
        pts = _body_pts(scene, pipe_i)
        what = "the light pipe " + str(scene.bodies[pipe_i]["name"])
    else:
        pts = np.asarray(scene.V, dtype=np.float64)
        what = "the assembly"
        notes.append("The run has no transparent body, so there is no light pipe: the range is the assembly and the entering / leaving-the-pipe columns are zero.")
    lo_v, hi_v = pts.min(axis=0), pts.max(axis=0)
    if axis in ("x", "y", "z"):
        ax = "xyz".index(axis)
    else:
        ax = int(np.argmax(hi_v - lo_v))
    lo, hi = float(lo_v[ax]), float(hi_v[ax])
    if hi - lo < 1e-9:
        hi = lo + 1.0
    notes.append(f"Axis {'xyz'[ax]} ({'chosen: longest side of ' + what if axis not in ('x', 'y', 'z') else 'asked for'}); bins cover {what}, {lo:.2f} to {hi:.2f} mm.")
    width = (hi - lo) / bins

    def bin_of(x: np.ndarray) -> np.ndarray:  # -1 below the range, bins above it
        return np.clip(np.floor((x - lo) / width).astype(np.int64), -1, bins)

    nb = len(scene.bodies)

    # ---- absorption events (volume pieces spread over SUB points) --------------------------------------------
    A = ev["abs"]
    if len(A["flux"]):
        t = (np.arange(SUB) + 0.5) / SUB
        vol = A["vol"].astype(bool)
        reps = np.where(vol, SUB, 1)
        idx = np.repeat(np.arange(len(A["flux"])), reps)
        x0, x1 = A["p0"][:, ax].astype(np.float64), A["p1"][:, ax].astype(np.float64)
        frac_t = np.where(vol[idx], t[(np.arange(len(idx)) - np.repeat(np.cumsum(reps) - reps, reps)) % SUB], 0.0)
        xs = x0[idx] + (x1[idx] - x0[idx]) * frac_t
        fs = A["flux"][idx] / reps[idx]
        bs = A["body"][idx].astype(np.int64)
        ib = bin_of(xs)
    else:
        xs = fs = np.zeros(0)
        bs = ib = np.zeros(0, dtype=np.int64)
        idx = np.zeros(0, dtype=np.int64)
    mat = np.zeros((nb, bins + 2))
    np.add.at(mat, (bs, ib + 1), fs)  # column 0 below the range, 1..bins the bins, bins+1 above
    abs_total = float(A["flux"].sum()) if len(A["flux"]) else 0.0

    # ---- crossing events -------------------------------------------------------------------------------------
    C = ev["cross"]
    ent_b = np.zeros(bins + 2)
    leave_b = np.zeros(bins + 2)
    exit_b = np.zeros(bins + 2)
    entered_total = leave_total = exit_total = 0.0
    if len(C["flux"]):
        cx = C["pos"][:, ax].astype(np.float64)
        cb = bin_of(cx)
        is_exit = (C["det"] >= 0) & (C["enter"] == 0)
        np.add.at(exit_b, cb[is_exit] + 1, C["flux"][is_exit])
        exit_total = float(C["flux"][is_exit].sum())
        if pipe_i is not None:
            pe = (C["body"] == pipe_i) & (C["enter"] == 1)
            if pe.any():  # the first entry of every ray
                ii = np.nonzero(pe)[0]
                o = np.lexsort((C["k"][ii], C["ray"][ii]))
                ii = ii[o]
                _, first_i = np.unique(C["ray"][ii], return_index=True)
                ii = ii[first_i]
                np.add.at(ent_b, cb[ii] + 1, C["flux"][ii])
                entered_total = float(C["flux"][ii].sum())
            lv = (C["body"] == pipe_i) & (C["enter"] == 0) & (C["det"] < 0)
            np.add.at(leave_b, cb[lv] + 1, C["flux"][lv])
            leave_total = float(C["flux"][lv].sum())

    bins_out = []
    for j in range(bins):
        col = mat[:, j + 1]
        order = np.argsort(-col)[:TOP_AT]
        bins_out.append(
            {
                "from": _r(lo + j * width, 3), "to": _r(lo + (j + 1) * width, 3),
                "emitted": _r(ent_b[j + 1]), "leavesPipe": _r(leave_b[j + 1]), "exits": _r(exit_b[j + 1]),
                "absorbedAt": [{"path": scene.bodies[i]["path"], "name": scene.bodies[i]["name"], "fraction": _r(col[i])} for i in order if col[i] > 1e-6],
                "absorbedTotal": _r(col.sum()),
            }
        )

    # ---- per body --------------------------------------------------------------------------------------------
    by_body = []
    tot_b = mat.sum(axis=1)
    for i in np.argsort(-tot_b)[:TOP_BODIES]:
        if tot_b[i] <= 1e-7:
            continue
        sel = bs == i
        x, f = xs[sel], fs[sel]
        evs = np.nonzero(A["body"] == i)[0]
        mb = float(np.average(A["refl"][evs], weights=A["flux"][evs])) if len(evs) else 0.0
        vol_share = float(A["flux"][evs][A["vol"][evs] == 1].sum() / max(A["flux"][evs].sum(), 1e-30)) if len(evs) else 0.0
        by_body.append(
            {
                "path": scene.bodies[i]["path"], "name": scene.bodies[i]["name"], "absorbed": _r(tot_b[i]),
                "positionMean": _r(float(np.average(x, weights=f)), 3), "positionP10": _r(_wquant(x, f, 0.1), 3), "positionP90": _r(_wquant(x, f, 0.9), 3),
                "byRegion": [_r(v) for v in mat[i, 1:bins + 1]], "volumeShare": _r(vol_share, 4),
                "meanBouncesBeforeAbsorption": _r(mb, 2),
            }
        )

    # ---- first contact -----------------------------------------------------------------------------------------
    R = ev["rays"]
    first_out = None
    if len(A["flux"]):
        skip = set(ev["startBodies"]) | ({pipe_i} if pipe_i is not None else set())
        fb = R["first"]  # (rays, NFIRST) bodies in the order they were first hit
        keep = ~np.isin(fb, list(skip)) & (fb >= 0)
        has = keep.any(axis=1)
        pos0 = np.argmax(keep, axis=1)
        fc = np.where(has, fb[np.arange(len(fb)), pos0], -1)  # -1: nothing but the pipe / the LED before the absorption
        ray_abs = np.bincount(A["ray"], weights=A["flux"], minlength=len(fc))
        share = {}
        tot = max(float(ray_abs.sum()), 1e-30)
        for b in np.unique(fc):
            share[int(b)] = float(ray_abs[fc == b].sum()) / tot
        items = sorted(share.items(), key=lambda kv: -kv[1])
        first_out = {
            "definition": "share of the absorbed flux whose first surface interaction, other than with the light pipe or the LED's own body, was this body",
            "ofAbsorbed": [
                {"path": scene.bodies[b]["path"] if b >= 0 else None, "name": scene.bodies[b]["name"] if b >= 0 else "(none: only the pipe / LED before the absorption)", "share": _r(s)}
                for b, s in items[:TOP_BODIES] if s > 1e-6
            ],
        }
    else:
        first_out = {"definition": "share of the absorbed flux whose first surface interaction, other than with the light pipe or the LED's own body, was this body", "ofAbsorbed": []}

    # ---- notes -------------------------------------------------------------------------------------------------
    n_rays = max(int(ev["nRays"]), 1)
    trunc = R["trunc"].astype(bool)
    left = float(R["left"].sum())
    trunc_frac_rays = float(trunc.sum()) / n_rays
    sampled = {"rays": int(ev["nRays"]), "fluxFraction": _r(ev["sampledFlux"], 5)}
    truncated = {"rayFraction": _r(trunc_frac_rays, 5), "unresolvedFlux": _r(left, 5), "maxPoints": int(ev["maxPoints"]), "logOutcome": {k: _r(v) for k, v in (ev.get("truncOutcome") or {}).items()}}
    if trunc.any():
        notes.append(f"{trunc_frac_rays * 100:.1f}% of the sampled rays were longer than the replay cap of {ev['maxPoints']} points; the {left * 100:.2f}% of the emitted flux they still carried at the cut is not placed (not in any bin or body).")
    below = float(mat[:, 0].sum())
    above = float(mat[:, bins + 1].sum())
    if below + above > 0:
        notes.append(f"Absorption outside the bins: {below * 100:.2f}% below {lo:.1f} mm and {above * 100:.2f}% above {hi:.1f} mm (not in the bins; included in each body's 'absorbed').")
    notes.append("All numbers are fractions of the emitted flux, from a sample of replayed rays (noise is largest in sparse bins). 'emitted' is the flux that first enters the pipe, 'leavesPipe' every crossing out of the pipe through a face that is not an exit surface (re-entering light that leaves again counts again), 'exits' the flux crossing exit surfaces.")
    notes.append("Surface absorption sits where the ray hit; volume absorption is spread evenly along the straight piece it happened on. At an opaque hit the volume loss of that last piece is folded into the surface loss; at a consuming exit the Fresnel transmission and the volume loss of the last piece cannot be told apart (both in 'exits').")
    notes.append("The medium of a ray is rebuilt from the events (a transmission through a closed transparent body toggles in / out), not read from the replay; a pass-through exit's side is taken from the face normal.")
    to = ev.get("truncOutcome")
    if to and trunc.any():
        notes.append("Flux left at the cut, by the outcome the ray log recorded for those rays (the absorbing body is not logged): " + ", ".join(f"{k} {v * 100:.2f}%" for k, v in to.items() if v > 1e-7) + " of the emitted flux.")
    total_abs_bins = float(mat[:, 1:bins + 1].sum())
    return {
        "axis": "xyz"[ax],
        "range": [_r(lo, 3), _r(hi, 3)],
        "pipe": {"path": scene.bodies[pipe_i]["path"], "name": scene.bodies[pipe_i]["name"]} if pipe_i is not None else None,
        "bins": bins_out,
        "byBody": by_body,
        "firstContact": first_out,
        "totals": {"entersPipe": _r(entered_total), "leavesPipe": _r(leave_total), "exits": _r(exit_total), "absorbed": _r(abs_total), "absorbedInBins": _r(total_abs_bins)},
        "truncated": truncated,
        "notes": notes,
        "sampled": sampled,
    }
