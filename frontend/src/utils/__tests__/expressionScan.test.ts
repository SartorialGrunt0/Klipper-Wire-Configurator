/**
 * D-15 parity: utils/expressionScan.ts must reproduce the pre-refactor
 * outputs of gcodeSimulator.ts's eight private scanner entry points.
 * Golden provenance: captured from the base-commit (5bc1dba) implementations
 * over 107 template expressions (80 verbatim from reference/**\/*.cfg plus
 * 27 hand-picked quote/bracket edge cases) = 1856 cases, plus 58 extra
 * call-site-shaped findTemplateExpressionEnd cases replayed from the same
 * base implementation (1914 cases total).
 */
import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  stripEnclosingParens,
  splitTopLevelByKeyword,
  splitTopLevelByCharacter,
  findTopLevelBinaryCharacter,
  findTopLevelOperator,
  extractBracketExpression,
  findTemplateExpressionEnd,
  isBalancedCallExpression,
} from '../expressionScan';
import * as expressionScanModule from '../expressionScan';

interface GoldenCase {
  fn: string;
  input: string;
  args: unknown[];
  output: unknown;
}

const golden = JSON.parse(
  readFileSync(
    path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures', 'expressionScanGolden.json'),
    'utf8',
  ),
) as GoldenCase[];

const runners: Record<string, (input: string, args: unknown[]) => unknown> = {
  stripEnclosingParens: (input) => stripEnclosingParens(input),
  splitTopLevelByKeyword: (input, [kw]) => splitTopLevelByKeyword(input, kw as 'and' | 'or' | 'else' | 'if'),
  splitTopLevelByCharacter: (input, [sep]) => splitTopLevelByCharacter(input, sep as string),
  findTopLevelBinaryCharacter: (input, [ops]) => findTopLevelBinaryCharacter(input, ops as string[]),
  findTopLevelOperator: (input, [ops]) => findTopLevelOperator(input, ops as string[]),
  extractBracketExpression: (input, [idx]) => extractBracketExpression(input, idx as number),
  findTemplateExpressionEnd: (input, [idx]) => findTemplateExpressionEnd(input, idx as number),
  isBalancedCallExpression: (input) => isBalancedCallExpression(input),
};

describe('expressionScan (D-15 golden parity)', () => {
  it('covers all eight scanner entry points and every module export', () => {
    const fns = new Set(golden.map((c) => c.fn));
    expect([...fns].sort()).toEqual(Object.keys(runners).sort());
    expect(Object.keys(expressionScanModule).sort()).toEqual(Object.keys(runners).sort());
  });

  it('findTemplateExpressionEnd cases include resolving call-site-shaped inputs', () => {
    const fte = golden.filter((c) => c.fn === 'findTemplateExpressionEnd');
    const resolving = fte.filter((c) => typeof c.output === 'number' && c.output !== -1);
    expect(resolving.length).toBeGreaterThanOrEqual(40);
    for (const c of resolving) {
      // Call-site shape: args[0] is the index right AFTER the opening '{'.
      const start = (c.args[0] as number) - 1;
      expect(c.input[start], `case ${JSON.stringify(c.input)} must open with '{'`).toBe('{');
      expect(c.output as number).toBeGreaterThan((c.args[0] as number) - 1);
    }
  });

  it('matches the pre-refactor golden outputs for every case', () => {
    const mismatches: string[] = [];
    for (const c of golden) {
      const runner = runners[c.fn];
      expect(runner, `unknown fn ${c.fn}`).toBeDefined();
      const actual = runner(c.input, c.args);
      if (JSON.stringify(actual) !== JSON.stringify(c.output)) {
        mismatches.push(`${c.fn}(${JSON.stringify(c.input)}, ${JSON.stringify(c.args)}): got ${JSON.stringify(actual)}, want ${JSON.stringify(c.output)}`);
      }
    }
    expect(mismatches.slice(0, 10)).toEqual([]);
    expect(mismatches.length).toBe(0);
  });
});
