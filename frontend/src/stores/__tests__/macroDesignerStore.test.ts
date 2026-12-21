import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  createDefaultDraft,
  useMacroDesignerStore,
} from '@/stores/macroDesignerStore';

const STORAGE_KEY = 'kwc.macroDesigner';

function installLocalStorage(): Map<string, string> {
  const map = new Map<string, string>();
  const localStorageMock = {
    getItem: (key: string) => map.get(key) ?? null,
    setItem: (key: string, value: string) => { map.set(key, value); },
    removeItem: (key: string) => { map.delete(key); },
    clear: () => { map.clear(); },
    key: (index: number) => Array.from(map.keys())[index] ?? null,
    get length() { return map.size; },
  };
  vi.stubGlobal('localStorage', localStorageMock);
  vi.stubGlobal('window', { localStorage: localStorageMock });
  return map;
}

function stored(map: Map<string, string>) {
  const raw = map.get(STORAGE_KEY);
  if (!raw) throw new Error('nothing persisted under kwc.macroDesigner');
  return JSON.parse(raw);
}

function resetStore() {
  useMacroDesignerStore.setState({
    drafts: [],
    noGoZones: [],
    dockPosition: null,
    rotation: 0,
  });
}

let storage: Map<string, string>;

beforeEach(() => {
  storage = installLocalStorage();
  resetStore();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('createDefaultDraft', () => {
  it('builds an empty draft with defaults', () => {
    const draft = createDefaultDraft();
    expect(draft.title).toBe('NEW_MACRO');
    expect(draft.id).toMatch(/^draft-/);
    expect(draft.renameExisting).toBe('');
    expect(draft.description).toBe('');
    expect(draft.variables).toBe('');
    expect(draft.gcode).toBe('');
    expect(draft.createdAt).toBeTypeOf('number');
    expect(draft.updatedAt).toBe(draft.createdAt);
  });

  it('uses the provided name as the title', () => {
    expect(createDefaultDraft('START_PRINT').title).toBe('START_PRINT');
  });
});

describe('loadPersistedState (import-time hydration)', () => {
  async function importStoreWithStorage(seed: string | null) {
    vi.resetModules();
    const map = installLocalStorage();
    if (seed !== null) map.set(STORAGE_KEY, seed);
    const mod = await import('@/stores/macroDesignerStore');
    return mod.useMacroDesignerStore.getState();
  }

  it('defaults when window is undefined', async () => {
    vi.resetModules();
    vi.unstubAllGlobals();
    const mod = await import('@/stores/macroDesignerStore');
    const state = mod.useMacroDesignerStore.getState();
    expect(state.drafts).toEqual([]);
    expect(state.noGoZones).toEqual([]);
    expect(state.dockPosition).toBeNull();
    expect(state.rotation).toBe(0);
  });

  it('defaults when there is no stored value', async () => {
    const state = await importStoreWithStorage(null);
    expect(state.drafts).toEqual([]);
    expect(state.noGoZones).toEqual([]);
    expect(state.dockPosition).toBeNull();
    expect(state.rotation).toBe(0);
  });

  it('restores ONLY rotation from storage — drafts/zones/dock come back empty', async () => {
    const state = await importStoreWithStorage(JSON.stringify({
      drafts: [{ id: 'd1', title: 'X' }],
      noGoZones: [{ id: 'z1', name: 'Zone 1', x: 0, y: 0, width: 20, height: 20 }],
      dockPosition: { x: 5, y: 6 },
      rotation: 180,
    }));
    expect(state.drafts).toEqual([]);
    expect(state.noGoZones).toEqual([]);
    expect(state.dockPosition).toBeNull();
    expect(state.rotation).toBe(180);
  });

  it.each([90, 180, 270] as const)('accepts rotation %i', async (rotation) => {
    const state = await importStoreWithStorage(JSON.stringify({ rotation }));
    expect(state.rotation).toBe(rotation);
  });

  it.each([0, 45, -90, '180', null])('coerces invalid rotation %j to 0', async (rotation) => {
    const state = await importStoreWithStorage(JSON.stringify({ rotation }));
    expect(state.rotation).toBe(0);
  });

  it('falls back to defaults on corrupt JSON', async () => {
    const state = await importStoreWithStorage('{not json');
    expect(state.drafts).toEqual([]);
    expect(state.noGoZones).toEqual([]);
    expect(state.dockPosition).toBeNull();
    expect(state.rotation).toBe(0);
  });
});

describe('draft actions', () => {
  it('createDraft appends the draft, keeps id/createdAt, applies seed, and persists', () => {
    vi.spyOn(Date, 'now').mockReturnValue(1000);
    const draft = useMacroDesignerStore.getState().createDraft('START_PRINT', {
      description: 'warm up',
      gcode: 'G28',
    });

    expect(draft.title).toBe('START_PRINT');
    expect(draft.description).toBe('warm up');
    expect(draft.gcode).toBe('G28');
    expect(draft.id).toMatch(/^draft-/);
    expect(draft.createdAt).toBe(1000);

    expect(useMacroDesignerStore.getState().drafts).toEqual([draft]);
    expect(stored(storage)).toEqual({
      drafts: [draft],
      noGoZones: [],
      dockPosition: null,
      rotation: 0,
    });
  });

  it('upsertDraftForSourceKey creates once per sourceKey, then updates in place', () => {
    let tick = 100;
    vi.spyOn(Date, 'now').mockImplementation(() => (tick += 100));

    const first = useMacroDesignerStore.getState().upsertDraftForSourceKey('moonraker:paid', {
      title: 'PAID',
      renameExisting: '',
      description: 'v1',
      variables: '',
      gcode: 'G28',
    });
    expect(first.sourceKey).toBe('moonraker:paid');
    expect(first.title).toBe('PAID');
    expect(first.createdAt).toBeTypeOf('number');
    expect(first.updatedAt).toBeTypeOf('number');
    expect(useMacroDesignerStore.getState().drafts).toHaveLength(1);

    const second = useMacroDesignerStore.getState().upsertDraftForSourceKey('moonraker:paid', {
      title: 'PAID',
      renameExisting: 'OLD_PAID',
      description: 'v2',
      variables: 'x=1',
      gcode: 'G28\nG1 X10',
    });
    expect(second.id).toBe(first.id);
    expect(second.createdAt).toBe(first.createdAt);
    expect(second.updatedAt).toBeGreaterThan(first.updatedAt);
    expect(second.description).toBe('v2');
    expect(second.renameExisting).toBe('OLD_PAID');
    expect(second.variables).toBe('x=1');
    expect(second.gcode).toBe('G28\nG1 X10');
    expect(useMacroDesignerStore.getState().drafts).toHaveLength(1);
    expect(stored(storage).drafts).toHaveLength(1);

    const third = useMacroDesignerStore.getState().upsertDraftForSourceKey('moonraker:paid2', {
      title: 'PAID2',
      renameExisting: '',
      description: '',
      variables: '',
      gcode: '',
    });
    expect(third.id).not.toBe(first.id);
    expect(useMacroDesignerStore.getState().drafts).toHaveLength(2);
  });

  it('updateDraft patches the matching draft, bumps updatedAt, and persists', () => {
    vi.spyOn(Date, 'now').mockReturnValue(1000);
    const one = useMacroDesignerStore.getState().createDraft('ONE');
    const two = useMacroDesignerStore.getState().createDraft('TWO');
    vi.spyOn(Date, 'now').mockReturnValue(2000);

    useMacroDesignerStore.getState().updateDraft(one.id, {
      title: 'ONE_RENAMED',
      gcode: 'M117 hi',
    });

    const drafts = useMacroDesignerStore.getState().drafts;
    expect(drafts[0]).toEqual({
      ...one,
      title: 'ONE_RENAMED',
      gcode: 'M117 hi',
      updatedAt: 2000,
    });
    expect(drafts[1]).toEqual(two);
    expect(stored(storage).drafts).toEqual(drafts);
  });

  it('updateDraft leaves drafts untouched for an unknown id', () => {
    const before = useMacroDesignerStore.getState().createDraft('ONE');
    useMacroDesignerStore.getState().updateDraft('missing', { title: 'NOPE' });
    expect(useMacroDesignerStore.getState().drafts).toEqual([before]);
  });

  it('duplicateDraft copies scalar fields, clears sourceKey, and uses a fresh id', () => {
    const source = useMacroDesignerStore.getState().createDraft('START', {
      renameExisting: 'OLD',
      description: 'desc',
      variables: 'v=1',
      gcode: 'G28',
    });
    useMacroDesignerStore.setState((state) => ({
      drafts: state.drafts.map((d) => ({ ...d, sourceKey: 'file.cfg:START' })),
    }));

    const copy = useMacroDesignerStore.getState().duplicateDraft(source.id);
    expect(copy).not.toBeNull();
    expect(copy!.id).not.toBe(source.id);
    expect(copy!.title).toBe('START_COPY');
    expect(copy!.sourceKey).toBeUndefined();
    expect(copy!.renameExisting).toBe('OLD');
    expect(copy!.description).toBe('desc');
    expect(copy!.variables).toBe('v=1');
    expect(copy!.gcode).toBe('G28');
    expect(useMacroDesignerStore.getState().drafts).toHaveLength(2);
    expect(stored(storage).drafts).toHaveLength(2);
  });

  it('duplicateDraft returns null for an unknown id', () => {
    expect(useMacroDesignerStore.getState().duplicateDraft('missing')).toBeNull();
    expect(useMacroDesignerStore.getState().drafts).toEqual([]);
  });

  it('deleteDraft removes the matching draft and persists', () => {
    const one = useMacroDesignerStore.getState().createDraft('ONE');
    const two = useMacroDesignerStore.getState().createDraft('TWO');

    useMacroDesignerStore.getState().deleteDraft(one.id);

    expect(useMacroDesignerStore.getState().drafts).toEqual([two]);
    expect(stored(storage).drafts).toEqual([two]);
  });

  it('clearPersistedState resets everything and persists defaults', () => {
    const draft = useMacroDesignerStore.getState().createDraft('ONE');
    useMacroDesignerStore.getState().addNoGoZone({ name: 'Bed' });
    useMacroDesignerStore.getState().setDockPosition({ x: 1, y: 2 });
    useMacroDesignerStore.getState().setRotation(90);
    expect(draft).toBeDefined();

    useMacroDesignerStore.getState().clearPersistedState();

    const state = useMacroDesignerStore.getState();
    expect(state.drafts).toEqual([]);
    expect(state.noGoZones).toEqual([]);
    expect(state.dockPosition).toBeNull();
    expect(state.rotation).toBe(0);
    expect(stored(storage)).toEqual({
      drafts: [],
      noGoZones: [],
      dockPosition: null,
      rotation: 0,
    });
  });
});

describe('exportPersistedState / hydratePersistedState', () => {
  it('roundtrips the persisted state through hydratePersistedState', () => {
    const draft = useMacroDesignerStore.getState().createDraft('ONE', { gcode: 'G28' });
    const zone = useMacroDesignerStore.getState().addNoGoZone({ name: 'Bed', x: 5, y: 6 });
    useMacroDesignerStore.getState().setDockPosition({ x: 12, y: 34 });
    useMacroDesignerStore.getState().setRotation(270);

    const exported = useMacroDesignerStore.getState().exportPersistedState();
    expect(exported).toEqual({
      drafts: [draft],
      noGoZones: [zone],
      dockPosition: { x: 12, y: 34 },
      rotation: 270,
    });

    useMacroDesignerStore.getState().clearPersistedState();
    useMacroDesignerStore.getState().hydratePersistedState(exported);

    expect(useMacroDesignerStore.getState().exportPersistedState()).toEqual(exported);
    expect(stored(storage)).toEqual(exported);
  });

  it('keeps current values for omitted or mistyped fields', () => {
    const seed = useMacroDesignerStore.getState().createDraft('ONE');
    useMacroDesignerStore.getState().setRotation(90);
    const zone = useMacroDesignerStore.getState().addNoGoZone({ name: 'Bed' });
    useMacroDesignerStore.getState().setDockPosition({ x: 3, y: 4 });

    useMacroDesignerStore.getState().hydratePersistedState({
      drafts: 'not-an-array' as unknown as never,
    });
    let state = useMacroDesignerStore.getState();
    expect(state.drafts).toEqual([seed]);
    expect(state.noGoZones).toEqual([zone]);
    expect(state.dockPosition).toEqual({ x: 3, y: 4 });
    expect(state.rotation).toBe(90);

    useMacroDesignerStore.getState().hydratePersistedState({
      rotation: 45 as unknown as 0,
    });
    state = useMacroDesignerStore.getState();
    expect(state.rotation).toBe(90);

    useMacroDesignerStore.getState().hydratePersistedState({ rotation: 0 });
    expect(useMacroDesignerStore.getState().rotation).toBe(0);

    useMacroDesignerStore.getState().hydratePersistedState({ dockPosition: null });
    expect(useMacroDesignerStore.getState().dockPosition).toBeNull();
  });
});

describe('rotation and no-go zone actions', () => {
  it('setRotation persists the whole state', () => {
    const draft = useMacroDesignerStore.getState().createDraft('ONE');
    useMacroDesignerStore.getState().setRotation(180);

    expect(useMacroDesignerStore.getState().rotation).toBe(180);
    expect(stored(storage)).toEqual({
      drafts: [draft],
      noGoZones: [],
      dockPosition: null,
      rotation: 180,
    });
  });

  it('addNoGoZone applies defaults and numbers the default names', () => {
    const first = useMacroDesignerStore.getState().addNoGoZone();
    expect(first.id).toMatch(/^zone-/);
    expect(first.name).toBe('Zone 1');
    expect(first.x).toBe(0);
    expect(first.y).toBe(0);
    expect(first.width).toBe(20);
    expect(first.height).toBe(20);

    const second = useMacroDesignerStore.getState().addNoGoZone({ name: 'Bed', x: 10, y: -5, width: 30, height: 40 });
    expect(second.name).toBe('Bed');
    expect(second.x).toBe(10);
    expect(second.y).toBe(-5);
    expect(second.width).toBe(30);
    expect(second.height).toBe(40);
    expect(useMacroDesignerStore.getState().noGoZones).toEqual([first, second]);

    const third = useMacroDesignerStore.getState().addNoGoZone();
    expect(third.name).toBe('Zone 3');
    expect(stored(storage).noGoZones).toHaveLength(3);
  });

  it('updateNoGoZone patches the matching zone and persists', () => {
    const zone = useMacroDesignerStore.getState().addNoGoZone();
    useMacroDesignerStore.getState().updateNoGoZone(zone.id, { name: 'Bed', x: 25 });

    const zones = useMacroDesignerStore.getState().noGoZones;
    expect(zones).toEqual([{ ...zone, name: 'Bed', x: 25 }]);
    expect(stored(storage).noGoZones).toEqual(zones);

    useMacroDesignerStore.getState().updateNoGoZone('missing', { name: 'Nope' });
    expect(useMacroDesignerStore.getState().noGoZones).toEqual(zones);
  });

  it('deleteNoGoZone removes the matching zone and persists', () => {
    const one = useMacroDesignerStore.getState().addNoGoZone();
    const two = useMacroDesignerStore.getState().addNoGoZone();

    useMacroDesignerStore.getState().deleteNoGoZone(one.id);

    expect(useMacroDesignerStore.getState().noGoZones).toEqual([two]);
    expect(stored(storage).noGoZones).toEqual([two]);
  });

  it('setDockPosition persists the position and supports null', () => {
    useMacroDesignerStore.getState().setDockPosition({ x: 7, y: 8 });
    expect(useMacroDesignerStore.getState().dockPosition).toEqual({ x: 7, y: 8 });
    expect(stored(storage).dockPosition).toEqual({ x: 7, y: 8 });

    useMacroDesignerStore.getState().setDockPosition(null);
    expect(useMacroDesignerStore.getState().dockPosition).toBeNull();
    expect(stored(storage).dockPosition).toBeNull();
  });
});
