"""D-06 schema-family parity: fan base and heater PID families are modeled once.

RED before consolidation: the fan sections disagreed on `cycle_time` unit
(fan had "s", the other four lacked it) and the heater-family sections
disagreed on `control` / `max_delta` descriptions; `temperature_fan` was also
missing `unit="°C"` on `min_temp` / `max_temp`.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from parser import config_schema as cs  # noqa: E402

FAN_SECTIONS = ['fan', 'heater_fan', 'controller_fan', 'temperature_fan', 'fan_generic']
FAN_BASE_NAMES = [
    'pin', 'max_power', 'shutdown_speed', 'cycle_time', 'hardware_pwm',
    'kick_start_time', 'off_below', 'tachometer_pin', 'tachometer_ppr',
    'tachometer_poll_interval', 'enable_pin',
]
PID_BASE_SECTIONS = ['extruder', 'heater_bed', 'heater_generic']
PID_ALL_SECTIONS = ['extruder', 'heater_bed', 'heater_generic', 'temperature_fan']
PID_SHARED_NAMES = ['control', 'pid_Kp', 'pid_Ki', 'pid_Kd', 'max_delta']
PID_AUTOSAVE_NAMES = ['pid_kp', 'pid_ki', 'pid_kd']
PID_BASE_NAMES = [
    'control', 'pid_Kp', 'pid_Ki', 'pid_Kd', 'pid_kp', 'pid_ki', 'pid_kd', 'max_delta',
]


def _by_name(section: str) -> dict:
    return {p.name: p for p in cs.SECTION_DEFS[section].params}


def test_fan_base_params_is_the_shared_family():
    assert hasattr(cs, 'FAN_BASE_PARAMS')
    base = {p.name: p for p in cs.FAN_BASE_PARAMS}
    assert list(base) == FAN_BASE_NAMES
    for sec in FAN_SECTIONS:
        params = _by_name(sec)
        for name in FAN_BASE_NAMES:
            assert name in params, f'{sec} missing {name}'
            if sec != 'heater_fan':
                assert params[name] is base[name], (
                    f'{sec}.{name} is not the shared FAN_BASE_PARAMS instance'
                )
            else:
                if name == 'shutdown_speed':
                    assert params[name].default == '1.0'
                else:
                    assert params[name] == base[name], f'heater_fan.{name} drifted from base'


def test_fan_shutdown_speed_defaults_only_heater_fan_differs():
    # fan.py Fan(default_shutdown_speed=1.0) for heater_fan, 0 for the rest.
    defaults = {s: _by_name(s)['shutdown_speed'].default for s in FAN_SECTIONS}
    assert defaults == {
        'fan': '0', 'heater_fan': '1.0', 'controller_fan': '0',
        'temperature_fan': '0', 'fan_generic': '0',
    }


def test_pid_control_params_is_the_shared_family():
    assert hasattr(cs, 'PID_CONTROL_PARAMS')
    base = {p.name: p for p in cs.PID_CONTROL_PARAMS}
    assert list(base) == PID_BASE_NAMES

    for sec in PID_BASE_SECTIONS:
        params = _by_name(sec)
        for name in PID_BASE_NAMES:
            assert name in params, f'{sec} missing {name}'
            assert params[name] is base[name], (
                f'{sec}.{name} is not the shared PID_CONTROL_PARAMS instance'
            )

    tf = _by_name('temperature_fan')
    for name in PID_SHARED_NAMES:
        assert name in tf, f'temperature_fan missing {name}'
        if name == 'control':
            assert tf[name].default == 'watermark'
            assert tf[name].description == base[name].description
            assert tf[name].enum_values == base[name].enum_values
        else:
            assert tf[name] == base[name], f'temperature_fan.{name} drifted from base'
    for autosave in PID_AUTOSAVE_NAMES:
        assert autosave not in tf


def test_temperature_fan_units_match_heater_family():
    tf = _by_name('temperature_fan')
    for name in ('min_temp', 'max_temp'):
        assert tf[name].unit == '°C', f'temperature_fan.{name} missing °C unit'
        assert tf[name].unit == _by_name('heater_bed')[name].unit
