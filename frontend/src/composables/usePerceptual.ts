import { ref, watch } from "vue";

/**
 * Shared state of the "perceptual" colour scale of the exit maps: colours show the value as a fraction of the mean (not 0..max),
 * and everything within `band` of the mean is drawn neutral grey ("not noticeable"). Shared by the results map and the 3D model.
 */
const KEY = "lightsim.perceptual";
function load(): { on: boolean; band: number; lock: boolean } {
  try {
    const j = JSON.parse(localStorage.getItem(KEY) ?? "{}");
    return { on: !!j.on, band: [0.05, 0.1, 0.2].includes(j.band) ? j.band : 0.1, lock: !!j.lock };
  } catch {
    return { on: false, band: 0.1, lock: false };
  }
}
const init = load();
const on = ref(init.on);
const band = ref(init.band);
/** Absolute view only: keep the colour-scale maximum of the first map so colours stay comparable between runs. */
const lock = ref(init.lock);
const lockedMax = ref<number | null>(null);
watch([on, band, lock], () => {
  try {
    localStorage.setItem(KEY, JSON.stringify({ on: on.value, band: band.value, lock: lock.value }));
  } catch {
    /* storage not available */
  }
  if (!lock.value) lockedMax.value = null;
});

export function usePerceptual() {
  return { on, band, lock, lockedMax };
}

/** Shape passed to drawMap / HeatMap. */
export interface PerceptualOpts {
  mean: number;
  band: number;
}

/**
 * Fraction of valid pixels within `band` of the mean, and the largest local step: the biggest relative difference between a pixel
 * and its neighbours 2 px away, as a fraction of the mean.
 */
export function visibility(values: number[][], valid: number[][] | null, mean: number, band: number) {
  const nv = values.length;
  const nu = values[0]?.length ?? 0;
  let n = 0;
  let within = 0;
  let step = 0;
  if (!(mean > 0)) return { within: 1, worstStep: 0, n: 0 };
  const ok = (y: number, x: number) => y >= 0 && x >= 0 && y < nv && x < nu && (!valid || !!valid[y][x]);
  for (let y = 0; y < nv; y++) {
    for (let x = 0; x < nu; x++) {
      if (!ok(y, x)) continue;
      const v = values[y][x];
      n++;
      if (Math.abs(v / mean - 1) <= band) within++;
      for (const [dy, dx] of [[0, 2], [2, 0]]) {
        if (ok(y + dy, x + dx)) step = Math.max(step, Math.abs(values[y + dy][x + dx] - v) / mean);
      }
    }
  }
  return { within: n ? within / n : 1, worstStep: step, n };
}
