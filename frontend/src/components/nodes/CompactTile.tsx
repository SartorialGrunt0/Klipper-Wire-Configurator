/**
 * Shared compact-tile chrome for node cards (D-11): FeatureNode,
 * SubComponentNode and GroupNode carried the same outer tile div, selected
 * actions overlay and header row (warning badge + coloured label). Per-node
 * differences (border style, header tint, opacity, label weight, trailing
 * badges, expanded body) are props.
 */
import { memo, type ReactNode } from 'react';
import type { ValidationStatus } from '../../types/graph';
import NodeActions from './NodeActions';
import WarningBadge from './WarningBadge';
import { withAlpha } from '../../constants/graphColors';
import { useHoverReveal } from '../../hooks/useHoverReveal';

export interface CompactTileProps {
  nodeId: string;
  color: string;
  selected: boolean;
  hasErrors: boolean;
  /** Effective status after the orphan override. */
  validationStatus: ValidationStatus;
  dotsVisible: boolean;
  label: string;
  /** Header tint alpha for `color` ('15' FeatureNode, '22' others). */
  headerAlpha?: string;
  /** Inline border style; omitted keeps the class default (solid). */
  borderStyle?: 'solid' | 'dashed';
  /** Inline tile opacity; omitted when the node has no suppressed dimming. */
  opacity?: number;
  labelClassName?: string;
  /** Trailing header content (ORPHAN/OFF badges, count badge). */
  badges?: ReactNode;
  /**
   * Count-badge tiles (GroupNode): slide the badges flush-right at rest and
   * back left when the actions overlay appears, so the number never floats
   * mid-card. Gated on (hover-revealed OR selected) — buttons are visible in
   * both states, so the badges must vacate in both.
   */
  slideBadges?: boolean;
  /** Expanded body rendered under the header (GroupNode child list). */
  children?: ReactNode;
}

/** Header badge for a node not reachable from the config tree. */
export const OrphanBadge = ({ alignRight = true }: { alignRight?: boolean }) => (
  <span className={`text-[9px] px-1 py-0.5 rounded kwc-error-tint-badge ${alignRight ? 'ml-auto ' : ''}shrink-0`}>
    ORPHAN
  </span>
);

/** Header badge for a suppressed ([section] commented out) node. */
export const OffBadge = () => (
  <span className="text-[9px] px-1 py-0.5 rounded bg-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] ml-auto shrink-0">
    OFF
  </span>
);

function CompactTile({
  nodeId,
  color,
  selected,
  hasErrors,
  validationStatus,
  dotsVisible,
  label,
  headerAlpha = '15',
  borderStyle,
  opacity,
  labelClassName = 'text-xs truncate',
  badges,
  slideBadges,
  children,
}: CompactTileProps) {
  // #102 round 3 (Cliff): actions sit ON the tile like on the node cards —
  // revealed by hover (debounced show, instant hide) or while selected.
  const reveal = useHoverReveal();
  // Buttons paint in both states, so badges must vacate in both.
  const badgesVisible = reveal.shown || selected;
  return (
    <div
      className={`kwc-compact-tile rounded-lg ${selected ? 'selected' : ''} ${hasErrors ? 'kwc-error' : ''} ${validationStatus === 'warning' ? 'kwc-warning' : ''}`}
      style={{
        borderColor: color,
        ...(borderStyle ? { borderStyle } : {}),
        backgroundColor: 'var(--color-bg-secondary)',
        width: 180,
        ...(opacity !== undefined ? { opacity } : {}),
        position: 'relative',
      }}
      onMouseEnter={() => reveal.enter()}
      onMouseLeave={() => reveal.leave()}
    >
      {/* Actions — hover-revealed (or shown while selected), absolutely
          positioned INSIDE the tile's top-right corner. An in-flow mount (or
          the old above-the-card offset) is a layout/paint event outside the
          card; absolute inside the header keeps it out of flow and on the
          label's line. */}
      {(reveal.shown || selected) && (
        <div className="kwc-actions-overlay nodrag nopan">
          <NodeActions nodeId={nodeId} color={color} />
        </div>
      )}

      <div
        className="kwc-tile-header"
        style={{ backgroundColor: withAlpha(color, headerAlpha), borderLeft: `3px solid ${color}` }}
      >
        {dotsVisible && <WarningBadge status={validationStatus} />}
        <span className={labelClassName} style={{ color }}>
          {label}
        </span>
        {badges && slideBadges ? (
          // Count-badge rest state sits flush-right (where the buttons will
          // land); it slides LEFT into the gutter as they appear. Transform
          // only — animating layout would re-introduce the #102 bounce.
          // 44px = tile gutter (50) − overlay inset (6).
          <span
            className="ml-auto inline-flex items-center gap-1 shrink-0"
            style={{
              transform: badgesVisible ? 'translateX(0)' : 'translateX(44px)',
              transition: 'transform 0.15s ease',
            }}
          >
            {badges}
          </span>
        ) : (
          badges
        )}
      </div>
      {children}
    </div>
  );
}

export default memo(CompactTile);
