import { memo, useMemo } from 'react';
import type { EdgeProps } from '@xyflow/react';
import { useEdgeGeometry } from '../../hooks/useEdgeGeometry';
import BendableEdgeChrome from './BendableEdgeChrome';
import { HARDWARE_COLORS } from '../../constants/graphColors';

function ConfigurationEdge(props: EdgeProps) {
  const { id, sourceX, sourceY, targetX, targetY, data, source, target, sourcePosition, targetPosition } = props;
  const edgeData = data as Record<string, unknown> & { customMiddlePoints?: Array<{ x: number; y: number }> } | undefined;

  const { allNodes, path, handles, onHandlePointerDown, onHandlePointerMove, onHandlePointerUp, onEdgeDoubleClick } =
    useEdgeGeometry({
      id,
      source,
      target,
      sourceX,
      sourceY,
      targetX,
      targetY,
      sourcePosition,
      targetPosition,
      customMiddlePoints: edgeData?.customMiddlePoints,
    });

  // Use the non-primary (non-printer.cfg) node's hardware color
  const color = useMemo(() => {
    const sourceNode = allNodes.find((n) => n.id === source);
    const targetNode = allNodes.find((n) => n.id === target);
    const srcData = sourceNode?.data as Record<string, unknown> | undefined;
    const tgtData = targetNode?.data as Record<string, unknown> | undefined;

    if (srcData?.isPrimary && tgtData?.hardwareType) {
      return HARDWARE_COLORS[tgtData.hardwareType as string] || HARDWARE_COLORS.other;
    }
    if (tgtData?.isPrimary && srcData?.hardwareType) {
      return HARDWARE_COLORS[srcData.hardwareType as string] || HARDWARE_COLORS.other;
    }
    // Fallback: use the edge's stored color
    return (edgeData?.color as string) || 'var(--color-graph-hue-slate)';
  }, [allNodes, source, target, edgeData]);

  return (
    <BendableEdgeChrome
      edgeId={id}
      path={path}
      color={color}
      edgeStyle={{
        stroke: color,
        strokeWidth: 2,
      }}
      onDoubleClick={onEdgeDoubleClick}
      handles={handles}
      onHandlePointerDown={onHandlePointerDown}
      onHandlePointerMove={onHandlePointerMove}
      onHandlePointerUp={onHandlePointerUp}
    />
  );
}

export default memo(ConfigurationEdge);
