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
    ripple 20-40 % of 3 A at the high nominal input (eq. 4), at least 10 %
    at the low nominal input (9.2.2.4), L >= L_MIN (eq. 5), and regulation
    at the lowest input."""
    rail = calc.RAILS[name]
    vin_min, nominal_low, nominal_high, vin_max = calc.vin_range(rail)

    assert calc.buck_vout(rail) == pytest.approx(rail.vout, rel=0.01)
    assert 0.2 <= calc.ripple_a(rail, nominal_high) / calc.BUCK["iout_max"] <= 0.4
    assert calc.ripple_a(rail, nominal_low) >= 0.1 * calc.BUCK["iout_max"]
    assert rail.inductor_uh >= calc.l_min_uh(rail)
    assert rail.load_a <= calc.BUCK["iout_max"]
    assert 3.8 <= vin_min and vin_max <= 36.0  # SNVSAN3F 7.3
    assert vin_min - calc.buck_vout(rail) > 0.15


def test_power_mux():
    """TPS2116 (SLVSFG1A): the 5 V buck keeps priority, a dying buck hands
    over to VBUS, and USB sees a soft start."""
    low, high = calc.mux_switchover_v()
    five = calc.buck_vout(calc.RAILS["+5V_BUCK"])

    assert high < five - 0.2               # the buck always has priority
    assert low > calc.RAILS["+3V3"].vout + 0.5  # switches before the 3.3 V rail sags
    assert calc.RAILS["+5V_BUCK"].load_a <= calc.MUX["i_max"]
    assert calc.mux_inrush_a() < 0.5       # USB 2.0 port: 500 mA
    assert calc.USB_VBUS_MAX < 5.5         # the mux's recommended maximum


def test_battery_input_protection():
    assert calc.TVS["standoff"] > calc.V_MAX
    assert calc.TVS["clamp_max"] < fc.PARTS["fet"].ratings["vds_max"]
    assert calc.TVS["clamp_max"] < fc.PARTS["gate_driver"].ratings["pvdd_max"]
    assert calc.TVS["clamp_max"] < 38.0  # LMR33630 VIN absolute maximum (SNVSAN3F 7.1)
    assert calc.C_BULK_UF >= calc.bulk_min_uf()
    assert calc.C_BULK_V > calc.V_MAX


@pytest.mark.parametrize("name", sorted(calc.RAILS))
def test_buck_inductor_parts(name):
    """Each buck's inductor (Coilcraft XGL6060) has the rail's inductance,
    stays out of saturation (20 % drop) up to the LMR33630's current limit,
    and carries the rail's load and the converter's 3 A with a 20 C rise."""
    rail = calc.RAILS[name]
    part = fc.PARTS[f"inductor_{rail.inductor_uh:g}u"]
    r = part.ratings

    assert r["uh"] == rail.inductor_uh
    assert r["isat_20pct_a"] >= calc.BUCK["isc_max"]
    assert r["irms_20c_a"] >= calc.BUCK["iout_max"] >= rail.load_a
    assert r["v_max"] >= calc.V_MAX
    # Copper loss at the rail's budget under a quarter watt.
    assert rail.load_a ** 2 * r["dcr_max_ohm"] < 0.25


def test_bulk_capacitor_part():
    """The bulk part is the design's value and voltage; the PWM ripple is
    far beyond one electrolytic, so it stays with the ESC ceramics."""
    cap = fc.PARTS["bulk_cap"].ratings

    assert cap["uf"] == calc.C_BULK_UF >= calc.bulk_min_uf()
    assert cap["v"] == calc.C_BULK_V > calc.V_MAX
    assert calc.esc_input_ripple_a() == pytest.approx(22.5)
    assert cap["ripple_a_100k_105c"] < calc.esc_input_ripple_a() / 5
    assert any("ESC input ripple" in item for item in fc.OPEN_ITEMS)


def test_bridge_capacitors():
    """Three Murata GRM32ER71J106KA12 per ESC (one per half bridge): 2x the
    6S voltage and the bank's capacitance at full charge after DC bias.
    Alone, each one's even share of the 45 A ripple is past its 20 C
    self-heating rating: an open item says so (the bulk electrolytic and
    burst duty are what make it work)."""
    cap = fc.PARTS["bridge_cap"].ratings

    assert cap["v"] >= 2 * calc.V_MAX
    assert calc.bridge_cap_ripple_a() == pytest.approx(7.5)
    assert calc.bridge_cap_ripple_a() > cap["ripple_a_20c"]
    assert any("7.5 A rms" in item and "past its 5 A" in item for item in fc.OPEN_ITEMS)
    assert calc.bridge_bank_uf() == pytest.approx(17.4)
    assert fc.PARTS["bridge_cap"].quantity == 3 * calc.BRIDGE_CAPS_PER_PHASE * fc.MOTORS


def test_current_sense_range():
    full_scale = calc.I_BATTERY_PEAK_A * calc.R_SHUNT * calc.INA_GAIN

    assert full_scale < 3.3 - 0.2  # inside the ADC and the INA181 output swing
    assert full_scale == pytest.approx(1.8)
    # The shunt is the part's value, and stays under its rating at the peak.
    assert calc.R_SHUNT == fc.PARTS["shunt"].ratings["ohms"]
    assert calc.shunt_power_w() == pytest.approx(6.48)
    assert calc.shunt_power_w() < fc.PARTS["shunt"].ratings["power_w_70c"]
    # Offset error under 1 A.
    assert calc.INA_VOS_MAX_V / calc.R_SHUNT < 1.0


def test_hse_crystal_starts_and_is_loaded():
    """AN2867: the crystal's critical gm under the H753's maximum (1.5 mA/V),
    and the load capacitors set from the crystal's own CL."""
    x = fc.PARTS["hse"].ratings

    assert x["cl_pf"] == calc.HSE_CL_PF
    gm = calc.crystal_gmcrit(x["mhz"], x["esr_max_ohm"], x["c0_max_pf"], x["cl_pf"])
    assert gm == pytest.approx(0.728e-3, rel=0.01)
    assert gm < calc.HSE_GMCRIT_MAX
    # The standard 18 pF version would not be guaranteed to start.
    assert calc.crystal_gmcrit(x["mhz"], x["esr_max_ohm"], x["c0_max_pf"], 18.0) > calc.HSE_GMCRIT_MAX
    assert calc.hse_load_cap_pf() == 10.0


def test_h753_support_values():
    h = calc.H753

    assert h["boot0_vil_max"] > 3.3 * 1e-6 * calc.R_BOOT0  # 1 uA leakage through the pull-down
    assert calc.hse_load_cap_pf() == pytest.approx(10.0)


def test_fc_battery_divider():
    ratio = calc.vbat_fc_ratio()

    assert calc.V_MAX / ratio < 3.3
    assert calc.TVS["clamp_max"] / ratio < 3.3  # a clamped spike still reads, without overdriving the pin


def test_usb_vbus_sense_levels():
    vih = calc.H753["vih_frac"] * 3.3

    assert calc.vbus_sense_v(calc.USB_VBUS_MIN) > vih
    assert calc.vbus_sense_v(calc.USB_VBUS_MAX) < 3.3 + 0.3


def test_sd_pullups_in_spec():
    assert 10e3 <= calc.R_SD_PULLUP <= 100e3
