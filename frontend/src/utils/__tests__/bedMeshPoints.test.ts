/**
 * D-16 parity: the gcode simulator's rectangular bed-mesh grid (rounds x/y
 * to 3 decimals) and the macro designer's grid (no rounding) used to be two
 * copies of the same boustrophedon algorithm. Both now call
 * utils/bedMeshPoints.interpolateMeshPoints with { round } carrying each
 * caller's exact output; this test compares the two modes directly.
 */
import { describe, expect, it } from 'vitest';
import { interpolateMeshPoints } from '../bedMeshPoints';

describe('interpolateMeshPoints (D-16 simulator/designer parity)', () => {
  it('walks rows in boustrophedon order (odd rows reversed)', () => {
    const pts = interpolateMeshPoints([20, 20], [220, 220], [3, 3]);
    expect(pts.map((p) => p.label)).toEqual([
      '1,1', '2,1', '3,1',
      '3,2', '2,2', '1,2',
      '1,3', '2,3', '3,3',
    ]);
    // row 2 starts at the right edge
    expect(pts[3].x).toBe(220);
    expect(pts[4].x).toBe(120);
    expect(pts[5].x).toBe(20);
    // and y advances per row
    expect(pts[0].y).toBe(20);
    expect(pts[3].y).toBe(120);
    expect(pts[6].y).toBe(220);
  });

  it('simulator mode (round:true) and designer mode (round:false) agree to 3 decimals', () => {
    const grid = interpolateMeshPoints([0, 0], [100, 100], [4, 4], { round: false });
    const rounded = interpolateMeshPoints([0, 0], [100, 100], [4, 4], { round: true });
    expect(rounded.map((p) => p.label)).toEqual(grid.map((p) => p.label));
    for (let i = 0; i < grid.length; i += 1) {
      expect(rounded[i].x).toBe(Math.round(grid[i].x * 1000) / 1000);
      expect(rounded[i].y).toBe(Math.round(grid[i].y * 1000) / 1000);
    }
  });

  it('defaults to unrounded (macro designer callers)', () => {
    expect(interpolateMeshPoints([0, 0], [100, 100], [4, 4])[1].x).toBeCloseTo(100 / 3, 12);
  });

  it('handles a 1-row and 1-column grid without dividing by zero', () => {
    const oneRow = interpolateMeshPoints([0, 10], [100, 10], [3, 1]);
    expect(oneRow.map((p) => p.label)).toEqual(['1,1', '2,1', '3,1']);
    expect(oneRow.every((p) => p.y === 10)).toBe(true);
    const oneCol = interpolateMeshPoints([5, 0], [5, 100], [1, 2]);
    expect(oneCol.map((p) => p.label)).toEqual(['1,1', '1,2']);
    expect(oneCol.every((p) => p.x === 5)).toBe(true);
  });
});
