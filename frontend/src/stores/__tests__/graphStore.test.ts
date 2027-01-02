import { readFileSync } from 'node:fs';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AppNode, AppEdge } from '@/types/graph';
import type { ConfigFile, ConfigSection } from '@/types/config';
import { useGraphStore, selectCanUndo, selectCanRedo } from '@/stores/graphStore';
import { MAX_HISTORY } from '@/utils/graphHistory';
import { useConfigStore } from '@/stores/configStore';
import { buildProjectGraph } from '@/utils/graphBuilder';
import {
  CHILD_LEFT_X,
  CHILD_NODE_Z_INDEX,
  CHILD_RIGHT_X,
  CHILD_SLOT_HEIGHT,
  COLLAPSED_HEIGHT,
  COLLAPSED_WIDTH,
  CONTAINER_HEADER_HEIGHT,
  CONTAINER_WIDTH,
  HARDWARE_Z_INDEX,
} from '@/constants/graphLayout';

function makeHwNode(id: string, overrides: Record<string, unknown> = {}): AppNode {
  return {
    id,
    type: 'hardware',
    position: { x: 0, y: 0 },
    data: {
      label: id,
      hardwareType: 'mainboard',
      configFile: 'printer.cfg',
      mcuName: '',
      sections: [],
      hasErrors: false,
      ...overrides,
    },
  } as AppNode;
}

function makeChildNode(id: string, parentId: string, sectionHeader: string, configFile = 'printer.cfg'): AppNode {
  return {
    id,
    type: 'subComponent',
    position: { x: 0, y: 0 },
    parentId,
    data: {
      label: sectionHeader,
      sectionType: sectionHeader.split(' ')[0],
      sectionHeader,
      sectionLineNumber: 1,
      componentGroup: 'other',
      section: {
        section_type: sectionHeader.split(' ')[0], section_name: '', full_header: sectionHeader,
        line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false,
      },
      parentHardwareId: parentId,
      configFile,
      hasErrors: false,
    },
  } as AppNode;
}

function makeEdge(id: string, source: string, target: string): AppEdge {
  return {
    id,
    source,
    target,
    data: { edgeType: 'communication', commType: 'usb' },
    type: 'communication',
  } as AppEdge;
}

beforeEach(() => {
  useGraphStore.setState({
    nodes: [],
    edges: [],
    selectedNodeId: null,
    dragHoverHardwareId: null,
    selectedEdgeId: null,
    fitViewTrigger: 0,
  });
  useConfigStore.setState({
    configFiles: {},
    activeFile: 'printer.cfg',
    validation: {},
    schemas: {},
    selectedSection: null,
    originalTexts: {},
    isDirty: false,
    textParseErrors: {},
  });
});

describe('graphStore node operations', () => {
  it('addNode appends a node', () => {
    useGraphStore.getState().addNode(makeHwNode('n1'));
    const nodes = useGraphStore.getState().nodes;
    expect(nodes).toHaveLength(1);
    expect(nodes[0].id).toBe('n1');
  });

  it('updateNodeData merges data', () => {
    useGraphStore.getState().addNode(makeHwNode('n1', { mcuName: 'EBBCan' }));
    useGraphStore.getState().updateNodeData('n1', { hasErrors: true });
    const node = useGraphStore.getState().nodes[0];
    expect(node.data.mcuName).toBe('EBBCan');
    expect(node.data.hasErrors).toBe(true);
  });

  it('removeNode removes the node and its edges', () => {
    useGraphStore.getState().addNode(makeHwNode('n1'));
    useGraphStore.getState().addNode(makeHwNode('n2'));
    useGraphStore.getState().addEdge(makeEdge('e1', 'n1', 'n2'));
    useGraphStore.getState().removeNode('n1');
    const state = useGraphStore.getState();
    expect(state.nodes.map((n) => n.id)).toEqual(['n2']);
    expect(state.edges).toHaveLength(0);
  });

  it('removeNode removes child nodes too', () => {
    useGraphStore.getState().addNode(makeHwNode('hw1'));
    useGraphStore.getState().addNode({
      id: 'child1',
      type: 'subComponent',
      position: { x: 0, y: 0 },
      parentId: 'hw1',
      data: {
        label: 'stepper_x',
        sectionType: 'stepper_x',
        sectionHeader: 'stepper_x',
        componentGroup: 'stepper',
        section: {
          section_type: 'stepper_x', section_name: '', full_header: 'stepper_x',
          line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false,
        },
        parentHardwareId: 'hw1',
        configFile: 'printer.cfg',
        hasErrors: false,
      },
    } as AppNode);
    useGraphStore.getState().removeNode('hw1');
    expect(useGraphStore.getState().nodes).toHaveLength(0);
  });

  it('removeNode hardware preserves a config file shared with another board', () => {
    // Two boards reference the same multi-MCU file (e.g. printer.cfg with two [mcu] sections)
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        {
          section_type: 'mcu', section_name: 'mainboard', full_header: 'mcu mainboard',
          line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false,
        },
        {
          section_type: 'mcu', section_name: 'ebbtool', full_header: 'mcu ebbtool',
          line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false,
        },
      ],
      includes: [],
      header_comments: [],
      raw_text: '',
    });
    useGraphStore.getState().addNode(makeHwNode('hw1', { configFile: 'printer.cfg', mcuName: 'mainboard' }));
    useGraphStore.getState().addNode(makeHwNode('hw2', { configFile: 'printer.cfg', mcuName: 'ebbtool' }));

    // Delete only the first board
    useGraphStore.getState().removeNode('hw1');

    // The file must survive (hw2 still references it) with hw2's section intact
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    expect(cf).toBeDefined();
    expect(cf.sections.some((s) => s.full_header === 'mcu ebbtool')).toBe(true);
  });

  it('removeNode hardware deletes the file when no other board references it', () => {
    useConfigStore.getState().setConfigFile('solo.cfg', {
      filename: 'solo.cfg',
      sections: [{
        section_type: 'mcu', section_name: 'solo', full_header: 'mcu solo',
        line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false,
      }],
      includes: [],
      header_comments: [],
      raw_text: '',
    });
    useGraphStore.getState().addNode(makeHwNode('hw1', { configFile: 'solo.cfg', mcuName: 'solo' }));

    useGraphStore.getState().removeNode('hw1');

    expect(useConfigStore.getState().configFiles['solo.cfg']).toBeUndefined();
  });

  it('setSelectedNode updates selection', () => {
    useGraphStore.getState().addNode(makeHwNode('n1'));
    useGraphStore.getState().setSelectedNode('n1');
    expect(useGraphStore.getState().selectedNodeId).toBe('n1');
    useGraphStore.getState().setSelectedNode(null);
    expect(useGraphStore.getState().selectedNodeId).toBeNull();
  });

  it('duplicateNode adds a new node with offset position', () => {
    useGraphStore.getState().addNode(makeHwNode('n1'));
    useGraphStore.getState().duplicateNode('n1');
    const nodes = useGraphStore.getState().nodes;
    expect(nodes).toHaveLength(2);
    const dup = nodes.find((n) => n.id !== 'n1')!;
    expect(dup.position.x).toBe(40);
    expect(dup.position.y).toBe(40);
  });

  it('duplicateNode of unknown id is a no-op', () => {
    useGraphStore.getState().duplicateNode('missing');
    expect(useGraphStore.getState().nodes).toHaveLength(0);
  });

  it('duplicateNode hardware rewrites pin prefixes and drops printer/include sections', () => {
    // Source board: mcu mainboard + stepper_x with a prefixed pin + printer + include
    useConfigStore.getState().setConfigFile('mainboard.cfg', {
      filename: 'mainboard.cfg',
      sections: [
        {
          section_type: 'mcu', section_name: 'mainboard', full_header: 'mcu mainboard',
          line_number: 1, params: [{ key: 'serial', value: '/dev/ttyACM0', is_commented_out: false, comment: '', separator: ':' }],
          header_comments: [], trailing_comments: [], is_commented_out: false,
        },
        {
          section_type: 'stepper_x', section_name: '', full_header: 'stepper_x',
          line_number: 2, params: [{ key: 'step_pin', value: 'mainboard:PA0', is_commented_out: false, comment: '', separator: ':' }],
          header_comments: [], trailing_comments: [], is_commented_out: false,
        },
        {
          section_type: 'printer', section_name: '', full_header: 'printer',
          line_number: 3, params: [], header_comments: [], trailing_comments: [], is_commented_out: false,
        },
        {
          section_type: 'include', section_name: '', full_header: 'include macros.cfg',
          line_number: 4, params: [], header_comments: [], trailing_comments: [], is_commented_out: false,
        },
      ],
      includes: ['macros.cfg'],
      header_comments: [],
      raw_text: '',
    });
    useGraphStore.getState().addNode(makeHwNode('hw1', { mcuName: 'mainboard', configFile: 'mainboard.cfg' }));

    useGraphStore.getState().duplicateNode('hw1');

    const state = useGraphStore.getState();
    const dup = state.nodes.find((n) => n.id !== 'hw1')!;
    const dupData = dup.data as Record<string, unknown>;
    const newFile = dupData.configFile as string;
    const newMcu = dupData.mcuName as string;

    // New MCU name is unique and the clone's file exists
    expect(newMcu).toBe('mainboard_2');
    const newCf = useConfigStore.getState().configFiles[newFile];
    expect(newCf).toBeDefined();

    const mcuSec = newCf.sections.find((s) => s.section_type === 'mcu');
    expect(mcuSec?.full_header).toBe('mcu mainboard_2');

    // Pin prefix rewritten to the NEW mcu name — no stale mainboard: refs
    const stepper = newCf.sections.find((s) => s.full_header === 'stepper_x');
    expect(stepper?.params[0].value).toBe('mainboard_2:PA0');

    // [printer] must NOT be duplicated into the clone file
    expect(newCf.sections.some((s) => s.section_type === 'printer')).toBe(false);
    // [include] sections are deliberately dropped
    expect(newCf.sections.some((s) => s.section_type === 'include')).toBe(false);
  });
});

describe('graphStore edge operations', () => {
  it('addEdge and removeEdge', () => {
    useGraphStore.getState().addNode(makeHwNode('n1'));
    useGraphStore.getState().addNode(makeHwNode('n2'));
    useGraphStore.getState().addEdge(makeEdge('e1', 'n1', 'n2'));
    expect(useGraphStore.getState().edges).toHaveLength(1);

    useGraphStore.getState().removeEdge('e1');
    expect(useGraphStore.getState().edges).toHaveLength(0);
  });

  it('updateEdgeData merges data', () => {
    useGraphStore.getState().addNode(makeHwNode('n1'));
    useGraphStore.getState().addNode(makeHwNode('n2'));
    useGraphStore.getState().addEdge(makeEdge('e1', 'n1', 'n2'));
    useGraphStore.getState().updateEdgeData('e1', { commType: 'canbus' });
    const edge = useGraphStore.getState().edges[0];
    expect((edge.data as Record<string, unknown>).commType).toBe('canbus');
  });

  it('setSelectedEdge updates edge selection', () => {
    useGraphStore.getState().setSelectedEdge('e1');
    expect(useGraphStore.getState().selectedEdgeId).toBe('e1');
    useGraphStore.getState().setSelectedEdge(null);
    expect(useGraphStore.getState().selectedEdgeId).toBeNull();
  });
});

describe('graphStore bulk + clear', () => {
  it('setNodes and setEdges replace the graph', () => {
    useGraphStore.getState().setNodes([makeHwNode('a'), makeHwNode('b')]);
    useGraphStore.getState().setEdges([makeEdge('e1', 'a', 'b')]);
    expect(useGraphStore.getState().nodes).toHaveLength(2);
    expect(useGraphStore.getState().edges).toHaveLength(1);
  });

  it('clearGraph empties everything', () => {
    useGraphStore.getState().setNodes([makeHwNode('a')]);
    useGraphStore.getState().setEdges([makeEdge('e1', 'a', 'b')]);
    useGraphStore.getState().clearGraph();
    const state = useGraphStore.getState();
    expect(state.nodes).toHaveLength(0);
    expect(state.edges).toHaveLength(0);
    expect(state.selectedNodeId).toBeNull();
  });

  it('onNodesChange applies remove changes', () => {
    useGraphStore.getState().setNodes([makeHwNode('a'), makeHwNode('b')]);
    useGraphStore.getState().onNodesChange([{ type: 'remove', id: 'a' }]);
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['b']);
  });

  it('onNodesChange remove deletes the config section and pushes undo history', () => {
    // Set up a sub-component node backed by a config section
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [{
        section_type: 'stepper_x',
        section_name: '',
        full_header: 'stepper_x',
        line_number: 3,
        params: [],
        header_comments: [],
        trailing_comments: [],
        is_commented_out: false,
      }],
      includes: [],
      header_comments: [],
      raw_text: '',
    });
    useGraphStore.getState().addNode({
      id: 'sc1',
      type: 'subComponent',
      position: { x: 0, y: 0 },
      parentId: 'hw1',
      data: {
        label: 'stepper_x',
        sectionType: 'stepper_x',
        sectionHeader: 'stepper_x',
        sectionLineNumber: 3,
        componentGroup: 'stepper',
        section: {
          section_type: 'stepper_x', section_name: '', full_header: 'stepper_x',
          line_number: 3, params: [], header_comments: [], trailing_comments: [], is_commented_out: false,
        },
        parentHardwareId: 'hw1',
        configFile: 'printer.cfg',
        hasErrors: false,
      },
    } as AppNode);

    // Pressing Delete dispatches a remove change through onNodesChange
    useGraphStore.getState().onNodesChange([{ type: 'remove', id: 'sc1' }]);

    const state = useGraphStore.getState();
    expect(state.nodes).toHaveLength(0);
    // Config section must be gone too — no orphan resurrection on next sync
    expect(useConfigStore.getState().configFiles['printer.cfg'].sections).toHaveLength(0);
    expect(selectCanUndo(state)).toBe(true);

    // Undo restores both the node and the section
    state.undo();
    const restored = useGraphStore.getState();
    expect(restored.nodes).toHaveLength(1);
    expect(useConfigStore.getState().configFiles['printer.cfg'].sections).toHaveLength(1);
  });

  it('Delete-key cascade (edges then nodes) restores edges on a single undo', () => {
    // ReactFlow's deleteElements fires edge removes BEFORE node removes in the
    // same synchronous batch. Both must collapse into ONE history entry so a
    // single Ctrl+Z restores the node AND its connection lines.
    // #79: reset via the rebuild-boundary idiom (clearGraph now drains the
    // module stacks) — an undo-drain here would stop at whatever the
    // bottom-most stale snapshot holds and wipe/leak fixtures.
    useGraphStore.getState().clearGraph();

    useGraphStore.getState().addNode(makeHwNode('hw1', { configFile: 'a.cfg' }));
    useGraphStore.getState().addNode(makeHwNode('hw2', { configFile: 'b.cfg' }));
    useGraphStore.getState().addEdge(makeEdge('e1', 'hw1', 'hw2'));
    useGraphStore.getState().addEdge(makeEdge('e2', 'hw1', 'hw1'));

    // Simulate deleteElements order: edge remove changes first, then node removes
    useGraphStore.getState().onEdgesChange([{ type: 'remove', id: 'e1' }, { type: 'remove', id: 'e2' }]);
    useGraphStore.getState().onNodesChange([{ type: 'remove', id: 'hw1' }]);

    const state = useGraphStore.getState();
    expect(state.nodes.map((n) => n.id)).toEqual(['hw2']);
    expect(state.edges).toHaveLength(0);
    expect(selectCanUndo(state)).toBe(true);

    // ONE undo must restore hw1 AND both edges (the edge push captured the
    // full pre-delete state; the node push was deduped)
    state.undo();
    const restored = useGraphStore.getState();
    expect(restored.nodes.map((n) => n.id).sort()).toEqual(['hw1', 'hw2']);
    expect(restored.edges.map((e) => e.id).sort()).toEqual(['e1', 'e2']);
  });
});

describe('graphStore undo/redo', () => {
  it('pushHistory then undo restores prior state', () => {
    useGraphStore.getState().addNode(makeHwNode('n1'));
    useGraphStore.getState().pushHistory();
    useGraphStore.getState().addNode(makeHwNode('n2'));
    expect(useGraphStore.getState().nodes).toHaveLength(2);
    expect(selectCanUndo(useGraphStore.getState())).toBe(true);

    useGraphStore.getState().undo();
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['n1']);
    expect(selectCanRedo(useGraphStore.getState())).toBe(true);

    useGraphStore.getState().redo();
    expect(useGraphStore.getState().nodes).toHaveLength(2);
  });

  it('undo with empty history is a no-op', () => {
    // The undo stack is module-level. #79: clearGraph() is the deterministic
    // path to "history empty + graph empty" (an undo-drain would land on a
    // stale snapshot's nodes and depends on earlier tests' pollution).
    useGraphStore.getState().clearGraph();
    useGraphStore.getState().undo();
    expect(useGraphStore.getState().nodes).toHaveLength(0);
  });

  it('pushHistory before a sidebar config mutation makes it undoable', () => {
    // Simulates the Phase 3 pattern: MCU rename / suppress toggle / primary
    // toggle push history at handler start, then mutate configFiles + node data.
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'mcu', section_name: 'mainboard', full_header: 'mcu mainboard', line_number: 1, params: [{ key: 'serial', value: '/dev/ttyACM0', comment: '', is_commented_out: false }], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'stepper_x', section_name: '', full_header: 'stepper_x', line_number: 2, params: [{ key: 'step_pin', value: 'mainboard:PA0', comment: '', is_commented_out: false }], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [],
      header_comments: [],
      raw_text: '',
    });
    useConfigStore.getState().markClean();
    useGraphStore.getState().addNode(makeHwNode('mainboard', { mcuName: 'mainboard' }));
    useGraphStore.getState().pushHistory();

    // MCU rename: header [mcu mainboard] → [mcu], pins re-prefixed
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    useConfigStore.getState().updateConfigFile('printer.cfg', {
      ...cf,
      sections: cf.sections.map((s) =>
        s.full_header === 'mcu mainboard'
          ? { ...s, section_name: '', full_header: 'mcu' }
          : s.full_header === 'stepper_x'
            ? { ...s, params: s.params.map((p) => ({ ...p, value: 'PA0' })) }
            : s,
      ),
    });
    useGraphStore.getState().updateNodeData('mainboard', { mcuName: '' } as Partial<AppNode['data']>);
    expect(useConfigStore.getState().isDirty).toBe(true);

    // Undo restores config content AND node data
    useGraphStore.getState().undo();
    const restored = useConfigStore.getState().configFiles['printer.cfg'];
    expect(restored.sections[0].full_header).toBe('mcu mainboard');
    expect(restored.sections[1].params[0].value).toBe('mainboard:PA0');
    expect(useGraphStore.getState().nodes[0].data.mcuName).toBe('mainboard');
  });

  it('suppress toggle is undoable (config section + node flag restored)', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'fan', section_name: '', full_header: 'fan', line_number: 1, params: [{ key: 'pin', value: 'PA1', comment: '', is_commented_out: false }], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [],
      header_comments: [],
      raw_text: '',
    });
    useConfigStore.getState().markClean();
    useGraphStore.getState().addNode(makeChildNode('fan1', 'hw1', 'fan'));
    useGraphStore.getState().pushHistory();

    // Suppress: comment all params + set node flag
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    useConfigStore.getState().updateConfigFile('printer.cfg', {
      ...cf,
      sections: cf.sections.map((s) => ({ ...s, is_commented_out: true, params: s.params.map((p) => ({ ...p, is_commented_out: true })) })),
    });
    useGraphStore.getState().updateNodeData('fan1', { isSuppressed: true } as Partial<AppNode['data']>);

    useGraphStore.getState().undo();
    const restored = useConfigStore.getState().configFiles['printer.cfg'];
    expect(restored.sections[0].is_commented_out).toBe(false);
    expect(restored.sections[0].params[0].is_commented_out).toBe(false);
    // Node flag restored to its pre-toggle state (absent → undefined)
    expect(useGraphStore.getState().nodes[0].data.isSuppressed).toBeUndefined();
  });
});

describe('graphStore auto-arrange', () => {
  it('centers a single node', () => {
    useGraphStore.getState().addNode(makeHwNode('only'));
    useGraphStore.getState().autoArrange();
    const node = useGraphStore.getState().nodes[0];
    expect(node.position.x).toBeGreaterThan(0);
    expect(node.position.y).toBeGreaterThan(0);
  });

  it('spreads multiple hardware nodes apart', () => {
    useGraphStore.getState().addNode(makeHwNode('a', { hardwareType: 'sbc', configFile: 'printer.cfg' }));
    useGraphStore.getState().addNode(makeHwNode('b', { configFile: 'b.cfg' }));
    useGraphStore.getState().addNode(makeHwNode('c', { configFile: 'c.cfg' }));
    useGraphStore.getState().autoArrange();
    const nodes = useGraphStore.getState().nodes;
    const positions = nodes.map((n) => `${n.position.x},${n.position.y}`);
    expect(new Set(positions).size).toBe(3);
  });

  it('no-op when the graph is empty', () => {
    useGraphStore.getState().autoArrange();
    expect(useGraphStore.getState().nodes).toHaveLength(0);
  });

  it('standalone sub-component is flagged isStandalone, not orphan', () => {
    useGraphStore.getState().addSubComponentNode(null as unknown as string, 'fan', 'Fan', 'fan', 'printer.cfg');
    const node = useGraphStore.getState().nodes[0];
    expect(node.type).toBe('subComponent');
    expect((node.data as Record<string, unknown>).isStandalone).toBe(true);
    expect((node.data as Record<string, unknown>).parentHardwareId).toBeNull();
  });

  it('standalone feature is flagged isStandalone, not orphan', () => {
    useGraphStore.getState().addFeatureNode(null as unknown as string, 'gcode_macro', 'Macro', 'gcode_macro X', 'printer.cfg');
    const node = useGraphStore.getState().nodes[0];
    expect(node.type).toBe('feature');
    expect((node.data as Record<string, unknown>).isStandalone).toBe(true);
    expect((node.data as Record<string, unknown>).parentId).toBeNull();
  });
});

  it('removes the board sections but keeps the file when a virtual SBC references it', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'printer', section_name: '', full_header: 'printer', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'stepper_x', section_name: '', full_header: 'stepper_x', line_number: 3, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'heater_bed', section_name: '', full_header: 'heater_bed', line_number: 4, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [],
      header_comments: [],
      raw_text: '',
    });
    // Mainboard + virtual SBC both reference printer.cfg
    useGraphStore.getState().addNode(makeHwNode('mainboard', { configFile: 'printer.cfg', mcuName: '' }));
    useGraphStore.getState().addNode(makeHwNode('sbc', { configFile: 'printer.cfg', mcuName: 'host_mcu', hardwareType: 'sbc' }));
    // Child nodes (what graphBuilder creates for each section) — correct line numbers
    useGraphStore.getState().addNode(makeChildNode('c-mcu', 'mainboard', 'mcu', 'printer.cfg'));
    useGraphStore.getState().addNode(makeChildNode('c-printer', 'mainboard', 'printer', 'printer.cfg'));
    useGraphStore.getState().addNode(makeChildNode('c-stepper', 'mainboard', 'stepper_x', 'printer.cfg'));
    useGraphStore.getState().addNode(makeChildNode('c-heater', 'mainboard', 'heater_bed', 'printer.cfg'));
    // Fix their line numbers to match the config
    const cfg = useConfigStore.getState().configFiles['printer.cfg'];
    const byHeader = new Map(cfg.sections.map((s) => [s.full_header, s.line_number]));
    for (const n of useGraphStore.getState().nodes) {
      if (n.type === 'subComponent') {
        const hdr = (n.data as Record<string, unknown>).sectionHeader as string;
        useGraphStore.getState().updateNodeData(n.id, { sectionLineNumber: byHeader.get(hdr) });
      }
    }

    useGraphStore.getState().removeNode('mainboard');

    const after = useConfigStore.getState().configFiles['printer.cfg'];
    // File survives (SBC references it) but all mainboard sections are gone
    expect(after).toBeDefined();
    expect(after.sections.map((s) => s.full_header)).toEqual([]);
  });

  it('removes sections even when child line numbers are STALE (config edited since graph build)', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'printer', section_name: '', full_header: 'printer', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'stepper_x', section_name: '', full_header: 'stepper_x', line_number: 3, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [],
      header_comments: [],
      raw_text: '',
    });
    useGraphStore.getState().addNode(makeHwNode('mainboard', { configFile: 'printer.cfg' }));
    useGraphStore.getState().addNode(makeHwNode('sbc', { configFile: 'printer.cfg', mcuName: 'host_mcu', hardwareType: 'sbc' }));
    // Children carry STALE line numbers (1) — config has them at 1,2,3
    useGraphStore.getState().addNode(makeChildNode('c-mcu', 'mainboard', 'mcu'));
    useGraphStore.getState().addNode(makeChildNode('c-printer', 'mainboard', 'printer'));
    useGraphStore.getState().addNode(makeChildNode('c-stepper', 'mainboard', 'stepper_x'));

    useGraphStore.getState().removeNode('mainboard');

    const after = useConfigStore.getState().configFiles['printer.cfg'];
    expect(after).toBeDefined();
    // Even with stale line numbers, all three sections must be removed — a
    // silent no-op here is what makes deletes vanish from the diff.
    expect(after.sections.map((s) => s.full_header)).toEqual([]);
  });

  it('delete leaves NO sections when hardware has no children (all sections are children)', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [],
      header_comments: [],
      raw_text: '',
    });
    useGraphStore.getState().addNode(makeHwNode('mainboard', { configFile: 'printer.cfg' }));
    useGraphStore.getState().addNode(makeHwNode('sbc', { configFile: 'printer.cfg', mcuName: 'host_mcu', hardwareType: 'sbc' }));
    useGraphStore.getState().addNode(makeChildNode('c-mcu', 'mainboard', 'mcu'));

    useGraphStore.getState().removeNode('mainboard');

    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    expect(cf).toBeDefined();
    expect(cf.sections).toHaveLength(0);
  });

describe('graphStore configuration edge redraw/delete', () => {
  function setupToolheadMainboard() {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'include', section_name: 'toolhead_board.cfg', full_header: 'include toolhead_board.cfg', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'printer', section_name: '', full_header: 'printer', line_number: 3, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: ['toolhead_board.cfg'],
      header_comments: [],
      raw_text: '[include toolhead_board.cfg]\n[mcu]\nserial: /dev/ttyACM0\n[printer]\nkinematics: cartesian\n',
    });
    useConfigStore.getState().setConfigFile('toolhead_board.cfg', {
      filename: 'toolhead_board.cfg',
      sections: [
        { section_type: 'mcu', section_name: 'toolhead', full_header: 'mcu toolhead', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [],
      header_comments: [],
      raw_text: '[mcu toolhead]\nserial: /dev/serial/by-id/ebbtool\n',
    });
    useConfigStore.getState().markClean();
    useGraphStore.getState().addNode(makeHwNode('mainboard', { configFile: 'printer.cfg' }));
    useGraphStore.getState().addNode(makeHwNode('toolhead', { configFile: 'toolhead_board.cfg' }));
    // Pre-existing configuration edge (built by graphBuilder on import)
    return useGraphStore.getState().addConfigurationEdge('toolhead', 'mainboard', 'toolhead');
  }

  it('redrawing a configuration edge between an already-connected pair does not mark dirty', () => {
    setupToolheadMainboard();
    expect(useConfigStore.getState().isDirty).toBe(false);

    // User redraws the line toolhead → mainboard (same pair, same direction)
    useGraphStore.getState().onConnect({ source: 'toolhead', target: 'mainboard', sourceHandle: null, targetHandle: null });

    // Config untouched: include still active, not dirty, diff would be blank
    expect(useConfigStore.getState().isDirty).toBe(false);
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    expect(cf.includes).toEqual(['toolhead_board.cfg']);
    expect(cf.sections[0].is_commented_out).toBe(false);
    // Edge was replaced (new id), still one configuration edge
    const edges = useGraphStore.getState().edges;
    expect(edges).toHaveLength(1);
    const redrawnSamePair = edges[0];
    expect(redrawnSamePair?.data?.edgeType).toBe('configuration');
  });

  it('redrawing in the OPPOSITE direction then deleting still comments out the include', () => {
    setupToolheadMainboard();
    const originalEdgeId = useGraphStore.getState().edges[0].id;

    // User redraws the line the other way: mainboard → toolhead
    useGraphStore.getState().onConnect({ source: 'mainboard', target: 'toolhead', sourceHandle: null, targetHandle: null });
    expect(useConfigStore.getState().isDirty).toBe(false);
    const redrawnEdgeId = useGraphStore.getState().edges[0].id;
    expect(redrawnEdgeId).not.toBe(originalEdgeId);
    const redrawn = useGraphStore.getState().edges[0];
    // Direction is normalized: the edge always points FROM the included
    // (non-primary) node TO the including (primary) node, regardless of
    // draw direction — so the redrawn edge still reads toolhead → mainboard.
    expect(redrawn?.source).toBe('toolhead');
    expect(redrawn?.target).toBe('mainboard');

    // Now delete the line — include must be commented out in printer.cfg
    // (the file that owns the include), regardless of edge direction.
    useGraphStore.getState().onEdgesChange([{ type: 'remove', id: redrawnEdgeId }]);
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    expect(cf.includes).toEqual([]);
    expect(cf.sections[0].is_commented_out).toBe(true);
    expect(useConfigStore.getState().isDirty).toBe(true);
  });

  it('repointConfigEdge swaps the include to the new pair', () => {
    // printer.cfg (primary mainboard) + toolhead_board.cfg, plus a second
    // non-primary file so re-pointing changes the included file.
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'include', section_name: 'toolhead_board.cfg', full_header: 'include toolhead_board.cfg', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: ['toolhead_board.cfg'],
      header_comments: [],
      raw_text: '[include toolhead_board.cfg]\n[mcu]\n',
    });
    useConfigStore.getState().setConfigFile('toolhead_board.cfg', {
      filename: 'toolhead_board.cfg',
      sections: [
        { section_type: 'mcu', section_name: 'toolhead', full_header: 'mcu toolhead', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [],
      header_comments: [],
      raw_text: '[mcu toolhead]\n',
    });
    useConfigStore.getState().setConfigFile('expander.cfg', {
      filename: 'expander.cfg',
      sections: [
        { section_type: 'mcu', section_name: 'expander', full_header: 'mcu expander', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [],
      header_comments: [],
      raw_text: '[mcu expander]\n',
    });
    useConfigStore.getState().markClean();
    useGraphStore.getState().addNode(makeHwNode('mainboard', { configFile: 'printer.cfg', isPrimary: true }));
    useGraphStore.getState().addNode(makeHwNode('toolhead', { configFile: 'toolhead_board.cfg' }));
    useGraphStore.getState().addNode(makeHwNode('expander', { configFile: 'expander.cfg' }));
    const edgeId = useGraphStore.getState().addConfigurationEdge('toolhead', 'mainboard', 'toolhead');

    // Re-point the edge: toolhead → expander (neither primary, so target
    // includes source: expander.cfg gains [include toolhead_board.cfg] and
    // printer.cfg's include is commented out).
    useGraphStore.getState().repointConfigEdge(edgeId, 'toolhead', 'expander');

    const edge = useGraphStore.getState().edges.find((e) => e.id === edgeId);
    expect(edge?.source).toBe('toolhead');
    expect(edge?.target).toBe('expander');

    const printerCfg = useConfigStore.getState().configFiles['printer.cfg'];
    expect(printerCfg.includes).toEqual([]);
    expect(printerCfg.sections[0].is_commented_out).toBe(true);

    const expanderCfg = useConfigStore.getState().configFiles['expander.cfg'];
    expect(expanderCfg.includes).toEqual(['toolhead_board.cfg']);
    expect(useConfigStore.getState().isDirty).toBe(true);

    // Undo restores the original edge + include state
    useGraphStore.getState().undo();
    expect(useGraphStore.getState().edges.find((e) => e.id === edgeId)?.target).toBe('mainboard');
    expect(useConfigStore.getState().configFiles['printer.cfg'].includes).toEqual(['toolhead_board.cfg']);
  });

  it('deleting an edge drawn toolhead → mainboard still comments out the include', () => {
    const edgeId = setupToolheadMainboard();

    useGraphStore.getState().onEdgesChange([{ type: 'remove', id: edgeId }]);
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    expect(cf.includes).toEqual([]);
    expect(cf.sections[0].is_commented_out).toBe(true);
  });

  it('syncGraphWithConfig does not create a phantom config edge to the SBC when printer.cfg hosts both MCUs', () => {
    // printer.cfg contains [mcu] for the primary mainboard AND [mcu host_mcu]
    // for the SBC — graphBuilder inserts the SBC node first, so the old
    // configFile-first lookup attached include edges to the SBC.
    const makeCfg = (filename: string, includes: string[]) => ({
      filename,
      sections: [
        { section_type: 'include', section_name: 'toolhead_board.cfg', full_header: 'include toolhead_board.cfg', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'mcu', section_name: 'mainboard', full_header: 'mcu mainboard', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'mcu', section_name: 'host_mcu', full_header: 'mcu host_mcu', line_number: 3, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes,
      header_comments: [],
      raw_text: '',
    });
    useConfigStore.getState().setConfigFile('printer.cfg', makeCfg('printer.cfg', ['toolhead_board.cfg']));
    useConfigStore.getState().setConfigFile('toolhead_board.cfg', makeCfg('toolhead_board.cfg', []));
    useGraphStore.setState({
      nodes: [
        // SBC first — this used to win the `find(configFile)` lookup
        makeHwNode('sbc', { hardwareType: 'sbc', configFile: 'printer.cfg', mcuName: 'host_mcu', isPrimary: false }),
        makeHwNode('mainboard', { hardwareType: 'mainboard', configFile: 'printer.cfg', mcuName: 'mainboard', isPrimary: true }),
        makeHwNode('toolhead', { hardwareType: 'toolhead', configFile: 'toolhead_board.cfg', mcuName: 'ebbtool', isPrimary: false }),
      ],
      edges: [],
    });

    useGraphStore.getState().syncGraphWithConfig('printer.cfg');

    const edges = useGraphStore.getState().edges;
    const configEdges = edges.filter((e) => (e.data as Record<string, unknown>)?.edgeType === 'configuration');
    // Exactly one config edge, between the toolhead and the PRIMARY mainboard —
    // never attached to the SBC node.
    expect(configEdges).toHaveLength(1);
    expect(configEdges[0].source).toBe('toolhead');
    expect(configEdges[0].target).toBe('mainboard');

    // Running sync again (e.g. after a text edit) must not duplicate it
    useGraphStore.getState().syncGraphWithConfig('printer.cfg');
    expect(useGraphStore.getState().edges.filter((e) => (e.data as Record<string, unknown>)?.edgeType === 'configuration')).toHaveLength(1);
  });

  it('snapChildrenToColumns respects expanded group heights (variable slots)', () => {
    // Parent with two feature-group children. One group is selected (expanded)
    // with 3 children, so its slot height is variable: TILE_HEADER_HEIGHT +
    // 3*GROUP_ITEM_HEIGHT + GROUP_BODY_PADDING + TILE_GAP = 36+66+12+4 = 118.
    // The other group is a compact tile (slot = CHILD_SLOT_HEIGHT = 40).
    const hw = makeHwNode('hw1', { configFile: 'printer.cfg', mcuName: 'mainboard' });
    const bigGroup: AppNode = {
      id: 'bigGroup',
      type: 'group',
      position: { x: 12, y: CONTAINER_HEADER_HEIGHT },
      parentId: 'hw1',
      data: {
        label: 'Features',
        componentGroup: 'other',
        isFeature: true,
        sectionHeader: 'features',
        configFile: 'printer.cfg',
        children: [{ sectionHeader: 'bed_mesh' }, { sectionHeader: 'z_tilt' }, { sectionHeader: 'skew' }],
        hasErrors: false,
      },
    } as unknown as AppNode;
    const smallGroup: AppNode = {
      id: 'smallGroup',
      type: 'group',
      position: { x: 12, y: 230 },
      parentId: 'hw1',
      data: {
        label: 'Macros',
        componentGroup: 'other',
        isFeature: true,
        sectionHeader: 'macros',
        configFile: 'printer.cfg',
        children: [],
        hasErrors: false,
      },
    } as unknown as AppNode;

    useGraphStore.setState({ nodes: [hw, bigGroup, smallGroup], edges: [] });
    useGraphStore.getState().setSelectedNode('bigGroup');

    // Drag the small group below the big one; it must snap BELOW the big
    // group's expanded height (origin + 118), not to a fixed slot.
    useGraphStore.getState().snapChildrenToColumns('hw1', 'smallGroup', 400);

    const snappedSmall = useGraphStore.getState().nodes.find((n) => n.id === 'smallGroup');
    const snappedBig = useGraphStore.getState().nodes.find((n) => n.id === 'bigGroup');
    expect(snappedBig?.position.y).toBe(CONTAINER_HEADER_HEIGHT);
    expect(snappedSmall?.position.y).toBeGreaterThanOrEqual(CONTAINER_HEADER_HEIGHT + 118);
    // Big group keeps its expanded height slot (variable), not CHILD_SLOT_HEIGHT
    expect(snappedSmall!.position.y).not.toBe(CONTAINER_HEADER_HEIGHT + 40);
  });
});

describe('graphStore structure actions', () => {
  function section(overrides: Partial<ConfigSection> = {}): ConfigSection {
    return {
      section_type: 'probe', section_name: '', full_header: 'probe',
      line_number: 1, params: [], header_comments: [], trailing_comments: [],
      is_commented_out: false,
      ...overrides,
    };
  }

  function cfgFile(filename: string, sections: ConfigSection[] = []): ConfigFile {
    return {
      filename, sections, includes: [], header_comments: [], raw_text: '',
    };
  }

  it('removeNodeFromGraph removes descendants at any depth and their edges', () => {
    const nodes: AppNode[] = [
      makeHwNode('hw1'),
      makeChildNode('c1', 'hw1', 'probe'),
      { ...makeChildNode('g1', 'c1', 'bed_mesh'), type: 'subComponent' } as AppNode,
      makeHwNode('hw2'),
      makeHwNode('other'),
    ];
    useGraphStore.setState({
      nodes,
      edges: [
        makeEdge('e1', 'c1', 'hw1'),
        makeEdge('e2', 'g1', 'other'),
        makeEdge('e3', 'other', 'hw2'),
      ],
    });
    useGraphStore.getState().removeNodeFromGraph('hw1');
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['hw2', 'other']);
    expect(useGraphStore.getState().edges.map((e) => e.id)).toEqual(['e3']);
  });

  it('onConnect ignores connections with missing endpoints, unknown nodes or child→hardware edges', () => {
    useGraphStore.getState().addNode(makeHwNode('hw1'));
    useGraphStore.getState().addNode(makeChildNode('c1', 'hw1', 'probe'));

    useGraphStore.getState().onConnect({ source: '', target: 'hw1', sourceHandle: null, targetHandle: null });
    useGraphStore.getState().onConnect({ source: 'hw1', target: '', sourceHandle: null, targetHandle: null });
    useGraphStore.getState().onConnect({ source: 'nope', target: 'hw1', sourceHandle: null, targetHandle: null });
    useGraphStore.getState().onConnect({ source: 'c1', target: 'hw1', sourceHandle: null, targetHandle: null });
    expect(useGraphStore.getState().edges).toHaveLength(0);
  });

  it('onConnect between an SBC and hardware creates a communication edge from detected comm type', () => {
    const cases: Array<{ params: Array<{ key: string; value: string; is_commented_out?: boolean }>; expected: string }> = [
      { params: [{ key: 'canbus_uuid', value: 'abc' }], expected: 'canbus' },
      { params: [{ key: 'serial', value: '/dev/ttyUSB0' }], expected: 'uart' },
      { params: [{ key: 'serial', value: '/dev/serial/by-id/usb-1' }], expected: 'usb' },
      { params: [{ key: 'serial', value: '/tmp/klipper_host_mcu' }], expected: 'usb' },
      { params: [], expected: 'usb' },
    ];
    for (const testCase of cases) {
      useConfigStore.setState({
        configFiles: {
          'printer.cfg': cfgFile('printer.cfg', [
            section({
              section_type: 'mcu', section_name: 'mainboard', full_header: 'mcu mainboard',
              line_number: 2,
              params: testCase.params.map((p) => ({ ...p, is_commented_out: p.is_commented_out ?? false, comment: '', separator: ':' })),
            }),
          ]),
        },
      });
      useGraphStore.setState({
        nodes: [
          makeHwNode('sbc', { hardwareType: 'sbc', configFile: 'sbc.cfg', mcuName: 'host' }),
          makeHwNode('main', { hardwareType: 'mainboard', configFile: 'printer.cfg', mcuName: 'mainboard' }),
        ],
        edges: [],
      });

      useGraphStore.getState().onConnect({
        source: 'sbc', target: 'main', sourceHandle: 'out', targetHandle: 'in',
      });
      const edges = useGraphStore.getState().edges;
      expect(edges).toHaveLength(1);
      expect(edges[0].type).toBe('communication');
      expect(edges[0].source).toBe('sbc');
      expect(edges[0].target).toBe('main');
      expect(edges[0].sourceHandle).toBe('out');
      expect(edges[0].targetHandle).toBe('in');
      expect(edges[0].data).toMatchObject({ edgeType: 'communication', commType: testCase.expected });
    }
  });

  it('onConnect falls back to usb when the mcu section or config file is missing', () => {
    useGraphStore.setState({
      nodes: [
        makeHwNode('sbc', { hardwareType: 'sbc', configFile: 'sbc.cfg' }),
        makeHwNode('main', { hardwareType: 'mainboard', configFile: 'gone.cfg' }),
      ],
      edges: [],
    });
    useGraphStore.getState().onConnect({ source: 'sbc', target: 'main', sourceHandle: null, targetHandle: null });
    expect(useGraphStore.getState().edges[0].data).toMatchObject({ commType: 'usb' });
    expect(useGraphStore.getState().edges[0].sourceHandle).toBeUndefined();
  });

  it('onConnect between non-hardware nodes creates a plain configuration edge', () => {
    useGraphStore.setState({
      nodes: [
        makeHwNode('hw1'),
        { ...makeChildNode('f1', 'hw1', 'probe'), type: 'feature' } as AppNode,
        makeChildNode('c1', 'hw1', 'fan'),
      ],
      edges: [],
    });
    useGraphStore.getState().onConnect({ source: 'f1', target: 'c1', sourceHandle: null, targetHandle: null });
    const edges = useGraphStore.getState().edges;
    expect(edges).toHaveLength(1);
    expect(edges[0]).toMatchObject({
      source: 'f1', target: 'c1', type: 'configuration',
      data: { edgeType: 'configuration', sourceHardwareType: 'other' },
    });
    expect(typeof (edges[0].data as Record<string, unknown>).color).toBe('string');
  });

  it('addHardwareNode sizes the container and honours position/mcuName arguments', () => {
    const id = useGraphStore.getState().addHardwareNode('mainboard', 'Mainboard', 'printer.cfg');
    const node = useGraphStore.getState().nodes.find((n) => n.id === id)!;
    expect(node.type).toBe('hardware');
    expect(node.zIndex).toBe(HARDWARE_Z_INDEX);
    expect(node.style).toMatchObject({ width: CONTAINER_WIDTH, height: 160 });
    expect(node.position.x).toBeGreaterThanOrEqual(0);
    expect(node.data).toMatchObject({
      label: 'Mainboard', hardwareType: 'mainboard', configFile: 'printer.cfg',
      mcuName: '', sections: [], hasErrors: false, validationStatus: 'valid',
    });

    const placed = useGraphStore.getState().addHardwareNode('toolhead', 'Toolhead', 'toolhead.cfg', { x: 12, y: 34 }, 'ebbtool');
    const placedNode = useGraphStore.getState().nodes.find((n) => n.id === placed)!;
    expect(placedNode.position).toEqual({ x: 12, y: 34 });
    expect(placedNode.data.mcuName).toBe('ebbtool');
  });

  it('addSubComponentNode attaches to the parent, stacks in the right column and grows the parent', () => {
    const hw = useGraphStore.getState().addHardwareNode('mainboard', 'MB', 'printer.cfg', { x: 0, y: 0 }, 'main');
    const first = useGraphStore.getState().addSubComponentNode(hw, 'stepper_x', 'stepper_x', 'stepper_x');
    const second = useGraphStore.getState().addSubComponentNode(hw, 'extruder', 'extruder', 'extruder', 'extras.cfg', 5);

    const state = useGraphStore.getState();
    const n1 = state.nodes.find((n) => n.id === first)!;
    const n2 = state.nodes.find((n) => n.id === second)!;
    expect(n1).toMatchObject({
      type: 'subComponent',
      parentId: hw,
      position: { x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT },
      zIndex: CHILD_NODE_Z_INDEX,
      data: {
        label: 'stepper_x', sectionType: 'stepper_x', sectionHeader: 'stepper_x',
        componentGroup: 'stepper', parentHardwareId: hw, configFile: 'printer.cfg',
        hasErrors: false, validationStatus: 'valid',
      },
    });
    expect(n1.data.section).toMatchObject({ full_header: 'stepper_x', line_number: 0 });
    expect(n2).toMatchObject({
      parentId: hw,
      position: { x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT + CHILD_SLOT_HEIGHT },
      data: { componentGroup: 'extruder', configFile: 'extras.cfg', sectionLineNumber: 5 },
    });
    const parent = state.nodes.find((n) => n.id === hw)!;
    expect(parent.style).toMatchObject({
      width: CONTAINER_WIDTH,
      height: Math.max(160, CONTAINER_HEADER_HEIGHT + 2 * CHILD_SLOT_HEIGHT + 16),
    });

    const standalone = useGraphStore.getState().addSubComponentNode('', 'fan', 'fan', 'fan');
    const standNode = useGraphStore.getState().nodes.find((n) => n.id === standalone)!;
    expect(standNode.parentId).toBeUndefined();
    expect(standNode.zIndex).toBe(CHILD_NODE_Z_INDEX);
    expect(standNode.data).toMatchObject({
      isStandalone: true, parentHardwareId: null, configFile: '', componentGroup: 'fan',
    });
  });

  it('addFeatureNode stacks in the left column and supports standalone features', () => {
    const hw = useGraphStore.getState().addHardwareNode('mainboard', 'MB', 'printer.cfg', { x: 0, y: 0 });
    const feature = useGraphStore.getState().addFeatureNode(hw, 'probe', 'probe', 'probe');
    const node = useGraphStore.getState().nodes.find((n) => n.id === feature)!;
    expect(node).toMatchObject({
      type: 'feature',
      parentId: hw,
      position: { x: CHILD_LEFT_X, y: CONTAINER_HEADER_HEIGHT },
      data: {
        label: 'probe', componentGroup: 'probe', parentId: hw,
        configFile: 'printer.cfg', validationStatus: 'valid',
      },
    });
    const parent = useGraphStore.getState().nodes.find((n) => n.id === hw)!;
    expect(parent.style).toMatchObject({ height: Math.max(160, CONTAINER_HEADER_HEIGHT + CHILD_SLOT_HEIGHT + 16) });

    const standalone = useGraphStore.getState().addFeatureNode('', 'bed_mesh', 'bed mesh', 'bed_mesh');
    const standNode = useGraphStore.getState().nodes.find((n) => n.id === standalone)!;
    expect(standNode.parentId).toBeUndefined();
    expect(standNode.data).toMatchObject({ isStandalone: true, parentId: null, configFile: '' });
  });

  it('addGroupNode parents the group, resolves the config file and grows the container', () => {
    const hw = useGraphStore.getState().addHardwareNode('mainboard', 'MB', 'printer.cfg', { x: 0, y: 0 });
    const children = [
      { sectionType: 'stepper_x', label: 'stepper_x', sectionHeader: 'stepper_x', isFeature: false, params: [] },
    ];
    const rightGroup = useGraphStore.getState().addGroupNode(hw, 'stepper', 'Steppers', children, false);
    const rightNode = useGraphStore.getState().nodes.find((n) => n.id === rightGroup)!;
    expect(rightNode).toMatchObject({
      type: 'group', parentId: hw,
      position: { x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT },
      data: {
        label: 'Steppers', componentGroup: 'stepper', isFeature: false, children,
        parentHardwareId: hw, configFile: 'printer.cfg', validationStatus: 'valid',
      },
    });

    const featureGroup = useGraphStore.getState().addGroupNode(hw, 'features', 'Features', [], true, 'extra.cfg');
    const featureNode = useGraphStore.getState().nodes.find((n) => n.id === featureGroup)!;
    expect(featureNode.position).toEqual({ x: CHILD_LEFT_X, y: CONTAINER_HEADER_HEIGHT });
    expect(featureNode.data).toMatchObject({ isFeature: true, configFile: 'extra.cfg' });

    const parent = useGraphStore.getState().nodes.find((n) => n.id === hw)!;
    expect(parent.style).toMatchObject({
      height: Math.max(160, CONTAINER_HEADER_HEIGHT + CHILD_SLOT_HEIGHT + 16),
    });
  });

  it('toggleHardwareCollapse hides children, shrinks the node and pushes overlapping peers', () => {
    useGraphStore.setState({
      nodes: [
        { ...makeHwNode('hw1'), position: { x: 0, y: 0 }, style: { width: CONTAINER_WIDTH, height: 166 } } as AppNode,
        { ...makeHwNode('hw2'), position: { x: 100, y: 0 } } as AppNode,
        makeChildNode('c1', 'hw1', 'probe'),
      ],
      edges: [],
    });

    useGraphStore.getState().toggleHardwareCollapse('hw1');
    let state = useGraphStore.getState();
    let hw1 = state.nodes.find((n) => n.id === 'hw1')!;
    expect(hw1.data.collapsed).toBe(true);
    expect(hw1.style).toMatchObject({ width: COLLAPSED_WIDTH, height: COLLAPSED_HEIGHT });
    expect(state.nodes.find((n) => n.id === 'c1')!.hidden).toBe(true);
    expect(state.nodes.find((n) => n.id === 'hw2')!.position).toEqual({
      x: COLLAPSED_WIDTH + 20, y: 0,
    });

    useGraphStore.getState().toggleHardwareCollapse('hw1');
    state = useGraphStore.getState();
    hw1 = state.nodes.find((n) => n.id === 'hw1')!;
    expect(hw1.data.collapsed).toBe(false);
    expect(hw1.style).toMatchObject({ width: CONTAINER_WIDTH, height: Math.max(160, CONTAINER_HEADER_HEIGHT + CHILD_SLOT_HEIGHT + 16) });
    expect(state.nodes.find((n) => n.id === 'c1')!.hidden).toBe(false);
    expect(state.nodes.find((n) => n.id === 'c1')!.position).toEqual({
      x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT,
    });
    expect(state.nodes.find((n) => n.id === 'hw2')!.position.x).toBe(CONTAINER_WIDTH + 20);

    // Unknown node: no-op
    useGraphStore.getState().toggleHardwareCollapse('missing');
    expect(useGraphStore.getState().nodes.find((n) => n.id === 'hw1')!.style).toMatchObject({ width: CONTAINER_WIDTH });
  });

  it('addCustomGroupNode creates a custom group with style and optional parent', () => {
    const id = useGraphStore.getState().addCustomGroupNode('My Group', '#ff0000', { x: 10, y: 20 });
    const node = useGraphStore.getState().nodes.find((n) => n.id === id)!;
    expect(node).toMatchObject({
      type: 'customGroup',
      position: { x: 10, y: 20 },
      style: { width: CONTAINER_WIDTH, height: 160 },
      data: { label: 'My Group', color: '#ff0000', collapsed: false, hasErrors: false, validationStatus: 'valid' },
    });
    expect(node.parentId).toBeUndefined();

    const child = useGraphStore.getState().addCustomGroupNode('Nested', '#00ff00', undefined, 'hw1');
    const childNode = useGraphStore.getState().nodes.find((n) => n.id === child)!;
    expect(childNode.parentId).toBe('hw1');
    expect(childNode.position.x).toBeGreaterThanOrEqual(100);
    expect(childNode.position.y).toBeGreaterThanOrEqual(100);
  });

  it('removeFromGroup dissolves a two-child group back into standalone column nodes', () => {
    const hw = makeHwNode('hw1', { configFile: 'printer.cfg' });
    const group: AppNode = {
      id: 'g1', type: 'group', position: { x: CHILD_LEFT_X, y: CONTAINER_HEADER_HEIGHT },
      parentId: 'hw1',
      data: {
        label: 'Features', componentGroup: 'other', isFeature: true, configFile: 'printer.cfg',
        children: [
          { sectionType: 'probe', label: 'probe', sectionHeader: 'probe', sectionLineNumber: 1, isFeature: true, configFile: 'printer.cfg' },
          { sectionType: 'bed_mesh', label: 'bed mesh', sectionHeader: 'bed_mesh', sectionLineNumber: 2, isFeature: true },
        ],
        hasErrors: false,
      },
    } as unknown as AppNode;
    useGraphStore.setState({ nodes: [hw, group], edges: [] });

    useGraphStore.getState().removeFromGroup('g1', 0);

    const state = useGraphStore.getState();
    expect(state.nodes.find((n) => n.id === 'g1')).toBeUndefined();
    const features = state.nodes.filter((n) => n.type === 'feature');
    expect(features).toHaveLength(2);
    expect(features.map((n) => (n.data as Record<string, unknown>).label).sort()).toEqual(['bed mesh', 'probe']);
    for (const f of features) {
      expect(f.parentId).toBe('hw1');
      expect(f.position.x).toBe(CHILD_LEFT_X);
    }
    // Reflowed parent grows for the two feature slots
    expect(state.nodes.find((n) => n.id === 'hw1')!.style).toMatchObject({
      height: Math.max(160, CONTAINER_HEADER_HEIGHT + 2 * CHILD_SLOT_HEIGHT + 16),
    });
  });

  it('removeFromGroup shrinks larger groups without dissolving them', () => {
    const hw = makeHwNode('hw1', { configFile: 'printer.cfg' });
    const childData = (n: string) => ({
      sectionType: 'fan', label: n, sectionHeader: n, sectionLineNumber: 1,
      isFeature: false, configFile: 'printer.cfg',
    });
    const group: AppNode = {
      id: 'g2', type: 'group', position: { x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT },
      parentId: 'hw1',
      data: {
        label: 'Fans', componentGroup: 'fan', isFeature: false, configFile: 'printer.cfg',
        children: [childData('fan1'), childData('fan2'), childData('fan3')],
        hasErrors: false,
      },
    } as unknown as AppNode;
    useGraphStore.setState({ nodes: [hw, group], edges: [] });

    useGraphStore.getState().removeFromGroup('g2', 0);

    const state = useGraphStore.getState();
    const remaining = state.nodes.find((n) => n.id === 'g2')!;
    const children = (remaining.data as Record<string, unknown>).children as Array<{ label: string }>;
    expect(children.map((c) => c.label)).toEqual(['fan2', 'fan3']);
    const standalone = state.nodes.filter((n) => n.type === 'subComponent');
    expect(standalone).toHaveLength(1);
    expect((standalone[0].data as Record<string, unknown>).label).toBe('fan1');
    expect(standalone[0].parentId).toBe('hw1');
    expect(standalone[0].position.x).toBe(CHILD_RIGHT_X);
  });

  it('removeFromGroup dissolves non-feature groups and single-child groups', () => {
    const hw = makeHwNode('hw1', { configFile: 'printer.cfg' });
    const childData = (n: string, isFeature: boolean) => ({
      sectionType: isFeature ? 'probe' : 'fan', label: n, sectionHeader: n,
      sectionLineNumber: 1, isFeature, configFile: 'printer.cfg',
    });
    const pairGroup: AppNode = {
      id: 'g3', type: 'group', position: { x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT },
      parentId: 'hw1',
      data: {
        label: 'Fans', componentGroup: 'fan', isFeature: false, configFile: 'printer.cfg',
        children: [childData('fan1', false), childData('fan2', false)],
        hasErrors: false,
      },
    } as unknown as AppNode;
    const soloGroup: AppNode = {
      id: 'g4', type: 'group', position: { x: CHILD_LEFT_X, y: CONTAINER_HEADER_HEIGHT },
      parentId: 'hw1',
      data: {
        label: 'Features', componentGroup: 'other', isFeature: true, configFile: 'printer.cfg',
        children: [childData('probe', true)],
        hasErrors: false,
      },
    } as unknown as AppNode;
    const parentlessGroup: AppNode = {
      id: 'g5', type: 'group', position: { x: 0, y: 0 },
      data: {
        label: 'Orphan', componentGroup: 'other', isFeature: false, configFile: 'printer.cfg',
        children: [childData('a', false), childData('b', false)],
        hasErrors: false,
      },
    } as unknown as AppNode;
    useGraphStore.setState({ nodes: [hw, pairGroup, soloGroup, parentlessGroup], edges: [] });

    useGraphStore.getState().removeFromGroup('g3', 1);
    let state = useGraphStore.getState();
    expect(state.nodes.find((n) => n.id === 'g3')).toBeUndefined();
    expect(state.nodes.filter((n) => n.type === 'subComponent')).toHaveLength(2);

    useGraphStore.getState().removeFromGroup('g4', 0);
    state = useGraphStore.getState();
    expect(state.nodes.find((n) => n.id === 'g4')).toBeUndefined();
    expect(state.nodes.filter((n) => n.type === 'feature')).toHaveLength(1);

    // Parentless group: dissolves with only the removed child dropped
    useGraphStore.getState().removeFromGroup('g5', 0);
    state = useGraphStore.getState();
    expect(state.nodes.find((n) => n.id === 'g5')).toBeUndefined();
    expect(state.nodes.filter((n) => n.type === 'subComponent')).toHaveLength(2);
  });

  it('removeFromGroup is a no-op for non-groups and bad indices', () => {
    useGraphStore.setState({ nodes: [makeHwNode('hw1')], edges: [] });
    useGraphStore.getState().removeFromGroup('hw1', 0);
    useGraphStore.getState().removeFromGroup('missing', 0);
    expect(useGraphStore.getState().nodes.map((n) => n.id)).toEqual(['hw1']);

    const group: AppNode = {
      id: 'g1', type: 'group', position: { x: 0, y: 0 }, parentId: 'hw1',
      data: { label: 'G', componentGroup: 'other', isFeature: false, children: [], hasErrors: false },
    } as unknown as AppNode;
    useGraphStore.setState({ nodes: [makeHwNode('hw1'), group], edges: [] });
    useGraphStore.getState().removeFromGroup('g1', 5);
    expect(useGraphStore.getState().nodes.find((n) => n.id === 'g1')).toBeDefined();
  });

  it('reflowParentChildren repositions both columns, resizes the parent and skips collapsed parents', () => {
    const hw = { ...makeHwNode('hw1'), style: { width: CONTAINER_WIDTH, height: 100 } } as AppNode;
    const collapsedHw = {
      ...makeHwNode('hw2'),
      data: { ...makeHwNode('hw2').data, collapsed: true },
      style: { width: COLLAPSED_WIDTH, height: COLLAPSED_HEIGHT },
    } as AppNode;
    const feature = { ...makeChildNode('f1', 'hw1', 'probe'), type: 'feature', position: { x: 999, y: 500 } } as AppNode;
    const sub = { ...makeChildNode('c1', 'hw1', 'fan'), position: { x: 1, y: 100 } } as AppNode;
    const collapsedChild = makeChildNode('c2', 'hw2', 'fan');
    useGraphStore.setState({ nodes: [hw, collapsedHw, feature, sub, collapsedChild], edges: [] });

    useGraphStore.getState().reflowParentChildren('hw1');
    let state = useGraphStore.getState();
    expect(state.nodes.find((n) => n.id === 'f1')!.position).toEqual({
      x: CHILD_LEFT_X, y: CONTAINER_HEADER_HEIGHT,
    });
    expect(state.nodes.find((n) => n.id === 'c1')!.position).toEqual({
      x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT,
    });
    expect(state.nodes.find((n) => n.id === 'hw1')!.style).toMatchObject({
      width: CONTAINER_WIDTH,
      height: Math.max(160, CONTAINER_HEADER_HEIGHT + CHILD_SLOT_HEIGHT + 16),
    });

    useGraphStore.getState().reflowParentChildren('hw2');
    state = useGraphStore.getState();
    expect(state.nodes.find((n) => n.id === 'hw2')!.style).toMatchObject({ height: COLLAPSED_HEIGHT });
  });

  it('reparentNode moves a child across hardware nodes and resizes both parents', () => {
    const hw1 = { ...makeHwNode('hw1', { configFile: 'a.cfg' }), style: { width: CONTAINER_WIDTH, height: 166 } } as AppNode;
    const hw2 = { ...makeHwNode('hw2', { configFile: 'b.cfg' }), style: { width: CONTAINER_WIDTH, height: 160 } } as AppNode;
    const child = { ...makeChildNode('c1', 'hw1', 'fan', 'a.cfg'), data: { ...makeChildNode('c1', 'hw1', 'fan', 'a.cfg').data, configFile: 'a.cfg' } } as AppNode;
    useGraphStore.setState({ nodes: [hw1, hw2, child], edges: [] });

    useGraphStore.getState().reparentNode('c1', 'hw2');
    let state = useGraphStore.getState();
    const moved = state.nodes.find((n) => n.id === 'c1')!;
    expect(moved.parentId).toBe('hw2');
    expect(moved.position).toEqual({ x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT });
    expect(moved.data).toMatchObject({ parentHardwareId: 'hw2', configFile: 'b.cfg' });
    expect(state.nodes.find((n) => n.id === 'hw1')!.style).toMatchObject({ height: 160 });
    expect(state.nodes.find((n) => n.id === 'hw2')!.style).toMatchObject({ height: Math.max(160, CONTAINER_HEADER_HEIGHT + CHILD_SLOT_HEIGHT + 16) });

    // Reparent to the same parent is a no-op
    useGraphStore.getState().reparentNode('c1', 'hw2');
    expect(useGraphStore.getState().nodes.find((n) => n.id === 'c1')!.position).toEqual(moved.position);

    // Unknown node is a no-op
    useGraphStore.getState().reparentNode('missing', 'hw1');
    expect(useGraphStore.getState().nodes.map((n) => n.id).sort()).toEqual(['c1', 'hw1', 'hw2']);

    // Detach to top-level with an explicit position
    useGraphStore.getState().reparentNode('c1', null, { x: 5, y: 6 });
    state = useGraphStore.getState();
    const detached = state.nodes.find((n) => n.id === 'c1')!;
    expect(detached.parentId).toBeUndefined();
    expect(detached.position).toEqual({ x: 5, y: 6 });
    expect(detached.data.parentHardwareId).toBeNull();
    expect(state.nodes.find((n) => n.id === 'hw2')!.style).toMatchObject({ height: 160 });
  });

  it('reparentNode moves sections between config files and zeroes stale line numbers', () => {
    useConfigStore.getState().setConfigFile('a.cfg', cfgFile('a.cfg', [
      section({ section_type: 'fan', section_name: 'fan1', full_header: 'fan fan1', line_number: 5,
        params: [{ key: 'pin', value: 'PA1', is_commented_out: false, comment: '', separator: ':' }] }),
    ]));
    const hw1 = makeHwNode('hw1', { configFile: 'a.cfg' });
    const hw2 = makeHwNode('hw2', { configFile: 'b.cfg' });
    const child = makeChildNode('c1', 'hw1', 'fan fan1', 'a.cfg');
    (child.data as Record<string, unknown>).sectionLineNumber = 5;
    useGraphStore.setState({ nodes: [hw1, hw2, child], edges: [] });

    useGraphStore.getState().reparentNode('c1', 'hw2');

    const config = useConfigStore.getState();
    expect(config.configFiles['b.cfg']).toBeDefined();
    expect(config.configFiles['b.cfg'].sections.map((s) => s.full_header)).toEqual(['fan fan1']);
    expect(config.configFiles['b.cfg'].sections[0].line_number).toBe(0);
    // Source file stays because hw1 still references it, but its section moved out
    expect(config.configFiles['a.cfg']).toBeDefined();
    expect(config.configFiles['a.cfg'].sections).toHaveLength(0);
    const moved = useGraphStore.getState().nodes.find((n) => n.id === 'c1')!;
    expect(moved.data).toMatchObject({ configFile: 'b.cfg', sectionLineNumber: 0 });
  });

  it('reparentNode rewrites pin prefixes in place when the MCU context changes within one file', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', cfgFile('printer.cfg', [
      section({
        section_type: 'fan', section_name: 'fan1', full_header: 'fan fan1', line_number: 3,
        params: [{ key: 'pin', value: 'main:PA1', is_commented_out: false, comment: '', separator: ':' }],
      }),
    ]));
    const hw1 = makeHwNode('hw1', { configFile: 'printer.cfg', mcuName: 'main' });
    const hw2 = makeHwNode('hw2', { configFile: 'printer.cfg', mcuName: 'aux' });
    const child = makeChildNode('c1', 'hw1', 'fan fan1', 'printer.cfg');
    (child.data as Record<string, unknown>).sectionLineNumber = 3;
    useGraphStore.setState({ nodes: [hw1, hw2, child], edges: [] });

    useGraphStore.getState().reparentNode('c1', 'hw2');

    const fan = useConfigStore.getState().configFiles['printer.cfg'].sections.find((s) => s.full_header === 'fan fan1')!;
    expect(fan.params[0].value).toBe('aux:PA1');
    const moved = useGraphStore.getState().nodes.find((n) => n.id === 'c1')!;
    expect(moved.data.parentHardwareId).toBe('hw2');
  });

  it('reparentNode updates feature children data.parentId and syncs group children params', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', cfgFile('printer.cfg', [
      section({
        section_type: 'probe', section_name: '', full_header: 'probe', line_number: 3,
        params: [{ key: 'x_offset', value: '1', is_commented_out: false, comment: '', separator: ':' }],
      }),
    ]));
    const hw1 = makeHwNode('hw1', { configFile: 'printer.cfg', mcuName: 'main' });
    const hw2 = makeHwNode('hw2', { configFile: 'printer.cfg', mcuName: 'aux' });
    const feature = { ...makeChildNode('f1', 'hw1', 'probe', 'printer.cfg'), type: 'feature' } as AppNode;
    const group = {
      id: 'g1', type: 'group', position: { x: CHILD_LEFT_X, y: 150 }, parentId: 'hw1',
      data: {
        label: 'Features', componentGroup: 'other', isFeature: true, configFile: 'printer.cfg',
        children: [{ sectionType: 'probe', label: 'probe', sectionHeader: 'probe', sectionLineNumber: 3, isFeature: true, params: [] }],
        hasErrors: false,
      },
    } as unknown as AppNode;
    useGraphStore.setState({ nodes: [hw1, hw2, feature, group], edges: [] });

    useGraphStore.getState().reparentNode('f1', 'hw2');
    expect(useGraphStore.getState().nodes.find((n) => n.id === 'f1')!.data).toMatchObject({ parentId: 'hw2' });

    useGraphStore.getState().reparentNode('g1', 'hw2');
    const movedGroup = useGraphStore.getState().nodes.find((n) => n.id === 'g1')!;
    const children = (movedGroup.data as Record<string, unknown>).children as Array<{ params: Array<{ key: string }> ; configFile?: string }>;
    expect(children[0].params.map((p) => p.key)).toEqual(['x_offset']);
    expect(children[0].configFile).toBe('printer.cfg');
  });

  it('duplicateNode duplicates sections for sub-components, dynamic steppers and groups', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', cfgFile('printer.cfg', [
      section({ section_type: 'probe', section_name: '', full_header: 'probe', line_number: 1 }),
      section({ section_type: 'stepper_x', section_name: '', full_header: 'stepper_x', line_number: 2 }),
    ]));
    const hw = makeHwNode('hw1');
    const probeChild = makeChildNode('c1', 'hw1', 'probe');
    const stepperChild = makeChildNode('c2', 'hw1', 'stepper_x');
    (stepperChild.data as Record<string, unknown>).sectionLineNumber = 2;
    const group = {
      id: 'g1', type: 'group', position: { x: 0, y: 0 }, parentId: 'hw1',
      data: {
        label: 'Group', componentGroup: 'other', isFeature: false, configFile: 'printer.cfg',
        children: [
          { sectionType: 'probe', label: 'probe', sectionHeader: 'probe', sectionLineNumber: 1, isFeature: false },
          { sectionType: 'stepper_x', label: 'stepper_x', sectionHeader: 'stepper_x', sectionLineNumber: 2, isFeature: false },
        ],
        hasErrors: false,
      },
    } as unknown as AppNode;
    useGraphStore.setState({ nodes: [hw, probeChild, stepperChild, group], edges: [] });

    useGraphStore.getState().duplicateNode('c1');
    let headers = useConfigStore.getState().configFiles['printer.cfg'].sections.map((s) => s.full_header);
    expect(headers).toContain('probe probe_2');

    useGraphStore.getState().duplicateNode('c2');
    headers = useConfigStore.getState().configFiles['printer.cfg'].sections.map((s) => s.full_header);
    expect(headers).toContain('stepper_x1');

    useGraphStore.getState().duplicateNode('g1');
    headers = useConfigStore.getState().configFiles['printer.cfg'].sections.map((s) => s.full_header);
    // Each duplicate of the group's children gets another fresh section header
    expect(headers.filter((h) => h.startsWith('probe'))).toHaveLength(3);
    expect(headers.filter((h) => h.startsWith('stepper_x'))).toHaveLength(3);

    const nodes = useGraphStore.getState().nodes;
    const cloneOfStepper = nodes.find((n) => n.id !== 'c2' && (n.data as Record<string, unknown>).sectionHeader === 'stepper_x1');
    expect(cloneOfStepper).toBeDefined();
    const groupClone = nodes.find((n) => n.id !== 'g1' && n.type === 'group');
    expect(groupClone).toBeDefined();
    const children = (groupClone!.data as Record<string, unknown>).children as Array<{ sectionHeader: string }>;
    expect(children.every((c) => c.sectionHeader !== 'probe' && c.sectionHeader !== 'stepper_x')).toBe(true);
  });

  it('duplicateNode of hardware copies child nodes and adds an SBC communication edge', () => {
    useConfigStore.getState().setConfigFile('mainboard.cfg', cfgFile('mainboard.cfg', [
      section({
        section_type: 'mcu', section_name: 'mainboard', full_header: 'mcu mainboard', line_number: 1,
        params: [{ key: 'serial', value: '/dev/ttyS0', is_commented_out: false, comment: '', separator: ':' }],
      }),
      section({ section_type: 'probe', section_name: '', full_header: 'probe', line_number: 2 }),
    ]));
    const sbc = useGraphStore.getState().addHardwareNode('sbc', 'SBC', 'printer.cfg', { x: 200, y: 0 });
    const hw = useGraphStore.getState().addHardwareNode('mainboard', 'mainboard', 'mainboard.cfg', { x: 0, y: 0 }, 'mainboard');
    useGraphStore.getState().addSubComponentNode(hw, 'probe', 'probe', 'probe');

    useGraphStore.getState().duplicateNode(hw);

    const nodes = useGraphStore.getState().nodes;
    const clone = nodes.find((n) => n.type === 'hardware' && n.id !== hw && n.id !== sbc)!;
    expect(clone).toBeDefined();
    expect(clone.data).toMatchObject({
      configFile: 'mainboard_2.cfg', mcuName: 'mainboard_2', label: 'mainboard_2', isPrimary: false,
    });
    const childClone = nodes.find((n) => n.parentId === clone.id)!;
    expect(childClone).toBeDefined();
    expect(childClone.data).toMatchObject({ configFile: 'mainboard_2.cfg', parentHardwareId: clone.id });

    const edges = useGraphStore.getState().edges;
    const commEdge = edges.find((e) => e.source === sbc && e.target === clone.id)!;
    expect(commEdge).toBeDefined();
    expect(commEdge.data).toMatchObject({ edgeType: 'communication', commType: 'uart' });
    expect(useConfigStore.getState().configFiles['mainboard_2.cfg'].sections.some((s) => s.full_header === 'mcu mainboard_2')).toBe(true);
  });

  it('addCommunicationEdge and addConfigurationEdge attach handles and typed data', () => {
    const commId = useGraphStore.getState().addCommunicationEdge('a', 'b', 'canbus', 'out', 'in', true);
    const configId = useGraphStore.getState().addConfigurationEdge('c', 'd', 'toolhead', 'out2');
    const edges = useGraphStore.getState().edges;
    const comm = edges.find((e) => e.id === commId)!;
    const config = edges.find((e) => e.id === configId)!;

    expect(comm).toMatchObject({
      source: 'a', target: 'b', sourceHandle: 'out', targetHandle: 'in', type: 'communication',
      data: { commType: 'canbus', edgeType: 'communication', isNotIncluded: true },
    });
    expect(config).toMatchObject({
      source: 'c', target: 'd', sourceHandle: 'out2', type: 'configuration',
      data: { edgeType: 'configuration', sourceHardwareType: 'toolhead' },
    });
    expect('targetHandle' in config).toBe(false);
    expect(typeof (config.data as Record<string, unknown>).color).toBe('string');

    const plainCommId = useGraphStore.getState().addCommunicationEdge('a', 'b', 'usb');
    const plain = useGraphStore.getState().edges.find((e) => e.id === plainCommId)!;
    expect('sourceHandle' in plain).toBe(false);
    expect('targetHandle' in plain).toBe(false);
    expect(plain.data).toMatchObject({ isNotIncluded: false });

    const plainConfigId = useGraphStore.getState().addConfigurationEdge('e', 'f', 'mainboard');
    const plainConfig = useGraphStore.getState().edges.find((e) => e.id === plainConfigId)!;
    expect('sourceHandle' in plainConfig).toBe(false);
    expect('targetHandle' in plainConfig).toBe(false);
  });
});


  // Sync step 5 (integrity audit: zero coverage): user-drawn comm edges
  // carry derived data — isNotIncluded and commType — that must be
  // RECOMPUTED on every sync, never frozen at draw time.
  // UPDATE (fix/graph-step5-sbc-shadowing): the SBC-shadowing mis-flag
  // that the round-2 review scoped OUT of the audit legs is now pinned
  // below (plus a source-level lock on the lookup idiom); step 4's
  // phantom-edge sibling is pinned at the 'does not create a phantom
  // config edge' test. The legs below are the file-identity false-leg
  // and the commType refresh.
  it('sync recomputes isNotIncluded on communication edges (step 5)', () => {
    const cfg = (filename: string, includes: string[], mcus: Record<string, Array<[string, string]>>) => ({
      filename,
      sections: [
        ...includes.map((inc, i) => ({ section_type: 'include', section_name: inc, full_header: `include ${inc}`, line_number: i, params: [], header_comments: [], trailing_comments: [], is_commented_out: false })),
        ...Object.entries(mcus).map(([name, params], i) => ({
          section_type: 'mcu', section_name: name,
          full_header: name === 'mainboard' ? 'mcu mainboard' : name === 'host_mcu' ? 'mcu host_mcu' : `mcu ${name}`,
          line_number: 100 + i,
          params: params.map(([k, v]) => ({ key: k, value: v, is_commented_out: false, comment: '', separator: ':' })),
          header_comments: [], trailing_comments: [], is_commented_out: false,
        })),
      ],
      includes, header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('printer.cfg', cfg('printer.cfg', [], { mainboard: [], host_mcu: [] }));
    useConfigStore.getState().setConfigFile('toolhead_board.cfg', cfg('toolhead_board.cfg', [], { ebbtool: [['canbus_uuid', 'aabbccddeeff']] }));
    const commEdge = {
      id: 'comm1',
      source: 'sbc',
      target: 'mainboard',
      data: { edgeType: 'communication', commType: 'usb', isNotIncluded: true },
      type: 'communication',
    } as AppEdge;
    useGraphStore.setState({
      nodes: [
        makeHwNode('sbc', { hardwareType: 'sbc', configFile: 'printer.cfg', mcuName: 'host_mcu', isPrimary: false }),
        makeHwNode('mainboard', { hardwareType: 'mainboard', configFile: 'printer.cfg', mcuName: 'mainboard', isPrimary: true }),
      ],
      edges: [commEdge],
    });

    // Stale isNotIncluded=true on an edge whose non-SBC side lives IN
    // printer.cfg: sync must clear it. A frozen-at-draw-time regression
    // (or a deleted step 5) leaves the stale true.
    useGraphStore.getState().syncGraphWithConfig('printer.cfg');
    expect((useGraphStore.getState().edges.find((e) => e.id === 'comm1')!.data as Record<string, unknown>).isNotIncluded).toBe(false);
  });

  it('sync refreshes commType when the MCU section declares a different bus (step 5)', () => {
    const cfg = (filename: string, includes: string[], mcus: Record<string, Array<[string, string]>>) => ({
      filename,
      sections: [
        ...includes.map((inc, i) => ({ section_type: 'include', section_name: inc, full_header: `include ${inc}`, line_number: i, params: [], header_comments: [], trailing_comments: [], is_commented_out: false })),
        ...Object.entries(mcus).map(([name, params], i) => ({
          section_type: 'mcu', section_name: name, full_header: `mcu ${name}`,
          line_number: 100 + i,
          params: params.map(([k, v]) => ({ key: k, value: v, is_commented_out: false, comment: '', separator: ':' })),
          header_comments: [], trailing_comments: [], is_commented_out: false,
        })),
      ],
      includes, header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('printer.cfg', cfg('printer.cfg', [], { host_mcu: [] }));
    useConfigStore.getState().setConfigFile('toolhead_board.cfg', cfg('toolhead_board.cfg', [], { ebbtool: [['canbus_uuid', 'aabbccddeeff']] }));
    useGraphStore.setState({
      nodes: [
        makeHwNode('sbc', { hardwareType: 'sbc', configFile: 'printer.cfg', mcuName: 'host_mcu', isPrimary: false }),
        makeHwNode('toolhead', { hardwareType: 'toolhead', configFile: 'toolhead_board.cfg', mcuName: 'ebbtool', isPrimary: false }),
      ],
      edges: [makeEdge('comm1', 'sbc', 'toolhead')],   // drawn as usb
    });

    // The toolhead's MCU now says canbus_uuid: syncing ITS file must
    // refresh the drawn edge's commType usb -> canbus.
    useGraphStore.getState().syncGraphWithConfig('toolhead_board.cfg');
    expect((useGraphStore.getState().edges.find((e) => e.id === 'comm1')!.data as Record<string, unknown>).commType).toBe('canbus');
  });

  // Product-bug pin (audit follow-up): step 5 resolved "the printer.cfg
  // node" as the FIRST hardware node whose configFile === 'printer.cfg'.
  // printer.cfg hosts BOTH the primary mainboard [mcu] and the SBC
  // host_mcu, and graphBuilder inserts the SBC first — so the lookup
  // asked "does an include edge reach the SBC?", which never exists
  // (step 4 correctly attaches include edges to the PRIMARY node), and
  // every genuinely included off-file board was mis-flagged not-included
  // (dashed grey) for the rest of the editing session.
  it('sync clears isNotIncluded for boards included by printer.cfg even though the SBC also owns printer.cfg (step 5 SBC-shadowing)', () => {
    const cfg = (filename: string, includes: string[], mcus: Record<string, Array<[string, string]>>) => ({
      filename,
      sections: [
        ...includes.map((inc, i) => ({ section_type: 'include', section_name: inc, full_header: `include ${inc}`, line_number: i, params: [], header_comments: [], trailing_comments: [], is_commented_out: false })),
        ...Object.entries(mcus).map(([name, params], i) => ({
          section_type: 'mcu', section_name: name,
          full_header: name === 'mainboard' ? 'mcu mainboard' : name === 'host_mcu' ? 'mcu host_mcu' : `mcu ${name}`,
          line_number: 100 + i,
          params: params.map(([k, v]) => ({ key: k, value: v, is_commented_out: false, comment: '', separator: ':' })),
          header_comments: [], trailing_comments: [], is_commented_out: false,
        })),
      ],
      includes, header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('printer.cfg', cfg('printer.cfg', ['toolhead_board.cfg'], { mainboard: [], host_mcu: [] }));
    useConfigStore.getState().setConfigFile('toolhead_board.cfg', cfg('toolhead_board.cfg', [], { ebbtool: [['canbus_uuid', 'aabbccddeeff']] }));
    useConfigStore.getState().setConfigFile('orphan_board.cfg', cfg('orphan_board.cfg', [], { stray: [] }));
    useGraphStore.setState({
      nodes: [
        // SBC FIRST — graphBuilder insertion order; it used to win the lookup.
        makeHwNode('sbc', { hardwareType: 'sbc', configFile: 'printer.cfg', mcuName: 'host_mcu', isPrimary: false }),
        makeHwNode('mainboard', { hardwareType: 'mainboard', configFile: 'printer.cfg', mcuName: 'mainboard', isPrimary: true }),
        makeHwNode('toolhead', { hardwareType: 'toolhead', configFile: 'toolhead_board.cfg', mcuName: 'ebbtool', isPrimary: false }),
        makeHwNode('orphan', { hardwareType: 'toolhead', configFile: 'orphan_board.cfg', mcuName: 'stray', isPrimary: false }),
      ],
      edges: [
        // Step 4's canonical include shape: board -> primary (mainboard).
        { id: 'inc1', source: 'toolhead', target: 'mainboard', data: { edgeType: 'configuration' }, type: 'configuration' } as AppEdge,
        { id: 'commTool', source: 'sbc', target: 'toolhead', data: { edgeType: 'communication', commType: 'canbus', isNotIncluded: true }, type: 'communication' } as AppEdge,
        { id: 'commOrphan', source: 'sbc', target: 'orphan', data: { edgeType: 'communication', commType: 'usb', isNotIncluded: false }, type: 'communication' } as AppEdge,
      ],
    });

    useGraphStore.getState().syncGraphWithConfig('printer.cfg');

    const flag = (id: string) =>
      (useGraphStore.getState().edges.find((e) => e.id === id)!.data as Record<string, unknown>).isNotIncluded;
    // toolhead_board.cfg is a direct include of printer.cfg — the same law
    // graphBuilder's build-time isIncluded() applies. Must read as included.
    expect(flag('commTool')).toBe(false);
    // CONTROL: orphan_board.cfg is NOT included by printer.cfg — the flag
    // must flip false -> true, so the fix cannot be "never flag anything".
    expect(flag('commOrphan')).toBe(true);
  });

  it('sync still finds the primary when printer.cfg names its [mcu] (isPrimary flag absent — SBC-never-wins fallback)', () => {
    // graphBuilder flags isPrimary ONLY for an unnamed [mcu]
    // (graphBuilder.ts: `mcu.hwType === 'mainboard' && !mcu.name`), so a
    // project with [mcu mainboard] carries NO primary flag. The old
    // position-0 fallback landed on the insertion-first SBC — same
    // shadowing result through a different door. Resolution order must
    // be: isPrimary -> first NON-SBC candidate -> position.
    const cfg = (filename: string, includes: string[], mcus: Record<string, Array<[string, string]>>) => ({
      filename,
      sections: [
        ...includes.map((inc, i) => ({ section_type: 'include', section_name: inc, full_header: `include ${inc}`, line_number: i, params: [], header_comments: [], trailing_comments: [], is_commented_out: false })),
        ...Object.entries(mcus).map(([name, params], i) => ({
          section_type: 'mcu', section_name: name, full_header: `mcu ${name}`,
          line_number: 100 + i,
          params: params.map(([k, v]) => ({ key: k, value: v, is_commented_out: false, comment: '', separator: ':' })),
          header_comments: [], trailing_comments: [], is_commented_out: false,
        })),
      ],
      includes, header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('printer.cfg', cfg('printer.cfg', ['toolhead_board.cfg'], { mainboard: [], host_mcu: [] }));
    useConfigStore.getState().setConfigFile('toolhead_board.cfg', cfg('toolhead_board.cfg', [], { ebbtool: [['canbus_uuid', 'aabbccddeeff']] }));
    useGraphStore.setState({
      nodes: [
        makeHwNode('sbc', { hardwareType: 'sbc', configFile: 'printer.cfg', mcuName: 'host_mcu', isPrimary: false }),
        // NAMED mcu, isPrimary NOT SET — the builder-realistic named-[mcu] shape.
        makeHwNode('mainboard', { hardwareType: 'mainboard', configFile: 'printer.cfg', mcuName: 'mainboard' }),
        makeHwNode('toolhead', { hardwareType: 'toolhead', configFile: 'toolhead_board.cfg', mcuName: 'ebbtool', isPrimary: false }),
      ],
      edges: [
        { id: 'inc1', source: 'toolhead', target: 'mainboard', data: { edgeType: 'configuration' }, type: 'configuration' } as AppEdge,
        { id: 'commTool', source: 'sbc', target: 'toolhead', data: { edgeType: 'communication', commType: 'canbus', isNotIncluded: true }, type: 'communication' } as AppEdge,
      ],
    });

    useGraphStore.getState().syncGraphWithConfig('printer.cfg');
    expect((useGraphStore.getState().edges.find((e) => e.id === 'commTool')!.data as Record<string, unknown>).isNotIncluded).toBe(false);
    // And no phantom configuration edge touching the SBC: a positional
    // fallback in step 4 would ADD toolhead->sbc (isPairEdge only dedupes
    // the mainboard pair), and step 5 would then "see" that edge — the
    // two mutations self-heal each other, so this shape must assert BOTH
    // the flag AND the edge set (mutation-verified: either fallback alone
    // reddens one leg).
    expect(
      useGraphStore.getState().edges.filter(
        (e) => (e.data as Record<string, unknown>)?.edgeType === 'configuration' &&
               (e.source === 'sbc' || e.target === 'sbc'),
      ),
    ).toEqual([]);
  });

  it('graphStore never resolves the printer.cfg node by configFile identity (SBC-shadowing pattern lock)', () => {
    // Both step-4 (phantom include edges) and step-5 (mis-flagged comm
    // edges) bugs came from the SAME lookup idiom: resolving "the
    // printer.cfg node" as a node-PROPERTY identity test,
    // `n.data...configFile === 'printer.cfg'`, which loses the tie to
    // whichever node (the SBC) sits first. The law: filter candidate
    // nodes by file, then PREFER isPrimary (then non-SBC — the builder
    // only flags unnamed [mcu]). The identity form must not come back to
    // production source. SCOPE NOTE: the scan set must follow the code if
    // sync logic is ever extracted to a helper file. This lock is
    // defense-in-depth; the behavior pins above are the primary guard.
    const src = readFileSync(new URL('../graphStore.ts', import.meta.url), 'utf8');
    const pattern =
      /\.configFile\s*(?:===?|!==?)\s*['"`]printer\.cfg['"`]|\.configFile\s*\??\.\s*(?:endsWith|includes)\(\s*['"`]printer\.cfg['"`]/;
    expect(pattern.test(src)).toBe(false);
    // Self-test the detector: catches the forbidden shapes — ===, == typo,
    // endsWith, backticks (all the same order-losing identity lookup).
    expect(pattern.test(
      "nodes.find((n) => (n.data as Record<string, unknown>).configFile === 'printer.cfg')",
    )).toBe(true);
    expect(pattern.test("nodes.find((n) => n.data.configFile == 'printer.cfg')")).toBe(true);
    expect(pattern.test('nodes.find((n) => n.data.configFile?.endsWith("printer.cfg"))')).toBe(true);
    expect(pattern.test('nodes.find((n) => n.data.configFile === `printer.cfg`)')).toBe(true);
    // …and must NOT catch the legitimate bare-variable comparisons
    // (a destructured value, or a board's OWN file fact — never a node
    // identity lookup). A variable-laundered lookup (`const cf =
    // n.data.configFile; cf === …`) bypasses this regex by design —
    // only the behavior pins catch it.
    expect(pattern.test(
      "const srcIsPrimary = Boolean(d.isPrimary) || srcFile === 'printer.cfg'",
    )).toBe(false);
    expect(pattern.test(
      "if (hwConfigFile === 'printer.cfg') { isNotIncluded = false }",
    )).toBe(false);
    expect(pattern.test(
      "return nodeFile.replace(/^.*[\\\\/]/, '') === 'printer.cfg'",
    )).toBe(false);
  });

describe('syncGraphWithConfig line-shift law (groups survive text edits)', () => {
  // Product-bug pin (user-reported): a section node's identity is
  // header#line-number. Deleting a section from the text (or a graph delete
  // followed by the text view's export+re-parse) shifts every section below
  // it upward — with pure line-identity matching the sync reads the shifted
  // sections as "removed" + "added": group nodes lose ALL children and are
  // deleted, and the sections are re-added as individual nodes. The whole
  // expanded mainboard ungroups itself. A moved section is the SAME section;
  // the sync must renumber the node, not delete+re-add it.

  function sec(sectionType: string, sectionName: string, lineNumber: number): ConfigSection {
    return {
      section_type: sectionType,
      section_name: sectionName,
      full_header: sectionName ? `${sectionType} ${sectionName}` : sectionType,
      line_number: lineNumber,
      params:
        sectionType === 'gcode_macro'
          ? [{ key: 'gcode', value: `M111 A${sectionName}`, is_commented_out: false, comment: '', separator: ':' }]
          : [{ key: 'x', value: '1', is_commented_out: false, comment: '', separator: ':' }],
      header_comments: [], trailing_comments: [], is_commented_out: false,
    };
  }

  function cfgWith(sections: ConfigSection[]): ConfigFile {
    return { filename: 'printer.cfg', sections, includes: [], header_comments: [], raw_text: '' };
  }

  // Graph as buildProjectGraph would have drawn it from PRE-EDIT text:
  // printer + force_move cards, a 3-macro group, under the primary board.
  function builderShapedNodes(preLines: Record<string, number>): AppNode[] {
    const macroChildren = ['ALPHA', 'BETA', 'GAMMA'].map((name) => ({
      sectionType: 'gcode_macro',
      label: `gcode_macro: ${name}`,
      sectionHeader: `gcode_macro ${name}`,
      sectionLineNumber: preLines[name],
      isFeature: true,
      isSuppressed: false,
      params: [{ key: 'gcode', value: `M111 A${name}` }],
      configFile: 'printer.cfg',
    }));
    return [
      makeHwNode('mainboard', { isPrimary: true }),
      {
        id: 'feat-exclude', type: 'feature', parentId: 'mainboard', position: { x: 12, y: 0 },
        data: {
          label: 'Exclude Object', sectionType: 'exclude_object', sectionHeader: 'exclude_object',
          sectionLineNumber: preLines.exclude_object, componentGroup: 'gcode',
          section: sec('exclude_object', '', preLines.exclude_object),
          parentId: 'mainboard', configFile: 'printer.cfg', hasErrors: false,
        },
      },
      {
        id: 'sub-printer', type: 'subComponent', parentId: 'mainboard', position: { x: 208, y: 0 },
        data: {
          label: 'Printer', sectionType: 'printer', sectionHeader: 'printer',
          sectionLineNumber: preLines.printer, componentGroup: 'other',
          section: sec('printer', '', preLines.printer),
          parentHardwareId: 'mainboard', configFile: 'printer.cfg', hasErrors: false,
        },
      },
      {
        id: 'feat-force-move', type: 'feature', parentId: 'mainboard', position: { x: 12, y: 0 },
        data: {
          label: 'Force Move', sectionType: 'force_move', sectionHeader: 'force_move',
          sectionLineNumber: preLines.force_move, componentGroup: 'gcode',
          section: sec('force_move', '', preLines.force_move),
          parentId: 'mainboard', configFile: 'printer.cfg', hasErrors: false,
        },
      },
      {
        id: 'grp-macros', type: 'group', parentId: 'mainboard', position: { x: 12, y: 40 },
        data: {
          label: 'G-Code Macros', componentGroup: 'gcode_macro', isFeature: true,
          children: macroChildren, configFile: 'printer.cfg', hasErrors: false,
        },
      },
    ] as unknown as AppNode[];
  }

  const PRE_LINES = { exclude_object: 4, printer: 10, force_move: 20, ALPHA: 30, BETA: 40, GAMMA: 50 };

  function preEditSections(): ConfigSection[] {
    return [
      sec('exclude_object', '', PRE_LINES.exclude_object),
      sec('printer', '', PRE_LINES.printer),
      sec('force_move', '', PRE_LINES.force_move),
      sec('gcode_macro', 'ALPHA', PRE_LINES.ALPHA),
      sec('gcode_macro', 'BETA', PRE_LINES.BETA),
      sec('gcode_macro', 'GAMMA', PRE_LINES.GAMMA),
    ];
  }

  function setup(preSections: ConfigSection[] = preEditSections()): void {
    useConfigStore.getState().setConfigFile('printer.cfg', cfgWith(preSections));
    useGraphStore.setState({ nodes: builderShapedNodes(PRE_LINES), edges: [] });
  }

  it('keeps the macro group and renumbers shifted nodes after [exclude_object] is deleted from the text', () => {
    setup();
    // Delete [exclude_object] (3 lines) in the text view: the debounced parse
    // returns the model below — every section shifted -3.
    const shifted = preEditSections().slice(1).map((s) => ({ ...s, line_number: s.line_number - 3 }));
    useConfigStore.getState().setConfigFile('printer.cfg', cfgWith(shifted));

    useGraphStore.getState().syncGraphWithConfig('printer.cfg');

    const nodes = useGraphStore.getState().nodes;
    const group = nodes.find((n) => n.id === 'grp-macros');
    expect(group).toBeDefined();
    expect(group!.type).toBe('group');
    const children = (group!.data as Record<string, unknown>).children as Array<Record<string, unknown>>;
    expect(children.map((c) => c.sectionLineNumber)).toEqual([27, 37, 47]);
    // Kept cards keep their identity (no delete+re-add churn) and land on the
    // NEW line numbers.
    const fm = nodes.find((n) => n.id === 'feat-force-move');
    expect(fm).toBeDefined();
    expect((fm!.data as Record<string, unknown>).sectionLineNumber).toBe(17);
    expect((nodes.find((n) => n.id === 'sub-printer')!.data as Record<string, unknown>).sectionLineNumber).toBe(7);
    // No duplicate cards: each section is represented exactly once, total = 4.
    expect(nodes).toHaveLength(4);
    expect(nodes.filter((n) => (n.data as Record<string, unknown>).sectionHeader === 'gcode_macro ALPHA')).toHaveLength(0);
    expect(nodes.some((n) => (n.data as Record<string, unknown>).sectionHeader === 'exclude_object')).toBe(false);
  });

  it('a group member that is REALLY deleted drops from the group; the rest renumber, nothing is re-added', () => {
    setup();
    const shifted = preEditSections().slice(1).filter((s) => s.section_name !== 'ALPHA').map((s) => ({ ...s, line_number: s.line_number - 3 }));
    useConfigStore.getState().setConfigFile('printer.cfg', cfgWith(shifted));

    useGraphStore.getState().syncGraphWithConfig('printer.cfg');

    const nodes = useGraphStore.getState().nodes;
    const group = nodes.find((n) => n.id === 'grp-macros');
    expect(group).toBeDefined();
    const children = (group!.data as Record<string, unknown>).children as Array<Record<string, unknown>>;
    expect(children.map((c) => c.sectionHeader)).toEqual(['gcode_macro BETA', 'gcode_macro GAMMA']);
    expect(children.map((c) => c.sectionLineNumber)).toEqual([37, 47]);
    // ALPHA must NOT come back as a stray individual node.
    expect(nodes).toHaveLength(4);
    expect(nodes.filter((n) => n.type === 'feature')).toHaveLength(1);
  });

  it('a standalone section really deleted is removed, not resurrected by the header fallback', () => {
    setup();
    const shifted = preEditSections().filter((s) => s.section_type !== 'force_move').map((s) => ({ ...s, line_number: s.line_number - 2 }));
    useConfigStore.getState().setConfigFile('printer.cfg', cfgWith(shifted));

    useGraphStore.getState().syncGraphWithConfig('printer.cfg');

    const nodes = useGraphStore.getState().nodes;
    expect(nodes.find((n) => n.id === 'feat-force-move')).toBeUndefined();
    expect(nodes.filter((n) => (n.data as Record<string, unknown>).sectionHeader === 'force_move')).toHaveLength(0);
    const exclude = nodes.find((n) => n.id === 'feat-exclude');
    expect(exclude).toBeDefined();
    expect((exclude!.data as Record<string, unknown>).sectionLineNumber).toBe(2);
    const group = nodes.find((n) => n.id === 'grp-macros');
    expect(group).toBeDefined();
    const children = (group!.data as Record<string, unknown>).children as Array<Record<string, unknown>>;
    expect(children.map((c) => c.sectionLineNumber)).toEqual([28, 38, 48]);
    expect(nodes).toHaveLength(4);
  });

  it('sync with an unshifted model is a no-op on node identity (no renumber churn)', () => {
    setup();
    useGraphStore.getState().syncGraphWithConfig('printer.cfg');
    const nodes = useGraphStore.getState().nodes;
    expect(nodes).toHaveLength(5);
    expect(nodes.find((n) => n.id === 'feat-force-move')).toBeDefined();
    expect((nodes.find((n) => n.id === 'feat-force-move')!.data as Record<string, unknown>).sectionLineNumber).toBe(20);
    expect((nodes.find((n) => n.id === 'sub-printer')!.data as Record<string, unknown>).sectionLineNumber).toBe(10);
  });

  it('a new section in shifted text still adds one card and keeps the group intact', () => {
    setup();
    const shifted = preEditSections().slice(1).map((s) => ({ ...s, line_number: s.line_number - 3 }));
    const respond = sec('respond', '', 12);
    shifted.splice(1, 0, respond);
    useConfigStore.getState().setConfigFile('printer.cfg', cfgWith(shifted));

    useGraphStore.getState().syncGraphWithConfig('printer.cfg');

    const nodes = useGraphStore.getState().nodes;
    expect(nodes.find((n) => n.id === 'grp-macros')).toBeDefined();
    const added = nodes.filter((n) => (n.data as Record<string, unknown>).sectionHeader === 'respond');
    expect(added).toHaveLength(1);
    expect(added[0].type).toBe('feature');
    expect(added[0].parentId).toBe('mainboard');
    expect(nodes).toHaveLength(5);
  });
});

// #84: every node-deletion site must re-resolve a selection that pointed at a
// removed node — walk the PRE-removal parent chain to the first SURVIVING
// ancestor (rev-2: never reselect a node that died in the same cascade).
describe('node-deletion selection re-resolution (#84)', () => {
  function groupNode(id: string, parentId: string | undefined, childCount: number): AppNode {
    return {
      id,
      type: 'group',
      position: { x: CHILD_LEFT_X, y: CONTAINER_HEADER_HEIGHT },
      ...(parentId ? { parentId } : {}),
      data: {
        label: 'Fans', componentGroup: 'fan', isFeature: false, configFile: 'printer.cfg',
        children: Array.from({ length: childCount }, (_, i) => ({
          sectionType: 'fan', label: `fan${i + 1}`, sectionHeader: `fan${i + 1}`,
          sectionLineNumber: 1, isFeature: false, configFile: 'printer.cfg',
        })),
        hasErrors: false,
      },
    } as unknown as AppNode;
  }

  it('dissolving the selected group reassigns selection to the parent (#84)', () => {
    // seed hw parent + a 3-child group under it, select the GROUP, removeFromGroup twice
    const hw = makeHwNode('hw1', { configFile: 'printer.cfg' });
    useGraphStore.setState({ nodes: [hw, groupNode('g1', 'hw1', 3)], edges: [], selectedNodeId: 'g1' });

    // First removal only shrinks the group (2 children left) — the group node
    // survives, so its selection must stay untouched.
    useGraphStore.getState().removeFromGroup('g1', 0);
    expect(useGraphStore.getState().selectedNodeId).toBe('g1');

    // Second removal dissolves the group — selection walks to the parent.
    useGraphStore.getState().removeFromGroup('g1', 0);
    expect(useGraphStore.getState().nodes.find((n) => n.id === 'g1')).toBeUndefined();
    expect(useGraphStore.getState().selectedNodeId).toBe('hw1'); // was: dangling group id
  });

  it('dissolving a standalone selected group clears the selection', () => {
    // group with parentId=null → selectedNodeId === null
    useGraphStore.setState({ nodes: [groupNode('gSolo', undefined, 1)], edges: [], selectedNodeId: 'gSolo' });
    useGraphStore.getState().removeFromGroup('gSolo', 0);
    expect(useGraphStore.getState().nodes.find((n) => n.id === 'gSolo')).toBeUndefined();
    expect(useGraphStore.getState().selectedNodeId).toBeNull();
  });

  it('removeNode of a hardware node whose CHILD is selected never selects a deleted node (#84 rev-2)', () => {
    // select fan (direct child of hw1), removeNode('hw1') → fan AND hw1 are gone
    // → selectedNodeId === null (rev-1 snippet selected a deleted node — pin this)
    useGraphStore.setState({
      nodes: [makeHwNode('hw1'), makeChildNode('fan1', 'hw1', 'fan_generic _fan')],
      edges: [],
      selectedNodeId: 'fan1',
    });
    useGraphStore.getState().removeNode('hw1');
    const state = useGraphStore.getState();
    expect(state.nodes).toHaveLength(0);
    expect(state.selectedNodeId).toBeNull();

    // The closure must see through TWO levels: a grandchild under a removed
    // container died in the same cascade, so it is never a valid survivor even
    // though removeNode leaves its dangling body in the array.
    useGraphStore.setState({
      nodes: [
        makeHwNode('hw1'),
        groupNode('g1', 'hw1', 0),
        makeChildNode('gc1', 'g1', 'fan_generic _gc'),
      ],
      edges: [],
      selectedNodeId: 'gc1',
    });
    useGraphStore.getState().removeNode('hw1');
    expect(useGraphStore.getState().selectedNodeId).toBeNull();
  });

  it('Delete-key removal of the selected node re-resolves selection (#84 third site)', () => {
    // select child of hw1, onNodesChange([{id: childId, type: 'remove'}]) → selection = hw1 (surviving parent)
    useGraphStore.setState({
      nodes: [makeHwNode('hw1'), makeChildNode('fan1', 'hw1', 'fan_generic _fan')],
      edges: [],
      selectedNodeId: 'fan1',
    });
    useGraphStore.getState().onNodesChange([{ type: 'remove', id: 'fan1' }]);
    const state = useGraphStore.getState();
    expect(state.nodes.map((n) => n.id)).toEqual(['hw1']);
    expect(state.selectedNodeId).toBe('hw1');
  });

});

describe('graph history boundaries (#79)', () => {
  // #89: undoStack/redoStack are store state now, so the drain below is the
  // WHOLE reset — availability re-derives from the emptied stacks, no flag
  // write to forget.
  beforeEach(() => {
    useGraphStore.setState({ undoStack: [], redoStack: [] });
  });

  it('buildProjectGraph does not arm undo (#79)', () => {
    buildProjectGraph(
      {
        'printer.cfg': {
          filename: 'printer.cfg',
          sections: [
            { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
          ],
          includes: [],
          header_comments: [],
          raw_text: '',
        },
      },
      useGraphStore.getState(),
      {},
    );
    // #89: the recording law is asserted on the stack itself (truth), and the
    // toolbar flag is just its derivation.
    expect(useGraphStore.getState().undoStack).toHaveLength(0);
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);
  });

  it('arrangeStructurally is the non-recording builder arrange (#89)', () => {
    useGraphStore.getState().clearGraph();
    useGraphStore.getState().addNode(makeHwNode('hw1'));
    const undoStackBefore = useGraphStore.getState().undoStack;
    useGraphStore.getState().arrangeStructurally();
    expect(useGraphStore.getState().undoStack).toBe(undoStackBefore);
    expect(useGraphStore.getState().nodes[0].position.x).toBeGreaterThan(0);
  });

  it('toolbar autoArrange still arms undo (pin)', () => {
    useGraphStore.getState().autoArrange();
    expect(selectCanUndo(useGraphStore.getState())).toBe(true);
  });

  it('clearGraph resets history (rebuild = new baseline, #79)', () => {
    useGraphStore.getState().setNodes([makeHwNode('hw1')]);
    useGraphStore.getState().pushHistory();
    expect(selectCanUndo(useGraphStore.getState())).toBe(true);
    useGraphStore.getState().clearGraph();
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);
    expect(selectCanRedo(useGraphStore.getState())).toBe(false);
    // undo() across the rebuild boundary is a no-op: the graph stays empty.
    useGraphStore.getState().undo();
    expect(useGraphStore.getState().nodes).toHaveLength(0);
  });

  it('reparentNode no-op guards do not arm undo (#79)', () => {
    useGraphStore.getState().setNodes([makeHwNode('hw1')]);
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);
    // guard 1 — node not found
    useGraphStore.getState().reparentNode('ghost', 'hw1');
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);
    // guard 2 — same parent (a zero-effect drag-in-place / snap-back drop)
    useGraphStore.getState().reparentNode('hw1', null);
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);
  });
});

// #85: reparentNode must move each section FROM THE FILE THE CHILD CARD ACTUALLY LIVES
// IN (its own configFile), never from the hardware parent's file — and node data may be
// stamped ONLY for sections that actually moved (a card stamped into a file it was never
// written to is a silent divergence waiting to corrupt the next save).
describe('reparentNode across include files (#85)', () => {
  function section(overrides: Partial<ConfigSection> = {}): ConfigSection {
    return {
      section_type: 'fan_generic', section_name: '', full_header: 'fan',
      line_number: 1, params: [], header_comments: [], trailing_comments: [],
      is_commented_out: false,
      ...overrides,
    };
  }

  function cfgFile(filename: string, sections: ConfigSection[] = []): ConfigFile {
    return { filename, sections, includes: [], header_comments: [], raw_text: '' };
  }

  function pinParam(value: string) {
    return { key: 'pin', value, is_commented_out: false, comment: '', separator: ':' };
  }

  const sectionIn = (file: string, header: string) =>
    useConfigStore.getState().configFiles[file]?.sections.some((s) => s.full_header === header) ?? false;

  const groupChildren = (groupId: string) =>
    (useGraphStore.getState().nodes.find((n) => n.id === groupId)!.data as Record<string, unknown>)
      .children as Array<Record<string, unknown>>;

  beforeEach(() => {
    // printer.cfg hosts two fans, aux_fan.cfg hosts one (its card carries
    // configFile 'aux_fan.cfg'), EBB.cfg is the empty destination board file.
    useConfigStore.getState().setConfigFile('printer.cfg', cfgFile('printer.cfg', [
      section({ section_name: '_power_off', full_header: 'fan_generic _power_off', line_number: 313, params: [pinParam('main:PF12')] }),
      section({ section_name: '_filter_fan', full_header: 'fan_generic _filter_fan', line_number: 331, params: [pinParam('main:PF13')] }),
    ]));
    useConfigStore.getState().setConfigFile('aux_fan.cfg', cfgFile('aux_fan.cfg', [
      section({ section_name: 'Aux_Fan', full_header: 'fan_generic Aux_Fan', line_number: 1, params: [pinParam('main:PA5')] }),
    ]));
    useConfigStore.getState().setConfigFile('EBB.cfg', cfgFile('EBB.cfg', []));
    useGraphStore.setState({
      nodes: [
        makeHwNode('hw-main', { configFile: 'printer.cfg', mcuName: 'main' }),
        makeHwNode('hw-tool', { configFile: 'EBB.cfg', mcuName: 'tool', hardwareType: 'expander' }),
        {
          id: 'fans', type: 'group', position: { x: CHILD_LEFT_X, y: 150 }, parentId: 'hw-main',
          data: {
            label: 'Fans', componentGroup: 'fan', isFeature: false, configFile: 'printer.cfg',
            children: [
              { sectionType: 'fan_generic', label: '_power_off', sectionHeader: 'fan_generic _power_off', sectionLineNumber: 313, isFeature: false, configFile: 'printer.cfg', params: [] },
              { sectionType: 'fan_generic', label: '_filter_fan', sectionHeader: 'fan_generic _filter_fan', sectionLineNumber: 331, isFeature: false, configFile: 'printer.cfg', params: [] },
              { sectionType: 'fan_generic', label: 'Aux_Fan', sectionHeader: 'fan_generic Aux_Fan', sectionLineNumber: 1, isFeature: false, configFile: 'aux_fan.cfg', params: [] },
            ],
            hasErrors: false,
          },
        } as unknown as AppNode,
      ],
      edges: [],
    });
  });

  it('drags ALL children across files, including aux_fan.cfg sections', () => {
    useGraphStore.getState().reparentNode('fans', 'hw-tool', { x: 400, y: 400 });

    expect(sectionIn('aux_fan.cfg', 'fan_generic Aux_Fan')).toBe(false);
    expect(sectionIn('EBB.cfg', 'fan_generic Aux_Fan')).toBe(true);
    expect(sectionIn('printer.cfg', 'fan_generic _power_off')).toBe(false);
    expect(sectionIn('printer.cfg', 'fan_generic _filter_fan')).toBe(false);
    expect(sectionIn('EBB.cfg', 'fan_generic _power_off')).toBe(true);
    expect(sectionIn('EBB.cfg', 'fan_generic _filter_fan')).toBe(true);

    const children = groupChildren('fans');
    expect(children.every((c) => c.configFile === 'EBB.cfg' && c.sectionLineNumber === 0)).toBe(true);
    // rev-2 F03: a MOVED child's card params come from the destination file's rewritten
    // copy (toolhead MCU prefix), not from the stale aux-file pins.
    const aux = children.find((c) => c.sectionHeader === 'fan_generic Aux_Fan')!;
    expect(((aux.params ?? []) as Array<{ key: string; value: string }>).map((p) => ({ key: p.key, value: p.value })))
      .toEqual([{ key: 'pin', value: 'tool:PA5' }]);
  });

  it('duplicate → drag → delete leaves no orphan clone', () => {
    useGraphStore.getState().duplicateNode('fans');
    const clone = useGraphStore.getState().nodes.find((n) => n.type === 'group' && n.id !== 'fans')!;
    const cloneChildren = (clone.data as Record<string, unknown>).children as Array<Record<string, unknown>>;
    const cloneHeaders = cloneChildren.map((c) => c.sectionHeader as string);
    expect(cloneHeaders).toHaveLength(3);
    // The aux clone was written to aux_fan.cfg by the clone law (child-file-wins).
    expect(cloneHeaders.some((h) => sectionIn('aux_fan.cfg', h))).toBe(true);

    useGraphStore.getState().reparentNode(clone.id, 'hw-tool', { x: 400, y: 400 });
    expect(cloneHeaders.every((h) => sectionIn('EBB.cfg', h))).toBe(true);

    useGraphStore.getState().removeNode(clone.id);
    for (const header of cloneHeaders) {
      const stranded = Object.values(useConfigStore.getState().configFiles)
        .some((cf) => cf.sections.some((s) => s.full_header === header));
      expect(stranded).toBe(false);
    }
    // The originals never moved.
    expect(sectionIn('printer.cfg', 'fan_generic _power_off')).toBe(true);
    expect(sectionIn('printer.cfg', 'fan_generic _filter_fan')).toBe(true);
    expect(sectionIn('aux_fan.cfg', 'fan_generic Aux_Fan')).toBe(true);
  });

  it('a section that misses its source keeps its TRUE file+line and warns (no silent divergence)', () => {
    // The section vanishes from aux_fan.cfg "behind the store's back" (external text edit).
    useConfigStore.getState().removeSection('aux_fan.cfg', 'fan_generic Aux_Fan', 1);
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});

    useGraphStore.getState().reparentNode('fans', 'hw-tool', { x: 400, y: 400 });

    const aux = groupChildren('fans').find((c) => c.sectionHeader === 'fan_generic Aux_Fan')!;
    expect(aux.configFile).toBe('aux_fan.cfg');
    expect(aux.sectionLineNumber).toBe(1);
    // Untouched files are NOT swept: the file the miss happened in stays as it was.
    expect(useConfigStore.getState().configFiles['aux_fan.cfg']).toBeDefined();
    // The siblings that WERE found still move.
    expect(sectionIn('EBB.cfg', 'fan_generic _power_off')).toBe(true);
    expect(sectionIn('EBB.cfg', 'fan_generic _filter_fan')).toBe(true);
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('fan_generic Aux_Fan'));
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('aux_fan.cfg'));
    warn.mockRestore();
  });

  it('emptied secondary file gets the same emptiness/reference check as oldConfigFile', () => {
    useGraphStore.setState({
      nodes: [
        ...useGraphStore.getState().nodes.filter((n) => n.id !== 'fans'),
        {
          id: 'solo', type: 'group', position: { x: CHILD_LEFT_X, y: 300 }, parentId: 'hw-main',
          data: {
            label: 'Aux', componentGroup: 'fan', isFeature: false, configFile: 'printer.cfg',
            children: [
              { sectionType: 'fan_generic', label: 'Aux_Fan', sectionHeader: 'fan_generic Aux_Fan', sectionLineNumber: 1, isFeature: false, configFile: 'aux_fan.cfg', params: [] },
            ],
            hasErrors: false,
          },
        } as unknown as AppNode,
      ],
    });

    useGraphStore.getState().reparentNode('solo', 'hw-tool', { x: 400, y: 400 });

    expect(sectionIn('EBB.cfg', 'fan_generic Aux_Fan')).toBe(true);
    // aux_fan.cfg is now empty and no hardware node references it → same cleanup law.
    expect(useConfigStore.getState().configFiles['aux_fan.cfg']).toBeUndefined();
  });
});

// #75: configuration links re-home the included file; self-connect rejected.
describe('graphStore configuration re-home + self-connect (#75)', () => {
  it('connecting an already-included node to a new holder comments the OLD include and re-homes (#75)', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'include', section_name: 'toolhead.cfg', full_header: 'include toolhead.cfg', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'printer', section_name: '', full_header: 'printer', line_number: 3, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: ['toolhead.cfg'], header_comments: [],
      raw_text: '[include toolhead.cfg]\n[mcu]\n[printer]\n',
    });
    useConfigStore.getState().setConfigFile('toolhead.cfg', {
      filename: 'toolhead.cfg',
      sections: [{ section_type: 'mcu', section_name: 'toolhead', full_header: 'mcu toolhead', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '[mcu toolhead]\n',
    });
    useConfigStore.getState().setConfigFile('secondary.cfg', {
      filename: 'secondary.cfg',
      sections: [{ section_type: 'mcu', section_name: 'secondary', full_header: 'mcu secondary', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '[mcu secondary]\n',
    });
    useConfigStore.getState().markClean();
    useGraphStore.setState({
      nodes: [
        makeHwNode('sbc', { configFile: 'printer.cfg', hardwareType: 'sbc', mcuName: 'host_mcu' }),
        makeHwNode('mainboard', { configFile: 'printer.cfg' }),
        makeHwNode('toolhead', { configFile: 'toolhead.cfg', hardwareType: 'toolhead' }),
        makeHwNode('secondary', { configFile: 'secondary.cfg', hardwareType: 'toolhead' }),
      ],
      edges: [], selectedNodeId: null,
    });
    // Pre-existing configuration edge toolhead -> mainboard (builder-made, no history).
    useGraphStore.getState().addConfigurationEdge('toolhead', 'mainboard', 'toolhead');
    useGraphStore.setState({ undoStack: [], redoStack: [] });

    useGraphStore.getState().onConnect({ source: 'toolhead', target: 'secondary', sourceHandle: null, targetHandle: null });

    const printerCfg = useConfigStore.getState().configFiles['printer.cfg'];
    expect(printerCfg.sections[0].is_commented_out).toBe(true);
    expect(printerCfg.includes).toEqual([]);
    const secondaryCfg = useConfigStore.getState().configFiles['secondary.cfg'];
    expect(secondaryCfg.sections.some((s) => s.section_type === 'include' && s.section_name === 'toolhead.cfg' && !s.is_commented_out)).toBe(true);
    // Exactly ONE configuration edge touching toolhead, and the old one is gone.
    const touching = useGraphStore.getState().edges.filter((e) =>
      (e.data as Record<string, unknown>)?.edgeType === 'configuration' &&
      (e.source === 'toolhead' || e.target === 'toolhead'));
    expect(touching).toHaveLength(1);
    expect(touching[0].source).toBe('toolhead');
    expect(touching[0].target).toBe('secondary');
    expect(useGraphStore.getState().edges.some((e) =>
      (e.source === 'toolhead' && e.target === 'mainboard') ||
      (e.source === 'mainboard' && e.target === 'toolhead'))).toBe(false);

    // Undo restores the printer.cfg include IN PLACE (re-activated, same order).
    useGraphStore.getState().undo();
    const undone = useConfigStore.getState().configFiles['printer.cfg'];
    expect(undone.sections[0].section_type).toBe('include');
    expect(undone.sections[0].is_commented_out).toBe(false);
  });

  it('self-connect is a no-op (no edge, no self-include, no history push)', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [{ section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '[mcu]\n',
    });
    useConfigStore.getState().markClean();
    useGraphStore.setState({ nodes: [makeHwNode('hw1')], edges: [], selectedNodeId: null });
    useGraphStore.setState({ undoStack: [], redoStack: [] });
    const edgesBefore = useGraphStore.getState().edges;

    useGraphStore.getState().onConnect({ source: 'hw1', target: 'hw1', sourceHandle: null, targetHandle: null });

    expect(useGraphStore.getState().edges).toBe(edgesBefore);
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    expect(cf.includes).toEqual([]);
    expect(cf.sections.some((s) => s.section_type === 'include')).toBe(false);
    expect(useGraphStore.getState().undoStack).toHaveLength(0);
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);
  });

  it('a trace line between TWO nodes that share one config file is a no-op (rev-2 F09)', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'mcu', section_name: 'board2', full_header: 'mcu board2', line_number: 3, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [], header_comments: [], raw_text: '[mcu]\n\n[mcu board2]\n',
    });
    useConfigStore.getState().markClean();
    useGraphStore.setState({
      nodes: [
        makeHwNode('board2', { configFile: 'printer.cfg', mcuName: 'board2' }),
        makeHwNode('main', { configFile: 'printer.cfg' }),
      ],
      edges: [], selectedNodeId: null,
    });
    useGraphStore.setState({ undoStack: [], redoStack: [] });
    const edgesBefore = useGraphStore.getState().edges;

    useGraphStore.getState().onConnect({ source: 'board2', target: 'main', sourceHandle: null, targetHandle: null });

    expect(useGraphStore.getState().edges).toBe(edgesBefore);
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    expect(cf.includes).toEqual([]);
    expect(cf.sections.some((s) => s.section_type === 'include')).toBe(false);
    expect(useGraphStore.getState().undoStack).toHaveLength(0);
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);

    // SBC pairs sharing printer.cfg still pass (comm branch, not config).
    useGraphStore.getState().addNode(makeHwNode('sbc', { configFile: 'printer.cfg', hardwareType: 'sbc', mcuName: 'host_mcu' }));
    useGraphStore.getState().onConnect({ source: 'sbc', target: 'main', sourceHandle: null, targetHandle: null });
    expect(useGraphStore.getState().edges).toHaveLength(1);
    expect((useGraphStore.getState().edges[0].data as Record<string, unknown>).edgeType).toBe('communication');
  });
});

// Round-1 review batch A: the direction law (included → holder ⇒ PRIMARY on
// the TARGET side) must hold after a re-point in EITHER draw direction, and a
// legacy holder→included edge left by pre-fix syncs must be retired by the
// mirror in either stored direction (T3 — the direction-blind branch).
describe('repoint direction law + legacy retire (A1/T3)', () => {
  function primaryPairFixture() {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'include', section_name: 'toolhead_board.cfg', full_header: 'include toolhead_board.cfg', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: ['toolhead_board.cfg'], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('toolhead_board.cfg', {
      filename: 'toolhead_board.cfg',
      sections: [{ section_type: 'mcu', section_name: 'toolhead', full_header: 'mcu toolhead', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('expander.cfg', {
      filename: 'expander.cfg',
      sections: [{ section_type: 'mcu', section_name: 'expander', full_header: 'mcu expander', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().markClean();
    useGraphStore.setState({
      nodes: [
        makeHwNode('mainboard', { configFile: 'printer.cfg', isPrimary: true }),
        makeHwNode('toolhead', { configFile: 'toolhead_board.cfg', hardwareType: 'toolhead' }),
        makeHwNode('expander', { configFile: 'expander.cfg', hardwareType: 'expander' }),
      ],
      edges: [],
    });
    return useGraphStore.getState().addConfigurationEdge('toolhead', 'mainboard', 'toolhead');
  }

  it('repointConfigEdge keeps the PRIMARY on the TARGET side in either draw (#A1)', () => {
    const edgeId = primaryPairFixture();

    // Drawn primary → secondary: the stored pair must FLIP so the primary ends
    // on the target (included → holder law — the builder/onConnect/sync law).
    useGraphStore.getState().repointConfigEdge(edgeId, 'mainboard', 'expander');
    let edge = useGraphStore.getState().edges.find((e) => e.id === edgeId)!;
    expect(edge.source).toBe('expander');
    expect(edge.target).toBe('mainboard');

    // Drawn secondary → primary keeps the same normalized pair.
    useGraphStore.getState().repointConfigEdge(edgeId, 'expander', 'mainboard');
    edge = useGraphStore.getState().edges.find((e) => e.id === edgeId)!;
    expect(edge.source).toBe('expander');
    expect(edge.target).toBe('mainboard');
  });

  it('sync retires a stale include edge in EITHER stored direction (#T3)', () => {
    for (const [source, target] of [['sub', 'mainboard'], ['mainboard', 'sub']] as const) {
      useConfigStore.getState().setConfigFile('printer.cfg', {
        filename: 'printer.cfg',
        sections: [
          // The include line is GONE (commented by the earlier delete):
          { section_type: 'include', section_name: 'sub.cfg', full_header: 'include sub.cfg', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: true },
          { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        ],
        includes: [], header_comments: [], raw_text: '',
      });
      useConfigStore.getState().setConfigFile('sub.cfg', {
        filename: 'sub.cfg',
        sections: [{ section_type: 'mcu', section_name: 'sub', full_header: 'mcu sub', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
        includes: [], header_comments: [], raw_text: '',
      });
      useGraphStore.setState({
        nodes: [
          makeHwNode('mainboard', { configFile: 'printer.cfg', isPrimary: true }),
          makeHwNode('sub', { configFile: 'sub.cfg', mcuName: 'sub' }),
        ],
        edges: [],
      });
      // Plant the edge — the second leg stores it holder→included, the
      // PRE-fix direction the ownership guard must still recognize.
      useGraphStore.getState().addConfigurationEdge(source, target, 'toolhead');
      useGraphStore.getState().syncGraphWithConfig('printer.cfg');
      expect(useGraphStore.getState().edges).toHaveLength(0);
    }
  });

  // R2-C: the #T3 legacy leg passes via the commented-twin clause. With the
  // include line HARD-DELETED (no commented twin), a legacy holder→included
  // edge must STILL retire from the holder's own sync — its declaration is
  // gone, and waiting for the other file's sync leaves a live stale edge.
  it('sync retires a legacy holder→included edge whose include line was DELETED (#R2C)', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: [], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('sub.cfg', {
      filename: 'sub.cfg',
      sections: [{ section_type: 'mcu', section_name: 'sub', full_header: 'mcu sub', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useGraphStore.setState({
      nodes: [
        makeHwNode('mainboard', { configFile: 'printer.cfg', isPrimary: true }),
        makeHwNode('sub', { configFile: 'sub.cfg', mcuName: 'sub' }),
      ],
      edges: [],
    });
    useGraphStore.getState().addConfigurationEdge('mainboard', 'sub', 'toolhead');
    useGraphStore.getState().syncGraphWithConfig('printer.cfg');
    expect(useGraphStore.getState().edges).toHaveLength(0);
  });
});

// A4: the reparent decision map must key by FILE, not bare sectionIdentity —
// two children with equal header+line in DIFFERENT files cannot shadow each
// other (graphSectionIdentity itself stays untouched).
describe('reparent decision map keys by file (A4)', () => {
  it('cross-file children with EQUAL identity each move their own section (#A4)', () => {
    const dup = { section_type: 'fan_generic', section_name: '_dup', full_header: 'fan_generic _dup', line_number: 7, params: [], header_comments: [], trailing_comments: [], is_commented_out: false };
    useConfigStore.getState().setConfigFile('printer.cfg', { filename: 'printer.cfg', sections: [{ ...dup }], includes: [], header_comments: [], raw_text: '' });
    useConfigStore.getState().setConfigFile('aux_fan.cfg', { filename: 'aux_fan.cfg', sections: [{ ...dup }], includes: [], header_comments: [], raw_text: '' });
    useConfigStore.getState().setConfigFile('EBB.cfg', { filename: 'EBB.cfg', sections: [], includes: [], header_comments: [], raw_text: '' });
    useGraphStore.setState({
      nodes: [
        makeHwNode('hw-main', { configFile: 'printer.cfg', mcuName: 'main' }),
        makeHwNode('hw-tool', { configFile: 'EBB.cfg', mcuName: 'tool', hardwareType: 'expander' }),
        {
          id: 'dupes', type: 'group', position: { x: CHILD_LEFT_X, y: 150 }, parentId: 'hw-main',
          data: {
            label: 'Dupes', componentGroup: 'fan', isFeature: false, configFile: 'printer.cfg',
            children: [
              { sectionType: 'fan_generic', label: 'dup-a', sectionHeader: 'fan_generic _dup', sectionLineNumber: 7, isFeature: false, configFile: 'printer.cfg', params: [] },
              { sectionType: 'fan_generic', label: 'dup-b', sectionHeader: 'fan_generic _dup', sectionLineNumber: 7, isFeature: false, configFile: 'aux_fan.cfg', params: [] },
            ],
            hasErrors: false,
          },
        } as unknown as AppNode,
      ],
      edges: [],
    });
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});

    useGraphStore.getState().reparentNode('dupes', 'hw-tool', { x: 400, y: 400 });

    const files = useConfigStore.getState().configFiles;
    expect(files['printer.cfg']?.sections.some((s) => s.full_header === 'fan_generic _dup') ?? false).toBe(false);
    expect(files['aux_fan.cfg']?.sections.some((s) => s.full_header === 'fan_generic _dup') ?? false).toBe(false);
    expect(files['EBB.cfg'].sections.filter((s) => s.full_header === 'fan_generic _dup')).toHaveLength(2);
    expect(warn).not.toHaveBeenCalled();
    warn.mockRestore();
  });
});

// A5: same law as reparentNode (#79) — no-op guards return BEFORE pushHistory.
describe('removeFromGroup history boundary (A5)', () => {
  beforeEach(() => {
    useGraphStore.setState({ undoStack: [], redoStack: [] });
  });

  it('no-op removeFromGroup calls never arm undo; a real removal does (#A5)', () => {
    const group: AppNode = {
      id: 'g1', type: 'group', position: { x: CHILD_LEFT_X, y: 150 }, parentId: 'hw1',
      data: {
        label: 'Fans', componentGroup: 'fan', isFeature: false, configFile: 'printer.cfg',
        children: [
          { sectionType: 'fan', label: 'fan', sectionHeader: 'fan', sectionLineNumber: 1, isFeature: false, configFile: 'printer.cfg' },
          { sectionType: 'fan', label: 'fan2', sectionHeader: 'fan_generic _f2', sectionLineNumber: 2, isFeature: false, configFile: 'printer.cfg' },
        ],
        hasErrors: false,
      },
    } as unknown as AppNode;
    useGraphStore.setState({ nodes: [makeHwNode('hw1'), group], edges: [] });

    useGraphStore.getState().removeFromGroup('ghost', 0); // unknown node
    useGraphStore.getState().removeFromGroup('hw1', 0);   // not a group
    useGraphStore.getState().removeFromGroup('g1', 5);   // index past the end
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);
    expect(useGraphStore.getState().undoStack).toHaveLength(0);

    useGraphStore.getState().removeFromGroup('g1', 0);   // the REAL removal
    expect(selectCanUndo(useGraphStore.getState())).toBe(true);
  });
});

// A6: selectedEdgeId must never dangle after the edge dies (clearGraph + the
// two edge-filter sites).
describe('selectedEdgeId lifecycle (A6)', () => {
  it('clearGraph clears nodes, edges AND the edge selection (#A6)', () => {
    useGraphStore.setState({
      nodes: [makeHwNode('n1'), makeHwNode('n2')],
      edges: [makeEdge('e1', 'n1', 'n2')],
      selectedEdgeId: 'e1',
    });
    useGraphStore.getState().clearGraph();
    expect(useGraphStore.getState().selectedEdgeId).toBeNull();
  });

  it('the edge-filter sites null a dangling selection on remove (#A6)', () => {
    // site 1 — onEdgesChange remove
    useGraphStore.setState({
      nodes: [makeHwNode('n1'), makeHwNode('n2')],
      edges: [makeEdge('e1', 'n1', 'n2')],
      selectedEdgeId: 'e1',
    });
    useGraphStore.getState().onEdgesChange([{ type: 'remove', id: 'e1' }]);
    expect(useGraphStore.getState().selectedEdgeId).toBeNull();

    // site 2 — removeNode cascade filters the selected edge away
    useGraphStore.setState({
      nodes: [makeHwNode('n1'), makeHwNode('n2')],
      edges: [makeEdge('e1', 'n1', 'n2')],
      selectedEdgeId: 'e1',
    });
    useGraphStore.getState().removeNode('n1');
    expect(useGraphStore.getState().selectedEdgeId).toBeNull();
  });
});

describe('onConnect primary leg + guard pins (T5, T12, T13)', () => {
  beforeEach(() => {
    useGraphStore.setState({ undoStack: [], redoStack: [] });
  });

  it('connecting the PRIMARY as source re-homes the include into printer.cfg (#T5)', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [{ section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '[mcu]\n',
    });
    useConfigStore.getState().setConfigFile('secondary.cfg', {
      filename: 'secondary.cfg',
      sections: [{ section_type: 'mcu', section_name: 'secondary', full_header: 'mcu secondary', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '[mcu secondary]\n',
    });
    useConfigStore.getState().markClean();
    useGraphStore.setState({
      nodes: [
        makeHwNode('mainboard', { configFile: 'printer.cfg', isPrimary: true }),
        makeHwNode('secondary', { configFile: 'secondary.cfg', hardwareType: 'expander' }),
      ],
      edges: [],
    });

    // Drawn primary → secondary (the swapPair=true leg).
    useGraphStore.getState().onConnect({ source: 'mainboard', target: 'secondary', sourceHandle: null, targetHandle: null });

    const edge = useGraphStore.getState().edges.find((e) => (e.data as Record<string, unknown>)?.edgeType === 'configuration')!;
    expect(edge.source).toBe('secondary');
    expect(edge.target).toBe('mainboard');
    // ONE FILE, ONE HOLDER: the include lands in the PRIMARY's file, never secondary.cfg.
    const printerCfg = useConfigStore.getState().configFiles['printer.cfg'];
    expect(printerCfg.includes).toEqual(['secondary.cfg']);
    expect(useConfigStore.getState().configFiles['secondary.cfg'].includes).toEqual([]);
  });

  it('the re-home scan comments EVERY spelling of one basename (#T12)', () => {
    useConfigStore.getState().setConfigFile('toolhead.cfg', {
      filename: 'toolhead.cfg',
      sections: [{ section_type: 'mcu', section_name: 'toolhead', full_header: 'mcu toolhead', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    const holderWith = (filename: string, pattern: string) => ({
      filename,
      sections: [{ section_type: 'include', section_name: pattern, full_header: `include ${pattern}`, line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: ['toolhead.cfg'], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('cfg/a.cfg', holderWith('cfg/a.cfg', 'toolhead.cfg') as never);
    useConfigStore.getState().setConfigFile('./cfg/a.cfg', holderWith('./cfg/a.cfg', 'cfg/toolhead.cfg') as never);
    useConfigStore.getState().setConfigFile('secondary.cfg', {
      filename: 'secondary.cfg',
      sections: [{ section_type: 'mcu', section_name: 'secondary', full_header: 'mcu secondary', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().markClean();
    useGraphStore.setState({
      nodes: [
        makeHwNode('toolhead', { configFile: 'toolhead.cfg', hardwareType: 'toolhead' }),
        makeHwNode('secondary', { configFile: 'secondary.cfg', hardwareType: 'expander' }),
      ],
      edges: [],
    });

    useGraphStore.getState().onConnect({ source: 'toolhead', target: 'secondary', sourceHandle: null, targetHandle: null });

    // Both spellings of the SAME file got commented — a string-keyed dedupe
    // would have let one active include survive (rev-2 F11).
    for (const key of ['cfg/a.cfg', './cfg/a.cfg']) {
      const cf = useConfigStore.getState().configFiles[key];
      expect(cf.sections.every((s) => s.section_type !== 'include' || s.is_commented_out)).toBe(true);
    }
    expect(useConfigStore.getState().configFiles['secondary.cfg'].includes).toEqual(['toolhead.cfg']);
  });

  it('an SBC self-connect is rejected by the same-node guard (#T13)', () => {
    // Single-SBC fixture: the F09 same-FILE guard CANNOT fire here (it skips
    // SBC pairs) — only the same-node guard stands between this drop and an
    // [include printer.cfg] self-write.
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [{ section_type: 'mcu', section_name: 'host_mcu', full_header: 'mcu host_mcu', line_number: 1, params: [{ key: 'serial', value: '/tmp/klipper_host_mcu', is_commented_out: false, comment: '', separator: ':' }], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().markClean();
    useGraphStore.setState({
      nodes: [makeHwNode('sbc', { configFile: 'printer.cfg', hardwareType: 'sbc', mcuName: 'host_mcu' })],
      edges: [],
    });
    const edgesBefore = useGraphStore.getState().edges;

    useGraphStore.getState().onConnect({ source: 'sbc', target: 'sbc', sourceHandle: null, targetHandle: null });

    expect(useGraphStore.getState().edges).toBe(edgesBefore);
    expect(useConfigStore.getState().configFiles['printer.cfg'].includes).toEqual([]);
    expect(useGraphStore.getState().undoStack).toHaveLength(0);
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);
  });
});

describe('reparent pin legs (T7, T10)', () => {
  it('same-file MCU change rewrites pins in the CHILD file, not the parent file (#T7)', () => {
    useConfigStore.getState().setConfigFile('printer.cfg', {
      filename: 'printer.cfg',
      sections: [{ section_type: 'fan_generic', section_name: '_own', full_header: 'fan_generic _own', line_number: 3, params: [{ key: 'pin', value: 'main:PF1', is_commented_out: false, comment: '', separator: ':' }], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('aux_fan.cfg', {
      filename: 'aux_fan.cfg',
      sections: [{ section_type: 'fan_generic', section_name: 'Aux_Fan', full_header: 'fan_generic Aux_Fan', line_number: 1, params: [{ key: 'pin', value: 'main:PA5', is_commented_out: false, comment: '', separator: ':' }], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useGraphStore.setState({
      nodes: [
        // SAME configFile, different MCU — the same-file MCU-change branch.
        makeHwNode('hw-main', { configFile: 'printer.cfg', mcuName: 'main' }),
        makeHwNode('hw-tool', { configFile: 'printer.cfg', mcuName: 'tool', hardwareType: 'expander' }),
        {
          id: 'auxgroup', type: 'group', position: { x: CHILD_LEFT_X, y: 150 }, parentId: 'hw-main',
          data: {
            label: 'Aux', componentGroup: 'fan', isFeature: false, configFile: 'printer.cfg',
            children: [
              { sectionType: 'fan_generic', label: 'Aux_Fan', sectionHeader: 'fan_generic Aux_Fan', sectionLineNumber: 1, isFeature: false, configFile: 'aux_fan.cfg', params: [] },
            ],
            hasErrors: false,
          },
        } as unknown as AppNode,
      ],
      edges: [],
    });

    useGraphStore.getState().reparentNode('auxgroup', 'hw-tool', { x: 0, y: 0 });

    // The rewrite used reparentSource's srcFile (aux_fan.cfg) — the section
    // STAYS in its file, pin-rewritten; the parent file's copy is untouched.
    const aux = useConfigStore.getState().configFiles['aux_fan.cfg'];
    const auxSec = aux.sections.find((s) => s.full_header === 'fan_generic Aux_Fan')!;
    expect(auxSec).toBeDefined();
    expect(auxSec.params.map((p) => p.value)).toEqual(['tool:PA5']);
    const printer = useConfigStore.getState().configFiles['printer.cfg'];
    expect(printer.sections.find((s) => s.full_header === 'fan_generic _own')!.params.map((p) => p.value)).toEqual(['main:PF1']);
  });

  it('Delete-key batch retires a GRANDCHILD through the full closure (T10)', () => {
    const group: AppNode = {
      id: 'g1', type: 'group', position: { x: CHILD_LEFT_X, y: 150 }, parentId: 'hw1',
      data: { label: 'Fans', componentGroup: 'fan', isFeature: false, configFile: 'printer.cfg', children: [], hasErrors: false },
    } as unknown as AppNode;
    useGraphStore.setState({
      nodes: [makeHwNode('hw1'), group, makeChildNode('gc1', 'g1', 'fan_generic _gc')],
      edges: [],
      selectedNodeId: 'gc1',
    });

    // Delete-key removes the ROOT container — gc1 died transitively (#84 shape,
    // Delete-key batch path). Like the removeNode cascade, the batch leaves the
    // dead bodies in the array; the LAW is that selection never names one.
    useGraphStore.getState().onNodesChange([{ type: 'remove', id: 'hw1' }]);

    const s = useGraphStore.getState();
    expect(s.selectedNodeId).toBeNull();
  });
});

// R2-A: main-file detection must be basename-based like every other consumer
// (findMainFile / step-5 / the reachability same-file law). A prefixed project
// key (webkitdirectory imports) with no isPrimary flags made onConnect's
// exact-equality check treat proj/printer.cfg as an ordinary file.
describe('main-file detection by basename (R2A)', () => {
  it('prefixed-key printer.cfg is the holder even with no isPrimary flag (#R2A)', () => {
    useConfigStore.getState().setConfigFile('proj/printer.cfg', {
      filename: 'proj/printer.cfg',
      sections: [{ section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('proj/sub.cfg', {
      filename: 'proj/sub.cfg',
      sections: [{ section_type: 'mcu', section_name: 'sub', full_header: 'mcu sub', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useGraphStore.setState({
      nodes: [
        makeHwNode('main', { configFile: 'proj/printer.cfg' }),
        makeHwNode('subcard', { configFile: 'proj/sub.cfg', mcuName: 'sub', hardwareType: 'expander' }),
      ],
      edges: [],
    });

    useGraphStore.getState().onConnect({ source: 'main', target: 'subcard', sourceHandle: null, targetHandle: null });

    const edge = useGraphStore.getState().edges[0];
    expect(edge.source).toBe('subcard');
    expect(edge.target).toBe('main');
    const mainSecs = useConfigStore.getState().configFiles['proj/printer.cfg'].sections;
    expect(mainSecs.some((s) => s.section_type === 'include' && s.section_name.endsWith('sub.cfg'))).toBe(true);
    const subSecs = useConfigStore.getState().configFiles['proj/sub.cfg'].sections;
    expect(subSecs.some((s) => s.section_type === 'include')).toBe(false);
  });

  // R3-1: the edge-DELETE path shares the basename law — deleting a legacy
  // holder→included edge in a prefixed-key project must comment the include
  // in the MAIN file, not hunt for it in the included file.
  it('edge delete in a prefixed-key project comments the include in the MAIN file (#R3-1)', () => {
    useConfigStore.getState().setConfigFile('proj/printer.cfg', {
      filename: 'proj/printer.cfg',
      sections: [
        { section_type: 'include', section_name: 'proj/sub.cfg', full_header: 'include proj/sub.cfg', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
        { section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 2, params: [], header_comments: [], trailing_comments: [], is_commented_out: false },
      ],
      includes: ['proj/sub.cfg'], header_comments: [], raw_text: '',
    });
    useConfigStore.getState().setConfigFile('proj/sub.cfg', {
      filename: 'proj/sub.cfg',
      sections: [{ section_type: 'mcu', section_name: 'sub', full_header: 'mcu sub', line_number: 1, params: [], header_comments: [], trailing_comments: [], is_commented_out: false }],
      includes: [], header_comments: [], raw_text: '',
    });
    useGraphStore.setState({
      nodes: [
        makeHwNode('main', { configFile: 'proj/printer.cfg' }),
        makeHwNode('subcard', { configFile: 'proj/sub.cfg', mcuName: 'sub', hardwareType: 'expander' }),
      ],
      edges: [],
    });
    useGraphStore.getState().addConfigurationEdge('main', 'subcard', 'toolhead');
    const edgeId = useGraphStore.getState().edges[0].id;

    useGraphStore.getState().onEdgesChange([{ type: 'remove', id: edgeId }]);

    const includeSec = useConfigStore.getState().configFiles['proj/printer.cfg'].sections.find((s) => s.section_type === 'include');
    expect(includeSec?.is_commented_out).toBe(true);
    const subSecs = useConfigStore.getState().configFiles['proj/sub.cfg'].sections;
    expect(subSecs.some((s) => s.section_type === 'include')).toBe(false);
  });
});

// #89: canUndo/canRedo are DERIVED from the undo/redo stacks — a mirror flag
// drifts the moment any path empties a stack without resetting it, and the
// toolbar keeps an armed button whose undo() early-returns (dead control).
// These pins must FAIL if the flags ever go back to being stored booleans,
// and must still FAIL if a real mutation path stops recording history (every
// flag assertion below is paired with the stack length it claims to mirror).
describe('history availability is derived from the stacks (#89)', () => {
  beforeEach(() => {
    useGraphStore.getState().clearGraph();
  });

  it('a stack emptied outside pushHistory/undo/redo cannot leave an armed undo (dead-control pin)', () => {
    useGraphStore.getState().pushHistory();
    expect(selectCanUndo(useGraphStore.getState())).toBe(true);
    // Any path that empties the stack — bypassing the action wiring included —
    // MUST disarm the toolbar, because the stacks are the only source.
    useGraphStore.setState({ undoStack: [] });
    expect(useGraphStore.getState().undoStack).toHaveLength(0);
    expect(selectCanUndo(useGraphStore.getState())).toBe(false);
  });

  it('every store-driven stack mutation keeps flag === (stack.length > 0)', () => {
    const avail = () => ({
      undo: selectCanUndo(useGraphStore.getState()),
      redo: selectCanRedo(useGraphStore.getState()),
      u: useGraphStore.getState().undoStack.length,
      r: useGraphStore.getState().redoStack.length,
    });

    expect(avail()).toEqual({ undo: false, redo: false, u: 0, r: 0 });

    useGraphStore.getState().addNode(makeHwNode('h1'));
    expect(avail()).toEqual({ undo: true, redo: false, u: 1, r: 0 });

    // undo to the bottom: canUndo must fall with the stack, canRedo arm.
    useGraphStore.getState().undo();
    expect(avail()).toEqual({ undo: false, redo: true, u: 0, r: 1 });

    // a fresh mutation on top of a redo-armed history drains redo (stack AND flag).
    useGraphStore.getState().addNode(makeHwNode('h2'));
    expect(avail()).toEqual({ undo: true, redo: false, u: 1, r: 0 });
  });

  it('MAX_HISTORY trimming keeps undo armed (the stack never empties itself)', () => {
    for (let i = 0; i < MAX_HISTORY + 5; i++) useGraphStore.getState().pushHistory();
    expect(useGraphStore.getState().undoStack).toHaveLength(MAX_HISTORY);
    expect(selectCanUndo(useGraphStore.getState())).toBe(true);
  });
});

describe('renameFileOnGraph (the rename law, R1-F5)', () => {
  it('repoints node-level configFile AND group children that carry the old file', () => {
    useGraphStore.setState({
      nodes: [
        { id: 'hw', type: 'hardware', position: { x: 0, y: 0 }, data: { label: 'hw', configFile: 'old.cfg' } } as unknown as AppNode,
        { id: 'grp', type: 'group', position: { x: 0, y: 0 }, data: {
          label: 'grp', configFile: 'other.cfg',
          children: [
            { sectionHeader: '[fan]', configFile: 'old.cfg' },
            { sectionHeader: '[heater_bed]', configFile: 'other.cfg' },
          ],
        } } as unknown as AppNode,
        { id: 'untouched', type: 'hardware', position: { x: 0, y: 0 }, data: { label: 'u', configFile: 'keep.cfg' } } as unknown as AppNode,
      ],
    });
    useGraphStore.getState().renameFileOnGraph('old.cfg', 'new.cfg');
    const nodes = useGraphStore.getState().nodes;
    expect((nodes.find((n) => n.id === 'hw')!.data as Record<string, unknown>).configFile).toBe('new.cfg');
    const grp = nodes.find((n) => n.id === 'grp')!.data as Record<string, unknown>;
    expect((grp.children as Array<Record<string, unknown>>)[0].configFile).toBe('new.cfg');
    expect((grp.children as Array<Record<string, unknown>>)[1].configFile).toBe('other.cfg');
    expect((nodes.find((n) => n.id === 'untouched')!.data as Record<string, unknown>).configFile).toBe('keep.cfg');
  });
});
