/**
 * Boustrophedon (serpentine) bed-mesh probe grid — one implementation shared
 * by the gcode simulator and the macro designer (D-16).
 *
 * Both callers previously carried identical copies (the simulator's rounded
 * x/y to 3 decimals, the designer's did not); `options.round` preserves
 * each caller's output verbatim.
 */
import type { SimulationPoint } from '../types/macroDesigner';

export function interpolateMeshPoints(
  meshMin: [number, number],
  meshMax: [number, number],
  probeCount: [number, number],
  options: { round?: boolean } = {},
): SimulationPoint[] {
  const xCount = Math.max(1, Math.round(probeCount[0]));
  const yCount = Math.max(1, Math.round(probeCount[1]));
  const round = options.round === true;
  const points: SimulationPoint[] = [];

  for (let yIndex = 0; yIndex < yCount; yIndex += 1) {
    const y = yCount === 1
      ? meshMin[1]
      : meshMin[1] + ((meshMax[1] - meshMin[1]) * yIndex) / (yCount - 1);
    // Klipper probes in boustrophedon (serpentine) order: odd rows are reversed
    const reversed = yIndex % 2 !== 0;

    for (let i = 0; i < xCount; i += 1) {
      const xIndex = reversed ? (xCount - 1 - i) : i;
      const x = xCount === 1
        ? meshMin[0]
        : meshMin[0] + ((meshMax[0] - meshMin[0]) * xIndex) / (xCount - 1);
      points.push({
        x: round ? Math.round(x * 1000) / 1000 : x,
        y: round ? Math.round(y * 1000) / 1000 : y,
        label: `${xIndex + 1},${yIndex + 1}`,
      });
    }
  }

  return points;
}
