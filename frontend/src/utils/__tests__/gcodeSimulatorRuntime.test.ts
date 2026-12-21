import { describe, expect, it } from 'vitest';
import type { ConfigFile, ConfigParam, ConfigSection } from '@/types/config';
import type { MachineProfile, MacroSourceItem } from '@/types/macroDesigner';
import {
  buildSimulationSteps,
  createInitialRuntimeState,
  executeSimulationStep,
  executeStandaloneCommand,
  parseGcodeLine,
} from '@/utils/gcodeSimulator';

function makeProfile(overrides: Partial<MachineProfile> = {}): MachineProfile {
  return {
    shape: 'rect',
    kinematics: 'corexy',
    minX: 0,
    maxX: 300,
    minY: 0,
    maxY: 300,
    minZ: 0,
    maxZ: 250,
    moveMinX: -5,
    moveMaxX: 305,
    moveMinY: -5,
    moveMaxY: 305,
    centerX: 150,
    centerY: 150,
    radius: null,
    homeX: 0,
    homeY: 0,
    homeZ: 0,
    hasProbe: true,
    probeOffsetX: 0,
    probeOffsetY: 0,
    probeSamples: 3,
    probeSpeed: 5,
    probeLiftSpeed: 10,
    probeSampleRetractDist: 2,
    horizontalMoveZ: 5,
    nozzleMaxTemp: 260,
    bedMaxTemp: 120,
    maxExtrudeCrossSection: 100,
    maxVelocity: 500,
    maxAccel: 3000,
    noGoZones: [],
    dockPosition: null,
    homingOverride: null,
    featurePoints: {},
    ...overrides,
  };
}

function makeMacro(gcode: string, overrides: Partial<MacroSourceItem> = {}): MacroSourceItem {
  return {
    key: 'test',
    source: 'draft',
    title: 'TEST',
    renameExisting: '',
    description: '',
    variables: '',
    gcode,
    ...overrides,
  };
}

function p(key: string, value: string): ConfigParam {
  return { key, value, comment: '', is_commented_out: false, separator: ':' };
}

function sec(section_type: string, params: ConfigParam[] = []): ConfigSection {
  return {
    section_type,
    section_name: section_type,
    full_header: section_type,
    line_number: 1,
    params,
    header_comments: [],
    trailing_comments: [],
    is_commented_out: false,
  };
}

function files(...sections: ConfigSection[]): Record<string, ConfigFile> {
  return {
    'printer.cfg': { filename: 'printer.cfg', sections, includes: [], header_comments: [] },
  };
}

const profile = makeProfile();
const initial = createInitialRuntimeState(profile, 'TEST');
const homed = (overrides: Partial<typeof initial> = {}) => ({
  ...createInitialRuntimeState(profile, 'TEST'),
  homedAxes: ['X', 'Y', 'Z'],
  ...overrides,
});
const hot = (overrides: Partial<typeof initial> = {}) => homed({
  nozzle: { current: 200, target: 200 },
  ...overrides,
});
const run = (
  line: string,
  state = homed(),
  p2: MachineProfile = profile,
  configFiles?: Record<string, ConfigFile>,
) => executeStandaloneCommand(line, state, p2, configFiles);

describe('homing and coordinate systems', () => {
  it('homes all axes or just the requested ones', () => {
    const all = run('G28');
    expect(all.nextState).toMatchObject({ x: 0, y: 0, z: 0, homedAxes: ['X', 'Y', 'Z'] });
    expect(all.eventSummary).toBe('Home axes');

    const partial = run('G28 X', homed({ x: 100, y: 120, z: 3 }));
    expect(partial.nextState).toMatchObject({ x: 0, y: 120, z: 3 });
    expect(partial.nextState.homedAxes).toEqual(['X', 'Y', 'Z']);
    expect(partial.eventSummary).toBe('Home axes');
  });

  it('toggles absolute/relative moves and extrusion', () => {
    expect(run('G90').nextState.absoluteMoves).toBe(true);
    expect(run('G91').nextState.absoluteMoves).toBe(false);
    expect(run('M82').nextState.absoluteExtrusion).toBe(true);
    expect(run('M83').nextState.absoluteExtrusion).toBe(false);
    expect(run('G90').eventSummary).toBe('Absolute positioning');
    expect(run('G91').eventSummary).toBe('Relative positioning');
    expect(run('M82').eventSummary).toBe('Absolute extrusion');
    expect(run('M83').eventSummary).toBe('Relative extrusion');
  });

  it('G92 sets position without moving and keeps unspecified axes', () => {
    expect(run('G92 X10 Y20 Z30 E5', homed({ x: 100, y: 100, z: 1, e: 0 })).nextState)
      .toMatchObject({ x: 10, y: 20, z: 30, e: 5 });
    const kept = run('G92', homed({ x: 100, y: 100, z: 1, e: 7 }));
    expect(kept.nextState).toMatchObject({ x: 100, y: 100, z: 1, e: 7 });
    expect(kept.eventSummary).toBe('Set current position');
  });

  it('SET_GCODE_OFFSET applies absolute/adjust offsets and G1 adds them', () => {
    const set = run('SET_GCODE_OFFSET X=1 Y=2 Z=3');
    expect(set.nextState.gcodeOffset).toEqual({ x: 1, y: 2, z: 3 });
    expect(set.eventSummary).toBe('Adjust gcode offset');

    const adjusted = run('SET_GCODE_OFFSET X_ADJUST=0.5 Y_ADJUST=-1 Z_ADJUST=0.25', set.nextState);
    expect(adjusted.nextState.gcodeOffset).toEqual({ x: 1.5, y: 1, z: 3.25 });

    const moved = run('G1 Z5', set.nextState);
    expect(moved.nextState.z).toBe(8);
    expect(run('SET_GCODE_OFFSET X=abc', set.nextState).nextState.gcodeOffset.x).toBe(0);
  });
});

describe('linear moves', () => {
  it('executes an absolute move and tracks elapsed time and feed rate', () => {
    const result = run('G1 X100 Y100 F6000', homed());
    expect(result.warnings).toEqual([]);
    expect(result.nextState).toMatchObject({ x: 100, y: 100, z: 0, feedRate: 6000 });
    expect(result.nextState.elapsedTimeS).toBeGreaterThan(0);
    expect(result.eventSummary).toBe('Move to X100.00 Y100.00 Z0.00');
  });

  it('refuses moves on unhomed axes', () => {
    const result = run('G1 X100 Y100', initial);
    expect(result.warnings).toEqual(['Move requires homed X, Y axis (must home first).']);
    expect(result.eventSummary).toBe('Move refused');
    expect(result.nextState.x).toBe(150);
  });

  it('supports relative moves and relative extrusion', () => {
    const relative = run('G1 X10 F3000', homed({ x: 100, absoluteMoves: false }));
    expect(relative.nextState.x).toBe(110);

    const relE = run('G1 E2', hot({ e: 1, absoluteExtrusion: false }));
    expect(relE.nextState.e).toBe(3);

    const absE = run('G1 E2', hot({ e: 1, absoluteExtrusion: true }));
    expect(absE.nextState.e).toBe(2);
  });

  it('refuses cold extrusion with the default and configured min_extrude_temp', () => {
    const cold = run('G1 E0.5', homed({ nozzle: { current: 25, target: 0 } }));
    expect(cold.warnings).toEqual([
      'Extrusion requires nozzle temperature above 170C (currently 25C).',
    ]);
    expect(cold.eventSummary).toBe('Move refused');

    const configured = run(
      'G1 E0.5',
      homed({ nozzle: { current: 25, target: 0 } }),
      profile,
      files(sec('extruder', [p('min_extrude_temp', '210')])),
    );
    expect(configured.warnings).toEqual([
      'Extrusion requires nozzle temperature above 210C (currently 25C).',
    ]);
  });

  it('warns on out-of-bounds XY, out-of-range Z and excessive feed rates', () => {
    expect(run('G1 X350').warnings).toEqual(['Move to X350.00 Y150.00 exceeds the moveable area.']);
    expect(run('G1 Z300').warnings).toEqual(['Move to Z300.00 exceeds the configured Z range.']);
    expect(run('G1 X160 F60000').warnings).toEqual([
      'Feed rate 60000 mm/min (1000.0 mm/s) exceeds max velocity 500 mm/s.',
    ]);
  });

  it('warns when an extrude-only move exceeds max_extrude_cross_section', () => {
    const result = run('G1 E5', hot({ e: 0 }), makeProfile({ maxExtrudeCrossSection: 1.0 }));
    expect(result.warnings).toEqual([
      'Extrude-only move E5.00 exceeds max_extrude_cross_section 1.00.',
    ]);
  });

  it('reports dynamic moves for template parameter values', () => {
    const result = run('G1 X{params.X}');
    expect(result.eventSummary).toBe('Dynamic move with template values');
    expect(result.warnings).toEqual([]);
  });
});

describe('temperature and fan commands', () => {
  it('sets and waits for nozzle/bed temperatures', () => {
    const m104 = run('M104 S200', initial);
    // One simulation tick moves the current temperature toward the previous target (0).
    expect(m104.nextState.nozzle).toEqual({ current: 5, target: 200 });
    expect(m104.eventSummary).toBe('Set nozzle target 200C');

    const m109 = run('M109 S200', initial);
    expect(m109.nextState.nozzle).toEqual({ current: 200, target: 200 });
    expect(m109.eventSummary).toBe('Wait for nozzle target 200C');

    const m140 = run('M140 S60', initial);
    expect(m140.nextState.bed).toEqual({ current: 5, target: 60 });
    expect(m140.eventSummary).toBe('Set bed target 60C');

    const m190 = run('M190 S60', initial);
    expect(m190.nextState.bed).toEqual({ current: 60, target: 60 });
    expect(m190.eventSummary).toBe('Wait for bed target 60C');
  });

  it.each([
    ['M104 S300', 'Requested nozzle temperature 300 exceeds the configured range.', 'Refuse nozzle target 300C (out of range)'],
    ['M104 S-5', 'Requested nozzle temperature -5 exceeds the configured range.', 'Refuse nozzle target -5C (out of range)'],
    ['M140 S200', 'Requested bed temperature 200 exceeds the configured range.', 'Refuse bed target 200C (out of range)'],
    ['M140 S-1', 'Requested bed temperature -1 exceeds the configured range.', 'Refuse bed target -1C (out of range)'],
  ])('%s is refused with a range warning', (line, warning, summary) => {
    const result = run(line, initial);
    expect(result.warnings).toEqual([warning]);
    expect(result.eventSummary).toBe(summary);
  });

  it('skips template-valued temperature targets', () => {
    expect(run('M104 S{params.T}').eventSummary).toBe('Set nozzle target (template)');
    expect(run('M109 S{params.T}').eventSummary).toBe('Wait for nozzle target (template)');
    expect(run('M140 S{params.T}').eventSummary).toBe('Set bed target (template)');
    expect(run('M190 S{params.T}').eventSummary).toBe('Wait for bed target (template)');
  });

  it('M104 without S keeps the existing target and M109/M190 clamp to range', () => {
    const state = initial;
    const kept = run('M104', state);
    expect(kept.nextState.nozzle.target).toBe(0);
    expect(kept.eventSummary).toBe('Set nozzle target 0C');
  });

  it('TURN_OFF_HEATERS zeroes both targets', () => {
    const result = run('TURN_OFF_HEATERS', hot({ bed: { current: 60, target: 60 } }));
    expect(result.nextState.nozzle.target).toBe(0);
    expect(result.nextState.bed.target).toBe(0);
    expect(result.eventSummary).toBe('Turn off heaters');
  });

  it('controls the part fan via M106/M107/SET_FAN_SPEED', () => {
    const half = run('M106 S128', initial);
    expect(half.nextState.fanSpeed).toBeCloseTo(128 / 255);
    expect(half.eventSummary).toBe('Set fan 50%');

    const full = run('M106', initial);
    expect(full.nextState.fanSpeed).toBe(1);
    expect(full.eventSummary).toBe('Set fan 100%');

    const clamped = run('M106 S500', initial);
    expect(clamped.nextState.fanSpeed).toBe(1);

    const off = run('M107', initial);
    expect(off.nextState.fanSpeed).toBe(0);
    expect(off.eventSummary).toBe('Fan off');

    expect(run('M106 S{params.S}', initial).eventSummary).toBe('Set fan speed (template)');
    expect(run('M106 S{params.S}', initial).nextState.fanSpeed).toBe(0);

    const speed = run('SET_FAN_SPEED FAN=part SPEED=0.5', initial);
    expect(speed.nextState.fanSpeed).toBe(0.5);
    expect(speed.eventSummary).toBe('Set fan 50%');
    expect(run('SET_FAN_SPEED FAN=part SPEED=5', initial).nextState.fanSpeed).toBe(1);
    expect(run('SET_FAN_SPEED FAN=part', initial).nextState.fanSpeed).toBe(0);
    expect(run('SET_FAN_SPEED FAN=part SPEED={params.S}', initial).eventSummary)
      .toBe('Set fan speed (template)');
  });

  it('SET_HEATER_TEMPERATURE routes bed, active extruder and other heaters', () => {
    const bed = run('SET_HEATER_TEMPERATURE HEATER=heater_bed TARGET=60', initial);
    expect(bed.nextState.bed.target).toBe(60);
    expect(bed.eventSummary).toBe('Set heater heater_bed target 60C');

    const nozzle = run('SET_HEATER_TEMPERATURE HEATER=extruder TARGET=210', initial);
    expect(nozzle.nextState.nozzle.target).toBe(210);

    const active = run(
      'SET_HEATER_TEMPERATURE HEATER=extruder1 TARGET=220',
      initial,
      profile,
    );
    expect(active.nextState.nozzle.target).toBe(220);

    const named = run('SET_HEATER_TEMPERATURE HEATER_NAME=heater_bed S=50', initial);
    expect(named.nextState.bed.target).toBe(50);
    expect(named.eventSummary).toBe('Set heater heater_bed target 50C');

    const activeExtruder = run(
      'SET_HEATER_TEMPERATURE HEATER=extruder1 TARGET=220',
      homed({ activeExtruder: 'extruder1' }),
    );
    expect(activeExtruder.nextState.nozzle.target).toBe(220);

    const unknown = run('SET_HEATER_TEMPERATURE HEATER=chamber TARGET=40', initial);
    expect(unknown.nextState.nozzle.target).toBe(0);
    expect(unknown.nextState.bed.target).toBe(0);
    expect(unknown.eventSummary).toBe('Set heater chamber target 40C');

    const noTarget = run('SET_HEATER_TEMPERATURE HEATER=extruder', initial);
    expect(noTarget.eventSummary).toBe('Set heater extruder target 0C');
    expect(run('SET_HEATER_TEMPERATURE TARGET=50', initial).eventSummary).toBe('Set heater temperature');
  });
});

describe('LED, display and action commands', () => {
  it('SET_LED writes channels, defaults missing ones and parses bad values as 0', () => {
    const led = run('SET_LED LED=my_led RED=255 GREEN=128 BLUE=0 WHITE=64', initial);
    expect(led.nextState.ledStates.my_led).toEqual({ red: 255, green: 128, blue: 0, white: 64 });
    expect(led.eventSummary).toBe('Update LED my_led');

    const patched = run('SET_LED LED=my_led RED=abc', led.nextState);
    expect(patched.nextState.ledStates.my_led).toEqual({ red: 0, green: 128, blue: 0, white: 64 });

    expect(patched.nextState.ledStates.my_led).not.toBe(led.nextState.ledStates.my_led);

    const def = run('SET_LED RED=10', initial);
    expect(def.nextState.ledStates.default).toEqual({ red: 10, green: 0, blue: 0, white: 0 });
    expect(def.eventSummary).toBe('Update LED default');
  });

  it('M117 and SET_DISPLAY_TEXT update display text', () => {
    const m117 = run('M117 hello world', initial);
    expect(m117.nextState.displayText).toBe('hello world');
    expect(m117.eventSummary).toBe('Display: hello world');

    const quoted = run('SET_DISPLAY_TEXT MSG="hi there"', initial);
    expect(quoted.nextState.displayText).toBe('hi there');

    const bare = run('SET_DISPLAY_TEXT MSG=hi', initial);
    expect(bare.nextState.displayText).toBe('hi');
  });

  it('RESPOND records terminal messages', () => {
    const respond = run('RESPOND MSG=ok', initial);
    expect(respond.nextState.messages).toEqual(['ok']);
    expect(respond.eventSummary).toBe('Terminal: ok');
  });

  it('action lines using brace syntax are parsed and simulated', () => {
    const info = run('{action_respond_info("hello world")}', initial);
    expect(info.nextState.messages).toEqual(['hello world']);
    expect(info.eventSummary).toBe('Info: hello world');

    const remote = run('{action_call_remote_method("foo")}', initial);
    expect(remote.nextState.messages).toEqual(['Remote method foo']);
    expect(remote.eventSummary).toBe('Remote method foo');

    const remoteArgs = run('{action_call_remote_method("foo", a=1)}', initial);
    expect(remoteArgs.eventSummary).toBe('Remote method foo(a=1)');

    const emergency = run('{action_emergency_stop("halt")}', initial);
    expect(emergency.warnings).toEqual(['halt']);
    expect(emergency.eventSummary).toBe('Emergency stop');
  });

  it('plain action commands simulate respond/error/stop/remote-method', () => {
    const info = run('ACTION_RESPOND_INFO MSG=info', initial);
    expect(info.nextState.messages).toEqual(['info']);
    expect(info.eventSummary).toBe('Info: info');

    const error = run('ACTION_RAISE_ERROR MSG=oops', initial);
    expect(error.warnings).toEqual(['oops']);
    expect(error.nextState.messages).toEqual(['oops']);
    expect(error.eventSummary).toBe('Raise error');

    const stop = run('ACTION_EMERGENCY_STOP MSG=stop', initial);
    expect(stop.warnings).toEqual(['stop']);
    expect(stop.eventSummary).toBe('Emergency stop');

    const remote = run('ACTION_CALL_REMOTE_METHOD METHOD=m A=1 B=two', initial);
    expect(remote.nextState.messages).toEqual(['Remote method m(a=1, b=two)']);
    expect(remote.eventSummary).toBe('Remote method m(a=1, b=two)');

    const bareRemote = run('ACTION_CALL_REMOTE_METHOD', initial);
    expect(bareRemote.eventSummary).toBe('Remote method remote_method');
  });

  it('template directive lines are recognised as commands', () => {
    const result = run('{% if true %}', initial);
    expect(result.eventSummary).toBe('Template directive');
  });
});

describe('gcode state, pausing and misc bookkeeping commands', () => {
  it('SAVE_GCODE_STATE / RESTORE_GCODE_STATE round-trip state', () => {
    const saved = run('SAVE_GCODE_STATE NAME=s', homed({ z: 12, absoluteMoves: false }));
    expect(saved.nextState.savedStates.s).toMatchObject({
      x: 150, y: 150, z: 12, absoluteMoves: false,
    });
    expect(saved.eventSummary).toBe('Saved gcode state s');

    const restored = run('RESTORE_GCODE_STATE NAME=s MOVE=1', saved.nextState, profile, undefined);
    expect(restored.nextState.absoluteMoves).toBe(false);
    expect(restored.nextState.x).toBe(150);
    expect(restored.eventSummary).toBe('Restored gcode state s');

    const noMove = run(
      'RESTORE_GCODE_STATE NAME=s',
      { ...saved.nextState, x: 1, y: 2, z: 3 },
    );
    expect(noMove.nextState).toMatchObject({ x: 1, y: 2, z: 3, absoluteMoves: false });

    const missing = run('RESTORE_GCODE_STATE NAME=missing', initial);
    expect(missing.warnings).toEqual(['No saved gcode state named missing.']);
  });

  it('M400, G4, pause/resume and stepper disable have summaries', () => {
    expect(run('M400').eventSummary).toBe('Wait for queued moves');
    expect(run('G4 P500').eventSummary).toBe('Dwell 500ms');
    expect(run('G4').eventSummary).toBe('Dwell 0ms');
    expect(run('M18').eventSummary).toBe('Disable steppers');
    expect(run('M84').eventSummary).toBe('Disable steppers');
    expect(run('PAUSE').nextState.isPaused).toBe(true);
    expect(run('PAUSE').eventSummary).toBe('Pause print');
    expect(run('CLEAR_PAUSE', { ...initial, isPaused: true }).nextState.isPaused).toBe(false);
    expect(run('CLEAR_PAUSE', { ...initial, isPaused: true }).eventSummary).toBe('Clear pause');
    expect(run('RESUME', { ...initial, isPaused: true }).nextState.isPaused).toBe(false);
    expect(run('RESUME').eventSummary).toBe('Resume print');
    expect(run('CANCEL_PRINT', { ...initial, isPaused: true }).nextState.isPaused).toBe(false);
    expect(run('CANCEL_PRINT').eventSummary).toBe('Cancel print');
  });

  it('ACTIVATE_EXTRUDER and TEMPERATURE_WAIT resolve names', () => {
    expect(run('ACTIVATE_EXTRUDER EXTRUDER=t1', initial).nextState.activeExtruder).toBe('t1');
    expect(run('ACTIVATE_EXTRUDER NAME=t2', initial).eventSummary).toBe('Activate extruder t2');
    expect(run('ACTIVATE_EXTRUDER', initial).nextState.activeExtruder).toBe('extruder');

    expect(run('TEMPERATURE_WAIT SENSOR=extruder', initial).eventSummary)
      .toBe('Wait for extruder temperature');
    expect(run('TEMPERATURE_WAIT HEATER=heater_bed', initial).eventSummary)
      .toBe('Wait for heater_bed temperature');
    expect(run('TEMPERATURE_WAIT', { ...initial, activeExtruder: '' }).eventSummary)
      .toBe('Wait for temperature');
  });

  it('SAVE_VARIABLE parses typed values and tolerates a missing variable name', () => {
    const num = run('SAVE_VARIABLE VARIABLE=foo VALUE=1', initial);
    expect(num.nextState.saveVariables).toEqual({ foo: 1 });
    expect(num.eventSummary).toBe('Save variable foo');

    const str = run('SAVE_VARIABLE VARIABLE=s VALUE=hello', initial);
    expect(str.nextState.saveVariables.s).toBe('hello');

    const quoted = run('SAVE_VARIABLE VARIABLE=q VALUE="hello world"', initial);
    expect(quoted.nextState.saveVariables.q).toBe('hello world');

    const bool = run('SAVE_VARIABLE VARIABLE=b VALUE=True', initial);
    expect(bool.nextState.saveVariables.b).toBe(true);

    const nullish = run('SAVE_VARIABLE VARIABLE=n VALUE=None', initial);
    expect(nullish.nextState.saveVariables.n).toBeNull();

    const empty = run('SAVE_VARIABLE VARIABLE=e VALUE=', initial);
    expect(empty.nextState.saveVariables.e).toBe('');

    const unnamed = run('SAVE_VARIABLE VALUE=1', initial);
    expect(unnamed.nextState.saveVariables).toEqual({});
    expect(unnamed.eventSummary).toBe('Save variable');
  });

  it('UPDATE_DELAYED_GCODE distinguishes cancel/schedule/update', () => {
    expect(run('UPDATE_DELAYED_GCODE ID=d DURATION=0', initial).eventSummary)
      .toBe('Cancel delayed_gcode d');
    expect(run('UPDATE_DELAYED_GCODE ID=d DURATION=5', initial).eventSummary)
      .toBe('Schedule delayed_gcode d in 5s');
    expect(run('UPDATE_DELAYED_GCODE GCODE=g DURATION=2', initial).eventSummary)
      .toBe('Schedule delayed_gcode g in 2s');
    expect(run('UPDATE_DELAYED_GCODE ID=d', initial).eventSummary)
      .toBe('Update delayed_gcode d');
    expect(run('UPDATE_DELAYED_GCODE', initial).eventSummary)
      .toBe('Update delayed_gcode delayed_gcode');
  });

  it('no-op command groups echo their command name', () => {
    const commands = [
      'RESET_ACCEL',
      'SET_GCODE_VARIABLE MACRO=M VARIABLE=v VALUE=1',
      'QUERY_PROBE',
      'QUERY_ENDSTOPS',
      'M220 S50',
      'M221 S90',
      'SET_VELOCITY_LIMIT VELOCITY=100',
      'SET_IDLE_TIMEOUT TIMEOUT=60',
      'EXCLUDE_OBJECT_DEFINE NAME=x',
      'EXCLUDE_OBJECT NAME=x',
      'SET_PRESSURE_ADVANCE ADVANCE=0.04',
      'SET_INPUT_SHAPER',
      'SET_RETRACTION',
      'SET_STEPPER_ENABLE',
      'SET_TMC_FIELD',
      'SET_TMC_CURRENT',
      'SET_SERVO',
      'SET_PIN',
      'MANUAL_PROBE',
      'Z_ENDSTOP_CALIBRATE',
      'AXIS_TWIST_COMPENSATION_CALIBRATE',
      'SAVE_CONFIG',
      'STATUS',
      'TUNING_TOWER',
      'M204',
      'M205',
      'M900',
      'M105',
      'M112',
      'M114',
      'M115',
      'M118',
      'FORCE_MOVE',
      'ACCEPT',
      'ABORT',
      'TESTZ',
      'GET_POSITION',
      'PID_CALIBRATE',
    ];
    for (const line of commands) {
      const result = run(line, initial);
      expect(result.eventSummary, line).toBe(line.split(' ')[0]);
      expect(result.warnings, line).toEqual([]);
    }
  });

  it('FIRMWARE_RESTART and RESTART reset transient runtime state', () => {
    const dirty = homed({
      activeExtruder: 't1',
      isPaused: true,
      bedMesh: { active: true, profile: 'cal', method: 'scan', adaptive: true, offsets: { x: 1, y: 2, zFade: 0 } },
    });
    for (const cmd of ['FIRMWARE_RESTART', 'RESTART']) {
      const result = run(cmd, dirty);
      expect(result.nextState.homedAxes).toEqual([]);
      expect(result.nextState.activeExtruder).toBe('extruder');
      expect(result.nextState.isPaused).toBe(false);
      expect(result.nextState.bedMesh).toEqual({
        active: false, profile: null, method: null, adaptive: false, offsets: { x: 0, y: 0, zFade: 0 },
      });
      expect(result.eventSummary).toBe(cmd);
    }
  });

  it('documented passthrough commands produce readable summaries', () => {
    expect(run('SET_DISPLAY_GROUP GROUP=main', initial).eventSummary).toBe('Set display group main');
    expect(run('SET_DISPLAY_GROUP', initial).eventSummary).toBe('Set display group');
    expect(run('SET_PRINT_STATS_INFO', initial).eventSummary).toBe('Update print stats');
    expect(run('SET_TEMPERATURE_FAN_TARGET TARGET=45', initial).eventSummary)
      .toBe('Set temperature fan target 45C');
    expect(run('SET_TEMPERATURE_FAN_TARGET', initial).eventSummary)
      .toBe('Set temperature fan target');
    expect(run('SET_Z_THERMAL_ADJUST ENABLE=0', initial).eventSummary).toBe('Disable Z thermal adjust');
    expect(run('SET_Z_THERMAL_ADJUST ENABLE=1', initial).eventSummary).toBe('Update Z thermal adjust');
    expect(run('HELP', initial).eventSummary).toBe('HELP');
  });

  it('unsupported commands raise a warning and keep the raw summary', () => {
    const result = run('BOGUS_CMD X=1', initial);
    expect(result.warnings).toEqual([
      'Unsupported command BOGUS_CMD was displayed but not fully simulated.',
    ]);
    expect(result.eventSummary).toBe('BOGUS_CMD X=1');
  });
});

describe('PROBE and built-in calibration command steps', () => {
  it('PROBE sets the probe point and warns when the probe offset leaves the bed', () => {
    const inside = executeSimulationStep(homed(), {
      kind: 'command',
      command: parseGcodeLine('PROBE', 1, 'x')!,
    }, profile);
    expect(inside.warnings).toEqual([]);
    expect(inside.nextState.activeProbePoint).toEqual({ x: 150, y: 150, label: 'PROBE' });
    expect(inside.nextState.activeBuiltInCommand).toBe('PROBE');
    expect(inside.eventSummary).toBe('PROBE at nozzle X150.00 Y150.00');

    const edge = executeSimulationStep(homed({ x: 298, y: 150 }), {
      kind: 'command',
      command: parseGcodeLine('PROBE', 1, 'x')!,
    }, makeProfile({ probeOffsetX: 5 }));
    expect(edge.warnings).toEqual(['PROBE at X303.00 Y150.00 is outside the probeable area.']);
    expect(edge.nextState.activeProbePoint).toEqual({ x: 303, y: 150, label: 'PROBE' });
  });

  it('PROBE without a configured probe yields no probe point and no warning', () => {
    const result = executeSimulationStep(homed({ x: 298 }), {
      kind: 'command',
      command: parseGcodeLine('PROBE_ACCURACY', 1, 'x')!,
    }, makeProfile({ hasProbe: false, probeOffsetX: 5 }));
    expect(result.warnings).toEqual([]);
    expect(result.nextState.activeProbePoint).toBeNull();
    expect(result.nextState.activeBuiltInCommand).toBe('PROBE_ACCURACY');
    expect(result.eventSummary).toBe('PROBE_ACCURACY at nozzle X298.00 Y150.00');
  });

  it('built-in calibration commands set activeBuiltInCommand when executed directly', () => {
    for (const cmd of [
      'QUAD_GANTRY_LEVEL',
      'Z_TILT_ADJUST',
      'SCREWS_TILT_CALCULATE',
      'BED_SCREWS_ADJUST',
      'BED_TILT_CALIBRATE',
      'DELTA_CALIBRATE',
    ]) {
      const result = executeSimulationStep(homed(), {
        kind: 'command',
        command: parseGcodeLine(cmd, 1, 'x')!,
      }, profile);
      expect(result.nextState.activeBuiltInCommand, cmd).toBe(cmd);
      expect(result.eventSummary, cmd).toBe(cmd);
    }
  });

  it('BED_MESH_CALIBRATE command step records profile/method/adaptive state', () => {
    const result = executeSimulationStep(homed(), {
      kind: 'command',
      command: parseGcodeLine('BED_MESH_CALIBRATE METHOD=scan PROFILE=my ADAPTIVE=1', 1, 'x')!,
    }, profile);
    expect(result.nextState.bedMesh).toMatchObject({
      active: true,
      profile: 'adaptive-my',
      method: 'scan',
      adaptive: true,
    });
    expect(result.nextState.activeBuiltInCommand).toBe('BED_MESH_CALIBRATE');
    expect(result.eventSummary).toBe('Calibrate bed mesh adaptive-my (scan)');
  });
});

describe('template control flow and membership', () => {
  const plan = (
    gcode: string,
    options: {
      params?: Record<string, string>;
      macros?: MacroSourceItem[];
      profile?: MachineProfile;
      configFiles?: Record<string, ConfigFile>;
    } = {},
  ) => {
    const root = makeMacro(gcode, { title: 'ROOT', key: 'root' });
    return buildSimulationSteps(
      root,
      [root, ...(options.macros ?? [])],
      options.profile ?? profile,
      options.configFiles,
      options.params ? { params: options.params } : undefined,
    );
  };

  it('evaluates string, list and object membership with in / not in', () => {
    expect(plan("{% if 'b' in 'abc' %}\nM117 yes\n{% else %}\nM117 no\n{% endif %}")
      .steps.map((s) => s.kind === 'command' && s.command.raw)).toEqual(['M117 yes']);
    expect(plan("{% if 'z' in 'abc' %}\nM117 yes\n{% else %}\nM117 no\n{% endif %}")
      .steps.map((s) => s.kind === 'command' && s.command.raw)).toEqual(['M117 no']);
    expect(plan('{% if 2 in [1, 2] %}\nM117 yes\n{% endif %}').steps).toHaveLength(1);
    expect(plan('{% if 5 not in [1, 2] %}\nM117 yes\n{% endif %}').steps).toHaveLength(1);
    expect(plan("{% if 'TEMP' in params %}\nM117 yes\n{% endif %}", { params: { TEMP: '5' } }).steps)
      .toHaveLength(1);
    expect(plan("{% if 'temp' in params %}\nM117 yes\n{% endif %}", { params: { TEMP: '5' } }).steps)
      .toHaveLength(1);
    expect(plan("{% if 'missing' in params %}\nM117 yes\n{% endif %}", { params: { TEMP: '5' } }).steps)
      .toHaveLength(0);
  });

  it('takes the first matching elif/else branch and skips later ones', () => {
    const chain = `
{% if 1 == 2 %}
M117 one
{% elif 2 == 2 %}
M117 two
{% elif 3 == 3 %}
M117 three
{% else %}
M117 four
{% endif %}
`;
    expect(plan(chain).steps.map((s) => s.kind === 'command' && s.command.raw)).toEqual(['M117 two']);

    const fallback = `
{% if 1 == 2 %}
M117 one
{% else %}
M117 four
{% endif %}
`;
    expect(plan(fallback).steps.map((s) => s.kind === 'command' && s.command.raw)).toEqual(['M117 four']);
  });

  it('set binds locals used by inline expressions', () => {
    const result = plan('{% set T = 100 + 50 %}\nM104 S{T}');
    expect(result.steps).toHaveLength(1);
    const step = result.steps[0];
    expect(step.kind === 'command' && step.command).toMatchObject({
      command: 'M104',
      params: { S: '150' },
    });
  });

  it('renders inline if/else on a single gcode line', () => {
    expect(plan('M117 {% if 1 == 1 %}yes{% else %}no{% endif %}').steps)
      .toHaveLength(1);
    const yes = plan('M117 {% if 1 == 1 %}yes{% else %}no{% endif %}').steps[0];
    expect(yes.kind === 'command' && yes.command.raw).toBe('M117 yes');
    const no = plan('M117 {% if 1 == 2 %}yes{% else %}no{% endif %}').steps[0];
    expect(no.kind === 'command' && no.command.raw).toBe('M117 no');
  });

  it('loops over lists, strings, objects, tuples and range()', () => {
    const list = plan('{% for i in [1, 2] %}\nM117 item{i}\n{% endfor %}');
    expect(list.steps.map((s) => s.kind === 'command' && s.command.raw))
      .toEqual(['M117 item1', 'M117 item2']);

    const chars = plan("{% for c in 'ab' %}\nM117 char{c}\n{% endfor %}");
    expect(chars.steps.map((s) => s.kind === 'command' && s.command.raw))
      .toEqual(['M117 chara', 'M117 charb']);

    const keys = plan('{% for k in params %}\nM117 key{k}\n{% endfor %}', {
      params: { A: '1', B: '2' },
    });
    expect(keys.steps.map((s) => s.kind === 'command' && s.command.raw))
      .toEqual(['M117 keyA', 'M117 keyB']);

    const tuples = plan("{% set items = [('a', 1), ('b', 2)] %}\n{% for k, v in items %}\nM117 {k}{v}\n{% endfor %}");
    expect(tuples.steps.map((s) => s.kind === 'command' && s.command.raw))
      .toEqual(['M117 a1', 'M117 b2']);

    const ranged = plan('{% for i in range(3) %}\nM117 step{i}\n{% endfor %}');
    expect(ranged.steps.map((s) => s.kind === 'command' && s.command.raw))
      .toEqual(['M117 step0', 'M117 step1', 'M117 step2']);

    const downward = plan('{% for i in range(3, 0, -1) %}\nM117 down{i}\n{% endfor %}');
    expect(downward.steps.map((s) => s.kind === 'command' && s.command.raw))
      .toEqual(['M117 down3', 'M117 down2', 'M117 down1']);

    const badRange = plan('{% for i in range() %}\nM117 never\n{% endfor %}');
    expect(badRange.steps).toHaveLength(0);
  });

  it('nested for loops and loop-variable scoping restore locals afterwards', () => {
    const nested = plan(`
{% for a in [1, 2] %}
{% for b in [3, 4] %}
M117 {a}{b}
{% endfor %}
{% endfor %}
`);
    expect(nested.steps.map((s) => s.kind === 'command' && s.command.raw))
      .toEqual(['M117 13', 'M117 14', 'M117 23', 'M117 24']);

    const restored = plan(`
{% set i = 'outer' %}
{% for i in [1] %}
M117 in{i}
{% endfor %}
M117 after{i}
`);
    expect(restored.steps.map((s) => s.kind === 'command' && s.command.raw))
      .toEqual(['M117 in1', 'M117 afterouter']);
  });

  it('inline for loops render repeated text into one command line', () => {
    const inline = plan('M117 {% for c in "ab" %}{c}{% endfor %}');
    expect(inline.steps).toHaveLength(1);
    const step = inline.steps[0];
    expect(step.kind === 'command' && step.command.raw).toBe('M117 ab');
  });

  it('handles inline comments and trailing comments on directive lines', () => {
    const result = plan('{% set X = 5 %}{# compute #}\nM104 S{X}\nM117 hi{# trailing #}');
    expect(result.steps).toHaveLength(2);
    expect(result.steps[0].kind === 'command' && result.steps[0].command.params.S).toBe('5');
    expect(result.steps[1].kind === 'command' && result.steps[1].command.raw).toBe('M117 hi');
  });

  it('calls nested macros with parameters and honors rename_existing', () => {
    const child = makeMacro('M104 S{params.X}', { title: 'CHILD', key: 'child' });
    const result = plan('CHILD X=210', { macros: [child] });
    expect(result.steps).toHaveLength(1);
    expect(result.steps[0].kind === 'command' && result.steps[0].command.params.S).toBe('210');

    const root = makeMacro('_SET_KINEMATIC_POSITION X=1', { title: 'ROOT', key: 'root' });
    const override = makeMacro('M117 orig', {
      title: 'SET_KINEMATIC_POSITION',
      key: 'override',
      renameExisting: '_SET_KINEMATIC_POSITION',
    });
    const renamed = buildSimulationSteps(
      root,
      [root, override],
      profile,
      files(sec('printer')),
    );
    expect(renamed.steps).toHaveLength(1);
    expect(renamed.steps[0].kind === 'command' && renamed.steps[0].command.command)
      .toBe('SET_KINEMATIC_POSITION');
    expect(renamed.warnings).toEqual([
      'SET_KINEMATIC_POSITION requires [force_move] enable_force_move: True.',
    ]);
  });
});
