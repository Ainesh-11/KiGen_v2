"""Design calculations behind the schematic's component values.

Each value the schematic uses is computed here from datasheet figures (cited
next to them) and the requirements in ``parts.py``; ``tests/test_fc_calc.py``
checks the limits.  Values that datasheets leave to bench tuning say so.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _parts():
    if "fc_parts" not in sys.modules:
        spec = importlib.util.spec_from_file_location("fc_parts", HERE / "parts.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["fc_parts"] = module
        spec.loader.exec_module(module)

    return sys.modules["fc_parts"]


parts = _parts()
V_MAX = parts.BATTERY_V_MAX          # 6S full, 25.2 V
V_MIN = parts.BATTERY_V_MIN          # 3S empty, 9.9 V
V_SPIKE = V_MAX * parts.VOLTAGE_MARGIN  # 35.3 V: what dividers and ratings must survive
VDD_ESC = 3.3                        # DRV8328 AVDD (SLVSFF3C, VAVDD 3.2-3.4 V)


def divider(top: float, bottom: float) -> float:
    """Output / input of a resistive divider."""
    return bottom / (top + bottom)


# -- DRV8328C gate driver (TI SLVSFF3C) --------------------------------------

DRV = {
    # Table 8-1 "DRV8328 External Components" and the pin table (6-1)
    "c_pvdd_small_uf": 0.1,
    "c_pvdd_bulk_uf_min": 10.0,
    "c_cp_nf": 470.0,
    "c_gvdd_uf_min": 10.0,
    "c_avdd_uf_min": 1.0,
    "c_bst_uf": 1.0,
    "r_nfault": 10e3,
    # Electrical characteristics
    "gvdd_max": 15.5,          # VGVDD over temperature
    "gvdd_typ": 13.0,
    "r_pu_typ": 4.5,           # RDS(ON)_PU gate pull-up, ohm
    "r_pd_typ": 1.1,           # RDS(ON)_PD gate pull-down, ohm
    "vin_logic_max": 5.5,      # recommended VIN of DRVOFF, INHx, INLx, nSLEEP
    "avdd_ma_max": 80.0,
    "i_lbs_tran_ua": 115.0,    # bootstrap leakage used in TI's equation 4
    "v_bstuv": 4.45,           # used in TI's equation 3
    "v_bootd": 0.85,
}

# Equation 6: CGVDD >= 10 x CBST, and the 100 %-duty note: CBST >= 1 uF,
# CGVDD >= 10 uF.  Ceramic capacitors lose capacitance under bias, hence the
# 2x voltage rating rule of Table 8-1.
C_GVDD_UF = 10.0
C_BST_UF = 1.0
C_PVDD_BULK_UF = 10.0
C_AVDD_UF = 1.0


def bootstrap_min_nf(qg_nc: float, f_pwm_hz: float, ripple_v: float = 1.0) -> float:
    """TI equations 4 and 5: the minimum bootstrap capacitance."""
    q_total = qg_nc * 1e-9 + DRV["i_lbs_tran_ua"] * 1e-6 / f_pwm_hz
    return q_total / ripple_v * 1e9


# -- MOSFET switching (Infineon BSZ018N04LS6 datasheet rev 2.x) ---------------

FET = {"qg_10v_nc": 31.0, "qgd_nc": 3.8, "v_plateau": 2.6, "rg_internal": 1.3}

# TI 9.2.1.1.4: gate resistor values are found by iteration on the bench.
# Start value 3.3 ohm: edges of 3.3 ns (on) and 8.3 ns (off), 0.32 W of
# switching loss per MOSFET at 48 kHz and 45 A, 7.6 V/ns at 25.2 V.  10 ohm
# would slow turn-off to 18 ns (0.65 W): the 2.6 V plateau leaves little
# turn-off current.  To be tuned on the bench.
R_GATE = 3.3
F_PWM_HZ = 48e3  # AM32 runs 24-48 kHz; the worst case for losses


def edge_ns(r_gate: float, turn_on: bool = True) -> float:
    """Miller-plateau transition time: Qgd / gate current."""
    if turn_on:
        current = (DRV["gvdd_typ"] - FET["v_plateau"]) / (DRV["r_pu_typ"] + FET["rg_internal"] + r_gate)
    else:
        current = FET["v_plateau"] / (DRV["r_pd_typ"] + FET["rg_internal"] + r_gate)

    return FET["qgd_nc"] / current


def switching_loss_w(r_gate: float, v: float = V_MAX, i: float = parts.MOTOR_CURRENT_A, f: float = F_PWM_HZ) -> float:
    """Hard-switching loss of one switching MOSFET: V I (t_on + t_off) f / 2."""
    t = (edge_ns(r_gate, True) + edge_ns(r_gate, False)) * 1e-9
    return 0.5 * v * i * t * f


# -- ESC MCU analog inputs (AM32, TBS_12S_G051 target) ----------------------

# Battery voltage: AM32 Src/main.c computes the pin voltage as
# Vbat * 1000 * 10 / TARGET_VOLTAGE_DIVIDER (Mcu/SITL/Src/ADC.c), and the
# TBS_12S_G051 target sets TARGET_VOLTAGE_DIVIDER 210: a ratio of 1/21.
AM32_VOLTAGE_DIVIDER = 210
R_VBAT_TOP = 200e3
R_VBAT_BOTTOM = 10e3

# Back-EMF: each phase is divided to a comparator minus input (PA2, PB3,
# PB7); the three phases are averaged through equal resistors into the
# comparator plus input (PA3, COMP2_INP), the virtual neutral, divided by
# the same ratio.  The divided voltage must stay below VDD at V_SPIKE.
R_BEMF_TOP = 10e3
R_BEMF_BOTTOM = 1e3
R_NEUTRAL_LEG = 10e3      # one per phase, into the neutral node
R_NEUTRAL_BOTTOM = 330.0  # nearest E24 to (R_BEMF_BOTTOM * R_NEUTRAL_LEG / 3) / R_BEMF_TOP


def neutral_ratio() -> float:
    """The neutral node's fraction of the phases' average voltage."""
    return divider(R_NEUTRAL_LEG / 3, R_NEUTRAL_BOTTOM)


# -- ESC MCU supply (ST DS13303 rev 4, STM32G051x6/x8) -----------------------

C_MCU_VDD_UF = (0.1, 4.7)  # figure 12: "1 x 100 nF + 1 x 4.7 uF" on VDD/VDDA
C_NRST_UF = 0.1            # figure 23, recommended NRST protection
# Table 25: 64 MHz from flash, max 7.3 mA at 130 C (peripherals off). AM32
# runs TIM1, TIM3, COMP2, ADC1, USART1 and DMA; the budget allows 3x.
G051_IDD_RUN_MA_MAX = 7.3


@dataclass(frozen=True)
class Capacitor:
    value: str
    voltage: float
    dielectric: str = "X7R"


def rated(working_v: float) -> float:
    """The smallest standard ceramic rating at least twice ``working_v``
    (TI's 2x rule, Table 8-1)."""
    for rating in (6.3, 10, 16, 25, 35, 50, 63, 100):
        if rating >= 2 * working_v:
            return rating

    raise ValueError(f"no standard rating covers 2 x {working_v} V")
