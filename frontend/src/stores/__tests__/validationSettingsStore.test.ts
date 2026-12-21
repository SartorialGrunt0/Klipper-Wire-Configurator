import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ConfigFile, ValidationResult } from '@/types/config';
import { useConfigStore } from '@/stores/configStore';
import { useValidationSettingsStore } from '@/stores/validationSettingsStore';

const STORAGE_KEY = 'kwc.validation.settings';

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

const validateConfigMock = vi.fn(async (_cf: ConfigFile): Promise<ValidationResult> => ({
  has_errors: true,
  has_warnings: false,
  errors: [{
    severity: 'error',
    section: 'stepper_x',
    param: 'step_pin',
    message: 'boom',
    line_number: 1,
  }],
}));
const validateProjectMock = vi.fn(async (): Promise<Record<string, ValidationResult>> => ({}));

vi.mock('@/services/api', () => ({
  get validateConfig() { return validateConfigMock; },
  get validateProject() { return validateProjectMock; },
}));

const result: ValidationResult = {
  has_errors: true,
  has_warnings: false,
  errors: [{
    severity: 'error',
    section: 'stepper_x',
    param: '',
    message: 'boom',
    line_number: 1,
  }],
};

beforeEach(() => {
  validateConfigMock.mockClear();
  validateProjectMock.mockClear();
  useValidationSettingsStore.setState({
    enabled: true, showError: true, showWarning: true, showInfo: true,
  });
  useConfigStore.setState({
    configFiles: {
      'printer.cfg': { filename: 'printer.cfg', sections: [], includes: [], raw_text: '[stepper_x]' } as unknown as ConfigFile,
    },
    validation: { 'printer.cfg': result },
    validationText: { 'printer.cfg': '[stepper_x]' },
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('master validation toggle — store gating', () => {
  it('setValidation writes normally when enabled', () => {
    useConfigStore.getState().setValidation('a.cfg', result);
    expect(useConfigStore.getState().validation['a.cfg']).toBe(result);
  });

  it('setValidation refuses to seed findings when disabled', () => {
    useValidationSettingsStore.setState({ enabled: false });
    useConfigStore.getState().setValidation('a.cfg', result);
    expect(useConfigStore.getState().validation).toEqual({});
    expect(useConfigStore.getState().validationText).toEqual({});
  });

  it('revalidateFile skips the API call when disabled', async () => {
    useValidationSettingsStore.setState({ enabled: false });
    await useConfigStore.getState().revalidateFile('printer.cfg');
    expect(validateConfigMock).not.toHaveBeenCalled();
    expect(validateProjectMock).not.toHaveBeenCalled();
  });

  it('revalidateAll runs the API call when enabled', async () => {
    await useConfigStore.getState().revalidateAll();
    expect(validateConfigMock).toHaveBeenCalledTimes(1);
  });

  it('clearValidationState drops findings but keeps parse errors', () => {
    useConfigStore.setState({ textParseErrors: { 'printer.cfg': 'unparseable' } });
    useConfigStore.getState().clearValidationState();
    const s = useConfigStore.getState();
    expect(s.validation).toEqual({});
    expect(s.validationText).toEqual({});
    expect(s.textParseErrors['printer.cfg']).toBe('unparseable');
  });
});

describe('master toggle off mid-flight (deadline race)', () => {
  it('a validate response that lands AFTER toggle-off must not repopulate the map', async () => {
    let release!: (v: ValidationResult) => void;
    validateConfigMock.mockImplementationOnce(
      () => new Promise<ValidationResult>((res) => { release = res; }),
    );
    useConfigStore.setState({ validation: {}, validationText: {} });
    const inFlight = useConfigStore.getState().revalidateFile('printer.cfg');
    await new Promise((r) => setTimeout(r, 0)); // let the mock's Promise start
    // Toggle master OFF while the request is in flight (this is what
    // setEnabled does: persist + clear the maps).
    useValidationSettingsStore.setState({ enabled: false });
    useConfigStore.getState().clearValidationState();
    // The stale response now lands.
    release(result);
    await inFlight;
    const s = useConfigStore.getState();
    expect(s.validation).toEqual({});
    expect(s.validationText).toEqual({});
  });

  it('project validate results landing after toggle-off are discarded too', async () => {
    useConfigStore.setState({
      configFiles: {
        'a.cfg': { filename: 'a.cfg', sections: [], includes: [] } as unknown as ConfigFile,
        'b.cfg': { filename: 'b.cfg', sections: [], includes: [] } as unknown as ConfigFile,
      },
      validation: {},
      validationText: {},
    });
    let release!: (v: Record<string, ValidationResult>) => void;
    validateProjectMock.mockImplementationOnce(
      () => new Promise<Record<string, ValidationResult>>((res) => { release = res; }),
    );
    const inFlight = useConfigStore.getState().revalidateAll();
    await new Promise((r) => setTimeout(r, 0)); // let the mock's Promise start
    useValidationSettingsStore.setState({ enabled: false });
    useConfigStore.getState().clearValidationState();
    release({ 'a.cfg': result, 'b.cfg': result });
    await inFlight;
    expect(useConfigStore.getState().validation).toEqual({});
  });
});

describe('validation settings persistence', () => {
  it('setters update state and persist all four fields', () => {
    const map = installLocalStorage();

    useValidationSettingsStore.getState().setShowError(false);
    expect(useValidationSettingsStore.getState().showError).toBe(false);
    expect(JSON.parse(map.get(STORAGE_KEY)!)).toEqual({
      enabled: true, showError: false, showWarning: true, showInfo: true,
    });

    useValidationSettingsStore.getState().setShowWarning(false);
    useValidationSettingsStore.getState().setShowInfo(false);
    expect(JSON.parse(map.get(STORAGE_KEY)!)).toEqual({
      enabled: true, showError: false, showWarning: false, showInfo: false,
    });
  });

  it('setEnabled persists the toggle', () => {
    const map = installLocalStorage();
    useValidationSettingsStore.getState().setEnabled(false);
    expect(useValidationSettingsStore.getState().enabled).toBe(false);
    expect(JSON.parse(map.get(STORAGE_KEY)!).enabled).toBe(false);
  });

  it('setEnabled(false) clears cached validation through the real config store', async () => {
    installLocalStorage();
    expect(useConfigStore.getState().validation['printer.cfg']).toEqual(result);

    useValidationSettingsStore.getState().setEnabled(false);

    await vi.waitFor(() => {
      expect(useConfigStore.getState().validation).toEqual({});
      expect(useConfigStore.getState().validationText).toEqual({});
    });
  });

  it('setEnabled(true) revalidates the open project through the real config store', async () => {
    installLocalStorage();
    useValidationSettingsStore.setState({ enabled: false });
    useConfigStore.setState({ validation: {}, validationText: {} });
    validateConfigMock.mockClear();
    validateProjectMock.mockClear();

    useValidationSettingsStore.getState().setEnabled(true);

    await vi.waitFor(() => {
      expect(validateConfigMock.mock.calls.length + validateProjectMock.mock.calls.length)
        .toBeGreaterThan(0);
    });
  });

  it('swallows storage write failures (quota/private mode)', () => {
    const map = installLocalStorage();
    map.set(STORAGE_KEY, JSON.stringify({
      enabled: true, showError: true, showWarning: true, showInfo: true,
    }));
    const localStorageMock = {
      getItem: (key: string) => map.get(key) ?? null,
      setItem: () => { throw new Error('QuotaExceededError'); },
    };
    vi.stubGlobal('localStorage', localStorageMock);
    vi.stubGlobal('window', { localStorage: localStorageMock });

    expect(() => useValidationSettingsStore.getState().setShowInfo(false)).not.toThrow();
    expect(useValidationSettingsStore.getState().showInfo).toBe(false);
  });
});

describe('loadSettings at import time', () => {
  async function importStore(seed: string | null) {
    vi.resetModules();
    const map = installLocalStorage();
    if (seed !== null) map.set(STORAGE_KEY, seed);
    const mod = await import('@/stores/validationSettingsStore');
    return mod.useValidationSettingsStore.getState();
  }

  it('defaults when window is undefined', async () => {
    vi.resetModules();
    vi.unstubAllGlobals();
    const mod = await import('@/stores/validationSettingsStore');
    const s = mod.useValidationSettingsStore.getState();
    expect({
      enabled: s.enabled, showError: s.showError, showWarning: s.showWarning, showInfo: s.showInfo,
    }).toEqual({ enabled: true, showError: true, showWarning: true, showInfo: true });
  });

  it('defaults when nothing is stored', async () => {
    const s = await importStore(null);
    expect({ enabled: s.enabled, showError: s.showError, showWarning: s.showWarning, showInfo: s.showInfo })
      .toEqual({ enabled: true, showError: true, showWarning: true, showInfo: true });
  });

  it('restores a full stored payload', async () => {
    const s = await importStore(JSON.stringify({
      enabled: false, showError: false, showWarning: true, showInfo: false,
    }));
    expect({ enabled: s.enabled, showError: s.showError, showWarning: s.showWarning, showInfo: s.showInfo })
      .toEqual({ enabled: false, showError: false, showWarning: true, showInfo: false });
  });

  it('uses !== false so missing fields default to true', async () => {
    const s = await importStore(JSON.stringify({ enabled: false }));
    expect({ enabled: s.enabled, showError: s.showError, showWarning: s.showWarning, showInfo: s.showInfo })
      .toEqual({ enabled: false, showError: true, showWarning: true, showInfo: true });
  });

  it('defaults on corrupt JSON', async () => {
    const s = await importStore('{bad');
    expect({ enabled: s.enabled, showError: s.showError, showWarning: s.showWarning, showInfo: s.showInfo })
      .toEqual({ enabled: true, showError: true, showWarning: true, showInfo: true });
  });

  it('defaults when localStorage.getItem throws', async () => {
    vi.resetModules();
    const localStorageMock = {
      getItem: () => { throw new Error('SecurityError'); },
      setItem: () => {},
    };
    vi.stubGlobal('localStorage', localStorageMock);
    vi.stubGlobal('window', { localStorage: localStorageMock });
    const mod = await import('@/stores/validationSettingsStore');
    const s = mod.useValidationSettingsStore.getState();
    expect({ enabled: s.enabled, showError: s.showError, showWarning: s.showWarning, showInfo: s.showInfo })
      .toEqual({ enabled: true, showError: true, showWarning: true, showInfo: true });
  });
});
