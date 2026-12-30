import { memo, useMemo } from 'react';
import {
  useEdges,
  type EdgeProps,
} from '@xyflow/react';
import { useEdgeGeometry } from '../../hooks/useEdgeGeometry';
import { isCommEdgeIncluded } from '../../utils/configReachability';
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

  // #91: freshness read through the SAME predicate sync step 5 writes with
  // (isCommEdgeIncluded) — a trace-line edit changes graying immediately without
  // waiting for the next sync, and display can no longer disagree with the
  // persisted flag because there is only one law. SBC↔hardware endpoint order
  // still varies with draw direction, so resolve the non-SBC side first.
  const isNotIncluded = useMemo(() => {
    const sourceData = allNodes.find((n) => n.id === source)?.data as Record<string, unknown> | undefined;
    const hwId = sourceData?.hardwareType === 'sbc' ? target : source;
    const hwNode = allNodes.find((n) => n.id === hwId);
    // A missing endpoint (transient: node removed, edge lingering) grays — the
    // old BFS fell through to reachability for absent nodes. Route it through
    // the SAME predicate with an id + empty-data stub: no configFile, no
    // hardwareType (data MUST be present — the predicate derefs it),
    // so it decides purely by reachability, exactly like the old fallback.
    if (!hwNode) return !isCommEdgeIncluded({ id: hwId, data: {} } as unknown as AppNode, allNodes as unknown as AppNode[], allEdges as unknown as AppEdge[]);
    return !isCommEdgeIncluded(hwNode as unknown as AppNode, allNodes as unknown as AppNode[], allEdges as unknown as AppEdge[]);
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
