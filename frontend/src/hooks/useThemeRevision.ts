import { useEffect, useState } from 'react';
import { subscribeTheme } from '../utils/theme';

/**
 * Re-render the caller whenever the color theme flips. Components that read
 * CSS vars at RENDER time (getComputedStyle-based, or props that receive a
 * resolved var like ReactFlow's Background color) are otherwise stuck with
 * the theme that was active when they last rendered (PR #50 B8).
 */
export function useThemeRevision(): number {
  const [revision, setRevision] = useState(0);
  useEffect(() => subscribeTheme(() => setRevision((r) => r + 1)), []);
  return revision;
}
