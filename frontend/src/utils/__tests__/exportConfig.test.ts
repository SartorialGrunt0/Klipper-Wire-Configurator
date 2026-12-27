import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { ConfigFile } from '@/types/config';
import { exportConfigText, exportConfigTextWithFallback } from '../exportConfig';
import * as api from '@/services/api';

vi.mock('@/services/api', () => ({
  exportConfig: vi.fn(),
}));

const CF: ConfigFile = {
  filename: 'printer.cfg',
  sections: [],
  includes: [],
  header_comments: [],
  raw_text: '[printer]\n',
};

const mockedExport = vi.mocked(api.exportConfig);

beforeEach(() => {
  mockedExport.mockReset();
});

describe('exportConfigText', () => {
  it('returns the backend export text', async () => {
    mockedExport.mockResolvedValue('# exported');
    await expect(exportConfigText(CF)).resolves.toBe('# exported');
    expect(mockedExport).toHaveBeenCalledWith(CF);
  });

  it('propagates backend errors', async () => {
    mockedExport.mockRejectedValue(new Error('offline'));
    await expect(exportConfigText(CF)).rejects.toThrow('offline');
  });
});

describe('exportConfigTextWithFallback', () => {
  it('uses the backend text when it answers', async () => {
    mockedExport.mockResolvedValue('[printer]\n');
    const fallback = vi.fn(() => 'FALLBACK');
    await expect(exportConfigTextWithFallback(CF, fallback)).resolves.toEqual({
      text: '[printer]\n',
      usedFallback: false,
    });
    expect(fallback).not.toHaveBeenCalled();
  });

  it('falls back to re-serialization when the backend fails', async () => {
    mockedExport.mockRejectedValue(new Error('offline'));
    const fallback = vi.fn(() => 'FALLBACK');
    await expect(exportConfigTextWithFallback(CF, fallback)).resolves.toEqual({
      text: 'FALLBACK',
      usedFallback: true,
    });
    expect(fallback).toHaveBeenCalledWith(CF);
  });

  it('returns an empty text without calling the backend for a missing config', async () => {
    const fallback = vi.fn(() => 'FALLBACK');
    await expect(exportConfigTextWithFallback(undefined, fallback)).resolves.toEqual({
      text: '',
      usedFallback: false,
    });
    expect(mockedExport).not.toHaveBeenCalled();
    expect(fallback).not.toHaveBeenCalled();
  });
});
