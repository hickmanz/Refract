// Draws simulation results inside the 3D view: the exit-surface map draped on the CAD and recorded ray paths.
import { onBeforeUnmount } from "vue";
import * as THREE from "three";
import type { AnalysisRayPath } from "../api";

export type RayColorMode = "led" | "flux" | "bounce" | "event" | "group" | "face";
/** One LED in the 3D view: where it emits from and along, the emitting face, and (measured ray sets) its dies. */
export interface LedMarkerItem {
  origin: number[];
  axis: number[];
  color: number;
  ex?: number[];
  ey?: number[];
  size?: number[];
  /** The centre of the emitting face (the outline is drawn around it; `origin` is that plus the placement nudge). */
  faceCenter?: number[];
  /** Draw this LED bigger (the one being edited or hovered). */
  highlight?: boolean;
  /** Measured ray sets, per channel: the bright spot and the 90 % footprint in the model, and the channel colour. */
  channels?: { color: number; spot?: number[]; footprint?: { center: number[]; half: number[] } }[];
}
/** A layer of space beside a cut plane: from the plane (`origin`) up to `thickness` mm in the direction `normal`. */
export interface Slab {
  origin: number[];
  normal: number[];
  thickness: number;
}

/** The part of the segment a→b inside the slab, or null when none of it is. */
function clipToSlab(a: number[], b: number[], s: Slab): [number[], number[]] | null {
  const d = (p: number[]) => (p[0] - s.origin[0]) * s.normal[0] + (p[1] - s.origin[1]) * s.normal[1] + (p[2] - s.origin[2]) * s.normal[2];
  const da = d(a);
  const db = d(b);
  const lo = 0;
  const hi = s.thickness;
  if ((da < lo && db < lo) || (da > hi && db > hi)) return null;
  const span = db - da;
  let t0 = 0;
  let t1 = 1;
  if (Math.abs(span) > 1e-12) {
    const ta = (lo - da) / span;
    const tb = (hi - da) / span;
    t0 = Math.max(0, Math.min(ta, tb));
    t1 = Math.min(1, Math.max(ta, tb));
    if (t0 >= t1) return null;
  }
  const at = (t: number) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  return [at(t0), at(t1)];
}

export interface RayStyle {
  /** Draw only the part of the rays that lies in this layer beside the section plane (the "ray fan"). */
  slab?: Slab | null;
  color: RayColorMode;
  density: boolean;
  /** Draw only this many segments of every ray (0 = all). */
  maxBounce: number;
  /** Cut every ray at the first time it reaches the exit surface (what happens to it afterwards does not matter for the pattern). */
  stopAtExit: boolean;
  /** The detectors (indices) that end a ray when `stopAtExit` is on; null = the first exit event of any; an empty list = none (all the detectors let the light go on). */
  stopDets?: number[] | null;
  opacity: number;
  densityGain: number;
  focusFace: number | null;
  /** In the focus-surface colouring: also draw the other segments of the rays (faint grey). */
  showOthers: boolean;
  ledColor: (key: string, led: string) => number;
  groupColor: (group: number) => number;
  eventColor: (event: number) => number;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Viewer = any;

export function useResultsOverlay(viewer: Viewer) {
  const group = new THREE.Group();
  group.name = "refract-results";
  let attached = false;
  const disposables: { dispose: () => void }[] = [];

  function attach() {
    const scene = viewer.scene.value as THREE.Scene | null;
    if (scene && !attached) {
      scene.add(group);
      attached = true;
    }
  }

  /** The section planes cut these overlays like the model itself. */
  function clippable(register: boolean) {
    const mats = group.children.map((c) => (c as THREE.Mesh).material as THREE.Material).filter(Boolean);
    if (register) viewer.registerClippableMaterials?.(mats);
    else viewer.unregisterClippableMaterials?.(mats);
  }

  function clear() {
    clearRays();
    clippable(false);
    mapMeshes.length = 0;
    for (const child of [...group.children]) group.remove(child);
    disposables.splice(0).forEach((d) => d.dispose());
  }

  /** Quads textured with canvases (row 0 of the canvas = detector v-min). */
  function setMaps(
    maps: { id?: string; corners: number[][]; normal: number[]; canvas: HTMLCanvasElement; mesh?: { positions: number[]; normals: number[]; uv: number[] }; opacity?: number }[],
    maxOffset: number,
  ) {
    attach();
    for (const m of maps) {
      const c = m.corners.map((p) => new THREE.Vector3(p[0], p[1], p[2]));
      // the push out of the face follows the size of this map, not of the whole model (a far wall must not lift a small map off its face);
      // `maxOffset` (from the model size) is only the upper limit
      const edge = Math.max(c[0].distanceTo(c[1]), c[0].distanceTo(c[3] ?? c[2]), 1e-6);
      const offset = Math.min(maxOffset, Math.max(edge * 0.003, 0.005));
      const n = new THREE.Vector3(m.normal[0], m.normal[1], m.normal[2]).normalize().multiplyScalar(offset);
      const geom = new THREE.BufferGeometry();
      if (m.mesh) {
        // unwrapped (curved) exit surface: the CAD triangles themselves, pushed out along their normals
        const pos = m.mesh.positions.map((x, i) => x + m.mesh!.normals[i] * offset);
        geom.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
        geom.setAttribute("uv", new THREE.Float32BufferAttribute(m.mesh.uv, 2));
      } else {
        const pts = [c[0], c[1], c[2], c[3]].map((p) => p.clone().add(n));
        geom.setAttribute("position", new THREE.Float32BufferAttribute(pts.flatMap((p) => [p.x, p.y, p.z]), 3));
        geom.setAttribute("uv", new THREE.Float32BufferAttribute([0, 0, 1, 0, 1, 1, 0, 1], 2));
        geom.setIndex([0, 1, 2, 0, 2, 3]);
      }
      const tex = new THREE.CanvasTexture(m.canvas);
      tex.flipY = false;
      tex.colorSpace = THREE.SRGBColorSpace;
      tex.magFilter = THREE.NearestFilter;
      // The map is a surface like any other: depth-tested and depth-writing, drawn in the opaque pass. It only needs to win against
      // the CAD face it lies on: the small push out along the normal (`offset`) does most of that, so the depth bias is kept tiny
      // (a large one scales with the slope of the surface and pulled the map in front of nearby geometry).
      // It must NOT be a transparent material: the rays, the see-through parts and the markers are transparent and do not write depth,
      // so a transparent map is drawn after them and paints over them even where they are in front of it. In the opaque pass the map
      // writes its depth first, and whatever lies behind it is hidden while whatever lies in front is blended on top. `alphaTest`
      // drops texels without data so that they neither show nor hide anything.
      // a see-through map (the light on a plane in the air) must not hide the model behind it, and is not a surface to put markers on
      const seeThrough = m.opacity !== undefined && m.opacity < 1;
      const mat = seeThrough
        ? new THREE.MeshBasicMaterial({ map: tex, side: THREE.DoubleSide, transparent: true, opacity: m.opacity, depthTest: true, depthWrite: false, toneMapped: false })
        : new THREE.MeshBasicMaterial({ map: tex, side: THREE.DoubleSide, transparent: false, alphaTest: 0.5, depthTest: true, depthWrite: true, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1, toneMapped: false });
      const mesh = new THREE.Mesh(geom, mat);
      mesh.renderOrder = seeThrough ? 13 : 12;
      mesh.raycast = () => {};
      group.add(mesh);
      if (!seeThrough) mapMeshes.push({ mesh, id: m.id ?? "", edge });
      disposables.push(geom, mat, tex);
    }
    clippable(true);
  }

  /** The maps that are on the model (they do not take part in the normal picking: see `pickMap`). */
  const mapMeshes: { mesh: THREE.Mesh; id: string; edge: number }[] = [];

  /**
   * Where the cursor is on a map: the detector, u / v as fractions of the map (v up), the point in the model and the size of the map.
   * `occludedBy` is the distance to the first thing of the model under the cursor: a map behind it is not picked.
   */
  function pickMap(event: MouseEvent | PointerEvent, occludedBy?: number): { detector: string; u: number; v: number; point: number[]; size: number } | null {
    const camera = viewer.camera.value as THREE.Camera | null;
    const el = ((viewer.renderer?.value as THREE.WebGLRenderer | null)?.domElement ?? null) as HTMLElement | null;
    if (!camera || !el || !mapMeshes.length) return null;
    group.updateMatrixWorld(true);
    camera.updateMatrixWorld(true);
    const rect = el.getBoundingClientRect();
    const ndc = new THREE.Vector2(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
    const ray = new THREE.Raycaster();
    ray.setFromCamera(ndc, camera);
    let best: { d: number; entry: (typeof mapMeshes)[number]; uv: THREE.Vector2; point: THREE.Vector3 } | null = null;
    for (const entry of mapMeshes) {
      const hits: THREE.Intersection[] = [];
      THREE.Mesh.prototype.raycast.call(entry.mesh, ray, hits); // the map's own raycast is switched off so that it never blocks the picking of faces
      for (const h of hits) {
        if (h.uv && (!best || h.distance < best.d)) best = { d: h.distance, entry, uv: h.uv.clone(), point: h.point.clone() };
      }
    }
    if (!best) return null;
    const slack = Math.max(best.entry.edge * 0.02, 0.05);
    if (occludedBy !== undefined && best.d > occludedBy + slack) return null;
    return { detector: best.entry.id, u: THREE.MathUtils.clamp(best.uv.x, 0, 1), v: THREE.MathUtils.clamp(best.uv.y, 0, 1), point: best.point.toArray(), size: best.entry.edge };
  }

  const MARKER_DOT_PX = 5; // radius of a marker dot on the screen
  const MARKER_LABEL_PX = 24; // height of a marker label on the screen
  /** The length in the model that is px pixels long on the screen at t (perspective or orthographic). */
  function pixelsToWorld(renderer: THREE.WebGLRenderer, camera: THREE.Camera, at: THREE.Vector3, px: number): number {
    const heightPx = renderer.domElement.clientHeight || 1;
    let worldHeight: number;
    if ((camera as THREE.PerspectiveCamera).isPerspectiveCamera) {
      const cam = camera as THREE.PerspectiveCamera;
      worldHeight = 2 * Math.tan(THREE.MathUtils.degToRad(cam.fov) / 2) * Math.max(at.distanceTo(cam.position), 1e-6);
    } else {
      const cam = camera as THREE.OrthographicCamera;
      worldHeight = (cam.top - cam.bottom) / (cam.zoom || 1);
    }
    return (worldHeight * px) / heightPx;
  }

  /** The dots the user left on the map, each with its value as a label. They are drawn on top of everything (depth test off). */
  function setMarkers(items: { point: number[]; size: number; label: string }[]) {
    attach();
    for (const it of items) {
      const p = new THREE.Vector3(it.point[0], it.point[1], it.point[2]);

      // the dot and the label keep the same size on the screen (in pixels) at any zoom: each is rescaled just before it is drawn
      const dotGeom = new THREE.SphereGeometry(1, 14, 10);
      const dotMat = new THREE.MeshBasicMaterial({ color: 0xffffff, depthTest: false, transparent: true });
      const dot = new THREE.Mesh(dotGeom, dotMat);
      const rimGeom = new THREE.SphereGeometry(1, 14, 10);
      const rimMat = new THREE.MeshBasicMaterial({ color: 0x111111, side: THREE.BackSide, depthTest: false, transparent: true });
      const rim = new THREE.Mesh(rimGeom, rimMat);
      for (const [m, px] of [[dot, MARKER_DOT_PX], [rim, MARKER_DOT_PX * 1.45]] as [THREE.Mesh, number][]) {
        m.position.copy(p);
        m.raycast = () => {};
        m.onBeforeRender = (renderer, _scene, camera) => {
          m.scale.setScalar(pixelsToWorld(renderer, camera, m.position, px));
          m.updateMatrixWorld();
        };
      }
      rim.renderOrder = 15;
      dot.renderOrder = 16;
      group.add(rim, dot);
      disposables.push(dotGeom, dotMat, rimGeom, rimMat);

      // the label: a sprite with the value, beside the dot
      // drawn at the size it has on the screen (in device pixels), so one texel is one screen pixel and the text stays sharp
      const labelPx = Math.round(MARKER_LABEL_PX * Math.min(window.devicePixelRatio || 1, 3));
      const pad = Math.round(labelPx * 0.2);
      const fontPx = Math.round(labelPx * 0.6);
      const cv = document.createElement("canvas");
      const ctx = cv.getContext("2d")!;
      ctx.font = `400 ${fontPx}px sans-serif`;
      cv.width = Math.ceil(ctx.measureText(it.label).width) + pad * 2;
      cv.height = fontPx + pad * 2;
      ctx.font = `400 ${fontPx}px sans-serif`;
      ctx.fillStyle = "rgba(17,17,17,0.88)";
      ctx.beginPath();
      ctx.roundRect(0, 0, cv.width, cv.height, labelPx * 0.2);
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.textBaseline = "middle";
      ctx.fillText(it.label, pad, cv.height / 2 + 2);
      const tex = new THREE.CanvasTexture(cv);
      tex.colorSpace = THREE.SRGBColorSpace;
      tex.generateMipmaps = false; // mipmaps would soften the text
      tex.minFilter = THREE.LinearFilter;
      tex.magFilter = THREE.LinearFilter;
      const spriteMat = new THREE.SpriteMaterial({ map: tex, depthTest: false, transparent: true, toneMapped: false });
      const sprite = new THREE.Sprite(spriteMat);
      const aspect = cv.width / cv.height;
      sprite.center.set(-0.08, -0.15); // up and to the right of the dot
      sprite.position.copy(p);
      sprite.onBeforeRender = (renderer, _scene, camera) => {
        const h = pixelsToWorld(renderer, camera, sprite.position, MARKER_LABEL_PX);
        sprite.scale.set(h * aspect, h, 1);
        sprite.updateMatrixWorld();
      };
      sprite.renderOrder = 17;
      sprite.raycast = () => {};
      group.add(sprite);
      disposables.push(tex, spriteMat);
    }
  }

  /**
   * Two arrows at the origin corner of a map (red: u, the map's left-to-right; green: v, the map's bottom-to-top), so the
   * orientation of the 2D maps can be matched with what the 3D view shows. Drawn on top of the model.
   */
  function setMapAxes(maps: { corners: number[][]; normal: number[] }[]) {
    attach();
    for (const m of maps) {
      const [c0, c1, , c3] = m.corners.map((p) => new THREE.Vector3(p[0], p[1], p[2]));
      const du = c1.clone().sub(c0);
      const dv = c3.clone().sub(c0);
      const len = Math.max(Math.min(du.length(), dv.length()), Math.max(du.length(), dv.length()) * 0.1);
      const n = new THREE.Vector3(m.normal[0], m.normal[1], m.normal[2]).normalize();
      const origin = c0.clone().addScaledVector(du.clone().normalize(), len * 0.15).addScaledVector(dv.clone().normalize(), len * 0.15).addScaledVector(n, len * 0.05);
      for (const [dir, color] of [
        [du, 0xef4444],
        [dv, 0x22c55e],
      ] as [THREE.Vector3, number][]) {
        const arrow = new THREE.ArrowHelper(dir.clone().normalize(), origin, len, color, len * 0.4, len * 0.28);
        for (const part of [arrow.line, arrow.cone] as THREE.Mesh[]) {
          const mat = part.material as THREE.Material;
          mat.depthTest = false;
          mat.depthWrite = false;
          mat.transparent = true; // drawn in the same pass as the map, after it (renderOrder), so the map cannot cover them
          part.renderOrder = 14;
          part.raycast = () => {};
          disposables.push(part.geometry, mat);
        }
        group.add(arrow);
      }
    }
  }

  /**
   * The angle views on the model: cuts through the beam as translucent fans (each with its colour), wire cones round the normal and an
   * arrow along the mean direction of the light. All are measured from the middle of the exit (`origin`), with the exit's frame
   * (`u`, `v`, `n`); `length` is how far they reach (model units); a cut at azimuth phi lies in the plane of n and cos(phi) u + sin(phi) v.
   */
  function setAngleGuides(g: { origin: number[]; u: number[]; v: number[]; n: number[]; length: number; planes: { azimuth: number; color: number; profile?: { theta: number[]; r: number[] } }[]; cones: number[]; coneLabels?: string[]; beam: number[] | null }) {
    attach();
    const O = new THREE.Vector3(g.origin[0], g.origin[1], g.origin[2]);
    const U = new THREE.Vector3(g.u[0], g.u[1], g.u[2]).normalize();
    const V = new THREE.Vector3(g.v[0], g.v[1], g.v[2]).normalize();
    const N = new THREE.Vector3(g.n[0], g.n[1], g.n[2]).normalize();
    const L = g.length;
    const dirAt = (theta: number, phi: number) =>
      N.clone().multiplyScalar(Math.cos(theta)).addScaledVector(U, Math.sin(theta) * Math.cos(phi)).addScaledVector(V, Math.sin(theta) * Math.sin(phi));
    const place = (obj: THREE.Object3D & { material: THREE.Material | THREE.Material[]; geometry: THREE.BufferGeometry }, order = 14) => {
      const mat = obj.material as THREE.Material;
      mat.depthWrite = false;
      mat.transparent = true;
      obj.renderOrder = order;
      obj.raycast = () => {};
      disposables.push(obj.geometry, mat);
      group.add(obj);
    };
    const line = (pts: THREE.Vector3[], color: number, opacity: number, loop = false) => {
      const geom = new THREE.BufferGeometry().setFromPoints(pts);
      const mat = new THREE.LineBasicMaterial({ color, opacity, transparent: true, depthTest: true });
      place(loop ? new THREE.LineLoop(geom, mat) : new THREE.Line(geom, mat));
    };
    // faint reference fan (half circle) so the lobe has a scale, then the lobe itself: radius = intensity in that direction
    for (const p of g.planes) {
      const phi = (p.azimuth * Math.PI) / 180;
      const at = (th: number, r: number) => O.clone().addScaledVector(N.clone().multiplyScalar(Math.cos(th)).addScaledVector(U, Math.sin(th) * Math.cos(phi)).addScaledVector(V, Math.sin(th) * Math.sin(phi)), L * r);
      const rim: THREE.Vector3[] = [];
      for (let k = -30; k <= 30; k++) rim.push(at((k / 30) * (Math.PI / 2) * 0.98, 1));
      line(rim, p.color, 0.25);
      const prof = p.profile;
      if (!prof || prof.theta.length < 2) continue;
      const lobe = prof.theta.map((t, i) => at((t * Math.PI) / 180, Math.max(0.005, prof.r[i])));
      const pos: number[] = [];
      for (let k = 0; k < lobe.length - 1; k++) pos.push(O.x, O.y, O.z, lobe[k].x, lobe[k].y, lobe[k].z, lobe[k + 1].x, lobe[k + 1].y, lobe[k + 1].z);
      const fg = new THREE.BufferGeometry();
      fg.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
      place(new THREE.Mesh(fg, new THREE.MeshBasicMaterial({ color: p.color, opacity: 0.3, transparent: true, side: THREE.DoubleSide, depthWrite: false })), 13);
      line([O.clone(), ...lobe, O.clone()], p.color, 1);
    }
    const label = (text: string, pos: THREE.Vector3) => {
      const cv = document.createElement("canvas");
      cv.width = 256;
      cv.height = 48;
      const cx = cv.getContext("2d")!;
      cx.fillStyle = "rgba(20,20,24,0.8)";
      cx.fillRect(0, 0, 256, 48);
      cx.fillStyle = "#fbbf24";
      cx.font = "bold 26px sans-serif";
      cx.textAlign = "center";
      cx.textBaseline = "middle";
      cx.fillText(text, 128, 25);
      const mat = new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(cv), depthTest: false, transparent: true, toneMapped: false });
      const sp = new THREE.Sprite(mat);
      sp.position.copy(pos);
      sp.scale.set(L * 0.32, L * 0.06, 1);
      sp.renderOrder = 16;
      sp.raycast = () => {};
      disposables.push(mat, mat.map as THREE.Texture);
      group.add(sp);
    };
    g.cones.forEach((deg, ci) => {
      const th = (deg * Math.PI) / 180;
      const ring: THREE.Vector3[] = [];
      for (let k = 0; k < 96; k++) ring.push(O.clone().addScaledVector(dirAt(th, (k / 96) * Math.PI * 2), L));
      line(ring, 0xf59e0b, 0.9, true);
      for (let k = 0; k < 4; k++) line([O.clone(), ring[k * 24].clone()], 0xf59e0b, 0.35);
      const txt = g.coneLabels?.[ci] ?? `${deg}°`;
      label(txt, ring[0].clone());
    });    if (g.beam) {
      const dir = new THREE.Vector3(g.beam[0], g.beam[1], g.beam[2]).normalize();
      const arrow = new THREE.ArrowHelper(dir, O, L * 1.05, 0xe11d48, L * 0.09, L * 0.05);
      for (const part of [arrow.line, arrow.cone] as THREE.Mesh[]) {
        const mat = part.material as THREE.Material;
        mat.depthTest = false;
        mat.depthWrite = false;
        mat.transparent = true;
        part.renderOrder = 15;
        part.raycast = () => {};
        disposables.push(part.geometry, mat);
      }
      group.add(arrow);
    }
  }

  /**
   * One blue arrow per receiver detector: from the middle of its map towards the viewer (the axis of the viewing cone), so the
   * direction in which the reflected light is measured can be seen on the model. `size` is the length of the arrow (model units).
   */
  function setViewArrows(items: { origin: number[]; view: number[]; size: number }[]) {
    attach();
    for (const it of items) {
      const dir = new THREE.Vector3(it.view[0], it.view[1], it.view[2]).normalize();
      const origin = new THREE.Vector3(it.origin[0], it.origin[1], it.origin[2]);
      const arrow = new THREE.ArrowHelper(dir, origin, it.size, 0x3b82f6, it.size * 0.22, it.size * 0.14);
      for (const part of [arrow.line, arrow.cone] as THREE.Mesh[]) {
        const mat = part.material as THREE.Material;
        mat.depthTest = false;
        mat.depthWrite = false;
        mat.transparent = true;
        part.renderOrder = 14;
        part.raycast = () => {};
        disposables.push(part.geometry, mat);
      }
      group.add(arrow);
    }
  }

  /**
   * Replayed rays with a colour per segment. A segment runs from vertex k to vertex k+1 of a path; the colour comes from the
   * weight, the bounce number, the event at its end, the surface it left or the LED. `focusFace` colours the segments that
   * arrive at / leave that CAD face and greys out the rest. `maxBounce` draws only the first segments of every ray (0 = all).
   * In density mode the segments add up (additive blending, no depth test) so crowded channels glow.
   */
  let rayObject: THREE.LineSegments | null = null;
  /** Remove the replayed rays only (the map and the LED markers stay). */
  function clearRays() {
    if (!rayObject) return;
    viewer.unregisterClippableMaterials?.([rayObject.material as THREE.Material]);
    group.remove(rayObject);
    rayObject.geometry.dispose();
    (rayObject.material as THREE.Material).dispose();
    rayObject = null;
  }

  function setRays(paths: AnalysisRayPath[], style: RayStyle) {
    attach();
    clearRays();
    const pos: number[] = [];
    const col: number[] = [];
    const tmp = new THREE.Color();
    const maxLen = Math.max(2, ...paths.map((p) => p.points.length));
    const dim = style.density ? style.densityGain : 1;
    for (const p of paths) {
      const m = p.points.length;
      let last = style.maxBounce > 0 ? Math.min(m - 1, style.maxBounce) : m - 1;
      if (style.stopAtExit) {
        // EV_EXIT = 8. A ray that passes one detector can arrive at another later: cut it at the detectors that count here.
        // (a list of detectors that end the ray: a ray that arrives only on detectors that let the light go on is drawn to its end)
        const dets = style.stopDets;
        const at = dets && p.det ? p.event.findIndex((e, i) => e === 8 && dets.includes(p.det![i])) : p.event.indexOf(8);
        if (at > 0) last = Math.min(last, at);
      }
      for (let k = 0; k < last; k++) {
        const w = p.w[k] ?? 1;
        let faded = 1;
        switch (style.color) {
          case "led":
            tmp.setHex(style.ledColor(p.key, p.led));
            break;
          case "flux": {
            const t = Math.min(1, Math.max(0, 1 + Math.log10(Math.max(w, 1e-3)) / 3));
            tmp.setHSL((1 - t) * 0.66, 1, 0.5);
            break;
          }
          case "bounce":
            tmp.setHSL((1 - k / Math.max(maxLen - 2, 1)) * 0.72, 1, 0.5);
            break;
          case "event":
            tmp.setHex(style.eventColor(p.event[k + 1] ?? 9));
            break;
          case "group":
            tmp.setHex(k === 0 ? 0xe5e7eb : style.groupColor(p.group[k] ?? -1));
            break;
          case "face": {
            const f = style.focusFace;
            if (f !== null && p.gface[k + 1] === f) tmp.setHex(0x06b6d4);
            else if (f !== null && p.gface[k] === f) tmp.setHex(0xf97316);
            else if (style.showOthers) {
              tmp.setHex(0x9ca3af);
              faded = 0.25;
            } else continue; // the rest of the ray is not drawn: only what arrives at / leaves the surface
            break;
          }
        }
        const gain = (style.density ? 0.25 + 0.75 * Math.min(1, Math.sqrt(Math.max(w, 0))) : 1) * dim * faded;
        let a = p.points[k];
        let b = p.points[k + 1];
        if (style.slab) {
          const c = clipToSlab(a, b, style.slab);
          if (!c) continue;
          [a, b] = c;
        }
        pos.push(...a, ...b);
        col.push(tmp.r * gain, tmp.g * gain, tmp.b * gain, tmp.r * gain, tmp.g * gain, tmp.b * gain);
      }
    }
    if (!pos.length) return;
    const geom = new THREE.BufferGeometry();
    geom.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    geom.setAttribute("color", new THREE.Float32BufferAttribute(col, 3));
    const mat = new THREE.LineBasicMaterial({
      vertexColors: true,
      transparent: true,
      opacity: style.density ? 1 : style.opacity,
      blending: style.density ? THREE.AdditiveBlending : THREE.NormalBlending,
      depthTest: !style.density,
      depthWrite: false,
    });
    const lines = new THREE.LineSegments(geom, mat);
    lines.renderOrder = 11;
    lines.raycast = () => {};
    group.add(lines);
    rayObject = lines;
    viewer.registerClippableMaterials?.([mat]);
  }

  /**
   * One marker per LED: an outline of the emitting area on the emitter face and a slim arrow from its centre along the
   * emission axis. The arrow is sized from the emitter (about 1.5 x its larger side), not from the model.
   * `diag` (model diagonal) only bounds the size and is the fallback when the emitter size is unknown.
   */
  function setLedMarkers(items: LedMarkerItem[], diag: number) {
    attach();
    const V = (a: number[]) => new THREE.Vector3(a[0], a[1], a[2]);
    for (const it of items) {
      const axis = V(it.axis).normalize();
      const origin = V(it.origin);
      const emitter = it.size && it.size.length >= 2 && it.size[0] > 0 && it.size[1] > 0 ? Math.max(it.size[0], it.size[1]) : 0;
      const len = THREE.MathUtils.clamp(emitter > 0 ? emitter * 1.5 : diag * 0.01, diag * 0.004, diag * 0.05);
      const quat = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 1, 0), axis);
      const hi = it.highlight ? 1.7 : 1; // the LED being edited is drawn bigger

      const headLen = len * 0.3;
      const shaftLen = len - headLen;
      const shaftGeom = new THREE.CylinderGeometry(len * 0.035 * hi, len * 0.035 * hi, shaftLen, 8);
      const shaftMat = new THREE.MeshBasicMaterial({ color: it.color });
      const shaft = new THREE.Mesh(shaftGeom, shaftMat);
      shaft.position.copy(origin).addScaledVector(axis, shaftLen / 2);
      shaft.quaternion.copy(quat);
      const headGeom = new THREE.ConeGeometry(len * 0.11 * hi, headLen, 12);
      const headMat = new THREE.MeshBasicMaterial({ color: it.color });
      const head = new THREE.Mesh(headGeom, headMat);
      head.position.copy(origin).addScaledVector(axis, shaftLen + headLen / 2);
      head.quaternion.copy(quat);
      for (const m of [shaft, head]) {
        m.raycast = () => {};
        m.renderOrder = 11;
        group.add(m);
      }
      disposables.push(shaftGeom, shaftMat, headGeom, headMat);

      const lift = axis.clone().multiplyScalar(len * 0.01); // keep drawings off the face (no z-fighting)
      const addLoop = (corners: THREE.Vector3[], color: number, opacity = 1) => {
        const geom = new THREE.BufferGeometry().setFromPoints(corners.map((p) => p.clone().add(lift)));
        const mat = new THREE.LineBasicMaterial({ color, transparent: opacity < 1, opacity });
        const loop = new THREE.LineLoop(geom, mat);
        loop.raycast = () => {};
        loop.renderOrder = 11;
        group.add(loop);
        disposables.push(geom, mat);
      };
      if (emitter > 0 && it.ex && it.ey && it.size) {
        const ex = V(it.ex).multiplyScalar(it.size[0] / 2);
        const ey = V(it.ey).multiplyScalar(it.size[1] / 2);
        const centre = it.faceCenter ? V(it.faceCenter) : origin; // the outline is the emitting face, the arrow starts at the (nudged) LED origin
        const corners = [centre.clone().sub(ex).sub(ey), centre.clone().add(ex).sub(ey), centre.clone().add(ex).add(ey), centre.clone().sub(ex).add(ey)];
        addLoop(corners, it.color);
        if (it.highlight) {
          const grow = (k: number) => corners.map((p) => centre.clone().add(p.clone().sub(centre).multiplyScalar(k)));
          addLoop(grow(1.08), 0xffffff, 0.9);
        }
      }

      // the measured sources: the 90 % footprint of each channel and a dot at its bright spot (the die)
      const unit = emitter > 0 ? emitter : len / 1.5;
      for (const ch of it.channels ?? []) {
        if (ch.footprint && it.ex && it.ey) {
          const c = V(ch.footprint.center);
          const hx = V(it.ex).multiplyScalar(ch.footprint.half[0]);
          const hy = V(it.ey).multiplyScalar(ch.footprint.half[1]);
          addLoop([c.clone().sub(hx).sub(hy), c.clone().add(hx).sub(hy), c.clone().add(hx).add(hy), c.clone().sub(hx).add(hy)], ch.color, 0.45);
        }
        if (ch.spot) {
          const r = unit * 0.05 * hi;
          const geom = new THREE.SphereGeometry(r, 14, 10);
          const mat = new THREE.MeshBasicMaterial({ color: ch.color });
          const dot = new THREE.Mesh(geom, mat);
          dot.position.copy(V(ch.spot)).add(lift.clone().multiplyScalar(2));
          dot.raycast = () => {};
          dot.renderOrder = 12;
          group.add(dot);
          const ringGeom = new THREE.SphereGeometry(r * 1.35, 14, 10);
          const ringMat = new THREE.MeshBasicMaterial({ color: 0x111111, side: THREE.BackSide }); // a dark rim so the dot reads on any surface
          const ring = new THREE.Mesh(ringGeom, ringMat);
          ring.position.copy(dot.position);
          ring.raycast = () => {};
          ring.renderOrder = 11;
          group.add(ring);
          disposables.push(geom, mat, ringGeom, ringMat);
        }
      }

      // the LED's own axes (X red, Y green) where the rays are placed from: they show which way a rotated or off-centre LED sits
      if (it.channels?.length && it.ex && it.ey) {
        const alen = unit * 0.7 * hi;
        for (const [dir, color] of [[it.ex, 0xef4444], [it.ey, 0x22c55e]] as [number[], number][]) {
          const arrow = new THREE.ArrowHelper(V(dir).normalize(), origin.clone().add(lift.clone().multiplyScalar(3)), alen, color, alen * 0.28, alen * 0.14);
          arrow.traverse((o) => {
            (o as THREE.Mesh).raycast = () => {};
            (o as THREE.Mesh).renderOrder = 12;
          });
          group.add(arrow);
          disposables.push(arrow.line.geometry, arrow.cone.geometry, arrow.line.material as THREE.Material, arrow.cone.material as THREE.Material);
        }
      }
    }
    clippable(true);
  }

  /**
   * The flux through a section plane, as a quad on the plane (transparent where no light passes). It lives apart from the
   * rest of the overlay (it is not rebuilt with it) and is not cut by the section planes, so it stays on the cut.
   */
  let sliceMesh: THREE.Mesh | null = null;
  function clearSlice() {
    if (!sliceMesh) return;
    sliceMesh.removeFromParent();
    sliceMesh.geometry.dispose();
    const mat = sliceMesh.material as THREE.MeshBasicMaterial;
    mat.map?.dispose();
    mat.dispose();
    sliceMesh = null;
  }
  function setSlice(s: { corners: number[][]; normal: number[]; canvas: HTMLCanvasElement } | null, lift: number) {
    clearSlice();
    const scene = viewer.scene.value as THREE.Scene | null;
    if (!s || !scene) return;
    const n = new THREE.Vector3(s.normal[0], s.normal[1], s.normal[2]).normalize().multiplyScalar(lift);
    const pts = s.corners.map((p) => new THREE.Vector3(p[0], p[1], p[2]).add(n));
    const geom = new THREE.BufferGeometry();
    geom.setAttribute("position", new THREE.Float32BufferAttribute(pts.flatMap((p) => [p.x, p.y, p.z]), 3));
    geom.setAttribute("uv", new THREE.Float32BufferAttribute([0, 0, 1, 0, 1, 1, 0, 1], 2));
    geom.setIndex([0, 1, 2, 0, 2, 3]);
    const tex = new THREE.CanvasTexture(s.canvas);
    tex.flipY = false;
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.magFilter = THREE.LinearFilter;
    const mat = new THREE.MeshBasicMaterial({ map: tex, side: THREE.DoubleSide, transparent: true, polygonOffset: true, polygonOffsetFactor: -8, polygonOffsetUnits: -8, toneMapped: false, depthWrite: false });
    sliceMesh = new THREE.Mesh(geom, mat);
    sliceMesh.renderOrder = 13;
    sliceMesh.raycast = () => {};
    scene.add(sliceMesh);
  }

  onBeforeUnmount(() => {
    clear();
    clearSlice();
    group.removeFromParent();
  });

  return { clear, clearRays, setMaps, pickMap, setMarkers, setMapAxes, setViewArrows, setAngleGuides, setRays, setLedMarkers, setSlice, clearSlice };
}
