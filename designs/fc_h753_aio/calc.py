"""Design calculations behind the schematic's component values.

Each value the schematic uses is computed here from datasheet figures (cited
next to them) and the requirements in ``parts.py``; ``tests/test_fc_calc.py``
checks the limits.  Values that datasheets leave to bench tuning say so.
"""

from __future__ import annotations

import math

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


# -- LMR33630ADDA bucks (TI SNVSAN3F) ----------------------------------------

BUCK = {
    "fsw": 400e3,          # the A variant
    "vref": 1.0,           # VFB 0.985-1.015 V
    "isc_max": 5.05,       # high-side current limit: the inductor must not saturate below it
    "iout_max": 3.0,       # design for the device maximum (9.2.2.4)
    "rfbt": 100e3,         # recommended top resistor (9.2.2.3)
    "c_in_uf": 10.0,       # minimum ceramic input capacitance (9.2.2.6)
    "c_hf_nf": 220.0,      # high-frequency input bypass (9.2.2.6)
    "c_boot_nf": 100.0,    # pin table 6-1
    "c_vcc_uf": 1.0,       # pin table 6-1
    "c_out_uf": (22.0, 4), # table 9-2: 4 x 22 uF at 400 kHz for 3.3, 5 and 12 V
}
V_NOMINAL_HIGH = 6 * 3.7  # 6S nominal: the ripple factor K is set here
V_NOMINAL_LOW = 3 * 3.7   # 3S nominal: the ripple must stay >= 10 % of 3 A here


# USB 2.0 (7.2.1): 4.75-5.25 V at a host port, down to 4.40 V at the far
# end of a bus-powered hub.
USB_VBUS_MIN, USB_VBUS_MAX = 4.40, 5.25


@dataclass(frozen=True)
class Rail:
    name: str
    vout: float
    rfbb: float      # E96
    inductor_uh: float
    load_a: float    # what the rail must deliver (budget)
    supply: str      # the net the buck runs from


RAILS = {
    # RFBB from table 9-2 for 3.3 V and 5 V; 9 V from equation 3 (12.5k ->
    # 12.4k E96, 9.06 V).  Inductors from equation 4 at the nominal input,
    # next standard value.  The 5 V buck feeds the power mux (VIN1); the
    # 3.3 V buck runs from the mux output, so USB alone powers the MCU.
    "+5V_BUCK": Rail("+5V_BUCK", 5.0, 24.9e3, 10.0, 2.5, "+BATT"),
    "+9V": Rail("+9V", 9.0, 12.4e3, 12.0, 2.0, "+BATT"),
    "+3V3": Rail("+3V3", 3.3, 43.2e3, 3.3, 1.0, "+5V"),
}


def vin_range(rail: Rail) -> tuple[float, float, float, float]:
    """(minimum, low nominal, high nominal, maximum) input of a buck."""
    if rail.supply == "+BATT":
        return V_MIN, V_NOMINAL_LOW, V_NOMINAL_HIGH, V_MAX

    # The mux passes VIN1 (5.02 V) or VBUS, less its 40 mOhm (SLVSFG1A).
    return USB_VBUS_MIN - MUX["r_on_max"] * MUX["i_max"], 5.0, 5.0, USB_VBUS_MAX


# TI TPS2116 power mux (SLVSFG1A): priority mode, VIN1 = the 5 V buck,
# VIN2 = USB VBUS.  MODE to VIN1, PR1 from a VIN1 divider (7.3.1).
MUX = {
    "i_max": 2.5,          # continuous
    "r_on_max": 0.06,      # 40 mOhm typical; 60 mOhm used as the bound here
    "vref": (0.92, 1.08),  # PR1 reference, min/max (6.5)
    "c_in_uf": 1.0,        # section 9
    "c_out_uf": 100.0,     # 7.3.4: ~100 uF when reverse blocking occurs; 8.2 example
    "t_ss_ms": 1.7,        # 8.2.2: 5 V rise time
}
R_PR1 = (100e3, 30.1e3)   # top, bottom


def mux_switchover_v() -> tuple[float, float]:
    """VIN1 at which the mux falls back to VBUS, min and max."""
    ratio = 1 + R_PR1[0] / R_PR1[1]
    return MUX["vref"][0] * ratio, MUX["vref"][1] * ratio


def mux_inrush_a() -> float:
    """Equation 1: the output capacitance charged from VBUS."""
    return MUX["c_out_uf"] * 1e-6 * USB_VBUS_MAX / (MUX["t_ss_ms"] * 1e-3)


def buck_vout(rail: Rail) -> float:
    return BUCK["vref"] * (1 + BUCK["rfbt"] / rail.rfbb)


def ripple_a(rail: Rail, vin: float) -> float:
    """Peak-to-peak inductor ripple (equation 4 solved for K x IOUT)."""
    vout = buck_vout(rail)
    return (vin - vout) / (BUCK["fsw"] * rail.inductor_uh * 1e-6) * vout / vin


def l_min_uh(rail: Rail) -> float:
    """Equation 5."""
    return 0.28 * buck_vout(rail) / BUCK["fsw"] * 1e6


def output_cap_rating(vout: float) -> float:
    """TI 9.2.2.5: >= 10 V below 5 V, >= 16 V from 5 V; and the 2x rule."""
    return max(rated(vout), 16 if vout >= 5 else 10)


# -- battery input ------------------------------------------------------------

# TVS: TI TVS2700 (SLVSED6A): 27 V standoff (above 6S full), 35 V max clamp
# at 40 A 8/20 us (below the MOSFETs' 40 V).  Its energy rating is small
# (4 A at 10/1000 us): regenerative energy goes into the bulk capacitor.
TVS = {"standoff": 27.0, "clamp_max": 35.0}

# Bulk capacitance: the four ESCs' PWM ripple, unsynchronised (RMS sum),
# 1 V of ripple at AM32's lowest PWM frequency with the worst duty (50 %).
F_PWM_MIN_HZ = 24e3
BULK_RIPPLE_V = 1.0
C_BULK_UF = 1000.0
C_BULK_V = 35.0      # Panasonic EEU-FR1V102 (parts.py): above 25.2 V working


def esc_input_ripple_a(duty: float = 0.5) -> float:
    """RMS ripple an ESC draws from its input capacitors: I x sqrt(D (1 - D))."""
    return parts.MOTOR_CURRENT_A * math.sqrt(duty * (1 - duty))


BRIDGE_CAPS_PER_PHASE = 1   # GRM32ER71J106KA12 (parts.py) at each half bridge (two did not leave
                            # the 40 x 40 ESC room to route; owner's decision)


def bridge_cap_ripple_a() -> float:
    """Each bridge capacitor's share of its ESC's input ripple (even split)."""
    return esc_input_ripple_a() / (3 * BRIDGE_CAPS_PER_PHASE)


def bridge_bank_uf() -> float:
    """An ESC's bridge capacitance at full charge (DC bias, parts.py)."""
    cap = parts.PARTS["bridge_cap"].ratings
    return 3 * BRIDGE_CAPS_PER_PHASE * cap["uf"] * (1 - cap["bias_loss_at_vmax"])


def bulk_min_uf() -> float:
    per_esc = parts.MOTOR_CURRENT_A * 0.25 / (F_PWM_MIN_HZ * BULK_RIPPLE_V)
    return per_esc * parts.MOTORS ** 0.5 * 1e6


# Current sense: 0.2 mOhm shunt (WSLP3921L2000FEA, parts.py), INA181A2
# (gain 50) from +3V3.  The INA181's offset is +-150 uV at VIN+ = 0 V
# (SBOS793H 6.5): +-0.75 A here, which PX4 calibrates out.
R_SHUNT = 0.2e-3
INA_VOS_MAX_V = 150e-6
INA_GAIN = 50
I_BATTERY_PEAK_A = 180.0


def shunt_power_w(amps: float = I_BATTERY_PEAK_A) -> float:
    return amps ** 2 * R_SHUNT


# -- STM32H753 (ST DS12117 Rev 10) --------------------------------------------

H753 = {
    "vdd_pins": 5,          # LQFP100: 11, 27, 50, 75, 100
    "c_vdd_nf": 100.0,      # figure 14: one 100 nF per VDD pin ...
    "c_vdd_bulk_uf": 4.7,   # ... plus one 4.7 uF
    "c_vcap_uf": 2.2,       # table 14: CEXT per VCAP pin, ESR < 100 mOhm
    "c_vdda_uf": (1.0, 0.1),  # figure 90: VREF+ tied to VDDA, 1 uF // 100 nF
    "c_nrst_uf": 0.1,       # figure 22
    "vih_frac": 0.7,        # table 49: VIH min 0.7 VDD (all I/Os but BOOT0)
    "boot0_vil_max": 0.19 * 3.3 + 0.1,  # table 49
}
R_BOOT0 = 10e3            # BOOT0 to GND: boots from flash


# HSE crystal, 8 MHz (ABM8AIG-8.000MHZ-10, parts.py).  AN2867:
# CL = C1 * C2 / (C1 + C2) + Cstray.
HSE_CL_PF = 10.0          # the crystal's ordered load capacitance
HSE_STRAY_PF = 5.0        # AN2867's typical board and pin capacitance
HSE_GMCRIT_MAX = 1.5e-3   # DS12117 table 33: maximum critical crystal gm, A/V


def hse_load_cap_pf() -> float:
    return 2 * (HSE_CL_PF - HSE_STRAY_PF)


def crystal_gmcrit(mhz: float, esr_ohm: float, c0_pf: float, cl_pf: float) -> float:
    """AN2867: the transconductance a crystal needs to start,
    4 x ESR x (2 pi F)^2 x (C0 + CL)^2, in A/V."""
    return 4 * esr_ohm * (2 * math.pi * mhz * 1e6) ** 2 * ((c0_pf + cl_pf) * 1e-12) ** 2


# The FC's battery voltage divider (PX4 BAT_V_DIV = 11): 100k/10k puts a
# full 6S pack at 2.29 V and the TVS's 35 V worst clamp at 3.18 V, below
# the 3.3 V ADC range.  100 nF on the ADC pin.
R_VBAT_FC = (100e3, 10e3)


def vbat_fc_ratio() -> float:
    return (R_VBAT_FC[0] + R_VBAT_FC[1]) / R_VBAT_FC[1]


# USB: Type-C sink, Rd = 5.1 kOhm on CC1 and CC2 (Type-C spec 4.11.1);
# VBUS read on PA9 through 20k/33k.
R_CC = 5.1e3
R_VBUS_SENSE = (20e3, 33e3)


def vbus_sense_v(vbus: float) -> float:
    return vbus * R_VBUS_SENSE[1] / sum(R_VBUS_SENSE)


# SD card: CMD and DAT0-3 pulled up, 10-100 kOhm (SD Physical Layer
# Simplified Specification, RCMD and RDAT); card detect pulled up.
R_SD_PULLUP = 47e3
R_SD_DETECT = 10e3
C_SD_UF = (10.0, 0.1)

R_LED = 1e3


# -- sensors (all on the LP5907's +3V3S) ----------------------------------------

# ICM-42688-P, DS-000347 rev 1.8 figure 7 and table 11: VDD 0.1 uF + 2.2 uF,
# VDDIO 10 nF (X7R).
C_ICM_VDD_UF = (0.1, 2.2)
C_ICM_VDDIO_UF = 0.01
# BMI088, BST-BMI088-DS001 rev 1.9 figure 8: 100 nF on VDD and on VDDIO.
C_BMI_UF = 0.1
# BMP390, BST-BMP390-DS002-07 figure 25: 100 nF on VDD and VDDIO, 4.7k
# I2C pull-ups to VDDIO.  SDO to GND: address 0x76, PX4's bmp388 default.
C_BMP_UF = 0.1
R_I2C_BARO = 4.7e3
BMP390_ADDRESS = 0x76


# -- CAN and external connectors --------------------------------------------------

# TCAN334G (TI SLLSEQ7F): 100 nF on VCC (7.4); split termination, two
# 60 ohm halves (7.2.2) -> 60.4 ohm E96, the centre to GND through C_SPLIT.
# TI gives no C_SPLIT value: 4.7 nF is a common choice (design choice).
C_CAN_UF = 0.1
R_CAN_HALF = 60.4
C_CAN_SPLIT_UF = 0.0047
CAN_BUS_V_MAX = 14.0   # SLLSEQ7F 5.1: CANH/CANL absolute maximum

# External I2C (GPS compass) pull-ups to +3V3.  NXP UM10204: fast mode
# rise time <= 300 ns with tr = 0.8473 R C; at least 3 mA sink with
# VOL <= 0.4 V.
R_I2C_EXT = 2.2e3
I2C_FAST_TR_MAX_NS = 300.0
I2C_VOL_MAX, I2C_SINK_MA = 0.4, 3.0


def i2c_max_bus_pf(r_ohm: float) -> float:
    return I2C_FAST_TR_MAX_NS * 1e-9 / (0.8473 * r_ohm) * 1e12


def i2c_min_pullup_ohm(vdd: float = 3.3) -> float:
    return (vdd - I2C_VOL_MAX) / (I2C_SINK_MA * 1e-3)


# -- root: the shared ESC lines -------------------------------------------------------

# One pull-up to +3V3 on each net the four ESCs share.  nFAULT: TI's
# SLVSFF3C table 8-1 value; at most 5.5 V and 10 mA (7.3), 0.33 mA here.
# nSLEEP: high by default so the ESCs run as soon as the FC is powered
# (their AVDD is off in sleep); the FC drives it low to sleep or to clear a
# fault (a 1-1.2 us pulse, 6.2).  Telemetry: AM32 drives PB6 open drain
# (serial_telemetry.c); 10k keeps the line idle high while the ESCs sleep
# (design choice).  PB4 and PB6 are FT pins (DS13303 table 12), so the
# pull-ups do not feed a sleeping ESC MCU.
R_ESC_NFAULT = DRV["r_nfault"]
R_ESC_NSLEEP = 10e3
R_ESC_TELEM = 10e3
ESC_COUNT = 4


# -- the stack: FC board over ESC board ------------------------------------------
#
# Two boards on the 30.5 mm pattern (the parts need about 3,770 mm2 of
# courtyard; one 36 x 36 mm board offers about 2,400 mm2 on both sides).
# The ESC board takes the battery, the shunt and its amplifier; the FC
# board runs its bucks from the battery through a soldered 20 AWG pair, and
# the signals cross on a 10-pin JST SH cable.
BUCK_EFFICIENCY_MIN = 0.85   # design assumption, below the LMR33630's typical curves at these loads
SH_CONTACT_A = 1.0           # JST SH catalogue (eSH.pdf): 1.0 A AC/DC at AWG 28
STACK_POWER_AWG = 20
AWG20_A_MAX = 7.5            # chassis wiring rating commonly used for 20 AWG PVC; ours is 5 cm


def fc_battery_current_a() -> float:
    """What the FC board draws from the battery at full rail load and the
    lowest battery voltage.  The 3.3 V buck runs from +5V, so the 5 V budget
    covers it."""
    watts = sum(rail.vout * rail.load_a for rail in RAILS.values() if rail.supply == "+BATT")
    return watts / BUCK_EFFICIENCY_MIN / V_MIN


def sh_pins_needed(amps: float) -> int:
    """Contacts of one polarity, at the catalogue rating."""
    return math.ceil(amps / SH_CONTACT_A)
