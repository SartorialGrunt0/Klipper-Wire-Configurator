/**
 * L1: cross-file twin sections must never mispair in the sync diff.
 *
 * A section node's on-canvas identity is `header#line` (sectionIdentity), and
 * step 3 of the sync asks "does some card already represent this section?"
 * with that key. Unqualified, the answer is global: a twin in ANOTHER file —
 * same header, same line (path twins from tree imports: cfg/a/x.cfg vs
 * cfg/b/x.cfg, or plain copy-paste) — silently answers for it, and the synced
 * file's section is never given a card: the diff pairs the edit with the
 * WRONG node in the wrong file, the right node dies as "removed" and the
 * section only ever "reappears" as the twin. Membership identity is therefore
 * path-qualified (`file|header#line`); the inner `header#line` identity, the
 * any-line semantics and layoutPersistence's logicalKey (#99) are unchanged.
 */
import { beforeEach, describe, expect, it } from 'vitest';
import type { AppNode } from '@/types/graph';
import type { ConfigFile, ConfigSection } from '@/types/config';
import { useGraphStore } from '@/stores/graphStore';
import { useConfigStore } from '@/stores/configStore';

function sec(sectionType: string, sectionName: string, lineNumber: number): ConfigSection {
  return {
    section_type: sectionType,
    section_name: sectionName,
    full_header: sectionName ? `${sectionType} ${sectionName}` : sectionType,
    line_number: lineNumber,
    params: [{ key: 'x', value: '1', is_commented_out: false, comment: '', separator: ':' }],
    header_comments: [], trailing_comments: [], is_commented_out: false,
  };
}

function cfgOf(filename: string, sections: ConfigSection[]): ConfigFile {
  return { filename, sections, includes: [], header_comments: [], raw_text: '' };
}

function makeHw(id: string, configFile: string): AppNode {
  return {
    id,
    type: 'hardware',
    position: { x: 0, y: 0 },
    data: {
      label: id, hardwareType: 'mainboard', configFile, mcuName: '',
      sections: [], hasErrors: false, isPrimary: true,
    },
  } as AppNode;
}

function makeCard(
  id: string, parentId: string, section: ConfigSection, configFile: string,
): AppNode {
  return {
    id,
    type: 'feature',
    position: { x: 12, y: 0 },
    parentId,
    data: {
      label: section.full_header,
      sectionType: section.section_type,
      sectionHeader: section.full_header,
      sectionLineNumber: section.line_number,
      componentGroup: 'gcode',
      section,
      parentId,
      configFile,
      hasErrors: false,
    },
  } as unknown as AppNode;
}

beforeEach(() => {
  useGraphStore.setState({
    nodes: [], edges: [], selectedNodeId: null, selectedEdgeId: null,
    dragHoverHardwareId: null, fitViewTrigger: 0,
  });
  useConfigStore.setState({
    configFiles: {}, activeFile: 'printer.cfg', validation: {}, schemas: {},
    selectedSection: null, originalTexts: {}, isDirty: false, textParseErrors: {},
  });
});

describe('cross-file twin sections never mispair in the sync diff (L1)', () => {
  it('a header edit colliding with another file twin adds the card to the EDITED file and leaves the twin untouched', () => {
    // Old model: A.cfg has [force_move]@5, B.cfg has [virtual_sdcard]@5.
    // The edit renames A's header to [virtual_sdcard], keeping its line —
    // A's section now has the SAME header#line identity as B's twin.
    const aNew = sec('virtual_sdcard', '', 5);
    const bSection = sec('virtual_sdcard', '', 5);
    useConfigStore.setState({
      configFiles: {
        'A.cfg': cfgOf('A.cfg', [aNew]),
        'B.cfg': cfgOf('B.cfg', [bSection]),
      },
    });
    useGraphStore.setState({
      nodes: [
        makeHw('hw-a', 'A.cfg'),
        makeCard('card-a-old', 'hw-a', sec('force_move', '', 5), 'A.cfg'),
        makeHw('hw-b', 'B.cfg'),
        makeCard('card-b', 'hw-b', bSection, 'B.cfg'),
      ],
      edges: [],
    });

    useGraphStore.getState().syncGraphWithConfig('A.cfg');

    const nodes = useGraphStore.getState().nodes;
    // A's stale [force_move] card is gone and A gets exactly ONE card for the
    // renamed section, parented to A's own hardware node.
    expect(nodes.find((n) => n.id === 'card-a-old')).toBeUndefined();
    const aCards = nodes.filter(
      (n) => (n.data as Record<string, unknown>).sectionHeader === 'virtual_sdcard'
        && (n.data as Record<string, unknown>).configFile === 'A.cfg',
    );
    expect(aCards).toHaveLength(1);
    expect(aCards[0].parentId).toBe('hw-a');
    expect((aCards[0].data as Record<string, unknown>).sectionLineNumber).toBe(5);
    // B's twin is NOT the card that absorbed the update: it survives under its
    // own id and identity, and no B-side node is re-created as "new".
    const bCard = nodes.find((n) => n.id === 'card-b');
    expect(bCard).toBeDefined();
    expect(bCard!.parentId).toBe('hw-b');
    expect((bCard!.data as Record<string, unknown>).configFile).toBe('B.cfg');
    expect((bCard!.data as Record<string, unknown>).sectionHeader).toBe('virtual_sdcard');
    expect(nodes.filter((n) => (n.data as Record<string, unknown>).configFile === 'B.cfg'
      && (n.data as Record<string, unknown>).sectionHeader === 'virtual_sdcard')).toHaveLength(1);
  });

  it('path twins in different directories (same basename, same header, same line) still get their own card', () => {
    // The pure dirname case: two imported trees each ship a macro.cfg whose
    // [force_move] parses to the same line. Editing the left file must give
    // the LEFT hardware node a new card — the right file's twin may not
    // represent it just because `force_move#5` already exists on the canvas.
    const leftFile = 'cfg/left/macro.cfg';
    const rightFile = 'cfg/right/macro.cfg';
    const rightSection = sec('force_move', '', 5);
    useConfigStore.setState({
      configFiles: {
        [leftFile]: cfgOf(leftFile, [sec('gcode_macro', 'HOME', 2), sec('force_move', '', 5)]),
        [rightFile]: cfgOf(rightFile, [rightSection]),
      },
    });
    useGraphStore.setState({
      nodes: [
        makeHw('hw-left', leftFile),
        makeCard('card-home', 'hw-left', sec('gcode_macro', 'HOME', 2), leftFile),
        makeHw('hw-right', rightFile),
        makeCard('card-right-fm', 'hw-right', rightSection, rightFile),
      ],
      edges: [],
    });

    useGraphStore.getState().syncGraphWithConfig(leftFile);

    const nodes = useGraphStore.getState().nodes;
    const leftFm = nodes.filter(
      (n) => (n.data as Record<string, unknown>).sectionHeader === 'force_move'
        && (n.data as Record<string, unknown>).configFile === leftFile,
    );
    expect(leftFm).toHaveLength(1);
    expect(leftFm[0].parentId).toBe('hw-left');
    // The right twin is absent from the sync's "new" set — untouched, same id.
    expect(nodes.find((n) => n.id === 'card-right-fm')).toBeDefined();
    expect(nodes).toHaveLength(5);
  });
});

describe('sync membership law within one file (pins unchanged by L1)', () => {
  it('same-file same-header occurrences at different lines are distinct cards; sync of an exact model is a no-op', () => {
    // The `header#line` occurrence suffix keeps its meaning: two [gcode_macro
    // TWINS] at different lines are two cards, and a model matching the graph
    // adds/removes NOTHING — the path qualifier must never break the
    // same-file identity match.
    const file = 'macros.cfg';
    const s1 = sec('gcode_macro', 'TWINS', 5);
    const s2 = sec('gcode_macro', 'TWINS', 9);
    useConfigStore.setState({ configFiles: { [file]: cfgOf(file, [s1, s2]) } });
    useGraphStore.setState({
      nodes: [
        makeHw('hw-m', file),
        makeCard('card-t1', 'hw-m', s1, file),
        makeCard('card-t2', 'hw-m', s2, file),
      ],
      edges: [],
    });

    useGraphStore.getState().syncGraphWithConfig(file);

    const nodes = useGraphStore.getState().nodes;
    expect(nodes).toHaveLength(3);
    expect(nodes.find((n) => n.id === 'card-t1')).toBeDefined();
    expect(nodes.find((n) => n.id === 'card-t2')).toBeDefined();
  });
});

describe('membership fallback normalization (R1-F6)', () => {
  it("a feature node with configFile '' is THIS file: its section stays suppressed (no duplicate card)", () => {
    const s = sec('fan', '', 3);
    useConfigStore.setState({ configFiles: { 'printer.cfg': cfgOf('printer.cfg', [s]) } });
    useGraphStore.setState({
      nodes: [makeHw('hw', 'printer.cfg'), makeCard('card-empty-flag', 'hw', s, '')],
      edges: [],
    });
    useGraphStore.getState().syncGraphWithConfig('printer.cfg');
    const cards = useGraphStore.getState().nodes.filter(
      (n) => (n.data as Record<string, unknown>).sectionHeader === 'fan',
    );
    expect(cards).toHaveLength(1); // '' falls back to filename: suppressed, not duplicated
    expect(cards[0].id).toBe('card-empty-flag');
  });
});

describe('blank-line shift must not ungroup a group (grouping law)', () => {
  it('card and its mirroring group entry claim the section ONCE', () => {
    // Cliff's repro: a blank line after [force_move] shifts the grouped
    // macros +1. The group node stores children entries AND the cards exist
    // as child nodes; the section is ONE claim. Claimed twice, the FIFO pass
    // starves the entry, its stale line fails step 1's existence check, the
    // group is dropped with "no children left" and the cards orphan flat.
    useConfigStore.setState({
      configFiles: {
        'printer.cfg': cfgOf('printer.cfg', [
          sec('mcu', '', 0), sec('printer', '', 3), sec('force_move', '', 6),
          sec('gcode_macro', 'FOO', 11), sec('gcode_macro', 'BAR', 21),
        ]),
      },
    });
    const foo = sec('gcode_macro', 'FOO', 10);
    const bar = sec('gcode_macro', 'BAR', 20);
    useGraphStore.setState({
      nodes: [
        makeHw('hw', 'printer.cfg'),
        {
          id: 'grp', type: 'group', position: { x: 0, y: 0 }, parentId: 'hw',
          data: {
            label: 'Macros', configFile: 'printer.cfg', componentGroup: 'gcode', isFeature: true,
            children: [
              { sectionHeader: 'gcode_macro FOO', sectionLineNumber: 10, configFile: 'printer.cfg' },
              { sectionHeader: 'gcode_macro BAR', sectionLineNumber: 20, configFile: 'printer.cfg' },
            ],
          },
        } as unknown as AppNode,
        makeCard('card-foo', 'grp', foo, 'printer.cfg'),
        makeCard('card-bar', 'grp', bar, 'printer.cfg'),
      ],
      edges: [],
    });

    useGraphStore.getState().syncGraphWithConfig('printer.cfg');

    const nodes = useGraphStore.getState().nodes;
    const grp = nodes.find((n) => n.id === 'grp');
    expect(grp).toBeDefined(); // the group survives the shift
    expect(nodes.find((n) => n.id === 'card-foo')?.parentId).toBe('grp');
    expect(nodes.find((n) => n.id === 'card-bar')?.parentId).toBe('grp');
    const grpData = grp!.data as unknown as { children: Array<{ sectionHeader: string; sectionLineNumber?: number }> };
    expect(grpData.children.map((c) => c.sectionLineNumber)).toEqual([11, 21]); // entries followed the cards
    expect((nodes.find((n) => n.id === 'card-foo')!.data as Record<string, unknown>).sectionLineNumber).toBe(11);
    expect((nodes.find((n) => n.id === 'card-bar')!.data as Record<string, unknown>).sectionLineNumber).toBe(21);
  });

  it('a section genuinely deleted from inside a group still drops just that entry', () => {
    useConfigStore.setState({
      configFiles: {
        'printer.cfg': cfgOf('printer.cfg', [
          sec('mcu', '', 0), sec('gcode_macro', 'FOO', 10), // BAR deleted
        ]),
      },
    });
    useGraphStore.setState({
      nodes: [
        makeHw('hw', 'printer.cfg'),
        {
          id: 'grp', type: 'group', position: { x: 0, y: 0 }, parentId: 'hw',
          data: {
            label: 'Macros', configFile: 'printer.cfg', componentGroup: 'gcode', isFeature: true,
            children: [
              { sectionHeader: 'gcode_macro FOO', sectionLineNumber: 10, configFile: 'printer.cfg' },
              { sectionHeader: 'gcode_macro BAR', sectionLineNumber: 20, configFile: 'printer.cfg' },
            ],
          },
        } as unknown as AppNode,
        makeCard('card-foo', 'grp', sec('gcode_macro', 'FOO', 10), 'printer.cfg'),
        makeCard('card-bar', 'grp', sec('gcode_macro', 'BAR', 20), 'printer.cfg'),
      ],
      edges: [],
    });

    useGraphStore.getState().syncGraphWithConfig('printer.cfg');

    const nodes = useGraphStore.getState().nodes;
    expect(nodes.find((n) => n.id === 'card-bar')).toBeUndefined();
    const grp = nodes.find((n) => n.id === 'grp');
    expect(grp).toBeDefined(); // one child left -> group lives
    expect((grp!.data as unknown as { children: unknown[] }).children).toHaveLength(1);
    expect(nodes.find((n) => n.id === 'card-foo')?.parentId).toBe('grp');
  });
});
