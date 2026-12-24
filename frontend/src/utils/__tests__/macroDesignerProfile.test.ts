import { describe, expect, it } from 'vitest';
import type { ConfigFile, ConfigParam, ConfigSection } from '@/types/config';
import type { NoGoZone } from '@/types/macroDesigner';
import {
  createMachineProfile,
  findPathZoneHit,
  findZoneHit,
  getSectionParamValue,
  isPointInBounds,
  isPointInMoveBounds,
} from '../macroDesigner';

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

describe('createMachineProfile — defaults', () => {
  it('returns a cartesian 200x200x200 profile with defaults when config is empty', () => {
    const profile = createMachineProfile({}, [], null);
    expect(profile).toMatchObject({
      shape: 'rect',
      kinematics: 'cartesian',
      minX: 0, maxX: 200, minY: 0, maxY: 200, minZ: 0, maxZ: 200,
      moveMinX: 0, moveMaxX: 200, moveMinY: 0, moveMaxY: 200,
      centerX: 100, centerY: 100,
      radius: null,
      homeX: 0, homeY: 0, homeZ: 0,
      hasProbe: false,
      probeOffsetX: 0, probeOffsetY: 0,
      probeSamples: 1, probeSpeed: 5, probeLiftSpeed: 5, probeSampleRetractDist: 2,
      horizontalMoveZ: 5,
      nozzleMaxTemp: 350, bedMaxTemp: 130, maxExtrudeCrossSection: 50,
      maxVelocity: 300, maxAccel: 3000,
      noGoZones: [],
      dockPosition: null,
      homingOverride: null,
    });
    expect(profile.featurePoints).toEqual({
      BED_MESH_CALIBRATE: [],
      Z_TILT_ADJUST: [],
      QUAD_GANTRY_LEVEL: [],
      SCREWS_TILT_CALCULATE: [],
      BED_SCREWS_ADJUST: [],
      BED_TILT_CALIBRATE: [],
      DELTA_CALIBRATE: [],
    });
  });
});

describe('createMachineProfile — cartesian', () => {
  const profile = createMachineProfile(files(
    sec('printer', [
      p('kinematics', 'CoreXY'),
      p('max_velocity', '250'),
      p('max_accel', '2000'),
    ]),
    sec('stepper_x', [
      p('position_min', '-5'),
      p('position_max', '220'),
      p('position_endstop', '-2'),
    ]),
    sec('stepper_y', [
      p('position_min', '-4'),
      p('position_max', '210'),
      p('position_endstop', '-3'),
    ]),
    sec('stepper_z', [
      p('position_min', '1'),
      p('position_max', '240'),
      p('position_endstop', '5'),
    ]),
    sec('probe', [
      p('speed', '10'),
      p('lift_speed', '3'),
      p('samples', '4'),
      p('x_offset', '1.5'),
      p('y_offset', '-2.5'),
      p('sample_retract_dist', '0'),
    ]),
    sec('extruder', [
      p('max_temp', '280'),
      p('max_extrude_cross_section', '10'),
    ]),
    sec('heater_bed', [p('max_temp', '110')]),
    sec('bed_mesh', [
      p('horizontal_move_z', '8'),
      p('mesh_min', '10, 10'),
      p('mesh_max', '190, 190'),
      p('probe_count', '3, 2'),
    ]),
  ), [], { x: 7, y: 8 });

  it('derives bounds, homing, probe and heater values from the sections', () => {
    expect(profile).toMatchObject({
      shape: 'rect',
      kinematics: 'corexy',
      minX: 0, maxX: 220, minY: 0, maxY: 210, minZ: 1, maxZ: 240,
      moveMinX: -5, moveMaxX: 220, moveMinY: -4, moveMaxY: 210,
      centerX: 107.5, centerY: 103,
      radius: null,
      homeX: -2, homeY: -3, homeZ: 5,
      hasProbe: true,
      probeOffsetX: 1.5, probeOffsetY: -2.5,
      probeSamples: 4, probeSpeed: 10, probeLiftSpeed: 3, probeSampleRetractDist: 0,
      horizontalMoveZ: 8,
      nozzleMaxTemp: 280, bedMaxTemp: 110, maxExtrudeCrossSection: 10,
      maxVelocity: 250, maxAccel: 2000,
      dockPosition: { x: 7, y: 8 },
    });
  });

  it('interpolates bed mesh points in boustrophedon (serpentine) order', () => {
    expect(profile.featurePoints.BED_MESH_CALIBRATE).toEqual([
      { x: 10, y: 10, label: '1,1' },
      { x: 100, y: 10, label: '2,1' },
      { x: 190, y: 10, label: '3,1' },
      { x: 190, y: 190, label: '3,2' },
      { x: 100, y: 190, label: '2,2' },
      { x: 10, y: 190, label: '1,2' },
    ]);
  });

  it('echoes no-go zones passed in', () => {
    const zone: NoGoZone = { id: 'z1', name: 'Zone 1', x: 10, y: 10, width: 20, height: 20 };
    expect(createMachineProfile({}, [zone], null).noGoZones).toEqual([zone]);
  });
});

describe('createMachineProfile — probe parsing edge cases', () => {
  it('falls back for non-numeric values and clamps speed/samples/retract distance', () => {
    const profile = createMachineProfile(files(
      sec('printer', [p('kinematics', 'cartesian'), p('max_velocity', 'fast')]),
      sec('probe_eddy_current', [
        p('speed', '0'),
        p('lift_speed', '0'),
        p('samples', '0'),
        p('sample_retract_dist', '-3'),
        p('x_offset', 'abc'),
      ]),
    ), [], null);

    expect(profile.hasProbe).toBe(true);
    expect(profile.probeSpeed).toBe(0.1);
    expect(profile.probeLiftSpeed).toBe(0.1);
    expect(profile.probeSamples).toBe(1);
    expect(profile.probeSampleRetractDist).toBe(0);
    expect(profile.probeOffsetX).toBe(0);
    expect(profile.maxVelocity).toBe(300);
  });

  it('uses probeSpeed as the lift speed when lift_speed is absent', () => {
    const profile = createMachineProfile(files(
      sec('bltouch', [p('speed', '12')]),
    ), [], null);
    expect(profile.probeLiftSpeed).toBe(12);
    expect(createMachineProfile(files(sec('smart_effector')), [], null).hasProbe).toBe(true);
  });

  it('handles probe_count forms: single integer, pair, and invalid values', () => {
    const base = (probeCount: string) => files(
      sec('bed_mesh', [
        p('mesh_min', '10, 10'),
        p('mesh_max', '190, 190'),
        p('probe_count', probeCount),
      ]),
    );

    const five = createMachineProfile(base('5'), [], null);
    expect(five.featurePoints.BED_MESH_CALIBRATE).toHaveLength(25);
    expect(five.featurePoints.BED_MESH_CALIBRATE[0]).toEqual({ x: 10, y: 10, label: '1,1' });
    expect(five.featurePoints.BED_MESH_CALIBRATE[24]).toEqual({ x: 190, y: 190, label: '5,5' });

    const one = createMachineProfile(base('1'), [], null);
    expect(one.featurePoints.BED_MESH_CALIBRATE).toEqual([{ x: 10, y: 10, label: '1,1' }]);

    const pair = createMachineProfile(base('2, 4'), [], null);
    expect(pair.featurePoints.BED_MESH_CALIBRATE).toHaveLength(8);

    for (const invalid of ['0', '-2', 'abc', '2,x', '']) {
      expect(createMachineProfile(base(invalid), [], null).featurePoints.BED_MESH_CALIBRATE).toEqual([]);
    }
  });

  it('handles bad point lines and mesh bounds without probe_count', () => {
    const profile = createMachineProfile(files(
      sec('bed_mesh', [p('mesh_min', '10, 10'), p('mesh_max', '190, 190')]),
      sec('z_tilt', [p('points', '10, 20\nfoo\n30,40')]),
    ), [], null);
    expect(profile.featurePoints.BED_MESH_CALIBRATE).toEqual([]);
    expect(profile.featurePoints.Z_TILT_ADJUST).toEqual([
      { x: 10, y: 20, label: 'P1' },
      { x: 30, y: 40, label: 'P3' },
    ]);
  });
});

describe('createMachineProfile — feature points from calibration sections', () => {
  const profile = createMachineProfile(files(
    sec('quad_gantry_level', [p('points', '1,2\n3,4')]),
    sec('screws_tilt_adjust', [
      p('screw1', '10, 10'),
      p('screw1_name', 'front left'),
      p('screw2', '200, 10'),
      p('screw2_name', ''),
      p('screw3', 'bad'),
    ]),
    sec('bed_screws', [p('screw1', '5, 6')]),
    sec('bed_tilt', [p('points', '7,8')]),
  ), [], null);

  it('parses quad_gantry_level / bed_tilt point lists', () => {
    expect(profile.featurePoints.QUAD_GANTRY_LEVEL).toEqual([
      { x: 1, y: 2, label: 'P1' },
      { x: 3, y: 4, label: 'P2' },
    ]);
    expect(profile.featurePoints.BED_TILT_CALIBRATE).toEqual([{ x: 7, y: 8, label: 'P1' }]);
  });

  it('parses screw points with names and S<n> label fallback', () => {
    expect(profile.featurePoints.SCREWS_TILT_CALCULATE).toEqual([
      { x: 10, y: 10, label: 'front left' },
      { x: 200, y: 10, label: 'S2' },
    ]);
    expect(profile.featurePoints.BED_SCREWS_ADJUST).toEqual([{ x: 5, y: 6, label: 'S1' }]);
  });
});

describe('createMachineProfile — delta (round)', () => {
  it('builds a round profile from print_radius and delta_calibrate points', () => {
    const profile = createMachineProfile(files(
      sec('printer', [p('kinematics', 'delta'), p('print_radius', '120')]),
      sec('stepper_z', [p('position_max', '300')]),
      sec('delta_calibrate'),
    ), [], null);

    expect(profile).toMatchObject({
      shape: 'round',
      kinematics: 'delta',
      minX: -120, maxX: 120, minY: -120, maxY: 120,
      minZ: 0, maxZ: 300,
      moveMinX: -120, moveMaxX: 120, moveMinY: -120, moveMaxY: 120,
      radius: 120,
      centerX: 0, centerY: 0,
      homeX: 0, homeY: 0, homeZ: 0,
    });

    const points = profile.featurePoints.DELTA_CALIBRATE;
    expect(points).toHaveLength(7);
    expect(points[0]).toEqual({ x: 0, y: 0, label: 'Center' });
    expect(points[1]).toEqual({ x: 84.85, y: 0, label: 'T1' });
    expect(points[4]).toEqual({ x: -84.85, y: 0, label: 'T4' });
  });

  it('falls back to delta_radius and rotary_delta, and skips delta points when not round', () => {
    const profile = createMachineProfile(files(
      sec('printer', [p('kinematics', 'rotary_delta'), p('delta_radius', '90')]),
      sec('delta_calibrate'),
    ), [], null);
    expect(profile.shape).toBe('round');
    expect(profile.radius).toBe(90);
    expect(profile.minX).toBe(-90);
    expect(profile.maxZ).toBe(250);
    expect(profile.featurePoints.DELTA_CALIBRATE).toHaveLength(7);

    const cartesian = createMachineProfile(files(
      sec('printer', [p('kinematics', 'cartesian')]),
      sec('delta_calibrate'),
    ), [], null);
    expect(cartesian.featurePoints.DELTA_CALIBRATE).toEqual([]);
  });
});

describe('createMachineProfile — homing_override', () => {
  it('parses axes and per-axis set_position values with the gcode body', () => {
    const profile = createMachineProfile(files(
      sec('homing_override', [
        p('axes', 'xy'),
        p('set_position_x', '0'),
        p('set_position_y', '5'),
        p('set_position_z', '10'),
        p('gcode', '\nG28\n'),
      ]),
    ), [], null);

    expect(profile.homingOverride).toEqual({
      axes: ['X', 'Y'],
      setPosition: { X: 0, Y: 5, Z: 10 },
      gcode: 'G28\n',
    });
  });

  it('defaults axes to XYZ, ignores non-numeric set positions, and dedupes axes', () => {
    const profile = createMachineProfile(files(
      sec('homing_override', [
        p('axes', 'XXYZ'),
        p('set_position_x', 'abc'),
        p('set_position_z', '-5'),
        p('gcode', 'G28'),
      ]),
    ), [], null);

    expect(profile.homingOverride).toEqual({
      axes: ['X', 'Y', 'Z'],
      setPosition: { Z: -5 },
      gcode: 'G28',
    });

    const noAxes = createMachineProfile(files(
      sec('homing_override', [p('gcode', 'G28')]),
    ), [], null);
    expect(noAxes.homingOverride).toEqual({
      axes: ['X', 'Y', 'Z'],
      setPosition: {},
      gcode: 'G28',
    });
  });

  it('returns null when there is no gcode body', () => {
    const profile = createMachineProfile(files(
      sec('homing_override', [p('axes', 'xyz')]),
    ), [], null);
    expect(profile.homingOverride).toBeNull();
  });
});

describe('geometry — point bounds', () => {
  const rectProfile = createMachineProfile(files(
    sec('stepper_x', [p('position_min', '-5'), p('position_max', '200')]),
    sec('stepper_y', [p('position_min', '-5'), p('position_max', '200')]),
  ), [], null);

  const roundProfile = createMachineProfile(files(
    sec('printer', [p('kinematics', 'delta'), p('print_radius', '100')]),
  ), [], null);

  it('isPointInBounds is inclusive on the rectangle and clamps min to 0', () => {
    expect(isPointInBounds(rectProfile, 100, 100)).toBe(true);
    expect(isPointInBounds(rectProfile, 0, 0)).toBe(true);
    expect(isPointInBounds(rectProfile, 200, 200)).toBe(true);
    expect(isPointInBounds(rectProfile, 200.1, 100)).toBe(false);
    expect(isPointInBounds(rectProfile, -1, 100)).toBe(false);
  });

  it('isPointInMoveBounds uses the unclamped move bounds', () => {
    expect(isPointInMoveBounds(rectProfile, -1, 100)).toBe(true);
    expect(isPointInMoveBounds(rectProfile, -5, -5)).toBe(true);
    expect(isPointInMoveBounds(rectProfile, -6, 0)).toBe(false);
    expect(isPointInMoveBounds(rectProfile, 201, 0)).toBe(false);
    expect(isPointInMoveBounds(rectProfile, 100, 201)).toBe(false);
  });

  it('round profiles reject points outside the radius', () => {
    expect(isPointInBounds(roundProfile, 60, 60)).toBe(true);
    expect(isPointInBounds(roundProfile, 80, 80)).toBe(false);
    expect(isPointInBounds(roundProfile, -100, 0)).toBe(true);
    expect(isPointInBounds(roundProfile, 101, 0)).toBe(false);
    expect(isPointInMoveBounds(roundProfile, 60, 60)).toBe(true);
    expect(isPointInMoveBounds(roundProfile, 80, 80)).toBe(false);
  });
});

describe('geometry — no-go zones', () => {
  const zones: NoGoZone[] = [
    { id: 'z1', name: 'Zone 1', x: 10, y: 10, width: 20, height: 20 },
    { id: 'z2', name: 'Zone 2', x: 100, y: 100, width: 10, height: 10 },
  ];
  const profile = createMachineProfile({}, zones, null);

  it('findZoneHit treats zone edges as inside and returns the first hit', () => {
    expect(findZoneHit(profile, 10, 10)).toBe(zones[0]);
    expect(findZoneHit(profile, 30, 30)).toBe(zones[0]);
    expect(findZoneHit(profile, 100, 100)).toBe(zones[1]);
    expect(findZoneHit(profile, 110, 110)).toBe(zones[1]);
    expect(findZoneHit(profile, 5, 5)).toBeNull();
    expect(findZoneHit(profile, 31, 20)).toBeNull();
    expect(findZoneHit(profile, 20, 31)).toBeNull();
  });

  // Geometry case table mirrored in backend/services/macro_sim.py and
  // tests/test_macro_sim.py — keep both sides identical.
  it('findPathZoneHit detects crossing, grazing and corner-touching segments', () => {
    // horizontal crossing
    expect(findPathZoneHit(profile, 0, 20, 40, 20)).toBe(zones[0]);
    // horizontal miss below the zone
    expect(findPathZoneHit(profile, 0, 5, 40, 5)).toBeNull();
    // grazing the top edge (inclusive)
    expect(findPathZoneHit(profile, 0, 30, 40, 30)).toBe(zones[0]);
    // starts outside, ends inside
    expect(findPathZoneHit(profile, 40, 20, 20, 20)).toBe(zones[0]);
    // touches a corner exactly
    expect(findPathZoneHit(profile, 0, 0, 10, 10)).toBe(zones[0]);
    // diagonal miss (stops short of the corner)
    expect(findPathZoneHit(profile, 0, 0, 9, 9)).toBeNull();
    // parallel to an edge and outside it
    expect(findPathZoneHit(profile, 0, 35, 40, 35)).toBeNull();
    // vertical crossing
    expect(findPathZoneHit(profile, 20, 0, 20, 40)).toBe(zones[0]);
    // zero-length segment inside / outside
    expect(findPathZoneHit(profile, 20, 20, 20, 20)).toBe(zones[0]);
    expect(findPathZoneHit(profile, 5, 5, 5, 5)).toBeNull();
    // crossing the second zone
    expect(findPathZoneHit(profile, 95, 105, 120, 105)).toBe(zones[1]);
    // short diagonal starting outside
    expect(findPathZoneHit(profile, 0, 0, 5, 5)).toBeNull();
  });

  it('returns null when there are no zones', () => {
    const empty = createMachineProfile({}, [], null);
    expect(findZoneHit(empty, 10, 10)).toBeNull();
    expect(findPathZoneHit(empty, 0, 0, 100, 100)).toBeNull();
  });
});

describe('getSectionParamValue', () => {
  it('returns the value of an active param, ignoring commented-out/missing ones', () => {
    const section = sec('gcode_macro', [
      p('gcode', 'G28'),
      p('x', '1', { is_commented_out: true }),
    ]);
    expect(getSectionParamValue(section, 'gcode')).toBe('G28');
    expect(getSectionParamValue(section, 'x')).toBe('');
    expect(getSectionParamValue(section, 'missing')).toBe('');
    expect(getSectionParamValue(undefined, 'gcode')).toBe('');
  });
});

describe('BED_MESH_CALIBRATE mesh coordinate precision (D-16)', () => {
  it('keeps designer mesh coordinates unrounded (fraction not truncated)', () => {
    const profile = createMachineProfile(
      files(
        sec('bed_mesh', [
          p('mesh_min', '0, 0'),
          p('mesh_max', '100, 100'),
          p('probe_count', '4'),
          p('horizontal_move_z', '6'),
        ]),
      ),
      [],
      null,
    );
    const points = profile.featurePoints.BED_MESH_CALIBRATE;
    expect(points).toHaveLength(16);
    expect(points[1].x).toBe(100 / 3);
    expect(points[1].x).not.toBe(Math.round((100 / 3) * 1000) / 1000);
  });
});
