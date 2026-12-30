import { describe, expect, it } from 'vitest';
import {
  applyGroupChildRenames,
  applyHeaderSwap,
  applyMcuRenameToFiles,
  applyNodeUpdates,
  applyRenames,
  demotedConfigFilename,
  stripMcuPrefixProjectWide,
  mcuHeaderFor,
  planPrimarySwap,
  primaryButtonState,
  renameMcuSections,
  swapMcuHeadersInPlace,
  type PlanNode,
  type PrimarySwapPlan,
} from '../mcuPrimary';
import type { ConfigFile } from '../../types/config';

function makeFile(filename: string, sections: ConfigFile['sections']): ConfigFile {
  return { filename, sections, includes: [], header_comments: [] };
}

function mcuSection(name: string, extraParams: Array<{ key: string; value: string }> = []): ConfigFile['sections'][number] {
  return {
    section_type: 'mcu',
    section_name: name,
    full_header: name ? `mcu ${name}` : 'mcu',
    line_number: 1,
    params: [
      { key: 'serial', value: '/dev/ttyACM0', is_commented_out: false, comment: '', separator: ':' },
      ...extraParams.map((p) => ({ ...p, is_commented_out: false, comment: '', separator: ':' })),
    ],
    header_comments: [],
    trailing_comments: [],
    is_commented_out: false,
  };
}

describe('demotedConfigFilename', () => {
  it('lowercases and underscores the mcu name', () => {
    expect(demotedConfigFilename('Main Board')).toBe('main_board.cfg');
  });

  it('handles single-word names', () => {
    expect(demotedConfigFilename('toolhead')).toBe('toolhead.cfg');
  });
});

describe('mcuHeaderFor', () => {
  it('returns bare [mcu] for empty name (primary)', () => {
    expect(mcuHeaderFor('')).toBe('mcu');
  });

  it('returns [mcu name] for named mcus', () => {
    expect(mcuHeaderFor('toolhead')).toBe('mcu toolhead');
  });
});

describe('renameMcuSections', () => {
  it('renames the mcu section header and rewrites pin prefixes', () => {
    const sections = [
      mcuSection('mainboard'),
      {
        section_type: 'stepper_x', section_name: '', full_header: 'stepper_x', line_number: 2,
        params: [{ key: 'step_pin', value: 'mainboard:PA0', is_commented_out: false, comment: '', separator: ':' }],
        header_comments: [], trailing_comments: [], is_commented_out: false,
      },
    ];
    const out = renameMcuSections(sections, 'mainboard', 'toolhead');
    expect(out[0].full_header).toBe('mcu toolhead');
    expect(out[0].section_name).toBe('toolhead');
    expect(out[1].params[0].value).toBe('toolhead:PA0');
  });

  it('promoting to primary strips the mcu name', () => {
    const sections = [mcuSection('toolhead')];
    const out = renameMcuSections(sections, 'toolhead', '');
    expect(out[0].full_header).toBe('mcu');
    expect(out[0].section_name).toBe('');
  });

  it('leaves unrelated sections untouched', () => {
    const sections = [mcuSection('toolhead'), mcuSection('expander')];
    const out = renameMcuSections(sections, 'toolhead', '');
    expect(out[1].full_header).toBe('mcu expander');
    expect(out[1].section_name).toBe('expander');
  });
});

describe('applyMcuRenameToFiles', () => {
  it('updates the target file and each listed child file, leaving others untouched', () => {
    const files: Record<string, ConfigFile> = {
      'printer.cfg': makeFile('printer.cfg', [
        mcuSection('mainboard'),
        {
          section_type: 'stepper_x', section_name: '', full_header: 'stepper_x', line_number: 2,
          params: [{ key: 'step_pin', value: 'mainboard:PA0', is_commented_out: false, comment: '', separator: ':' }],
          header_comments: [], trailing_comments: [], is_commented_out: false,
        },
      ]),
      'toolhead_board.cfg': makeFile('toolhead_board.cfg', [
        mcuSection('toolhead'),
        {
          section_type: 'extruder', section_name: '', full_header: 'extruder', line_number: 2,
          params: [{ key: 'step_pin', value: 'mainboard:PB0', is_commented_out: false, comment: '', separator: ':' }],
          header_comments: [], trailing_comments: [], is_commented_out: false,
        },
      ]),
      'other.cfg': makeFile('other.cfg', [mcuSection('expander')]),
    };

    const out = applyMcuRenameToFiles(files, 'printer.cfg', ['toolhead_board.cfg'], 'mainboard', 'spider', {});
    expect(out['printer.cfg'].sections[0].full_header).toBe('mcu spider');
    expect(out['printer.cfg'].sections[1].params[0].value).toBe('spider:PA0');
    expect(out['toolhead_board.cfg'].sections[1].params[0].value).toBe('spider:PB0');
    // Unlisted file is untouched
    expect(out['other.cfg'].sections[0].full_header).toBe('mcu expander');
    // Original record is not mutated
    expect(files['printer.cfg'].sections[0].full_header).toBe('mcu mainboard');
  });
});

describe('planPrimarySwap', () => {
  const nodes = [
    { id: 'mainboard', parentId: null, data: { configFile: 'printer.cfg' } },
    { id: 'toolhead', parentId: null, data: { configFile: 'toolhead_board.cfg' } },
    // children of the old primary
    { id: 'c1', parentId: 'mainboard', data: { configFile: 'printer.cfg' } },
    { id: 'c2', parentId: 'toolhead', data: { configFile: 'toolhead_board.cfg' } },
  ];

  it('renames old primary file to {name}.cfg and new primary file to printer.cfg, with child updates', () => {
    const plan = planPrimarySwap({
      oldPrimaryId: 'mainboard',
      oldMcuName: 'mainboard',
      newPrimaryId: 'toolhead',
      newConfigFile: 'toolhead_board.cfg',
      nodes,
    });
    expect(plan.renames).toEqual([
      { from: 'printer.cfg', to: 'mainboard.cfg' },
      { from: 'toolhead_board.cfg', to: 'printer.cfg' },
    ]);
    expect(plan.nodeUpdates).toContainEqual({ nodeId: 'mainboard', configFile: 'mainboard.cfg' });
    expect(plan.nodeUpdates).toContainEqual({ nodeId: 'c1', configFile: 'mainboard.cfg' });
    expect(plan.nodeUpdates).toContainEqual({ nodeId: 'toolhead', configFile: 'printer.cfg' });
    expect(plan.nodeUpdates).toContainEqual({ nodeId: 'c2', configFile: 'printer.cfg' });
  });

  it('skips the old-primary rename when there is no old primary', () => {
    const plan = planPrimarySwap({
      oldPrimaryId: null,
      oldMcuName: '',
      newPrimaryId: 'toolhead',
      newConfigFile: 'toolhead_board.cfg',
      nodes,
    });
    expect(plan.renames).toEqual([{ from: 'toolhead_board.cfg', to: 'printer.cfg' }]);
  });

  it('skips the new-primary rename when it is already printer.cfg', () => {
    const plan = planPrimarySwap({
      oldPrimaryId: null,
      oldMcuName: '',
      newPrimaryId: 'mainboard',
      newConfigFile: 'printer.cfg',
      nodes,
    });
    expect(plan.renames).toEqual([]);
    expect(plan.nodeUpdates).toEqual([]);
  });

  it('repoints group children whose configFile matches a renamed file', () => {
    // Group nodes carry their own configFile AND a children array where each
    // child also records its configFile. Both must be repointed when the file
    // is renamed, or clicking a group child resolves against a stale filename
    // and the sidebar shows nothing.
    const groupNode = {
      id: 'group1',
      type: 'group',
      parentId: 'mainboard',
      data: {
        configFile: 'printer.cfg',
        children: [
          { sectionHeader: 'bed_mesh', configFile: 'printer.cfg' },
          { sectionHeader: 'z_tilt', configFile: 'printer.cfg' },
        ],
      },
    };
    const plan = planPrimarySwap({
      oldPrimaryId: 'mainboard',
      oldMcuName: 'mainboard',
      newPrimaryId: 'toolhead',
      newConfigFile: 'toolhead_board.cfg',
      nodes: [...nodes, groupNode as unknown as PlanNode],
    });
    expect(plan.renames).toContainEqual({ from: 'printer.cfg', to: 'mainboard.cfg' });
    // The group node itself gets repointed…
    expect(plan.nodeUpdates).toContainEqual({ nodeId: 'group1', configFile: 'mainboard.cfg' });
    // …AND each child inside it.
    expect(plan.groupChildRenames).toContainEqual({ nodeId: 'group1', from: 'printer.cfg', to: 'mainboard.cfg' });
  });

  it('repoints ANY node referencing a renamed file, including standalone nodes', () => {
    // A standalone (parentless) sub-component may reference printer.cfg even
    // though it is not a child of the old primary — it must still be repointed.
    const standalone = {
      id: 'standalone1',
      type: 'subComponent',
      parentId: null,
      data: { configFile: 'printer.cfg', sectionHeader: 'probe' },
    };
    const plan = planPrimarySwap({
      oldPrimaryId: 'mainboard',
      oldMcuName: 'mainboard',
      newPrimaryId: 'toolhead',
      newConfigFile: 'toolhead_board.cfg',
      nodes: [...nodes, standalone as unknown as PlanNode],
    });
    expect(plan.nodeUpdates).toContainEqual({ nodeId: 'standalone1', configFile: 'mainboard.cfg' });
  });
});

describe('applying a PrimarySwapPlan', () => {
  const plan: PrimarySwapPlan = {
    renames: [
      { from: 'printer.cfg', to: 'mainboard.cfg' },
      { from: 'toolhead_board.cfg', to: 'printer.cfg' },
    ],
    nodeUpdates: [
      { nodeId: 'mainboard', configFile: 'mainboard.cfg' },
      { nodeId: 'toolhead', configFile: 'printer.cfg' },
    ],
    groupChildRenames: [
      { nodeId: 'group1', from: 'printer.cfg', to: 'mainboard.cfg' },
      { nodeId: 'missing-group', from: 'printer.cfg', to: 'mainboard.cfg' },
      { nodeId: 'no-children', from: 'printer.cfg', to: 'mainboard.cfg' },
    ],
  };

  it('applyRenames invokes the rename callback per planned rename in order', () => {
    const calls: Array<[string, string]> = [];
    applyRenames(plan, (from, to) => calls.push([from, to]));
    expect(calls).toEqual([
      ['printer.cfg', 'mainboard.cfg'],
      ['toolhead_board.cfg', 'printer.cfg'],
    ]);
  });

  it('applyNodeUpdates invokes the update callback per planned node update', () => {
    const calls: Array<{ nodeId: string; configFile: string }> = [];
    applyNodeUpdates(plan, (nodeId, data) => calls.push({ nodeId, configFile: data.configFile }));
    expect(calls).toEqual([
      { nodeId: 'mainboard', configFile: 'mainboard.cfg' },
      { nodeId: 'toolhead', configFile: 'printer.cfg' },
    ]);
  });

  it('applyGroupChildRenames repoints matching children and skips missing/non-array groups', () => {
    const calls: Array<{ nodeId: string; children: unknown }> = [];
    const nodes: PlanNode[] = [
      {
        id: 'group1',
        type: 'group',
        data: {
          children: [
            { sectionHeader: 'bed_mesh', configFile: 'printer.cfg' },
            { sectionHeader: 'z_tilt', configFile: 'other.cfg' },
          ],
        },
      },
      { id: 'no-children', type: 'group', data: { children: 'oops' } },
    ];

    applyGroupChildRenames(plan, nodes, (nodeId, data) => calls.push({ nodeId, children: data.children }));

    expect(calls).toEqual([{
      nodeId: 'group1',
      children: [
        { sectionHeader: 'bed_mesh', configFile: 'mainboard.cfg' },
        { sectionHeader: 'z_tilt', configFile: 'other.cfg' },
      ],
    }]);
  });
});

describe('same-file promote (#95)', () => {
  // Degenerate single-file project: BOTH MCUs' sections live in printer.cfg.
  // Renaming printer.cfg to {oldName}.cfg (rename #1) while rename #2 is
  // skipped (newConfigFile is already printer.cfg) leaves a project with NO
  // printer.cfg. Law: a valid [mcu] must remain in the main file, so the
  // same-file swap renames NO files — it swaps the [mcu] headers in place.
  const sameFileNodes: PlanNode[] = [
    { id: 'mainboard', parentId: null, data: { configFile: 'printer.cfg', mcuName: 'mainboard', isPrimary: true } },
    { id: 'toolhead', parentId: null, data: { configFile: 'printer.cfg', mcuName: 'toolhead' } },
    { id: 'c1', parentId: 'mainboard', data: { configFile: 'printer.cfg' } },
  ];

  const sameFileOpts = {
    oldPrimaryId: 'mainboard',
    oldMcuName: 'mainboard',
    newPrimaryId: 'toolhead',
    newConfigFile: 'printer.cfg',
    nodes: sameFileNodes,
  };

  it('emits NO file renames and NO node updates when both endpoints share printer.cfg', () => {
    const plan = planPrimarySwap(sameFileOpts);
    expect(plan.renames).toEqual([]);
    expect(plan.nodeUpdates).toEqual([]);
    expect(plan.groupChildRenames).toEqual([]);
  });

  it('carries an in-place headerSwap naming the promoted/demoted MCUs', () => {
    const plan = planPrimarySwap(sameFileOpts);
    expect(plan.headerSwap).toEqual({
      file: 'printer.cfg',
      promotedMcuName: 'toolhead',
      demotedMcuName: 'mainboard',
    });
  });

  it('detects the shared file from the old primary node, not a hardcoded printer.cfg', () => {
    // Both endpoints in one NON-printer.cfg file: still no renames.
    const nodes: PlanNode[] = [
      { id: 'a', parentId: null, data: { configFile: 'boards.cfg', mcuName: 'alpha', isPrimary: true } },
      { id: 'b', parentId: null, data: { configFile: 'boards.cfg', mcuName: 'beta' } },
    ];
    const plan = planPrimarySwap({
      oldPrimaryId: 'a',
      oldMcuName: 'alpha',
      newPrimaryId: 'b',
      newConfigFile: 'boards.cfg',
      nodes,
    });
    expect(plan.renames).toEqual([]);
    expect(plan.headerSwap).toEqual({ file: 'boards.cfg', promotedMcuName: 'beta', demotedMcuName: 'alpha' });
  });

  it('cross-file swaps keep the two renames and carry NO headerSwap', () => {
    const nodes: PlanNode[] = [
      { id: 'mainboard', parentId: null, data: { configFile: 'printer.cfg', mcuName: 'mainboard', isPrimary: true } },
      { id: 'toolhead', parentId: null, data: { configFile: 'toolhead_board.cfg', mcuName: 'toolhead' } },
    ];
    const plan = planPrimarySwap({
      oldPrimaryId: 'mainboard',
      oldMcuName: 'mainboard',
      newPrimaryId: 'toolhead',
      newConfigFile: 'toolhead_board.cfg',
      nodes,
    });
    expect(plan.renames).toEqual([
      { from: 'printer.cfg', to: 'mainboard.cfg' },
      { from: 'toolhead_board.cfg', to: 'printer.cfg' },
    ]);
    expect(plan.headerSwap).toBeUndefined();
  });

  it('promote with NO old primary stays rename-only (no headerSwap)', () => {
    const plan = planPrimarySwap({
      oldPrimaryId: null,
      oldMcuName: '',
      newPrimaryId: 'toolhead',
      newConfigFile: 'printer.cfg',
      nodes: sameFileNodes,
    });
    expect(plan.renames).toEqual([]);
    expect(plan.headerSwap).toBeUndefined();
  });
});

describe('swapMcuHeadersInPlace (#95)', () => {
  function stepper(label: string, stepPin: string) {
    return {
      section_type: 'stepper_x', section_name: label, full_header: 'stepper_x', line_number: 10,
      params: [{ key: 'step_pin', value: stepPin, is_commented_out: false, comment: '', separator: ':' }],
      header_comments: [], trailing_comments: [], is_commented_out: false,
    };
  }

  it('named demoted primary: promoted takes [mcu], demoted stays [mcu name], pins follow', () => {
    const sections = [
      mcuSection('mainboard'),
      mcuSection('toolhead'),
      stepper('s1', 'toolhead:PB0'),
      stepper('s2', 'mainboard:PA0'),
      mcuSection('expander'),
    ];
    const out = swapMcuHeadersInPlace(sections, 'toolhead', 'mainboard');
    expect(out[0].full_header).toBe('mcu mainboard');
    expect(out[0].section_name).toBe('mainboard');
    expect(out[1].full_header).toBe('mcu');
    expect(out[1].section_name).toBe('');
    // Promoted pins lose the prefix; demoted pins keep theirs.
    expect(out[2].params[0].value).toBe('PB0');
    expect(out[3].params[0].value).toBe('mainboard:PA0');
    // Unrelated MCU untouched.
    expect(out[4].full_header).toBe('mcu expander');
    // Input untouched.
    expect(sections[1].full_header).toBe('mcu toolhead');
    // The main-file law: exactly one bare [mcu] remains.
    expect(out.filter((s) => s.full_header === 'mcu')).toHaveLength(1);
  });

  it('bare [mcu] demoted primary: it becomes [mcu name], promoted becomes [mcu], bare pins get prefixed FIRST', () => {
    const sections = [
      mcuSection(''),
      mcuSection('toolhead'),
      stepper('s1', 'PA0'),
      stepper('s2', 'toolhead:PB0'),
    ];
    const out = swapMcuHeadersInPlace(sections, 'toolhead', 'mainboard');
    expect(out[0].full_header).toBe('mcu mainboard');
    expect(out[0].section_name).toBe('mainboard');
    expect(out[1].full_header).toBe('mcu');
    // Demoted's bare pins gain the prefix BEFORE promoted's are stripped —
    // otherwise the promoted MCU's freshly-stripped pins would be re-prefixed.
    expect(out[2].params[0].value).toBe('mainboard:PA0');
    expect(out[3].params[0].value).toBe('PB0');
    expect(out.filter((s) => s.full_header === 'mcu')).toHaveLength(1);
  });

  it('is a no-op when the promoted header is absent (swap already applied)', () => {
    const sections = [
      mcuSection(''),
      mcuSection('mainboard'),
      stepper('s1', 'PA0'),
      stepper('s2', 'mainboard:PB0'),
    ];
    const out = swapMcuHeadersInPlace(sections, 'toolhead', 'mainboard');
    expect(out).toEqual(sections);
    expect(out.filter((s) => s.full_header === 'mcu')).toHaveLength(1);
  });

  it('needs both MCU names; missing names leave the sections untouched', () => {
    const sections = [mcuSection(''), mcuSection('toolhead')];
    expect(swapMcuHeadersInPlace(sections, '', 'mainboard')).toEqual(sections);
    expect(swapMcuHeadersInPlace(sections, 'toolhead', '')).toEqual(sections);
  });
});

describe('primaryButtonState (#66 follow-up, Cliff 2026-12-28)', () => {
  it('primary card: label stays "Set as Primary", DISABLED, no star', () => {
    expect(primaryButtonState(true)).toEqual({ label: 'Set as Primary', disabled: true });
  });
  it('non-primary card: same label, actionable', () => {
    expect(primaryButtonState(false)).toEqual({ label: 'Set as Primary', disabled: false });
  });
});


// C-95 wiring: the pure plan layer emits headerSwap for same-file promotes;
// applyHeaderSwap is the store-side applier SettingsPanel calls right after
// applyRenames (which no-ops for these plans — renames are empty).
describe('applyHeaderSwap (#95)', () => {
  const mkFile = (headers: Array<[string, string]>) => ({
    filename: 'printer.cfg',
    sections: headers.map(([full_header, section_name], i) => ({
      section_type: 'mcu', section_name, full_header,
      line_number: i, params: [], header_comments: [], trailing_comments: [], is_commented_out: false,
    })),
    raw_text: '',
    includes: [],
  }) as never;
  it('swaps the two [mcu] headers in place through updateConfigFile', () => {
    const written: Array<{ file: string; headers: string[] }> = [];
    const configFiles = { 'printer.cfg': mkFile([['mcu', ''], ['mcu toolhead', 'toolhead']]) } as never;
    applyHeaderSwap(
      { renames: [], nodeUpdates: [], groupChildRenames: [], headerSwap: { file: 'printer.cfg', promotedMcuName: 'toolhead', demotedMcuName: 'main' } },
      configFiles,
      (file, cf) => written.push({ file, headers: cf.sections.map((s: { full_header: string }) => s.full_header) }),
    );
    expect(written).toHaveLength(1);
    expect(written[0].file).toBe('printer.cfg');
    // Position-stable: each header is rewritten where it sits.
    expect(written[0].headers).toEqual(['mcu main', 'mcu']);
  });
  it('no-ops without a headerSwap and when the promoted header is already swapped', () => {
    let calls = 0;
    applyHeaderSwap({ renames: [], nodeUpdates: [], groupChildRenames: [] }, {} as never, () => { calls++; });
    expect(calls).toBe(0);
    const already = { 'printer.cfg': mkFile([['mcu', ''], ['mcu main', 'main']]) } as never;
    applyHeaderSwap(
      { renames: [], nodeUpdates: [], groupChildRenames: [], headerSwap: { file: 'printer.cfg', promotedMcuName: 'toolhead', demotedMcuName: 'main' } },
      already,
      () => { calls++; },
    );
    expect(calls).toBe(0); // helper no-op means unchanged sections -> nothing written
  });
  it('source-lock: every SettingsPanel plan-apply site also applies headerSwap', async () => {
    // Same-file promotes do NOTHING without this call (empty renames) — a
    // future plan-apply site that forgot it would silently dead-end promote.
    const { readFileSync } = await import('node:fs');
    const src = readFileSync(new URL('../../components/SettingsPanel.tsx', import.meta.url), 'utf8');
    // swap + demote-confirm sites (>= 2 each); the no-old-primary promote
    // site is rename-only by definition (no headerSwap can exist there).
    expect(src.match(/applyRenames\(plan, renameConfigFile\)/g)?.length ?? 0).toBeGreaterThanOrEqual(2);
    expect(src.match(/applyHeaderSwap\(plan/g)?.length ?? 0).toBeGreaterThanOrEqual(2);
  });
});

/**
 * Project-wide promoted-prefix strip (Cliff dogfood bug 2026-12-29).
 *
 * Promoting EBBCan to primary makes its header plain [mcu] — the NAME is
 * gone from the project. Every `EBBCan:` pin reference that survives in any
 * OTHER file (the demoted file's stepper/extruder pin maps are the classic
 * case: step_pin: EBBCan:gpio18 in the old printer.cfg) dangles, and Klipper
 * refuses to load. The same-file swap already strips the promoted prefix
 * (swapMcuHeadersInPlace), but the cross-file promote's applier
 * (applyMcuNameChange) only touches the promoted node's OWN file + child
 * files, so a cross-file promote left the old primary's file unstripped.
 *
 * The strip must be project-wide (the token is unambiguous), must never
 * touch commented-out pins, must preserve modifiers, and in the deferred
 * demote flow must run AFTER the demote side prefixed the old primary's bare
 * pins (prefix-first-then-strip, the same ordering law as the swap — the
 * SettingsPanel source-lock below pins the placement).
 */
describe('stripMcuPrefixProjectWide (Cliff dogfood bug 2026-12-29)', () => {
  const pinFile = (filename: string, pins: Array<{ key: string; value: string; commented?: boolean }>): ConfigFile => ({
    filename,
    includes: [],
    header_comments: [],
    sections: [{
      section_type: 'stepper_x', section_name: '', full_header: 'stepper_x', line_number: 1,
      params: pins.map((p) => ({
        key: p.key, value: p.value, is_commented_out: !!p.commented, comment: '', separator: ':',
      })),
      header_comments: [], trailing_comments: [], is_commented_out: false,
    }],
  });

  it('strips the promoted MCU prefix in EVERY file and keeps identity for untouched files', () => {
    const demoted = pinFile('test.cfg', [{ key: 'step_pin', value: 'EBBCan:gpio18' }]);
    const promoted = pinFile('printer.cfg', [{ key: 'step_pin', value: 'gpio18' }]);
    const unrelated = pinFile('macros.cfg', [{ key: 'trigger_pin', value: 'other:PB2' }]);
    const files = { 'test.cfg': demoted, 'printer.cfg': promoted, 'macros.cfg': unrelated };
    const next = stripMcuPrefixProjectWide(files, 'EBBCan');
    expect(next['test.cfg'].sections[0].params[0].value).toBe('gpio18');
    expect(next['test.cfg']).not.toBe(demoted);
    expect(next['printer.cfg']).toBe(promoted); // no EBBCan: token -> identical object
    expect(next['macros.cfg']).toBe(unrelated);
  });

  it('preserves modifiers and never touches commented-out pins', () => {
    const f = pinFile('test.cfg', [
      { key: 'step_pin', value: '!^EBBCan:PB3' },
      { key: 'dir_pin', value: 'EBBCan:PB4', commented: true },
    ]);
    const next = stripMcuPrefixProjectWide({ 'test.cfg': f }, 'EBBCan');
    expect(next['test.cfg'].sections[0].params[0].value).toBe('!^PB3');
    expect(next['test.cfg'].sections[0].params[1].value).toBe('EBBCan:PB4');
  });

  it('empty name returns the record untouched', () => {
    const f = pinFile('test.cfg', [{ key: 'step_pin', value: 'EBBCan:gpio18' }]);
    const files = { 'test.cfg': f };
    expect(stripMcuPrefixProjectWide(files, '')).toBe(files);
  });

  it('source-lock: SettingsPanel carries the promoted name through the demote prompt and strips AFTER the renames', async () => {
    // The deferred demote flow splits promote (toggle time) from demote
    // (confirm time). If the strip is not part of CONFIRM — after the demote
    // side prefixed bare pins and after applyRenames — the reported dangling
    // prefix survives. This lock forces all three legs to exist.
    const { readFileSync } = await import('node:fs');
    const src = readFileSync(new URL('../../components/SettingsPanel.tsx', import.meta.url), 'utf8');
    expect(src).toMatch(/promotedMcuName/);
    expect(src).toMatch(/stripMcuPrefixProjectWide\(/);
    const confirm = src.slice(src.indexOf('handleMcuNameConfirm'));
    const stripAt = confirm.indexOf('stripMcuPrefixProjectWide(');
    const renameAt = confirm.indexOf('applyRenames(plan, renameConfigFile)');
    expect(stripAt).toBeGreaterThan(-1);
    expect(renameAt).toBeGreaterThan(-1);
    expect(stripAt).toBeGreaterThan(renameAt); // prefix/rename FIRST, strip LAST
  });
});
