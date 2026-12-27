import { memo } from 'react';
import { type NodeProps } from '@xyflow/react';
import type { FeatureNodeData } from '../../types/graph';
import CompactTile, { OffBadge, OrphanBadge } from './CompactTile';
import { validationDotsVisible } from '../../utils/validationVisibility';
import { useVisibility } from '../../stores/validationSettingsStore';
import type { ValidationStatus } from '../../types/graph';
import { FEATURE_COLORS } from '../../constants/graphColors';

function FeatureNode({ data, selected, id }: NodeProps) {
  const nodeData = data as unknown as FeatureNodeData;
  const color = FEATURE_COLORS[nodeData.sectionType] || FEATURE_COLORS.default;
  const isSuppressed = !!(nodeData as Record<string, unknown>).isSuppressed;
  const isEmbedded = !!(nodeData.parentId);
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
      headerAlpha="15"
      borderStyle="dashed"
      opacity={isSuppressed ? 0.45 : 1}
      badges={(
        <>
          {isOrphan && <OrphanBadge />}
          {isSuppressed && <OffBadge />}
        </>
      )}
    />
  );
}

export default memo(FeatureNode);
