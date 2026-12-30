/**
 * Canonical test factories shared across the frontend suite (D-25) so a
 * schema change lands once. Deliberately kept outside the vitest coverage
 * include globs: this is test infrastructure, not product code.
 */
import type { ConfigFile, ConfigParam, ConfigSection } from '../types/config';
import type { MachineProfile, MacroSourceItem } from '../types/macroDesigner';
import type { NativeFlashProfileSummary } from '../services/api';
import type { SeverityVisibility } from '../utils/validationVisibility';

export function machineProfile(overrides: Partial<MachineProfile> = {}): MachineProfile {
  return {
    shape: 'rect',
    kinematics: 'corexy',
    minX: 0, maxX: 300, minY: 0, maxY: 300, minZ: 0, maxZ: 250,
    moveMinX: -5, moveMaxX: 305, moveMinY: -5, moveMaxY: 305,
    centerX: 150, centerY: 150, radius: null,
    homeX: 0, homeY: 0, homeZ: 0,
    hasProbe: true, probeOffsetX: 0, probeOffsetY: 0,
    probeSamples: 3, probeSpeed: 5, probeLiftSpeed: 10, probeSampleRetractDist: 2,
    horizontalMoveZ: 5, nozzleMaxTemp: 260, bedMaxTemp: 120,
    maxExtrudeCrossSection: 100, maxVelocity: 500, maxAccel: 3000,
    noGoZones: [], dockPosition: null, homingOverride: null, featurePoints: {},
    ...overrides,
  };
}

export function macroSource(gcode: string, overrides: Partial<MacroSourceItem> = {}): MacroSourceItem {
  return {
    key: 'test',
    source: 'draft',
    title: 'TEST',
    renameExisting: '',
    description: '',
    variables: '',
    gcode,
    ...overrides,
  };
}

export function configParam(key: string, value = 'x', overrides: Partial<ConfigParam> = {}): ConfigParam {
  return {
    key,
    value,
    is_commented_out: false,
    comment: '',
    separator: ':',
    ...overrides,
  };
}

export function configSection(overrides: Partial<ConfigSection> = {}): ConfigSection {
  return {
    section_type: 'mcu',
    section_name: '',
    full_header: 'mcu',
    line_number: 1,
    params: [],
    header_comments: [],
    trailing_comments: [],
    is_commented_out: false,
    ...overrides,
  };
}

export function configFile(sections: ConfigSection[] = [configSection()]): ConfigFile {
  return {
    filename: 'printer.cfg',
    sections,
    includes: [],
    header_comments: [],
    raw_text: '',
  };
}

export function flashProfileSummary(overrides: Partial<NativeFlashProfileSummary> = {}): NativeFlashProfileSummary {
  return {
    name: 'Profile',
    target: 'klipper',
    checkout_path: '/home/pi/klipper',
    flash_device: '',
    flash_method: 'make_flash',
    assignment_count: 0,
    created: 0,
    modified: 0,
    ...overrides,
  };
}

/** Everything-visible severity filter — the default used where a test does not
 *  exercise Settings > Validation visibility. Moved out of the production
 *  module (dead-export sweep #97): nothing in prod reads it. */
export const ALL_VISIBLE: SeverityVisibility = {
  enabled: true,
  showError: true,
  showWarning: true,
  showInfo: true,
};
