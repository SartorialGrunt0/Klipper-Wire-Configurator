import { describe, expect, it } from 'vitest';

import type { ChangeSetPayload } from '@/services/api';
import { buildChangeSetView, changeRowLabel, mergeChangeSetViews } from '@/utils/changeSet';

const edit = (over: Partial<ChangeSetPayload['edits'][number]> = {}) => ({
  id: 'e0',
  file: 'printer.cfg',
  section: 'printer',
  key: 'max_accel',
  op: 'set_param',
  summary: 'set max_accel to 3000',
  added: 1,
  removed: 1,
  diffText: '',
  advisories: [],
  superseded: false,
  supersededBy: '',
  ...over,
});

const payload = (over: Partial<ChangeSetPayload> = {}): ChangeSetPayload => ({
  edits: [
    edit(),
    edit({ id: 'e1', key: 'max_velocity', summary: 'set max_velocity to 300' }),
    edit({ id: 'e2', section: 'stepper_x', key: 'microsteps', op: 'set_param' }),
  ],
  files: [
    {
      file: 'printer.cfg',
      added: 2,
      removed: 2,
      sections: [
        {
          file: 'printer.cfg',
          section: 'printer',
          added: 2,
          removed: 2,
          edits: ['e0', 'e1'],
          advisories: { error: 0, warning: 0, other: 0 },
        },
        {
          file: 'printer.cfg',
          section: 'stepper_x',
          added: 1,
          removed: 1,
          edits: ['e2'],
          advisories: { error: 0, warning: 0, other: 0 },
        },
      ],
    },
  ],
  totalAdded: 3,
  totalRemoved: 3,
  createdFiles: [],
  ...over,
});

describe('changeRowLabel', () => {
  it('names the file and section, and the param for a set_param', () => {
    expect(changeRowLabel({ file: 'printer.cfg', section: 'stepper_x', key: 'microsteps' }))
      .toBe('printer.cfg / [stepper_x] microsteps');
    expect(changeRowLabel({ file: 'printer.cfg', section: 'gcode_macro PARK' }))
      .toBe('printer.cfg / [gcode_macro PARK]');
  });

  it('degrades to the file alone when there is no section', () => {
    expect(changeRowLabel({ file: 'macros.cfg', section: '' })).toBe('macros.cfg');
    expect(changeRowLabel({ file: '', section: '' })).toBe('(unknown file)');
  });
});

describe('buildChangeSetView', () => {
  it('is null when there is nothing to review', () => {
    expect(buildChangeSetView(null)).toBeNull();
    expect(buildChangeSetView(undefined)).toBeNull();
    expect(buildChangeSetView(payload({ edits: [] }))).toBeNull();
  });

  it('keeps rows chronological and the summary grouped', () => {
    const view = buildChangeSetView(payload())!;
    expect(view.rows.map((row) => row.id)).toEqual(['e0', 'e1', 'e2']);
    expect(view.files[0].sections.map((section) => section.section))
      .toEqual(['printer', 'stepper_x']);
    expect(view.totalAdded).toBe(3);
  });

  it('badges each row from its own advisories, never from prose', () => {
    const view = buildChangeSetView(payload({
      edits: [edit({
        advisories: [
          { severity: 'warning', message: 'unknown command' },
          { severity: 'error', message: 'bad pin' },
          { severity: 'info', message: 'note' },
        ],
      })],
    }))!;
    expect(view.rows[0].badge).toEqual({ error: 1, warning: 1, other: 1 });
  });

  it('excludes superseded rows from the live ids the totals count', () => {
    const view = buildChangeSetView(payload({
      edits: [
        edit({ id: 'e0', superseded: true, supersededBy: 'e1' }),
        edit({ id: 'e1' }),
      ],
    }))!;
    expect(view.rows).toHaveLength(2);        // history keeps both
    expect(view.liveIds).toEqual(['e1']);
  });

  it('carries the file\'s pre-review text as the pane\'s frame', () => {
    const before = '[printer]\nmax_accel: 1000\n';
    const view = buildChangeSetView(payload({
      files: [{ ...payload().files[0], beforeText: before }],
    }))!;
    expect(view.frames).toEqual({ 'printer.cfg': before });
  });

  it('has no frame for a file the server did not send one for', () => {
    // A payload from a server that predates the frame: the pane falls back to
    // the rows' own diffs, and must not claim to be showing the document.
    const view = buildChangeSetView(payload())!;
    expect(view.frames).toEqual({});
  });
});

describe('mergeChangeSetViews — the grouped summary the UI renders', () => {
  const segment = (requestId: string, set: ChangeSetPayload) => ({ requestId, view: buildChangeSetView(set)! });

  it('lists every edit, grouped by file and section', () => {
    const view = mergeChangeSetViews([segment('r1', payload())])!;
    expect(view.files).toHaveLength(1);
    expect(view.files[0].file).toBe('printer.cfg');
    expect(view.files[0].added).toBe(3);
    expect(view.files[0].sections.map((section) => section.section))
      .toEqual(['printer', 'stepper_x']);
    expect(view.files[0].sections[0].edits).toEqual(['r1:e0', 'r1:e1']);
    expect(view.files[0].sections[1].edits).toEqual(['r1:e2']);
  });

  it('counts a group from its own rows, never from prose', () => {
    const view = mergeChangeSetViews([segment('r1', payload())])!;
    expect(view.files[0].sections[0].added).toBe(2);   // e0 + e1
    expect(view.files[0].added).toBe(3);               // e0 + e1 + e2
  });

  it('never groups a superseded row', () => {
    const view = mergeChangeSetViews([segment('r1', payload({
      edits: [
        edit({ id: 'e0', superseded: true }),
        edit({ id: 'e1' }),
      ],
    }))])!;
    expect(view.files[0].sections[0].edits).toEqual(['r1:e1']);
  });

  it('carries each section\'s own advisory counts', () => {
    const view = mergeChangeSetViews([segment('r1', payload({
      edits: [
        edit({ id: 'e0', advisories: [
          { severity: 'warning', message: 'w' },
          { severity: 'error', message: 'e' },
        ] }),
        edit({ id: 'e1', advisories: [{ severity: 'warning', message: 'w' }] }),
      ],
    }))])!;
    expect(view.files[0].sections[0].advisories).toEqual({ error: 1, warning: 2, other: 0 });
  });

  it('namespaces ids across requests (row ids repeat per request)', () => {
    const view = mergeChangeSetViews([
      segment('r1', payload({ edits: [edit({ id: 'e0', file: 'a.cfg', section: 'printer' })] })),
      segment('r2', payload({ edits: [edit({ id: 'e0', file: 'b.cfg', section: 'printer' })] })),
    ])!;
    expect(view.rows.map((row) => row.id)).toEqual(['r1:e0', 'r2:e0']);
  });
});
