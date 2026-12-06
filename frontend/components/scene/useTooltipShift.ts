import * as THREE from "three";
import { useThree } from "@react-three/fiber";

/**
 * Horizontal pixel shift keeping a w-64 (256px) tooltip, centered on a 3D
 * point, inside the canvas. Returns 0 mid-canvas and up to +/-128px near
 * the edges, so the box never clips off-screen (the canvas container hides
 * overflow, so an unclamped tooltip at an edge commit was unreadable).
 * The tooltip div applies it as translateX(calc(-50% + shift px)).
 */
export function useTooltipShift(
  position: [number, number, number] | null,
): number {
  const camera = useThree((s) => s.camera);
  const size = useThree((s) => s.size);
  if (!position) return 0;
  const v = new THREE.Vector3(position[0], position[1], position[2]).project(
    camera,
  );
  if (v.z > 1) return 0; // behind the camera: no meaningful screen position
  const half = 128; // w-64
  const margin = 8;
  const screenX = (v.x * 0.5 + 0.5) * size.width;
  const left = screenX - half;
  const clamped = Math.min(
    Math.max(left, margin),
    size.width - half * 2 - margin,
  );
  return clamped - left;
}
