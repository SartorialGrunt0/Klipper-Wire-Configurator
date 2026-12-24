import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import {
  CARTESIAN_STEPPERS,
  COMPONENT_GROUP_MAP,
  DELTA_STEPPERS,
  FEATURE_GROUPS,
  FEATURE_TYPES,
  GROUP_DISPLAY_NAMES,
  PROBE_SECTION_TYPES,
  SUB_COMPONENT_GROUPS,
  SUB_COMPONENT_TYPES,
  STEPPER_DRIVER_TYPES,
  getComponentGroup,
  isDynamicSubComponentType,
  subComponentGroupsForKinematics,
} from '@/constants/sectionGroups';

const src = (rel: string) =>
  readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf-8');

describe('sectionGroups taxonomy', () => {
  it('maps every listed sub-component type to its own group', () => {
    for (const { group, types } of SUB_COMPONENT_GROUPS) {
      for (const type of types) {
        expect(COMPONENT_GROUP_MAP[type], type).toBe(group);
        expect(SUB_COMPONENT_TYPES.has(type), type).toBe(true);
        expect(getComponentGroup(type), type).toBe(group);
      }
    }
    expect(SUB_COMPONENT_TYPES.has('printer')).toBe(true);
  });

  it('classes dynamic stepper/extruder sections and features consistently', () => {
    expect(isDynamicSubComponentType('stepper_x')).toBe(true);
    expect(isDynamicSubComponentType('extruder1')).toBe(true);
    expect(isDynamicSubComponentType('fan')).toBe(false);
    expect(getComponentGroup('stepper_z2')).toBe('stepper');
    expect(getComponentGroup('extruder2')).toBe('extruder');
    // graphStore's copy omitted the feature tail (a lone bed_mesh node
    // grouped as `bed_mesh`, grouped ones as `bed_leveling`).
    expect(getComponentGroup('bed_mesh', true)).toBe('bed_leveling');
    expect(getComponentGroup('gcode_macro', true)).toBe('gcode_macro');
    expect(getComponentGroup('virtual_sdcard', true)).toBe('virtual_sdcard');
    expect(getComponentGroup('mystery_section')).toBe('other');
    for (const group of FEATURE_GROUPS) {
      for (const type of group.types) {
        expect(FEATURE_TYPES.has(type), type).toBe(true);
      }
    }
  });

  it('keeps servo in its own group and holds the AddMenu superset', () => {
    const typesOf = (group: string) =>
      SUB_COMPONENT_GROUPS.find((g) => g.group === group)?.types ?? [];
    expect(typesOf('servo')).toEqual(['servo']);
    expect(typesOf('pin')).not.toContain('servo');
    expect(typesOf('stepper_driver')).toEqual(STEPPER_DRIVER_TYPES);
    expect(STEPPER_DRIVER_TYPES).toContain('tmc2660');
    expect(typesOf('led')).toEqual(expect.arrayContaining(['pca9533', 'pca9632']));
    expect(typesOf('probe')).toEqual(PROBE_SECTION_TYPES);
    expect(PROBE_SECTION_TYPES).toContain('smart_effector');
  });

  it('swaps the stepper list for delta kinematics only', () => {
    const steppers = (kin: string) =>
      subComponentGroupsForKinematics(kin).find((g) => g.group === 'stepper')?.types;
    expect(steppers('cartesian')).toEqual(CARTESIAN_STEPPERS);
    expect(steppers('corexy')).toEqual(CARTESIAN_STEPPERS);
    expect(steppers('delta')).toEqual(DELTA_STEPPERS);
    expect(steppers('rotary_delta')).toEqual(DELTA_STEPPERS);
  });

  it('has display names for every group', () => {
    for (const { group } of [...SUB_COMPONENT_GROUPS, ...FEATURE_GROUPS]) {
      if (group === 'gcode') continue;
      expect(GROUP_DISPLAY_NAMES[group], group).toBeTruthy();
    }
    expect(GROUP_DISPLAY_NAMES.printer).toBe('Printer');
    expect(GROUP_DISPLAY_NAMES.other).toBe('Other');
  });
});

describe('sectionGroups drift law (import, do not restate)', () => {
  it('AddMenu and the settings components build their lists from the shared module', () => {
    const addMenu = src('../../components/AddMenu.tsx');
    // HardwareOverviewPanel + ChildNodesList own the sub-component / feature
    // pickers (extracted from SettingsPanel in LF-F1); SettingsPanel itself
    // must still never restate the taxonomy.
    const overview = src('../../components/settings/HardwareOverviewPanel.tsx');
    const childList = src('../../components/settings/ChildNodesList.tsx');
    const settings = src('../../components/SettingsPanel.tsx');
    expect(addMenu, 'AddMenu').toMatch(/from '\.\.\/constants\/sectionGroups'/);
    for (const [name, text] of [['HardwareOverviewPanel', overview], ['ChildNodesList', childList]] as const) {
      expect(text, name).toMatch(/from '\.\.\/\.\.\/constants\/sectionGroups'/);
    }
    for (const [name, text] of [['AddMenu', addMenu], ['HardwareOverviewPanel', overview], ['ChildNodesList', childList], ['SettingsPanel', settings]] as const) {
      expect(text, name).not.toMatch(/const\s+(BASE_SUB_COMPONENT_GROUPS|BASE_SUB_COMPONENT_QUICK|FEATURE_TYPES|FEATURE_QUICK|SIDEBAR_GROUP_NAMES)\b/);
      expect(text, name).not.toMatch(/const\s+(CARTESIAN_STEPPERS_QUICK|DELTA_STEPPERS_QUICK|DELTA_KINEMATICS_QUICK|CARTESIAN_STEPPERS|DELTA_STEPPERS)\b/);
      expect(text, name).not.toContain("'tmc2660'");
      expect(text, name).not.toContain("'pca9533'");
    }
  });

  it('pins display_status as a feature type, never a sub-component type', () => {
    expect(FEATURE_TYPES.has('display_status')).toBe(true);
    expect(SUB_COMPONENT_TYPES.has('display_status')).toBe(false);
  });

  it('AddMenu classifies sections by the shared FEATURE_TYPES table', () => {
    const addMenu = src('../../components/AddMenu.tsx');
    expect(addMenu).toMatch(/FEATURE_TYPES as FEATURE_TYPE_SET/);
    expect(addMenu).toMatch(/FEATURE_TYPE_SET\.has\(sec\.section_type\)/);
  });

  it('graphBuilder and graphStore delegate classification to the shared module', () => {
    for (const rel of ['../../utils/graphBuilder.ts', '../../stores/graphStore.ts']) {
      const text = src(rel);
      expect(text, rel).toMatch(/from '\.\.\/constants\/sectionGroups'/);
      expect(text, rel).not.toMatch(/const\s+(COMPONENT_GROUP_MAP|SUB_COMPONENT_TYPES|FEATURE_TYPES|GROUP_DISPLAY_NAMES)\b/);
      expect(text, rel).not.toMatch(/const\s+(SUB_TYPES|FEAT_TYPES|STEPPER_SECTION_RE|EXTRUDER_SECTION_RE)\b/);
      expect(text, rel).not.toMatch(/function\s+(getComponentGroup|isDynamicSubComponentType)\b/);
    }
  });

  it('sectionNaming and macroDesigner share the driver/probe type lists', () => {
    const naming = src('../../utils/sectionNaming.ts');
    expect(naming).toMatch(/from '\.\.\/constants\/sectionGroups'/);
    expect(naming).not.toContain("'tmc2660'");
    const macro = src('../../utils/macroDesigner.ts');
    expect(macro).toMatch(/from '\.\.\/constants\/sectionGroups'/);
    expect(macro).not.toContain("'smart_effector'");
  });
});
