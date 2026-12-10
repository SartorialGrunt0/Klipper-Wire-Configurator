import { memo } from 'react';
import { type NodeProps } from '@xyflow/react';
import type { SubComponentNodeData } from '../../types/graph';
import NodeActions from './NodeActions';
import WarningBadge from './WarningBadge';
import { validationDotsVisible } from '../../utils/validationVisibility';
import { useVisibility } from '../../stores/validationSettingsStore';
import type { ValidationStatus } from '../../types/graph';
import { SUBCOMPONENT_COLORS, withAlpha } from '../../constants/graphColors';

function SubComponentNode({ data, selected, id }: NodeProps) {
  const nodeData = data as unknown as SubComponentNodeData;
  const color = SUBCOMPONENT_COLORS[nodeData.componentGroup] || SUBCOMPONENT_COLORS.other;
  const isSuppressed = !!(nodeData as Record<string, unknown>).isSuppressed;
  const isEmbedded = !!nodeData.parentHardwareId;
  const isStandalone = !!(nodeData as Record<string, unknown>).isStandalone;
  const isOrphan = !isEmbedded && !isStandalone;
  const validationStatus = (nodeData.validationStatus || 'valid') as ValidationStatus;
  const effectiveValidationStatus = isOrphan ? 'error' : validationStatus;
  // Settings > Validation: dot visibility toggle (orphans keep their red
  // border via CSS — only the finding dot is affected).
  const dotsVisible = validationDotsVisible(useVisibility());
  const hasErrors = nodeData.hasErrors || isOrphan;

  return (
    <div
      className={`kwc-compact-tile rounded-lg ${selected ? 'selected' : ''} ${hasErrors ? 'kwc-error' : ''} ${effectiveValidationStatus === 'warning' ? 'kwc-warning' : ''}`}
      style={{
        borderColor: color,
        backgroundColor: 'var(--color-bg-secondary)',
        width: 180,
        opacity: isSuppressed ? 0.45 : 1,
        position: 'relative',
      }}
    >
      {/* Actions overlay — shown above the card when selected */}
      {selected && (
        <div className="kwc-actions-overlay" style={{ borderColor: color }}>
          <NodeActions nodeId={id} color={color} />
        </div>
      )}

      <div
        className="kwc-tile-header"
        style={{ backgroundColor: withAlpha(color, '22'), borderLeft: `3px solid ${color}` }}
      >
        {dotsVisible && <WarningBadge status={effectiveValidationStatus} />}
        <span className="text-xs font-semibold truncate" style={{ color }}>
          {nodeData.label}
        </span>
        {isOrphan && (
          <span className="text-[9px] px-1 py-0.5 rounded kwc-error-tint-badge ml-auto shrink-0">
            ORPHAN
          </span>
        )}
        {isSuppressed && (
          <span className="text-[9px] px-1 py-0.5 rounded bg-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] ml-auto shrink-0">
            OFF
          </span>
        )}
      </div>
    </div>
  );
}

export default memo(SubComponentNode);
