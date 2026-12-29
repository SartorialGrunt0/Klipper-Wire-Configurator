import { describe, expect, it } from 'vitest';
import { buildGraphFromConfig, buildProjectGraph } from '@/utils/graphBuilder';
import { resolvePrimaryHardwareNode } from '@/utils/configReachability';
import { useGraphStore } from '@/stores/graphStore';
import type { ConfigFile, ConfigSection, ConfigParam, SectionSchema } from '@/types/config';

type Call = { method: string; args: unknown[]; id?: string };

function makeMockStore() {
  const calls: Call[] = [];
  let idCounter = 0;
  // One shared counter, exactly as before — the id a call RETURNS is now also
  // recorded so pins can assert on node identity, not just call order.
  const rec = (method: string, prefix: string, args: unknown[]) => {
    const id = `${prefix}_${++idCounter}`;
    calls.push({ method, args, id });
    return id;
  };
  const store = {
    calls,
    addHardwareNode: (...args: unknown[]) => rec('addHardwareNode', 'hw', args),
    addSubComponentNode: (...args: unknown[]) => rec('addSubComponentNode', 'sub', args),
    addFeatureNode: (...args: unknown[]) => rec('addFeatureNode', 'feat', args),
    addGroupNode: (...args: unknown[]) => rec('addGroupNode', 'group', args),
    addCommunicationEdge: (...args: unknown[]) => rec('addCommunicationEdge', 'edge', args),
    addConfigurationEdge: (...args: unknown[]) => rec('addConfigurationEdge', 'edge', args),
    updateNodeData: (...args: unknown[]) => {
      calls.push({ method: 'updateNodeData', args });
    },
    toggleHardwareCollapse: (...args: unknown[]) => {
      calls.push({ method: 'toggleHardwareCollapse', args });
    },
    arrangeStructurally: (...args: unknown[]) => {
      calls.push({ method: 'arrangeStructurally', args });
    },
  };
  return store;
}

function param(key: string, value: string, extra: Partial<ConfigParam> = {}): ConfigParam {
  return { key, value, is_commented_out: false, comment: '', separator: ':', ...extra };
}

function section(overrides: Partial<ConfigSection>): ConfigSection {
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

function config(sections: ConfigSection[], overrides: Partial<ConfigFile> = {}): ConfigFile {
  return {
    filename: 'printer.cfg',
    sections,
    includes: [],
    header_comments: [],
    raw_text: '',
    ...overrides,
  };
}

function schema(type: string): SectionSchema {
  return {
    section_type: type,
    display_name: type === 'mcu' ? 'MCU' : type === 'extruder' ? 'Extruder' : 'Bed Mesh',
    category: 'sub_component',
    component_group: type,
    is_named: false,
    description: '',
    max_instances: 1,
    requires: [],
    params: [],
  };
}

const SCHEMAS: Record<string, SectionSchema> = {
  mcu: schema('mcu'),
  extruder: schema('extruder'),
  bed_mesh: schema('bed_mesh'),
};

describe('buildProjectGraph', () => {
  it('is a no-op for empty configs', () => {
    const store = makeMockStore();
    buildProjectGraph({}, store, SCHEMAS);
    expect(store.calls).toHaveLength(0);
  });

  it('creates an SBC node plus a primary mainboard', () => {
    const store = makeMockStore();
    buildProjectGraph(
      { 'printer.cfg': config([section({})]) },
      store,
      SCHEMAS,
    );

    const hwCalls = store.calls.filter((c) => c.method === 'addHardwareNode');
    expect(hwCalls).toHaveLength(2);
    // One SBC (virtual host_mcu) + one unnamed mainboard.
    const types = hwCalls.map((c) => c.args[0]);
    expect(types).toContain('sbc');
    expect(types).toContain('mainboard');
  });

  it('classifies a named EBB MCU as a toolhead', () => {
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([
          section({ section_name: 'EBBCan', full_header: 'mcu EBBCan', params: [param('canbus_uuid', 'abc')] }),
        ]),
      },
      store,
      SCHEMAS,
    );
    const hwCalls = store.calls.filter((c) => c.method === 'addHardwareNode');
    const toolhead = hwCalls.find((c) => c.args[0] === 'toolhead');
    expect(toolhead).toBeDefined();
    expect(toolhead!.args[1]).toBe('EBBCan');
  });

  it('detects canbus communication from canbus_uuid', () => {
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([
          section({ section_name: 'EBBCan', full_header: 'mcu EBBCan', params: [param('canbus_uuid', 'abc')] }),
        ]),
      },
      store,
      SCHEMAS,
    );
    const commEdges = store.calls.filter((c) => c.method === 'addCommunicationEdge');
    expect(commEdges.length).toBeGreaterThan(0);
    expect(commEdges[0].args[2]).toBe('canbus');
  });

  it('creates sub-component nodes for non-MCU sections', () => {
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([
          section({}),
          section({ section_type: 'extruder', full_header: 'extruder', params: [param('heater_pin', 'PA0')] }),
        ]),
      },
      store,
      SCHEMAS,
    );
    const subCalls = store.calls.filter((c) => c.method === 'addSubComponentNode');
    const extruder = subCalls.find((c) => c.args[1] === 'extruder');
    expect(extruder).toBeDefined();
  });

  it('creates feature nodes for feature sections', () => {
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([
          section({}),
          section({ section_type: 'bed_mesh', full_header: 'bed_mesh' }),
        ]),
      },
      store,
      SCHEMAS,
    );
    const featCalls = store.calls.filter((c) => c.method === 'addFeatureNode');
    expect(featCalls.some((c) => c.args[1] === 'bed_mesh')).toBe(true);
  });

  it('skips include sections when building cards', () => {
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([
          section({}),
          section({
            section_type: 'include',
            section_name: 'other.cfg',
            full_header: 'include other.cfg',
          }),
        ]),
      },
      store,
      SCHEMAS,
    );
    const subCalls = store.calls.filter((c) => c.method === 'addSubComponentNode');
    expect(subCalls.some((c) => c.args[1] === 'include')).toBe(false);
  });

  it('marks sections with validation errors', () => {
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([
          section({}),
          section({ section_type: 'extruder', full_header: 'extruder' }),
        ]),
      },
      store,
      SCHEMAS,
      {
        'printer.cfg': {
          has_errors: true,
          has_warnings: false,
          errors: [{ severity: 'error', section: 'extruder', param: '', message: 'x', line_number: 2 }],
        },
      },
    );
    const errUpdates = store.calls.filter(
      (c) => c.method === 'updateNodeData' && (c.args[1] as Record<string, unknown>).hasErrors === true,
    );
    expect(errUpdates.length).toBeGreaterThan(0);
  });

  it('filters files with no recognized sections', () => {
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([section({})]),
        'moonraker.conf': config(
          [section({ section_type: 'moonraker', full_header: 'moonraker' })],
          { filename: 'moonraker.conf' },
        ),
      },
      store,
      SCHEMAS,
    );
    // Only printer.cfg's MCU should produce hardware nodes; the unrecognized
    // file should not create extra mainboards.
    const hwCalls = store.calls.filter((c) => c.method === 'addHardwareNode');
    expect(hwCalls.length).toBeLessThanOrEqual(3); // sbc + mainboard (+ nothing for moonraker)
  });

  it('collapses hardware nodes and auto-arranges at the end', () => {
    const store = makeMockStore();
    buildProjectGraph({ 'printer.cfg': config([section({})]) }, store, SCHEMAS);
    const collapseCalls = store.calls.filter((c) => c.method === 'toggleHardwareCollapse');
    expect(collapseCalls.length).toBeGreaterThan(0);
    expect(store.calls[store.calls.length - 1].method).toBe('arrangeStructurally');
    // #79/#89: the builder-driven arrange is the named layout-only call; the
    // history-recording toolbar autoArrange must never appear in a build.
    expect(store.calls[store.calls.length - 1].args).toEqual([]);
    expect(store.calls.some((c) => c.method === 'autoArrange')).toBe(false);
  });
});

describe('buildGraphFromConfig', () => {
  it('delegates to buildProjectGraph with a single-file map', () => {
    const store = makeMockStore();
    buildGraphFromConfig(config([section({})]), store, SCHEMAS);
    expect(store.calls.some((c) => c.method === 'addHardwareNode')).toBe(true);
    expect(store.calls.some((c) => c.method === 'arrangeStructurally')).toBe(true);
  });
});

/**
 * #78 rev-2 F01 — the builder must COMPLETE the configuration-edge mirror at
 * boot: an include declared INSIDE an included file (printer.cfg -> A.cfg ->
 * B.cfg) produced no edge, so a node-level BFS missed B, the comm memo rendered
 * B's line disabled, and the first text edit flipped the flag. Direction is
 * ALWAYS `included -> holder`; primary-ness only picks WHICH holder node.
 */
describe('buildProjectGraph nested include-edge mirror (#78)', () => {
  /** printer.cfg -> A.cfg -> B.cfg; B is included BY A, no user-drawn edges. */
  function nestedConfigs() {
    return {
      'printer.cfg': config(
        [
          section({}),
          section({ section_type: 'include', section_name: 'A.cfg', full_header: 'include A.cfg' }),
        ],
        { includes: ['A.cfg'] },
      ),
      'A.cfg': config(
        [
          section({ section_name: 'A_Board', full_header: 'mcu A_Board' }),
          section({ section_type: 'include', section_name: 'B.cfg', full_header: 'include B.cfg' }),
        ],
        { filename: 'A.cfg', includes: ['B.cfg'] },
      ),
      'B.cfg': config([section({ section_name: 'B_Board', full_header: 'mcu B_Board' })], { filename: 'B.cfg' }),
    };
  }

  /** Mock-store ids are `hw_${n}` in addHardwareNode call order (SBC row first). */
  function idOfHardwareLabel(store: ReturnType<typeof makeMockStore>) {
    const hwOrder = store.calls.filter((c) => c.method === 'addHardwareNode');
    return (label: string) => {
      const idx = hwOrder.findIndex((c) => (c.args[0] === 'sbc' ? 'SBC' : c.args[1]) === label);
      expect(idx).toBeGreaterThanOrEqual(0);
      return `hw_${idx + 1}`;
    };
  }

  it('creates the B -> A edge for B.cfg included INSIDE A.cfg, plus A -> primary', () => {
    const store = makeMockStore();
    buildProjectGraph(nestedConfigs(), store, SCHEMAS);
    const idOf = idOfHardwareLabel(store);
    const configEdges = store.calls.filter((c) => c.method === 'addConfigurationEdge');
    // Direction law: included -> holder, always.
    expect(configEdges.some((e) => e.args[0] === idOf('A_Board') && e.args[1] === idOf('Mainboard'))).toBe(true);
    expect(configEdges.some((e) => e.args[0] === idOf('B_Board') && e.args[1] === idOf('A_Board'))).toBe(true);
  });

  it('marks the transitively-included board NOT disabled on its comm edge', () => {
    const store = makeMockStore();
    buildProjectGraph(nestedConfigs(), store, SCHEMAS);
    const idOf = idOfHardwareLabel(store);
    const commTo = store.calls.filter(
      (c) => c.method === 'addCommunicationEdge' && c.args[1] === idOf('B_Board'),
    );
    expect(commTo.length).toBeGreaterThan(0);
    // #91: the builder seeds NO flag (undefined) — sync step 5 decides it via
    // isCommEdgeIncluded. Transitive-inclusion proof is the edge's EXISTENCE
    // above (excluded MCUs get no comm edge at all, graphBuilder :305/:324);
    // the flag flip itself is pinned by the step-5 tests in
    // stores/__tests__/graphStore.test.ts.
    expect(commTo[commTo.length - 1].args[5]).toBeUndefined();
    // …and B's hardware node must not be seeded as suppressed either.
    const suppressOnB = store.calls.filter(
      (c) => c.method === 'updateNodeData' && c.args[0] === idOf('B_Board')
        && (c.args[1] as Record<string, unknown>).isSuppressed === true,
    );
    expect(suppressOnB).toHaveLength(0);
  });
});

/**
 * #66 (D2 rev 4) — the flag marks the node the builder ALREADY resolves as
 * primary: `mcuByName.get('') || nonSbcInfos[0] || mcuInfos[0]` is written to
 * the store for edge/layout purposes, so the isPrimary star must catch up to
 * that de facto truth for named-only projects (which today flag NOTHING).
 * "Set as Primary" stays the user mechanism — it rewrites the config; the
 * builder is derivation-only. Flag-writer and flag-reader are one law, pinned
 * by PARITY against resolvePrimaryHardwareNode (imported, not reimplemented).
 */
describe('buildProjectGraph primary-MCU flag (#66)', () => {
  /** The flag-writer calls: updateNodeData(nodeId, { isPrimary: true }). */
  function primaryFlags(store: ReturnType<typeof makeMockStore>) {
    return store.calls.filter(
      (c) => c.method === 'updateNodeData' && (c.args[1] as Record<string, unknown>).isPrimary === true,
    );
  }

  /** Named-only project: no unnamed [mcu] exists; mainboard declared FIRST. */
  function namedOnlyConfigs(): Record<string, ConfigFile> {
    return {
      'printer.cfg': config([
        section({ section_name: 'mainboard', full_header: 'mcu mainboard' }),
        section({
          section_name: 'toolhead',
          full_header: 'mcu toolhead',
          params: [param('canbus_uuid', 'abc')],
        }),
      ]),
    };
  }

  // The D2 tie-break words are "FIRST-DECLARED named MCU" — declaration order
  // (include DFS from printer.cfg; Klipper expands includes in place) picks
  // the star, NOT Object.entries/listing (alphabetical) order. Found in the
  // live-UI dogfood: an alphabetically-early aux_fan.cfg stole the star from
  // the root file's mainboard.
  it('#66 tie-break follows Klipper DECLARE order, not file-name order', () => {
    const store = makeMockStore();
    buildProjectGraph(
      {
        'aux_fan.cfg': config(
          [section({ section_name: 'auxboard', full_header: 'mcu auxboard', params: [param('canbus_uuid', 'abc')] })],
          { filename: 'aux_fan.cfg' },
        ),
        'printer.cfg': config([
          section({ section_name: 'mainboard', full_header: 'mcu mainboard', params: [param('serial', '/dev/ttyAMA0')] }),
          section({ section_type: 'include', section_name: 'aux_fan.cfg', full_header: 'include aux_fan.cfg' }),
        ]),
      },
      store,
      SCHEMAS,
    );
    const flaggedIds = [...new Set(primaryFlags(store).map((c) => c.args[0]))];
    expect(flaggedIds).toHaveLength(1);
    const hwCalls = store.calls.filter((c) => c.method === 'addHardwareNode');
    const rootNode = hwCalls.find((c) => c.args[1] === 'mainboard')!;
    expect(flaggedIds[0]).toBe(rootNode.id);
  });

  it('#78 mirror across an MCU-less main file: non-primary included MCU -> primary', () => {
    // nearestMcuHolderNode's `file === mainFile` termination is the ONLY line
    // that can find a holder here: printer.cfg declares no MCU (the builder
    // auto-adds the SBC), the chain b.cfg -> hub.cfg -> printer.cfg carries no
    // MCU-holding ancestor, and the walk must still resolve the primary
    // (FM9: delete the termination and this edge silently vanishes at boot —
    // the exact #78 disabled-line bug class).
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([
          section({ section_type: 'include', section_name: 'a.cfg', full_header: 'include a.cfg' }),
          section({ section_type: 'include', section_name: 'hub.cfg', full_header: 'include hub.cfg' }),
        ], { includes: ['a.cfg', 'hub.cfg'] }),
        'a.cfg': config(
          [section({ section_name: 'a1', full_header: 'mcu a1', params: [param('canbus_uuid', 'aaa')] })],
          { filename: 'a.cfg' },
        ),
        'hub.cfg': config(
          [section({ section_type: 'include', section_name: 'b.cfg', full_header: 'include b.cfg' })],
          { filename: 'hub.cfg', includes: ['b.cfg'] },
        ),
        'b.cfg': config(
          [section({ section_name: 'b1', full_header: 'mcu b1', params: [param('canbus_uuid', 'bbb')] })],
          { filename: 'b.cfg' },
        ),
      },
      store,
      SCHEMAS,
    );
    const hw = store.calls.filter((c) => c.method === 'addHardwareNode');
    const a1 = hw.find((c) => c.args[1] === 'a1')!.id; // first declared -> primary
    const b1 = hw.find((c) => c.args[1] === 'b1')!.id;
    expect(
      store.calls.some((c) => c.method === 'addConfigurationEdge' && c.args[0] === b1 && c.args[1] === a1),
    ).toBe(true);
  });

  it('#R2B SBC-only included file: sections parent to the PRIMARY, never the SBC', () => {
    // nearestMcuHolderNode's `?? primaryMcu` clause: host.cfg's only MCU
    // candidate is the SBC; the SBC-never-wins law sends its sections to the
    // primary (FM8: candidates[0] instead of the clause parents them to sbc).
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([
          section({}),
          section({ section_type: 'include', section_name: 'host.cfg', full_header: 'include host.cfg' }),
        ], { includes: ['host.cfg'] }),
        'host.cfg': config([
          section({ section_name: 'host_mcu', full_header: 'mcu host_mcu', params: [param('serial', '/tmp/klipper_host_mcu')] }),
          section({ section_type: 'gcode_macro', section_name: 'HELLO', full_header: 'gcode_macro HELLO', params: [param('gcode', 'M105')] }),
        ], { filename: 'host.cfg' }),
      },
      store,
      SCHEMAS,
    );
    const hw = store.calls.filter((c) => c.method === 'addHardwareNode');
    // addHardwareNode(role, label, file, pos, name): role rides in args[0].
    const primary = hw.find((c) => c.args[0] === 'mainboard')!.id;
    const sbc = hw.find((c) => c.args[0] === 'sbc')!.id;
    const features = store.calls.filter((c) => c.method === 'addFeatureNode');
    expect(features.length).toBeGreaterThan(0);
    expect(features.some((c) => c.args[0] === primary)).toBe(true);
    expect(features.some((c) => c.args[0] === sbc)).toBe(false);
  });

  it('named-only build: EXACTLY ONE isPrimary node — first declared, non-SBC', () => {

    const store = makeMockStore();
    buildProjectGraph(namedOnlyConfigs(), store, SCHEMAS);
    const flaggedIds = [...new Set(primaryFlags(store).map((c) => c.args[0]))];
    expect(flaggedIds).toHaveLength(1);
    const hwCalls = store.calls.filter((c) => c.method === 'addHardwareNode');
    const sbcId = hwCalls.find((c) => c.args[0] === 'sbc')!.id;
    const firstNonSbc = hwCalls.find((c) => c.args[0] !== 'sbc')!;
    expect(firstNonSbc.args[1]).toBe('mainboard');
    expect(flaggedIds[0]).toBe(firstNonSbc.id);
    // SBC-never-wins law.
    expect(primaryFlags(store).some((c) => c.args[0] === sbcId)).toBe(false);
  });

  it('unnamed build: flag stays on the unnamed mainboard, behavior unchanged', () => {
    const store = makeMockStore();
    buildProjectGraph({ 'printer.cfg': config([section({})]) }, store, SCHEMAS);
    const mainboardId = store.calls
      .filter((c) => c.method === 'addHardwareNode')
      .find((c) => c.args[0] === 'mainboard')!.id;
    // The in-loop unnamed rule and the post-resolution rule agree on ONE node.
    const flaggedIds = [...new Set(primaryFlags(store).map((c) => c.args[0]))];
    expect(flaggedIds).toEqual([mainboardId]);
  });

  it('PARITY: builder-flagged node === resolvePrimaryHardwareNode(nodes)', () => {
    useGraphStore.setState({ nodes: [], edges: [], selectedNodeId: null });
    buildProjectGraph(namedOnlyConfigs(), useGraphStore.getState(), SCHEMAS);
    const { nodes } = useGraphStore.getState();
    const flagged = nodes.filter(
      (n) => n.type === 'hardware' && (n.data as Record<string, unknown>).isPrimary === true,
    );
    expect(flagged).toHaveLength(1);
    expect(resolvePrimaryHardwareNode(nodes)!.id).toBe(flagged[0].id);
  });

  it('SBC-only project: zero flagged nodes (degenerate floor, matches today)', () => {
    const store = makeMockStore();
    buildProjectGraph(
      {
        'printer.cfg': config([
          section({
            section_name: 'host_mcu',
            full_header: 'mcu host_mcu',
            params: [param('serial', '/tmp/klipper_host_mcu')],
          }),
        ]),
      },
      store,
      SCHEMAS,
    );
    expect(primaryFlags(store)).toHaveLength(0);
  });
});

/**
 * #A3 — the mirror used to iterate ONLY files that declare an MCU, so a board
 * hanging under an MCU-less middle file (printer.cfg → extras.cfg → board.cfg)
 * got NO configuration edge: the builder said included (transitive), the
 * edge-only BFS said unreachable, and the comm line rendered disabled. The
 * mirror now attaches each MCU file to its NEAREST-ANCESTOR file that declares
 * an MCU (chain root: the primary file) — and fileOwner uses the same rule.
 */
describe('buildProjectGraph chains through MCU-less files (#A3)', () => {
  /** Mock-store ids are `hw_${n}` in addHardwareNode call order (SBC row first). */
  function idOfHardwareLabel(store: ReturnType<typeof makeMockStore>) {
    const hwOrder = store.calls.filter((c) => c.method === 'addHardwareNode');
    return (label: string) => {
      const idx = hwOrder.findIndex((c) => (c.args[0] === 'sbc' ? 'SBC' : c.args[1]) === label);
      expect(idx).toBeGreaterThanOrEqual(0);
      return `hw_${idx + 1}`;
    };
  }

  function chainConfigs(): Record<string, ConfigFile> {
    return {
      'printer.cfg': config(
        [
          section({}),
          section({ section_type: 'include', section_name: 'extras.cfg', full_header: 'include extras.cfg' }),
        ],
        { includes: ['extras.cfg'] },
      ),
      'extras.cfg': config(
        [section({ section_type: 'include', section_name: 'board.cfg', full_header: 'include board.cfg' })],
        { filename: 'extras.cfg', includes: ['board.cfg'] },
      ),
      'board.cfg': config(
        [
          section({ section_name: 'board', full_header: 'mcu board' }),
          section({ section_type: 'extruder', full_header: 'extruder' }),
        ],
        { filename: 'board.cfg' },
      ),
    };
  }

  it('mirrors board → primary through the MCU-less middle file (nearest ancestor)', () => {
    const store = makeMockStore();
    buildProjectGraph(chainConfigs(), store, SCHEMAS);
    const idOf = idOfHardwareLabel(store);
    const configEdges = store.calls.filter((c) => c.method === 'addConfigurationEdge');
    // Direction law holds: included → holder, holder = the chain ROOT file's
    // primary node (extras.cfg declares no MCU — walk past it).
    expect(configEdges.some((e) => e.args[0] === idOf('board') && e.args[1] === idOf('Mainboard'))).toBe(true);
    // Comm line exists (transitive include) and carries no build-time flag
    // (#91: sync step 5 decides isNotIncluded through the shared predicate).
    const commTo = store.calls.filter((c) => c.method === 'addCommunicationEdge' && c.args[1] === idOf('board'));
    expect(commTo.length).toBeGreaterThan(0);
    expect(commTo[commTo.length - 1].args[5]).toBeUndefined();
    // The board card parents under the BOARD node (its own file's MCU), not
    // the primary — fileOwner's first pass still owns declared files.
    const subCalls = store.calls.filter((c) => c.method === 'addSubComponentNode');
    const extruder = subCalls.find((c) => c.args[1] === 'extruder');
    expect(extruder).toBeDefined();
    expect(extruder!.args[0]).toBe(idOf('board'));
  });
});
