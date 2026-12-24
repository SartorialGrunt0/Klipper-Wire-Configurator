import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  DEFAULT_PRINTER_MEMORY,
  isPrinterMemoryBlank,
  printerMemoryToJsonBlock,
  usePrinterMemoryStore,
} from '@/stores/printerMemoryStore';
import type { PrinterMemory } from '@/stores/printerMemoryStore';

const SAMPLE: PrinterMemory = {
  mainboard: 'Fysetc Spider',
  toolheadBoard: 'EBBCan',
  expanderBoards: 'PIS (RP2040), Hotkey (RP2040)',
  printerName: 'Voron Trident',
  kinematics: 'corexy',
  probe: 'Voron Tap',
  buildVolume: '250x250x210',
  extruderType: 'direct',
  additionalNotes: 'Uses host_mcu',
};

beforeEach(() => {
  usePrinterMemoryStore.setState({
    memory: { ...DEFAULT_PRINTER_MEMORY },
    loading: false,
    error: null,
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('isPrinterMemoryBlank', () => {
  it('returns true for all-empty memory', () => {
    expect(isPrinterMemoryBlank(DEFAULT_PRINTER_MEMORY)).toBe(true);
  });

  it('returns false when any field has content', () => {
    expect(isPrinterMemoryBlank({ ...DEFAULT_PRINTER_MEMORY, mainboard: 'Spider' })).toBe(false);
  });

  it('treats whitespace-only values as blank', () => {
    expect(isPrinterMemoryBlank({ ...DEFAULT_PRINTER_MEMORY, probe: '   ' })).toBe(true);
  });
});

describe('printerMemoryToJsonBlock', () => {
  it('wraps memory in a printer-memory fenced block', () => {
    const block = printerMemoryToJsonBlock(SAMPLE);
    expect(block.startsWith('```printer-memory\n')).toBe(true);
    expect(block.endsWith('\n```')).toBe(true);
    expect(block).toContain('"mainboard": "Fysetc Spider"');
    expect(block).toContain('"kinematics": "corexy"');
  });
});

describe('printerMemoryStore actions', () => {
  it('load() populates memory from the backend', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify(SAMPLE), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })),
    );

    await usePrinterMemoryStore.getState().load();

    const state = usePrinterMemoryStore.getState();
    expect(state.memory).toEqual(SAMPLE);
    expect(state.loading).toBe(false);
    expect(state.error).toBeNull();
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe('/api/printer-memory');
  });

  it('load() fills missing fields with empty strings', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ mainboard: 'Spider' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })),
    );

    await usePrinterMemoryStore.getState().load();

    const state = usePrinterMemoryStore.getState();
    expect(state.memory.mainboard).toBe('Spider');
    expect(state.memory.toolheadBoard).toBe('');
    expect(state.memory.kinematics).toBe('');
  });

  it('load() records an error when the API fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('Internal Server Error', { status: 500 })),
    );

    await usePrinterMemoryStore.getState().load();

    const state = usePrinterMemoryStore.getState();
    // Named change (D-21): the store now reports api.request's uniform
    // ApiError text — status plus the backend's response body.
    expect(state.error).toBe('API error 500: Internal Server Error');
    expect(state.loading).toBe(false);
  });

  it('save() PUTs memory and updates state', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ status: 'ok', memory: SAMPLE }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })),
    );

    await usePrinterMemoryStore.getState().save(SAMPLE);

    const state = usePrinterMemoryStore.getState();
    expect(state.memory).toEqual(SAMPLE);
    expect(state.error).toBeNull();
    expect(fetch).toHaveBeenCalledWith(
      '/api/printer-memory',
      expect.objectContaining({
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(SAMPLE),
      }),
    );
  });

  it('save() records an error on failure and keeps prior memory', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new Error('network down');
      }),
    );

    await usePrinterMemoryStore.getState().save(SAMPLE);

    const state = usePrinterMemoryStore.getState();
    expect(state.error).toBe('network down');
    expect(state.memory).toEqual(DEFAULT_PRINTER_MEMORY);
  });

  it('updateField updates one field and saves', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ status: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })),
    );

    usePrinterMemoryStore.setState({ memory: { ...DEFAULT_PRINTER_MEMORY, mainboard: 'Spider' } });
    await usePrinterMemoryStore.getState().updateField('probe', 'Voron Tap');

    const state = usePrinterMemoryStore.getState();
    expect(state.memory.mainboard).toBe('Spider');
    expect(state.memory.probe).toBe('Voron Tap');
    expect(state.memory.kinematics).toBe('');
  });
});
