/**
 * Section-type taxonomy — single source of truth.
 *
 * Previously restated in AddMenu, SettingsPanel (quick add lists + sidebar
 * labels), graphBuilder and graphStore (the last two also re-declared the
 * types INSIDE a store action), and they had drifted: SettingsPanel dropped
 * tmc2660 / smart_effector / pca9533 / pca9632 from AddMenu's lists, put
 * `servo` under `pin` instead of its own group, and graphStore's
 * COMPONENT_GROUP_MAP omitted the feature tail (so a lone `bed_mesh` node
 * grouped as `bed_mesh` while a grouped one used `bed_leveling`).
 *
 * House rule (D-04 tie-break): AddMenu's lists are the superset and the
 * grouping authority; `servo` keeps its own group. The law test in
 * __tests__/sectionGroups.test.ts imports these constants so drift cannot
 * silently recur.
 */

export interface SectionGroup {
  group: string;
  label: string;
  types: string[];
}

export const CARTESIAN_STEPPERS = [
  'stepper_x', 'stepper_y', 'stepper_z', 'stepper_z1', 'stepper_z2', 'stepper_z3',
  'manual_stepper', 'extruder_stepper', 'dual_carriage',
];
export const DELTA_STEPPERS = [
  'stepper_a', 'stepper_b', 'stepper_c', 'manual_stepper', 'extruder_stepper',
];
export const DELTA_KINEMATICS: ReadonlySet<string> = new Set(['delta', 'rotary_delta']);

export const STEPPER_DRIVER_TYPES = [
  'tmc2209', 'tmc2208', 'tmc2130', 'tmc2240', 'tmc5160', 'tmc2660',
];
export const PROBE_SECTION_TYPES = [
  'probe', 'bltouch', 'smart_effector', 'probe_eddy_current',
];

export const SUB_COMPONENT_GROUPS: SectionGroup[] = [
  { group: 'stepper', label: 'Steppers', types: CARTESIAN_STEPPERS },
  { group: 'stepper_driver', label: 'Stepper Drivers', types: STEPPER_DRIVER_TYPES },
  { group: 'extruder', label: 'Extruders', types: ['extruder', 'extruder1', 'extruder2'] },
  { group: 'heater', label: 'Heaters', types: ['heater_bed', 'heater_generic'] },
  { group: 'fan', label: 'Fans', types: ['fan', 'heater_fan', 'controller_fan', 'temperature_fan', 'fan_generic'] },
  { group: 'temperature', label: 'Temperature Sensors', types: ['temperature_sensor'] },
  { group: 'probe', label: 'Probes', types: PROBE_SECTION_TYPES },
  { group: 'led', label: 'LEDs', types: ['neopixel', 'dotstar', 'led', 'pca9533', 'pca9632'] },
  { group: 'display', label: 'Displays', types: ['display'] },
  { group: 'servo', label: 'Servos', types: ['servo'] },
  { group: 'pin', label: 'Output Pins', types: ['output_pin', 'gcode_button', 'pwm_tool'] },
  { group: 'filament_sensor', label: 'Filament Sensors', types: ['filament_switch_sensor', 'filament_motion_sensor'] },
  { group: 'accelerometer', label: 'Accelerometers', types: ['adxl345', 'lis2dw', 'lis3dh', 'bmi160', 'mpu9250', 'icm20948'] },
  { group: 'mcu', label: 'MCU', types: ['mcu'] },
];

export const FEATURE_GROUPS: SectionGroup[] = [
  { group: 'bed_leveling', label: 'Bed Leveling', types: ['bed_mesh', 'z_tilt', 'quad_gantry_level', 'screws_tilt_adjust', 'bed_screws', 'bed_tilt', 'skew_correction', 'axis_twist_compensation'] },
  { group: 'homing', label: 'Homing', types: ['safe_z_home', 'homing_override', 'endstop_phase'] },
  { group: 'resonance', label: 'Resonance', types: ['input_shaper', 'resonance_tester'] },
  { group: 'gcode', label: 'G-Code Features', types: ['virtual_sdcard', 'pause_resume', 'firmware_retraction', 'force_move', 'idle_timeout', 'gcode_macro', 'delayed_gcode', 'gcode_arcs', 'respond', 'exclude_object', 'save_variables'] },
];

/** Sub-component types for graph classification (includes `printer`, which is
 *  graphed on the printer node but never offered in the add list). */
export const SUB_COMPONENT_TYPES: ReadonlySet<string> = new Set([
  ...SUB_COMPONENT_GROUPS.flatMap((g) => g.types),
  'printer',
]);

/** Feature types for graph classification (`display_status` is an internal
 *  Klipper section: graphed as a feature, deliberately absent from the menu). */
export const FEATURE_TYPES: ReadonlySet<string> = new Set([
  ...FEATURE_GROUPS.flatMap((g) => g.types),
  'display_status',
]);

export const STEPPER_SECTION_RE = /^stepper_([a-z]+)(\d+)?$/;
export const EXTRUDER_SECTION_RE = /^extruder(\d+)?$/;

export function isDynamicSubComponentType(sectionType: string): boolean {
  return STEPPER_SECTION_RE.test(sectionType) || EXTRUDER_SECTION_RE.test(sectionType);
}

/** Section type → component group used for graph grouping and coloring. */
export const COMPONENT_GROUP_MAP: Record<string, string> = {
  ...Object.fromEntries(
    SUB_COMPONENT_GROUPS.flatMap(({ group, types }) => types.map((t) => [t, group] as const)),
  ),
  printer: 'printer',
  // Graph group ids for features: bed_leveling / homing / resonance come from
  // the feature group ids; the gcode menu group maps only macros to their
  // own graph group (other gcode features group by section type).
  ...Object.fromEntries(
    FEATURE_GROUPS.filter((g) => g.group !== 'gcode')
      .flatMap(({ group, types }) => types.map((t) => [t, group] as const)),
  ),
  gcode_macro: 'gcode_macro',
  delayed_gcode: 'gcode_macro',
};

export function getComponentGroup(sectionType: string, isFeature = false): string {
  if (STEPPER_SECTION_RE.test(sectionType)) return 'stepper';
  if (EXTRUDER_SECTION_RE.test(sectionType)) return 'extruder';
  return COMPONENT_GROUP_MAP[sectionType] || (isFeature ? sectionType : 'other');
}

/** Human-readable group names (graph group nodes + sidebar foldouts). */
export const GROUP_DISPLAY_NAMES: Record<string, string> = {
  stepper: 'Steppers',
  stepper_driver: 'Stepper Drivers',
  extruder: 'Extruders',
  heater: 'Heaters',
  fan: 'Fans',
  temperature: 'Temperature Sensors',
  probe: 'Probes',
  led: 'LEDs',
  display: 'Displays',
  servo: 'Servos',
  pin: 'Output Pins',
  filament_sensor: 'Filament Sensors',
  accelerometer: 'Accelerometers',
  gcode_macro: 'G-Code Macros',
  bed_leveling: 'Bed Leveling',
  homing: 'Homing',
  resonance: 'Resonance',
  printer: 'Printer',
  mcu: 'MCU',
  other: 'Other',
};

/** The sub-component add menu for a printer's kinematics: the cartesian
 *  stepper list swaps for the delta list on delta machines. */
export function subComponentGroupsForKinematics(kinematics: string): SectionGroup[] {
  return SUB_COMPONENT_GROUPS.map((g) =>
    g.group === 'stepper'
      ? { ...g, types: DELTA_KINEMATICS.has(kinematics) ? DELTA_STEPPERS : CARTESIAN_STEPPERS }
      : g,
  );
}
