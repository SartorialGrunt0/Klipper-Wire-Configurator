import { describe, expect, it } from 'vitest';
import { loadReferenceDoc, resetReferenceDocCache } from '../referenceDocCache';

describe('loadReferenceDoc', () => {
  it('resolves a second call from cache without calling the loader again', async () => {
    resetReferenceDocCache();
    let calls = 0;
    const loader = async () => {
      calls += 1;
      return { content: '# ref', source: 'installed' as const };
    };
    const first = await loadReferenceDoc(loader);
    const second = await loadReferenceDoc(loader);
    expect(first.content).toBe('# ref');
    expect(second).toEqual(first);
    expect(calls).toBe(1);
  });

  it('shares one in-flight load between concurrent callers', async () => {
    resetReferenceDocCache();
    let calls = 0;
    const loader = () => {
      calls += 1;
      return new Promise<{ content: string; source: 'installed' }>((resolve) =>
        setTimeout(() => resolve({ content: '# shared', source: 'installed' }), 10),
      );
    };
    const [a, b] = await Promise.all([loadReferenceDoc(loader), loadReferenceDoc(loader)]);
    expect(a).toEqual({ content: '# shared', source: 'installed' });
    expect(b).toEqual(a);
    expect(calls).toBe(1);
  });

  it('retries through a failed load instead of caching the failure', async () => {
    resetReferenceDocCache();
    let calls = 0;
    const loader = async () => {
      calls += 1;
      if (calls === 1) throw new Error('backend down');
      return { content: '# recovered', source: 'bundled' as const };
    };
    await expect(loadReferenceDoc(loader)).rejects.toThrow('backend down');
    const retry = await loadReferenceDoc(loader);
    expect(retry).toEqual({ content: '# recovered', source: 'bundled' });
    expect(calls).toBe(2);
  });
});
