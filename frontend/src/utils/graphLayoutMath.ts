/**
 * Pure geometry for the graph canvas (LF-F4 split out of stores/graphStore.ts).
 *
 * Container sizing, child slot heights, grid snapping and the axis
 * normalisation used by radial layout. No store access, no mutation.
 */

import {
  CONTAINER_WIDTH,
  CONTAINER_HEADER_HEIGHT,
  CHILD_SLOT_HEIGHT,
  CONTAINER_PADDING_BOTTOM,
  TILE_HEADER_HEIGHT,
  GROUP_ITEM_HEIGHT,
  GROUP_BODY_PADDING,
  TILE_GAP,
  GRID_SIZE,
} from '../constants/graphLayout';
import type { AppNode } from '../types/graph';

export function snapToGrid(value: number): number {
  return Math.round(value / GRID_SIZE) * GRID_SIZE;
}

export function normalizeAxisComponent(value: number): number {
  if (Math.abs(value) < 1e-9) return 0;
  if (Math.abs(value - 1) < 1e-9) return 1;
  if (Math.abs(value + 1) < 1e-9) return -1;
  return value;
}

export function getNodeSlotHeight(node: AppNode, selectedId: string | null): number {
  if (node.type === 'group' && node.id === selectedId) {
    const ch = (node.data as Record<string, unknown>).children as unknown[];
    const cnt = Array.isArray(ch) ? ch.length : 0;
    const bodyH = cnt * GROUP_ITEM_HEIGHT + GROUP_BODY_PADDING;
    return TILE_HEADER_HEIGHT + bodyH + TILE_GAP;
  }
  return CHILD_SLOT_HEIGHT;
}

export function computeHardwareSize(leftCount: number, rightCount: number) {
  const rows = Math.max(leftCount, rightCount, 0);
  const height = CONTAINER_HEADER_HEIGHT + rows * CHILD_SLOT_HEIGHT + CONTAINER_PADDING_BOTTOM;
  return { width: CONTAINER_WIDTH, height: Math.max(height, 160) };
}
