import type { AppNode, ValidationStatus } from '../types/graph';
import { combineValidationStatuses } from './validationStatus';

/**
 * Pure per-node validation-status lookups, moved verbatim from App.tsx
 * (LF-F8a). App's validation->node-status effect composes these; keep the
 * status MODEL here so it stays unit-testable outside React.
 */
export function getSectionValidationKey(configFile: string | undefined, sectionHeader: string): string {
  return `${configFile || ''}::${sectionHeader}`;
}

export function getSectionStatus(
  sectionStatuses: Map<string, ValidationStatus>,
  configFile: string | undefined,
  sectionHeader: string,
): ValidationStatus {
  return sectionStatuses.get(getSectionValidationKey(configFile, sectionHeader)) || 'valid';
}

export function getDirectNodeStatus(
  node: AppNode,
  sectionStatuses: Map<string, ValidationStatus>,
): ValidationStatus {
  const nodeData = node.data as Record<string, unknown>;

  if (node.type === 'subComponent' || node.type === 'feature') {
    const sectionHeader = nodeData.sectionHeader;
    const configFile = typeof nodeData.configFile === 'string' ? nodeData.configFile : undefined;
    return typeof sectionHeader === 'string'
      ? getSectionStatus(sectionStatuses, configFile, sectionHeader)
      : 'valid';
  }

  if (node.type === 'group') {
    const children = Array.isArray(nodeData.children)
      ? nodeData.children as Array<{ sectionHeader?: string; configFile?: string }>
      : [];
    const fallbackConfigFile = typeof nodeData.configFile === 'string' ? nodeData.configFile : undefined;
    return combineValidationStatuses(children.map((child) => (
      typeof child.sectionHeader === 'string'
        ? getSectionStatus(sectionStatuses, child.configFile || fallbackConfigFile, child.sectionHeader)
        : 'valid'
    )));
  }

  return 'valid';
}
