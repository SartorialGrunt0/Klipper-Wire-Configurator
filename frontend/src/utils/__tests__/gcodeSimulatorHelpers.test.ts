/**
 * Direct pins for the two D-16 extracted helpers (withLoopVariables,
 * refusedMove) that are otherwise exercised through the simulator's public
 * entry points.
 */
import { describe, expect, it } from 'vitest';
import { createInitialRuntimeState, refusedMove } from '../gcodeSimulator';
import { withLoopVariables } from '../gcodeTemplateEngine';
import { machineProfile } from '@/test-utils/factories';

describe('withLoopVariables', () => {
  it('binds each loop variable per entry and restores prior values afterwards', () => {
    const invocation = { params: {}, rawparams: '', locals: { item: 'outer', keep: 1 } as Record<string, unknown> };
    const seen: unknown[] = [];
    withLoopVariables(invocation, ['item', 'idx'], ['a', 'b'], (entry) => {
      seen.push([invocation.locals.item, invocation.locals.idx, entry]);
    });
    // multi-name binding assigns array entries positionally (idx gets undefined for scalar entries)
    expect(seen).toEqual([
      ['a', undefined, 'a'],
      ['b', undefined, 'b'],
    ]);
    // prior binding restored, the newly-added name deleted
    expect(invocation.locals).toEqual({ item: 'outer', keep: 1 });
    expect('idx' in invocation.locals).toBe(false);
  });

  it('restores values when the loop body mutates other locals', () => {
    const invocation = { params: {}, rawparams: '', locals: {} as Record<string, unknown> };
    withLoopVariables(invocation, ['x'], [1, 2], () => {
      invocation.locals.sideEffect = true;
    });
    expect(invocation.locals.x).toBeUndefined();
    expect(invocation.locals.sideEffect).toBe(true);
  });
});

describe('refusedMove', () => {
  it('leaves axes untouched and only advances feed rate + temperature targets', () => {
    const profile = machineProfile();
    const state = createInitialRuntimeState(profile, 'TEST');
    const next = refusedMove(state, 1800, ['warn'], 'Move refused');
    expect(next.eventSummary).toBe('Move refused');
    expect(next.warnings).toEqual(['warn']);
    expect(next.nextState.feedRate).toBe(1800);
    expect(next.nextState.x).toBe(state.x);
    expect(next.nextState.y).toBe(state.y);
    expect(next.nextState.z).toBe(state.z);
    expect(next.nextState.activeProbePoint).toBeNull();
    expect(next.nextState.activeBuiltInCommand).toBeNull();
  });

  it('keeps the existing feed rate when the move carried no F value', () => {
    const profile = machineProfile();
    const state = createInitialRuntimeState(profile, 'TEST');
    state.feedRate = 900;
    expect(refusedMove(state, null, [], 'Dynamic move with template values').nextState.feedRate).toBe(900);
  });
});
