import { memo, useEffect, useState } from 'react';
import { withAlpha } from '../../constants/graphColors';
import { Handle, Position, type NodeProps, useConnection } from '@xyflow/react';
import type { CustomGroupNodeData } from '../../types/graph';
import { useGraphStore } from '../../stores/graphStore';
import NodeActions from './NodeActions';
import WarningBadge from './WarningBadge';
import { useHoverReveal } from '../../hooks/useHoverReveal';
import { validationDotsVisible } from '../../utils/validationVisibility';
import { useVisibility } from '../../stores/validationSettingsStore';

const selectNodes = (s: { nodes: ReturnType<typeof useGraphStore.getState>['nodes'] }) => s.nodes;
const selectToggle = (s: ReturnType<typeof useGraphStore.getState>) => s.toggleHardwareCollapse;

function CustomGroupNode({ data, selected, id }: NodeProps) {
  const nodeData = data as unknown as CustomGroupNodeData;
  const color = nodeData.color || 'var(--color-graph-hue-slate)';
  const collapsed = !!nodeData.collapsed;

  const nodes = useGraphStore(selectNodes);
  const toggleHardwareCollapse = useGraphStore(selectToggle);

  const children = nodes.filter((n) => n.parentId === id);
  const childCount = children.length;
  const self = nodes.find((n) => n.id === id);
  const isEmbedded = !!self?.parentId;

  const selectedNodeId = useGraphStore((s) => s.selectedNodeId);
  const childSelected = !!selectedNodeId && nodes.some(
    (n) => n.id === selectedNodeId && n.parentId === id,
  );
  const isSelected = selectedNodeId === id;

  const [isHovered, setIsHovered] = useState(false);
  // #102: actions reveal with a show-debounce (hide immediate); raw isHovered
  // stays only for opacity-only affordances (handle dots).
  const reveal = useHoverReveal();
  // Settings > Validation: error dots disappear when the tiers are hidden.
  const dotsVisible = validationDotsVisible(useVisibility());
  const { inProgress: isConnecting } = useConnection();
  const showHandles = isHovered || isConnecting;

  // Collapse when neither this node nor any child is selected
  useEffect(() => {
    if (!isSelected && !childSelected && !collapsed) {
      toggleHardwareCollapse(id);
    }
  }, [isSelected, childSelected, collapsed, id, toggleHardwareCollapse]);

  return (
    <div
      className={`kwc-node rounded-xl ${selected ? 'selected' : ''} ${nodeData.hasErrors ? 'kwc-error' : ''}`}
      style={{
        borderColor: color,
        borderWidth: 2,
        borderStyle: 'solid',
        backgroundColor: 'var(--color-bg-secondary)',
        width: '100%',
        height: '100%',
        boxSizing: 'border-box',
        position: 'relative',
        // Collapsed: the header is the only in-flow child — a flex column lets
        // it stretch to fill the card so no flat bg-secondary band shows below.
        ...(collapsed ? { display: 'flex', flexDirection: 'column' as const } : {}),
      }}
      onMouseEnter={() => { setIsHovered(true); reveal.enter(); }}
      onMouseLeave={() => { setIsHovered(false); reveal.leave(); }}
    >
      {!isEmbedded && (
        <>
          <Handle type="target" position={Position.Left} id="left-in"
            style={{ background: color, width: 14, height: 14, opacity: showHandles ? 1 : 0, transition: 'opacity 0.15s' }}
            isConnectableStart={false} />
          <Handle type="source" position={Position.Right} id="right-out"
            style={{ background: color, width: 14, height: 14, opacity: showHandles ? 1 : 0, transition: 'opacity 0.15s' }} />
          <Handle type="target" position={Position.Top} id="top-in"
            style={{ background: color, width: 14, height: 14, opacity: showHandles ? 1 : 0, transition: 'opacity 0.15s' }}
            isConnectableStart={false} />
          <Handle type="source" position={Position.Bottom} id="bottom-out"
            style={{ background: color, width: 14, height: 14, opacity: showHandles ? 1 : 0, transition: 'opacity 0.15s' }} />
        </>
      )}

      {/* Header */}
      <div
        className="kwc-node-header"
        style={{
          backgroundColor: withAlpha(color, '22'),
          // Collapsed: fill the card (no grey band below), drop the divider
          // (it would double up with the card border), round all corners, and
          // keep the text top-anchored where the old design had it.
          ...(collapsed
            ? { flexGrow: 1, borderBottom: 'none', borderRadius: 10, alignItems: 'flex-start' as const }
            : { borderBottom: `1px solid ${withAlpha(color, '44')}` }),
        }}
      >
        {nodeData.hasErrors && dotsVisible && <WarningBadge />}
        <span className="text-xs font-semibold min-w-0 truncate" style={{ color }}>
          {nodeData.label}
        </span>
        <span
          className="text-[10px] px-1.5 py-0.5 rounded-full font-bold shrink-0"
          style={{ backgroundColor: withAlpha(color, '33'), color }}
        >
          {childCount}
        </span>
      </div>

      {/* Actions — hover-revealed (debounced show, #102), absolute overlay:
          inline in this flex row the mount/unmount resized the header and
          bounced the label + handle dots on every hover transition. */}
      {reveal.shown && (
        <div className="kwc-node-actions-overlay nodrag nopan">
          <NodeActions nodeId={id} color={color} />
        </div>
      )}

      {/* Body — shown when expanded (selected) */}
      {!collapsed && (
        <div className="kwc-node-body">
          {childCount === 0 ? (
            <div className="text-[10px] opacity-40 text-center italic" style={{ color }}>
              Drag components here
            </div>
          ) : (
            <div className="space-y-0.5">
              {children.map((child) => {
                const label = (child.data as Record<string, unknown>).label as string || child.id;
                return (
                  <div key={child.id} className="text-[10px] text-[var(--color-text-secondary)] truncate max-w-[240px]">
                    {label}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default memo(CustomGroupNode);
