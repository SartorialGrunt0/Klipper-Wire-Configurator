/**
 * Auto-arrange layout (LF-F4 split out of stores/graphStore.ts).
 *
 * Places the central hardware node (SBC, else primary, else first) and
 * distributes the rest on a ring around it, then points every
 * hardware-to-hardware edge at the handles that face each other. Pure: it
 * returns new node/edge arrays and never touches a store.
 */

import type { AppNode, AppEdge } from '../types/graph';
import { COLLAPSED_WIDTH, COLLAPSED_HEIGHT } from '../constants/graphLayout';
import { normalizeAxisComponent, snapToGrid } from './graphLayoutMath';
import { sortNodesParentsFirst } from './graphNodeTree';

export function arrangeGraphLayout(
  nodes: AppNode[],
  edges: AppEdge[],
): { nodes: AppNode[]; edges: AppEdge[] } {
    const newNodes = [...nodes] as AppNode[];
    const newEdges = [...edges];

    // Find all top-level hardware nodes
    const hwNodes = newNodes.filter((n) => n.type === 'hardware' && !n.parentId);
    if (hwNodes.length === 0) return { nodes: newNodes, edges: newEdges };

    // Identify the central node: SBC if present, otherwise primary MCU
    const sbcNodes = hwNodes.filter((n) => (n.data as Record<string, unknown>).hardwareType === 'sbc');
    const nonSbcNodes = hwNodes.filter((n) => (n.data as Record<string, unknown>).hardwareType !== 'sbc');
    const primaryNode = hwNodes.find((n) => (n.data as Record<string, unknown>).isPrimary);

    // Central node is SBC, or primary MCU, or first node
    const centerNode = sbcNodes[0] || primaryNode || hwNodes[0];
    const satellites = hwNodes.filter((n) => n.id !== centerNode.id);

    // Get node dimensions helper
    const nodeW = (n: AppNode) => (n.style?.width as number) || COLLAPSED_WIDTH;
    const nodeH = (n: AppNode) => (n.style?.height as number) || COLLAPSED_HEIGHT;

    if (satellites.length === 0) {
      // Single node — just center it
      const idx = newNodes.findIndex((n) => n.id === centerNode.id);
      if (idx >= 0) {
        newNodes[idx] = { ...newNodes[idx], position: { x: 200, y: 200 } };
      }
      return { nodes: sortNodesParentsFirst(newNodes), edges: newEdges };
    }

    // Calculate radius based on the number and size of satellites
    const maxNodeDim = Math.max(...satellites.map((n) => Math.max(nodeW(n), nodeH(n))));
    const minRadius = maxNodeDim * 1.2 + Math.max(nodeW(centerNode), nodeH(centerNode)) / 2;
    // Ensure enough space between satellites along the arc
    const circumNeeded = satellites.length * (maxNodeDim + 60);
    const radiusFromCircum = circumNeeded / (2 * Math.PI);
    const radius = Math.max(minRadius, radiusFromCircum, 300);

    // Place center node
    const cx = snapToGrid(radius + maxNodeDim);
    const cy = snapToGrid(radius + maxNodeDim);
    const centerIdx = newNodes.findIndex((n) => n.id === centerNode.id);
    if (centerIdx >= 0) {
      newNodes[centerIdx] = {
        ...newNodes[centerIdx],
        position: { x: cx - nodeW(centerNode) / 2, y: cy - nodeH(centerNode) / 2 },
      };
    }

    // Distribute satellites radially — start from top (-π/2) going clockwise
    const startAngle = -Math.PI / 2;
    const angleStep = (2 * Math.PI) / satellites.length;

    for (let i = 0; i < satellites.length; i++) {
      const sat = satellites[i];
      const angle = startAngle + i * angleStep;
      const cos = normalizeAxisComponent(Math.cos(angle));
      const sin = normalizeAxisComponent(Math.sin(angle));
      const sx = cx + radius * cos - nodeW(sat) / 2;
      const sy = cy + radius * sin - nodeH(sat) / 2;

      const idx = newNodes.findIndex((n) => n.id === sat.id);
      if (idx >= 0) {
        newNodes[idx] = { ...newNodes[idx], position: { x: sx, y: sy } };
      }
    }

    // Assign handles on edges based on relative positions of connected nodes
    const nodeById = new Map(newNodes.map((n) => [n.id, n]));

    const pickHandles = (srcNode: AppNode, tgtNode: AppNode) => {
      const srcCx = srcNode.position.x + nodeW(srcNode) / 2;
      const srcCy = srcNode.position.y + nodeH(srcNode) / 2;
      const tgtCx = tgtNode.position.x + nodeW(tgtNode) / 2;
      const tgtCy = tgtNode.position.y + nodeH(tgtNode) / 2;
      const dx = tgtCx - srcCx;
      const dy = tgtCy - srcCy;

      let srcHandle: string;
      let tgtHandle: string;

      if (Math.abs(dx) > Math.abs(dy)) {
        // Predominantly horizontal
        if (dx > 0) {
          srcHandle = 'right';
          tgtHandle = 'left';
        } else {
          srcHandle = 'left';
          tgtHandle = 'right';
        }
      } else {
        // Predominantly vertical
        if (dy > 0) {
          srcHandle = 'bottom';
          tgtHandle = 'top';
        } else {
          srcHandle = 'top';
          tgtHandle = 'bottom';
        }
      }
      return { srcHandle, tgtHandle };
    };

    for (let i = 0; i < newEdges.length; i++) {
      const edge = newEdges[i];
      const srcNode = nodeById.get(edge.source);
      const tgtNode = nodeById.get(edge.target);
      if (!srcNode || !tgtNode) continue;
      // Only update handles for hardware-to-hardware edges
      if (srcNode.type !== 'hardware' || tgtNode.type !== 'hardware') continue;

      const { srcHandle, tgtHandle } = pickHandles(srcNode, tgtNode);
      newEdges[i] = { ...edge, sourceHandle: srcHandle, targetHandle: tgtHandle };
    }

    return { nodes: sortNodesParentsFirst(newNodes), edges: newEdges };
}
