"""A spatial summary of the 3D design, in numbers and plain sentences (for the AI design assistant).

``build_model`` reads the optical instances of a revision plus a setup (part rules, LEDs, detectors) and a library, and, when it
is given the scene of a run, the bodies / channels / detectors the run was really simulated with. ``LayoutModel.to_json`` is the
compact JSON of the ``/layout`` routes; the object itself is also what ``geometry_hints`` uses to place faces relative to the
light pipe. Everything is deterministic: the ``summary`` sentences are generated from the numbers.

All lengths are mm. Gaps between a pipe and its neighbours are measured between densified surface samples (every triangle is
split to edges of at most ``SAMPLE_MM``), so they are accurate to about half that; ``touching`` means "within ``TOUCH_MM``".
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np

from .engine.scene import name_matches, resolve_part
from .setup_suggest import LED_RE, PCB_RE, PIPE_RE, WHITE_RE, esc

NEAR_MM = 3.0  # parts whose surface is closer than this to a pipe are its neighbours
TOUCH_MM = 0.5  # "touching" (the sampling resolution of the surface distances)
SAMPLE_MM = 0.5
MAX_PER_ROLE = 12
MAX_NEIGHBOURS = 15
ROLES = ("led", "light_pipe", "reflector", "housing", "pcb", "other")
HOUSING_RE = re.compile(r"(housing|case|enclosure|bezel|cover|shell|frame|chassis|lid|bracket|holder)", re.I)
AXES = "xyz"


# -- small geometry helpers -------------------------------------------------------------------------------------
def _r(x, nd: int = 2):
    return round(float(x), nd)


def _rl(v, nd: int = 2) -> list[float]:
    return [round(float(a), nd) for a in v]


def axis_label(vec) -> str:
    """'+x' / '-y' ... for the dominant axis of a vector."""
    v = np.asarray(vec, dtype=float)
    i = int(np.argmax(np.abs(v)))
    return ("+" if v[i] >= 0 else "-") + AXES[i]


def box_gap(a, b) -> tuple[float, str | None]:
    """(distance between two boxes, side of ``a`` on which ``b`` lies); the side is None when the boxes overlap."""
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    below = a[0] - b[1]  # > 0: b entirely below a on that axis
    above = b[0] - a[1]  # > 0: b entirely above a
    g = np.maximum(np.maximum(below, above), 0.0)
    dist = float(np.linalg.norm(g))
    if dist <= 0:
        return 0.0, None
    i = int(np.argmax(g))
    return dist, ("-" if below[i] > above[i] else "+") + AXES[i]


def point_box(p, box) -> tuple[float, str, np.ndarray]:
    """(distance from a point to a box, side of the box the point is on, unit vector from the point towards the box)."""
    p, box = np.asarray(p, dtype=float), np.asarray(box, dtype=float)
    lo, hi = box
    out_lo, out_hi = np.maximum(lo - p, 0.0), np.maximum(p - hi, 0.0)
    g = np.maximum(out_lo, out_hi)
    dist = float(np.linalg.norm(g))
    if dist > 0:
        i = int(np.argmax(g))
        side = ("-" if out_lo[i] > out_hi[i] else "+") + AXES[i]
        near = np.clip(p, lo, hi)
        d = near - p
        return dist, side, d / np.linalg.norm(d)
    c, half = (lo + hi) / 2, np.maximum((hi - lo) / 2, 1e-9)
    side = axis_label((p - c) / half)
    return 0.0, side, np.zeros(3)


def densify(verts: np.ndarray, tris: np.ndarray, edge_mm: float = SAMPLE_MM, max_tris: int = 250_000) -> np.ndarray:
    """Surface sample points: the vertices of the triangles after splitting every triangle until its longest edge is <= ``edge_mm``."""
    cur = verts[tris].astype(np.float64)
    for _ in range(10):
        e = np.max(np.stack([np.linalg.norm(cur[:, 1] - cur[:, 0], axis=1), np.linalg.norm(cur[:, 2] - cur[:, 1], axis=1), np.linalg.norm(cur[:, 0] - cur[:, 2], axis=1)], axis=1), axis=1)
        big = e > edge_mm
        if not big.any() or len(cur) + 3 * int(big.sum()) > max_tris:
            break
        t = cur[big]
        a, b, c = t[:, 0], t[:, 1], t[:, 2]
        ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
        new = np.concatenate([np.stack([a, ab, ca], 1), np.stack([ab, b, bc], 1), np.stack([ca, bc, c], 1), np.stack([ab, bc, ca], 1)])
        cur = np.concatenate([cur[~big], new])
    pts = cur.reshape(-1, 3)
    q = np.round((pts - pts.min(axis=0)) / 0.05).astype(np.int64)  # drop duplicates (a k-d tree is very slow with many coincident points)
    key = (q[:, 0] * 1_000_003 + q[:, 1]) * 1_000_003 + q[:, 2]
    _, first = np.unique(key, return_index=True)
    return pts[first]


def _vec_text(v, nd: int = 1) -> str:
    return "(" + ", ".join(f"{float(a):.{nd}f}" for a in v) + ")"


def _dims_text(size) -> tuple[str, str, str]:
    """('51.9 x 6.5 x 4.4 mm', 'bar'|'plate'|'block', long axis) with the sizes in descending order."""
    s = np.asarray(size, dtype=float)
    order = np.argsort(-s)
    d = s[order]
    txt = " x ".join(f"{x:.1f}" if x < 100 else f"{x:.0f}" for x in d) + " mm"
    if d[0] >= 2.0 * d[1]:
        shape = "bar"
    elif d[1] >= 2.0 * d[2]:
        shape = "plate"
    else:
        shape = "block"
    return txt, shape, AXES[int(order[0])]


# -- the model --------------------------------------------------------------------------------------------------
class LayoutModel:
    """Parts with roles and boxes (setup offsets applied), LEDs, exit surfaces; computes the relations and sentences."""

    def __init__(self, opt_doc: dict, setup: dict, library: dict, opt: dict | None = None, scene: dict | None = None) -> None:
        self.setup, self.library, self.opt, self.scene = setup or {}, library or {}, opt, scene
        rules = self.setup.get("parts") or []
        self.materials, self.finishes = self.library.get("materials", {}), self.library.get("finishes", {})
        bodies = {b["path"]: b for b in (scene or {}).get("bodies", [])}
        self.excluded = 0
        self.parts: list[dict] = []
        for inst in opt_doc.get("instances", []):
            res = resolve_part(inst, rules)
            if not res["enabled"] or (scene is not None and inst["path"] not in bodies):
                self.excluded += 1
                continue
            off = np.asarray(res["offset"], dtype=float)
            bb = np.asarray(inst["bbox"], dtype=float) + off
            body = bodies.get(inst["path"])
            mat = (body["material"] if body else res["material"]) or None
            fin = body["finish"] if body else res["finish"]
            if body is not None:
                transparent = bool(body["transparent"])
            else:
                mdoc = self.materials.get(mat) if mat else None
                transparent = bool(mat) and bool(mdoc) and mdoc.get("mode") != "surface" and bool(inst.get("closed", True))
            self.parts.append({"inst": inst, "id": inst["id"], "path": inst["path"], "name": inst["name"], "bbox": bb, "offset": off, "material": mat, "finish": fin, "transparent": transparent, "role": "other"})
        self.by_path = {p["path"]: p for p in self.parts}
        self.by_id = {p["id"]: p for p in self.parts}
        boxes = np.array([p["bbox"] for p in self.parts]) if self.parts else np.zeros((0, 2, 3))
        self.assembly = np.array([boxes[:, 0].min(axis=0), boxes[:, 1].max(axis=0)]) if len(boxes) else np.zeros((2, 3))
        self._build_leds()
        self._classify()
        self.pipes = [p for p in self.parts if p["role"] == "light_pipe"]
        self.pipes.sort(key=lambda p: -float(np.prod(p["bbox"][1] - p["bbox"][0])))
        self._pts: dict[str, np.ndarray] = {}
        self._relations()
        self._exits()

    # -- helpers -----------------------------------------------------------------------------------------------
    def find_part(self, pattern: str) -> dict | None:
        hits = [p for p in self.parts if name_matches(pattern, p["inst"])]
        return hits[0] if hits else None

    def face_geom(self, instance_id: str, face: int) -> dict | None:
        """Centroid / normal / area of a B-Rep face, in the design as simulated (part offsets applied)."""
        p = self.by_id.get(instance_id)
        if p is None or self.opt is None:
            return None
        from .optical_mesh import face_info

        try:
            fi = face_info(self.opt, p["inst"], int(face))
        except Exception:  # noqa: BLE001
            return None
        if fi is None:
            return None
        return {"centroid": (np.asarray(fi["centroid"]) + p["offset"]).tolist(), "normal": fi["normal"], "area": float(fi["area"])}

    def points(self, p: dict, near_box=None, margin: float = 0.0) -> np.ndarray | None:
        """Densified surface samples of a part (world, offset applied) or None without the mesh.

        With ``near_box`` only the triangles that come within ``margin`` of that box are sampled (not cached).
        """
        if self.opt is None:
            return None
        key = p["id"]
        if near_box is None and key in self._pts:
            return self._pts[key]
        inst = p["inst"]
        t0, n = inst["triOffset"], inst["triCount"]
        tris = self.opt["tris"][t0 : t0 + n].astype(np.int64)
        verts = self.opt["verts"].astype(np.float64) + 0.0
        if near_box is not None:
            tv = verts[tris] + p["offset"]
            lo, hi = np.asarray(near_box[0]) - margin, np.asarray(near_box[1]) + margin
            keep = (tv.max(axis=1) >= lo).all(axis=1) & (tv.min(axis=1) <= hi).all(axis=1)
            tris = tris[keep]
            if len(tris) == 0:
                return np.zeros((0, 3))
        pts = densify(verts, tris) + p["offset"]
        if near_box is None:
            self._pts[key] = pts
        return pts

    def label(self, p: dict) -> str:
        """The part name, or its last path segment (e.g. 'M0002511#2') when another pipe has the same name."""
        if sum(1 for q in self.pipes if q["name"] == p["name"]) > 1:
            return p["path"].split("/")[-1]
        return p["name"]

    def neighbour_of(self, path: str) -> dict | None:
        """The closest neighbour record of a part over all pipes (smallest gap)."""
        best = None
        for nbs in self.neighbours.values():
            for n in nbs:
                if n["path"] == path and (best is None or n["gapMm"] < best["gapMm"]):
                    best = n
        return best

    def pipe_relation(self, point) -> dict | None:
        """Nearest pipe to a point: ``{pipe, distanceMm, side, towards}`` (distance to its bounding box)."""
        best = None
        for p in self.pipes:
            d, side, tow = point_box(point, p["bbox"])
            if best is None or d < best["distanceMm"]:
                best = {"pipe": p["path"], "distanceMm": d, "side": side, "towards": tow, "inside": d == 0.0}
        return best

    # -- LEDs ----------------------------------------------------------------------------------------------------
    def _build_leds(self) -> None:
        self.leds: list[dict] = []
        chans = {}
        for ch in (self.scene or {}).get("channels", []):
            chans.setdefault(ch["led_id"], ch)
        for led in self.setup.get("leds") or []:
            if led.get("enabled") is False:
                continue
            lid = str(led.get("id") or led.get("name"))
            pl = led.get("placement") or {}
            part = None
            if pl.get("part"):
                hits = [p for p in self.parts if name_matches(pl["part"], p["inst"])]
                part = hits[0] if hits else None
            pos = nrm = None
            ch = chans.get(lid)
            if ch is not None:  # the position and axis the run really used
                pos, nrm = np.asarray(ch["origin"], dtype=float), np.asarray(ch["axis"], dtype=float)
            elif pl.get("type", "face") == "face" and part is not None and pl.get("face") is not None:
                g = self.face_geom(part["id"], pl["face"])
                if g:
                    pos, nrm = np.asarray(g["centroid"]), np.asarray(g["normal"])
            if pos is None and (pl.get("sig") or {}).get("centroid"):  # the face as it was when the LED was placed
                pos = np.asarray(pl["sig"]["centroid"], dtype=float) + (part["offset"] if part else 0.0)
                nrm = np.asarray(pl["sig"]["normal"], dtype=float)
            if pos is None and part is not None:
                pos = part["bbox"].mean(axis=0)
            if pos is None:
                continue
            self.leds.append({"id": lid, "name": str(led.get("name", lid)), "model": led.get("model"), "pos": pos, "normal": nrm, "part": part})

    # -- roles -----------------------------------------------------------------------------------------------------
    def _classify(self) -> None:
        led_ids = {id(l["part"]) for l in self.leds if l["part"] is not None}
        ext = self.assembly[1] - self.assembly[0]
        long_i = int(np.argmax(ext)) if ext.size else 0
        have_leds = bool(self.leds)
        any_transparent = any(p["transparent"] for p in self.parts)
        for p in self.parts:
            text = p["name"] + " " + p["inst"].get("partName", "")
            mat_text = f"{p['material'] or ''} {(self.materials.get(p['material']) or {}).get('name', '')}"
            fin_doc = self.finishes.get(p["finish"] or "") or {}
            refl = float(fin_doc.get("rdiff", 0.0)) + float(fin_doc.get("rspec", 0.0)) if fin_doc.get("type") == "opaque" else None
            size_long = float(p["bbox"][1][long_i] - p["bbox"][0][long_i])
            if id(p) in led_ids or (not have_leds and LED_RE.search(text)):
                role = "led"
            elif p["transparent"] or (not any_transparent and PIPE_RE.search(text) and p["inst"].get("closed")):
                role = "light_pipe"
            elif PCB_RE.search(text) or re.search(r"pcb", mat_text, re.I):
                role = "pcb"
            elif WHITE_RE.search(text) or (refl is not None and refl >= 0.5 and not str(p["finish"]).startswith("led")):
                role = "reflector"
            elif HOUSING_RE.search(text) or (ext[long_i] > 0 and size_long >= 0.4 * ext[long_i]):
                role = "housing"
            else:
                role = "other"
            p["role"] = role
            if role == "light_pipe":
                p["transparent"] = True

    # -- relations -------------------------------------------------------------------------------------------------
    def _relations(self) -> None:
        self.led_to_pipe: list[dict] = []
        for l in self.leds:
            rel = self.pipe_relation(l["pos"]) if self.pipes else None
            item: dict[str, Any] = {"led": l["id"], "name": l["name"], "position": _rl(l["pos"])}
            if l["normal"] is not None:
                item["facing"] = axis_label(l["normal"])
            if rel is not None:
                item.update({"pipe": rel["pipe"], "distanceMm": _r(rel["distanceMm"]), "side": rel["side"], "overlaps": bool(rel["inside"])})
                if l["normal"] is not None and not rel["inside"]:
                    item["facesPipe"] = bool(float(np.dot(np.asarray(l["normal"]) / max(np.linalg.norm(l["normal"]), 1e-12), rel["towards"])) > 0.5)
                item["distanceTo"] = "pipe bounding box, from the emitting point"
            self.led_to_pipe.append(item)
        # what each LED is mounted on: the nearest non-LED part within 1 mm of its emitting point (usually the board)
        self.led_mount: list[dict] = []
        for l in self.leds:
            best = None
            prio = {"pcb": 0, "reflector": 1, "housing": 2}
            for p in self.parts:
                if p["role"] not in prio or p is l["part"]:
                    continue
                d, _, _ = point_box(l["pos"], p["bbox"])
                if d < 1.0 and (best is None or (prio[p["role"]], d) < (prio[best[1]["role"]], best[0])):
                    best = (d, p)
            if best:
                self.led_mount.append({"led": l["id"], "part": best[1]["path"], "role": best[1]["role"], "gapMm": _r(best[0])})
        # neighbours of every pipe
        self.neighbours: dict[str, list[dict]] = {}
        for pipe in self.pipes:
            self.neighbours[pipe["path"]] = self._neighbours_of(pipe)

    def _neighbours_of(self, pipe: dict) -> list[dict]:
        out = []
        pp = self.points(pipe)
        c = pipe["bbox"].mean(axis=0)
        half = np.maximum((pipe["bbox"][1] - pipe["bbox"][0]) / 2, 1e-6)
        for p in self.parts:
            if p is pipe or p["role"] == "led":
                continue
            bgap, bside = box_gap(pipe["bbox"], p["bbox"])
            if bgap > NEAR_MM:
                continue
            item = None
            qq = self.points(p, pipe["bbox"], NEAR_MM) if pp is not None else None
            if pp is not None and qq is not None:
                if len(qq) == 0:
                    continue
                from scipy.spatial import cKDTree

                d, idx = cKDTree(qq).query(pp, distance_upper_bound=NEAR_MM)
                ok = np.isfinite(d)
                if not ok.any():
                    continue
                mid = (pp[ok] + qq[idx[ok]]) / 2
                rel = (mid - c) / half
                ax = np.argmax(np.abs(rel), axis=1)
                sg = np.sign(rel[np.arange(len(ax)), ax])
                labels = np.array([("+" if s >= 0 else "-") + AXES[a] for a, s in zip(ax, sg)])
                dd = d[ok]
                per = {lab: (int((labels == lab).sum()), float(dd[labels == lab].min())) for lab in np.unique(labels)}
                keep = {lab: v for lab, v in per.items() if v[0] >= max(3, 0.1 * len(dd))} or {max(per, key=lambda k: per[k][0]): per[max(per, key=lambda k: per[k][0])]}
                sides = sorted(keep, key=lambda k: keep[k][1])
                gap = float(dd.min())
                item = {"gapMm": _r(gap), "side": sides[0], "sides": sides, "sideGapsMm": {s: _r(keep[s][1]) for s in sides}, "method": "surface samples"}
            else:
                item = {"gapMm": _r(bgap), "side": bside or axis_label((p["bbox"].mean(axis=0) - c) / half), "sides": [bside] if bside else [], "sideGapsMm": {}, "method": "bounding boxes"}
            item.update({"pipe": pipe["path"], "part": p["name"], "path": p["path"], "role": p["role"], "touching": bool(item["gapMm"] <= TOUCH_MM)})
            out.append(item)
        out.sort(key=lambda r: r["gapMm"])
        return out

    # -- exit surfaces ---------------------------------------------------------------------------------------------
    def _exits(self) -> None:
        self.exit_surfaces: list[dict] = []
        run_dets = {d["id"]: d for d in (self.scene or {}).get("detectors", [])}
        for det in self.setup.get("detectors") or []:
            faces = det.get("faces") or []
            tot, cen, nrm, paths = 0.0, np.zeros(3), np.zeros(3), []
            for f in faces:
                part = self.find_part(f.get("part", ""))
                if part is None:
                    continue
                paths.append(part["path"])
                g = self.face_geom(part["id"], f["face"]) if f.get("face") is not None else None
                if g is None and (f.get("sig") or {}).get("centroid"):
                    s = f["sig"]
                    g = {"centroid": (np.asarray(s["centroid"]) + part["offset"]).tolist(), "normal": s["normal"], "area": float(s.get("area", 1.0))}
                if g is None:
                    continue
                a = max(g["area"], 1e-9)
                tot += a
                cen += np.asarray(g["centroid"]) * a
                nrm += np.asarray(g["normal"]) * a
            rd = run_dets.get(det.get("id"))
            if tot > 0:
                centroid, normal, area = cen / tot, nrm / max(np.linalg.norm(nrm), 1e-12), tot
            elif rd is not None:
                centroid, normal, area = np.asarray(rd["origin"]), np.asarray(rd["n"]), float(rd["area_total"])
            else:
                continue
            if rd is not None:  # the run's own surface wins
                normal, area = np.asarray(rd["n"], dtype=float), float(rd["area_total"])
            self.exit_surfaces.append(
                {
                    "id": det.get("id"),
                    "name": det.get("name", det.get("id")),
                    "kind": "receiver" if det.get("type") == "receiver" else "exit",
                    "centroid": _rl(centroid),
                    "normal": _rl(normal, 3),
                    "facing": axis_label(normal),
                    "areaMm2": _r(area, 1),
                    "part": paths[0] if paths else None,
                }
            )

    # -- output ----------------------------------------------------------------------------------------------------
    def _part_json(self, p: dict) -> dict:
        size = p["bbox"][1] - p["bbox"][0]
        out = {"path": p["path"], "name": p["name"], "bbox": [_rl(p["bbox"][0]), _rl(p["bbox"][1])], "size": _rl(size), "center": _rl(p["bbox"].mean(axis=0)),
               "material": p["material"], "finish": p["finish"], "transparent": bool(p["transparent"])}
        if np.any(p["offset"] != 0):
            out["offsetMm"] = _rl(p["offset"])
        return out

    def roles_json(self) -> list[dict]:
        out = []
        leds_by_part = {id(l["part"]): l for l in self.leds if l["part"] is not None}
        for role in ROLES:
            members = [p for p in self.parts if p["role"] == role]
            if not members:
                continue
            if role == "led":
                members.sort(key=lambda p: (id(p) not in leds_by_part, p["path"]))
            else:
                members.sort(key=lambda p: -float(np.prod(np.maximum(p["bbox"][1] - p["bbox"][0], 1e-3))))
            parts = []
            for p in members[:MAX_PER_ROLE]:
                item = self._part_json(p)
                led = leds_by_part.get(id(p))
                if led is not None:
                    item.update({"led": led["id"], "position": _rl(led["pos"])})
                    if led["normal"] is not None:
                        item["facing"] = _rl(led["normal"], 3)
                parts.append(item)
            entry = {"role": role, "count": len(members), "parts": parts}
            if len(members) > len(parts):
                entry["more"] = len(members) - len(parts)
            out.append(entry)
        return out

    def summary(self) -> list[str]:
        s: list[str] = []
        ext = self.assembly[1] - self.assembly[0]
        if self.parts:
            txt, _, long_ax = _dims_text(ext)
            counts = {r: sum(1 for p in self.parts if p["role"] == r) for r in ROLES}
            s.append(f"The assembly is {txt} (longest along {long_ax}) with {len(self.parts)} parts: " + ", ".join(f"{counts[r]} {r.replace('_', ' ')}" for r in ROLES if counts[r]) + ".")
        if not self.pipes:
            s.append("No light pipe (transparent part with a material) was found; assign a volume material to the clear part so the layout can relate the LEDs and walls to it.")
        for pipe in self.pipes[:4]:
            size = pipe["bbox"][1] - pipe["bbox"][0]
            txt, shape, long_ax = _dims_text(size)
            s.append(f"The light pipe '{self.label(pipe)}' is a {txt} {shape} along {long_ax} (centre {_vec_text(pipe['bbox'].mean(axis=0))}).")
        if len(self.pipes) > 4:
            s.append(f"{len(self.pipes) - 4} more light pipe parts are not described.")
        # LEDs, grouped by (pipe, side, rounded gap)
        groups: dict[tuple, list[dict]] = {}
        for it in self.led_to_pipe:
            groups.setdefault((it.get("pipe"), it.get("side"), round(it.get("distanceMm", 0) * 2) / 2, it.get("facing"), it.get("facesPipe")), []).append(it)
        for (pipe, side, _, facing, faces), items in groups.items():
            n = len(items)
            names = ", ".join(i["name"] for i in items[:4]) + (", ..." if n > 4 else "")
            who = f"{n} LED{'s' if n != 1 else ''} ({names})"
            gap = max(i.get("distanceMm", 0.0) for i in items)
            fac = ""
            if facing:
                fac = f", emitting towards {facing}" + (" (at the pipe)" if faces else (" (not directly at the pipe)" if faces is False else ""))
            if pipe is None:
                s.append(f"{who} at {_vec_text(items[0]['position'])}{fac}.")
            elif items[0].get("overlaps"):
                s.append(f"{who} sit inside the bounding box of '{self.label(self.by_path[pipe])}'{fac}.")
            else:
                s.append(f"{who} sit on the {side} side of '{self.label(self.by_path[pipe])}', {gap:.1f} mm from its bounding box{fac}.")
        if self.led_mount:
            kinds: dict[tuple, int] = {}
            for m in self.led_mount:
                kinds[(self.by_path[m["part"]]["name"], m["role"])] = kinds.get((self.by_path[m["part"]]["name"], m["role"]), 0) + 1
            s.append("LEDs are mounted on " + ", ".join(f"'{name}' ({role}, {n} LED{'s' if n != 1 else ''})" for (name, role), n in kinds.items()) + ".")
        # neighbours of each pipe
        for pipe in self.pipes[:4]:
            nbs = self.neighbours.get(pipe["path"], [])
            if not nbs:
                s.append(f"Nothing lies within {NEAR_MM:g} mm of '{self.label(pipe)}'.")
                continue
            by_role: dict[str, list[dict]] = {}
            for n in nbs:
                by_role.setdefault(n["role"], []).append(n)
            for role, items in by_role.items():
                touch = [i for i in items if i["touching"]]
                near = [i for i in items if not i["touching"]]
                label = role.replace("_", " ")
                if touch:
                    sides = sorted({sd for i in touch for sd in i["sides"]})
                    s.append(f"{_who(label, touch)} touch '{self.label(pipe)}' on {_join(sides)}.")
                if near:
                    sides = sorted({sd for i in near for sd in i["sides"]})
                    s.append(f"{_who(label, near)} lie {min(i['gapMm'] for i in near):.1f}-{max(i['gapMm'] for i in near):.1f} mm from '{self.label(pipe)}' on {_join(sides)}.")
        for ex in self.exit_surfaces:
            s.append(f"{'Receiver' if ex['kind'] == 'receiver' else 'Exit surface'} '{ex['name']}' is {ex['areaMm2']:g} mm2, facing {ex['facing']}, centred at {_vec_text(ex['centroid'])}" + (f" on '{self.by_path[ex['part']]['name']}'." if ex["part"] in self.by_path else "."))
        return s

    def to_json(self) -> dict:
        size = self.assembly[1] - self.assembly[0]
        pipe_nb = [n for p in self.pipes for n in self.neighbours.get(p["path"], [])][:MAX_NEIGHBOURS * max(1, min(len(self.pipes), 2))]
        return {
            "units": "mm",
            "assembly": {"bbox": [_rl(self.assembly[0]), _rl(self.assembly[1])], "size": _rl(size), "longAxis": AXES[int(np.argmax(size))] if len(self.parts) else None, "center": _rl(self.assembly.mean(axis=0)), "parts": len(self.parts), "excludedParts": self.excluded},
            "roles": self.roles_json(),
            "relations": {
                "ledToPipe": self.led_to_pipe,
                "ledMount": self.led_mount,
                "pipeNeighbours": pipe_nb,
                "note": f"Neighbour gaps are between surface samples (about {SAMPLE_MM} mm resolution); 'touching' means within {TOUCH_MM} mm. 'side' is the side of the pipe's bounding box the neighbour sits on.",
            },
            "exitSurfaces": self.exit_surfaces,
            "summary": self.summary(),
        }


def _who(role: str, items: list[dict]) -> str:
    if role == "other":  # small bits (LED package bodies, screws ...): names would only be noise
        return f"{len({i['path'] for i in items})} other part(s)"
    return f"{'PCB' if role == 'pcb' else role.capitalize()} parts ({_names(items)})"


def _names(items: list[dict], n: int = 3) -> str:
    seen: list[str] = []
    for i in items:
        if i["part"] not in seen:
            seen.append(i["part"])
    return ", ".join(seen[:n]) + (", ..." if len(seen) > n else "")


def _join(sides: list[str]) -> str:
    return " and ".join(sides) if len(sides) <= 2 else ", ".join(sides[:-1]) + " and " + sides[-1]


def build_model(opt_doc: dict, setup: dict, library: dict, opt: dict | None = None, scene: dict | None = None) -> LayoutModel:
    return LayoutModel(opt_doc, setup, library, opt, scene)


def build_layout(opt_doc: dict, setup: dict, library: dict, opt: dict | None = None, scene: dict | None = None) -> dict:
    return LayoutModel(opt_doc, setup, library, opt, scene).to_json()
