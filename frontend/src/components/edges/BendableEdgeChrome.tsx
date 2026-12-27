/**
 * Shared SVG chrome for bendable edges (D-10): hover/drag state, the wide
 * invisible hover path, BaseEdge, optional edge-specific children and the
 * segment drag handles were duplicated across CommunicationEdge and
 * ConfigurationEdge.
 */
import { useState, type CSSProperties, type ReactNode } from 'react';
import { BaseEdge } from '@xyflow/react';
import type { SegHandle } from '../../utils/edgeBend';
import EdgeBendHandles from './EdgeBendHandles';

interface BendableEdgeChromeProps {
  edgeId: string;
  path: string;
  color: string;
  edgeStyle: CSSProperties;
  onDoubleClick: () => void;
  handles: SegHandle[];
  onHandlePointerDown: (segIndex: number, isHorizontal: boolean, e: React.PointerEvent<SVGElement>) => void;
  onHandlePointerMove: (e: React.PointerEvent<SVGElement>) => void;
  onHandlePointerUp: (e: React.PointerEvent<SVGElement>) => void;
  /** Edge-specific overlay (labels, tooltips); receives the hover state. */
  children?: (state: { isHovered: boolean }) => ReactNode;
}

export default function BendableEdgeChrome({
  edgeId,
  path,
  color,
  edgeStyle,
  onDoubleClick,
  handles,
  onHandlePointerDown,
  onHandlePointerMove,
  onHandlePointerUp,
  children,
}: BendableEdgeChromeProps) {
  const [isHovered, setIsHovered] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const showHandles = isHovered || isDragging;

  return (
    <g
      onMouseEnter={() => setIsHovered(true)}
      onMouseLeave={() => { if (!isDragging) setIsHovered(false); }}
    >
      {/* Wide invisible path for easier hover detection */}
      <path
        d={path}
        stroke="transparent"
        strokeWidth={20}
        fill="none"
        style={{ pointerEvents: 'stroke' }}
      />
      <BaseEdge
        id={edgeId}
        path={path}
        style={edgeStyle}
        onDoubleClick={onDoubleClick}
      />
      {children?.({ isHovered })}
      {/* Segment drag handles — rendered last so they sit on top of any overlay */}
      <EdgeBendHandles
        handles={handles}
        color={color}
        visible={showHandles}
        onPointerDown={onHandlePointerDown}
        onPointerMove={onHandlePointerMove}
        onPointerUp={onHandlePointerUp}
        onDragStart={() => setIsDragging(true)}
        onDragEnd={() => setIsDragging(false)}
      />
    </g>
  );
}
