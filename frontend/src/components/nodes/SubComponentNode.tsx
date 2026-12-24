import { memo } from 'react';
import { type NodeProps } from '@xyflow/react';
import type { SubComponentNodeData } from '../../types/graph';
import CompactTile, { OffBadge, OrphanBadge } from './CompactTile';
import { validationDotsVisible } from '../../utils/validationVisibility';
import { useVisibility } from '../../stores/validationSettingsStore';
import type { ValidationStatus } from '../../types/graph';
import { SUBCOMPONENT_COLORS } from '../../constants/graphColors';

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
    <CompactTile
      nodeId={id}
      color={color}
      selected={selected ?? false}
      hasErrors={hasErrors}
      validationStatus={effectiveValidationStatus}
      dotsVisible={dotsVisible}
      label={nodeData.label}
      headerAlpha="22"
      opacity={isSuppressed ? 0.45 : 1}
      labelClassName="text-xs font-semibold truncate"
      badges={(
        <>
          {isOrphan && <OrphanBadge />}
          {isSuppressed && <OffBadge />}
        </>
      )}
    />
  );
}

export default memo(SubComponentNode);
