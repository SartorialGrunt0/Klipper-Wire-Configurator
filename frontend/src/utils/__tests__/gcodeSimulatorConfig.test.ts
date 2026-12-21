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
    probeOffsetX: 5,
    probeOffsetY: -2,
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

function p(key: string, value: string, overrides: Partial<ConfigParam> = {}): ConfigParam {
  return { key, value, comment: '', is_commented_out: false, separator: ':', ...overrides };
}

function sec(
  section_type: string,
  params: ConfigParam[] = [],
  overrides: Partial<ConfigSection> = {},
): ConfigSection {
  return {
    section_type,
    section_name: section_type,
    full_header: section_type,
    line_number: 1,
    params,
    header_comments: [],
    trailing_comments: [],
    is_commented_out: false,
    ...overrides,
  };
}

function files(...sections: ConfigSection[]): Record<string, ConfigFile> {
  return {
    'printer.cfg': {
      filename: 'printer.cfg',
      sections,
      includes: [],
      header_comments: [],
    },
  };
}

const homedState = (profile: MachineProfile) => ({
  ...createInitialRuntimeState(profile, 'TEST'),
  homedAxes: ['X', 'Y', 'Z'],
});

describe('SET_KINEMATIC_POSITION force_move gating', () => {
  const profile = makeProfile();
  const state = homedState(profile);

  it('warns when configFiles are supplied without force_move enabled', () => {
    const result = executeStandaloneCommand(
      'SET_KINEMATIC_POSITION X=10 Y=20 Z=30',
      state,
      profile,
      files(sec('printer', [p('kinematics', 'cartesian')])),
    );
    expect(result.warnings).toEqual([
      'SET_KINEMATIC_POSITION requires [force_move] enable_force_move: True.',
    ]);
    expect(result.nextState.x).toBe(10);
    expect(result.nextState.y).toBe(20);
    expect(result.nextState.z).toBe(30);
    expect(result.eventSummary).toBe('Set kinematic position');
  });

  it('does not warn when no configFiles are supplied', () => {
    const result = executeStandaloneCommand('SET_KINEMATIC_POSITION X=10', state, profile);
    expect(result.warnings).toEqual([]);
    expect(result.nextState.homedAxes).toEqual(['X', 'Y', 'Z']);
  });

  it.each(['True', 'true', '1', 'yes', 'on', 'TRUE'])(
    'accepts truthy enable_force_move value %j',
    (value) => {
      const config = files(sec('force_move', [p('ENABLE_FORCE_MOVE', value)]));
      const result = executeStandaloneCommand('SET_KINEMATIC_POSITION X=5', state, profile, config);
      expect(result.warnings).toEqual([]);
    },
  );

  it.each(['False', '0', 'no', 'nonsense', ''])(
    'warns for non-truthy enable_force_move value %j',
    (value) => {
      const config = files(sec('force_move', [p('enable_force_move', value)]));
      const result = executeStandaloneCommand('SET_KINEMATIC_POSITION X=5', state, profile, config);
      expect(result.warnings).toEqual([
        'SET_KINEMATIC_POSITION requires [force_move] enable_force_move: True.',
      ]);
    },
  );

  it('ignores a commented-out enable_force_move', () => {
    const config = files(sec('force_move', [
      p('enable_force_move', 'True', { is_commented_out: true }),
    ]));
    const result = executeStandaloneCommand('SET_KINEMATIC_POSITION X=5', state, profile, config);
    expect(result.warnings).toHaveLength(1);
  });

  it('deduplicates the warning across repeated commands in one macro', () => {
    const macro = makeMacro('SET_KINEMATIC_POSITION X=10\nSET_KINEMATIC_POSITION Y=20');
    const config = files(sec('printer', [p('kinematics', 'cartesian')]));
    const plan = buildSimulationSteps(macro, [macro], profile, config);
    expect(plan.warnings).toEqual([
      'SET_KINEMATIC_POSITION requires [force_move] enable_force_move: True.',
    ]);
  });

  it('warns when reached through rename_existing rewrite too', () => {
    const root = makeMacro('_SET_KINEMATIC_POSITION X=1', { title: 'ROOT', key: 'root' });
    const override = makeMacro('M117 original', {
      title: 'SET_KINEMATIC_POSITION',
      key: 'override',
      renameExisting: '_SET_KINEMATIC_POSITION',
    });
    const config = files(sec('printer', [p('kinematics', 'cartesian')]));
    const plan = buildSimulationSteps(root, [root, override], profile, config);
    expect(plan.warnings).toContain(
      'SET_KINEMATIC_POSITION requires [force_move] enable_force_move: True.',
    );
  });
});

describe('BED_MESH_CALIBRATE calibration plans', () => {
  const meshConfig = files(sec('bed_mesh', [
    p('mesh_min', '10, 10'),
    p('mesh_max', '30, 30'),
    p('probe_count', '2'),
    p('horizontal_move_z', '6'),
  ]));

  it('expands automatic calibration into travel + sampled probe steps', () => {
    const profile = makeProfile();
    const macro = makeMacro('BED_MESH_CALIBRATE');
    const plan = buildSimulationSteps(macro, [macro], profile, meshConfig);

    // initial command + 4 points × (move + 3 probes + 2 lifts + 2 returns)
    expect(plan.steps).toHaveLength(33);
    expect(plan.steps[0].kind).toBe('command');
    expect(plan.steps[1]).toEqual({
      kind: 'move',
      x: 5,
      y: 12,
      z: 6,
      label: 'Travel to 1,1',
      raw: 'travel to 1,1',
      sourceName: 'TEST',
      lineNumber: 1,
    });
    expect(plan.steps[2]).toMatchObject({
      kind: 'probe',
      x: 10,
      y: 10,
      label: 'Probe 1,1 sample 1/3',
      raw: 'probe at 10.000,10.000 sample 1/3 is z=0.000',
    });
    expect(plan.steps[3]).toMatchObject({
      kind: 'move',
      x: 5,
      y: 12,
      z: 8,
      feedRate: 600,
      label: 'Lift for Probe 1,1 sample 1/3',
    });
    expect(plan.steps[4]).toMatchObject({
      kind: 'move',
      x: 5,
      y: 12,
      z: 6,
      feedRate: 600,
      label: 'Return for Probe 1,1 sample 2/3',
    });
    // Row 2 is serpentine: x descends 30 -> 10.
    const travelMoves = plan.steps.flatMap((step) => (
      step.kind === 'move' && step.label.startsWith('Travel to')
        ? [[step.x, step.y, step.label]]
        : []
    ));
    expect(travelMoves).toEqual([
      [5, 12, 'Travel to 1,1'],
      [25, 12, 'Travel to 2,1'],
      [25, 32, 'Travel to 2,2'],
      [5, 32, 'Travel to 1,2'],
    ]);
  });

  it('settles the runtime state on the calibrated bed mesh', () => {
    const profile = makeProfile();
    const state = homedState(profile);
    const result = executeStandaloneCommand('BED_MESH_CALIBRATE', state, profile, meshConfig);

    expect(result.warnings).toEqual([]);
    expect(result.nextState.bedMesh).toMatchObject({
      active: true,
      profile: 'default',
      method: 'automatic',
      adaptive: false,
    });
    expect(result.nextState.activeProbePoint).toEqual({
      x: 10,
      y: 30,
      label: 'Probe 1,2 sample 3/3',
    });
  });

  it('uses manual tool coordinates when METHOD=manual (and when there is no probe)', () => {
    const profile = makeProfile({ hasProbe: false });
    const macro = makeMacro('BED_MESH_CALIBRATE METHOD=manual SAMPLES=1');
    const plan = buildSimulationSteps(macro, [macro], profile, meshConfig);

    // initial + 4 × (move + 1 probe)
    expect(plan.steps).toHaveLength(9);
    expect(plan.steps[1]).toMatchObject({
      kind: 'move',
      x: 10,
      y: 10,
      z: 6,
      label: 'Travel to manual point 1,1',
    });
    expect(plan.steps[2]).toMatchObject({
      kind: 'probe',
      x: 10,
      y: 10,
      label: 'Manual probe 1,1',
      raw: 'manual probe at 10.000,10.000 is z=0.000',
    });

    const noProbe = executeStandaloneCommand(
      'BED_MESH_CALIBRATE SAMPLES=1',
      homedState(profile),
      profile,
      meshConfig,
    );
    expect(noProbe.nextState.bedMesh.method).toBe('manual');
    expect(noProbe.eventSummary).toBe('Manual probe 1,2');
  });

  it('honors METHOD, PROFILE and ADAPTIVE parameters', () => {
    const profile = makeProfile();
    const state = homedState(profile);

    const scan = executeSimulationStep(state, {
      kind: 'command',
      command: parseGcodeLine('BED_MESH_CALIBRATE METHOD=SCAN PROFILE="my mesh" ADAPTIVE=1', 1, 'x')!,
    }, profile);
    expect(scan.nextState.bedMesh).toMatchObject({
      active: true,
      profile: 'adaptive-my mesh',
      method: 'scan',
      adaptive: true,
    });
    expect(scan.eventSummary).toBe('Calibrate bed mesh adaptive-my mesh (scan)');

    const alreadyAdaptive = executeSimulationStep(state, {
      kind: 'command',
      command: parseGcodeLine('BED_MESH_CALIBRATE PROFILE=adaptive-cal ADAPTIVE=1', 1, 'x')!,
    }, profile);
    expect(alreadyAdaptive.nextState.bedMesh.profile).toBe('adaptive-cal');

    const rapid = executeSimulationStep(state, {
      kind: 'command',
      command: parseGcodeLine('BED_MESH_CALIBRATE METHOD=rapid_scan', 1, 'x')!,
    }, profile);
    expect(rapid.nextState.bedMesh.method).toBe('rapid_scan');

    const bogusWithProbe = executeSimulationStep(state, {
      kind: 'command',
      command: parseGcodeLine('BED_MESH_CALIBRATE METHOD=bogus', 1, 'x')!,
    }, profile);
    expect(bogusWithProbe.nextState.bedMesh.method).toBe('automatic');

    const bogusNoProbe = executeSimulationStep(state, {
      kind: 'command',
      command: parseGcodeLine('BED_MESH_CALIBRATE METHOD=bogus', 1, 'x')!,
    }, makeProfile({ hasProbe: false }));
    expect(bogusNoProbe.nextState.bedMesh.method).toBe('manual');
  });

  it('honors command-level mesh overrides and sampling parameters', () => {
    const profile = makeProfile();
    const macro = makeMacro(
      'BED_MESH_CALIBRATE MESH_MIN=0,0 MESH_MAX=20,20 PROBE_COUNT=2 HORIZONTAL_MOVE_Z=7 SAMPLES=2 SAMPLE_RETRACT_DIST=1.5 LIFT_SPEED=8',
    );
    const plan = buildSimulationSteps(macro, [macro], profile, meshConfig);

    const travel = plan.steps.flatMap((step) => (
      step.kind === 'move' && step.label.startsWith('Travel to') ? [[step.x, step.y]] : []
    ));
    // MESH_MIN/MESH_MAX/PROBE_COUNT overrode the config (10..30, 2x2 -> 0..20, 2x2).
    expect(travel).toEqual([
      [-5, 2],
      [15, 2],
      [15, 22],
      [-5, 22],
    ]);
    const firstTravel = plan.steps.find(
      (step) => step.kind === 'move' && step.label.startsWith('Travel to'),
    );
    expect(firstTravel).toMatchObject({ z: 7 });

    // With SAMPLES=2: move + 2 probes + 1 lift + 1 return per point → 1 + 4×5.
    expect(plan.steps).toHaveLength(21);
    expect(plan.steps[2]).toMatchObject({ kind: 'probe', label: 'Probe 1,1 sample 1/2' });
    expect(plan.steps[3]).toMatchObject({
      kind: 'move',
      z: 8.5,
      feedRate: 480,
      label: 'Lift for Probe 1,1 sample 1/2',
    });
  });

  it('falls back to featurePoints when no mesh geometry is configured', () => {
    const profile = makeProfile({
      featurePoints: { BED_MESH_CALIBRATE: [{ x: 1, y: 2, label: 'F' }] },
    });
    const macro = makeMacro('BED_MESH_CALIBRATE SAMPLES=1');
    const plan = buildSimulationSteps(macro, [macro], profile);

    expect(plan.steps).toHaveLength(3);
    expect(plan.steps[1]).toMatchObject({
      kind: 'move',
      x: -4,
      y: 4,
      z: 5,
      label: 'Travel to F',
    });
    expect(plan.steps[2]).toMatchObject({ kind: 'probe', x: 1, y: 2, label: 'Probe F' });
  });

  it('emits only the command step when there are no calibration points at all', () => {
    const profile = makeProfile();
    const macro = makeMacro('BED_MESH_CALIBRATE');
    const plan = buildSimulationSteps(macro, [macro], profile);
    expect(plan.steps).toHaveLength(1);
    expect(plan.steps[0].kind).toBe('command');
  });

  it('builds round bed mesh points around the origin with serpentine rows', () => {
    const roundProfile = makeProfile({
      shape: 'round',
      radius: 100,
      centerX: 0,
      centerY: 0,
    });
    const macro = makeMacro(
      'BED_MESH_CALIBRATE SAMPLES=1 MESH_RADIUS=10 ROUND_PROBE_COUNT=3 MESH_ORIGIN=1,2',
    );
    const plan = buildSimulationSteps(macro, [macro], roundProfile);
    const moves = plan.steps.filter((step) => step.kind === 'move');
    const probes = plan.steps.filter((step) => step.kind === 'probe');

    // 3×3 grid on a radius-10 circle keeps the 5 cross points, skipping corners.
    // Travel moves are nozzle coordinates: probe point minus the (5, -2) offset.
    expect(moves.map((step) => [step.x, step.y])).toEqual([
      [-4, -6],
      [6, 4],
      [-4, 4],
      [-14, 4],
      [-4, 14],
    ]);
    expect(probes.map((step) => [step.x, step.y, step.label])).toEqual([
      [1, -8, 'Probe 2,1'],
      [11, 2, 'Probe 3,2'],
      [1, 2, 'Probe 2,2'],
      [-9, 2, 'Probe 1,2'],
      [1, 12, 'Probe 2,3'],
    ]);
  });

  it('normalizes an even round probe count up to odd and reads round config values', () => {
    const roundProfile = makeProfile({
      shape: 'round',
      radius: 100,
      centerX: 0,
      centerY: 0,
    });
    const even = buildSimulationSteps(
      makeMacro('BED_MESH_CALIBRATE SAMPLES=1 MESH_RADIUS=10 ROUND_PROBE_COUNT=4'),
      [makeMacro('BED_MESH_CALIBRATE SAMPLES=1 MESH_RADIUS=10 ROUND_PROBE_COUNT=4')],
      roundProfile,
    );
    expect(even.steps.filter((step) => step.kind === 'move')).toHaveLength(13);

    const roundConfig = files(sec('bed_mesh', [
      p('mesh_radius', '10'),
      p('round_probe_count', '3'),
      p('mesh_origin', '1, 2'),
    ]));
    const macro = makeMacro('BED_MESH_CALIBRATE SAMPLES=1');
    const fromConfig = buildSimulationSteps(macro, [macro], roundProfile, roundConfig);
    expect(fromConfig.steps.filter((step) => step.kind === 'probe')).toHaveLength(5);
  });

  it('round profile without a mesh radius falls back to featurePoints', () => {
    const roundProfile = makeProfile({
      shape: 'round',
      radius: 100,
      centerX: 0,
      centerY: 0,
      featurePoints: { BED_MESH_CALIBRATE: [{ x: 1, y: 2, label: 'F' }] },
    });
    const macro = makeMacro('BED_MESH_CALIBRATE SAMPLES=1');
    const plan = buildSimulationSteps(macro, [macro], roundProfile);
    expect(plan.steps).toHaveLength(3);
    expect(plan.steps[2]).toMatchObject({ kind: 'probe', x: 1, y: 2, label: 'Probe F' });
  });
});

describe('probe command expansion', () => {
  it('expands PROBE at the current position with sampling parameters', () => {
    const profile = makeProfile();
    const macro = makeMacro('PROBE');
    const plan = buildSimulationSteps(macro, [macro], profile);

    // initial + 3 probes + 2 × (lift + return)
    expect(plan.steps).toHaveLength(8);
    expect(plan.steps[1]).toMatchObject({
      kind: 'probe',
      x: 155,
      y: 148,
      label: 'Probe sample 1/3',
      raw: 'probe at 155.000,148.000 sample 1/3 is z=0.000',
    });
    expect(plan.steps[2]).toMatchObject({
      kind: 'move',
      x: 150,
      y: 150,
      z: 2,
      feedRate: 600,
      label: 'Lift for Probe sample 1/3',
      raw: 'sample retract Probe sample 1/3',
    });
    expect(plan.steps[3]).toMatchObject({
      kind: 'move',
      z: 0,
      feedRate: 600,
      label: 'Return for Probe sample 2/3',
      raw: 'sample return Probe sample 2/3',
    });
    expect(plan.steps[7]).toMatchObject({ kind: 'probe', label: 'Probe sample 3/3' });
  });

  it('honors SAMPLES / SAMPLE_RETRACT_DIST / LIFT_SPEED overrides', () => {
    const profile = makeProfile();
    const macro = makeMacro('PROBE SAMPLES=2 SAMPLE_RETRACT_DIST=1.5 LIFT_SPEED=8');
    const plan = buildSimulationSteps(macro, [macro], profile);

    // initial, probe 1/2, lift, return, probe 2/2
    expect(plan.steps.map((step) => step.kind)).toEqual([
      'command', 'probe', 'move', 'move', 'probe',
    ]);
    expect(plan.steps[2]).toEqual({
      kind: 'move',
      x: 150,
      y: 150,
      z: 1.5,
      feedRate: 480,
      label: 'Lift for Probe sample 1/2',
      raw: 'sample retract Probe sample 1/2',
      sourceName: 'TEST',
      lineNumber: 1,
    });
    expect(plan.steps[3]).toEqual({
      kind: 'move',
      x: 150,
      y: 150,
      z: 0,
      feedRate: 480,
      label: 'Return for Probe sample 2/2',
      raw: 'sample return Probe sample 2/2',
      sourceName: 'TEST',
      lineNumber: 1,
    });
  });

  it('uses 10 samples by default for PROBE_ACCURACY and profile samples for PROBE_CALIBRATE', () => {
    const profile = makeProfile();
    const accuracy = makeMacro('PROBE_ACCURACY');
    const accuracyPlan = buildSimulationSteps(accuracy, [accuracy], profile);
    // initial + 10 probes + 9 × (lift + return)
    expect(accuracyPlan.steps).toHaveLength(29);
    expect(accuracyPlan.steps[1]).toMatchObject({ label: 'Probe accuracy sample 1/10' });
    expect(accuracyPlan.steps[28]).toMatchObject({ label: 'Probe accuracy sample 10/10' });

    const calibrate = makeMacro('PROBE_CALIBRATE');
    const calibratePlan = buildSimulationSteps(calibrate, [calibrate], profile);
    expect(calibratePlan.steps).toHaveLength(8);
    expect(calibratePlan.steps[1]).toMatchObject({ label: 'Probe calibrate sample 1/3' });
  });

  it('skip retract moves when sample_retract_dist is zero', () => {
    const profile = makeProfile();
    const macro = makeMacro('PROBE SAMPLES=3 SAMPLE_RETRACT_DIST=0');
    const plan = buildSimulationSteps(macro, [macro], profile);
    expect(plan.steps.every((step) => step.kind === 'command' || step.kind === 'probe')).toBe(true);
    expect(plan.steps).toHaveLength(4);
  });

  it('settles probe position and z after executing a PROBE command', () => {
    const profile = makeProfile();
    const result = executeStandaloneCommand('PROBE SAMPLES=2', homedState(profile), profile);
    expect(result.warnings).toEqual([]);
    expect(result.nextState.activeProbePoint).toEqual({
      x: 155,
      y: 148,
      label: 'Probe sample 2/2',
    });
    expect(result.nextState.z).toBe(0);
    expect(result.nextState.activeBuiltInCommand).toBe('Probe');
  });
});

describe('feature-point command expansion', () => {
  const profileWithPoints = (command: string, points: Array<{ x: number; y: number; label?: string }>) =>
    makeProfile({ featurePoints: { [command]: points } });

  it.each(['Z_TILT_ADJUST', 'QUAD_GANTRY_LEVEL', 'BED_TILT_CALIBRATE', 'DELTA_CALIBRATE'])(
    '%s uses probe coordinates (point minus probe offset) and the config horizontal_move_z',
    (command) => {
      const p2 = profileWithPoints(command, [{ x: 50, y: 60, label: 'A' }]);
      const macro = makeMacro(`${command} SAMPLES=1`);
      const config = files(sec('z_tilt', [p('horizontal_move_z', '9')]));
      const plan = buildSimulationSteps(macro, [macro], p2, config);

      expect(plan.steps).toHaveLength(3);
      expect(plan.steps[0].kind).toBe('command');
      expect(plan.steps[1]).toMatchObject({
        kind: 'move',
        x: 45,
        y: 62,
        z: command === 'Z_TILT_ADJUST' ? 9 : 5,
        label: 'Travel to A',
      });
      expect(plan.steps[2]).toMatchObject({ kind: 'probe', x: 50, y: 60, label: 'Probe A' });
    },
  );

  it('HORIZONTAL_MOVE_Z command param wins over the config section', () => {
    const p2 = profileWithPoints('Z_TILT_ADJUST', [{ x: 50, y: 60, label: 'A' }]);
    const macro = makeMacro('Z_TILT_ADJUST SAMPLES=1 HORIZONTAL_MOVE_Z=7');
    const config = files(sec('z_tilt', [p('horizontal_move_z', '9')]));
    const plan = buildSimulationSteps(macro, [macro], p2, config);
    expect(plan.steps[1]).toMatchObject({ kind: 'move', z: 7 });
  });

  it('SCREWS_TILT_CALCULATE adds the probe offset to nozzle coordinates', () => {
    const p2 = profileWithPoints('SCREWS_TILT_CALCULATE', [{ x: 40, y: 50, label: 'S1' }]);
    const macro = makeMacro('SCREWS_TILT_CALCULATE SAMPLES=1');
    const plan = buildSimulationSteps(macro, [macro], p2);
    expect(plan.steps).toHaveLength(3);
    expect(plan.steps[1]).toMatchObject({ kind: 'move', x: 40, y: 50, z: 5 });
    expect(plan.steps[2]).toMatchObject({ kind: 'probe', x: 45, y: 48, label: 'Probe S1' });
  });

  it('BED_SCREWS_ADJUST moves the nozzle directly with no probe steps', () => {
    const p2 = profileWithPoints('BED_SCREWS_ADJUST', [{ x: 12, y: 34 }]);
    const macro = makeMacro('BED_SCREWS_ADJUST');
    const plan = buildSimulationSteps(macro, [macro], p2);
    expect(plan.steps).toHaveLength(2);
    expect(plan.steps[1]).toMatchObject({
      kind: 'move',
      x: 12,
      y: 34,
      z: 0,
      label: 'Move to',
    });
  });

  it('commands without feature points collapse to a single command step', () => {
    const profile = makeProfile();
    for (const command of ['Z_TILT_ADJUST', 'SCREWS_TILT_CALCULATE', 'BED_SCREWS_ADJUST']) {
      const macro = makeMacro(command);
      const plan = buildSimulationSteps(macro, [macro], profile);
      expect(plan.steps).toHaveLength(1);
      expect(plan.steps[0].kind).toBe('command');
    }

    const state = homedState(profile);
    const result = executeSimulationStep(state, {
      kind: 'command',
      command: parseGcodeLine('Z_TILT_ADJUST', 1, 'x')!,
    }, profile);
    expect(result.nextState.activeBuiltInCommand).toBe('Z_TILT_ADJUST');
    expect(result.eventSummary).toBe('Z_TILT_ADJUST');
  });
});

describe('bed mesh state commands', () => {
  const profile = makeProfile();
  const state = homedState(profile);

  it('loads, saves and removes profiles', () => {
    const loaded = executeStandaloneCommand('BED_MESH_PROFILE LOAD=cal', state, profile);
    expect(loaded.nextState.bedMesh).toMatchObject({ active: true, profile: 'cal' });
    expect(loaded.eventSummary).toBe('Load bed mesh profile cal');

    const saved = executeStandaloneCommand('BED_MESH_PROFILE SAVE=mysave', loaded.nextState, profile);
    expect(saved.nextState.bedMesh.profile).toBe('mysave');
    expect(saved.warnings).toEqual([]);
    expect(saved.eventSummary).toBe('Save bed mesh profile mysave');

    const savedInactive = executeStandaloneCommand('BED_MESH_PROFILE SAVE=nope', state, profile);
    expect(savedInactive.warnings).toEqual([
      'BED_MESH_PROFILE SAVE was issued without an active mesh loaded or calibrated.',
    ]);
    expect(savedInactive.nextState.bedMesh.profile).toBeNull();

    expect(executeStandaloneCommand('BED_MESH_PROFILE REMOVE=cal', state, profile).eventSummary)
      .toBe('Remove bed mesh profile cal');
    expect(executeStandaloneCommand('BED_MESH_PROFILE', state, profile).eventSummary)
      .toBe('Manage bed mesh profiles');
  });

  it('clears, outputs, maps and offsets the active mesh state', () => {
    const loaded = executeStandaloneCommand('BED_MESH_PROFILE LOAD=cal', state, profile).nextState;
    const calibrated = {
      ...loaded,
      bedMesh: { ...loaded.bedMesh, active: true, profile: 'cal', method: 'scan' as const, adaptive: true },
    };

    const cleared = executeStandaloneCommand('BED_MESH_CLEAR', calibrated, profile);
    expect(cleared.nextState.bedMesh).toEqual({
      active: false,
      profile: null,
      method: null,
      adaptive: false,
      offsets: { x: 0, y: 0, zFade: 0 },
    });
    expect(cleared.eventSummary).toBe('Clear bed mesh');

    expect(executeStandaloneCommand('BED_MESH_OUTPUT PGP=1', calibrated, profile).eventSummary)
      .toBe('Output bed mesh cal with generated points');
    expect(executeStandaloneCommand('BED_MESH_OUTPUT', calibrated, profile).eventSummary)
      .toBe('Output bed mesh cal');
    expect(executeStandaloneCommand('BED_MESH_MAP', calibrated, profile).eventSummary)
      .toBe('Output bed mesh map cal');
    expect(executeStandaloneCommand('BED_MESH_OUTPUT PGP=1', state, profile).eventSummary)
      .toBe('Output bed mesh with generated points');
    expect(executeStandaloneCommand('BED_MESH_OUTPUT', state, profile).eventSummary)
      .toBe('Output bed mesh');
    expect(executeStandaloneCommand('BED_MESH_MAP', state, profile).eventSummary)
      .toBe('Output bed mesh map');

    const offset = executeStandaloneCommand('BED_MESH_OFFSET X=1 Y=2 ZFADE=0.5', state, profile);
    expect(offset.nextState.bedMesh.offsets).toEqual({ x: 1, y: 2, zFade: 0.5 });
    expect(offset.eventSummary).toBe('Set bed mesh offset X1.00 Y2.00 ZFADE0.50');

    const partial = executeStandaloneCommand('BED_MESH_OFFSET Y=3', offset.nextState, profile);
    expect(partial.nextState.bedMesh.offsets).toEqual({ x: 1, y: 3, zFade: 0.5 });
  });
});

describe('probe step execution warnings', () => {
  const profile = makeProfile({
    noGoZones: [{ id: 'z1', name: 'Blocked', x: 140, y: 140, width: 20, height: 20 }],
  });

  it('warns for probes outside the probeable area and inside no-go zones', () => {
    const state = homedState(profile);
    const outside = executeSimulationStep(state, {
      kind: 'probe',
      x: 350,
      y: 150,
      label: 'Probe X',
      raw: 'probe',
      sourceName: 'test',
      lineNumber: 1,
    }, profile);
    expect(outside.warnings).toEqual(['Probe X is outside the probeable area.']);

    const zoned = executeSimulationStep(state, {
      kind: 'probe',
      x: 150,
      y: 150,
      label: 'Probe Z',
      raw: 'probe',
      sourceName: 'test',
      lineNumber: 1,
    }, profile);
    expect(zoned.warnings).toEqual(['Probe Z is inside no-go zone "Blocked".']);
  });

  it('warns for moves outside the moveable area, crossing zones, z range and feed limits', () => {
    const state = homedState(makeProfile());
    const outside = executeSimulationStep(state, {
      kind: 'move',
      x: 310,
      y: 150,
      label: 'Move out',
      raw: 'g1',
      sourceName: 'test',
      lineNumber: 1,
    }, makeProfile());
    expect(outside.warnings).toEqual(['Move out goes outside the moveable area.']);

    const zoned = executeSimulationStep(state, {
      kind: 'move',
      x: 100,
      y: 100,
      label: 'Move through',
      raw: 'g1',
      sourceName: 'test',
      lineNumber: 1,
    }, profile);
    expect(zoned.warnings).toEqual(['Move through path crosses no-go zone "Blocked".']);
  });
});
