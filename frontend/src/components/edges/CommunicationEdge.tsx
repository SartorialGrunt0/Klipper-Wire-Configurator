import { memo, useMemo } from 'react';
import {
  useEdges,
  type EdgeProps,
} from '@xyflow/react';
import { useEdgeGeometry } from '../../hooks/useEdgeGeometry';
import { reachableViaConfigEdges } from '../../utils/configReachability';
import type { AppEdge, AppNode } from '../../types/graph';
import BendableEdgeChrome from './BendableEdgeChrome';
import { COMM_COLORS, COMM_LABELS, COMM_DESCRIPTIONS } from '../../constants/graphColors';

function CommunicationEdge(props: EdgeProps) {
  const { id, sourceX, sourceY, targetX, targetY, data, source, target, sourcePosition, targetPosition } = props;
  const edgeData = data as { commType?: string; isNotIncluded?: boolean; customMiddlePoints?: Array<{ x: number; y: number }> } | undefined;
  const commType = edgeData?.commType || 'usb';

  // Build obstacle list from all hardware nodes except source/target
  const allEdges = useEdges();
  const {
    allNodes,
    path,
    labelX,
    labelY,
    handles,
    onHandlePointerDown,
    onHandlePointerMove,
    onHandlePointerUp,
    onEdgeDoubleClick,
  } = useEdgeGeometry({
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

  // Dynamically compute whether the target MCU is reachable from the primary hardware
  // node via a configuration (trace) edge. Reacts to user adding/removing trace lines.
  const isNotIncluded = useMemo(() => {
    // The comm edge connects SBC ↔ hardware. Either endpoint could be source/target
    // depending on which direction the user drew the edge — always check the non-SBC side.
    const sourceNode = allNodes.find((n) => n.id === source);
    const targetNode = allNodes.find((n) => n.id === target);
    const sourceData = sourceNode?.data as Record<string, unknown> | undefined;
    const targetData = targetNode?.data as Record<string, unknown> | undefined;

    const hwNodeId = sourceData?.hardwareType === 'sbc' ? target : source;
    const hwNodeData = sourceData?.hardwareType === 'sbc' ? targetData : sourceData;

    // Primary mainboard is always included
    if (hwNodeData?.isPrimary) return false;

    // #78: reachability is TRANSITIVE — ANY chain of configuration edges counts
    // (undirected BFS from the resolved primary). The old flag-lookup and
    // direct-pair check die into the shared helper; its primary-resolution
    // fallback keeps the fail-open law (`!primaryNode → enabled`) whenever any
    // hardware node exists, and works with no isPrimary flag at all (#66/D2).
    return !reachableViaConfigEdges(
      hwNodeId,
      allNodes as unknown as AppNode[],
      allEdges as unknown as AppEdge[],
    );
  }, [allNodes, allEdges, source, target]);

  const activeColor = COMM_COLORS[commType] || COMM_COLORS.usb;
  const color = isNotIncluded ? 'var(--color-edge-inactive)' : activeColor;
  const label = COMM_LABELS[commType] || 'USB';
  const description = COMM_DESCRIPTIONS[commType] || '';

  return (
    <BendableEdgeChrome
      edgeId={id}
      path={path}
      color={color}
      edgeStyle={{
        stroke: color,
        strokeWidth: isNotIncluded ? 1.5 : 2.5,
        strokeDasharray: isNotIncluded ? '4 8' : '8 4',
        opacity: isNotIncluded ? 0.5 : 1,
      }}
      onDoubleClick={onEdgeDoubleClick}
      handles={handles}
      onHandlePointerDown={onHandlePointerDown}
      onHandlePointerMove={onHandlePointerMove}
      onHandlePointerUp={onHandlePointerUp}
    >
      {({ isHovered }) => (
        <>
          {/* Label badge */}
          <foreignObject
            x={labelX - 32}
            y={labelY - 10}
            width={64}
            height={20}
            requiredExtensions="http://www.w3.org/1999/xhtml"
          >
            <div
              style={{
                background: isNotIncluded ? 'var(--color-bg-secondary)' : color,
                color: isNotIncluded ? 'var(--color-text-secondary)' : 'var(--color-on-accent)',
                fontSize: 9,
                fontWeight: 700,
                padding: '2px 6px',
                borderRadius: 4,
                textAlign: 'center',
                lineHeight: '14px',
                border: isNotIncluded ? '1px dashed var(--color-edge-inactive)' : 'none',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 3,
              }}
            >
              <span title={description}>{label}</span>
            </div>
          </foreignObject>
          {/* Tooltip shown on hover when the comm line is inactive */}
          {isNotIncluded && isHovered && (
            <foreignObject
              x={labelX - 120}
              y={labelY + 14}
              width={240}
              height={44}
              requiredExtensions="http://www.w3.org/1999/xhtml"
              style={{ pointerEvents: 'none', overflow: 'visible' }}
            >
              <div
                style={{
                  background: 'var(--color-on-accent)',
                  border: '1px solid var(--color-danger)',
                  borderRadius: 6,
                  padding: '5px 8px',
                  fontSize: 10,
                  color: 'var(--color-danger-text-soft)',
                  lineHeight: '14px',
                  textAlign: 'center',
                  boxShadow: '0 4px 12px rgba(0,0,0,0.5)',
                  whiteSpace: 'normal',
                }}
              >
                <strong style={{ color: 'var(--color-danger-text)' }}>Not active</strong> — no trace line to primary config.<br />
                Draw a trace line to activate this {label} link.
              </div>
            </foreignObject>
          )}
        </>
      )}
    </BendableEdgeChrome>
  );
}

export default memo(CommunicationEdge);
