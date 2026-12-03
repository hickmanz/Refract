// Helpers for LEDs that have measured ray sets: the colour of a channel, where its dies lie in the LED's own frame, and the
// 2D frame a rotated / flipped LED has relative to the face it sits on.
import type { LedChannel, LedModel, LedPlacement } from "../api";

/** Peak wavelength (nm) of a channel's spectrum, for its colour. */
export function peakNm(spectrum: { type: string; [k: string]: unknown } | undefined): number {
  if (!spectrum) return 550;
  if (spectrum.type === "gaussian") return Number(spectrum.peak) || 550;
  if (spectrum.type === "table" && Array.isArray(spectrum.lambda) && Array.isArray(spectrum.values)) {
    let best = 0;
    (spectrum.values as number[]).forEach((v, i) => {
      if (v > (spectrum.values as number[])[best]) best = i;
    });
    return Number((spectrum.lambda as number[])[best]) || 550;
  }
  return 570; // a phosphor white: draw it yellowish-white
}

/** A display colour (#rrggbb) for a wavelength (the usual piecewise approximation, slightly darkened at the ends). */
export function nmToHex(nm: number): string {
  let r = 0;
  let g = 0;
  let b = 0;
  if (nm < 440) { r = -(nm - 440) / 60; b = 1; }
  else if (nm < 490) { g = (nm - 440) / 50; b = 1; }
  else if (nm < 510) { g = 1; b = -(nm - 510) / 20; }
  else if (nm < 580) { r = (nm - 510) / 70; g = 1; }
  else if (nm < 645) { r = 1; g = -(nm - 645) / 65; }
  else { r = 1; }
  const f = nm < 420 ? 0.35 + (0.65 * (nm - 380)) / 40 : nm > 700 ? 0.35 + (0.65 * (780 - nm)) / 80 : 1;
  const c = (v: number) => Math.round(255 * Math.pow(Math.max(0, Math.min(1, v * f)), 0.8));
  return `#${[c(r), c(g), c(b)].map((v) => v.toString(16).padStart(2, "0")).join("")}`;
}
export const hexToInt = (hex: string) => parseInt(hex.replace("#", ""), 16);

export const hasRaySource = (ch: LedChannel) => ch.source?.type === "rays";
export const hasRaySet = (model: LedModel | undefined) => !!model?.channels.some((c) => hasRaySource(c) && !!c.source?.count);

/** One channel's dies in the LED's own frame (mm, after the shift): its brightest spot and its footprint. */
export interface ChannelSpot {
  id: string;
  name: string;
  color: string;
  spot: [number, number] | null;
  footprint: { center: [number, number]; half: [number, number] } | null;
}
export function channelSpots(model: LedModel | undefined): ChannelSpot[] {
  if (!model) return [];
  return model.channels.flatMap((ch) => {
    const s = ch.source;
    if (!s || s.type !== "rays" || !s.count) return [];
    const sh = s.shift ?? [0, 0];
    const p = (v: number[]) => [v[0] - sh[0], v[1] - sh[1]] as [number, number];
    return [
      {
        id: ch.id,
        name: ch.name || ch.id,
        color: nmToHex(peakNm(ch.spectrum)),
        spot: s.spot ? p(s.spot) : s.centroid ? p(s.centroid) : null,
        footprint: s.footprint ? { center: p(s.footprint.center), half: [s.footprint.half[0], s.footprint.half[1]] as [number, number] } : null,
      },
    ];
  });
}

/** The LED's x and y axes in the coordinates of the face it sits on (x right, y up seen from outside), for a placement. */
export function ledFrame(place: Pick<LedPlacement, "rotation_deg" | "flip">): { ex: [number, number]; ey: [number, number] } {
  const rot = ((place.rotation_deg ?? 0) * Math.PI) / 180;
  const c = Math.cos(rot);
  const s = Math.sin(rot);
  const ex0: [number, number] = [1, 0];
  const ey0: [number, number] = [0, place.flip ? -1 : 1]; // flipping turns the LED over about its x axis
  return {
    ex: [c * ex0[0] + s * ey0[0], c * ex0[1] + s * ey0[1]],
    ey: [-s * ex0[0] + c * ey0[0], -s * ex0[1] + c * ey0[1]],
  };
}

/** "R, G, B" - the channels in the order their dies appear along the LED's +x (left to right), or "" when they are not apart. */
export function dieOrder(spots: ChannelSpot[]): string {
  const withSpot = spots.filter((s) => s.spot);
  if (withSpot.length < 2) return "";
  const xs = withSpot.map((s) => s.spot![0]);
  if (Math.max(...xs) - Math.min(...xs) < 0.05) return "";
  return [...withSpot].sort((a, b) => a.spot![0] - b.spot![0]).map((s) => s.id).join(", ");
}
