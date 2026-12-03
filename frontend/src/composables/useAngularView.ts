// What the angle views of the Results panel ask the 3D view to draw: the cut planes through the beam, angle cones, the mean beam direction
// and the light on planes in front of the exit. One shared state (the panel sets it, the 3D view reads it).
import { reactive } from "vue";

export const angularView = reactive({
  /** The exit the 3D angle views are drawn for (null: the one on the map, else the first that has beam directions). */
  detectorId: null as string | null,
  /** Azimuths (deg from the exit's U axis) of the cuts through the beam that are shown in the polar plot / intensity chart. */
  planes: [0, 90] as number[],
  /** Draw those cuts as fans on the model. */
  show3dPlanes: false,
  /** Draw wire cones (half angles) round the exit's normal. */
  showCones: false,
  coneAngles: [15, 30, 45, 60] as number[],
  /** Draw an arrow along the flux-weighted mean direction of the light. */
  showBeam: false,
  /** Draw the light on planes in front of the exit (far-field estimate) at these distances (mm). */
  showPlaneMaps: false,
  planeDistances: [500, 1500, 3000] as number[],
});

export function useAngularView() {
  return angularView;
}
