import { useRef, useState } from 'react';
import { FEATURE_GROUPS, subComponentGroupsForKinematics } from '../../constants/sectionGroups';
import { useDialogMotion } from '../../hooks/useDialogMotion';
import { useConfigStore } from '../../stores/configStore';
import { useVisibility } from '../../stores/validationSettingsStore';
import type { HardwareType, SectionSchema } from '../../types/config';
import type { AppNode, HardwareNodeData, ValidationStatus } from '../../types/graph';
import { primaryButtonState } from '../../utils/mcuPrimary';
import { validationDotsVisible } from '../../utils/validationVisibility';
import WarningBadge from '../nodes/WarningBadge';
import ChildNodesList from './ChildNodesList';

export default function HardwareOverviewPanel({
  hwData,
  nodeId,
  childNodes,
  schemas,
  addingType,
  setAddingType,
  onAddSubComponent,
  onAddFeature,
  onSelectSection,
  onSelectNode,
  onOpenCommunication,
  onTogglePrimary,
  onToggleMcu,
  onRename,
  onChangeHardwareType,
  allNodes,
}: {
  hwData: HardwareNodeData;
  nodeId: string;
  childNodes: AppNode[];
  schemas: Record<string, SectionSchema>;
  addingType: 'sub' | 'feature' | null;
  setAddingType: (t: 'sub' | 'feature' | null) => void;
  onAddSubComponent: (type: string) => void;
  onAddFeature: (type: string) => void;
  onSelectSection: (header: string) => void;
  onSelectNode: (nodeId: string) => void;
  onOpenCommunication: () => void;
  onTogglePrimary: () => void;
  onToggleMcu: () => void;
  onRename: (newLabel: string) => void;
  onChangeHardwareType: (newType: HardwareType) => void;
  allNodes: AppNode[];
}) {
  const [renaming, setRenaming] = useState(false);
  const [renameValue, setRenameValue] = useState(hwData.label);
  const validationStatus = (hwData.validationStatus || 'valid') as ValidationStatus;
  // Settings > Validation: the header badge renders only when error/warning
  // findings are visible (a green "all clear" dot over hidden findings lies).
  const overviewDotsVisible = validationDotsVisible(useVisibility());

  const { configFiles: allConfigFiles } = useConfigStore();

  // Derive kinematics from this node's config file
  const kinematics = (() => {
    const cf = allConfigFiles[hwData.configFile];
    if (cf) {
      const printerSection = cf.sections.find((s) => s.section_type === 'printer');
      if (printerSection) {
        const kinParam = printerSection.params.find((p) => p.key === 'kinematics' && !p.is_commented_out);
        if (kinParam) return kinParam.value.trim().toLowerCase();
      }
    }
    return 'cartesian';
  })();

  const subComponentQuick = subComponentGroupsForKinematics(kinematics);

  const isSbc = hwData.hardwareType === 'sbc';
  const isMcu = !!(hwData as Record<string, unknown>).isMcu;
  // SBC without MCU mode can only receive comm lines — no sub-components
  const canAddSubComponents = !isSbc || isMcu;

  // Add pickers share ONE fold shell (kl-fold-v): folding happens only
  // against the closed state. Switching sub<->feature while unfolded is a
  // plain content swap — two racing folds read as a weird tab-slide.
  const adderMotion = useDialogMotion(addingType !== null);
  const lastAdderType = useRef<'sub' | 'feature'>('sub');
  if (addingType) lastAdderType.current = addingType;

  const handleRenameSubmit = () => {
    if (renameValue.trim() && renameValue.trim() !== hwData.label) {
      onRename(renameValue.trim());
    }
    setRenaming(false);
  };

  return (
    <div className="w-96 border-l border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)] flex flex-col overflow-hidden">
      {/* Header */}
      <div className="p-3 border-b border-[var(--color-bg-tertiary)] shrink-0">
        <div className="flex items-center gap-2">
          {overviewDotsVisible && <WarningBadge status={validationStatus} size={10} />}
          {renaming ? (
            <input
              autoFocus
              value={renameValue}
              onChange={(e) => setRenameValue(e.target.value)}
              onBlur={handleRenameSubmit}
              onKeyDown={(e) => { if (e.key === 'Enter') handleRenameSubmit(); if (e.key === 'Escape') setRenaming(false); }}
              className="flex-1 text-sm font-semibold bg-[var(--color-bg-primary)] border border-[var(--color-accent)] rounded px-1 text-[var(--color-text-primary)] focus:outline-none"
            />
          ) : (
            <h2
              className="text-sm font-semibold text-[var(--color-text-primary)] cursor-pointer hover:text-[var(--color-accent)] group flex items-center gap-1"
              onClick={() => { setRenaming(true); setRenameValue(hwData.label); }}
              title="Click to rename"
            >
              {hwData.label}
              <svg width="10" height="10" viewBox="0 0 10 10" fill="none" className="opacity-0 group-hover:opacity-60">
                <path d="M7 1l2 2-6 6H1V7l6-6z" stroke="currentColor" strokeWidth="1" />
              </svg>
            </h2>
          )}
          {(hwData as Record<string, unknown>).isPrimary === true && (
            <span className="kwc-primary-label shrink-0">
              Primary
            </span>
          )}
        </div>
        <p className="text-xs text-[var(--color-text-secondary)] mt-1 flex items-center gap-1">
          <select
            value={hwData.hardwareType}
            onChange={(e) => onChangeHardwareType(e.target.value as HardwareType)}
            className="text-xs bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] rounded px-1 py-0.5 text-[var(--color-text-secondary)] focus:outline-none focus:border-[var(--color-accent)] uppercase cursor-pointer"
            title="Change board type"
          >
            <option value="mainboard">MAINBOARD</option>
            <option value="toolhead">TOOLHEAD</option>
            <option value="expander">EXPANDER</option>
            <option value="config_file">CONFIG FILE</option>
            <option value="sbc">SBC</option>
            <option value="probe">PROBE</option>
            <option value="accelerometer">ACCELEROMETER</option>
            <option value="other">OTHER</option>
          </select>
          &middot; {hwData.configFile}
        </p>
        <div className="flex flex-wrap gap-2 mt-2">
          <button
            onClick={onTogglePrimary}
            disabled={primaryButtonState(Boolean((hwData as Record<string, unknown>).isPrimary)).disabled}
            className="text-xs px-3 py-1 rounded transition-colors bg-[var(--color-bg-tertiary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] text-[var(--color-text-secondary)] disabled:opacity-40 disabled:hover:bg-[var(--color-bg-tertiary)] disabled:hover:text-[var(--color-text-secondary)]"
          >
            {primaryButtonState(Boolean((hwData as Record<string, unknown>).isPrimary)).label}
          </button>
          <button
            onClick={onOpenCommunication}
            className="text-xs px-3 py-1 rounded transition-colors bg-[var(--color-bg-tertiary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] text-[var(--color-text-secondary)]"
            title="View and edit MCU communication settings"
          >
            Communications
          </button>
          {isSbc && (
            <button
              onClick={onToggleMcu}
              className={`text-xs px-3 py-1 rounded transition-colors ${
                isMcu
                  ? 'bg-[var(--color-sbc)] text-[var(--color-on-accent)]'
                  : 'bg-[var(--color-bg-tertiary)] hover:bg-[var(--color-sbc)] hover:text-[var(--color-on-accent)] text-[var(--color-text-secondary)]'
              }`}
              title={isMcu ? 'Disable MCU — SBC acts as comms hub only' : 'Enable MCU — allows GPIO sub-components on this SBC'}
            >
              {isMcu ? '● MCU Enabled' : '○ Enable MCU'}
            </button>
          )}
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-3 space-y-4">
        {/* Attached Components — sub-components and non-feature groups, excluding "other" group */}
        {childNodes.filter((n) => {
          const d = n.data as Record<string, unknown>;
          const group = (d.componentGroup as string) || 'other';
          if (group === 'other') return false;
          return n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
        }).length > 0 && (
          <ChildNodesList
            childNodes={childNodes.filter((n) => {
              const d = n.data as Record<string, unknown>;
              const group = (d.componentGroup as string) || 'other';
              if (group === 'other') return false;
              return n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
            })}
            onSelectSection={onSelectSection}
            onSelectNode={onSelectNode}
            title="Attached Components"
          />
        )}

        {/* Features list — features, feature groups, and anything in "other" group */}
        {childNodes.filter((n) => {
          const d = n.data as Record<string, unknown>;
          const group = (d.componentGroup as string) || 'other';
          if (group === 'other') return true;
          return n.type === 'feature' || (n.type === 'group' && !!d.isFeature);
        }).length > 0 && (
          <ChildNodesList
            childNodes={childNodes.filter((n) => {
              const d = n.data as Record<string, unknown>;
              const group = (d.componentGroup as string) || 'other';
              if (group === 'other') return true;
              return n.type === 'feature' || (n.type === 'group' && !!d.isFeature);
            })}
            onSelectSection={onSelectSection}
            onSelectNode={onSelectNode}
            title="Features"
          />
        )}

        {/* Add buttons */}
        <div className="space-y-2">
          {!canAddSubComponents && (
            <div className="text-xs text-[var(--color-text-secondary)] px-2 py-2 bg-[var(--color-bg-primary)] rounded-lg">
              Enable MCU mode to add GPIO sub-components to this SBC.
            </div>
          )}
          <div className="flex gap-2">
            <button
              onClick={() => canAddSubComponents && setAddingType(addingType === 'sub' ? null : 'sub')}
              disabled={!canAddSubComponents}
              className={`flex-1 flex items-center justify-center gap-1 px-3 py-2 rounded-lg text-xs font-medium transition-colors ${
                !canAddSubComponents
                  ? 'bg-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] opacity-40 cursor-not-allowed'
                  : addingType === 'sub'
                  ? 'bg-[var(--color-accent)] text-[var(--color-on-accent)]'
                  : 'bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]'
              }`}
            >
              <svg width="12" height="12" viewBox="0 0 12 12" fill="none">
                <path d="M6 2v8M2 6h8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
              </svg>
              Sub-Component
            </button>
            <button
              onClick={() => setAddingType(addingType === 'feature' ? null : 'feature')}
              className={`flex-1 flex items-center justify-center gap-1 px-3 py-2 rounded-lg text-xs font-medium transition-colors ${
                addingType === 'feature'
                  ? 'bg-[var(--color-accent)] text-[var(--color-on-accent)]'
                  : 'bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]'
              }`}
            >
              <svg width="12" height="12" viewBox="0 0 12 12" fill="none">
                <path d="M6 2v8M2 6h8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
              </svg>
              Feature
            </button>
          </div>

          {/* Add pickers: one fold shell; sub<->feature swap in place. */}
          {adderMotion.mounted && (
            <div className="kl-fold-v" data-phase={adderMotion.phase} inert={adderMotion.phase === 'closing'} style={adderMotion.vars}>
              <div>
                {(addingType ?? lastAdderType.current) === 'sub' ? (
                <div className="border border-[var(--color-bg-tertiary)] rounded-lg p-3 space-y-3">
              {subComponentQuick.map((group) => (
                <div key={group.group}>
                  <h4 className="text-[10px] font-semibold text-[var(--color-text-secondary)] uppercase tracking-wider mb-1">
                    {group.label}
                  </h4>
                  <div className="flex flex-wrap gap-1">
                    {group.types.map((t) => (
                      <button
                        key={t}
                        onClick={() => onAddSubComponent(t)}
                        className="px-2 py-1 rounded text-[10px] border border-[var(--color-bg-tertiary)] hover:border-[var(--color-accent)] hover:bg-[var(--color-bg-primary)] transition-all"
                      >
                        {schemas[t]?.display_name || t}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
                </div>
                ) : (
                <div className="border border-[var(--color-bg-tertiary)] rounded-lg p-3 space-y-3">
              {FEATURE_GROUPS.map((group) => (
                <div key={group.group}>
                  <h4 className="text-[10px] font-semibold text-[var(--color-text-secondary)] uppercase tracking-wider mb-1">
                    {group.label}
                  </h4>
                  <div className="flex flex-wrap gap-1">
                    {group.types.map((t) => {
                      const alreadyAdded = t !== 'gcode_macro' && Object.values(allConfigFiles).some(
                        (configFile) => configFile.sections.some((section) => section.section_type === t),
                      );
                      return (
                        <button
                          key={t}
                          onClick={() => onAddFeature(t)}
                          disabled={alreadyAdded}
                          className={`px-2 py-1 rounded text-[10px] border transition-all ${
                            alreadyAdded
                              ? 'border-[var(--color-bg-tertiary)] opacity-40 cursor-not-allowed line-through'
                              : 'border-[var(--color-bg-tertiary)] hover:border-[var(--color-accent)] hover:bg-[var(--color-bg-primary)]'
                          }`}
                        >
                          {schemas[t]?.display_name || t}
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}
                </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
