/**
 * Shared geometry for bendable edges (D-10): node rects, the obstacle memo
 * and the useBendPath call were copied verbatim in CommunicationEdge and
 * ConfigurationEdge.
 */
import { useMemo } from 'react';
import { useNodes, type Node } from '@xyflow/react';
import { type NodeRect } from '../utils/edgeRouting';
import { useBendPath, type BendPathResult } from '../utils/edgeBend';

function rectForNode(n: Node): NodeRect {
  return {
    x: n.position.x,
    y: n.position.y,
    w: (n.style?.width as number) ?? 400,
    h: (n.style?.height as number) ?? 160,
  };
}

export interface EdgeGeometryParams {
  id: string;
  source: string;
  target: string;
  sourceX: number;
  sourceY: number;
  targetX: number;
  targetY: number;
  sourcePosition: string;
  targetPosition: string;
  customMiddlePoints?: Array<{ x: number; y: number }>;
}

export interface EdgeGeometryResult extends BendPathResult {
  /** All flow nodes — callers reuse this for edge-specific colour/activity logic. */
  allNodes: Node[];
}

export function useEdgeGeometry({
  id,
  source,
  target,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  customMiddlePoints,
}: EdgeGeometryParams): EdgeGeometryResult {
  const allNodes = useNodes();

  const { obstacles, sourceRect, targetRect } = useMemo<{
    obstacles: NodeRect[];
    sourceRect?: NodeRect;
    targetRect?: NodeRect;
  }>(() => {
    const sourceNode = allNodes.find((n) => n.id === source);
    const targetNode = allNodes.find((n) => n.id === target);
    return {
      obstacles: allNodes
        .filter((n) => n.type === 'hardware' && n.id !== source && n.id !== target && !n.parentId)
        .map(rectForNode),
      sourceRect: sourceNode && sourceNode.type === 'hardware' ? rectForNode(sourceNode) : undefined,
      targetRect: targetNode && targetNode.type === 'hardware' ? rectForNode(targetNode) : undefined,
    };
  }, [allNodes, source, target]);

  const bend = useBendPath(
    id,
    sourceX, sourceY, targetX, targetY,
    sourcePosition, targetPosition,
    obstacles,
    sourceRect,
    targetRect,
    customMiddlePoints,
  );

  return { ...bend, allNodes };
}
