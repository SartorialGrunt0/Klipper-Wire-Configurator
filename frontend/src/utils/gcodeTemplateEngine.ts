/**
 * Template-engine primitives for the macro G-code simulator (LF-F3 split out
 * of gcodeSimulator.ts, move-only): the Jinja-like tokenizer, expression and
 * directive evaluators, renderer helpers, and the static/printer context
 * builders they consume. PlannerState is threaded through as a parameter
 * type; this module imports nothing from gcodeSimulator (one-way dependency).
 */
import type { ConfigFile } from '../types/config';
import type { MachineProfile, MacroSourceItem } from '../types/macroDesigner';
import { parseMacroVariables } from './macroDesigner';
import {
  extractBracketExpression,
  findTopLevelBinaryCharacter,
  findTopLevelOperator,
  findTemplateExpressionEnd,
  isBalancedCallExpression,
  splitTopLevelByCharacter,
  splitTopLevelByKeyword,
  stripEnclosingParens,
} from './expressionScan';

type PlannerSavedState = {
  absoluteMoves: boolean;
  absoluteExtrusion: boolean;
};

export type PlannerState = {
  homedAxes: Set<'X' | 'Y' | 'Z'>;
  absoluteMoves: boolean;
  absoluteExtrusion: boolean;
  bedCurrent: number;
  bedTarget: number;
  fanSpeed: number;
  nozzleCurrent: number;
  nozzleTarget: number;
  activeExtruder: string;
  isPaused: boolean;
  savedStates: Record<string, PlannerSavedState>;
  macroVariables: Record<string, Record<string, unknown>>;
  saveVariables: Record<string, unknown>;
};

export type MacroInvocationContext = {
  params: Record<string, string>;
  rawparams: string;
  locals: Record<string, unknown>;
};

export type TemplateStaticContext = {
  printerObjects: Record<string, unknown>;
  configSections: Record<string, unknown>;
  machineBounds?: {
    axis_minimum: Record<string, number>;
    axis_maximum: Record<string, number>;
  };
  homePosition?: Record<string, number>;
  livePosition?: () => { x: number; y: number; z: number; e: number };
};

type TemplateLineSegment =
  | { kind: 'text'; text: string }
  | { kind: 'directive'; directive: string }
  | { kind: 'comment'; comment: string };

export type NumberedTemplateLine = {
  text: string;
  lineNumber: number;
};

const TEMPLATE_UNRESOLVED = Symbol('template-unresolved');
const HOT_EXTRUDER_THRESHOLD_C = 170;
export const DEFAULT_EXTRUDER_NAME = 'extruder';

export function isUnresolved(value: unknown): value is typeof TEMPLATE_UNRESOLVED {
  return value === TEMPLATE_UNRESOLVED;
}

export function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

export function setContextVariants(target: Record<string, unknown>, key: string, value: unknown) {
  if (!key) return;
  target[key] = value;
  const lower = key.toLowerCase();
  const upper = key.toUpperCase();
  if (!(lower in target)) {
    target[lower] = value;
  }
  if (!(upper in target)) {
    target[upper] = value;
  }
}

export function parseConfiguredValue(value: string): unknown {
  const trimmed = value.trim();
  if (!trimmed) return '';
  if ((trimmed.startsWith('"') && trimmed.endsWith('"')) || (trimmed.startsWith("'") && trimmed.endsWith("'"))) {
    return trimmed.slice(1, -1);
  }
  if (/^(true|false)$/i.test(trimmed)) {
    return trimmed.toLowerCase() === 'true';
  }
  if (/^(none|null)$/i.test(trimmed)) {
    return null;
  }
  const numeric = Number(trimmed);
  if (Number.isFinite(numeric)) {
    return numeric;
  }
  return trimmed;
}

export function buildMacroVariableContext(variables: string): Record<string, unknown> {
  return parseMacroVariables(variables).reduce<Record<string, unknown>>((context, param) => {
    if (param.is_commented_out || !param.key.startsWith('variable_')) {
      return context;
    }
    const variableName = param.key.slice('variable_'.length);
    if (!variableName) {
      return context;
    }
    setContextVariants(context, variableName, parseConfiguredValue(param.value));
    return context;
  }, {});
}

function buildConfigSectionContext(section: ConfigFile['sections'][number]): Record<string, unknown> {
  return section.params.reduce<Record<string, unknown>>((context, param) => {
    if (param.is_commented_out || param.key === '_comment_') {
      return context;
    }
    setContextVariants(context, param.key, parseConfiguredValue(param.value));
    return context;
  }, {});
}

export function buildTemplateStaticContext(
  allMacros: MacroSourceItem[],
  configFiles?: Record<string, ConfigFile>,
  profile?: MachineProfile,
  livePosition?: () => { x: number; y: number; z: number; e: number },
): TemplateStaticContext {
  const printerObjects: Record<string, unknown> = {};
  const configSections: Record<string, unknown> = {};

  const machineBounds = profile
    ? {
        axis_minimum: { x: profile.minX, y: profile.minY, z: profile.minZ },
        axis_maximum: { x: profile.maxX, y: profile.maxY, z: profile.maxZ },
      }
    : undefined;
  const homePosition = profile
    ? { x: profile.homeX, y: profile.homeY, z: profile.homeZ }
    : undefined;

  if (configFiles) {
    Object.values(configFiles).forEach((configFile) => {
      configFile.sections.forEach((section) => {
        const sectionContext = buildConfigSectionContext(section);
        setContextVariants(configSections, section.full_header, sectionContext);
        setContextVariants(printerObjects, section.full_header, sectionContext);
        if (!(section.section_type in printerObjects)) {
          setContextVariants(printerObjects, section.section_type, sectionContext);
        }
      });
    });
  }

  allMacros.forEach((macro) => {
    const macroKey = `gcode_macro ${macro.title}`;
    const macroContext = {
      ...asRecord(printerObjects[macroKey]),
      ...buildMacroVariableContext(macro.variables),
    };
    setContextVariants(printerObjects, macroKey, macroContext);
    setContextVariants(configSections, macroKey, {
      ...asRecord(configSections[macroKey]),
      ...macroContext,
    });
  });

  return { printerObjects, configSections, machineBounds, homePosition, livePosition };
}

export const HOMING_AXES: Array<'X' | 'Y' | 'Z'> = ['X', 'Y', 'Z'];

function getHomedAxesString(homedAxes: Set<'X' | 'Y' | 'Z'>): string {
  return HOMING_AXES.filter((axis) => homedAxes.has(axis)).map((axis) => axis.toLowerCase()).join('');
}

function coerceBoolean(value: unknown): boolean | null {
  if (isUnresolved(value)) {
    return null;
  }
  return Boolean(value);
}

function asComparableNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return value;
  }
  if (typeof value === 'boolean') {
    return value ? 1 : 0;
  }
  if (typeof value === 'string' && value.trim() !== '') {
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric : null;
  }
  return null;
}

function compareTemplateValues(left: unknown, right: unknown, operator: string): boolean {
  const leftNumeric = asComparableNumber(left);
  const rightNumeric = asComparableNumber(right);

  if (leftNumeric !== null && rightNumeric !== null) {
    switch (operator) {
      case '==':
        return leftNumeric === rightNumeric;
      case '!=':
        return leftNumeric !== rightNumeric;
      case '>=':
        return leftNumeric >= rightNumeric;
      case '<=':
        return leftNumeric <= rightNumeric;
      case '>':
        return leftNumeric > rightNumeric;
      case '<':
        return leftNumeric < rightNumeric;
      default:
        return false;
    }
  }

  const leftValue = String(left ?? '');
  const rightValue = String(right ?? '');
  switch (operator) {
    case '==':
      return leftValue === rightValue;
    case '!=':
      return leftValue !== rightValue;
    case '>=':
      return leftValue >= rightValue;
    case '<=':
      return leftValue <= rightValue;
    case '>':
      return leftValue > rightValue;
    case '<':
      return leftValue < rightValue;
    default:
      return false;
  }
}

function evaluateMembership(left: unknown, right: unknown): boolean | null {
  if (isUnresolved(left) || isUnresolved(right) || right == null) {
    return null;
  }
  if (typeof right === 'string') {
    return right.includes(String(left));
  }
  if (Array.isArray(right)) {
    return right.some((entry) => entry === left || String(entry) === String(left));
  }
  if (typeof right === 'object' && typeof left === 'string') {
    return Object.prototype.hasOwnProperty.call(right, left)
      || Object.prototype.hasOwnProperty.call(right, left.toLowerCase())
      || Object.prototype.hasOwnProperty.call(right, left.toUpperCase());
  }
  return null;
}

function buildTemplatePrinterContext(
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
): Record<string, unknown> {
  const printer = {
    ...staticContext.printerObjects,
  };

  setContextVariants(printer, 'toolhead', {
    ...asRecord(printer.toolhead),
    homed_axes: getHomedAxesString(plannerState.homedAxes),
    home_axes: getHomedAxesString(plannerState.homedAxes),
    extruder: plannerState.activeExtruder,
    ...(staticContext.livePosition ? { position: staticContext.livePosition() } : {}),
    ...(staticContext.machineBounds
      ? {
          axis_minimum: staticContext.machineBounds.axis_minimum,
          axis_maximum: staticContext.machineBounds.axis_maximum,
        }
      : {}),
  });
  setContextVariants(printer, 'gcode_move', {
    ...asRecord(printer.gcode_move),
    absolute_coordinates: plannerState.absoluteMoves,
    absolute_extrude: plannerState.absoluteExtrusion,
    ...(staticContext.homePosition ? { homing_origin: staticContext.homePosition } : {}),
  });
  setContextVariants(printer, 'print_stats', {
    ...asRecord(printer.print_stats),
    state: 'standby',
    info: {
      ...asRecord(asRecord(printer.print_stats).info),
      current_layer: null,
      current_speed: 0,
    },
  });
  setContextVariants(printer, 'idle_timeout', {
    ...asRecord(printer.idle_timeout),
    state: 'Idle',
  });
  setContextVariants(printer, 'quad_gantry_level', {
    ...asRecord(printer.quad_gantry_level),
    applied: false,
  });
  setContextVariants(printer, 'fan', {
    ...asRecord(printer.fan),
    speed: plannerState.fanSpeed,
  });
  setContextVariants(printer, 'heater_bed', {
    ...asRecord(printer.heater_bed),
    target: plannerState.bedTarget,
    temperature: plannerState.bedCurrent,
  });
  setContextVariants(printer, 'pause_resume', {
    ...asRecord(printer.pause_resume),
    is_paused: plannerState.isPaused,
  });
  setContextVariants(printer, 'save_variables', {
    ...asRecord(printer.save_variables),
    variables: {
      ...asRecord(asRecord(printer.save_variables).variables),
      ...plannerState.saveVariables,
    },
  });
  setContextVariants(printer, 'configfile', {
    ...asRecord(printer.configfile),
    config: staticContext.configSections,
    // Real Klipper exposes settings via printer.configfile.settings
    // (e.g. printer.configfile.settings.printer.max_velocity).
    settings: staticContext.configSections,
  });

  if (plannerState.activeExtruder) {
    const activeExtruderState = {
      ...asRecord(printer[plannerState.activeExtruder]),
      can_extrude: plannerState.nozzleCurrent >= HOT_EXTRUDER_THRESHOLD_C,
      target: plannerState.nozzleTarget,
      temperature: plannerState.nozzleCurrent,
    };
    setContextVariants(printer, plannerState.activeExtruder, activeExtruderState);
    if (plannerState.activeExtruder === DEFAULT_EXTRUDER_NAME) {
      setContextVariants(printer, 'extruder0', {
        ...asRecord(printer.extruder0),
        ...activeExtruderState,
      });
    }
  }

  Object.entries(plannerState.macroVariables).forEach(([macroKey, values]) => {
    setContextVariants(printer, macroKey, {
      ...asRecord(printer[macroKey]),
      ...values,
    });
  });

  return printer;
}

function getPropertyValue(container: unknown, key: string | number): unknown {
  if (isUnresolved(container) || container == null) {
    return TEMPLATE_UNRESOLVED;
  }
  if (Array.isArray(container)) {
    const index = typeof key === 'number' ? key : Number(key);
    return Number.isInteger(index) && index >= 0 && index < container.length
      ? container[index]
      : TEMPLATE_UNRESOLVED;
  }
  if (typeof container !== 'object') {
    return TEMPLATE_UNRESOLVED;
  }

  const record = container as Record<string, unknown>;
  const exactKey = String(key);
  if (Object.prototype.hasOwnProperty.call(record, exactKey)) {
    return record[exactKey];
  }
  const upperKey = exactKey.toUpperCase();
  if (Object.prototype.hasOwnProperty.call(record, upperKey)) {
    return record[upperKey];
  }
  const lowerKey = exactKey.toLowerCase();
  if (Object.prototype.hasOwnProperty.call(record, lowerKey)) {
    return record[lowerKey];
  }
  return TEMPLATE_UNRESOLVED;
}

function resolveReference(
  expression: string,
  invocation: MacroInvocationContext,
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
): unknown {
  const rootMatch = expression.match(/^([A-Za-z_][A-Za-z0-9_]*)/);
  if (!rootMatch) {
    return TEMPLATE_UNRESOLVED;
  }

  const rootName = rootMatch[1];
  let current: unknown;
  if (Object.prototype.hasOwnProperty.call(invocation.locals, rootName)) {
    current = invocation.locals[rootName];
  } else if (rootName === 'params') {
    current = invocation.params;
  } else if (rootName === 'rawparams') {
    current = invocation.rawparams;
  } else if (rootName === 'printer') {
    current = buildTemplatePrinterContext(plannerState, staticContext);
  } else {
    return TEMPLATE_UNRESOLVED;
  }

  let index = rootMatch[0].length;
  while (index < expression.length) {
    const char = expression[index];
    if (/\s/.test(char)) {
      index += 1;
      continue;
    }
    if (char === '.') {
      const propertyMatch = expression.slice(index + 1).match(/^([A-Za-z_][A-Za-z0-9_]*)/);
      if (!propertyMatch) {
        return TEMPLATE_UNRESOLVED;
      }
      current = getPropertyValue(current, propertyMatch[1]);
      index += 1 + propertyMatch[1].length;
      continue;
    }
    if (char === '[') {
      const bracket = extractBracketExpression(expression, index);
      if (!bracket) {
        return TEMPLATE_UNRESOLVED;
      }
      const key = evaluateTemplateExpression(bracket.content, invocation, plannerState, staticContext);
      if (isUnresolved(key)) {
        return TEMPLATE_UNRESOLVED;
      }
      current = getPropertyValue(current, typeof key === 'number' ? key : String(key));
      index = bracket.nextIndex;
      continue;
    }
    return TEMPLATE_UNRESOLVED;
  }

  return current;
}

function applyTemplateFilter(
  value: unknown,
  filterExpression: string,
  invocation: MacroInvocationContext,
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
): unknown {
  const match = filterExpression.match(/^([A-Za-z_][A-Za-z0-9_]*)(?:\((.*)\))?$/);
  if (!match) {
    return value;
  }

  const [, filterName, rawArgs] = match;
  switch (filterName) {
    case 'default': {
      if (!isUnresolved(value) && value !== undefined && value !== null && value !== '') {
        return value;
      }
      if (!rawArgs) {
        return value;
      }
      return evaluateTemplateExpression(rawArgs.trim(), invocation, plannerState, staticContext);
    }
    case 'int': {
      const numeric = Number.parseInt(String(isUnresolved(value) ? '' : value), 10);
      return Number.isFinite(numeric) ? numeric : 0;
    }
    case 'float': {
      const numeric = Number.parseFloat(String(isUnresolved(value) ? '' : value));
      return Number.isFinite(numeric) ? numeric : 0;
    }
    case 'lower':
      return String(isUnresolved(value) ? '' : value).toLowerCase();
    case 'upper':
      return String(isUnresolved(value) ? '' : value).toUpperCase();
    case 'abs': {
      const numeric = Number(isUnresolved(value) ? NaN : value);
      return Number.isFinite(numeric) ? Math.abs(numeric) : value;
    }
    default:
      return value;
  }
}

function evaluateValueExpression(
  expression: string,
  invocation: MacroInvocationContext,
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
): unknown {
  const parts = splitTopLevelByCharacter(expression.trim(), '|');
  const baseExpression = parts[0];
  let value: unknown;

  if (baseExpression === '{}') {
    value = {};
  } else if (baseExpression === '[]') {
    value = [];
  } else if (baseExpression.startsWith('[') && baseExpression.endsWith(']')) {
    const inner = baseExpression.slice(1, -1).trim();
    value = inner
      ? splitTopLevelByCharacter(inner, ',').map((part) => evaluateTemplateExpression(part, invocation, plannerState, staticContext))
      : [];
  } else if (baseExpression.startsWith('(') && baseExpression.endsWith(')') && splitTopLevelByCharacter(baseExpression.slice(1, -1), ',').length > 1) {
    const inner = baseExpression.slice(1, -1).trim();
    value = inner
      ? splitTopLevelByCharacter(inner, ',').map((part) => evaluateTemplateExpression(part, invocation, plannerState, staticContext))
      : [];
  } else if ((baseExpression.startsWith('"') && baseExpression.endsWith('"')) || (baseExpression.startsWith("'") && baseExpression.endsWith("'"))) {
    value = baseExpression.slice(1, -1);
  } else if (/^-?\d+(?:\.\d+)?$/.test(baseExpression)) {
    value = Number(baseExpression);
  } else if (/^(true|false)$/i.test(baseExpression)) {
    value = baseExpression.toLowerCase() === 'true';
  } else if (/^(none|null)$/i.test(baseExpression)) {
    value = null;
  } else {
    const functionMatch = baseExpression.match(/^([A-Za-z_][A-Za-z0-9_]*)\((.*)\)$/);
    value = functionMatch && isBalancedCallExpression(baseExpression)
      ? evaluateTemplateCall(functionMatch[1], functionMatch[2], invocation, plannerState, staticContext)
      : resolveReference(baseExpression, invocation, plannerState, staticContext);
  }

  return parts.slice(1).reduce<unknown>((current, filterExpression) => (
    applyTemplateFilter(current, filterExpression, invocation, plannerState, staticContext)
  ), value);
}

export function evaluateTemplateExpression(
  expression: string,
  invocation: MacroInvocationContext,
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
): unknown {
  const originalTrimmed = expression.trim();
  const trimmed = originalTrimmed.startsWith('(')
    && originalTrimmed.endsWith(')')
    && splitTopLevelByCharacter(originalTrimmed.slice(1, -1), ',').length > 1
    ? originalTrimmed
    : stripEnclosingParens(originalTrimmed);
  if (!trimmed) {
    return TEMPLATE_UNRESOLVED;
  }

  // Inline ternary: <true> if <cond> else <false> — split on a top-level
  // 'else' first (shortest match so nested ternaries keep their own), then
  // find the top-level 'if' in the true-branch.
  const elseParts = splitTopLevelByKeyword(trimmed, 'else');
  if (elseParts.length > 1) {
    const trueExpression = elseParts[0];
    const falseExpression = elseParts.slice(1).join(' else ');
    const ifParts = splitTopLevelByKeyword(trueExpression, 'if');
    if (ifParts.length > 1) {
      const condition = ifParts[ifParts.length - 1];
      const trueValueExpression = ifParts.slice(0, ifParts.length - 1).join(' if ');
      const conditionValue = evaluateTemplateExpression(condition, invocation, plannerState, staticContext);
      const conditionBoolean = coerceBoolean(conditionValue);
      if (conditionBoolean === null) {
        return TEMPLATE_UNRESOLVED;
      }
      return conditionBoolean
        ? evaluateTemplateExpression(trueValueExpression, invocation, plannerState, staticContext)
        : evaluateTemplateExpression(falseExpression, invocation, plannerState, staticContext);
    }
  }

  const orParts = splitTopLevelByKeyword(trimmed, 'or');
  if (orParts.length > 1) {
    let hasUnresolvedBranch = false;
    for (const part of orParts) {
      const value = evaluateTemplateExpression(part, invocation, plannerState, staticContext);
      const booleanValue = coerceBoolean(value);
      if (booleanValue === true) {
        return true;
      }
      if (booleanValue === null) {
        hasUnresolvedBranch = true;
      }
    }
    return hasUnresolvedBranch ? TEMPLATE_UNRESOLVED : false;
  }

  const andParts = splitTopLevelByKeyword(trimmed, 'and');
  if (andParts.length > 1) {
    let hasUnresolvedBranch = false;
    for (const part of andParts) {
      const value = evaluateTemplateExpression(part, invocation, plannerState, staticContext);
      const booleanValue = coerceBoolean(value);
      if (booleanValue === false) {
        return false;
      }
      if (booleanValue === null) {
        hasUnresolvedBranch = true;
      }
    }
    return hasUnresolvedBranch ? TEMPLATE_UNRESOLVED : true;
  }

  const definedOperator = findTopLevelOperator(trimmed, [' is not defined', ' is defined']);
  if (definedOperator) {
    const left = evaluateValueExpression(trimmed.slice(0, definedOperator.index).trim(), invocation, plannerState, staticContext);
    const isDefined = !isUnresolved(left);
    return definedOperator.operator.includes('not') ? !isDefined : isDefined;
  }

  const noneOperator = findTopLevelOperator(trimmed, [' is not none', ' is none']);
  if (noneOperator) {
    const left = evaluateValueExpression(trimmed.slice(0, noneOperator.index).trim(), invocation, plannerState, staticContext);
    const isNone = left === null || isUnresolved(left);
    return noneOperator.operator.includes('not') ? !isNone : isNone;
  }

  const membershipOperator = findTopLevelOperator(trimmed, [' not in ', ' in ']);
  if (membershipOperator) {
    const left = evaluateTemplateExpression(trimmed.slice(0, membershipOperator.index).trim(), invocation, plannerState, staticContext);
    const right = evaluateTemplateExpression(trimmed.slice(membershipOperator.index + membershipOperator.operator.length).trim(), invocation, plannerState, staticContext);
    const result = evaluateMembership(left, right);
    if (result === null) {
      return TEMPLATE_UNRESOLVED;
    }
    return membershipOperator.operator.includes('not') ? !result : result;
  }

  const comparisonOperator = findTopLevelOperator(trimmed, ['==', '!=', '>=', '<=', '>', '<']);
  if (comparisonOperator) {
    const left = evaluateTemplateExpression(trimmed.slice(0, comparisonOperator.index).trim(), invocation, plannerState, staticContext);
    const right = evaluateTemplateExpression(trimmed.slice(comparisonOperator.index + comparisonOperator.operator.length).trim(), invocation, plannerState, staticContext);
    if (isUnresolved(left) || isUnresolved(right)) {
      return TEMPLATE_UNRESOLVED;
    }
    return compareTemplateValues(left, right, comparisonOperator.operator);
  }

  if (/^not\s+/i.test(trimmed)) {
    const value = evaluateTemplateExpression(trimmed.replace(/^not\s+/i, ''), invocation, plannerState, staticContext);
    const booleanValue = coerceBoolean(value);
    return booleanValue === null ? TEMPLATE_UNRESOLVED : !booleanValue;
  }

  const additiveOperator = findTopLevelBinaryCharacter(trimmed, ['+', '-']);
  if (additiveOperator) {
    const left = evaluateTemplateExpression(trimmed.slice(0, additiveOperator.index).trim(), invocation, plannerState, staticContext);
    const right = evaluateTemplateExpression(trimmed.slice(additiveOperator.index + 1).trim(), invocation, plannerState, staticContext);
    return applyTemplateBinaryOperator(left, right, additiveOperator.operator);
  }

  const multiplicativeOperator = findTopLevelBinaryCharacter(trimmed, ['*', '/', '%']);
  if (multiplicativeOperator) {
    const left = evaluateTemplateExpression(trimmed.slice(0, multiplicativeOperator.index).trim(), invocation, plannerState, staticContext);
    const right = evaluateTemplateExpression(trimmed.slice(multiplicativeOperator.index + 1).trim(), invocation, plannerState, staticContext);
    return applyTemplateBinaryOperator(left, right, multiplicativeOperator.operator);
  }

  if (/^[+-]\s*/.test(trimmed)) {
    const operator = trimmed[0];
    const value = evaluateTemplateExpression(trimmed.slice(1).trim(), invocation, plannerState, staticContext);
    if (isUnresolved(value)) {
      return TEMPLATE_UNRESOLVED;
    }
    const numeric = Number(value);
    if (!Number.isFinite(numeric)) {
      return TEMPLATE_UNRESOLVED;
    }
    return operator === '-' ? -numeric : numeric;
  }

  return evaluateValueExpression(trimmed, invocation, plannerState, staticContext);
}

function evaluateTemplateCondition(
  expression: string,
  invocation: MacroInvocationContext,
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
): boolean | null {
  const value = evaluateTemplateExpression(expression, invocation, plannerState, staticContext);
  return coerceBoolean(value);
}

export function parseTemplateDirective(
  directive: string,
  invocation: MacroInvocationContext,
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
): { kind: 'if' | 'elif' | 'else' | 'endif' | 'set' | 'for' | 'endfor'; result?: boolean | null; name?: string; value?: unknown; loopVariables?: string[]; iterable?: unknown } | null {
  const trimmed = directive.trim();
  if (!trimmed) {
    return null;
  }
  if (/^else$/i.test(trimmed)) {
    return { kind: 'else' };
  }
  if (/^endif$/i.test(trimmed)) {
    return { kind: 'endif' };
  }
  if (/^endfor$/i.test(trimmed)) {
    return { kind: 'endfor' };
  }

  const setMatch = trimmed.match(/^set\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$/i);
  if (setMatch) {
    return {
      kind: 'set',
      name: setMatch[1],
      value: evaluateTemplateExpression(setMatch[2].trim(), invocation, plannerState, staticContext),
    };
  }

  const forMatch = trimmed.match(/^for\s+(.+?)\s+in\s+(.+)$/i);
  if (forMatch) {
    return {
      kind: 'for',
      loopVariables: forMatch[1].split(',').map((name) => name.trim()).filter(Boolean),
      iterable: evaluateTemplateExpression(forMatch[2].trim(), invocation, plannerState, staticContext),
    };
  }

  const controlMatch = trimmed.match(/^(if|elif)\s+(.+)$/i);
  if (!controlMatch) {
    return null;
  }

  return {
    kind: controlMatch[1].toLowerCase() as 'if' | 'elif',
    result: evaluateTemplateCondition(controlMatch[2].trim(), invocation, plannerState, staticContext),
  };
}

export function tokenizeTemplateLine(line: string): TemplateLineSegment[] {
  const trimmed = line.trimStart();
  if (trimmed.startsWith('#') || trimmed.startsWith(';')) {
    return [{ kind: 'text', text: line }];
  }

  const segments: TemplateLineSegment[] = [];
  const pattern = /\{%([\s\S]*?)%\}|{#([\s\S]*?)#}/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = pattern.exec(line)) !== null) {
    if (match.index > lastIndex) {
      segments.push({ kind: 'text', text: line.slice(lastIndex, match.index) });
    }
    if (match[1] !== undefined) {
      segments.push({ kind: 'directive', directive: match[1] });
    } else {
      segments.push({ kind: 'comment', comment: match[2] });
    }
    lastIndex = pattern.lastIndex;
  }

  if (lastIndex < line.length) {
    segments.push({ kind: 'text', text: line.slice(lastIndex) });
  }

  return segments.length > 0 ? segments : [{ kind: 'text', text: line }];
}

function extractWholeLineTemplateDirective(line: string): string | null {
  const match = line.trim().match(/^\{%\s*([\s\S]*?)\s*%\}$/);
  return match?.[1] ?? null;
}

export function collectTemplateLoopBody(lines: NumberedTemplateLine[], startIndex: number): { body: NumberedTemplateLine[]; endIndex: number } {
  const body: NumberedTemplateLine[] = [];
  let depth = 0;

  for (let index = startIndex + 1; index < lines.length; index += 1) {
    const directive = extractWholeLineTemplateDirective(lines[index].text);
    if (directive) {
      const trimmed = directive.trim();
      if (/^for\b/i.test(trimmed)) {
        depth += 1;
      } else if (/^endfor$/i.test(trimmed)) {
        if (depth === 0) {
          return { body, endIndex: index };
        }
        depth -= 1;
      }
    }
    body.push(lines[index]);
  }

  return { body, endIndex: lines.length };
}

function collectInlineLoopBodySegments(segments: TemplateLineSegment[], startIndex: number): { body: TemplateLineSegment[]; endIndex: number } {
  const body: TemplateLineSegment[] = [];
  let depth = 0;

  for (let index = startIndex + 1; index < segments.length; index += 1) {
    const segment = segments[index];
    if (segment.kind === 'directive') {
      const trimmed = segment.directive.trim();
      if (/^for\b/i.test(trimmed)) {
        depth += 1;
      } else if (/^endfor$/i.test(trimmed)) {
        if (depth === 0) {
          return { body, endIndex: index };
        }
        depth -= 1;
      }
    }
    body.push(segment);
  }

  return { body, endIndex: segments.length };
}

/**
 * Render a template line that mixes directives/comments with gcode text
 * (e.g. `{% set HOME_CURRENT = 1 %}  ## comment` or
 * `M104 {% for p in params %}{'%s%s' % (p, params[p])}{% endfor %}`).
 * Mirrors the line-level control-flow switch on the same conditionalStack,
 * so inline if/endif/for/endfor balance just like whole-line directives.
 * Text segments only render while the branch is active; directives always
 * execute so the stack stays balanced.
 */
export function renderInlineTemplateSegments(
  segments: TemplateLineSegment[],
  invocation: MacroInvocationContext,
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
  conditionalStack: Array<{ parentActive: boolean; branchTaken: boolean; active: boolean }>,
): string {
  let rendered = '';
  const isBranchActive = () => conditionalStack.every((entry) => entry.active);

  for (let index = 0; index < segments.length; index += 1) {
    const segment = segments[index];
    if (segment.kind === 'comment') {
      continue;
    }
    if (segment.kind === 'text') {
      if (isBranchActive()) {
        rendered += renderInlineTemplateExpressions(segment.text, invocation, plannerState, staticContext);
      }
      continue;
    }

    const templateControl = parseTemplateDirective(segment.directive, invocation, plannerState, staticContext);
    if (!templateControl) {
      continue;
    }

    switch (templateControl.kind) {
      case 'set':
        if (isBranchActive() && templateControl.name && !isUnresolved(templateControl.value)) {
          invocation.locals[templateControl.name] = templateControl.value;
        }
        break;
      case 'if': {
        const parentActive = isBranchActive();
        const conditionMatched = templateControl.result !== false;
        conditionalStack.push({ parentActive, branchTaken: conditionMatched, active: parentActive && conditionMatched });
        break;
      }
      case 'elif': {
        const current = conditionalStack[conditionalStack.length - 1];
        if (!current) {
          break;
        }
        const conditionMatched = templateControl.result !== false;
        current.active = current.parentActive && !current.branchTaken && conditionMatched;
        current.branchTaken = current.branchTaken || conditionMatched;
        break;
      }
      case 'else': {
        const current = conditionalStack[conditionalStack.length - 1];
        if (!current) {
          break;
        }
        current.active = current.parentActive && !current.branchTaken;
        current.branchTaken = true;
        break;
      }
      case 'endif':
        conditionalStack.pop();
        break;
      case 'for': {
        const { body, endIndex } = collectInlineLoopBodySegments(segments, index);
        if (isBranchActive()) {
          const iterable = coerceTemplateIterable(templateControl.iterable);
          const loopVariables = templateControl.loopVariables || [];
          withLoopVariables(invocation, loopVariables, iterable, () => {
            rendered += renderInlineTemplateSegments(body, invocation, plannerState, staticContext, conditionalStack);
          });
        }
        index = endIndex;
        break;
      }
      case 'endfor':
        break;
    }
  }

  return rendered;
}

export function coerceTemplateIterable(value: unknown): unknown[] {
  if (isUnresolved(value) || value == null) {
    return [];
  }
  if (Array.isArray(value)) {
    return value;
  }
  if (typeof value === 'string') {
    return value.split('');
  }
  if (typeof value === 'object') {
    return Object.keys(value as Record<string, unknown>);
  }
  return [];
}

function assignLoopVariables(target: Record<string, unknown>, names: string[], value: unknown) {
  if (names.length === 0) {
    return;
  }
  if (names.length === 1) {
    target[names[0]] = value;
    return;
  }

  const values = Array.isArray(value) ? value : [value];
  names.forEach((name, index) => {
    target[name] = values[index];
  });
}

export function stringifyTemplateValue(value: unknown): string {
  if (value == null || isUnresolved(value)) {
    return '';
  }
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  if (Array.isArray(value)) {
    return value.map((entry) => stringifyTemplateValue(entry)).join(', ');
  }
  return JSON.stringify(value);
}

export function renderInlineTemplateExpressions(
  line: string,
  invocation: MacroInvocationContext,
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
): string {
  if (!line.includes('{')) {
    return line;
  }

  let rendered = '';
  let index = 0;

  while (index < line.length) {
    const openIndex = line.indexOf('{', index);
    if (openIndex === -1) {
      rendered += line.slice(index);
      break;
    }

    const nextChar = line[openIndex + 1];
    if (nextChar === '%' || nextChar === '#') {
      rendered += line.slice(index, openIndex + 1);
      index = openIndex + 1;
      continue;
    }

    const closeIndex = findTemplateExpressionEnd(line, openIndex + 1);
    if (closeIndex === -1) {
      rendered += line.slice(index);
      break;
    }

    rendered += line.slice(index, openIndex);
    const expression = line.slice(openIndex + 1, closeIndex).trim();
    const value = evaluateTemplateExpression(expression, invocation, plannerState, staticContext);
    rendered += isUnresolved(value) ? line.slice(openIndex, closeIndex + 1) : stringifyTemplateValue(value);
    index = closeIndex + 1;
  }

  return rendered;
}

export function extractRawParams(commandRaw: string, commandName: string): string {
  return commandRaw.slice(commandName.length).trim();
}

function evaluateTemplateCall(
  name: string,
  rawArgs: string,
  invocation: MacroInvocationContext,
  plannerState: PlannerState,
  staticContext: TemplateStaticContext,
): unknown {
  const args = rawArgs.trim()
    ? splitTopLevelByCharacter(rawArgs, ',').map((arg) => evaluateTemplateExpression(arg, invocation, plannerState, staticContext))
    : [];

  switch (name.toLowerCase()) {
    case 'range': {
      const numericArgs = args.map((arg) => (isUnresolved(arg) ? NaN : Number(arg)));
      if (numericArgs.length === 0 || numericArgs.some((arg) => !Number.isFinite(arg)) || numericArgs.length > 3) {
        return TEMPLATE_UNRESOLVED;
      }
      const [start, stop, step] = numericArgs.length === 1
        ? [0, numericArgs[0], 1]
        : numericArgs.length === 2
          ? [numericArgs[0], numericArgs[1], 1]
          : [numericArgs[0], numericArgs[1], numericArgs[2]];
      if (step === 0) {
        return TEMPLATE_UNRESOLVED;
      }
      const values: number[] = [];
      if (step > 0) {
        for (let value = start; value < stop; value += step) {
          values.push(value);
        }
      } else {
        for (let value = start; value > stop; value += step) {
          values.push(value);
        }
      }
      return values;
    }
    default:
      return TEMPLATE_UNRESOLVED;
  }
}

function formatPrintfValue(specifier: string, precision: number | null, value: unknown): string {
  const numericValue = isUnresolved(value) ? NaN : value;
  switch (specifier) {
    case 'd':
    case 'i':
      return `${Math.trunc(Number(numericValue) || 0)}`;
    case 'f': {
      const numeric = Number(numericValue);
      if (!Number.isFinite(numeric)) {
        return '0';
      }
      return precision === null ? `${numeric}` : numeric.toFixed(precision);
    }
    case 's':
    default:
      return stringifyTemplateValue(value);
  }
}

function formatTemplateString(format: string, value: unknown): string {
  const values = Array.isArray(value) ? value : [value];
  let valueIndex = 0;

  return format.replace(/%%|%(?:\.(\d+))?([disf])/g, (match, rawPrecision, specifier: string) => {
    if (match === '%%') {
      return '%';
    }
    const nextValue = valueIndex < values.length ? values[valueIndex] : '';
    valueIndex += 1;
    const precision = rawPrecision !== undefined ? Number(rawPrecision) : null;
    return formatPrintfValue(specifier, Number.isFinite(precision ?? NaN) ? precision : null, nextValue);
  });
}

function applyTemplateBinaryOperator(left: unknown, right: unknown, operator: string): unknown {
  if (isUnresolved(left) || isUnresolved(right)) {
    return TEMPLATE_UNRESOLVED;
  }

  if (operator === '+' && (typeof left === 'string' || typeof right === 'string')) {
    return `${stringifyTemplateValue(left)}${stringifyTemplateValue(right)}`;
  }

  if (operator === '%' && typeof left === 'string') {
    return formatTemplateString(left, right);
  }

  const leftNumeric = Number(left);
  const rightNumeric = Number(right);
  if (!Number.isFinite(leftNumeric) || !Number.isFinite(rightNumeric)) {
    return TEMPLATE_UNRESOLVED;
  }

  switch (operator) {
    case '+':
      return leftNumeric + rightNumeric;
    case '-':
      return leftNumeric - rightNumeric;
    case '*':
      return leftNumeric * rightNumeric;
    case '/':
      return rightNumeric === 0 ? TEMPLATE_UNRESOLVED : leftNumeric / rightNumeric;
    case '%':
      return rightNumeric === 0 ? TEMPLATE_UNRESOLVED : leftNumeric % rightNumeric;
    default:
      return TEMPLATE_UNRESOLVED;
  }
}

/** Run `body` once per iterable entry with the loop variables bound in
 *  `invocation.locals`, restoring the caller's previous bindings (or deleting
 *  entries that did not exist) afterwards. Shared by the inline-segment and
 *  line-template `{% for %}` handlers (D-16). */
export function withLoopVariables(
  invocation: MacroInvocationContext,
  loopVariables: string[],
  iterable: unknown[],
  body: (entry: unknown) => void,
): void {
  const savedValues = loopVariables.map((name) => ({
    name,
    hasValue: Object.prototype.hasOwnProperty.call(invocation.locals, name),
    value: invocation.locals[name],
  }));
  iterable.forEach((entry) => {
    assignLoopVariables(invocation.locals, loopVariables, entry);
    body(entry);
  });
  savedValues.forEach(({ name, hasValue, value }) => {
    if (hasValue) {
      invocation.locals[name] = value;
    } else {
      delete invocation.locals[name];
    }
  });
}
