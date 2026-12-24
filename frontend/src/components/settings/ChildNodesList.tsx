import { useCallback, useMemo, useState } from 'react';
import { GROUP_DISPLAY_NAMES } from '../../constants/sectionGroups';
import { useVisibility } from '../../stores/validationSettingsStore';
import type { AppNode, ValidationStatus } from '../../types/graph';
import { getValidationStatusColor, hasValidationDot } from '../../utils/validationStatus';
import { validationDotsVisible } from '../../utils/validationVisibility';

/** Collapsible list of a hardware node's attached sub-components / features. */
export default function ChildNodesList({
  childNodes,
  onSelectSection,
  onSelectNode,
  title,
}: {
  childNodes: AppNode[];
  onSelectSection: (header: string, configFile?: string | null, lineNumber?: number | null) => void;
  onSelectNode: (nodeId: string) => void;
  title?: string;
}) {
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({});
  // Settings > Validation: status dots render only when error/warning
  // findings are visible.
  const dotsVisible = validationDotsVisible(useVisibility());

  // Group child nodes by componentGroup
  const groups = useMemo(() => {
    const map = new Map<string, AppNode[]>();
    for (const n of childNodes) {
      const d = n.data as Record<string, unknown>;
      const group = (d.componentGroup as string) || (n.type === 'group' ? (d.componentGroup as string) || 'other' : 'other');
      if (!map.has(group)) map.set(group, []);
      map.get(group)!.push(n);
    }
    return map;
  }, [childNodes]);

  const toggleGroup = useCallback((group: string) => {
    setExpandedGroups((prev) => ({ ...prev, [group]: !prev[group] }));
  }, []);

  return (
    <div>
      <h3 className="text-xs font-semibold text-[var(--color-text-secondary)] uppercase tracking-wider mb-2">
        {title || 'Attached Components'} ({childNodes.length})
      </h3>
      <div className="space-y-1">
        {Array.from(groups.entries()).map(([group, nodes]) => {
          // "other" group — render items flat with no foldout wrapper
          if (group === 'other') {
            return nodes.map((n) => {
              const d = n.data as Record<string, unknown>;
              const nodeStatus = (d.validationStatus as ValidationStatus | undefined) || 'valid';
              return (
                <button
                  key={n.id}
                  onClick={() => {
                    if (n.type === 'group') { onSelectNode(n.id); return; }
                    if (d.sectionHeader) onSelectSection(d.sectionHeader as string, d.configFile as string | undefined, typeof d.sectionLineNumber === 'number' ? d.sectionLineNumber as number : null);
                  }}
                  className="flex items-center gap-2 w-full px-2 py-1.5 rounded-lg text-xs text-left hover:bg-[var(--color-bg-primary)] transition-colors"
                >
                  {dotsVisible && hasValidationDot(nodeStatus) && (
                    <span className="w-2 h-2 rounded-full" style={{ backgroundColor: getValidationStatusColor(nodeStatus) }} />
                  )}
                  <span className="text-[var(--color-text-primary)]">{d.label as string}</span>
                </button>
              );
            });
          }

          if (nodes.length === 1) {
            // Single node — show directly (no foldout wrapper)
            const n = nodes[0];
            const d = n.data as Record<string, unknown>;
            const nodeStatus = (d.validationStatus as ValidationStatus | undefined) || 'valid';
            return (
              <button
                key={n.id}
                onClick={() => {
                  if (n.type === 'group') {
                    onSelectNode(n.id);
                    return;
                  }
                  if (d.sectionHeader) onSelectSection(d.sectionHeader as string, d.configFile as string | undefined, typeof d.sectionLineNumber === 'number' ? d.sectionLineNumber as number : null);
                }}
                className="flex items-center gap-2 w-full px-2 py-1.5 rounded-lg text-xs text-left hover:bg-[var(--color-bg-primary)] transition-colors"
              >
                {dotsVisible && hasValidationDot(nodeStatus) && (
                  <span className="w-2 h-2 rounded-full" style={{ backgroundColor: getValidationStatusColor(nodeStatus) }} />
                )}
                <span className="text-[var(--color-text-primary)]">{d.label as string}</span>
                <span className="text-[10px] text-[var(--color-text-secondary)] ml-auto">{n.type}</span>
              </button>
            );
          }

          // Multiple nodes in same group — foldable section
          const isExpanded = !!expandedGroups[group];
          const groupLabel = GROUP_DISPLAY_NAMES[group] || group;
          const groupStatus = nodes.some((n) => (n.data as Record<string, unknown>).validationStatus === 'error')
            ? 'error'
            : nodes.some((n) => (n.data as Record<string, unknown>).validationStatus === 'warning')
              ? 'warning'
              : 'valid';
          return (
            <div key={group}>
              <button
                onClick={() => toggleGroup(group)}
                className="flex items-center gap-2 w-full px-2 py-1.5 rounded-lg text-xs text-left hover:bg-[var(--color-bg-primary)] transition-colors"
              >
                <svg
                  width="10" height="10" viewBox="0 0 10 10" fill="none"
                  className={`transition-transform shrink-0 ${isExpanded ? 'rotate-90' : ''}`}
                >
                  <path d="M3 1l4 4-4 4" stroke="currentColor" strokeWidth="1.5" />
                </svg>
                {dotsVisible && hasValidationDot(groupStatus) && (
                  <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: getValidationStatusColor(groupStatus) }} />
                )}
                <span className="text-[var(--color-text-primary)] font-medium">{groupLabel}</span>
                <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] ml-auto">
                  {nodes.length}
                </span>
              </button>
              {isExpanded && (
                <div className="ml-4 space-y-0.5 mt-0.5">
                  {nodes.map((n) => {
                    const d = n.data as Record<string, unknown>;
                    const nodeStatus = (d.validationStatus as ValidationStatus | undefined) || 'valid';
                    // For group nodes, show each child item within
                    if (n.type === 'group' && Array.isArray(d.children)) {
                      return (
                        <div key={n.id} className="space-y-0.5">
                          <button
                            onClick={() => onSelectNode(n.id)}
                            className="flex items-center gap-2 w-full px-2 py-1 rounded text-xs text-left hover:bg-[var(--color-bg-primary)] transition-colors"
                          >
                            {dotsVisible && hasValidationDot(nodeStatus) && (
                              <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: getValidationStatusColor(nodeStatus) }} />
                            )}
                            <span className="text-[var(--color-text-primary)] truncate font-medium">{d.label as string}</span>
                            <span className="text-[10px] text-[var(--color-text-secondary)] ml-auto">open</span>
                          </button>
                          <div className="ml-3 space-y-0.5">
                            {(d.children as Array<{ label: string; sectionHeader: string; configFile?: string; sectionLineNumber?: number; validationStatus?: ValidationStatus }>).map((child, ci) => (
                              <button
                                key={`${n.id}_${child.configFile || 'cfg'}_${child.sectionHeader}_${ci}`}
                                onClick={() => onSelectSection(child.sectionHeader, child.configFile ?? null, child.sectionLineNumber ?? null)}
                                className="flex items-center gap-2 w-full px-2 py-1 rounded text-xs text-left hover:bg-[var(--color-bg-primary)] transition-colors"
                              >
                                {dotsVisible && hasValidationDot(child.validationStatus || 'valid') && (
                                  <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: getValidationStatusColor(child.validationStatus || 'valid') }} />
                                )}
                                <span className="text-[var(--color-text-primary)] truncate">{child.label}</span>
                              </button>
                            ))}
                          </div>
                        </div>
                      );
                    }
                    return (
                      <button
                        key={n.id}
                        onClick={() => {
                          if (d.sectionHeader) onSelectSection(d.sectionHeader as string, d.configFile as string | undefined, typeof d.sectionLineNumber === 'number' ? d.sectionLineNumber as number : null);
                        }}
                        className="flex items-center gap-2 w-full px-2 py-1 rounded text-xs text-left hover:bg-[var(--color-bg-primary)] transition-colors"
                      >
                        {dotsVisible && hasValidationDot(nodeStatus) && (
                          <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: getValidationStatusColor(nodeStatus) }} />
                        )}
                        <span className="text-[var(--color-text-primary)] truncate">{d.label as string}</span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
