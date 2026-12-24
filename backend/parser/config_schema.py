"""Klipper configuration section schema definitions.

Defines parameter types, defaults, enums, and required fields for all
known Klipper config sections. Used for UI rendering (dropdowns vs text inputs),
validation, and default value management.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Optional


class ParamType(str, Enum):
    STRING = "string"
    INT = "int"
    FLOAT = "float"
    BOOL = "bool"
    PIN = "pin"
    ENUM = "enum"
    MULTI_LINE = "multi_line"


@dataclass
class ParamDef:
    # Mutable BY DESIGN: `_set_rel` seeds relational constraints on the
    # shared ParamDef objects at import time and the schema's spread idiom
    # (SPI_BUS_PARAMS, FAN_BASE_PARAMS, PID_CONTROL_PARAMS) shares one
    # object across sibling sections. Do not mutate a ParamDef at request
    # time — after `_seed_relational_constraints()` the definitions are
    # read-only in practice.
    name: str
    param_type: ParamType = ParamType.STRING
    required: bool = False
    default: Optional[str] = None
    description: str = ""
    enum_values: list[str] = field(default_factory=list)
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    # Strict constant bounds — Klipper's `above=X` / `below=X` call-site
    # keywords, which are STRICT (v<=X / v>=X error), unlike the inclusive
    # `minval=` / `maxval=` mapped to min_val/max_val above. Kept separate so
    # a value exactly equal to the bound passes or fails correctly per source.
    strict_above: Optional[float] = None   # error when v <= strict_above
    strict_below: Optional[float] = None   # error when v >= strict_below
    unit: str = ""
    # Relational constraints (param-vs-param, same section). Ground truth:
    # klippy/configfile.py _get_wrapper — above=X errors when v<=X (strict),
    # below=X errors when v>=X (strict), between=(a,b) is INCLUSIVE.
    rel_above: Optional[str] = None      # this param must be strictly > <rel_above>
    rel_below: Optional[str] = None      # this param must be strictly < <rel_below>
    rel_between: Optional[tuple[str, str]] = None  # (low_param, high_param), inclusive
    rel_min: Optional[str] = None        # inclusive: error when v < <rel_min> (minval=ref)
    rel_max: Optional[str] = None        # inclusive: error when v > <rel_max> (maxval=ref)


@dataclass
class SectionDef:
    section_type: str
    display_name: str
    category: str  # hardware, sub_component, feature, config_helper
    component_group: str  # mainboard, sbc, toolhead, probe, accel, fan, stepper, etc.
    is_named: bool = False  # Whether it takes a name parameter
    name_references: str = ""  # What the name refers to (e.g., "stepper" for tmc sections)
    description: str = ""
    params: list[ParamDef] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)  # Required sections
    max_instances: int = 0  # 0 = unlimited


def _pin(name: str, desc: str = "", required: bool = False, default: Optional[str] = None) -> ParamDef:
    return ParamDef(name=name, param_type=ParamType.PIN, required=required, default=default, description=desc)


def _float(name: str, desc: str = "", required: bool = False, default: Optional[str] = None, unit: str = "", min_val: Optional[float] = None, max_val: Optional[float] = None, strict_above: Optional[float] = None, strict_below: Optional[float] = None) -> ParamDef:
    return ParamDef(name=name, param_type=ParamType.FLOAT, required=required, default=default, description=desc, unit=unit, min_val=min_val, max_val=max_val, strict_above=strict_above, strict_below=strict_below)


def _int(name: str, desc: str = "", required: bool = False, default: Optional[str] = None, min_val: Optional[float] = None, max_val: Optional[float] = None, strict_above: Optional[float] = None, strict_below: Optional[float] = None) -> ParamDef:
    return ParamDef(name=name, param_type=ParamType.INT, required=required, default=default, description=desc, min_val=min_val, max_val=max_val, strict_above=strict_above, strict_below=strict_below)


def _str(name: str, desc: str = "", required: bool = False, default: Optional[str] = None) -> ParamDef:
    return ParamDef(name=name, param_type=ParamType.STRING, required=required, default=default, description=desc)


def _bool(name: str, desc: str = "", required: bool = False, default: Optional[str] = None) -> ParamDef:
    return ParamDef(name=name, param_type=ParamType.BOOL, required=required, default=default, description=desc)


def _enum(name: str, values: list[str], desc: str = "", required: bool = False, default: Optional[str] = None) -> ParamDef:
    return ParamDef(name=name, param_type=ParamType.ENUM, enum_values=values, required=required, default=default, description=desc)


def _ml(name: str, desc: str = "", required: bool = False, default: Optional[str] = None) -> ParamDef:
    return ParamDef(name=name, param_type=ParamType.MULTI_LINE, required=required, default=default, description=desc)


# ─── Common parameter sets ───────────────────────────────────────

STEPPER_PARAMS = [
    _float("step_distance", "Distance per step in mm", default=""),
    _float("rotation_distance", "Distance per full rotation in mm", required=True, strict_above=0),
    _int("microsteps", "Microsteps per full step", required=True, min_val=1),
    _int("full_steps_per_rotation", "Steps per full motor rotation", default="200", min_val=1),
    _str("gear_ratio", "Gear ratio (e.g., 80:16 or 57:11, 2:1)"),
    _float("step_pulse_duration", "Step pulse duration", min_val=0, max_val=0.001),
    _pin("step_pin", "Step GPIO pin", required=True),
    _pin("dir_pin", "Direction GPIO pin", required=True),
    _pin("enable_pin", "Enable GPIO pin"),
    _pin("endstop_pin", "Endstop switch detection pin"),
    _float("position_min", "Minimum position", default="0", unit="mm"),
    _float("position_endstop", "Endstop position", unit="mm"),
    _float("position_max", "Maximum position", unit="mm"),
    _float("homing_speed", "Homing speed", default="5", unit="mm/s", strict_above=0),
    _float("homing_retract_dist", "Retract distance after homing", default="5", unit="mm", min_val=0),
    _float("homing_retract_speed", "Retract speed after homing", default="homing_speed", unit="mm/s", strict_above=0),
    _float("second_homing_speed", "Second homing speed", default="homing_speed/2", unit="mm/s", strict_above=0),
    _bool("homing_positive_dir", "Home in positive direction"),
]

TMC_UART_PARAMS = [
    _pin("uart_pin", "UART pin for TMC communication", required=True),
    _pin("tx_pin", "UART TX pin (if separate)"),
    _str("select_pins", "Select pins for UART mux"),
    _int("uart_address", "UART address (0-3)", default="0", min_val=0),
    _bool("interpolate", "Enable 256 microstep interpolation", default="True"),
    _float("run_current", "Motor run current in amps", required=True, strict_above=0),
    _float("hold_current", "Motor hold current", strict_above=0),
    _float("sense_resistor", "Sense resistor value", default="0.110", strict_above=0),
    _int("stealthchop_threshold", "StealthChop threshold velocity", default="0", min_val=0),
    _int("coolstep_threshold", "CoolStep threshold velocity", min_val=0),
    _int("high_velocity_threshold", "High velocity threshold", min_val=0),
    _pin("diag_pin", "Diagnostic pin for sensorless homing"),
    _str("driver_SGTHRS", "StallGuard threshold (TMC2209)"),
    _str("driver_MULTISTEP_FILT", "Multistep filter"),
    _str("driver_IHOLDDELAY", "Hold delay"),
    _str("driver_TPOWERDOWN", "Power down delay"),
    _str("driver_TBL", "Comparator blank time"),
    _str("driver_TOFF", "Off time"),
    _str("driver_HEND", "Hysteresis end value"),
    _str("driver_HSTRT", "Hysteresis start value"),
    _str("driver_PWM_AUTOGRAD", "Auto gradient"),
    _str("driver_PWM_AUTOSCALE", "Auto scale"),
    _str("driver_PWM_LIM", "PWM limit"),
    _str("driver_PWM_REG", "PWM regulation"),
    _str("driver_PWM_FREQ", "PWM frequency"),
    _str("driver_PWM_GRAD", "PWM gradient"),
    _str("driver_PWM_OFS", "PWM offset"),
    _str("driver_FREEWHEEL", "Freewheel mode"),
    _str("driver_SEMIN", "CoolStep minimum current"),
    _str("driver_SEUP", "CoolStep current up step"),
    _str("driver_SEMAX", "CoolStep maximum current"),
    _str("driver_SEDN", "CoolStep current down step"),
    _str("driver_SEIMIN", "CoolStep minimum current setting"),
]

TMC_SPI_PARAMS = [
    _pin("cs_pin", "SPI chip select pin", required=True),
    _str("spi_bus", "SPI bus"),
    _str("spi_speed", "SPI speed"),
    _pin("spi_software_sclk_pin", "Software SPI clock pin"),
    _pin("spi_software_mosi_pin", "Software SPI MOSI pin"),
    _pin("spi_software_miso_pin", "Software SPI MISO pin"),
    _int("chain_position", "SPI daisy-chain position", min_val=1),
    _int("chain_length", "SPI daisy-chain length", min_val=2),
    _bool("interpolate", "Enable 256 microstep interpolation", default="True"),
    _float("run_current", "Motor run current in amps", required=True, strict_above=0),
    _float("hold_current", "Motor hold current", strict_above=0),
    _float("sense_resistor", "Sense resistor value", default="0.110", strict_above=0),
    _int("stealthchop_threshold", "StealthChop threshold velocity", default="0", min_val=0),
    _int("coolstep_threshold", "CoolStep threshold velocity", min_val=0),
    _int("high_velocity_threshold", "High velocity threshold", min_val=0),
    _pin("diag0_pin", "Diagnostic pin 0 for sensorless homing"),
    _pin("diag1_pin", "Diagnostic pin 1 for sensorless homing"),
    _str("driver_SGT", "StallGuard threshold (TMC SPI drivers)"),
    _str("driver_*", "TMC driver register override"),
]

SENSOR_TYPE_ENUM = [
    "EPCOS 100K B57560G104F", "ATC Semitec 104GT-2", "ATC Semitec 104NT-4-R025H42G",
    "Generic 3950", "Honeywell 100K 135-104LAG-J01", "NTC 100K MGB18-104F39050L32",
    "SliceEngineering 450", "TDK NTCG104LH104JT1",
    "PT100 INA826", "PT1000", "AD595", "AD597", "AD8494", "AD8495", "AD8496", "AD8497",
    "MAX6675", "MAX31855", "MAX31856", "MAX31865",
    "BME280", "AHT10", "HTU21D", "SHT21", "lm75", "temperature_mcu", "temperature_host",
    "DS18B20", "temperature_combined",
]

# RTD / thermocouple sensor-class params (spi_temperature.py MAX31865/MAX31856).
# A sensor class is instantiated with the config of WHATEVER section declares
# it: heaters.py Heater.__init__ -> setup_sensor(config) (heaters.py:280-300)
# passes the SAME section to the sensor factory, so [extruder] with
# sensor_type: MAX31865 reads rtd_nominal_r / rtd_reference_r (:285-286),
# rtd_use_50Hz_filter (:334) and rtd_num_of_wires (:336) right there. Spread
# into every section whose sensor_type takes the generic SENSOR_TYPE_ENUM —
# NOT into fixed-enum sections ([angle], [load_cell], [probe_eddy_current],
# [load_cell_probe]), which cannot host an RTD/TC chip.
RTD_TC_PARAMS = [
    _float("rtd_nominal_r", "RTD nominal resistance at 0°C (ohms)", strict_above=0),
    _int("rtd_num_of_wires", "RTD wire count (2/3/4)"),
    _float("rtd_reference_r", "RTD reference wire resistance (ohms)", strict_above=0),
    _bool("rtd_use_50Hz_filter", "Enable RTD 50 Hz noise filter"),
    # tc_type / tc_averaging_count are getchoice-read by MAX31856
    # (spi_temperature.py:165-184): an invalid value is a config-load
    # hard-fail, so they must be enums, not free-form str/int.
    _enum("tc_type", ["B", "E", "J", "K", "N", "R", "S", "T"], "Thermocouple type", default="K"),
    _bool("tc_use_50Hz_filter", "Enable TC 50 Hz noise filter"),
    _enum("tc_averaging_count", ["1", "2", "4", "8", "16"], "TC sample averaging count", default="1"),
]

# Full SPI bus parameter family, mirroring bus.py MCU_SPI_from_config:
# hardware bus (spi_bus) OR software bus (the three spi_software_* pins) plus
# optional chip select and clock speed. Reused by every SPI-bus section so the
# family is modeled once (like STEPPER_PARAMS).
SPI_BUS_PARAMS = [
    _pin("cs_pin", "SPI chip select pin"),
    _str("spi_bus", "SPI bus name (hardware SPI)"),
    _int("spi_speed", "SPI clock speed in Hz", min_val=100000),
    _pin("spi_software_sclk_pin", "Software SPI clock pin"),
    _pin("spi_software_mosi_pin", "Software SPI MOSI pin"),
    _pin("spi_software_miso_pin", "Software SPI MISO pin"),
]

# Full I2C bus parameter family, mirroring bus.py MCU_I2C_from_config:
# hardware bus (i2c_bus) OR software bus (the two i2c_software_* pins), with
# address, speed, and an optional alternate MCU. Reused by every I2C-bus
# section so the family is modeled once (like STEPPER_PARAMS).
I2C_BUS_PARAMS = [
    _str("i2c_mcu", "I2C MCU name (defaults to the main mcu)"),
    _str("i2c_bus", "I2C bus name (hardware I2C)"),
    _int("i2c_address", "I2C device address (0-127)", min_val=0, max_val=127),
    _int("i2c_speed", "I2C clock speed in Hz", min_val=100000),
    _pin("i2c_software_scl_pin", "Software I2C SCL pin"),
    _pin("i2c_software_sda_pin", "Software I2C SDA pin"),
]

# Shared fan parameter family (fan.py Fan.__init__): every fan section
# spreads this. heater_fan is the only outlier — Fan(default_shutdown_speed=1.0)
# — so it calls the builder with shutdown_speed_default="1.0".
def _fan_base_params(*, shutdown_speed_default: str = "0") -> list[ParamDef]:
    return [
        _pin("pin", "Fan output pin", required=True),
        _float("max_power", "Maximum power", default="1.0", max_val=1, strict_above=0),
        _float("shutdown_speed", "Shutdown speed", default=shutdown_speed_default, min_val=0, max_val=1),
        _float("cycle_time", "PWM cycle time", default="0.010", unit="s", strict_above=0),
        _bool("hardware_pwm", "Use hardware PWM", default="False"),
        _float("kick_start_time", "Kick start time", default="0.100", unit="s", min_val=0),
        _float("off_below", "Off below this speed", default="0.0", min_val=0, max_val=1),
        _pin("tachometer_pin", "Tachometer input pin"),
        _int("tachometer_ppr", "Tachometer pulses per revolution", default="2", min_val=1),
        _float("tachometer_poll_interval", "Tachometer poll interval", default="0.0015", strict_above=0),
        _pin("enable_pin", "Enable pin"),
    ]


FAN_BASE_PARAMS = _fan_base_params()

# Shared heater/PID control family (heaters.py; watermark + pid). The PID
# auto-saved lowercase set belongs to heater-like sections; temperature_fan
# has a watermark default and no auto-saved params, so it calls the builder.
def _pid_control_params(
    *, control_default: str = "pid", autosave: bool = True,
) -> list[ParamDef]:
    params = [
        _enum("control", ["watermark", "pid"], "Control algorithm", default=control_default),
        _float("pid_Kp", "PID proportional"),
        _float("pid_Ki", "PID integral"),
        _float("pid_Kd", "PID derivative"),
    ]
    if autosave:
        params += [
            _float("pid_kp", "PID proportional (auto-saved)"),
            _float("pid_ki", "PID integral (auto-saved)"),
            _float("pid_kd", "PID derivative (auto-saved)"),
        ]
    params.append(
        _float("max_delta", "Max temperature delta for watermark control", default="2.0", strict_above=0)
    )
    return params


PID_CONTROL_PARAMS = _pid_control_params()

# ─── Section Definitions ────────────────────────────────────────

SECTION_DEFS: dict[str, SectionDef] = {}


def _register(sd: SectionDef):
    SECTION_DEFS[sd.section_type] = sd


KINEMATICS_TYPES = [
    "cartesian", "corexy", "corexz", "delta", "deltesian",
    "polar", "rotary_delta", "winch", "hybrid_corexy", "hybrid_corexz",
    "generic_cartesian", "none",
]

LETTERED_STEPPER_PARAMS = [
    _float("step_distance", "Distance per step in mm", default=""),
    _float("rotation_distance", "Distance per full rotation in mm", strict_above=0),
    _int("microsteps", "Microsteps per full step", required=True, min_val=1),
    _int("full_steps_per_rotation", "Steps per full motor rotation", default="200", min_val=1),
    _str("gear_ratio", "Gear ratio (for geared rotary_delta steppers)"),
    _float("step_pulse_duration", "Step pulse duration", min_val=0, max_val=0.001),
    _pin("step_pin", "Step GPIO pin", required=True),
    _pin("dir_pin", "Direction GPIO pin", required=True),
    _pin("enable_pin", "Enable GPIO pin"),
    _pin("endstop_pin", "Endstop switch detection pin"),
    _float("position_min", "Minimum position", default="0", unit="mm"),
    _float("position_endstop", "Endstop position", unit="mm"),
    _float("position_max", "Maximum position", unit="mm"),
    _float("homing_speed", "Homing speed", default="5", unit="mm/s", strict_above=0),
    _float("homing_retract_dist", "Retract distance after homing", default="5", unit="mm", min_val=0),
    _float("homing_retract_speed", "Retract speed after homing", default="homing_speed", unit="mm/s", strict_above=0),
    _float("second_homing_speed", "Second homing speed", default="homing_speed/2", unit="mm/s", strict_above=0),
    _bool("homing_positive_dir", "Home in positive direction"),
    _float("arm_length", "Delta arm length", unit="mm"),
    _float("angle", "Tower or arm angle", unit="degrees"),
    _float("upper_arm_length", "Rotary delta upper arm length", unit="mm", strict_above=0),
    _float("lower_arm_length", "Rotary delta lower arm length", unit="mm", strict_above=0),
    _float("anchor_x", "Winch anchor X coordinate", unit="mm"),
    _float("anchor_y", "Winch anchor Y coordinate", unit="mm"),
    _float("anchor_z", "Winch anchor Z coordinate", unit="mm"),
]


def _set_rel(section_type: str, param_name: str, **kwargs) -> None:
    """Apply a relational constraint to a param on a registered section."""
    sd = SECTION_DEFS.get(section_type)
    if sd is None:
        return
    pd = next((p for p in sd.params if p.name == param_name), None)
    if pd is None:
        return
    for key, val in kwargs.items():
        setattr(pd, key, val)


# Section registrations (all 111 _register calls + family loops) live in
# config_schema_data; importing it here executes them against SECTION_DEFS.
from parser import config_schema_data  # noqa: E402,F401


def _seed_relational_constraints() -> None:
    """Populate same-section param-vs-param relations (ground truth: Klipper's
    getfloat above=/below=/minval=/maxval= call sites; verified 2026-08-25 and
    2026-08-30).

    Deliberately NOT seeded (cross-section -> 3r): delta.arm_length vs radius,
    deltesian.arm_length vs arm_x. Delta/deltesian/rotary_delta lettered
    steppers pass need_position_minmax=False (delta.py:16-23,
    deltesian.py:20-24, rotary_delta.py:13-18) — Klipper never reads their
    position_min/position_max, so they must stay unseeded.
    """
    # Heater max_temp must be strictly above min_temp (heaters.py:29,
    # temperature_sensor.py:18, temperature_probe.py:88).
    for sec in ("extruder", "extruder1", "extruder2", "heater_bed",
                "heater_generic", "temperature_fan", "z_thermal_adjust",
                "temperature_sensor", "temperature_probe"):
        _set_rel(sec, "max_temp", rel_above="min_temp")

    # Cartesian rails via LookupMultiRail/LookupRail with
    # need_position_minmax=True (stepper.py:348-357):
    #   position_max strictly above position_min (above= -> v<=ref errors)
    #   position_endstop within [position_min, position_max] (INCLUSIVE)
    # dual_carriage rail via cartesian.py:29 LookupMultiRail (same code path);
    # stepper_arm via polar.py:34 LookupRail.
    for sec in ("stepper_x", "stepper_y", "stepper_z",
                "dual_carriage", "stepper_arm"):
        _set_rel(sec, "position_max", rel_above="position_min")
        _set_rel(sec, "position_endstop", rel_between=("position_min", "position_max"))

    # Servo maximum_pulse_width strictly above minimum_pulse_width (servo.py:17).
    _set_rel("servo", "maximum_pulse_width", rel_above="minimum_pulse_width")

    # min_extrude_temp within [min_temp, max_temp] INCLUSIVE
    # (heaters.py:34-35 minval=self.min_temp, maxval=self.max_temp).
    # Seeding the base extruder propagates: extruder1..7 copy its ParamDef list.
    _set_rel("extruder", "min_extrude_temp", rel_between=("min_temp", "max_temp"))

    # temperature_fan target_temp within [min_temp, max_temp] INCLUSIVE
    # (temperature_fan.py:34-36).
    _set_rel("temperature_fan", "target_temp", rel_between=("min_temp", "max_temp"))

    # resonance_tester max_freq / max_freq_z minval=self.min_freq INCLUSIVE
    # (resonance_tester.py:60-64).
    _set_rel("resonance_tester", "max_freq", rel_min="min_freq")
    _set_rel("resonance_tester", "max_freq_z", rel_min="min_freq")

    # filament_diameter minval=self.nozzle_diameter INCLUSIVE
    # (kinematics/extruder.py:151-152).
    _set_rel("extruder", "filament_diameter", rel_min="nozzle_diameter")

    # Constant bounds found in the same call sites (verified 2026-08-30):
    # servo.py:15-18 both widths below=SERVO_SIGNAL_PERIOD (0.020, strict);
    # static_pwm_clock.py:16 frequency above=1/0.3 (strict).
    _set_rel("servo", "minimum_pulse_width", strict_below=0.020)
    _set_rel("servo", "maximum_pulse_width", strict_below=0.020)
    _set_rel("static_pwm_clock", "frequency", strict_above=1 / 0.3)

    # stepper_left/right share STEPPER_PARAMS objects with stepper_x, but
    # deltesian.py:20-24 passes need_position_minmax=False — Klipper never
    # reads their position bounds. Swap the shared position ParamDefs for
    # private unseeded copies so the stepper_x relation cannot leak.
    # (stepper_arm shares the SAME objects and SHOULD be seeded via polar.py
    # LookupRail default — no copy there.)
    for sec in ("stepper_left", "stepper_right"):
        sd = SECTION_DEFS[sec]
        sd.params = [
            replace(p, rel_above=None, rel_below=None, rel_between=None,
                    rel_min=None, rel_max=None)
            if p.name in ("position_max", "position_endstop") else p
            for p in sd.params
        ]


_seed_relational_constraints()


def get_section_def(section_type: str) -> Optional[SectionDef]:
    """Get the schema for a section type."""
    return SECTION_DEFS.get(section_type)


def get_all_section_types() -> list[str]:
    """Get all registered section types."""
    return sorted(SECTION_DEFS.keys())
