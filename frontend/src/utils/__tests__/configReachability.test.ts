import { describe, expect, it } from 'vitest';
import {
  buildReachableIncludes,
  reachableViaConfigEdges,
  resolveIncludeKey,
  resolvePrimaryHardwareNode,
} from '@/utils/configReachability';
import type { AppEdge, AppNode } from '@/types/graph';

/**
 * Pure-logic reachability helper (#78): Klipper resolves [include]
 * recursively, so every include consumer walks transitively over ACTIVE
 * includes. These tests are the shared foundation for the builder,
 * graphConfigSync step 5 and the CommunicationEdge memo.
 */

describe('resolveIncludeKey (#88 shared include-target rule)', () => {
  // One rule, four former spellings (builder declaredOrder/parentsOf, sync
  // matchesAnyInclude, store re-home). All accepted {exact, basename}; the
  // endsWith('/base') variant was a strict subset of basename equality.
  const keys = ['printer.cfg', 'boards/toolhead.cfg', 'sub/A.cfg'];
  it('exact key match wins, even when a basename twin exists later', () => {
    expect(resolveIncludeKey(keys, 'sub/A.cfg')).toBe('sub/A.cfg');
    expect(resolveIncludeKey(keys, 'printer.cfg')).toBe('printer.cfg');
  });
  it('basename match resolves a bare pattern to a prefixed key', () => {
    expect(resolveIncludeKey(keys, 'toolhead.cfg')).toBe('boards/toolhead.cfg');
    expect(resolveIncludeKey(keys, 'A.cfg')).toBe('sub/A.cfg');
  });
  it('basename match resolves a prefixed pattern to a bare key', () => {
    expect(resolveIncludeKey(['board.cfg', 'other.cfg'], 'boards/board.cfg')).toBe('board.cfg');
  });
  it('path-twin spellings resolve by basename (./x vs sub/x)', () => {
    expect(resolveIncludeKey(['./sub/A.cfg'], 'sub/A.cfg')).toBe('./sub/A.cfg');
  });
  it('miss returns undefined and never a prefix-loose guess', () => {
    expect(resolveIncludeKey(keys, 'notboard.cfg')).toBeUndefined();
    expect(resolveIncludeKey(keys, 'ead.cfg')).toBeUndefined();
  });
});

const hwNode = (id: string, overrides: Record<string, unknown> = {}): AppNode =>
  ({
    id,
    type: 'hardware',
    position: { x: 0, y: 0 },
    data: { label: id, hardwareType: 'mainboard', configFile: `${id}.cfg`, ...overrides },
  }) as unknown as AppNode;

const childNode = (id: string, parentId: string): AppNode =>
  ({
    id,
    type: 'subComponent',
    position: { x: 0, y: 0 },
    parentId,
    data: { label: id, configFile: 'printer.cfg' },
  }) as unknown as AppNode;

const configEdge = (source: string, target: string): AppEdge =>
  ({ id: `${source}->${target}`, source, target, data: { edgeType: 'configuration' } }) as AppEdge;

const commEdge = (source: string, target: string): AppEdge =>
  ({ id: `${source}~${target}`, source, target, data: { edgeType: 'communication' } }) as AppEdge;

describe('buildReachableIncludes', () => {
  it('walks a transitive chain printer.cfg -> A.cfg -> B.cfg', () => {
    const files = {
      'printer.cfg': { includes: ['A.cfg'] },
      'A.cfg': { includes: ['B.cfg'] },
      'B.cfg': { includes: [] },
    };
    const set = buildReachableIncludes(files, 'printer.cfg');
    expect(set.has('printer.cfg')).toBe(true);
    expect(set.has('A.cfg')).toBe(true);
    // The whole point of #78: B is reachable through A, not just through main.
    expect(set.has('B.cfg')).toBe(true);
  });

  it('excludes files nothing includes (orphan stays out of the set)', () => {
    const files = {
      'printer.cfg': { includes: ['A.cfg'] },
      'A.cfg': { includes: [] },
      'orphan.cfg': { includes: [] },
    };
    expect(buildReachableIncludes(files, 'printer.cfg').has('orphan.cfg')).toBe(false);
  });

  it('terminates on include cycles', () => {
    const files = {
      'printer.cfg': { includes: ['A.cfg'] },
      'A.cfg': { includes: ['printer.cfg', 'B.cfg'] },
      'B.cfg': { includes: ['A.cfg'] },
    };
    const set = buildReachableIncludes(files, 'printer.cfg');
    expect(set.has('B.cfg')).toBe(true);
  });

  it('matches patterns against path-prefixed keys by basename', () => {
    const files = {
      'project/printer.cfg': { includes: ['sub/A.cfg'] },
      'project/sub/A.cfg': { includes: ['B.cfg'] },
      'project/sub/B.cfg': { includes: [] },
    };
    const set = buildReachableIncludes(files, 'project/printer.cfg');
    expect(set.has('A.cfg')).toBe(true);
    expect(set.has('B.cfg')).toBe(true);
  });

  it('resolves an include pattern written without the directory the key has', () => {
    const files = {
      'printer.cfg': { includes: ['A.cfg'] },
      'sub/A.cfg': { includes: ['B.cfg'] },
      'sub/B.cfg': { includes: [] },
    };
    expect(buildReachableIncludes(files, 'printer.cfg').has('B.cfg')).toBe(true);
  });

  it('KNOWN LIMITATION (F14): a glob include matches literally — never walks the glob', () => {
    // `[include boards/*.cfg]` resolves to the literal pattern 'boards/*.cfg'.
    // A board that is ONLY reachable through the glob is NOT marked reachable.
    // This documents today's (conservative) behavior across every include
    // consumer — deliberately NOT fixed here; widening globs would desync the
    // mirror from the text.
    const files = {
      'printer.cfg': { includes: ['boards/*.cfg'] },
      'myboard.cfg': { includes: [] },
    };
    const set = buildReachableIncludes(files, 'printer.cfg');
    expect(set.has('myboard.cfg')).toBe(false);
    expect(set.has('*.cfg')).toBe(true);
  });

  it('a missing main file yields a set holding only the main basename', () => {
    const set = buildReachableIncludes({ 'other.cfg': { includes: [] } }, 'gone.cfg');
    expect([...set]).toEqual(['gone.cfg']);
  });
});

describe('resolvePrimaryHardwareNode', () => {
  it('prefers the isPrimary flag', () => {
    const nodes = [hwNode('a'), hwNode('b', { isPrimary: true })];
    expect(resolvePrimaryHardwareNode(nodes)?.id).toBe('b');
  });

  it('falls back to the first non-SBC when NO node carries the flag', () => {
    // The named-mainboard shape (#66): builder flags only an unnamed [mcu].
    const nodes = [
      hwNode('sbc', { hardwareType: 'sbc' }),
      hwNode('mainboard', { hardwareType: 'mainboard', mcuName: 'mainboard' }),
    ];
    expect(resolvePrimaryHardwareNode(nodes)?.id).toBe('mainboard');
  });

  it('falls back to position when every hardware node is an SBC', () => {
    const nodes = [hwNode('sbc1', { hardwareType: 'sbc' }), hwNode('sbc2', { hardwareType: 'sbc' })];
    expect(resolvePrimaryHardwareNode(nodes)?.id).toBe('sbc1');
  });

  it('ignores non-hardware nodes entirely', () => {
    const nodes = [childNode('card1', 'hw1'), hwNode('hw1', { hardwareType: 'mainboard' })];
    expect(resolvePrimaryHardwareNode(nodes)?.id).toBe('hw1');
  });

  it('returns undefined when no hardware node exists', () => {
    expect(resolvePrimaryHardwareNode([childNode('card1', 'x')])).toBeUndefined();
  });
});

describe('reachableViaConfigEdges', () => {
  it('follows a transitive chain (board -> A -> primary)', () => {
    const nodes = [hwNode('sbc', { hardwareType: 'sbc' }), hwNode('mainboard', { isPrimary: true }), hwNode('a'), hwNode('b')];
    const edges = [configEdge('a', 'mainboard'), configEdge('b', 'a')];
    expect(reachableViaConfigEdges('b', nodes, edges)).toBe(true);
  });

  it('marks an orphan (no config edges) unreachable', () => {
    const nodes = [hwNode('sbc', { hardwareType: 'sbc' }), hwNode('mainboard', { isPrimary: true }), hwNode('stray')];
    expect(reachableViaConfigEdges('stray', nodes, [])).toBe(false);
  });

  it('counts a chain stored in REVERSE direction (either-way BFS)', () => {
    const nodes = [hwNode('mainboard', { isPrimary: true }), hwNode('a'), hwNode('b')];
    const edges = [configEdge('mainboard', 'a'), configEdge('a', 'b')];
    expect(reachableViaConfigEdges('b', nodes, edges)).toBe(true);
  });

  it('routes through configuration edges only — comm edges never count', () => {
    const nodes = [hwNode('sbc', { hardwareType: 'sbc' }), hwNode('mainboard', { isPrimary: true }), hwNode('b')];
    const edges = [commEdge('sbc', 'mainboard'), commEdge('sbc', 'b')];
    expect(reachableViaConfigEdges('b', nodes, edges)).toBe(false);
  });

  it('works with NO isPrimary flag anywhere (D2 flag-independent root)', () => {
    const nodes = [
      hwNode('sbc', { hardwareType: 'sbc' }),
      hwNode('mainboard', { hardwareType: 'mainboard', mcuName: 'mainboard' }),
      hwNode('a'),
    ];
    expect(reachableViaConfigEdges('a', nodes, [configEdge('a', 'mainboard')])).toBe(true);
  });

  it('the primary node itself is trivially reachable', () => {
    const nodes = [hwNode('mainboard', { isPrimary: true })];
    expect(reachableViaConfigEdges('mainboard', nodes, [])).toBe(true);
  });

  it('fails OPEN with no hardware node to root a walk', () => {
    expect(reachableViaConfigEdges('x', [childNode('card1', 'x')], [])).toBe(true);
  });

  it('acceptance walk #78: B rides A -> primary, and disables again when A link is cut', () => {
    const nodes = [hwNode('sbc', { hardwareType: 'sbc' }), hwNode('mainboard', { isPrimary: true }), hwNode('a'), hwNode('b')];
    // draw primary->A, then A->B:
    const chain = [configEdge('a', 'mainboard'), configEdge('b', 'a')];
    expect(reachableViaConfigEdges('b', nodes, chain)).toBe(true);
    // remove the A link -> B's chain is broken:
    expect(reachableViaConfigEdges('b', nodes, [configEdge('b', 'a')])).toBe(false);
  });

  it('terminates on edge cycles', () => {
    const nodes = [hwNode('mainboard', { isPrimary: true }), hwNode('a'), hwNode('b')];
    const edges = [configEdge('a', 'mainboard'), configEdge('b', 'a'), configEdge('a', 'b')];
    expect(reachableViaConfigEdges('b', nodes, edges)).toBe(true);
  });

  it('a second hardware card SHARING the primary file is reachable with no edge (#A2)', () => {
    // printer.cfg hosts the primary mainboard AND a second MCU card; the
    // builder/onConnect deliberately never draw config edges inside one file,
    // so the edge-only BFS must short-circuit on file identity — otherwise the
    // builder/step-5 say "included" while the comm memo disables the line.
    const nodes = [
      hwNode('sbc', { hardwareType: 'sbc', configFile: 'printer.cfg' }),
      hwNode('mainboard', { isPrimary: true, configFile: 'printer.cfg' }),
      hwNode('board2', { configFile: 'printer.cfg', mcuName: 'board2' }),
    ];
    expect(reachableViaConfigEdges('board2', nodes, [])).toBe(true);

    // Path-prefixed keys still agree via basename (webkitdirectory imports).
    const prefixed = [
      hwNode('mainboard', { isPrimary: true, configFile: 'project/printer.cfg' }),
      hwNode('board2', { configFile: 'printer.cfg' }),
    ];
    expect(reachableViaConfigEdges('board2', prefixed, [])).toBe(true);

    // Negative control: a DIFFERENT file still needs a real chain.
    expect(reachableViaConfigEdges('board2', [hwNode('mainboard', { isPrimary: true }), hwNode('board2')], [])).toBe(false);
  });
});
