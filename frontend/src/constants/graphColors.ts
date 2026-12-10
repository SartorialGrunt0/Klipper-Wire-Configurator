/**
 * Shared graph color maps and hardware geometry styles.
 *
 * Single source of truth for node/edge coloring. Previously duplicated
 * across HardwareNode, FeatureNode, SubComponentNode, GroupNode,
 * ConfigurationEdge, CommunicationEdge, and graphStore.
 */

/** Hardware type → node fill color (CSS variables, theme-aware) */
export const HARDWARE_COLORS: Record<string, string> = {
  sbc: 'var(--color-sbc)',
  mainboard: 'var(--color-mainboard)',
  toolhead: 'var(--color-toolhead)',
  expander: 'var(--color-expander)',
  config_file: 'var(--color-graph-hue-teal-deep)',
  probe: 'var(--color-probe)',
  accelerometer: 'var(--color-accelerometer)',
  other: 'var(--color-other)',
};

/** Hardware type → border radius shape */
export const HARDWARE_SHAPES: Record<string, string> = {
  sbc: 'rounded-xl',
  mainboard: 'rounded-lg',
  toolhead: 'rounded-2xl',
  expander: 'rounded-lg',
  config_file: 'rounded-md',
  probe: 'rounded-xl',
  accelerometer: 'rounded-lg',
  other: 'rounded-md',
};

/** Group node component-group colors (feature-bearing groups) */
export const GROUP_NODE_COLORS: Record<string, string> = {
  stepper: 'var(--color-graph-hue-blue)',
  stepper_driver: 'var(--color-graph-hue-indigo)',
  extruder: 'var(--color-graph-hue-orange)',
  heater: 'var(--color-graph-hue-red)',
  fan: 'var(--color-graph-hue-cyan)',
  probe: 'var(--color-graph-hue-pink)',
  temperature: 'var(--color-graph-hue-amber)',
  accelerometer: 'var(--color-graph-hue-lime)',
  led: 'var(--color-graph-hue-purple)',
  servo: 'var(--color-graph-hue-teal)',
  pin: 'var(--color-graph-hue-slate)',
  display: 'var(--color-graph-hue-violet)',
  filament_sensor: 'var(--color-graph-hue-fuchsia)',
  gcode_macro: 'var(--color-graph-hue-green)',
  bed_leveling: 'var(--color-graph-hue-violet)',
  homing: 'var(--color-graph-hue-pink)',
  resonance: 'var(--color-graph-hue-amber)',
  other: 'var(--color-graph-hue-gray)',
};

/** Sub-component node component-group colors (hardware child tiles) */
export const SUBCOMPONENT_COLORS: Record<string, string> = {
  stepper: 'var(--color-graph-hue-blue)',
  stepper_driver: 'var(--color-graph-hue-indigo)',
  extruder: 'var(--color-graph-hue-orange)',
  heater: 'var(--color-graph-hue-red)',
  fan: 'var(--color-graph-hue-cyan)',
  probe: 'var(--color-graph-hue-pink)',
  temperature: 'var(--color-graph-hue-amber)',
  accelerometer: 'var(--color-graph-hue-lime)',
  led: 'var(--color-graph-hue-purple)',
  servo: 'var(--color-graph-hue-teal)',
  pin: 'var(--color-graph-hue-slate)',
  display: 'var(--color-graph-hue-violet)',
  filament_sensor: 'var(--color-graph-hue-fuchsia)',
  sensor: 'var(--color-graph-hue-sky)',
  mcu: 'var(--color-graph-hue-green)',
  other: 'var(--color-graph-hue-gray)',
};

/** Feature section-type colors */
export const FEATURE_COLORS: Record<string, string> = {
  bed_mesh: 'var(--color-graph-hue-violet)',
  z_tilt: 'var(--color-graph-hue-indigo)',
  quad_gantry_level: 'var(--color-graph-hue-indigo)',
  skew_correction: 'var(--color-graph-hue-violet-light)',
  input_shaper: 'var(--color-graph-hue-amber)',
  resonance_tester: 'var(--color-graph-hue-amber)',
  firmware_retraction: 'var(--color-graph-hue-orange)',
  pressure_advance: 'var(--color-graph-hue-orange)',
  gcode_macro: 'var(--color-graph-hue-green)',
  idle_timeout: 'var(--color-graph-hue-slate)',
  save_variables: 'var(--color-graph-hue-slate)',
  virtual_sdcard: 'var(--color-graph-hue-slate)',
  pause_resume: 'var(--color-graph-hue-cyan)',
  respond: 'var(--color-graph-hue-cyan)',
  exclude_object: 'var(--color-graph-hue-cyan)',
  force_move: 'var(--color-graph-hue-red)',
  homing_override: 'var(--color-graph-hue-pink)',
  safe_z_home: 'var(--color-graph-hue-pink)',
  endstop_phase: 'var(--color-graph-hue-blue)',
  default: 'var(--color-graph-hue-gray)',
};

/** Communication type → edge color */
export const COMM_COLORS: Record<string, string> = {
  usb: 'var(--color-usb)',
  canbus: 'var(--color-canbus)',
  uart: 'var(--color-uart)',
};

/** Communication type → display label */
export const COMM_LABELS: Record<string, string> = {
  usb: 'USB',
  canbus: 'CAN',
  uart: 'UART',
};

/** Communication type → expanded description */
export const COMM_DESCRIPTIONS: Record<string, string> = {
  usb: 'Universal Serial Bus',
  canbus: 'Controller Area Network',
  uart: 'Universal Async Receiver/Transmitter',
};

/**
 * Hardware type → fixed hex edge color (used when stamping edge data at
 * creation time, so the color survives graph rebuilds without node lookup).
 */
export const HARDWARE_HEX_COLORS: Record<string, string> = {
  sbc: 'var(--color-graph-hue-green)',
  mainboard: 'var(--color-graph-hue-sky-light)',
  toolhead: 'var(--color-graph-hue-pink-light)',
  expander: 'var(--color-graph-hue-violet-light)',
  config_file: 'var(--color-graph-hue-teal-deep)',
  probe: 'var(--color-graph-hue-pink)',
  accelerometer: 'var(--color-graph-hue-lime)',
  other: 'var(--color-graph-hue-slate)',
};

export function getHardwareHexColor(hwType: string): string {
  return HARDWARE_HEX_COLORS[hwType] || HARDWARE_HEX_COLORS.other;
}

/**
 * Alpha wash of a color at the strength of an old literal hex-alpha suffix
 * ('22' meant 0x22/255 ≈ 13% opacity). Concatenating a suffix onto the color
 * string (`${color}22`) is only valid while colors are bare hex; the theme
 * sweep turned them into `var(--…)` references, and `var(--x)22` is an
 * invalid color browsers silently drop — the wash vanished in both themes.
 * color-mix() is the composable alpha over a custom property, the same
 * primitive Tailwind v4's own `/15` modifiers compile to (PR #50 B2).
 */
export function withAlpha(color: string, hex2: string): string {
  const pct = (parseInt(hex2, 16) / 255) * 100;
  return `color-mix(in srgb, ${color} ${pct.toFixed(1)}%, transparent)`;
}
