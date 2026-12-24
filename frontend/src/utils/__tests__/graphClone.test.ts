/**
 * graphClone (CX-07 split of duplicateNode's clone logic) — pure-helper pins.
 * End-to-end duplicateNode behaviour stays pinned in
 * stores/__tests__/graphStore.test.ts; these tests lock the seams the store
 * now delegates to.
 */

import { describe, expect, it } from 'vitest';
import {
  buildAllSectionHeaders,
  buildClonedNode,
  buildHardwareChildClone,
  cloneGroupChildrenData,
  cloneSectionNodeData,
  incrementSectionName,
  planHardwareClone,
  type CloneConfigDeps,
} from '../graphClone';
import type { AppNode } from '../../types/graph';
import type { ConfigFile, ConfigParam, ConfigSection } from '../../types/config';

function param(key: string, value: string): ConfigParam {
  return { key, value, is_commented_out: false, comment: '', separator: ':' };
}

function section(over: Partial<ConfigSection>): ConfigSection {
  return {
    section_type: 'probe',
    section_name: '',
    full_header: 'probe',
    line_number: 1,
    params: [],
    header_comments: [],
    trailing_comments: [],
    is_commented_out: false,
    ...over,
  };
}

function file(filename: string, sections: ConfigSection[]): ConfigFile {
  return { filename, sections, includes: [], header_comments: [] };
}

/** Config seam with fake bound actions; addSection appends so live
 *  getSection lookups observe earlier adds, as the real store does. */
function fakeDeps(configFiles: Record<string, ConfigFile>) {
  const added: Array<{ filename: string; section: ConfigSection }> = [];
  const deps: CloneConfigDeps & { added: typeof added } = {
    configFiles,
    schemas: {},
    getSection: (filename, fullHeader) =>
      configFiles[filename]?.sections.find((s) => s.full_header === fullHeader),
    addSection: (filename, section) => {
      added.push({ filename, section });
      configFiles[filename].sections.push(section);
    },
    added,
  };
  return deps;
}

describe('graphClone.incrementSectionName', () => {
  it('increments a _N suffix from 2 and records the header in the shared set', () => {
    const files = {
      'p.cfg': file('p.cfg', [
        section({ section_type: 'output_pin', section_name: 'led', full_header: 'output_pin led' }),
        section({ section_type: 'output_pin', section_name: 'led_2', full_header: 'output_pin led_2' }),
      ]),
    };
    const allHeaders = buildAllSectionHeaders(files);
    const src = section({ section_type: 'output_pin', section_name: 'led', full_header: 'output_pin led' });

    const first = incrementSectionName(src, allHeaders, files);
    expect(first).toEqual({ newSectionType: 'output_pin', newName: 'led_3', newHeader: 'output_pin led_3' });

    // Same-batch sibling must skip the just-reserved header, not collide
    const second = incrementSectionName(src, allHeaders, files);
    expect(second.newHeader).toBe('output_pin led_4');
    expect(allHeaders.has('output_pin led_4')).toBe(true);
  });

  it('routes dynamic stepper types through buildUniqueSectionDraft', () => {
    const files = {
      'p.cfg': file('p.cfg', [section({ section_type: 'stepper_x', full_header: 'stepper_x' })]),
    };
    const allHeaders = buildAllSectionHeaders(files);
    const rename = incrementSectionName(
      section({ section_type: 'stepper_x', full_header: 'stepper_x' }),
      allHeaders,
      files,
    );
    expect(rename).toEqual({ newSectionType: 'stepper_x1', newName: '', newHeader: 'stepper_x1' });
    expect(allHeaders.has('stepper_x1')).toBe(true);
  });
});

describe('graphClone.planHardwareClone', () => {
  const srcSections = [
    section({ section_type: 'mcu', section_name: 'mainboard', full_header: 'mcu mainboard', line_number: 1, params: [param('serial', '/dev/ttyACM0')] }),
    section({ section_type: 'stepper_x', full_header: 'stepper_x', line_number: 2, params: [param('step_pin', 'mainboard:PA0')] }),
    section({ section_type: 'printer', full_header: 'printer', line_number: 3 }),
    section({ section_type: 'include', section_name: '', full_header: 'include macros.cfg', line_number: 4 }),
  ];

  it('returns null without a configFile or when the source file is gone', () => {
    const files = { 'mainboard.cfg': file('mainboard.cfg', srcSections) };
    expect(planHardwareClone({ label: 'Board' }, fakeDeps(files))).toBeNull();
    expect(planHardwareClone({ configFile: 'ghost.cfg' }, fakeDeps(files))).toBeNull();
  });

  it('renames the mcu, drops include/printer, rewrites pins, and derives cloneData updates', () => {
    const files = { 'mainboard.cfg': file('mainboard.cfg', srcSections) };
    const plan = planHardwareClone(
      { configFile: 'mainboard.cfg', mcuName: 'mainboard', label: 'Mainboard', hardwareType: 'mainboard' },
      fakeDeps(files),
    )!;

    expect(plan.newMcuName).toBe('mainboard_2');
    expect(plan.newFilename).toBe('mainboard_2.cfg');
    expect(plan.newFile.sections.map((s) => s.full_header)).toEqual(['mcu mainboard_2', 'stepper_x']);
    expect(plan.newFile.includes).toEqual([]);
    expect(plan.newFile.sections.find((s) => s.section_type === 'mcu')?.params[0])
      .toEqual({ ...param('serial', '/dev/ttyACM0') });
    expect(plan.newFile.sections.find((s) => s.full_header === 'stepper_x')?.params[0].value)
      .toBe('mainboard_2:PA0');
    // params are copies, not shared references
    expect(plan.newFile.sections[0].params[0]).not.toBe(srcSections[0].params[0]);
    expect(plan.cloneDataUpdates).toEqual({
      configFile: 'mainboard_2.cfg', mcuName: 'mainboard_2', label: 'mainboard_2', isPrimary: false,
    });
  });

  it('skips taken mcu names and taken file names', () => {
    const files = {
      'mainboard.cfg': file('mainboard.cfg', [
        section({ section_type: 'mcu', section_name: 'mainboard', full_header: 'mcu mainboard' }),
        section({ section_type: 'mcu', section_name: 'mainboard_2', full_header: 'mcu mainboard_2' }),
      ]),
      'mainboard_3.cfg': file('mainboard_3.cfg', []),
    };
    const plan = planHardwareClone({ configFile: 'mainboard.cfg', mcuName: 'mainboard' }, fakeDeps(files))!;
    expect(plan.newMcuName).toBe('mainboard_3');
    expect(plan.newFilename).toBe('mainboard_3_2.cfg');
  });

  it('derives the mcu base name from the node label when mcuName is empty', () => {
    const files = { 'b.cfg': file('b.cfg', [section({ section_type: 'mcu', section_name: 'other', full_header: 'mcu other' })]) };
    const plan = planHardwareClone({ configFile: 'b.cfg', label: 'My Board' }, fakeDeps(files))!;
    expect(plan.newMcuName).toBe('my_board_2');
  });
});

describe('graphClone.cloneSectionNodeData', () => {
  it('duplicates the section and returns the cloneData updates', () => {
    const deps = fakeDeps({
      'p.cfg': file('p.cfg', [section({ section_type: 'probe', full_header: 'probe', params: [param('x_offset', '1')] })]),
    });
    const updates = cloneSectionNodeData(
      { configFile: 'p.cfg', sectionHeader: 'probe', sectionLineNumber: 1, label: 'Probe' },
      deps,
    );
    expect(updates).toEqual({
      sectionType: 'probe',
      sectionHeader: 'probe probe_2',
      sectionLineNumber: 0,
      label: 'Probe: probe_2',
    });
    expect(deps.added).toHaveLength(1);
    expect(deps.added[0].section.full_header).toBe('probe probe_2');
    expect(deps.added[0].section.line_number).toBe(0);
    expect(deps.added[0].section.params[0]).not.toBe(deps.configFiles['p.cfg'].sections[0].params[0]);
    expect(deps.added[0].section.params[0]).toEqual(param('x_offset', '1'));
  });

  it('falls back to the section type for the label when the node has none', () => {
    const deps = fakeDeps({ 'p.cfg': file('p.cfg', [section({ section_type: 'probe', full_header: 'probe' })]) });
    const updates = cloneSectionNodeData({ configFile: 'p.cfg', sectionHeader: 'probe' }, deps);
    expect(updates!.label).toBe('probe: probe_2');
  });

  it('returns null when the reference is incomplete or unresolvable', () => {
    const deps = fakeDeps({ 'p.cfg': file('p.cfg', [section({ section_type: 'probe', full_header: 'probe' })]) });
    expect(cloneSectionNodeData({ sectionHeader: 'probe' }, deps)).toBeNull();
    expect(cloneSectionNodeData({ configFile: 'p.cfg' }, deps)).toBeNull();
    expect(cloneSectionNodeData({ configFile: 'p.cfg', sectionHeader: 'ghost' }, deps)).toBeNull();
    expect(deps.added).toHaveLength(0);
  });
});

describe('graphClone.cloneGroupChildrenData', () => {
  it('gives sibling children of one source section distinct headers', () => {
    const deps = fakeDeps({
      'p.cfg': file('p.cfg', [section({ section_type: 'output_pin', section_name: 'led', full_header: 'output_pin led' })]),
    });
    const updates = cloneGroupChildrenData(
      {
        configFile: 'p.cfg',
        children: [
          { sectionType: 'output_pin', label: 'led', sectionHeader: 'output_pin led' },
          { sectionType: 'output_pin', label: 'led', sectionHeader: 'output_pin led' },
        ],
      },
      deps,
    );
    const children = updates!.children as Array<{ sectionHeader: string; label: string }>;
    expect(children[0].sectionHeader).toBe('output_pin led_2');
    expect(children[1].sectionHeader).toBe('output_pin led_3');
    // labels name the child's ORIGINAL section type
    expect(children[0].label).toBe('output_pin: led_2');
    expect(deps.added.map((a) => a.section.full_header)).toEqual(['output_pin led_2', 'output_pin led_3']);
  });

  it('returns undefined without a children list and carries unresolvable children over', () => {
    expect(cloneGroupChildrenData({ configFile: 'p.cfg' }, fakeDeps({}))).toBeUndefined();

    const deps = fakeDeps({ 'p.cfg': file('p.cfg', [section({ section_type: 'probe', full_header: 'probe' })]) });
    const ghost = { sectionType: 'probe', label: 'gone', sectionHeader: 'ghost' };
    const updates = cloneGroupChildrenData({ configFile: 'p.cfg', children: [ghost] }, deps);
    expect((updates!.children as unknown[])[0]).toBe(ghost);
    expect(deps.added).toHaveLength(0);
  });
});

describe('graphClone node builders', () => {
  const node = {
    id: 'n1', type: 'hardware', position: { x: 10, y: 20 },
    data: { label: 'Board' }, selected: true,
  } as unknown as AppNode;

  it('buildClonedNode offsets +40/+40, re-ids, and drops selection', () => {
    const clone = buildClonedNode(node, 'n2', { label: 'Board' });
    expect(clone.id).toBe('n2');
    expect(clone.position).toEqual({ x: 50, y: 60 });
    expect(clone.selected).toBe(false);
    expect(clone.type).toBe('hardware');
  });

  it('buildHardwareChildClone retargets file/parent and keeps the relative position', () => {
    const child = {
      id: 'c1', type: 'subComponent', parentId: 'hw1', position: { x: 5, y: 6 },
      data: { configFile: 'old.cfg', parentHardwareId: 'hw1' }, selected: true,
    } as unknown as AppNode;
    const clone = buildHardwareChildClone(child, 'c2', 'hw9', 'new.cfg');
    expect(clone.id).toBe('c2');
    expect(clone.parentId).toBe('hw9');
    expect(clone.position).toEqual({ x: 5, y: 6 });
    expect(clone.position).not.toBe(child.position);
    expect(clone.selected).toBe(false);
    expect(clone.data).toEqual({ configFile: 'new.cfg', parentHardwareId: 'hw9' });

    // A node type outside the parent-tracking set keeps its own data values
    const other = { ...child, type: 'custom', data: { configFile: 'old.cfg' } } as unknown as AppNode;
    const otherClone = buildHardwareChildClone(other, 'c3', 'hw9', 'new.cfg');
    expect(otherClone.data).toEqual({ configFile: 'new.cfg' });
  });
});
