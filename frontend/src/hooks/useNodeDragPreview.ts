import { useCallback, useRef } from 'react';
import type { Node } from '@xyflow/react';
import { useGraphStore } from '../stores/graphStore';
import { useConfigStore } from '../stores/configStore';
import {
  CONTAINER_WIDTH,
  CONTAINER_HEADER_HEIGHT,
  CHILD_SLOT_HEIGHT,
  CONTAINER_PADDING_BOTTOM,
  COLLAPSED_HEIGHT,
  COLLAPSED_WIDTH,
} from '../constants/graphLayout';
import type { AppEdge, AppNode } from '../types/graph';

const HARDWARE_DRAG_PREVIEW_WIDTH = CONTAINER_WIDTH;
const HARDWARE_DRAG_PREVIEW_HEADER_HEIGHT = CONTAINER_HEADER_HEIGHT;
const HARDWARE_DRAG_PREVIEW_SLOT_HEIGHT = CHILD_SLOT_HEIGHT;
const HARDWARE_DRAG_PREVIEW_PADDING_BOTTOM = CONTAINER_PADDING_BOTTOM;
const HARDWARE_DRAG_PREVIEW_COLLAPSED_HEIGHT = COLLAPSED_HEIGHT;
const HARDWARE_DRAG_PREVIEW_COLLAPSED_WIDTH = COLLAPSED_WIDTH;

function computeHardwareDragPreviewSize(nodes: Node[], hardwareId: string) {
  const children = nodes.filter((node) => node.parentId === hardwareId);
  const featureCount = children.filter((node) => {
    const nodeData = node.data as Record<string, unknown>;
    return node.type === 'feature' || (node.type === 'group' && !!nodeData.isFeature);
  }).length;
  const componentCount = children.filter((node) => {
    const nodeData = node.data as Record<string, unknown>;
    return node.type === 'subComponent' || (node.type === 'group' && !nodeData.isFeature);
  }).length;
  const rowCount = Math.max(featureCount, componentCount, 0);
  return {
    width: HARDWARE_DRAG_PREVIEW_WIDTH,
    height: Math.max(
      HARDWARE_DRAG_PREVIEW_HEADER_HEIGHT + rowCount * HARDWARE_DRAG_PREVIEW_SLOT_HEIGHT + HARDWARE_DRAG_PREVIEW_PADDING_BOTTOM,
      160,
    ),
  };
}

/**
 * Node drag machinery from App.tsx (LF-F8a move — bodies byte-identical):
 * hover-target detection for the drag preview plus the drag handlers
 * wired into ReactFlow. Selection-only click handlers stay in App and
 * consume `clearDragHoverPreview`. No effects here, so boot effect order
 * is unaffected; CHILD_TYPES stays a per-render Set exactly as before so
 * the callback dependency arrays behave identically.
 */
export function useNodeDragPreview() {
  const { setDragHoverHardwareId, setSelectedNode, setSelectedEdge, reparentNode, toggleHardwareCollapse } =
    useGraphStore();
  const { setSelectedSection } = useConfigStore();
  const dragHoverHardwareIdRef = useRef<string | null>(null);

  const CHILD_TYPES = new Set(['subComponent', 'feature', 'group', 'customGroup']);
  const DRAGGED_CHILD_Z_INDEX = 1000;

  const clearDragHoverPreview = useCallback(() => {
    if (dragHoverHardwareIdRef.current === null) return;
    dragHoverHardwareIdRef.current = null;
    setDragHoverHardwareId(null);
  }, [setDragHoverHardwareId]);

  const getAbsoluteNodePosition = useCallback((draggedNode: Node, currentNodes: Node[]) => {
    let absX = draggedNode.position.x;
    let absY = draggedNode.position.y;
    const parentId = draggedNode.parentId ?? null;
    if (parentId) {
      const parentNode = currentNodes.find((node) => node.id === parentId);
      if (parentNode) {
        absX += parentNode.position.x;
        absY += parentNode.position.y;
      }
    }
    return { x: absX, y: absY };
  }, []);

  const getContainerBounds = useCallback((container: Node, currentNodes: Node[]) => {
    if (container.type === 'hardware') {
      const nodeData = container.data as Record<string, unknown>;
      if (nodeData.collapsed) {
        return computeHardwareDragPreviewSize(currentNodes, container.id);
      }
      return {
        width: (container.style?.width as number) || HARDWARE_DRAG_PREVIEW_WIDTH,
        height: (container.style?.height as number) || HARDWARE_DRAG_PREVIEW_COLLAPSED_HEIGHT,
      };
    }

    return {
      width: (container.style?.width as number) || HARDWARE_DRAG_PREVIEW_COLLAPSED_WIDTH,
      height: (container.style?.height as number) || HARDWARE_DRAG_PREVIEW_COLLAPSED_HEIGHT,
    };
  }, []);

  const getHoveredHardwareId = useCallback((draggedNode: Node, currentNodes: Node[]) => {
    if (!CHILD_TYPES.has(draggedNode.type || '')) return null;
    const absolutePosition = getAbsoluteNodePosition(draggedNode, currentNodes);
    const nodeCenterX = absolutePosition.x + 90;
    const nodeCenterY = absolutePosition.y + 18;
    const candidates: Array<{ id: string; distance: number }> = [];

    for (const container of currentNodes) {
      if (container.type !== 'hardware' || container.id === draggedNode.id) continue;
      const containerData = container.data as Record<string, unknown>;
      if (containerData.hardwareType === 'sbc' && !containerData.isMcu) continue;
      const { width, height } = getContainerBounds(container, currentNodes);
      if (
        nodeCenterX >= container.position.x
        && nodeCenterX <= container.position.x + width
        && nodeCenterY >= container.position.y
        && nodeCenterY <= container.position.y + height
      ) {
        candidates.push({
          id: container.id,
          distance: Math.hypot(
            nodeCenterX - (container.position.x + width / 2),
            nodeCenterY - (container.position.y + height / 2),
          ),
        });
      }
    }

    if (candidates.length === 0) {
      return null;
    }

    const existingCandidate = candidates.find((candidate) => candidate.id === dragHoverHardwareIdRef.current);
    if (existingCandidate) {
      return existingCandidate.id;
    }

    candidates.sort((left, right) => left.distance - right.distance);
    return candidates[0].id;
  }, [CHILD_TYPES, getAbsoluteNodePosition, getContainerBounds]);

  const finalizeNodeDrag = useCallback((draggedNodeId: string | null) => {
    clearDragHoverPreview();
    if (draggedNodeId) {
      setSelectedNode(draggedNodeId);
    }
  }, [clearDragHoverPreview, setSelectedNode]);

  const onNodeDragStart = useCallback(
    (_event: React.MouseEvent, draggedNode: Node) => {
      clearDragHoverPreview();
      const data = draggedNode.data as Record<string, unknown>;
      setSelectedNode(draggedNode.id);
      setSelectedEdge(null);
      setSelectedSection(
        typeof data.sectionHeader === 'string' ? data.sectionHeader : null,
        data.configFile as string | undefined,
        typeof data.sectionLineNumber === 'number' ? data.sectionLineNumber as number : null,
      );

      useGraphStore.setState((s) => ({
        nodes: s.nodes.map((node) => {
          if (node.id !== draggedNode.id || !CHILD_TYPES.has(node.type || '')) return node;
          return { ...node, zIndex: DRAGGED_CHILD_Z_INDEX } as AppNode;
        }),
        edges: s.edges.map((edge) => {
          const edgeData = edge.data as Record<string, unknown> | undefined;
          if ((edge.source !== draggedNode.id && edge.target !== draggedNode.id) || !edgeData?.customMiddlePoints) {
            return edge;
          }
          return {
            ...edge,
            data: {
              ...edgeData,
              customMiddlePoints: undefined,
            } as unknown as AppEdge['data'],
          } as AppEdge;
        }),
      }));
    },
    [CHILD_TYPES, clearDragHoverPreview, setSelectedEdge, setSelectedNode, setSelectedSection],
  );

  const onNodeDrag = useCallback(
    (_event: React.MouseEvent, draggedNode: Node) => {
      if (!CHILD_TYPES.has(draggedNode.type || '')) return;

      const currentNodes = useGraphStore.getState().nodes;
      const hoveredHardwareId = getHoveredHardwareId(draggedNode, currentNodes);
      if (hoveredHardwareId === dragHoverHardwareIdRef.current) {
        return;
      }

      dragHoverHardwareIdRef.current = hoveredHardwareId;
      setDragHoverHardwareId(hoveredHardwareId);
    },
    [CHILD_TYPES, getHoveredHardwareId, setDragHoverHardwareId],
  );

  /**
   * Find the nearest non-overlapping position by nudging rightward, then
   * wrapping to the next row, until no peers are overlapped.
   */
  const resolveOverlap = (
    nodeId: string,
    pos: { x: number; y: number },
    nodeW: number,
    nodeH: number,
    peers: Node[],
    getSize: (n: Node) => { w: number; h: number },
  ): { x: number; y: number } => {
    const GAP = 20;
    const result = { ...pos };
    let iterations = 0;
    while (iterations++ < 50) {
      let collided = false;
      for (const peer of peers) {
        if (peer.id === nodeId) continue;
        const ps = getSize(peer);
        if (
          result.x < peer.position.x + ps.w &&
          result.x + nodeW > peer.position.x &&
          result.y < peer.position.y + ps.h &&
          result.y + nodeH > peer.position.y
        ) {
          // Nudge to the right of this peer
          result.x = peer.position.x + ps.w + GAP;
          collided = true;
          break;
        }
      }
      if (!collided) break;
    }
    return result;
  };

  /**
   * After any node drag-stop:
   * - Hardware nodes: prevent overlap with other top-level hardware.
   * - Child nodes: snap into correct column (features left, components right),
   *   reorder by Y position, group same-componentGroup siblings on overlap,
   *   reparent into containers when dragged outside.
   */
  const onNodeDragStop = useCallback(
    (_event: React.MouseEvent, draggedNode: Node) => {
      const currentNodes = useGraphStore.getState().nodes;

      /* ── Hardware node overlap prevention ───────────────── */
      if (draggedNode.type === 'hardware') {
        const otherHardware = currentNodes.filter(
          (n) => n.type === 'hardware' && n.id !== draggedNode.id && !n.parentId,
        );
        const dragW = (draggedNode.style?.width as number) || 400;
        const dragH = (draggedNode.style?.height as number) || 400;
        const newPos = resolveOverlap(
          draggedNode.id,
          draggedNode.position,
          dragW,
          dragH,
          otherHardware,
          (n) => ({
            w: (n.style?.width as number) || 400,
            h: (n.style?.height as number) || 400,
          }),
        );
        if (newPos.x !== draggedNode.position.x || newPos.y !== draggedNode.position.y) {
          useGraphStore.setState((s) => ({
            nodes: s.nodes.map((n) =>
              n.id === draggedNode.id ? { ...n, position: newPos } as AppNode : n,
            ),
          }));
        }
        finalizeNodeDrag(draggedNode.id);
        return;
      }

      /* ── Child nodes ───────────────────────────────────── */
      if (!CHILD_TYPES.has(draggedNode.type || '')) return;

      const oldParentId = draggedNode.parentId ?? null;

      // Compute absolute position (position is relative to current parent)
      let absX = draggedNode.position.x;
      let absY = draggedNode.position.y;
      if (oldParentId) {
        const parentNode = currentNodes.find((n) => n.id === oldParentId);
        if (parentNode) {
          absX += parentNode.position.x;
          absY += parentNode.position.y;
        }
      }

      // Check for drop-on-sibling: group only if same componentGroup
      if (oldParentId) {
        const siblings = currentNodes.filter(
          (n) => n.parentId === oldParentId && n.id !== draggedNode.id && CHILD_TYPES.has(n.type || ''),
        );
        const dragCenterX = draggedNode.position.x + 90;
        const dragCenterY = draggedNode.position.y + 18;
        for (const sib of siblings) {
          const sibW = 180;
          const sibH = 36;
          if (
            dragCenterX >= sib.position.x &&
            dragCenterX <= sib.position.x + sibW &&
            dragCenterY >= sib.position.y &&
            dragCenterY <= sib.position.y + sibH
          ) {
            const dragGroup = (draggedNode.data as Record<string, unknown>)?.componentGroup as string | undefined;
            const sibGroup = (sib.data as Record<string, unknown>)?.componentGroup as string | undefined;

            if (dragGroup && sibGroup && dragGroup === sibGroup) {
              const isFeature = draggedNode.type === 'feature' || sib.type === 'feature';

              const children: Array<{
                sectionType: string;
                label: string;
                sectionHeader: string;
                sectionLineNumber?: number;
                isFeature: boolean;
                params: Array<{ key: string; value: string }>;
                configFile?: string;
              }> = [];
              const configStore = useConfigStore.getState();

              const extractChildren = (nd: Node) => {
                const d = nd.data as Record<string, unknown>;
                if (nd.type === 'group' && Array.isArray(d.children)) {
                  for (const c of d.children as Array<{ sectionType: string; label: string; sectionHeader: string; sectionLineNumber?: number; isFeature: boolean; params: Array<{ key: string; value: string }>; configFile?: string }>) {
                    children.push(c);
                  }
                } else {
                  const configFile = d.configFile as string | undefined;
                  const sectionHeader = (d.sectionHeader as string) || '';
                  const sectionLineNumber = d.sectionLineNumber as number | undefined;
                  const section = configFile && sectionHeader
                    ? configStore.getSection(configFile, sectionHeader, sectionLineNumber)
                    : null;
                  children.push({
                    sectionType: (d.sectionType as string) || '',
                    label: (d.label as string) || '',
                    sectionHeader,
                    sectionLineNumber,
                    isFeature: nd.type === 'feature',
                    params: section?.params.filter((p) => !p.is_commented_out).map((p) => ({ key: p.key, value: p.value })) || [],
                    configFile,
                  });
                }
              };

              extractChildren(draggedNode);
              extractChildren(sib);

              if (children.length > 0) {
                const { addGroupNode, removeNodeFromGraph, reflowParentChildren, pushHistory } = useGraphStore.getState();
                const groupLabel = dragGroup.charAt(0).toUpperCase() + dragGroup.slice(1).replace(/_/g, ' ');
                pushHistory();
                const groupId = addGroupNode(oldParentId, dragGroup, groupLabel + 's', children, isFeature);
                removeNodeFromGraph(draggedNode.id);
                removeNodeFromGraph(sib.id);
                if (oldParentId) reflowParentChildren(oldParentId);
                finalizeNodeDrag(groupId);
              }
              return;
            }
            // Different types — will be snapped into column below
            break;
          }
        }
      }

      // Find container nodes (hardware or customGroup) that contain the drop point
      const containerNodes = currentNodes.filter(
        (n) =>
          (n.type === 'hardware' || n.type === 'customGroup') &&
          n.id !== draggedNode.id,
      );

      let newParentId: string | null = null;
      const nodeCenterX = absX + 90;
      const nodeCenterY = absY + 18;

      for (const container of containerNodes) {
        const { width: w, height: h } = getContainerBounds(container, currentNodes);

        if (
          nodeCenterX >= container.position.x &&
          nodeCenterX <= container.position.x + w &&
          nodeCenterY >= container.position.y &&
          nodeCenterY <= container.position.y + h
        ) {
          newParentId = container.id;
          break;
        }
      }

      // Reparent if the parent changed (reparent already snaps to grid)
      if (newParentId !== oldParentId) {
        reparentNode(draggedNode.id, newParentId, { x: absX, y: absY });
        if (newParentId) {
          const parentNow = useGraphStore.getState().nodes.find((node) => node.id === newParentId);
          const parentData = parentNow?.data as Record<string, unknown> | undefined;
          if (parentNow?.type === 'hardware' && parentData?.collapsed) {
            toggleHardwareCollapse(newParentId);
          }
        }
        finalizeNodeDrag(draggedNode.id);
        return;
      }

      // Node stayed in same parent — snap into column and reorder by Y position
      if (oldParentId) {
        const { snapChildrenToColumns } = useGraphStore.getState();
        snapChildrenToColumns(oldParentId, draggedNode.id, draggedNode.position.y);
      }
      finalizeNodeDrag(draggedNode.id);
    },
    [CHILD_TYPES, finalizeNodeDrag, getContainerBounds, reparentNode, toggleHardwareCollapse],
  );

  return { clearDragHoverPreview, onNodeDragStart, onNodeDrag, onNodeDragStop };
}
