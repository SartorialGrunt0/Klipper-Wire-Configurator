import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from parser.config_parser import parse_config
from parser.validator import validate_config, validate_project_configs
import services.warning_acknowledgments as wa
from services.warning_acknowledgments import acknowledge_warning_for_section


def _validate(text: str):
    return validate_config(parse_config(text, 'printer.cfg'))


def _validate_project(files: dict[str, str]):
    return validate_project_configs({
        filename: parse_config(text, filename)
        for filename, text in files.items()
    })


def test_autotune_tmc_is_valid_plugin_section():
    result = _validate('[autotune_tmc extruder]\nmotor: siboor-14sth20-1004a\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_display_i2c_params_are_valid():
    result = _validate('[display]\nlcd_type: ssd1306\ni2c_mcu: host_mcu\ni2c_bus: i2c.1\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_display_glyph_is_valid():
    result = _validate('[display_glyph feedrate]\ndata:\n  ................\n  ................\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_display_analog_buttons_can_share_pin():
    result = _validate(
        '[display]\n'
        'lcd_type: hd44780\n'
        'rs_pin: gpio1\n'
        'e_pin: gpio2\n'
        'd4_pin: gpio3\n'
        'd5_pin: gpio4\n'
        'd6_pin: gpio5\n'
        'd7_pin: gpio6\n'
        'up_pin: gpio7\n'
        'analog_range_up_pin: 9000, 13000\n'
        'down_pin: gpio7\n'
        'analog_range_down_pin: 800, 1300\n'
        'click_pin: gpio7\n'
        'analog_range_click_pin: 2000, 2500\n'
        'back_pin: gpio7\n'
        'analog_range_back_pin: 4500, 5000\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_bltouch_lift_speed_is_valid():
    result = _validate('[bltouch]\nsensor_pin: ^P1.27\ncontrol_pin: P1.23\nlift_speed: 7\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_tmc2130_diag1_pin_and_driver_sgt_are_valid():
    result = _validate(
        '[stepper_x]\n'
        'step_pin: gpio11\n'
        'dir_pin: !gpio10\n'
        'microsteps: 16\n'
        'rotation_distance: 40\n'
        'endstop_pin: ^gpio4\n'
        'position_endstop: 0\n'
        'position_max: 235\n\n'
        '[tmc2130 stepper_x]\n'
        'cs_pin: gpio9\n'
        'diag1_pin: ^!gpio3\n'
        'driver_SGT: -64\n'
        'run_current: 0.580\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_sensorless_homing_warns_when_virtual_endstop_defaults_retract_distance():
    result = _validate(
        '[stepper_x]\n'
        'step_pin: gpio11\n'
        'dir_pin: !gpio10\n'
        'microsteps: 16\n'
        'rotation_distance: 40\n'
        'endstop_pin: tmc2130_stepper_x:virtual_endstop\n'
        'position_endstop: 0\n'
        'position_max: 235\n\n'
        '[tmc2130 stepper_x]\n'
        'cs_pin: gpio9\n'
        'diag1_pin: ^!gpio3\n'
        'driver_SGT: -64\n'
        'run_current: 0.580\n'
    )

    assert result.has_warnings
    assert any(error.param == '' and 'homing_retract_dist' in error.message for error in result.errors)
    assert not result.has_errors


def test_mcp4018_software_i2c_and_wiper_are_valid():
    result = _validate(
        '[mcp4018 my_digipot]\n'
        'i2c_software_scl_pin: gpio1\n'
        'i2c_software_sda_pin: gpio2\n'
        'wiper: 0.5\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_heater_fan_tachometer_pin_is_valid():
    result = _validate('[heater_fan hotend_fan]\npin: gpio5\ntachometer_pin: gpio16\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_heater_fan_hardware_pwm_and_enable_pin_are_valid():
    result = _validate(
        '[heater_fan hotend_fan]\n'
        'pin: gpio5\n'
        'hardware_pwm: True\n'
        'enable_pin: gpio6\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_adc_temperature_series_params_are_valid():
    result = _validate(
        '[adc_temperature my_sensor]\n'
        'temperature1: 25\n'
        'voltage1: 0.500\n'
        'temperature2: 100\n'
        'voltage2: 1.200\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_temperature_sensor_adc_params_are_valid():
    result = _validate(
        '[temperature_sensor chamber]\n'
        'sensor_type: PT1000\n'
        'sensor_pin: gpio9\n'
        'adc_voltage: 5.0\n'
        'voltage_offset: 0\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_temperature_sensor_common_thermistor_params_are_valid():
    result = _validate(
        '[temperature_sensor chamber]\n'
        'sensor_type: EPCOS 100K B57560G104F\n'
        'sensor_pin: gpio9\n'
        'pullup_resistor: 4700\n'
        'inline_resistor: 220\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_temperature_sensor_common_spi_params_are_valid():
    result = _validate(
        '[temperature_sensor chamber]\n'
        'sensor_type: MAX31855\n'
        'sensor_pin: gpio9\n'
        'spi_bus: spi2b\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_mcu_baud_is_invalid_with_canbus_uuid():
    result = _validate(
        '[mcu EBBCan]\n'
        'canbus_uuid: abc123\n'
        'baud: 250000\n'
    )

    assert any(
        error.param == 'baud'
        and "Cannot specify 'baud' when 'canbus_uuid' is set" in error.message
        for error in result.errors
    )


def test_temperature_host_sensor_type_must_be_unique():
    result = _validate(
        '[temperature_sensor host_cpu]\n'
        'sensor_type: temperature_host\n\n'
        '[temperature_sensor host_soc]\n'
        'sensor_type: temperature_host\n'
    )

    assert any(
        error.param == 'sensor_type'
        and "Only one [temperature_sensor] may use 'temperature_host'" in error.message
        for error in result.errors
    )


def test_temperature_mcu_sensor_type_must_be_unique_per_mcu():
    result = _validate(
        '[temperature_sensor main_mcu_1]\n'
        'sensor_type: temperature_mcu\n\n'
        '[temperature_sensor main_mcu_2]\n'
        'sensor_type: temperature_mcu\n'
    )

    assert any(
        error.param == 'sensor_type'
        and "Only one [temperature_sensor] may use 'temperature_mcu' for MCU 'mcu'" in error.message
        for error in result.errors
    )


def test_temperature_mcu_sensor_type_allows_distinct_target_mcus():
    result = _validate(
        '[mcu]\n'
        'serial: /dev/ttyACM0\n\n'
        '[mcu toolhead]\n'
        'canbus_uuid: abc123\n\n'
        '[temperature_sensor main_mcu]\n'
        'sensor_type: temperature_mcu\n\n'
        '[temperature_sensor toolhead_mcu]\n'
        'sensor_type: temperature_mcu\n'
        'sensor_mcu: toolhead\n'
    )

    assert not any(
        "Only one [temperature_sensor] may use 'temperature_mcu'" in error.message
        for error in result.errors
    )


def test_temperature_host_sensor_type_must_be_unique_across_active_project_files():
    results = _validate_project({
        'printer.cfg': (
            '[include extras.cfg]\n\n'
            '[temperature_sensor host_cpu]\n'
            'sensor_type: temperature_host\n'
        ),
        'extras.cfg': (
            '[temperature_sensor host_soc]\n'
            'sensor_type: temperature_host\n'
        ),
    })

    assert any(
        error.param == 'sensor_type'
        and "Only one [temperature_sensor] may use 'temperature_host'" in error.message
        for error in results['printer.cfg'].errors
    )
    assert any(
        error.param == 'sensor_type'
        and "Only one [temperature_sensor] may use 'temperature_host'" in error.message
        for error in results['extras.cfg'].errors
    )


def test_adc_scaled_pins_are_valid():
    result = _validate('[adc_scaled duet]\nvref_pin: gpio1\nvssa_pin: gpio2\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_manual_stepper_full_steps_per_rotation_is_valid():
    result = _validate(
        '[manual_stepper selector]\n'
        'step_pin: gpio11\n'
        'dir_pin: gpio10\n'
        'microsteps: 16\n'
        'full_steps_per_rotation: 200\n'
        'rotation_distance: 40\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_manual_stepper_gear_ratio_is_valid():
    result = _validate(
        '[manual_stepper selector]\n'
        'step_pin: gpio11\n'
        'dir_pin: gpio10\n'
        'microsteps: 16\n'
        'rotation_distance: 40\n'
        'gear_ratio: 80:20\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_probe_eddy_current_i2c_params_are_valid():
    result = _validate(
        '[probe_eddy_current my_eddy_probe]\n'
        'sensor_type: ldc1612\n'
        'descend_z: 2.0\n'
        'i2c_mcu: host\n'
        'i2c_bus: i2c.1\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_tmc5160_chain_params_are_valid():
    result = _validate(
        '[stepper_x]\n'
        'step_pin: gpio11\n'
        'dir_pin: !gpio10\n'
        'microsteps: 16\n'
        'rotation_distance: 40\n'
        'endstop_pin: ^gpio4\n'
        'position_endstop: 0\n'
        'position_max: 235\n\n'
        '[tmc5160 stepper_x]\n'
        'cs_pin: gpio9\n'
        'run_current: 0.580\n'
        'chain_position: 1\n'
        'chain_length: 4\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_tmc2130_driver_register_override_is_valid():
    result = _validate(
        '[stepper_x]\n'
        'step_pin: gpio11\n'
        'dir_pin: !gpio10\n'
        'microsteps: 16\n'
        'rotation_distance: 40\n'
        'endstop_pin: ^gpio4\n'
        'position_endstop: 0\n'
        'position_max: 235\n\n'
        '[tmc2130 stepper_x]\n'
        'cs_pin: gpio9\n'
        'run_current: 0.580\n'
        'driver_PWM_AMPL: 128\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_lis2dw_software_spi_params_are_valid():
    result = _validate(
        '[lis2dw]\n'
        'cs_pin: gpio21\n'
        'spi_software_sclk_pin: gpio18\n'
        'spi_software_mosi_pin: gpio19\n'
        'spi_software_miso_pin: gpio20\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_mcp4451_wiper_values_are_valid():
    result = _validate('[mcp4451 digipot]\nwiper_0: 0.5\nwiper_1: 0.6\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_temperature_probe_horizontal_move_z_is_valid():
    result = _validate(
        '[temperature_probe chamber_probe]\n'
        'sensor_type: PT1000\n'
        'sensor_pin: gpio9\n'
        'horizontal_move_z: 5\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_temperature_probe_common_sensor_params_are_valid():
    result = _validate(
        '[temperature_probe chamber_probe]\n'
        'sensor_type: EPCOS 100K B57560G104F\n'
        'sensor_pin: gpio9\n'
        'pullup_resistor: 4700\n'
        'inline_resistor: 220\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_shared_software_spi_pins_are_valid():
    result = _validate(
        '[stepper_x]\n'
        'step_pin: gpio11\n'
        'dir_pin: !gpio10\n'
        'microsteps: 16\n'
        'rotation_distance: 40\n'
        'endstop_pin: ^gpio4\n'
        'position_endstop: 0\n'
        'position_max: 235\n\n'
        '[stepper_y]\n'
        'step_pin: gpio12\n'
        'dir_pin: !gpio13\n'
        'microsteps: 16\n'
        'rotation_distance: 40\n'
        'endstop_pin: ^gpio14\n'
        'position_endstop: 0\n'
        'position_max: 235\n\n'
        '[tmc2130 stepper_x]\n'
        'cs_pin: gpio9\n'
        'run_current: 0.580\n'
        'spi_software_sclk_pin: gpio20\n'
        'spi_software_mosi_pin: gpio21\n'
        'spi_software_miso_pin: gpio22\n\n'
        '[tmc2130 stepper_y]\n'
        'cs_pin: gpio8\n'
        'run_current: 0.580\n'
        'spi_software_sclk_pin: gpio20\n'
        'spi_software_mosi_pin: gpio21\n'
        'spi_software_miso_pin: gpio22\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_shared_software_i2c_pins_are_valid():
    result = _validate(
        '[mcp4018 pot_x]\n'
        'i2c_software_scl_pin: gpio1\n'
        'i2c_software_sda_pin: gpio2\n'
        'wiper: 0.5\n\n'
        '[mcp4018 pot_y]\n'
        'i2c_software_scl_pin: gpio1\n'
        'i2c_software_sda_pin: gpio2\n'
        'wiper: 0.6\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_generic_cartesian_sections_are_valid():
    result = _validate(
        '[printer]\n'
        'kinematics: generic_cartesian\n'
        'max_velocity: 300\n'
        'max_accel: 3000\n\n'
        '[carriage carriage_x]\n'
        'axis: x\n'
        'endstop_pin: ^gpio5\n'
        'position_endstop: 0\n'
        'position_max: 300\n\n'
        '[carriage carriage_y]\n'
        'axis: y\n'
        'endstop_pin: ^gpio6\n'
        'position_endstop: 0\n'
        'position_max: 200\n\n'
        '[extra_carriage carriage_y1]\n'
        'primary_carriage: carriage_y\n'
        'endstop_pin: ^gpio7\n\n'
        '[dual_carriage carriage_u]\n'
        'primary_carriage: carriage_x\n'
        'endstop_pin: ^gpio8\n'
        'position_endstop: 300\n'
        'position_max: 300\n\n'
        '[stepper drive_x]\n'
        'carriages: carriage_x+carriage_y\n'
        'step_pin: gpio11\n'
        'dir_pin: gpio10\n'
        'microsteps: 16\n'
        'rotation_distance: 40\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_menu_section_is_valid():
    result = _validate(
        '[output_pin tool]\npin: PA0\n\n'
        '[menu __main __control __toolspeed]\n'
        'type: input\n'
        'enable: {True}\n'
        'name: Tool speed\n'
        'input: {0.5}\n'
        'input_min: 0\n'
        'input_max: 1\n'
        'input_step: 0.01\n'
        'gcode:\n'
        '    SET_PIN PIN=tool VALUE={menu.input}\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_board_helper_sections_are_valid():
    result = _validate(
        '[sx1509 duex]\n'
        'i2c_address: 62\n\n'
        '[samd_sercom sercom_i2c]\n'
        'sercom: sercom1\n'
        'tx_pin: toolboard:PA16\n'
        'clk_pin: toolboard:PA17\n\n'
        '[replicape]\n'
        'revision: B3\n'
        'host_mcu: host\n'
        'stepper_x_microstep_mode: spread16\n'
        'stepper_x_current: 0.5\n'
    )
    assert not result.has_warnings
    assert not result.has_errors


def test_lis3dh_common_i2c_params_are_valid():
    result = _validate('[lis3dh]\ni2c_mcu: toolboard\ni2c_bus: sercom1\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_shaketune_is_valid_plugin_section():
    result = _validate('[shaketune]\nkeep_raw_data: True\nshow_macros_in_webui: True\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_commented_placeholder_section_is_ignored():
    result = _validate('#[stepper_]\n#step_pin: gpio11\n#dir_pin: gpio10\n')
    assert not result.has_warnings
    assert not result.has_errors


def test_unknown_section_warning_can_be_acknowledged():
    with tempfile.TemporaryDirectory() as temp_dir:
        os.environ['KWC_LAYOUT_DIR'] = temp_dir
        try:
            config = parse_config('[custom_plugin demo]\nfoo: bar\n', 'printer.cfg')

            before = validate_config(config)
            assert before.has_warnings
            assert any(error.severity == 'warning' for error in before.errors)

            acknowledge_warning_for_section(config.sections[0])

            after = validate_config(config)
            assert not after.has_warnings
        finally:
            del os.environ['KWC_LAYOUT_DIR']


def test_update_manager_section_is_recognized():
    """[update_manager <name>] is a known Moonraker section type — it must NOT
    produce an unknown-section warning.

    This test originally asserted the warning for `[update_manager
    moonraker-obico]` (a multiline-param ack regression: the stored snippet
    never matched the canonical form). Once update_manager is registered as a
    known named section the warning is gone by construction, so the ack path
    is moot — assert recognition directly.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        os.environ['KWC_LAYOUT_DIR'] = temp_dir
        try:
            config = parse_config(
                '[update_manager moonraker-obico]\n'
                'type: git_repo\n'
                'path: /home/clifgall/moonraker-obico\n'
                'origin: https://github.com/TheSpaghettiDetective/moonraker-obico.git\n'
                'env: /home/clifgall/moonraker-obico/../moonraker-obico-env/bin/python\n'
                'requirements: requirements.txt\n'
                'install_script: install.sh\n'
                'managed_services:\n'
                '  moonraker-obico\n',
                'moonraker.conf',
            )

            before = validate_config(config)
            assert not any(
                error.severity == 'warning'
                and 'Unknown section type' in error.message
                for error in before.errors
            )
            assert not before.has_warnings

            # The acknowledgment path remains a safe no-op for recognized
            # sections (no snippet to store, no warning to clear).
            acknowledge_warning_for_section(config.sections[0])

            after = validate_config(config)
            assert not after.has_warnings
        finally:
            del os.environ['KWC_LAYOUT_DIR']


def test_duplicate_exact_stepper_section_across_active_files_is_info():
    results = _validate_project({
        'printer.cfg': (
            '[include stepper-a.cfg]\n'
            '[include stepper-b.cfg]\n'
        ),
        'stepper-a.cfg': (
            '[stepper_z]\n'
            'step_pin: gpio11\n'
            'dir_pin: gpio10\n'
            'microsteps: 16\n'
            'rotation_distance: 40\n'
        ),
        'stepper-b.cfg': (
            '[stepper_z]\n'
            'step_pin: gpio21\n'
            'dir_pin: gpio20\n'
            'microsteps: 16\n'
            'rotation_distance: 40\n'
        ),
    })

    assert any(error.severity == 'info' and 'Section [stepper_z] is also defined in' in error.message for error in results['stepper-a.cfg'].errors)
    assert any(error.severity == 'info' and 'Section [stepper_z] is also defined in' in error.message for error in results['stepper-b.cfg'].errors)
    assert not results['printer.cfg'].has_errors


def test_stepper_z_and_stepper_z1_across_files_are_valid():
    results = _validate_project({
        'printer.cfg': (
            '[include stepper-z.cfg]\n'
            '[include stepper-z1.cfg]\n'
        ),
        'stepper-z.cfg': (
            '[stepper_z]\n'
            'step_pin: gpio11\n'
            'dir_pin: gpio10\n'
            'microsteps: 16\n'
            'rotation_distance: 40\n'
        ),
        'stepper-z1.cfg': (
            '[stepper_z1]\n'
            'step_pin: gpio21\n'
            'dir_pin: gpio20\n'
            'microsteps: 16\n'
            'rotation_distance: 40\n'
        ),
    })

    assert not results['printer.cfg'].has_errors
    assert not results['stepper-z.cfg'].has_errors
    assert not results['stepper-z1.cfg'].has_errors


def test_virtual_z_endstop_accepts_probe_prefix_spacing_when_probe_exists_in_other_file():
    results = _validate_project({
        'printer.cfg': (
            '[include z.cfg]\n'
            '[include probe.cfg]\n'
        ),
        'z.cfg': (
            '[stepper_z]\n'
            'step_pin: gpio11\n'
            'dir_pin: gpio10\n'
            'microsteps: 16\n'
            'rotation_distance: 40\n'
            'endstop_pin: probe: z_virtual_endstop\n'
        ),
        'probe.cfg': (
            '[beacon]\n'
            'serial: /dev/serial/by-id/usb-Beacon\n'
        ),
    })

    assert not any(
        error.param == 'endstop_pin' and 'z_virtual_endstop' in error.message
        for error in results['z.cfg'].errors
    )


def test_bed_mesh_requires_probe_even_when_save_config_contains_probe_section():
    result = _validate(
        '[bed_mesh]\n'
        'mesh_min: 0, 0\n'
        'mesh_max: 200, 200\n'
        'probe_count: 3, 3\n'
        '#*# <SAVE_CONFIG>\n'
        '#*# [probe]\n'
        '#*# z_offset = 1.234\n'
    )

    assert any(
        error.severity == 'warning'
        and error.section == 'bed_mesh'
        and 'requires [probe]' in error.message
        for error in result.errors
    )


def test_duplicate_reused_section_in_orphan_file_is_ignored():
    results = _validate_project({
        'printer.cfg': '[include active-z.cfg]\n',
        'active-z.cfg': (
            '[stepper_z]\n'
            'step_pin: gpio11\n'
            'dir_pin: gpio10\n'
            'microsteps: 16\n'
            'rotation_distance: 40\n'
        ),
        'orphan-z.cfg': (
            '[stepper_z]\n'
            'step_pin: gpio21\n'
            'dir_pin: gpio20\n'
            'microsteps: 16\n'
            'rotation_distance: 40\n'
        ),
    })

    assert not results['printer.cfg'].has_errors
    assert not results['active-z.cfg'].has_warnings
    assert not results['orphan-z.cfg'].has_warnings


def test_single_file_duplicate_singleton_section_is_info_not_error():
    # Klipper tolerates a duplicated singleton section (later definition
    # wins), so KWC flags it as info — legal, order-dependent, no action
    # required — and never as a warning or error.
    result = _validate(
        '[virtual_sdcard]\n'
        'path: /tmp/0.gcode\n\n'
        '[virtual_sdcard]\n'
        'path: /tmp/1.gcode\n'
    )
    assert not result.has_errors
    assert not result.has_warnings
    assert any(
        error.severity == 'info'
        and error.section == 'virtual_sdcard'
        and error.message == 'Section [virtual_sdcard] is defined multiple times in this file. Klipper merges duplicate sections — the later definition takes precedence.'
        for error in result.errors
    )


def test_single_file_duplicate_warning_can_be_acknowledged_per_type():
    with tempfile.TemporaryDirectory() as temp_dir:
        os.environ['KWC_LAYOUT_DIR'] = temp_dir
        try:
            from services.warning_acknowledgments import (
                acknowledge_duplicate_section_type,
                load_acknowledged_duplicate_section_types,
            )

            text = (
                '[idle_timeout]\n'
                'timeout: 600\n\n'
                '[idle_timeout]\n'
                'timeout: 900\n'
            )
            before = validate_config(parse_config(text, 'printer.cfg'))
            assert any(
                error.severity == 'info' and 'defined multiple times in this file' in error.message
                for error in before.errors
            )
            assert not before.has_errors
            assert not before.has_warnings

            acknowledge_duplicate_section_type('idle_timeout')
            assert load_acknowledged_duplicate_section_types() == {'idle_timeout'}

            after = validate_config(parse_config(text, 'printer.cfg'))
            assert not after.has_warnings
            assert not after.has_errors
        finally:
            del os.environ['KWC_LAYOUT_DIR']


def test_cross_file_duplicate_warning_can_be_acknowledged_per_type():
    with tempfile.TemporaryDirectory() as temp_dir:
        os.environ['KWC_LAYOUT_DIR'] = temp_dir
        try:
            from services.warning_acknowledgments import acknowledge_duplicate_section_type

            files = {
                'printer.cfg': '[include extra.cfg]\n',
                'extra.cfg': '[virtual_sdcard]\npath: /tmp/0.gcode\n',
                'override.cfg': '[virtual_sdcard]\npath: /tmp/1.gcode\n',
            }
            # printer.cfg does not include override.cfg, so only extra.cfg is
            # active — make both active to trigger the cross-file check.
            files['printer.cfg'] = '[include extra.cfg]\n[include override.cfg]\n'

            results = _validate_project(files)
            assert any(
                error.severity == 'info'
                and 'is also defined in' in error.message
                for error in results['extra.cfg'].errors
            )

            acknowledge_duplicate_section_type('virtual_sdcard')
            results = _validate_project(files)
            for filename, result in results.items():
                assert not any(
                    'is also defined in' in error.message
                    for error in result.errors
                ), f'{filename} still flags the acknowledged duplicate'
        finally:
            del os.environ['KWC_LAYOUT_DIR']

# ── Store helpers: canonicalization, atomic writes, removal ──────────

def test_canonicalize_section_keeps_multiline_values_and_skips_comments():
    config = parse_config(
        '[custom_plugin demo]\n'
        'managed_services:\n'
        '  moonraker-obico\n'
        '  klipper\n'
        'x: 1\n'
        '# note line\n'
        '#y: 2\n',
        'printer.cfg',
    )
    snippet = wa.canonicalize_section(config.sections[0])
    # Continuation lines keep their exact indentation; the param's leading
    # blank line is preserved verbatim by the parser, so the header line shows
    # a trailing space after the colon.
    assert snippet == (
        '[custom_plugin demo]\n'
        'managed_services: \n'
        '  moonraker-obico\n'
        '  klipper\n'
        'x: 1'
    )


def test_section_ack_roundtrip_idempotent_and_removal(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    first = parse_config('[custom_plugin one]\nfoo: bar\n', 'printer.cfg').sections[0]
    second = parse_config('[custom_plugin two]\nbaz: qux\n', 'printer.cfg').sections[0]

    path_str = wa.acknowledge_warning_for_section(first)
    assert path_str.endswith('acknowledged_warnings.cfg')
    wa.acknowledge_warning_for_section(first)  # idempotent
    wa.acknowledge_warning_for_section(second)

    loaded = wa.load_acknowledged_warning_sections()
    assert loaded == {
        '[custom_plugin one]\nfoo: bar',
        '[custom_plugin two]\nbaz: qux',
    }
    assert Path(path_str).read_text(encoding='utf-8').count('[custom_plugin one]') == 1

    assert wa.remove_acknowledged_warning_section('[custom_plugin one]\nfoo: bar') == 1
    assert wa.load_acknowledged_warning_sections() == {'[custom_plugin two]\nbaz: qux'}
    assert wa.remove_acknowledged_warning_section('missing') == 0
    assert wa.remove_acknowledged_warning_section('') == 0


def test_section_ack_prefixes_existing_file_without_trailing_newline(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    store = tmp_path / 'acknowledged_warnings.cfg'
    store.write_text('[existing]\nx: 1', encoding='utf-8')  # no trailing newline

    section = parse_config('[custom_plugin one]\nfoo: bar\n', 'printer.cfg').sections[0]
    wa.acknowledge_warning_for_section(section)

    text = store.read_text(encoding='utf-8')
    assert text.endswith('[custom_plugin one]\nfoo: bar\n')
    assert '[existing]' in text
    assert wa.load_acknowledged_warning_sections() >= {'[existing]\nx: 1'}


def test_section_store_loaders_tolerate_oserror_and_skip_commented(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    assert wa.load_acknowledged_warning_sections() == set()
    assert wa.load_acknowledged_duplicate_section_types() == set()
    assert wa.load_acknowledged_warning_identities() == set()

    store = tmp_path / 'acknowledged_warnings.cfg'
    store.write_text('#[commented]\na: 1\n[include other.cfg]\n[good]\nx: 1\n', encoding='utf-8')
    assert wa.load_acknowledged_warning_sections() == {'[good]\nx: 1'}

    def boom(self, *args, **kwargs):
        raise OSError('unreadable')
    monkeypatch.setattr(Path, 'read_text', boom)
    assert wa.load_acknowledged_warning_sections() == set()
    assert wa.load_acknowledged_duplicate_section_types() == set()
    assert wa.load_acknowledged_warning_identities() == set()
    assert wa.remove_acknowledged_warning_section('[good]\nx: 1') == 0
    assert wa._rewrite_lines(store, lambda entry: True) == 0


def test_duplicate_type_ack_roundtrip_comments_and_removal(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    path_str = wa.acknowledge_duplicate_section_type('  virtual_sdcard  ')
    assert path_str.endswith('acknowledged_duplicate_sections.txt')
    wa.acknowledge_duplicate_section_type('virtual_sdcard')  # idempotent
    wa.acknowledge_duplicate_section_type('fan')
    assert wa.acknowledge_duplicate_section_type('   ').endswith('.txt')

    store = Path(path_str)
    store.write_text('# comment\n\n' + store.read_text(encoding='utf-8') + '\n', encoding='utf-8')
    assert wa.load_acknowledged_duplicate_section_types() == {'virtual_sdcard', 'fan'}

    assert wa.remove_acknowledged_duplicate_section_type('virtual_sdcard') == 1
    assert wa.remove_acknowledged_duplicate_section_type('   ') == 0
    assert wa.remove_acknowledged_duplicate_section_type('missing') == 0
    assert wa.load_acknowledged_duplicate_section_types() == {'fan'}


def test_atomic_write_creates_owner_only_upgrades_legacy_mode_and_cleans_temp(
    monkeypatch, tmp_path,
):
    target = tmp_path / 'store.txt'
    wa._atomic_write(target, 'hello\n')
    assert target.read_text(encoding='utf-8') == 'hello\n'
    assert (os.stat(target).st_mode & 0o777) == 0o600

    # A legacy group/world-readable file must UPGRADE on rewrite — the
    # shared writer forces owner-only (D-03), never inherits disk mode.
    os.chmod(target, 0o640)
    wa._atomic_write(target, 'updated\n')
    assert target.read_text(encoding='utf-8') == 'updated\n'
    assert (os.stat(target).st_mode & 0o777) == 0o600

    def fail_replace(src, dst):
        raise RuntimeError('replace failed')
    monkeypatch.setattr(wa.os, 'replace', fail_replace)
    try:
        wa._atomic_write(target, 'never\n')
        assert False, 'expected failure'
    except RuntimeError:
        pass
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith('store.txt.')]
    assert leftovers == []
    assert target.read_text(encoding='utf-8') == 'updated\n'


def test_append_store_creates_and_upgrades_owner_only(tmp_path, monkeypatch):
    """D-03: the append paths write the same private stores, so creation
    starts 0600 and a legacy 0644 file is upgraded on the next append."""
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    wa.acknowledge_duplicate_section_type('fan')
    path = tmp_path / 'acknowledged_duplicate_sections.txt'
    assert path.exists()
    assert (os.stat(path).st_mode & 0o777) == 0o600
    os.chmod(path, 0o644)
    wa.acknowledge_duplicate_section_type('virtual_sdcard')
    assert (os.stat(path).st_mode & 0o777) == 0o600


def test_rewrite_lines_filters_entries_and_handles_missing_files(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    missing = tmp_path / 'nope.txt'
    assert wa._rewrite_lines(missing, lambda entry: True) == 0

    store = tmp_path / 'store.txt'
    store.write_text('# header\n\nalpha\nbeta\ngamma\n', encoding='utf-8')
    assert wa._rewrite_lines(store, lambda entry: entry != 'beta') == 1
    assert store.read_text(encoding='utf-8') == 'alpha\ngamma\n'

    before = store.read_text(encoding='utf-8')
    assert wa._rewrite_lines(store, lambda entry: True) == 0
    assert store.read_text(encoding='utf-8') == before


def test_identity_ack_store_append_read_remove_and_clear(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    path_str = wa.acknowledge_warning_identities([
        ' printer.cfg|unknown_option|sec|p| ',
        '',
        'printer.cfg|unknown_gcode_command|macro|gcode|MY_CMD',
    ])
    store = Path(path_str)
    assert store.read_text(encoding='utf-8').splitlines() == [
        'printer.cfg|unknown_option|sec|p|',
        'printer.cfg|unknown_gcode_command|macro|gcode|MY_CMD',
    ]
    assert wa.load_acknowledged_warning_identities() == {
        'printer.cfg|unknown_option|sec|p|',
        'printer.cfg|unknown_gcode_command|macro|gcode|MY_CMD',
    }
    # Idempotent second call does not grow the file
    wa.acknowledge_warning_identities(['printer.cfg|unknown_option|sec|p|'])
    assert len(store.read_text(encoding='utf-8').splitlines()) == 2

    # Existing file without trailing newline gets a separator newline
    store.write_text('printer.cfg|unknown_option|sec|p|', encoding='utf-8')
    wa.acknowledge_warning_identities(['new|code|sec|p|'])
    assert store.read_text(encoding='utf-8') == (
        'printer.cfg|unknown_option|sec|p|\nnew|code|sec|p|\n'
    )

    assert wa.remove_acknowledged_warning_identity('new|code|sec|p|') == 1
    assert wa.remove_acknowledged_warning_identity('  ') == 0
    assert wa.load_acknowledged_warning_identities() == {'printer.cfg|unknown_option|sec|p|'}

    # Clear reports per-store counts and empties every file
    section = parse_config('[custom_plugin one]\nfoo: bar\n', 'printer.cfg').sections[0]
    wa.acknowledge_warning_for_section(section)
    wa.acknowledge_duplicate_section_type('fan')
    counts = wa.clear_all_acknowledgements()
    assert counts == {'sections': 1, 'duplicate_section_types': 1, 'identities': 1}
    assert wa.clear_all_acknowledgements() == {
        'sections': 0, 'duplicate_section_types': 0, 'identities': 0,
    }
    assert wa.load_acknowledged_warning_sections() == set()
    assert wa.load_acknowledged_duplicate_section_types() == set()
    assert wa.load_acknowledged_warning_identities() == set()


def test_finding_identity_discriminators():
    assert wa.warning_identity(' f ', 'c', ' s ', ' p ', 'a|b') == 'f|c|s|p|a_b'
    assert wa.finding_identity(
        'printer.cfg', 'unknown_gcode_command', '[gcode_macro X]', 'gcode', '  my_cmd ',
    ) == 'printer.cfg|unknown_gcode_command|[gcode_macro X]|gcode|MY_CMD'
    assert wa.finding_identity(
        'printer.cfg', 'unknown_option', 'sec', 'p', 'ignored',
    ) == 'printer.cfg|unknown_option|sec|p|'
    assert wa.finding_identity(
        'printer.cfg', 'missing_include', 'include fallback.cfg', '', 'ignored',
    ) == 'printer.cfg|missing_include|include fallback.cfg||fallback.cfg'
    assert wa.finding_identity(
        'printer.cfg', 'missing_include', 'plain-section', '', '',
    ) == 'printer.cfg|missing_include|plain-section||plain-section'


def test_acknowledge_duplicate_section_type_appends_separator_newline(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    store = tmp_path / 'acknowledged_duplicate_sections.txt'
    store.write_text('virtual_sdcard', encoding='utf-8')  # no trailing newline, non-empty
    wa.acknowledge_duplicate_section_type('fan')
    assert store.read_text(encoding='utf-8') == 'virtual_sdcard\nfan\n'


def test_section_ack_writes_empty_store_file_and_is_ignored_on_load(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    store = tmp_path / 'acknowledged_warnings.cfg'
    store.write_text('[include only.cfg]\n', encoding='utf-8')
    assert wa.load_acknowledged_warning_sections() == set()
    assert wa.remove_acknowledged_warning_section('[include only.cfg]') == 0

def test_acknowledge_paths_tolerate_unreadable_existing_files(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    store = tmp_path / 'acknowledged_warnings.cfg'
    store.write_text('[existing]\nx: 1\n', encoding='utf-8')
    identities = tmp_path / 'acknowledged_warning_identities.txt'
    identities.write_text('old|code|sec|p|\n', encoding='utf-8')

    def boom(self, *args, **kwargs):
        raise OSError('unreadable')
    monkeypatch.setattr(Path, 'read_text', boom)

    section = parse_config('[custom_plugin one]\nfoo: bar\n', 'printer.cfg').sections[0]
    assert wa.acknowledge_warning_for_section(section).endswith('acknowledged_warnings.cfg')
    assert b'[custom_plugin one]' in store.read_bytes()  # appended, treating current as empty
    assert wa.acknowledge_warning_identities(['new|code|sec|p|']).endswith(
        'acknowledged_warning_identities.txt'
    )


def test_acknowledge_warning_for_section_skips_empty_snippet(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    monkeypatch.setattr(wa, 'canonicalize_section', lambda section: '')
    section = parse_config('[custom_plugin one]\nfoo: bar\n', 'printer.cfg').sections[0]
    path_str = wa.acknowledge_warning_for_section(section)
    assert path_str.endswith('acknowledged_warnings.cfg')
    assert not (tmp_path / 'acknowledged_warnings.cfg').exists()


def test_loaders_tolerate_unreadable_existing_files(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))
    (tmp_path / 'acknowledged_duplicate_sections.txt').write_text('fan\n', encoding='utf-8')
    (tmp_path / 'acknowledged_warning_identities.txt').write_text('a|b|c|d|\n', encoding='utf-8')

    def boom(self, *args, **kwargs):
        raise OSError('unreadable')
    monkeypatch.setattr(Path, 'read_text', boom)
    assert wa.load_acknowledged_duplicate_section_types() == set()
    assert wa.load_acknowledged_warning_identities() == set()


def test_atomic_write_failure_ignores_unlink_errors(monkeypatch, tmp_path):
    target = tmp_path / 'store.txt'

    def fail_replace(src, dst):
        raise RuntimeError('replace failed')

    def fail_unlink(path):
        raise OSError('cannot unlink')
    monkeypatch.setattr(wa.os, 'replace', fail_replace)
    monkeypatch.setattr(wa.os, 'unlink', fail_unlink)
    try:
        wa._atomic_write(target, 'data\n')
        assert False, 'expected failure'
    except RuntimeError:
        pass


