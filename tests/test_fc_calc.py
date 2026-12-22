"""The flight controller's design calculations (designs/fc_h753_aio/calc.py)
against the datasheet limits they come from."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

DESIGN = Path(__file__).resolve().parent.parent / "designs" / "fc_h753_aio"


def _load(name: str, file: str):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, DESIGN / file)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)

    return sys.modules[name]


fc = _load("fc_parts", "parts.py")
calc = _load("fc_calc", "calc.py")


def test_battery_sense_matches_the_am32_target():
    """AM32: pin mV = Vbat * 10000 / TARGET_VOLTAGE_DIVIDER."""
    ratio = calc.divider(calc.R_VBAT_TOP, calc.R_VBAT_BOTTOM)

    assert ratio == pytest.approx(10 / calc.AM32_VOLTAGE_DIVIDER)
    assert calc.V_SPIKE * ratio < calc.VDD_ESC


def test_back_emf_stays_inside_the_comparator_range():
    phase = calc.divider(calc.R_BEMF_TOP, calc.R_BEMF_BOTTOM)

    assert calc.V_SPIKE * phase < calc.VDD_ESC
    # The neutral is divided like the phases, so the zero crossing is
    # detected at the motor's star point: 1 % with E24 values.
    assert calc.neutral_ratio() == pytest.approx(phase, rel=0.01)


def test_gate_driver_capacitors():
    assert calc.C_BST_UF * 1000 >= calc.bootstrap_min_nf(calc.FET["qg_10v_nc"], 24e3)
    # Equation 6 and the 100 %-duty note.
    assert calc.C_GVDD_UF >= 10 * calc.C_BST_UF
    assert calc.C_BST_UF >= 1.0 and calc.C_GVDD_UF >= 10.0
    assert calc.C_PVDD_BULK_UF >= calc.DRV["c_pvdd_bulk_uf_min"]
    assert calc.C_AVDD_UF >= calc.DRV["c_avdd_uf_min"]


def test_gate_drive_stays_inside_the_mosfet_rating():
    assert calc.DRV["gvdd_max"] < fc.PARTS["fet"].ratings["vgs_max"]


def test_switching_edges_and_loss():
    on, off = calc.edge_ns(calc.R_GATE), calc.edge_ns(calc.R_GATE, turn_on=False)

    assert 2 < on < 10 and 2 < off < 10
    assert calc.switching_loss_w(calc.R_GATE) < 0.4
    # Lower resistance switches faster: the model is monotonic.
    assert calc.edge_ns(1.0) < calc.edge_ns(10.0)


def test_esc_mcu_fits_the_driver_regulator():
    """The G051 (with peripherals, budgeted at 3x its core figure) and the
    analog networks run from the DRV8328's 80 mA AVDD."""
    networks_ma = calc.VDD_ESC / 10e3 * 1000  # the ISENSE pull-down at worst
    assert 3 * calc.G051_IDD_RUN_MA_MAX + networks_ma < calc.DRV["avdd_ma_max"]


@pytest.mark.parametrize(("working", "rating"), [(3.3, 10), (15.5, 35), (25.2, 63)])
def test_capacitor_ratings_follow_the_2x_rule(working, rating):
    assert calc.rated(working) == rating


@pytest.mark.parametrize("name", sorted(calc.RAILS))
def test_buck_rails(name):
    """LMR33630 at 400 kHz (SNVSAN3F 9.2.2): output voltage within 1 %,
    ripple 20-40 % of 3 A at 6S nominal (eq. 4), at least 10 % of 3 A at 3S
    nominal (9.2.2.4), and L >= L_MIN (eq. 5)."""
    rail = calc.RAILS[name]

    assert calc.buck_vout(rail) == pytest.approx(rail.vout, rel=0.01)
    assert 0.2 <= calc.ripple_a(rail, calc.V_NOMINAL_HIGH) / calc.BUCK["iout_max"] <= 0.4
    assert calc.ripple_a(rail, calc.V_NOMINAL_LOW) >= 0.1 * calc.BUCK["iout_max"]
    assert rail.inductor_uh >= calc.l_min_uh(rail)
    assert rail.load_a <= calc.BUCK["iout_max"]


def test_buck_input_covers_the_battery_range():
    vin_min = 3.8  # SNVSAN3F 7.3

    assert calc.V_MIN >= vin_min and calc.V_SPIKE <= 36.0
    # The 9 V rail stays in regulation down to an empty 3S pack.
    assert calc.V_MIN - calc.buck_vout(calc.RAILS["+9V"]) > 0.15


def test_battery_input_protection():
    assert calc.TVS["standoff"] > calc.V_MAX
    assert calc.TVS["clamp_max"] < fc.PARTS["fet"].ratings["vds_max"]
    assert calc.TVS["clamp_max"] < fc.PARTS["gate_driver"].ratings["pvdd_max"]
    assert calc.TVS["clamp_max"] < 38.0  # LMR33630 VIN absolute maximum (SNVSAN3F 7.1)
    assert calc.C_BULK_UF >= calc.bulk_min_uf()
    assert calc.C_BULK_V > calc.V_MAX


def test_current_sense_range():
    full_scale = calc.I_BATTERY_PEAK_A * calc.R_SHUNT * calc.INA_GAIN

    assert full_scale < 3.3 - 0.2  # inside the ADC and the INA181 output swing
    assert full_scale == pytest.approx(2.25)
