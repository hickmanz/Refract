// Derived views of the exit light by direction: absolute intensity, flux inside a cone, cuts through the beam (polar plots), the light
// aimed at other surfaces and a far-field estimate of the light on a plane in front of the surface. All from the (polar, azimuth) grid the
// simulation tallies (runs from before it only have the azimuth-averaged histogram: the plane views are then not available).

export interface PolarGrid {
  nPolar: number;
  nAzimuth: number;
  /** lm in each bin: [polar bin][azimuth bin]; polar 0..90 deg from the surface normal, azimuth 0..360 deg from the surface's U axis. */
  fluxLm: number[][];
}
export interface AngularTarget {
  id: string;
  name: string;
  /** The four corners as seen from the surface: [polar deg, azimuth deg]. */
  corners: number[][];
  maxPolarDeg: number;
  minPolarDeg: number;
  distanceMm: number;
}
export interface AngularData {
  angles: number[];
  intensityCd: number[];
  relative: number[];
  duvFromNormal: number[] | null;
  polar?: PolarGrid | null;
  frame?: { origin: number[]; u: number[]; v: number[]; n: number[] };
  /** Set when the angles are measured from a viewing direction instead of the surface normal. */
  aimed?: { elevationDeg: number; azimuthDeg: number } | null;
  meanBeam?: { polarDeg: number; azimuthDeg: number; dir: number[] };
  targets?: AngularTarget[];
}

const RAD = Math.PI / 180;

/** Solid angle (sr) of one polar bin over the whole circle around the normal. */
function ringSr(edgeDeg0: number, edgeDeg1: number): number {
  return 2 * Math.PI * (Math.cos(edgeDeg0 * RAD) - Math.cos(edgeDeg1 * RAD));
}

/** Flux (lm) per polar bin summed around the circle, with the bin edges (deg); from the grid, else from the old histogram. */
export function polarProfile(a: AngularData): { edges: number[]; flux: number[] } {
  if (a.polar) {
    const n = a.polar.nPolar;
    const edges = Array.from({ length: n + 1 }, (_, i) => (i * 90) / n);
    return { edges, flux: a.polar.fluxLm.map((row) => row.reduce((s, v) => s + v, 0)) };
  }
  const n = a.angles.length;
  const edges = Array.from({ length: n + 1 }, (_, i) => (i * 90) / n);
  return { edges, flux: a.intensityCd.map((cd, i) => cd * ringSr(edges[i], edges[i + 1])) };
}

/** Intensity (cd) averaged around the normal, by polar angle (bin centres). */
export function intensityAverage(a: AngularData): { x: number[]; y: number[] } {
  const { edges, flux } = polarProfile(a);
  return { x: flux.map((_, i) => (edges[i] + edges[i + 1]) / 2), y: flux.map((f, i) => f / ringSr(edges[i], edges[i + 1])) };
}

/** Flux (lm) inside a cone of the given half angle, at every bin edge. */
export function cumulativeFlux(a: AngularData): { x: number[]; y: number[] } {
  const { edges, flux } = polarProfile(a);
  const y = [0];
  flux.forEach((f) => y.push(y[y.length - 1] + f));
  return { x: edges, y };
}
/** The flux inside a cone of `deg` degrees (interpolated between the bin edges). */
export function fluxInCone(a: AngularData, deg: number): number {
  const { x, y } = cumulativeFlux(a);
  if (deg <= 0) return 0;
  if (deg >= x[x.length - 1]) return y[y.length - 1];
  const i = x.findIndex((v) => v > deg);
  const t = (deg - x[i - 1]) / (x[i] - x[i - 1]);
  return y[i - 1] + (y[i] - y[i - 1]) * t;
}

/** Intensity (cd) per direction [polar][azimuth], lightly smoothed (the tally of a bin is noisy when the run is short). */
function intensityGrid(g: PolarGrid): number[][] {
  const { nPolar: np, nAzimuth: na } = g;
  const dPhi = (2 * Math.PI) / na;
  const cd = g.fluxLm.map((row, i) => {
    const sr = dPhi * (Math.cos((i * 90 * RAD) / np) - Math.cos(((i + 1) * 90 * RAD) / np));
    return row.map((f) => f / sr);
  });
  // [1 2 1] smoothing along the polar angle (flux-weighted so the bright centre is not smeared into nothing) and around the azimuth
  const out = cd.map((row, i) =>
    row.map((_, j) => {
      let s = 0;
      let w = 0;
      for (let di = -1; di <= 1; di++) {
        const ii = i + di;
        if (ii < 0 || ii >= np) continue;
        for (let dj = -1; dj <= 1; dj++) {
          const jj = (j + dj + na) % na;
          const k = (di === 0 ? 2 : 1) * (dj === 0 ? 2 : 1);
          s += cd[ii][jj] * k;
          w += k;
        }
      }
      return s / w;
    }),
  );
  return out;
}

/** Intensity (cd) along the cut through the beam at azimuth `phiDeg`: negative angles are the opposite side (azimuth + 180). */
export function intensityPlane(a: AngularData, phiDeg: number): { x: number[]; y: number[] } | null {
  if (!a.polar) return null;
  const g = a.polar;
  const grid = intensityGrid(g);
  const { nPolar: np, nAzimuth: na } = g;
  const sample = (i: number, phi: number) => {
    const f = ((((phi % 360) + 360) % 360) / 360) * na - 0.5;
    const j0 = Math.floor(f);
    const t = f - j0;
    return grid[i][((j0 % na) + na) % na] * (1 - t) + grid[i][(((j0 + 1) % na) + na) % na] * t;
  };
  const x: number[] = [];
  const y: number[] = [];
  for (let i = np - 1; i >= 0; i--) {
    x.push(-(((i + 0.5) * 90) / np));
    y.push(sample(i, phiDeg + 180));
  }
  for (let i = 0; i < np; i++) {
    x.push(((i + 0.5) * 90) / np);
    y.push(sample(i, phiDeg));
  }
  return { x, y };
}

// -- other surfaces seen from the exit -----------------------------------------------------------------------------------------------
/** A direction (polar, azimuth deg) on the gnomonic plane (a flat surface seen from the exit's centre is a straight-edged polygon there). */
function gnomonic(polarDeg: number, azDeg: number): [number, number] {
  const t = Math.tan(polarDeg * RAD);
  return [t * Math.cos(azDeg * RAD), t * Math.sin(azDeg * RAD)];
}
function insideConvex(poly: [number, number][], p: [number, number]): boolean {
  let sign = 0;
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i];
    const b = poly[(i + 1) % poly.length];
    const c = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]);
    if (c !== 0) {
      if (sign === 0) sign = Math.sign(c);
      else if (Math.sign(c) !== sign) return false;
    }
  }
  return true;
}

/** The part of the exit light that leaves in the directions the other surface covers (lm). Ignores what is in between and how it bounces. */
export function fluxAimedAt(a: AngularData, target: AngularTarget): number {
  if (!a.polar) return 0;
  const poly = target.corners.map((c) => gnomonic(c[0], c[1]));
  const { nPolar: np, nAzimuth: na } = a.polar;
  const sub = 3;
  let total = 0;
  for (let i = 0; i < np; i++) {
    for (let j = 0; j < na; j++) {
      const f = a.polar.fluxLm[i][j];
      if (f <= 0) continue;
      let hit = 0;
      for (let si = 0; si < sub; si++) {
        for (let sj = 0; sj < sub; sj++) {
          const th = ((i + (si + 0.5) / sub) * 90) / np;
          const ph = ((j + (sj + 0.5) / sub) * 360) / na;
          if (insideConvex(poly, gnomonic(th, ph))) hit++;
        }
      }
      total += (f * hit) / (sub * sub);
    }
  }
  return total;
}

/**
 * Where the cut through the beam at azimuth `phiDeg` (a half plane from the exit's normal) crosses the other surface: the polar angles
 * it enters and leaves it, or null when the cut misses it.
 */
export function targetSpanAlongPlane(target: AngularTarget, phiDeg: number): [number, number] | null {
  const poly = target.corners.map((c) => gnomonic(c[0], c[1]));
  const d: [number, number] = [Math.cos(phiDeg * RAD), Math.sin(phiDeg * RAD)];
  let area = 0;
  for (let i = 0; i < poly.length; i++) {
    const p = poly[i];
    const q = poly[(i + 1) % poly.length];
    area += p[0] * q[1] - q[0] * p[1];
  }
  const s = area >= 0 ? 1 : -1;
  let lo = 0;
  let hi = Infinity;
  for (let i = 0; i < poly.length; i++) {
    const p = poly[i];
    const q = poly[(i + 1) % poly.length];
    const e: [number, number] = [q[0] - p[0], q[1] - p[1]];
    const A = s * (e[0] * d[1] - e[1] * d[0]);
    const B = -s * (e[0] * p[1] - e[1] * p[0]);
    if (Math.abs(A) < 1e-12) {
      if (B < 0) return null;
    } else if (A > 0) lo = Math.max(lo, -B / A);
    else hi = Math.min(hi, -B / A);
  }
  if (!(hi > lo) || !Number.isFinite(hi)) return null;
  return [Math.atan(lo) / RAD, Math.atan(hi) / RAD];
}

// -- light on a plane in front of the exit -------------------------------------------------------------------------------------------
/**
 * Illuminance (lux) on a plane `distanceMm` in front of the exit and square to its normal, from the far-field intensity of the exit:
 * E = I(direction) cos^3(theta) / d^2. Valid when the distance is large against the size of the exit (the exit is treated as a point).
 * The result is `n` x `n` samples over `sizeMm` x `sizeMm` centred on the normal; row 0 is the lowest v.
 */
export function planeLux(a: AngularData, distanceMm: number, sizeMm: number, n: number): number[][] | null {
  if (!a.polar) return null;
  const grid = intensityGrid(a.polar);
  const { nPolar: np, nAzimuth: na } = a.polar;
  const d = distanceMm / 1000;
  const out: number[][] = [];
  for (let iy = 0; iy < n; iy++) {
    const row: number[] = [];
    const y = ((iy + 0.5) / n - 0.5) * sizeMm;
    for (let ix = 0; ix < n; ix++) {
      const x = ((ix + 0.5) / n - 0.5) * sizeMm;
      const theta = Math.atan(Math.hypot(x, y) / distanceMm);
      const thDeg = theta / RAD;
      if (thDeg >= 90) {
        row.push(0);
        continue;
      }
      const phi = (((Math.atan2(y, x) / RAD) % 360) + 360) % 360;
      const fi = (thDeg / 90) * np - 0.5;
      const i0 = Math.max(0, Math.min(np - 1, Math.floor(fi)));
      const i1 = Math.min(np - 1, i0 + 1);
      const ti = Math.max(0, Math.min(1, fi - i0));
      const fj = (phi / 360) * na - 0.5;
      const j0 = Math.floor(fj);
      const tj = fj - j0;
      const ja = ((j0 % na) + na) % na;
      const jb = (((j0 + 1) % na) + na) % na;
      const at = (i: number) => grid[i][ja] * (1 - tj) + grid[i][jb] * tj;
      const cd = at(i0) * (1 - ti) + at(i1) * ti;
      row.push((cd * Math.pow(Math.cos(theta), 3)) / (d * d));
    }
    out.push(row);
  }
  return out;
}

/** The side of the square plane map at a distance: it reaches out to where a 60 degree cone round the normal would hit it. */
export function planeSizeMm(distanceMm: number): number {
  return 2 * distanceMm * Math.tan(60 * RAD);
}
