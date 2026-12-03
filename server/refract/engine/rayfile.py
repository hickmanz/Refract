"""Measured or vendor ray sets as LED sources.

Accepted input is a plain text ray list, one ray per line::

    x  y  z  l  m  n  flux  [wavelength_nm]

Position in millimetres in the LED's own frame, direction cosines (l, m, n) with +z the emission axis, relative
flux (any unit) and an optional wavelength. Values may be separated by spaces, tabs, commas or semicolons; lines
starting with ``#`` or ``//`` and lines that do not begin with a number (headers) are skipped. Six columns
(no flux) mean equal flux per ray.

The LightTools binary ray file (``LTRF``, version 2) is read directly::

    4 bytes   b"LTRF"
    4 bytes   uint32 version (2)
    32 bytes  eight uint32 fields (flags; not used here)
    4 bytes   float32 total flux of the file
    N * 28    records of seven little-endian float32: x y z l m n flux
    7 bytes   b"LTRFEND"

IES/LDT files are intensity tables, not ray sets, and other binary or XML ray files (TM-25, Zemax .DAT/.SRC) must
be exported to the text layout first; the importer says so when it cannot read a file instead of guessing.

Stored as ``rays/<sha1>.npy`` (float32, N x 8, columns x y z l m n flux wavelength with NaN for unknown wavelength)
in the data folder, so library entries and run snapshots only carry the file id.
"""

from __future__ import annotations

import hashlib
import re
from functools import lru_cache

import numpy as np

from .. import store
from . import spectral

MAX_RAYS = 2_000_000
MAX_RAYS_BINARY = 6_000_000  # a binary set is kept whole (about 160 MB at 5 million rays)
MAX_SOURCE_RADIUS_MM = 3.0  # rays that start farther from the axis are grazing rays extrapolated onto the plane; dropped
LT_MAGIC = b"LTRF"
LT_FOOTER = b"LTRFEND"
LT_HEADER = 44
LT_RECORD = 28
_SPLIT = re.compile(r"[\s,;]+")


# -- LightTools binary --------------------------------------------------------------------------------
def is_lighttools_binary(raw: bytes) -> bool:
    return raw[:4] == LT_MAGIC


def parse_lighttools(raw: bytes, max_radius: float | None = MAX_SOURCE_RADIUS_MM) -> tuple[np.ndarray, dict]:
    """Rays (N x 8 float32) and facts about the file from a LightTools binary ray file (LTRF, version 2)."""
    size = len(raw)
    if size < LT_HEADER + len(LT_FOOTER) or raw[:4] != LT_MAGIC:
        raise ValueError("This is not a LightTools binary ray file (it does not start with LTRF).")
    version = int(np.frombuffer(raw, dtype="<u4", count=1, offset=4)[0])
    if version != 2:
        raise ValueError(f"LightTools ray file version {version} is not supported (only version 2). Export the rays to text instead.")
    if raw[size - len(LT_FOOTER) :] != LT_FOOTER:
        raise ValueError("The LightTools ray file is incomplete (the LTRFEND marker at the end is missing).")
    body = size - LT_HEADER - len(LT_FOOTER)
    if body % LT_RECORD:
        raise ValueError("The LightTools ray file has an unexpected size (the records are not 28 bytes each).")
    n = body // LT_RECORD
    if n < 100:
        raise ValueError(f"Only {n} rays in the file. At least 100 are needed.")
    if n > MAX_RAYS_BINARY:
        raise ValueError(f"The ray file has {n:,} rays, more than the {MAX_RAYS_BINARY:,} this importer keeps. Please thin it out first.")
    header_flux = float(np.frombuffer(raw, dtype="<f4", count=1, offset=LT_HEADER - 4)[0])
    a = np.frombuffer(raw, dtype="<f4", count=n * 7, offset=LT_HEADER).reshape(n, 7)
    if not (np.isfinite(a[:, :6]).all() and np.isfinite(a[:, 6]).all()):
        raise ValueError("The ray file contains values that are not finite numbers")
    flux_sum = float(a[:, 6].sum(dtype=np.float64))
    if header_flux > 0 and abs(flux_sum - header_flux) > 2e-3 * header_flux:
        raise ValueError(f"The ray file is damaged: its rays carry {flux_sum:.6g} but the header says {header_flux:.6g}.")
    keep = a[:, 6] > 0
    d = a[:, 3:6]
    norm = np.sqrt((d * d).sum(axis=1, dtype=np.float32))
    keep &= norm > 1e-6
    far = np.zeros(n, dtype=bool)
    if max_radius:
        far = np.hypot(a[:, 0], a[:, 1]) > max_radius
        keep &= ~far
    kept = int(keep.sum())
    if kept < 100:
        raise ValueError(f"Only {kept} usable rays (needs a direction, positive flux and a start within {max_radius} mm of the axis).")
    out = np.empty((kept, 8), dtype=np.float32)
    out[:, :7] = a[keep]
    out[:, 3:6] /= norm[keep][:, None]
    out[:, 7] = np.nan
    flux_kept = float(out[:, 6].sum(dtype=np.float64))
    meta = {
        "format": "lighttools",
        "fileRays": int(n),
        "headerFlux": header_flux,
        "droppedRays": int(n - kept),
        "droppedFraction": float(1.0 - flux_kept / flux_sum) if flux_sum > 0 else 0.0,
        "maxRadiusMm": float(max_radius) if max_radius else None,
    }
    return out, meta


def parse_text(text: str) -> np.ndarray:
    rows: list[list[float]] = []
    width = None
    for ln, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        toks = [t for t in _SPLIT.split(line) if t]
        try:
            vals = [float(t) for t in toks]
        except ValueError:
            if not rows:  # header line before the data
                continue
            raise ValueError(f"line {ln}: cannot read numbers from {line[:60]!r}")
        if len(vals) not in (6, 7, 8):
            if not rows:
                continue
            raise ValueError(f"line {ln}: expected 6 to 8 values (x y z l m n [flux [wavelength]]), found {len(vals)}")
        if width is None:
            width = len(vals)
        elif len(vals) != width:
            raise ValueError(f"line {ln}: {len(vals)} values but earlier lines had {width}")
        rows.append(vals)
        if len(rows) > MAX_RAYS:
            raise ValueError(f"The ray file has more than {MAX_RAYS:,} rays. Please thin it out first.")
    if not rows:
        raise ValueError(
            "No rays found. Expected a text list with one ray per line: x y z l m n flux [wavelength_nm]. "
            "Binary or XML ray files need to be exported to this text layout first."
        )
    a = np.asarray(rows, dtype=np.float64)
    n = a.shape[0]
    out = np.full((n, 8), np.nan)
    out[:, :6] = a[:, :6]
    out[:, 6] = a[:, 6] if a.shape[1] >= 7 else 1.0
    if a.shape[1] >= 8:
        out[:, 7] = a[:, 7]
    if not np.all(np.isfinite(out[:, :7])):
        raise ValueError("The ray file contains values that are not finite numbers")
    d = out[:, 3:6]
    norm = np.linalg.norm(d, axis=1)
    keep = (norm > 1e-9) & (out[:, 6] > 0)
    if keep.sum() < 100:
        raise ValueError(f"Only {int(keep.sum())} usable rays (needs a direction and positive flux). At least 100 are needed.")
    out = out[keep]
    out[:, 3:6] /= norm[keep][:, None]
    if a.shape[1] >= 8:
        lam = out[:, 7]
        if np.nanmin(lam) < 100 or np.nanmax(lam) > 5000:
            raise ValueError("Wavelengths must be in nanometres (between 100 and 5000)")
    return out.astype(np.float32)


def save(rays: np.ndarray) -> str:
    sha = hashlib.sha1(np.ascontiguousarray(rays).tobytes()).hexdigest()[:20]
    d = store.data_dir() / "rays"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{sha}.npy"
    if not path.exists():
        np.save(path, rays)
    return sha


def load(file_id: str) -> np.ndarray:
    if not file_id:
        raise ValueError("A channel uses a measured ray set but no ray file has been chosen")
    if not re.fullmatch(r"[0-9a-f]{8,40}", str(file_id)):
        raise ValueError("invalid ray file id")
    path = store.data_dir() / "rays" / f"{file_id}.npy"
    if not path.exists():
        raise ValueError(f"The ray file {file_id} is missing from the data folder. Import it again in the LED library.")
    return np.load(path)


def summarise(rays: np.ndarray) -> dict:
    """Facts shown to the user after an import: counts, extent, angular profile, spectrum if present."""
    w = rays[:, 6].astype(np.float64)
    nz = rays[:, 5].astype(np.float64)
    theta = np.degrees(np.arccos(np.clip(nz, -1, 1)))
    bins = np.arange(0, 181, 5.0)
    flux, _ = np.histogram(theta, bins=bins, weights=w)
    omega = 2 * np.pi * (np.cos(np.radians(bins[:-1])) - np.cos(np.radians(bins[1:])))
    inten = flux / np.maximum(omega, 1e-9)
    inten = inten / inten.max() if inten.max() > 0 else inten
    pos = rays[:, :3].astype(np.float64)
    has_lam = bool(np.isfinite(rays[:, 7]).all())
    out = {
        "count": int(len(rays)),
        "totalFlux": float(w.sum()),
        "extentMm": [float(np.ptp(pos[:, i])) for i in range(3)],
        "backwardFraction": float(w[nz < 0].sum() / w.sum()),
        "hasWavelength": has_lam,
        "angles": ((bins[:-1] + bins[1:]) / 2).tolist(),
        "intensity": inten.tolist(),
    }
    if has_lam:
        idx = np.clip(np.round((rays[:, 7].astype(np.float64) - spectral.LAM0) / spectral.DLAM).astype(int), 0, spectral.NL - 1)
        s = np.bincount(idx, weights=w, minlength=spectral.NL)
        out["spectrum"] = {"type": "table", "lambda": spectral.LAM.tolist(), "values": (s / s.sum()).tolist()}
    return out


MAP_N = 24  # cells per side of the start-position map in the import summary
MAP_EXTENT_MM = 2.0  # the map covers -2 to +2 mm in x and y


def _weighted_quantile(v: np.ndarray, w: np.ndarray, qs: list[float]) -> list[float]:
    o = np.argsort(v)
    c = np.cumsum(w[o])
    c /= c[-1]
    return [float(np.interp(q, c, v[o])) for q in qs]


def spatial_summary(rays: np.ndarray) -> dict:
    """Where the rays start (in the ray set's own x / y, mm), for the LED diagram: the flux centroid, the brightest spot
    (the die), the footprint holding 90 % of the flux and a coarse map of the start positions."""
    fwd = rays[:, 5] > 1e-6
    r = rays[fwd]
    w = r[:, 6].astype(np.float64)
    x = r[:, 0].astype(np.float64)
    y = r[:, 1].astype(np.float64)
    tot = w.sum()
    cx, cy = float(np.average(x, weights=w)), float(np.average(y, weights=w))
    # the brightest spot: the peak of a 0.05 mm histogram, smoothed over 3 x 3 cells
    lim = MAX_SOURCE_RADIUS_MM
    edges = np.arange(-lim, lim + 1e-9, 0.05)
    H, _, _ = np.histogram2d(x, y, bins=[edges, edges], weights=w)
    P = np.pad(H, 1)
    S = sum(P[i : i + H.shape[0], j : j + H.shape[1]] for i in range(3) for j in range(3))
    i, j = np.unravel_index(int(S.argmax()), S.shape)
    spot = [float(0.5 * (edges[i] + edges[i + 1])), float(0.5 * (edges[j] + edges[j + 1]))]
    qx = _weighted_quantile(x, w, [0.05, 0.95])
    qy = _weighted_quantile(y, w, [0.05, 0.95])
    footprint = {"center": [0.5 * (qx[0] + qx[1]), 0.5 * (qy[0] + qy[1])], "half": [0.5 * (qx[1] - qx[0]), 0.5 * (qy[1] - qy[0])]}
    me = np.linspace(-MAP_EXTENT_MM, MAP_EXTENT_MM, MAP_N + 1)
    M, _, _ = np.histogram2d(y, x, bins=[me, me], weights=w)  # rows = y, columns = x
    M = M / M.max() if M.max() > 0 else M
    return {
        "centroid": [cx, cy],
        "spot": spot,
        "footprint": footprint,
        "map": {"extent": MAP_EXTENT_MM, "n": MAP_N, "values": np.round(M, 4).ravel().tolist()},
        "insideMapFraction": float(w[(np.abs(x) < MAP_EXTENT_MM) & (np.abs(y) < MAP_EXTENT_MM)].sum() / tot),
    }


def import_text(text: str) -> dict:
    rays = parse_text(text)
    info = summarise(rays)
    info.update(spatial_summary(rays))
    info["file"] = save(rays)
    return info


def import_lighttools(raw: bytes, max_radius: float | None = MAX_SOURCE_RADIUS_MM) -> dict:
    rays, meta = parse_lighttools(raw, max_radius)
    info = summarise(rays)
    info.update(spatial_summary(rays))
    info.update(meta)
    info["file"] = save(rays)
    return info


@lru_cache(maxsize=6)
def weights_cdf(file_id: str) -> np.ndarray:
    """Sampling CDF over the rays of a stored set that leave the LED (+z side), weighted by flux. Cached per file."""
    if not file_id:
        raise ValueError("A channel uses a measured ray set but no ray file has been chosen")
    if not re.fullmatch(r"[0-9a-f]{8,40}", str(file_id)):
        raise ValueError("invalid ray file id")
    path = store.data_dir() / "rays" / f"{file_id}.npy"
    if not path.exists():
        raise ValueError(f"The ray file {file_id} is missing from the data folder. Import it again in the LED library.")
    rays = np.load(path, mmap_mode="r")
    w = np.where(rays[:, 5] > 1e-6, rays[:, 6].astype(np.float64), 0.0)
    if w.sum() <= 0:
        raise ValueError("The ray set has no rays pointing out of the LED (+z)")
    return np.cumsum(w) / w.sum()
