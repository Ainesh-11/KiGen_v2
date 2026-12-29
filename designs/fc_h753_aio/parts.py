"""Component selection for the STM32H753 flight controller with an
integrated 4-in-1 ESC.

Everything here is data that the tests in ``tests/test_fc_parts.py`` check:
ratings against the requirements, the KiCad library symbols the parts use,
the pins AM32 drives on the ESC MCU, and the pin tables of the parts KiCad's
libraries do not have (to be turned into symbols).  Each part names the
document its facts come from; nothing is filled in from memory.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# -- requirements (decided by the user) --------------------------------------

CELLS_MIN, CELLS_MAX = 3, 6
CELL_V_MAX = 4.2  # LiPo, fully charged
BATTERY_V_MAX = CELLS_MAX * CELL_V_MAX  # 25.2 V
CELL_V_MIN = 3.3  # under load
BATTERY_V_MIN = CELLS_MIN * CELL_V_MIN  # 9.9 V
MOTOR_CURRENT_A = 45  # continuous per motor
MOTORS = 4
FIRMWARE = "PX4"
ESC_FIRMWARE = "AM32"
FORM_FACTOR = "AIO, 30.5 x 30.5 mm mounting"

# Voltage parts in the battery path must stand this much above BATTERY_V_MAX
# (switching spikes on a 6S bus routinely reach 30-35 V).
VOLTAGE_MARGIN = 1.4


@dataclass(frozen=True)
class Source:
    """Where the facts about a part come from."""

    document: str  # e.g. "TI SLVSFF3C"
    url: str
    note: str = ""


# Connectors placed without a footprint until their open item is settled
# (values on the schematic).
FOOTPRINT_OPEN: set[str] = set()


@dataclass(frozen=True)
class Part:
    role: str
    mpn: str
    manufacturer: str
    quantity: int
    source: Source
    lib_id: str | None = None  # KiCad symbol (KiGen_FC: made here from PIN_TABLES)
    footprint: str | None = None
    # Ratings checked by the tests (volts, amps, ohms ...).
    ratings: dict[str, float] = field(default_factory=dict)
    why: str = ""


# Coilcraft gives XGL6060 and XAL6060 the same recommended land pattern
# (two 1.43 x 5.50 mm pads, 4.04 mm apart: docs 1621-1 and 887-4); the
# XGL body (6.51 x 6.71 mm, 6.1 max) fits inside KiCad's XAL6060 courtyard.
XGL6060_FOOTPRINT = "Inductor_SMD:L_Coilcraft_XAL6060-XXX"
XGL6060_WHY = ("One 6 x 6 mm family for the three bucks: AEC-Q200, 80 V, lowest DCR; saturation above the "
               "LMR33630's 5.05 A current limit at a 20 % inductance drop (soft-saturating composite core).")


PARTS: dict[str, Part] = {
    "mcu": Part(
        role="Flight controller MCU",
        mpn="STM32H753VIT6",
        manufacturer="STMicroelectronics",
        quantity=1,
        lib_id="MCU_ST_STM32H7:STM32H753VITx",
        footprint="Package_QFP:LQFP-100_14x14mm_P0.5mm",
        source=Source("ST STM32H753VI datasheet", "https://www.st.com/resource/en/datasheet/stm32h753vi.pdf"),
        why="The target MCU; PX4's fmu-v6x reference board runs on the STM32H753 (CONFIG_ARCH_CHIP_STM32H753II).",
    ),
    "imu1": Part(
        role="IMU 1 (SPI)",
        mpn="ICM-42688-P",
        manufacturer="TDK InvenSense",
        quantity=1,
        lib_id="KiGen_FC:ICM-42688-P",
        footprint="Package_LGA:LGA-14_3x2.5mm_P0.5mm_LayoutBorder3x4y",
        source=Source(
            "TDK DS-000347 rev 1.8",
            "https://invensense.tdk.com/?p=9240",
            "TDK's site was down (HTTP 503); rev 1.8 read from a verbatim copy in "
            "github.com/duya25446/IMU-ICM42688P (doc/ds-000347_icm-42688-p-datasheet.pdf), "
            "pin table cross-checked against rev 1.6",
        ),
        ratings={"vdd_max": 3.6},
        why="PX4 driver invensense/icm42688p; low-noise gyro used on most current flight controllers.",
    ),
    "imu2": Part(
        role="IMU 2 (SPI, redundant, different vendor)",
        mpn="BMI088",
        manufacturer="Bosch Sensortec",
        quantity=1,
        lib_id="Sensor_Motion:BMI088",
        footprint="Package_LGA:Bosch_LGA-16_4.5x3mm_P0.5mm_LayoutBorder7x1y_ClockwisePinNumbering",
        source=Source(
            "Bosch BST-BMI088-DS001",
            "https://www.bosch-sensortec.com/media/boschsensortec/downloads/datasheets/bst-bmi088-ds001.pdf",
        ),
        why="PX4 driver bosch/bmi088; vibration-robust; a second vendor so one failure mode cannot take out both IMUs.",
    ),
    "baro": Part(
        role="Barometer (I2C)",
        mpn="BMP390",
        manufacturer="Bosch Sensortec",
        quantity=1,
        lib_id="KiGen_FC:BMP390",
        footprint="KiGen_FC:Bosch_LGA-10_2x2mm_P0.5mm_BMP390",
        source=Source(
            "Bosch BST-BMP390-DS002-07",
            "https://www.bosch-sensortec.com/media/boschsensortec/downloads/datasheets/bst-bmp390-ds002.pdf",
            "replaces the BMP388 asked for: Bosch's BMP388 product page is gone (HTTP 404) while the BMP390's "
            "is live; the pin tables of BST-BMP388-DS001-07 and BST-BMP390-DS002-07 are identical, and PX4's "
            "bmp388 driver accepts the BMP390 (BMP390_CHIP_ID 0x60)",
        ),
        ratings={"vdd_max": 3.6},
        why="Same footprint and PX4 driver as the BMP388, and in production.",
    ),
    "can": Part(
        role="CAN FD transceiver (DroneCAN)",
        mpn="TCAN334GDCNR",
        manufacturer="Texas Instruments",
        quantity=1,
        lib_id="Interface_CAN_LIN:TCAN334G",
        footprint="Package_TO_SOT_SMD:SOT-23-8",
        source=Source("TI SLLSEQ7F", "https://www.ti.com/lit/ds/symlink/tcan334.pdf"),
        ratings={"vcc_min": 3.0, "vcc_max": 3.6},
        why="Runs from 3.3 V (no 5 V rail needed), 5 Mbps CAN FD, SOT-23-8, shutdown pin.",
    ),
    "reg_5v": Part(
        role="5 V / 3 A buck from the battery (FC, receiver, GPS, CAN bus)",
        mpn="LMR33630ADDAR",
        manufacturer="Texas Instruments",
        quantity=1,
        lib_id="Regulator_Switching:LMR33630ADDA",
        footprint="KiGen_FC:Texas_HSOP-8-1EP_3.9x4.9mm_P1.27mm_ThermalVias_NoFarPad",
        source=Source("TI SNVSAN3F", "https://www.ti.com/lit/ds/symlink/lmr33630.pdf"),
        ratings={"vin_max": 36.0, "iout_max": 3.0},
        why="36 V input covers 6S with margin; 3 A; same part for every buck rail.",
    ),
    "reg_9v": Part(
        role="9 V / 2 A buck for the digital VTX port",
        mpn="LMR33630ADDAR",
        manufacturer="Texas Instruments",
        quantity=1,
        lib_id="Regulator_Switching:LMR33630ADDA",
        footprint="KiGen_FC:Texas_HSOP-8-1EP_3.9x4.9mm_P1.27mm_ThermalVias_NoFarPad",
        source=Source("TI SNVSAN3F", "https://www.ti.com/lit/ds/symlink/lmr33630.pdf"),
        ratings={"vin_max": 36.0, "iout_max": 3.0},
        why="9 V stays in regulation down to a sagging 3S pack (9.9 V; dropout 150 mV typ). Check the chosen air unit's input range.",
    ),
    "reg_3v3": Part(
        role="3.3 V buck from the battery (MCU, SD card, CAN)",
        mpn="LMR33630ADDAR",
        manufacturer="Texas Instruments",
        quantity=1,
        lib_id="Regulator_Switching:LMR33630ADDA",
        footprint="KiGen_FC:Texas_HSOP-8-1EP_3.9x4.9mm_P1.27mm_ThermalVias_NoFarPad",
        source=Source("TI SNVSAN3F", "https://www.ti.com/lit/ds/symlink/lmr33630.pdf"),
        ratings={"vin_max": 36.0, "iout_max": 3.0},
        why="An LDO from 5 V would burn ~0.6 W at the H753's current; a separate buck keeps 3.3 V up when 5 V is overloaded.",
    ),
    "ldo_sensors": Part(
        role="Low-noise 3.3 V LDO for the IMUs and barometer (from 5 V)",
        mpn="LP5907MFX-3.3/NOPB",
        manufacturer="Texas Instruments",
        quantity=1,
        lib_id="Regulator_Linear:LP5907MFX-3.3",
        footprint="Package_TO_SOT_SMD:SOT-23-5",
        source=Source("TI SNVS798Q", "https://www.ti.com/lit/ds/symlink/lp5907.pdf"),
        why="Keeps buck ripple off the sensors; their few mA make the LDO's dissipation negligible.",
    ),
    "current_amp": Part(
        role="Battery current-sense amplifier (low-side shunt, to the H753 ADC)",
        mpn="INA181A2IDBVR",
        manufacturer="Texas Instruments",
        quantity=1,
        lib_id="Amplifier_Current:INA181",
        footprint="Package_TO_SOT_SMD:SOT-23-6",
        source=Source("TI INA181 datasheet", "https://www.ti.com/lit/ds/symlink/ina181.pdf"),
        ratings={"vcm_max": 26.0},
        why="Gain 50 with a 0.2 mOhm shunt maps 180 A to 1.8 V (full scale about 310 A) in the 3.3 V ADC range.",
    ),
    # JST GH catalogue: 1.0 A AC/DC per contact (AWG #26), 50 V, -40 to +105 C.
    "jst_gh_4": Part(
        role="CAN, RC receiver and VTX connectors: JST GH 1.25 mm, 4 pin, side entry, SMT",
        mpn="SM04B-GHS-TB",
        manufacturer="JST",
        quantity=3,
        lib_id="Connector_Generic:Conn_01x04",
        footprint="Connector_JST:JST_GH_SM04B-GHS-TB_1x04-1MP_P1.25mm_Horizontal",
        source=Source("JST GH connector catalogue", "https://www.jst-mfg.com/product/pdf/eng/eGH.pdf"),
        ratings={"contact_a": 1.0, "v_max": 50.0},
        why="The Pixhawk connector standard's GH; KiCad's footprint is drawn for this part.",
    ),
    "jst_gh_6": Part(
        role="GPS (UART and I2C) connector: JST GH 1.25 mm, 6 pin, side entry, SMT",
        mpn="SM06B-GHS-TB",
        manufacturer="JST",
        quantity=1,
        lib_id="Connector_Generic:Conn_01x06",
        footprint="Connector_JST:JST_GH_SM06B-GHS-TB_1x06-1MP_P1.25mm_Horizontal",
        source=Source("JST GH connector catalogue", "https://www.jst-mfg.com/product/pdf/eng/eGH.pdf"),
        ratings={"contact_a": 1.0, "v_max": 50.0},
        why="As the 4 pin.",
    ),
    "inductor_10u": Part(
        role="+5V_BUCK buck inductor, 10 uH",
        mpn="XGL6060-103MEC",
        manufacturer="Coilcraft",
        quantity=1,
        lib_id="Device:L",
        footprint=XGL6060_FOOTPRINT,
        source=Source("Coilcraft XGL6060 datasheet (doc 1621, rev. 02/19/26)",
                      "https://www.coilcraft.com/getmedia/329fe97c-7311-4726-9bf3-37718f42b168/xgl6060.pdf"),
        ratings={"uh": 10, "dcr_max_ohm": 0.0204, "isat_10pct_a": 3.6, "isat_20pct_a": 5.5,
                 "isat_30pct_a": 7.3, "irms_20c_a": 7.3, "irms_40c_a": 10.0, "v_max": 80.0},
        why=XGL6060_WHY,
    ),
    "inductor_12u": Part(
        role="+9V buck inductor, 12 uH",
        mpn="XGL6060-123MEC",
        manufacturer="Coilcraft",
        quantity=1,
        lib_id="Device:L",
        footprint=XGL6060_FOOTPRINT,
        source=Source("Coilcraft XGL6060 datasheet (doc 1621, rev. 02/19/26)",
                      "https://www.coilcraft.com/getmedia/329fe97c-7311-4726-9bf3-37718f42b168/xgl6060.pdf"),
        ratings={"uh": 12, "dcr_max_ohm": 0.0242, "isat_10pct_a": 3.4, "isat_20pct_a": 5.1,
                 "isat_30pct_a": 6.7, "irms_20c_a": 6.9, "irms_40c_a": 9.4, "v_max": 80.0},
        why=XGL6060_WHY,
    ),
    "inductor_3.3u": Part(
        role="+3V3 buck inductor, 3.3 uH",
        mpn="XGL6060-332MEC",
        manufacturer="Coilcraft",
        quantity=1,
        lib_id="Device:L",
        footprint=XGL6060_FOOTPRINT,
        source=Source("Coilcraft XGL6060 datasheet (doc 1621, rev. 02/19/26)",
                      "https://www.coilcraft.com/getmedia/329fe97c-7311-4726-9bf3-37718f42b168/xgl6060.pdf"),
        ratings={"uh": 3.3, "dcr_max_ohm": 0.0065, "isat_10pct_a": 6.6, "isat_20pct_a": 10.1,
                 "isat_30pct_a": 13.4, "irms_20c_a": 12.5, "irms_40c_a": 17.2, "v_max": 80.0},
        why=XGL6060_WHY,
    ),
    "bulk_cap": Part(
        role="Battery bulk capacitor, 1000 uF 35 V low-ESR electrolytic, on short leads at the battery pads (off the PCB)",
        mpn="EEU-FR1V102",
        manufacturer="Panasonic",
        quantity=1,
        lib_id="Device:C_Polarized",
        footprint=None,  # soldered on its leads to the battery pads (user decision)
        source=Source("Panasonic FR series datasheet (01-Sep-25)",
                      "https://industrial.panasonic.com/cdbs/www-data/pdf/RDF0000/ABA0000C1259.pdf"),
        # 35 V / 1000 uF row: 12.5 x 20 mm, 2600 mA rms at 100 kHz / 105 C,
        # 0.018 Ohm at 100 kHz, 10000 h, leads 0.6 mm on 5.0 mm.
        ratings={"uf": 1000.0, "v": 35.0, "ripple_a_100k_105c": 2.6, "z_100k_ohm": 0.018, "life_h": 10000.0},
        why="Low impedance (18 mOhm) for spikes from the battery leads' inductance and regenerative braking, "
            "which the TVS's small energy rating cannot take; the PWM ripple is the ESC ceramics' job.",
    ),
    "debug": Part(
        role="Pixhawk Debug Mini: SWD and the PX4 system console, JST SH 1.0 mm, 6 pin, side entry",
        mpn="SM06B-SRSS-TB",
        manufacturer="JST",
        quantity=1,
        lib_id="Connector_Generic:Conn_01x06",
        footprint="Connector_JST:JST_SH_SM06B-SRSS-TB_1x06-1MP_P1.00mm_Horizontal",
        source=Source("PX4 SWD debug port docs (Pixhawk Debug Mini, from DS-009)",
                      "https://docs.px4.io/main/en/debug/swd_debug.html"),
        why="The Pixhawk connector standard's 6-pin debug port: 1 VREF, 2 console TX, 3 console RX, "
            "4 SWDIO, 5 SWCLK, 6 GND; nRST on a pad beside it. Works with the standard debug cables.",
    ),
    "stack": Part(
        role="Stack signals between the FC and ESC boards: JST SH 1.0 mm, 10 pin, top entry, one per board",
        mpn="BM10B-SRSS-TB",
        manufacturer="JST",
        quantity=2,
        lib_id="Connector_Generic:Conn_01x10",
        footprint="Connector_JST:JST_SH_BM10B-SRSS-TB_1x10-1MP_P1.00mm_Vertical",
        source=Source("JST SH connector catalogue", "https://www.jst-mfg.com/product/pdf/eng/eSH.pdf"),
        ratings={"contact_a": 1.0, "v_max": 50},
        why="The FPV stack's usual cable connector. Signals only: GND, +3V3 for the current amplifier, "
            "CURRENT, ESC telemetry, DShot 1-4, ESC sleep and fault. Battery power for the FC's 3.6 A "
            "would need four contacts per polarity, so it crosses on a soldered 20 AWG pair instead.",
    ),
    "bridge_cap": Part(
        role="ESC input capacitors at each half bridge: 10 uF 63 V X7R 1210 (one per half bridge, three per ESC)",
        mpn="GRM32ER71J106KA12L",
        manufacturer="Murata",
        quantity=12,
        lib_id="Device:C",
        footprint="Capacitor_SMD:C_1210_3225Metric",
        source=Source("Murata GRM32ER71J106KA12 spec sheet (-04A) and electrical characteristics data",
                      "https://pim.murata.com/en-us/pim/details/?partNum=GRM32ER71J106KA12%23"),
        # Read (typical) from Murata's charts: capacitance -42 % at 25.2 V DC
        # bias; self-heating at 80 kHz, 0.5 x rated voltage: 10 C at 3.8 A rms,
        # 20 C at 5.0 A rms.  3.2 x 2.5 x 2.5 mm.
        ratings={"uf": 10.0, "v": 63.0, "bias_loss_at_vmax": 0.42, "ripple_a_10c": 3.8, "ripple_a_20c": 5.0},
        why="63 V keeps TI's 2x rule at 25.2 V; Murata publishes DC bias and ripple self-heating for it. "
            "Six per ESC share its 22.5 A rms at about 3.75 A each, under a 10 C rise.",
    ),
    "shunt": Part(
        role="Battery current shunt, low side, Kelvin sensed",
        mpn="WSLP3921L2000FEA",
        manufacturer="Vishay Dale",
        quantity=1,
        lib_id="Device:R_Shunt",
        footprint="KiGen_FC:R_Shunt_Vishay_WSLP3921_KelvinConnection",
        source=Source("Vishay WSLP3921, WSLP5931 datasheet (doc 30176)",
                      "https://www.vishay.com/docs/30176/wslp3921-wslp5931.pdf"),
        # 0.2 mOhm row: 9 W at 70 C, 2.7 C/W, Mn-Cu-Sn element, +150 ppm/C.
        ratings={"ohms": 0.2e-3, "power_w_70c": 9.0, "theta_c_per_w": 2.7},
        why="WSLP3921 has 0.2 and 0.3 mOhm, not 0.25: 0.2 keeps 180 A at 6.5 W, under the 9 W rating; "
            "0.3 would be 9.7 W. 10 x 5.2 mm, AEC-Q200, in production (rev. 29-Aug-2025).",
    ),
    "power_mux": Part(
        role="5 V power mux: the 5 V buck, or USB VBUS without a battery",
        mpn="TPS2116DRLR",
        manufacturer="Texas Instruments",
        quantity=1,
        lib_id="Power_Management:TPS2116DRL",
        footprint="Package_TO_SOT_SMD:SOT-583-8",
        source=Source("TI SLVSFG1A", "https://www.ti.com/lit/ds/symlink/tps2116.pdf"),
        ratings={"i_max": 2.5, "vin_max": 5.5},
        why="Lets USB power the FC for setup without back-feeding the bucks (and the 1000 uF bulk capacitor "
            "through their body diodes), blocks the 5 V rail from VBUS, and soft-starts from USB.",
    ),
    "tvs": Part(
        role="Battery-input surge clamp",
        mpn="TVS2700DRVR",
        manufacturer="Texas Instruments",
        quantity=1,
        lib_id="Power_Protection:TVS2700DRV",
        footprint="Package_SON:WSON-6-1EP_2x2mm_P0.65mm_EP1x1.6mm",
        source=Source("TI SLVSED6A", "https://www.ti.com/lit/ds/symlink/tvs2700.pdf"),
        ratings={"standoff": 27.0, "clamp_max": 35.0},
        why="Flat clamp: 27 V standoff stays off at 6S full (25.2 V); 35 V max clamp at 40 A (8/20 us) stays "
            "below the MOSFETs' 40 V. Small energy rating: the bulk capacitor takes regenerative energy.",
    ),
    "usb_esd": Part(
        role="USB data-line ESD protection",
        mpn="USBLC6-2SC6",
        manufacturer="STMicroelectronics",
        quantity=1,
        lib_id="Power_Protection:USBLC6-2SC6",
        footprint="Package_TO_SOT_SMD:SOT-23-6",
        source=Source("ST USBLC6-2 datasheet", "https://www.st.com/resource/en/datasheet/usblc6-2.pdf"),
    ),
    "usb": Part(
        role="USB-C receptacle (USB 2.0, PX4 console and firmware upload)",
        mpn="USB4105-GF-A",
        manufacturer="GCT",
        quantity=1,
        lib_id="Connector:USB_C_Receptacle_USB2.0_16P",
        # KiCad's footprint checked against GCT's recommended PCB layout: every
        # pad and hole position, the pad sizes and the pin table (A5/B5 CC,
        # A6/B6 D+, A7/B7 D-, A4/A9/B4/B9 VBUS, A1/A12/B1/B12 and shell GND).
        footprint="Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal",
        source=Source("GCT USB4105 drawing (rev. B4, 18-Dec-2023)", "https://gct.co/files/drawings/usb4105.pdf"),
        ratings={"vbus_a": 5.0, "v_max": 48.0, "cycles": 20000.0},
        why="16-pin USB 2.0 Type-C, top mount; GF gold flash, A tape and reel, standard 0.95 mm shell stake.",
    ),
    "sd": Part(
        role="microSD socket (PX4 parameters and logs)",
        mpn="DM3AT-SF-PEJM5",
        manufacturer="Hirose",
        quantity=1,
        lib_id="Connector:Micro_SD_Card_Det_Hirose_DM3AT",
        # Hirose drawing EDC-325165-00-00: contacts 1 DAT2, 2 CD/DAT3, 3 CMD,
        # 4 VDD, 5 CLK, 6 VSS, 7 DAT0, 8 DAT1, as KiCad's symbol numbers them;
        # the detection switch (A, B) is open with no card and closes when a
        # card is inserted.
        footprint="Connector_Card:microSD_HC_Hirose_DM3AT-SF-PEJM5",
        source=Source("Hirose DM3AT-SF-PEJM5 drawing (EDC-325165-00-00)",
                      "https://www.hirose.com/en/product/p/CL0609-0031-0-00"),
        why="PX4 keeps parameters and flight logs on the SD card (SDMMC1 on the H753).",
    ),
    "hse": Part(
        role="H753 main crystal (HSE), 8 MHz, 3.2 x 2.5 mm, CL 10 pF",
        mpn="ABM8AIG-8.000MHZ-10-2Z-T",
        manufacturer="Abracon",
        quantity=1,
        lib_id="Device:Crystal_GND24",
        footprint="KiGen_FC:Crystal_SMD_Abracon_ABM8AIG-4Pin_3.2x2.5mm",
        source=Source("Abracon ABM8AIG datasheet (rev. 06-13-19)", "https://abracon.com/AIGcrystals/ABM8AIG.pdf"),
        # 8.000-9.999 MHz row: ESR 500 Ohm max; C0 2 pF max; CL 10 (ordered);
        # +-20 ppm at 25 C (2), +-50 ppm over -40..+125 C (Z).
        ratings={"mhz": 8.0, "esr_max_ohm": 500.0, "c0_max_pf": 2.0, "cl_pf": 10.0,
                 "tolerance_ppm": 20.0, "stability_ppm": 50.0, "t_max_c": 125.0},
        why="AEC-Q200, 8 MHz in range. CL ordered at 10 pF: the standard 18 pF fails the H753's start-up "
            "limit (Gmcritmax 1.5 mA/V) at this ESR; 10 pF gives 0.73 mA/V. Order code from Abracon's "
            "part identification table: check distributor stock for this exact code.",
    ),
    # -- ESC (one set per motor) ---------------------------------------------
    "esc_mcu": Part(
        role="ESC MCU, running AM32 (hardware group G0_A)",
        mpn="STM32G051G8U6",
        manufacturer="STMicroelectronics",
        quantity=MOTORS,
        lib_id="MCU_ST_STM32G0:STM32G051G8Ux",
        footprint="Package_DFN_QFN:QFN-28_4x4mm_P0.5mm",
        source=Source(
            "AM32 Inc/targets.h (HARDWARE_GROUP_G0_A, TBS_12S_G051) and the ST STM32G051x6/x8 datasheet",
            "https://github.com/am32-firmware/AM32/blob/main/Inc/targets.h",
        ),
        why="A shipping AM32 target (TBS_12S_G051) uses this MCU and pin group, so the ESC wiring comes from the "
        "firmware, not from guesses. KiCad's G071 symbols are the 'N' variants, which lack PB3/PB4 that G0_A needs.",
    ),
    "gate_driver": Part(
        role="Three-phase gate driver with 3.3 V LDO (powers the ESC MCU)",
        mpn="DRV8328CRUYR",
        manufacturer="Texas Instruments",
        quantity=MOTORS,
        lib_id="KiGen_FC:DRV8328C",
        footprint="Package_DFN_QFN:WQFN-28-1EP_4x4mm_P0.4mm_EP2.7x2.7mm",
        source=Source("TI SLVSFF3C", "https://www.ti.com/lit/ds/symlink/drv8328.pdf"),
        ratings={"pvdd_max": 60.0, "gvdd_max": 15.5, "gvdd_min": 11.5, "avdd_ma": 80.0},  # VGVDD over temperature
        why="6x PWM inputs (matches G0_A's separate high/low lines), runs straight from the battery, makes its own "
        "gate supply, integrated bootstrap diodes and 100% duty trickle pump, 3.3 V/80 mA LDO for the MCU.",
    ),
    "fet": Part(
        role="Bridge MOSFET (6 per motor)",
        mpn="BSZ018N04LS6ATMA1",
        manufacturer="Infineon",
        quantity=6 * MOTORS,
        lib_id="KiGen_FC:BSZ018N04LS6",
        footprint="KiGen_FC:Infineon_PG-TSDSON-8_FL_3.3x3.3mm_P0.65mm",
        source=Source("Infineon BSZ018N04LS6 datasheet rev 2.1", "https://www.infineon.com/assets/row/public/documents/24/49/infineon-bsz018n04ls6-datasheet-en.pdf"),
        ratings={"vds_max": 40.0, "vgs_max": 20.0, "rds_on_max_10v": 0.0018, "qg_10v_nc": 31.0},
        why="40 V, 1.8 mOhm max at 10 V in 3.3 x 3.3 mm: the lowest-loss 40 V part in the package that fits four "
        "bridges on a 30.5 mm AIO. KiCad's 3.3 x 3.3 mm 40 V parts start at 5.8 mOhm.",
    ),
}

# -- AM32 hardware group G0_A, as Inc/targets.h defines it --------------------
# Pin -> (signal, alternate function it must have on the ESC MCU).
AM32_G0_A = {
    "PA10": ("phase A high", "TIM1_CH3"),
    "PB1": ("phase A low", "TIM1_CH3N"),
    "PA9": ("phase B high", "TIM1_CH2"),
    "PB0": ("phase B low", "TIM1_CH2N"),
    "PA8": ("phase C high", "TIM1_CH1"),
    "PA7": ("phase C low", "TIM1_CH1N"),
    "PB4": ("DShot input", "TIM3_CH1"),
    "PB7": ("phase A back-EMF", "COMP2_INM"),
    "PB3": ("phase B back-EMF", "COMP2_INM"),
    "PA2": ("phase C back-EMF", "COMP2_INM"),
    # Mcu/g071/Src/peripherals.c, MX_COMP2_Init: "PA3 ------> COMP2_INP",
    # InputPlus LL_COMP_INPUT_PLUS_IO3 for every phase (comparator.c).
    "PA3": ("virtual neutral", "COMP2_INP"),
    # Mcu/g071/Src/serial_telemetry.c, and the MCU_G071 section's ADC
    # defaults in targets.h (Mcu/g071/Src/ADC.c puts both on port A).
    "PB6": ("ESC telemetry", "USART1_TX"),
    "PA5": ("current sense", "ADC1_IN5"),
    "PA6": ("voltage sense", "ADC1_IN6"),
}

# -- STM32H753VIT6 (LQFP100) pin assignment ------------------------------------
# Signal -> (pin number, port, function).  Every entry was checked against
# ST DS12117 Rev 10, table 8 (pin/ball definition: number, name and the
# alternate functions listed for the pin) and against the alternates of
# KiCad's MCU_ST_STM32H7:STM32H753VITx; tests/test_fc_parts.py re-checks the
# KiCad side.  "GPIO" pins need no alternate function; interrupt inputs sit
# on distinct EXTI lines (the pin number in the port name).
H753_PINS = {
    # SPI1: ICM-42688-P
    "IMU1_SCK": ("29", "PA5", "SPI1_SCK"),
    "IMU1_MISO": ("30", "PA6", "SPI1_MISO"),
    "IMU1_MOSI": ("31", "PA7", "SPI1_MOSI"),
    "IMU1_CS": ("28", "PA4", "GPIO"),
    "IMU1_INT": ("33", "PC5", "GPIO"),
    # SPI2: BMI088 (separate accelerometer and gyroscope chip selects)
    "IMU2_SCK": ("52", "PB13", "SPI2_SCK"),
    "IMU2_MISO": ("53", "PB14", "SPI2_MISO"),
    "IMU2_MOSI": ("54", "PB15", "SPI2_MOSI"),
    "IMU2_CS_ACC": ("57", "PD10", "GPIO"),
    "IMU2_CS_GYR": ("58", "PD11", "GPIO"),
    "IMU2_INT_ACC": ("61", "PD14", "GPIO"),
    "IMU2_INT_GYR": ("62", "PD15", "GPIO"),
    # I2C2: BMP390
    "BARO_SCL": ("46", "PB10", "I2C2_SCL"),
    "BARO_SDA": ("47", "PB11", "I2C2_SDA"),
    "BARO_INT": ("85", "PD4", "GPIO"),
    # I2C1: external (GPS compass)
    "I2C_EXT_SCL": ("95", "PB8", "I2C1_SCL"),
    "I2C_EXT_SDA": ("96", "PB9", "I2C1_SDA"),
    # UARTs: GPS, RC receiver, digital VTX, ESC telemetry (receive only)
    "GPS_TX": ("92", "PB6", "USART1_TX"),
    "GPS_RX": ("93", "PB7", "USART1_RX"),
    "RC_TX": ("86", "PD5", "USART2_TX"),
    "RC_RX": ("87", "PD6", "USART2_RX"),
    "VTX_TX": ("55", "PD8", "USART3_TX"),
    "VTX_RX": ("56", "PD9", "USART3_RX"),
    "ESC_TELEM": ("37", "PE7", "UART7_RX"),
    # PX4 system console on the debug connector (DS12117 table 9: PE1, PE0)
    "CONSOLE_TX": ("98", "PE1", "UART8_TX"),
    "CONSOLE_RX": ("97", "PE0", "UART8_RX"),
    # FDCAN1 and the transceiver's standby input
    "CAN_RX": ("81", "PD0", "FDCAN1_RX"),
    "CAN_TX": ("82", "PD1", "FDCAN1_TX"),
    "CAN_STB": ("84", "PD3", "GPIO"),
    # SDMMC1, 4-bit
    "SD_D0": ("65", "PC8", "SDMMC1_D0"),
    "SD_D1": ("66", "PC9", "SDMMC1_D1"),
    "SD_D2": ("78", "PC10", "SDMMC1_D2"),
    "SD_D3": ("79", "PC11", "SDMMC1_D3"),
    "SD_CK": ("80", "PC12", "SDMMC1_CK"),
    "SD_CMD": ("83", "PD2", "SDMMC1_CMD"),
    "SD_DET": ("40", "PE10", "GPIO"),
    # USB OTG FS; VBUS read as a GPIO through a divider
    "USB_DM": ("70", "PA11", "USB_OTG_FS_DM"),
    "USB_DP": ("71", "PA12", "USB_OTG_FS_DP"),
    "USB_VBUS": ("68", "PA9", "GPIO"),
    # DShot to the four ESCs: TIM1 CH1-4
    "DSHOT1": ("39", "PE9", "TIM1_CH1"),
    "DSHOT2": ("41", "PE11", "TIM1_CH2"),
    "DSHOT3": ("43", "PE13", "TIM1_CH3"),
    "DSHOT4": ("44", "PE14", "TIM1_CH4"),
    "ESC_NSLEEP": ("42", "PE12", "GPIO"),
    "ESC_NFAULT": ("34", "PB0", "GPIO"),
    # ADC (DS12117 lists both as ADC123_INPx)
    "VBAT_SENSE": ("15", "PC0", "ADC1_INP10"),
    "CURRENT": ("16", "PC1", "ADC1_INP11"),
    # Status LEDs (sinking)
    "LED_RED": ("2", "PE3", "GPIO"),
    "LED_GREEN": ("3", "PE4", "GPIO"),
    "LED_BLUE": ("4", "PE5", "GPIO"),
    # SWD and the HSE crystal
    "SWDIO": ("72", "PA13", "DEBUG_JTMS-SWDIO"),
    "SWCLK": ("76", "PA14", "DEBUG_JTCK-SWCLK"),
    "HSE_IN": ("12", "PH0", "RCC_OSC_IN"),
    "HSE_OUT": ("13", "PH1", "RCC_OSC_OUT"),
}
H753_INTERRUPTS = ("IMU1_INT", "IMU2_INT_ACC", "IMU2_INT_GYR", "BARO_INT", "SD_DET", "USB_VBUS", "ESC_NFAULT")

# -- external connectors (JST-GH) ------------------------------------------------
# Pin order of the Pixhawk Connector Standard as PX4's docs give it
# (docs/en/flight_controller/cubepilot_cube_orange.md: CAN, GPS2 and TELEM
# tables): VCC first, then the signals with TX (out of the FC) before RX
# (in), GND last.  The RC and VTX connectors have no standard table there;
# they follow the same order.
CONNECTORS = {
    "CAN": ["+5V", "CANH", "CANL", "GND"],
    "GPS": ["+5V", "GPS_TX", "GPS_RX", "I2C_EXT_SCL", "I2C_EXT_SDA", "GND"],
    "RC": ["+5V", "RC_TX", "RC_RX", "GND"],
    "VTX": ["+9V", "VTX_TX", "VTX_RX", "GND"],
}

# -- pin tables of the parts KiCad has no symbol for (drawn in KiGen_FC) ------
# (number, name, KiCad electrical type), from the documents named in PARTS.

PIN_TABLES: dict[str, list[tuple[str, str, str]]] = {
    "ICM-42688-P": [  # DS-000347 rev 1.8, table 10
        ("1", "AP_SDO/AP_AD0", "bidirectional"),
        ("2", "RESV", "passive"),
        ("3", "RESV", "passive"),
        ("4", "INT1/INT", "output"),
        ("5", "VDDIO", "power_in"),
        ("6", "GND", "power_in"),
        ("7", "RESV", "passive"),  # "Connect to GND"
        ("8", "VDD", "power_in"),
        ("9", "INT2/FSYNC/CLKIN", "bidirectional"),
        ("10", "RESV", "passive"),
        ("11", "RESV", "passive"),
        ("12", "AP_CS", "input"),
        ("13", "AP_SCL/AP_SCLK", "input"),
        ("14", "AP_SDA/AP_SDIO/AP_SDI", "bidirectional"),
    ],
    "BMP390": [  # BST-BMP390-DS002-07, table 52
        ("1", "VDDIO", "power_in"),
        ("2", "SCK", "input"),
        ("3", "VSS", "power_in"),
        ("4", "SDI", "bidirectional"),
        ("5", "SDO", "bidirectional"),
        ("6", "CSB", "input"),
        ("7", "INT", "output"),
        ("8", "VSS", "power_in"),
        ("9", "VSS", "power_in"),
        ("10", "VDD", "power_in"),
    ],
    "DRV8328C": [  # SLVSFF3C, table 6-1, DRV8328C column
        ("1", "PVDD", "power_in"),
        ("2", "CPL", "passive"),
        ("3", "CPH", "passive"),
        ("4", "GVDD", "power_out"),
        ("5", "BSTA", "passive"),
        ("6", "SHA", "bidirectional"),
        ("7", "GHA", "output"),
        ("8", "GLA", "output"),
        ("9", "BSTB", "passive"),
        ("10", "SHB", "bidirectional"),
        ("11", "GHB", "output"),
        ("12", "GLB", "output"),
        ("13", "BSTC", "passive"),
        ("14", "SHC", "bidirectional"),
        ("15", "GHC", "output"),
        ("16", "GLC", "output"),
        ("17", "LSS", "power_in"),
        ("18", "DRVOFF", "input"),
        ("19", "AVDD", "power_out"),
        ("20", "INHC", "input"),
        ("21", "INHB", "input"),
        ("22", "INHA", "input"),
        ("23", "INLC", "input"),
        ("24", "INLB", "input"),
        ("25", "INLA", "input"),
        ("26", "nSLEEP", "input"),
        ("27", "nFAULT", "open_collector"),
        ("28", "GND", "power_in"),
        ("29", "GND", "passive"),  # thermal pad: "Must be connected to GND"
    ],
    "BSZ018N04LS6": [  # datasheet rev 2.1, page 1 pin drawing
        ("1", "S", "passive"),
        ("2", "S", "passive"),
        ("3", "S", "passive"),
        ("4", "G", "input"),
        ("5", "D", "passive"),
        ("6", "D", "passive"),
        ("7", "D", "passive"),
        ("8", "D", "passive"),
    ],
}

# Still to decide in the schematic phase (needs values, not new chip choices):
# shunt resistor part, TVS on the battery input
# and load capacitors, connectors (JST-GH for GPS, CAN, RC, VTX), LEDs, buzzer.
OPEN_ITEMS = [
    "ESC input ripple at the PWM frequency: the three GRM32ER71J106KA12 per ESC (one per half bridge, halved "
    "to make the 40 x 40 ESC routable) are about 17 uF at full charge, 0.38 Ohm at 24 kHz, against 18 mOhm "
    "for the bulk electrolytic, so the fundamental flows mostly to the electrolytic (2.6 A rating) unless the "
    "battery leads and planes isolate it. Alone, each ceramic's even share at 45 A continuous is 7.5 A rms, "
    "past its 5 A (20 C rise) rating; 45 A is safe for bursts, not continuous. Simulate or measure with the "
    "layout's inductance; a low-ESR polymer capacitor per ESC is the fallback.",
    "+9V inductor (XGL6060-123): its 20 % saturation (5.1 A at 25 C) is only 1 % above the LMR33630's "
    "5.05 A current limit; 30 % drop at 6.7 A. Fine for overload, but check Coilcraft's Isat temperature "
    "derating against the board's hot spot.",
    "45 A continuous per motor puts up to ~5.5 W into a conducting MOSFET when hot (45 A^2 x 1.8 mOhm x 1.5), "
    "spread by the bridges' copper on both sides and prop-wash airflow. The ESC's outer layers are 1 oz (the gate "
    "drivers' 0.4 mm pitch needs 1 oz rules), so the phase and bridge pours on F.Cu and B.Cu have half the "
    "copper of 2 oz: their resistance and heat roughly double, and they spread the MOSFETs' heat less. The "
    "battery current runs in the 2 oz inner pours. Thermal-check the bridges and derate if needed.",
    "Shunt (WSLP3921, 0.2 mOhm): route the Kelvin sense pads (2, 3) as a pair to the INA181, and give the "
    "power pads copper and vias for 6.5 W at 180 A peak (Vishay: rating depends on the board's heat spreading).",
    "Sensor power sequencing: the sensors run from +3V3S (LP5907), the MCU from +3V3. A sensor pin held high "
    "while its VDDIO is off can be damaged (BMP390 DS 3.2); check on the bench that +3V3S comes up first and "
    "goes down last, and the BMP390's supply ramp condition (DS 3.2).",
    "Digital VTX connector: VCC (9 V), TX, RX, GND in the Pixhawk order; check against the chosen VTX's "
    "harness (DJI, Walksnail and HDZero units differ) before layout.",
    "RC receiver connector carries 5 V, TX, RX, GND; SBUS needs USART2's RX inversion (firmware).",
    "Status LED part numbers (1k series resistors assume ~2 V red/green and ~3 V blue).",
    "JST GH contacts carry 1.0 A each: the VTX pin gets at most 9 W at 9 V. Check the chosen VTX's draw "
    "(and the 9 V buck's 2 A) before layout; battery and motor leads are solder pads.",
    "Gate resistors (3.3 ohm) and the one 10 uF per half bridge are start values: TI leaves both to bench "
    "tuning (SLVSFF3C 9.2.1.1.4 and 10.1). Check switch-node ringing and supply ripple on the first boards.",
    "Capacitor packages are chosen by voltage rating (calc.rated); confirm each value/rating/size with real "
    "parts and their DC-bias derating when the BOM is made.",
    "BMP390 and PG-TSDSON-8 FL footprints: set mask expansion and check paste against the fab's rules; the "
    "footprints leave mask expansion to the board setting (Bosch gives none, Infineon draws the mask without a "
    "dimension).",
    "ESC +BATT plane current: the In3 corridors keep the plane in one piece round the routes, 2 mm wide "
    "at the least; check the plane's narrowest sections and the via count per phase against 45 A per motor "
    "(2 oz, 20 C rise) once the ESC is routed.",
    "ESC small vias: the routed nets' vias are 0.15 mm holes in 0.3 mm pads (0.075 mm ring), JLCPCB's "
    "minimum hole with their preferred 0.15 mm of pad over it. Their page lists this size as costing more "
    "(a hole under 0.2 mm), and gives a 0.15 mm minimum annular ring for 1 oz PTH, which a 0.3 / 0.15 via "
    "does not meet if read per side: run JLCPCB's DFM check on the ESC Gerbers and select the via option "
    "when ordering. The plane fanout and stitching vias stay 0.45 / 0.2 and 0.6 / 0.3.",
    "PCB stackups: dielectric thicknesses in board.py are nominal (ESC 0.235/0.24/0.28/0.24/0.235 mm with 1 oz "
    "outer and 2 oz inner (confirm JLCPCB builds this mix: their page lists the outer and inner weights "
    "separately), FC 0.20/0.40/0.24/0.40/0.20 mm with 1 oz outer and 0.5 oz inner); JLCPCB fixes the build-up "
    "per order. Take their 6-layer stackups before ordering. USB D+/D- (90 Ohm differential) are autorouted "
    "at the default width, not impedance-matched: full-speed USB (12 Mbit/s) tolerates it over these lengths.",
    "FC board placement is area-bound (about 73 % of each side under courtyards). The MCU's capacitors are "
    "within 4.2 mm of their pins (RC and CAN moved to the right edge to make room), but the bucks' output "
    "capacitors (4 x 22 uF 1210 per rail) do not fit by their inductors: one per rail is 1-8 mm from the "
    "inductor's output, the rest up to 25 mm, joined by the rail's routing. Decide whether fewer or smaller "
    "output capacitors (LMR33630 datasheet, output capacitor selection) would do.",
    "ESC current through vias: the power copper is made (board.power_copper), but each phase's supply current "
    "crosses between layers through 0.6/0.3 mm vias, about 2 A each at a 10 C rise: some 18 phase vias per "
    "phase and, per channel, 14 GND and 11 +BATT vias in its strip, plus those in its bridge capacitors' pads "
    "(high and low sides conduct in turn, so each set carries the phase current part of the time). That is short of 45 A "
    "continuous per phase; burst ratings are thermal. Check with a thermal simulation or a bench test, and "
    "consider heavier via plating or larger drills if JLCPCB allows.",
]
