import { describe, expect, it } from 'vitest';

import type { AppNode, ValidationStatus } from '@/types/graph';
import {
  getDirectNodeStatus,
  getSectionStatus,
  getSectionValidationKey,
} from '@/utils/nodeStatus';

function statuses(entries: Array<[string, ValidationStatus]>): Map<string, ValidationStatus> {
  return new Map(entries);
}

function node(type: string, data: Record<string, unknown>): AppNode {
  return { id: `${type}-1`, type, data } as unknown as AppNode;
}

describe('getSectionValidationKey', () => {
  it('keys by file and section header', () => {
    expect(getSectionValidationKey('printer.cfg', '[extruder]')).toBe('printer.cfg::[extruder]');
  });

  it('falls back to an empty file segment when no config file is given', () => {
    expect(getSectionValidationKey(undefined, '[probe]')).toBe('::[probe]');
  });
});

describe('getSectionStatus', () => {
  it('returns the mapped status for a known key', () => {
    const map = statuses([['a.cfg::[x]', 'error'], ['::[y]', 'warning']]);
    expect(getSectionStatus(map, 'a.cfg', '[x]')).toBe('error');
    expect(getSectionStatus(map, undefined, '[y]')).toBe('warning');
  });

  it('defaults to valid for unknown keys', () => {
    expect(getSectionStatus(statuses([]), 'a.cfg', '[missing]')).toBe('valid');
  });
});

describe('getDirectNodeStatus', () => {
  it('reads the section status for subComponent nodes with a file', () => {
    const map = statuses([['a.cfg::[x]', 'error']]);
    const n = node('subComponent', { sectionHeader: '[x]', configFile: 'a.cfg' });
    expect(getDirectNodeStatus(n, map)).toBe('error');
  });

  it('reads the section status for feature nodes and file-less sections', () => {
    const map = statuses([['::[f]', 'warning']]);
    expect(getDirectNodeStatus(node('feature', { sectionHeader: '[f]' }), map)).toBe('warning');
  });

  it('treats non-string section headers as valid', () => {
    const map = statuses([['::anything', 'error']]);
    expect(getDirectNodeStatus(node('subComponent', { sectionHeader: 7 }), map)).toBe('valid');
  });

  it('combines statuses across group children, honoring per-child files and the fallback', () => {
    const map = statuses([
      ['b.cfg::[a]', 'error'],
      ['g.cfg::[b]', 'warning'],
    ]);
    const n = node('group', {
      configFile: 'g.cfg',
      children: [
        { sectionHeader: '[a]', configFile: 'b.cfg' },
        { sectionHeader: '[b]' },
        { configFile: 'c.cfg' },
      ],
    });
    expect(getDirectNodeStatus(n, map)).toBe('error');
  });

  it('reports warning for a group whose worst child warns', () => {
    const map = statuses([['g.cfg::[b]', 'warning']]);
    const n = node('group', { configFile: 'g.cfg', children: [{ sectionHeader: '[b]' }] });
    expect(getDirectNodeStatus(n, map)).toBe('warning');
  });

  it('treats group nodes without usable children as valid', () => {
    expect(getDirectNodeStatus(node('group', {}), statuses([]))).toBe('valid');
    expect(getDirectNodeStatus(node('group', { children: 'nope' }), statuses([]))).toBe('valid');
    expect(getDirectNodeStatus(node('group', { children: [{ configFile: 'c.cfg' }] }), statuses([]))).toBe('valid');
  });

  it('ignores other node types', () => {
    expect(getDirectNodeStatus(node('hardware', { sectionHeader: '[x]' }), statuses([['::[x]', 'error']]))).toBe('valid');
  });
});
