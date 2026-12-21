import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useGcodeCommandStore } from '@/stores/gcodeCommandStore';
import type { GcodeCommandsPayload } from '@/services/api';

vi.mock('@/services/api', () => ({
  getGcodeCommands: vi.fn(),
}));

import { getGcodeCommands } from '@/services/api';

const mockedGetGcodeCommands = vi.mocked(getGcodeCommands);

function registryEntry(requires_sections: string[]) {
  return {
    requires_sections,
    requires_mode: null,
    requires_flags: {},
    extra: null,
    simulated: false,
  };
}

beforeEach(() => {
  mockedGetGcodeCommands.mockReset();
  // The store is a module singleton — reset it so the happy path's
  // `loaded: true` doesn't short-circuit the null-payload/re-entry cases.
  useGcodeCommandStore.setState({
    commands: [],
    requiresSections: {},
    loaded: false,
    loading: false,
  });
});

describe('useGcodeCommandStore.load', () => {
  it('populates a sorted command list and maps requires_sections', async () => {
    const payload: GcodeCommandsPayload = {
      source_rev: 'rev-1',
      commands: {
        M104: registryEntry(['extruder']),
        G28: registryEntry([]),
        M140: registryEntry(['heaters', 'bed']),
      },
    };
    mockedGetGcodeCommands.mockResolvedValue(payload);

    await useGcodeCommandStore.getState().load();

    const state = useGcodeCommandStore.getState();
    expect(state.commands).toEqual(['G28', 'M104', 'M140']);
    expect(state.requiresSections).toEqual({
      M104: ['extruder'],
      G28: [],
      M140: ['heaters', 'bed'],
    });
    expect(state.loaded).toBe(true);
    expect(state.loading).toBe(false);
  });

  it('settles to an empty registry when the api returns null', async () => {
    mockedGetGcodeCommands.mockResolvedValue(null);

    await useGcodeCommandStore.getState().load();

    const state = useGcodeCommandStore.getState();
    expect(state.commands).toEqual([]);
    expect(state.requiresSections).toEqual({});
    expect(state.loaded).toBe(true);
    expect(state.loading).toBe(false);
  });

  it('does not call the api again once loaded', async () => {
    mockedGetGcodeCommands.mockResolvedValue(null);
    await useGcodeCommandStore.getState().load();
    mockedGetGcodeCommands.mockClear();

    await useGcodeCommandStore.getState().load();

    expect(mockedGetGcodeCommands).not.toHaveBeenCalled();
  });

  it('returns early while a load is already in flight', async () => {
    let resolve!: (value: GcodeCommandsPayload | null) => void;
    mockedGetGcodeCommands.mockImplementation(
      () => new Promise<GcodeCommandsPayload | null>((res) => { resolve = res; }),
    );

    const first = useGcodeCommandStore.getState().load();
    // `loading` is set synchronously before the first await.
    expect(useGcodeCommandStore.getState().loading).toBe(true);

    await useGcodeCommandStore.getState().load();
    expect(mockedGetGcodeCommands).toHaveBeenCalledTimes(1);

    resolve(null);
    await first;
    expect(useGcodeCommandStore.getState().loading).toBe(false);
    expect(useGcodeCommandStore.getState().loaded).toBe(true);
    expect(useGcodeCommandStore.getState().commands).toEqual([]);
  });
});
