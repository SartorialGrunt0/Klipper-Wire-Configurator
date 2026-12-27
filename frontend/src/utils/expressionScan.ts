/**
 * Quote-aware scanning primitives for Jinja-like template expressions.
 * Extracted verbatim from gcodeSimulator.ts (D-15); the eight entry points
 * share the quote state machine and are pinned to the pre-refactor outputs
 * by the committed golden fixture (expressionScanGolden.json).
 */

interface QuoteState {
  single: boolean;
  double: boolean;
}

function createQuoteState(): QuoteState {
  return { single: false, double: false };
}

function isWordBoundary(char: string | undefined): boolean {
  return !char || /[^A-Za-z0-9_]/.test(char);
}

/**
 * Feed one character to the quote state machine. Returns true when the
 * character is a quote delimiter or sits inside a quoted span — the caller
 * must `continue` without applying structural (paren/bracket/brace/operator)
 * handling.
 */
function scanQuote(state: QuoteState, char: string | undefined): boolean {
  if (char === "'" && !state.double) {
    state.single = !state.single;
    return true;
  }
  if (char === '"' && !state.single) {
    state.double = !state.double;
    return true;
  }
  return state.single || state.double;
}

export function stripEnclosingParens(expression: string): string {
  let trimmed = expression.trim();
  while (trimmed.startsWith('(') && trimmed.endsWith(')')) {
    let depth = 0;
    const quotes = createQuoteState();
    let closesAtEnd = true;

    for (let index = 0; index < trimmed.length; index += 1) {
      const char = trimmed[index];
      if (scanQuote(quotes, char)) {
        continue;
      }
      if (char === '(') depth += 1;
      if (char === ')') {
        depth -= 1;
        if (depth === 0 && index < trimmed.length - 1) {
          closesAtEnd = false;
          break;
        }
      }
    }

    if (!closesAtEnd || depth !== 0) {
      break;
    }
    trimmed = trimmed.slice(1, -1).trim();
  }
  return trimmed;
}

export function splitTopLevelByKeyword(expression: string, keyword: 'and' | 'or' | 'else' | 'if'): string[] {
  const parts: string[] = [];
  let start = 0;
  let depthParen = 0;
  let depthBracket = 0;
  let depthBrace = 0;
  const quotes = createQuoteState();

  for (let index = 0; index < expression.length; index += 1) {
    const char = expression[index];
    if (scanQuote(quotes, char)) {
      continue;
    }

    if (char === '(') depthParen += 1;
    if (char === ')') depthParen -= 1;
    if (char === '[') depthBracket += 1;
    if (char === ']') depthBracket -= 1;
    if (char === '{') depthBrace += 1;
    if (char === '}') depthBrace -= 1;

    if (depthParen !== 0 || depthBracket !== 0 || depthBrace !== 0) {
      continue;
    }

    if (
      expression.slice(index, index + keyword.length).toLowerCase() === keyword
      && isWordBoundary(expression[index - 1])
      && isWordBoundary(expression[index + keyword.length])
    ) {
      parts.push(expression.slice(start, index).trim());
      start = index + keyword.length;
      index += keyword.length - 1;
    }
  }

  if (parts.length === 0) {
    return [expression.trim()];
  }

  parts.push(expression.slice(start).trim());
  return parts;
}

export function splitTopLevelByCharacter(expression: string, separator: string): string[] {
  const parts: string[] = [];
  let start = 0;
  let depthParen = 0;
  let depthBracket = 0;
  let depthBrace = 0;
  const quotes = createQuoteState();

  for (let index = 0; index < expression.length; index += 1) {
    const char = expression[index];
    if (scanQuote(quotes, char)) {
      continue;
    }

    if (char === '(') depthParen += 1;
    if (char === ')') depthParen -= 1;
    if (char === '[') depthBracket += 1;
    if (char === ']') depthBracket -= 1;
    if (char === '{') depthBrace += 1;
    if (char === '}') depthBrace -= 1;

    if (depthParen === 0 && depthBracket === 0 && depthBrace === 0 && char === separator) {
      parts.push(expression.slice(start, index).trim());
      start = index + 1;
    }
  }

  if (parts.length === 0) {
    return [expression.trim()];
  }

  parts.push(expression.slice(start).trim());
  return parts;
}

export function findTopLevelBinaryCharacter(expression: string, operators: string[]): { index: number; operator: string } | null {
  let depthParen = 0;
  let depthBracket = 0;
  let depthBrace = 0;
  const quotes = createQuoteState();

  for (let index = expression.length - 1; index >= 0; index -= 1) {
    const char = expression[index];
    if (scanQuote(quotes, char)) {
      continue;
    }

    if (char === ')') depthParen += 1;
    if (char === '(') depthParen -= 1;
    if (char === ']') depthBracket += 1;
    if (char === '[') depthBracket -= 1;
    if (char === '}') depthBrace += 1;
    if (char === '{') depthBrace -= 1;

    if (depthParen !== 0 || depthBracket !== 0 || depthBrace !== 0 || !operators.includes(char)) {
      continue;
    }

    if (index === 0) {
      continue;
    }

    const previous = expression.slice(0, index).trimEnd().slice(-1);
    if (!previous || '([{,+-*/%<>=:'.includes(previous)) {
      continue;
    }

    return { index, operator: char };
  }

  return null;
}

export function findTopLevelOperator(expression: string, operators: string[]): { index: number; operator: string } | null {
  let depthParen = 0;
  let depthBracket = 0;
  let depthBrace = 0;
  const quotes = createQuoteState();

  for (let index = 0; index < expression.length; index += 1) {
    const char = expression[index];
    if (scanQuote(quotes, char)) {
      continue;
    }

    if (char === '(') depthParen += 1;
    if (char === ')') depthParen -= 1;
    if (char === '[') depthBracket += 1;
    if (char === ']') depthBracket -= 1;
    if (char === '{') depthBrace += 1;
    if (char === '}') depthBrace -= 1;

    if (depthParen !== 0 || depthBracket !== 0 || depthBrace !== 0) {
      continue;
    }

    const match = operators.find((operator) => expression.slice(index, index + operator.length) === operator);
    if (match) {
      return { index, operator: match };
    }
  }

  return null;
}

export function extractBracketExpression(expression: string, startIndex: number): { content: string; nextIndex: number } | null {
  let depth = 0;
  const quotes = createQuoteState();

  for (let index = startIndex; index < expression.length; index += 1) {
    const char = expression[index];
    if (scanQuote(quotes, char)) {
      continue;
    }

    if (char === '[') {
      depth += 1;
    } else if (char === ']') {
      depth -= 1;
      if (depth === 0) {
        return {
          content: expression.slice(startIndex + 1, index),
          nextIndex: index + 1,
        };
      }
    }
  }

  return null;
}

export function findTemplateExpressionEnd(line: string, startIndex: number): number {
  let depthParen = 0;
  let depthBracket = 0;
  let depthBrace = 0;
  const quotes = createQuoteState();

  for (let index = startIndex; index < line.length; index += 1) {
    const char = line[index];
    if (scanQuote(quotes, char)) {
      continue;
    }

    if (char === '(') depthParen += 1;
    if (char === ')') depthParen -= 1;
    if (char === '[') depthBracket += 1;
    if (char === ']') depthBracket -= 1;
    if (char === '{') depthBrace += 1;
    if (char === '}') {
      if (depthBrace === 0 && depthParen === 0 && depthBracket === 0) {
        return index;
      }
      depthBrace -= 1;
    }
  }

  return -1;
}

export function isBalancedCallExpression(expression: string): boolean {
  let depth = 0;
  const quotes = createQuoteState();

  for (let index = 0; index < expression.length; index += 1) {
    const char = expression[index];
    if (scanQuote(quotes, char)) {
      continue;
    }
    if (char === '(') depth += 1;
    if (char === ')') {
      depth -= 1;
      if (depth === 0 && index < expression.length - 1) {
        return false;
      }
    }
  }

  return depth === 0;
}
