# STM32H753 flight controller with integrated 4-in-1 ESC

## Requirements (decided)

| | |
|---|---|
| Battery | 3-6S LiPo (9.9-25.2 V) |
| Motor current | 45 A continuous per motor, 4 motors |
| Flight firmware | PX4 |
| ESC | 4 separate ESC MCUs running AM32, commanded by DShot |
| Board | Two-board stack, FC (36 x 36 mm) over a 4-in-1 ESC (40 x 40 mm), sharing the centre and the 30.5 x 30.5 mm pattern (the parts need about 3,770 mm2; a 36 mm board offers about 2,400 mm2 on both sides). The ESC grew to 40 mm so each motor pad's area stays free for phase vias. Bulk capacitor on leads off the PCB |
| Sensors | ICM-42688-P + BMI088 (redundant IMUs), barometer |
| Interfaces | 1 CAN port (DroneCAN), digital VTX port, microSD (PX4 needs it) |

## Selected parts

The data and the checks behind this table are in [`parts.py`](parts.py) and
`tests/test_fc_parts.py`. Every fact comes from the document named for the
part. The selection used datasheets read in this session from TI, Infineon,
Bosch and (via a verbatim copy) TDK, plus the PX4 and AM32 source code.

### Flight controller

| Role | Part | KiCad symbol | Why |
|---|---|---|---|
| MCU | STM32H753VIT6 (LQFP-100) | `MCU_ST_STM32H7:STM32H753VITx` | Target MCU. PX4's fmu-v6x reference board uses the H753. |
| IMU 1 | TDK ICM-42688-P (SPI) | `KiGen_FC:ICM-42688-P` | PX4 driver `invensense/icm42688p`. |
| IMU 2 | Bosch BMI088 (SPI) | `Sensor_Motion:BMI088` | PX4 driver `bosch/bmi088`. A second vendor, so the two IMUs don't share failure modes. |
| Barometer | Bosch **BMP390** (I2C) | `KiGen_FC:BMP390` | Replaces the BMP388 (see below). |
| CAN transceiver | TI TCAN334GDCNR | `Interface_CAN_LIN:TCAN334G` | Runs on 3.3 V (3.0-3.6 V), CAN FD at 5 Mbps, SOT-23-8. |
| 5 V, 2.5 A | TI LMR33630ADDAR | `Regulator_Switching:LMR33630ADDA` | 36 V input max covers 6S with margin. |
| 5 V power mux | TI TPS2116DRLR | `Power_Management:TPS2116DRL` | The 5 V buck, or USB VBUS without a battery; blocks back-feeding either way. |
| 9 V, 2 A (VTX) | TI LMR33630ADDAR | same | Stays in regulation down to a sagging 3S pack (150 mV dropout). |
| 3.3 V | TI LMR33630ADDAR | same | From the muxed 5 V, so USB alone runs the MCU. An LDO would dissipate about 0.6 W. One part number for every buck rail. |
| Sensor 3.3 V | TI LP5907MFX-3.3 | `Regulator_Linear:LP5907MFX-3.3` | Low-noise LDO from 5 V, for the IMUs and barometer. |
| Battery current | TI INA181A2 (gain 50) + Vishay WSLP3921L2000FEA (0.2 mOhm, 9 W) | `Amplifier_Current:INA181`, `Device:R_Shunt` | 180 A gives 1.8 V at the ADC and 6.5 W in the shunt. |
| USB | GCT USB4105-GF-A (USB-C, 16 pin) + ST USBLC6-2SC6 | `Connector:USB_C_Receptacle_USB2.0_16P`, `Power_Protection:USBLC6-2SC6` | |
| microSD | Hirose DM3AT-SF-PEJM5 | `Connector:Micro_SD_Card_Det_Hirose_DM3AT` | PX4 keeps parameters and logs on the SD card. Pinout and detect switch (closes with a card) checked against Hirose's drawing. |
| Crystal | Abracon ABM8AIG-8.000MHZ-10-2Z-T (8 MHz, CL 10 pF, 3225) | `Device:Crystal_GND24` | AEC-Q200; ordered at 10 pF so the H753 starts it (0.73 mA/V against 1.5 mA/V max). |
| ESC input capacitors | Murata GRM32ER71J106KA12L (10 uF 63 V X7R 1210), one per half bridge (halved so the 40 x 40 ESC routes) | `Device:C` | About 5.8 uF each at 25.2 V. An even share of 45 A continuous ripple is 7.5 A rms each, past the 5 A (20 C rise) rating: the bulk electrolytic carries most of the fundamental; 45 A is a burst rating (open item). |
| Connectors | JST SM04B-GHS-TB (CAN, RC, VTX) and SM06B-GHS-TB (GPS) | `Connector_Generic:Conn_01x04`, `Conn_01x06` | Pixhawk standard GH, 1.0 A per contact, 50 V (JST GH catalogue). |
| Debug port | JST SM06B-SRSS-TB (Pixhawk Debug Mini) | `Connector_Generic:Conn_01x06` | SWD and the PX4 console on the standard cable. |
| Battery, motor leads | KiGen SMD solder pads, 12 AWG (4.1 x 8.2 mm) and 16 AWG (2.6 x 5.2 mm) | `Connector_Generic:Conn_01x02`, `Conn_01x03` | Pads 2 x 4 conductor diameters, no paste. |

### ESC (x4)

| Role | Part | KiCad symbol | Why |
|---|---|---|---|
| ESC MCU | STM32G051G8U6 (QFN-28) | `MCU_ST_STM32G0:STM32G051G8Ux` | A shipping AM32 target (`TBS_12S_G051`, hardware group G0_A) uses it. The firmware therefore fixes every pin, and the tests check each one against the symbol. |
| Gate driver | TI DRV8328CRUYR (WQFN-28, 4 x 4 mm) | `KiGen_FC:DRV8328C` | Runs directly from the battery (4.5-60 V). 6x PWM inputs, matching G0_A's separate high and low lines. Makes its own gate supply (GVDD 11.8-15 V). Bootstrap diodes built in, plus a trickle pump for 100% duty. Its 3.3 V / 80 mA LDO powers the ESC MCU. |
| MOSFETs (x6) | Infineon BSZ018N04LS6 (3.3 x 3.3 mm) | `KiGen_FC:BSZ018N04LS6` | 40 V, 1.8 mOhm max at 10 V, 31 nC gate charge, ±20 V gate rating. KiCad's 3.3 x 3.3 mm 40 V parts start at 5.8 mOhm. |

AM32 G0_A pins on the ESC MCU:
- Phases: A high PA10 (TIM1_CH3), A low PB1 (TIM1_CH3N); B high PA9 (TIM1_CH2), B low PB0 (TIM1_CH2N); C high PA8 (TIM1_CH1), C low PA7 (TIM1_CH1N).
- DShot input: PB4 (TIM3_CH1).
- Back-EMF: PB7, PB3 and PA2 into COMP2.
- Telemetry: PB6 (USART1_TX).
- Sensing: current on PA5, voltage on PA6.

### Changes from the original choices

* **BMP388 → BMP390.** Bosch's BMP388 product page has been removed (HTTP 404), while the BMP390's is live. The two datasheets have identical pin tables. PX4's `bmp388` driver also accepts the BMP390 (chip ID 0x60).
* **ESC MCU.** I first considered the AT32F421, the most common AM32 MCU, but KiCad has no symbol for it. The STM32G071 also fell through, because KiCad only has its `N` package variants, and those lack PB3/PB4, which G0_A uses. The G051 runs the same G0_A firmware and its symbol has every pin.

## Open items (schematic phase)

See `OPEN_ITEMS` in `parts.py`:
- The battery TVS against the MOSFETs' 40 V rating.
- MOSFET heat at 45 A continuous.
- The shunt's Kelvin routing and heat spreading (6.5 W at 180 A).
- ESC input ripple at the PWM frequency: whether the bridge ceramics or the bulk electrolytic carry the fundamental depends on the layout's inductance (simulate or measure).
- The +9V inductor's thin saturation margin (5.1 A against 5.05 A).
- Status LED part numbers.
- Mask expansion and paste for the BMP390 and the MOSFETs at the fab's
  rules (the footprints leave mask expansion to the board setting).

## Own symbols (`symbols/KiGen_FC.kicad_sym`)

KiCad has no symbols for four of the parts. `symbols.py` draws them from the
datasheet pin tables in `parts.py`. To regenerate:
`python designs/fc_h753_aio/symbols.py`. A test fails if the committed
library differs from the generator's output.

| Symbol | Drawing | Stacked pins (one net) | Footprint |
|---|---|---|---|
| ICM-42688-P | Box. SPI left, interrupts right, VDD/VDDIO top, GND/RESV bottom. | RESV 2, 3, 7, 10, 11. TDK says pin 7 must go to GND and the others may, so all five go to GND. | `Package_LGA:LGA-14_3x2.5mm_P0.5mm_LayoutBorder3x4y`. Same pin order; pad centres at ±1.1625/±0.9125 mm, as TDK's drawing gives. |
| BMP390 | Box. SPI/I2C left, INT right. | VSS 3, 8, 9 | `KiGen_FC:Bosch_LGA-10_2x2mm_P0.5mm_BMP390` (below). KiCad's 2 x 2 mm LGA-10 footprints have 3 pads on the top and bottom edges; the BMP390 has 2 there and 3 on each side. |
| DRV8328C | Box. PWM inputs left; bootstrap, gate and switch-node pins right, grouped by phase. | GND 28 and thermal pad 29 | `Package_DFN_QFN:WQFN-28-1EP_4x4mm_P0.4mm_EP2.7x2.7mm`. Same pin order and 0.4 mm pitch. Its thermal pad is 2.7 mm square; TI's land is 2.6 mm (the package's pad is 2.6 ± 0.1 mm). |
| BSZ018N04LS6 | KiCad's N-MOSFET drawing, taken from `Transistor_FET:CSD17581Q3A`, which has the same S S S G / D D D D pins. | S 1-3, D 5-8 | `KiGen_FC:Infineon_PG-TSDSON-8_FL_3.3x3.3mm_P0.65mm` (below). |

The tests check each symbol's pins against its table (number, name, type),
the exact set of stacked pins, footprint pads against pin numbers, the
1.27 mm grid, and that pins are at least 2.54 mm apart. kicad-cli loads the
library, reads the same nets and reports no library violation.

## Own footprints (`footprints/KiGen_FC.pretty`)

`footprints.py` writes them with `kigen.footprint_gen`; regenerate with
`python designs/fc_h753_aio/footprints.py`. The project's `fp-lib-table`
adds the library.

| Footprint | Source | Land pattern |
|---|---|---|
| `Bosch_LGA-10_2x2mm_P0.5mm_BMP390` | BST-BMP390-DS002-07 7.2: "use the outline dimensions (bottom view) as landing pattern", figure 26 | Side pads 0.275 x 0.250 mm, top/bottom pads 0.250 x 0.275 mm, 0.100 mm inside the body edge, 0.5 mm pitch. The bottom view mirrored: pin 1 top right, as Bosch's top view marks it. Paste 1:1 |
| `Infineon_PG-TSDSON-8_FL_3.3x3.3mm_P0.65mm` | Infineon footprint drawing PG-TSDSON-8-25 (the datasheet's outline TSDSON-8-25/-26) | Drain: 2.29 x 1.71 mm with four 0.34 x 0.65 mm fingers. Source: a 1.64 x 0.45 mm bar on three 0.34 x 0.45 mm fingers. Gate: 0.34 x 0.9 mm, 0.31 mm from the source. Paste: Infineon's 13 apertures (0.075 mm radius); the copper has none of its own |

Each piece of copper carries its pin's number (drain pieces 5-8, source
1-3), so every symbol pin has a pad; pieces of one terminal touch.

The tests compare the pads with the drawings (the BMP390 against Bosch's
bottom view, written out and mirrored in the test), the pad numbers with
the symbols' pins, and the committed files with the generator. kicad-cli
loads the library. Its DRC, on a board with both footprints and the
symbols' nets, finds no violation; with one drain finger moved to another
net, it reports the short.

## Schematic

Built by `schematic.py` with `kigen.writer`; every value comes from
`calc.py`, which cites its sources. The tests check every AM32 pin, each
passive's two nets, and the half bridges on the saved files, and kicad-cli
must read the same nets with no ERC violation.

There are two KiCad projects, one per board: `kicad/fc/fc_h753.kicad_pro`
(FC: power, mcu, sensors, io) and `kicad/esc/esc_4in1.kicad_pro` (ESC:
battery, esc x4). Each has
`sym-lib-table` adds `KiGen_FC` from `../symbols`; KiCad's own libraries
come from your global table. The files are generated: change
`schematic.py` and run `python designs/fc_h753_aio/schematic.py`. A test
fails if the committed files differ from what the code writes, and
kicad-cli must find no violation in them other than the three recorded
exclusions on the sensors sheet.

### The stack (both roots)

Each board's root places the same stack parts, joined pin for pin by the
cable and the wire pair:

| Part | Pins | Why |
|---|---|---|
| STACK, JST SH BM10B-SRSS-TB (top entry) | 1 GND, 2 +3V3, 3 CURRENT, 4 ESC_TELEM, 5-8 DSHOT1-4, 9 ESC_NSLEEP, 10 ESC_NFAULT | signals only; +3V3 runs the current amplifier by the shunt |
| STACK_BATT, 20 AWG pads | 1 +BATT, 2 GND | the FC board's 3.6 A (all rails at full load, empty 3S, 85 % efficiency) is beyond SH contacts (1.0 A each, JST eSH.pdf) |

`schematic.root` joins both boards' sheets by name into one schematic, so
the tests check the connections that cross the stack (DShot n to ESC n,
the shared lines and their pull-ups) as one design.

### Roots (`fc_h753.kicad_sch`, `esc_4in1.kicad_sch`)

The FC root places power, mcu, sensors and io and the pull-ups on the
shared ESC lines; the ESC root places battery and `esc` four times
(`esc1`-`esc4`). Ports are joined by name. Each MCU port goes to exactly one sheet, except the shared ESC
lines, which go to all four channels.

| Net | Connection | Source |
|---|---|---|
| DSHOT1-4 | TIM1 CH1-4 (PE9, PE11, PE13, PE14) to channel n's AM32 input PB4 | PX4 output order; AM32 `targets.h` |
| ESC_TELEM | Four AM32 PB6 (open drain) to UART7 RX (PE7), 10k to +3V3 so it idles high while the ESCs sleep | AM32 `serial_telemetry.c`; design choice |
| ESC_NSLEEP | Four DRV8328 nSLEEP to PE12, 10k to +3V3: the ESCs wake with the FC; a 1-1.2 us low pulse clears a latched fault | SLVSFF3C 6.2, 8.4.1 |
| ESC_NFAULT | Four DRV8328 nFAULT (open drain) to PB0 (EXTI), 10k to +3V3 | SLVSFF3C table 8-1 |
| CURRENT | INA181 output (ESC board) over the stack to PC1 (ADC1_INP11) | battery sheet |

The G051's PB4 and PB6 are FT pins (DS13303 table 12): the FC's 3.3 V
pull-ups do not feed a sleeping ESC MCU through its clamp diodes.

### ESC channel (`esc`, placed four times)

| Function | Connection | Source |
|---|---|---|
| ESC MCU supply | DRV8328 AVDD (3.3 V, 80 mA) to G051 VDD, 100 nF + 4.7 uF, plus 1 uF on AVDD | DS13303 figure 12; SLVSFF3C table 8-1 |
| Reset, programming | NRST 100 nF; test points SWDIO, SWCLK, NRST, VDD_ESC | DS13303 figure 23 |
| PWM | AM32 G0_A: six TIM1 outputs to INHx/INLx (6x PWM). PA9/PA10 share pads with PA11/PA12, and AM32 remaps them | AM32 `targets.h`, `peripherals.c` |
| Back-EMF | Each phase 10k/1k to COMP2_INM (PB7, PB3, PA2). Three 10k legs and 330 R make the virtual neutral on COMP2_INP (PA3). The neutral ratio matches the phases within 1 %; 35 V gives 3.2 V | AM32 `comparator.c`; `calc.py` |
| Battery voltage | 200k/10k to PA6: ratio 21, as the TBS_12S_G051 target (`TARGET_VOLTAGE_DIVIDER 210`) | AM32 `main.c` |
| Current | No per-ESC shunt: PA5 pulled to GND (reads 0 A); the FC measures battery current | design choice |
| Gate driver | PVDD 100 nF + 10 uF, CPH-CPL 470 nF, GVDD 10 uF, BSTx 1 uF; ratings at least 2x the working voltage | SLVSFF3C table 8-1, eq. 3-6 |
| Gates | 3.3 R series per gate: edges about 3/8 ns, 0.32 W switching loss per FET at 48 kHz (start value, to tune) | `calc.py` |
| DRVOFF | GND (drivers enabled) | SLVSFF3C 8.3 |
| nSLEEP | Port: all four go to one FC net, pulled up to the FC's 3.3 V. AVDD is off in sleep, so the ESC MCU cannot wake its own driver. An FC GPIO can pulse it to clear latched faults | SLVSFF3C 8.4.1 |
| nFAULT | Port: open drain, wired-OR to an FC input | SLVSFF3C table 6-1 |
| Telemetry | Port: wired-OR of the four ESCs (AM32 drives PB6 open drain with pull-up) | AM32 `serial_telemetry.c` |

### Battery (`battery`, ESC board) and power (`power`, FC board)

| Function | Connection | Source |
|---|---|---|
| Battery input | Pads to +BATT and BAT_N; TVS2700 (27 V standoff, 35 V max clamp) and 1000 uF / 35 V low-ESR electrolytic across +BATT-GND, the capacitor on leads at the pads (off the PCB, out of the netlist, in the BOM) | SLVSED6A; `calc.bulk_min_uf` (four ESCs at 45 A, 24 kHz, 1 V ripple) |
| Current sense | WSLP3921 0.2 mOhm shunt on the low side (GND to BAT_N), Kelvin sensed: the INA181's inputs stand only 26 V, below the TVS clamp. INA181A2 (gain 50), REF to GND, 100 nF on V+: 180 A gives 1.8 V on CURRENT (full scale about 310 A); offset at most 0.75 A | SBOS793H 6.1, 6.5, 7.4.2; Vishay doc 30176 |
| 5 V, 9 V, 3.3 V | Three LMR33630ADDA (400 kHz), EN tied to VIN, PG unused. 5 V and 9 V run from +BATT, 3.3 V from the muxed +5V. CIN 10 uF + 220 nF, CBOOT 100 nF, CVCC 1 uF, 4 x 22 uF out (16/25/10 V). Feedback 100k over 24.9k / 12.4k / 43.2k (5.02 / 9.06 / 3.32 V). Inductors Coilcraft XGL6060-103 / -123 / -332 (10 / 12 / 3.3 uH): ripple 28-37 % of 3 A at the nominal input; saturation (20 % drop) 5.5 / 5.1 / 10.1 A, above the 5.05 A current limit | SNVSAN3F table 9-2, eq. 3-5; Coilcraft doc 1621 |
| USB power | TPS2116 power mux, priority mode: the 5 V buck on VIN1 (MODE to VIN1, PR1 from 100k/30.1k: hands over below 3.98-4.67 V), VBUS on VIN2, 1 uF in, 100 uF out. Without a battery USB powers +5V and so +3V3; reverse blocking keeps VBUS off the bucks and the bulk capacitor. Soft start: about 0.3 A inrush from USB | SLVSFG1A 7.3, 8.2 |
| Sensor 3.3 V | LP5907MFX-3.3 from +5V, EN to IN, 1 uF in and out, rail `+3V3S` | SNVS798Q |

Bulk capacitor: Panasonic EEU-FR1V102 (1000 uF 35 V, 18 mOhm, 2.6 A
ripple), for spikes from the battery leads and regenerative braking. The
PWM ripple (about 22.5 A rms per ESC at 50 % duty) is the ESC ceramics'
job; their part numbers and ripple rating are open. The 12 uH inductor's
saturation margin is thin (5.1 A against 5.05 A, at 25 C). The 9 V rail
drops out below about 9.3 V, at the end of a 3S pack.

### MCU (`mcu`, A2)

| Function | Connection | Source |
|---|---|---|
| Pins | `parts.H753_PINS`: 52 signals, each checked against the pin number, name and alternate-function cell of its LQFP100 row, and against KiCad's alternates. SPI1 ICM-42688-P, SPI2 BMI088, I2C2 BMP390, I2C1 external, USART1 GPS, USART2 RC, USART3 VTX, UART7 RX ESC telemetry, FDCAN1, SDMMC1 4-bit, USB OTG FS, TIM1 CH1-4 DShot, ADC on PC0/PC1. Interrupt inputs use distinct EXTI lines. Unused pins carry no-connect flags | DS12117 Rev 10 table 8 |
| Supplies | Every VDD, VBAT, VDDA and VREF+ to +3V3 (VREF+ tied to VDDA), 5 x 100 nF + 4.7 uF, 1 uF + 100 nF on VDDA/VREF+, 2.2 uF on each VCAP | DS12117 figure 14, figure 90, table 14 |
| Reset, boot | NRST 100 nF to GND and on a pad beside the debug port; BOOT0 10k to GND | DS12117 figure 22, table 49 |
| Debug | Pixhawk Debug Mini, JST SM06B-SRSS-TB: 1 +3V3, 2 console TX, 3 console RX, 4 SWDIO, 5 SWCLK, 6 GND. PX4 console on UART8 (PE1 TX, PE0 RX) | PX4 SWD debug docs (DS-009); DS12117 table 9 |
| Clock | ABM8AIG 8 MHz crystal (CL 10 pF), 10 pF load capacitors (5 pF stray assumed); critical gm 0.73 mA/V at 500 Ohm ESR, under the HSE's 1.5 mA/V | AN2867; DS12117 table 33; Abracon ABM8AIG |
| USB-C | USB 2.0 sink: 5.1k Rd on CC1/CC2, both D+/D- pairs joined, USBLC6-2SC6, VBUS to PA9 through 20k/33k (2.74 V at 4.40 V, above VIH) | Type-C spec; DS12117 table 49 |
| microSD | SDMMC1; 47k pull-ups on CMD and DAT0-3, 10k on card detect (SD_DET low = card in), 10 uF + 100 nF | SD Physical Layer spec; Hirose EDC-325165 |
| Battery voltage | 100k/10k (ratio 11, as PX4's BAT_V_DIV) with 100 nF to PC0: 25.2 V reads 2.29 V, the TVS's 35 V clamp 3.18 V | `calc.py` |
| LEDs | Red, green, blue, sunk by PE3-PE5 through 1k | design choice |

### Sensors (`sensors`)

All three run from the LP5907's `+3V3S`. Each port is the MCU port of the
same name, in the other direction.

| Part | Connection | Source |
|---|---|---|
| ICM-42688-P (SPI1) | AP_SCLK, AP_SDI, AP_SDO, AP_CS; INT1 to the MCU. VDD 100 nF + 2.2 uF, VDDIO 10 nF. RESV 7 to GND, RESV 2/3/10/11 to GND ("no connect or GND"), FSYNC to GND (unused) | DS-000347 rev 1.8 table 10, figure 7, table 11 |
| BMI088 (SPI2) | SDO1 and SDO2 both on MISO, CSB1 accelerometer, CSB2 gyroscope; INT1 (accel) and INT3 (gyro) to the MCU, INT2/INT4 unconnected. PS and pin 2 to GND (SPI). 100 nF on VDD and VDDIO | BST-BMI088-DS001 rev 1.9 table 14, figure 8 |
| BMP390 (I2C2) | CSB to VDDIO (I2C), SDO to GND (address 0x76, PX4's bmp388 default), 4.7k pull-ups to VDDIO, INT to the MCU. 100 nF on VDD and VDDIO | BST-BMP390-DS002-07 5.1, 5.2, figure 25 |

KiCad flags three of these datasheet connections, and each is recorded with
`allow()` and its reason. SDO1 and SDO2 are typed as outputs in KiCad's
BMI088 symbol, but only the part whose CSB is low drives MISO. FSYNC and
SDO are bidirectional pins tied to GND.

### CAN and connectors (`io`)

| Part | Connection | Source |
|---|---|---|
| TCAN334G | 3.3 V with 100 nF; TXD/RXD to FDCAN1, STB from PD3 (high: standby), SHDN to GND (normal operation). Bus pins rated ±14 V, IEC 61000-4-2 ESD built in | SLLSEQ7F table 4-1, figure 7-1, 5.1, 7.4 |
| CAN termination | Split: 2 × 60.4 Ω, the centre to GND through 4.7 nF. The board ends the bus. 4.7 nF is a common value; TI gives none | SLLSEQ7F 7.2.2, figure 7-7 |
| External I2C | 2.2k pull-ups to 3.3 V (at least 967 Ω for 3 mA at 0.4 V; up to 161 pF for a 300 ns rise) | NXP UM10204 fast mode |
| Connectors | JST-GH, Pixhawk order: supply, TX (from the FC), RX, GND. CAN: 5V, CANH, CANL, GND. GPS: 5V, TX, RX, SCL, SDA, GND. RC: 5V, TX, RX, GND. VTX: 9V, TX, RX, GND | PX4 docs (Cube Orange CAN, GPS2 tables); RC and VTX by the same order |

Check the VTX harness of the chosen unit before layout: DJI, Walksnail and
HDZero units differ.

## Boards (`kicad/fc/fc_h753.kicad_pcb`, `kicad/esc/esc_4in1.kicad_pcb`)

Written by `board.py` with `kigen.pcb` from the committed schematics, as
part of `python designs/fc_h753_aio/schematic.py`. Both boards share the
outline and holes; stackup, rules and net classes are per board
(`board.SETUP`). The nets, the
footprints and each footprint's link to its symbol come from the
schematic through KiGen's connectivity, which a test compares with
kicad-cli's own netlist export.

| Item | Value | Source |
|---|---|---|
| Outline | FC 36 x 36 mm, ESC 40 x 40 mm, same centre, 2.5 mm corner radius | decided |
| ESC power stage | Each phase's MOSFETs stacked inboard of its motor pad: low side on top, drain to the pad on F.Cu; high side below, source to the edge, its phase copper running out under the pad (the pad's area a via field); GND and +BATT vias in a strip inboard | decided |
| Mounting | four 4.0 mm non-plated holes on the 30.5 mm pattern for M3 grommets, 0.5 mm copper keepout (`KiGen_Board.pretty`) | decided |
| Stackup, ESC | 6 layers, 1 oz outer and 2 oz inner, 1.6 mm nominal: F.Cu, In1 solid GND plane, In2 signals, In3 battery pour and In4 GND pour round their routes, B.Cu: five routing layers (four left it unroutable at 85 % part cover) | decided (2 oz outer rules could not route the gate drivers' 0.4 mm pitch); build-up and the 1 oz / 2 oz mix to confirm with JLCPCB |
| Stackup, FC | 6 layers, 1 oz outer and 0.5 oz inner, 1.6 mm: F.Cu, In1 solid GND plane, In2 and In3 signals, In4 GND pour round its routes (a fifth routing layer), B.Cu | decided (2 oz left it too dense to route; it draws 3.6 A at most) |
| Rules | track/space 0.1/0.1 mm on 1 oz (JLCPCB allows 0.09), 0.15/0.15 mm on the ESC's 2 oz inner layers (a custom rule; Freerouting gets it per layer, the finisher too), 0.2/0.45 mm vias (the ESC's routed nets 0.15/0.3 mm: a 0.45 mm via does not fit by the gate drivers' 0.4 mm pitch; JLCPCB charges extra for it), via hole 0.2 mm to copper and to other via holes, component holes (over 0.35 mm) 0.28 mm to copper and 0.45 mm to other holes (custom rules, `.kicad_dru`), 0.2 mm copper to edge, 0.15 mm silk clearance | JLCPCB capabilities page, multilayer |
| Net classes | ESC: HighCurrent (battery, shunt, motor phases), Power (gate supply), Gate (gate and bootstrap), Default. FC: HighCurrent (battery, 0.6 mm: 2 A at most), Power (rails, switch nodes), Default | `board.py` |

KiCad 9's own footprint files the design uses are copied into
`footprints/kicad9/` from the `kicad/kicad:9.0` image, so the board is
written without KiCad installed; a test checks the copies are exactly
the footprints the schematic names.

Checked by KiCad (`kicad-cli pcb drc --schematic-parity`): the board
matches the schematic (no parity issue), every footprint is identical to
its library copy, and the footprint transform (both sides, any angle,
THT/NPTH pads, zones, net ties) matches pcbnew's own placement of the
same footprints (`tests/fixtures/pcb`).

### Placement

Both boards are placed by `board.py` (`esc_layout`, `fc_layout`) with
`kigen.placement`. A floorplan fixes the parts that have to be in one
place, and the rest go by connection. The placer keeps every courtyard on
its side and inside the outline. Each box is grown to hold the
silkscreen, so silk stays 0.15 mm apart. A through-hole lead or an open
far-side pad reserves the far side too; a tented via (copper only) only
needs copper clearance there. KiCad's DRC on both committed boards finds
no violations.

Board axes: x right, y down, the nose (front) at the top edge. Seen from
above, with PX4's quad X numbering:

| Board | Side | What sits where |
|---|---|---|
| ESC | top | motor pads at each motor's corner (1 front right, 2 rear left, 3 front left, 4 rear right), phase A at the front; each channel's DRV8328 and G051 inboard; battery pads at the rear; STACK connector at the front, STACK_BATT pair at the rear right |
| ESC | bottom | six MOSFETs per channel under its motor pads, one row per phase, low side at the edge and the high side inboard with its drain towards the centre; the bridge capacitors inboard of them; the shunt under the battery pads |
| FC | top | the MCU left of centre, clear of the bucks' thermal vias, with its capacitors around it; GPS and VTX on the front edge, RC and CAN down the right, USB-C at the rear left (its drawn PCB edge on the board edge), DEBUG at the rear right, every cable entry facing out |
| FC | bottom | the STACK connector and battery pair straight over their mates on the ESC board, pad for pad; microSD with the card out of the left edge; the IMUs by the board centre and the barometer at the front; the three bucks in rows down the right edge, each inductor flush with the edge and its buck within 4 mm of it |

RC and CAN sit on the right edge so the MCU's left side is free for its
capacitors. The microSD stays on the FC board: it fits nowhere on the ESC
board (its sides are motor pads and MOSFETs, the front of its top is the
stack connector, and its bottom is 79 % covered), and SDMMC across the stack
would need a 17-pin or larger cable.

Decoupling: the schematic gives each capacitor the pin it serves, in a
hidden `KiGen_Decouples` field holding the symbol's UUID and the pin
number, so the link survives annotation. The placer puts the capacitor's
pad by that pin. The critical loops go first: each buck's 220 nF
high-frequency input capacitor straight after the buck (each buck kept in
line with its inductor, which leaves the room), then the other input,
boot and one output capacitor per rail, and the ESC's bridge capacitors after the
MOSFETs. After the greedy pass, interchangeable capacitors on one side
swap places and are lifted and re-placed while that brings them nearer
their pins.

Limits, also in `parts.OPEN_ITEMS`: the FC board is about 73 % covered by
courtyards on each side. Every MCU capacitor is within 4.2 mm of its pin,
but the bucks' twelve 22 uF output capacitors do not all fit by their
inductors: one per rail is 1-8 mm from it, the rest up to 25 mm.

### Copper

Rebuilt by `board.py` from the code and one committed file per board:

1. Planes: whole-board zones (FC: GND on In1, solid, and on In4, a
   signal layer where the zone fills round the routes; ESC: GND on In1
   solid, and +BATT on In3 and GND on In4 round the routes), filled by KiCad's
   own zone filler (pcbnew, from the same image as kicad-cli). Its fill
   is copied into KiGen's text, so the committed board is KiGen's file
   with KiCad's fill.
2. Plane fanout (`kigen.routing.fanout`, written locked): a via in every
   GND pad that holds one whole (JLCPCB fills and caps vias in pads on
   6-layer boards by default), otherwise a via beside the pad on a short
   stub. Each via keeps the clearance, hole and edge rules on every layer.
3. ESC power copper (`board.power_copper`): pours solid to their pads
   and through vias (`kigen.routing.stitch`, 0.6/0.3 mm, about 2 A each)
   that join them to the planes. Per phase, the low side's drain is
   poured to its motor pad on F.Cu. The high side's source runs out under
   the pad on B.Cu, and the pad's area holds 18 phase vias. The low
   side's sources (GND, F.Cu) and the high side's drain (+BATT, B.Cu) run
   into the 2.4 mm via strip inboard of the stack. Its rows of vias
   alternate GND and +BATT, so each net meets its own vias straight
   across from the MOSFETs, and the rows stop short of the gate pins,
   whose tracks leave across the strip. Vias also go in the battery's
   +BATT pad, through the BAT_N pad and the shunt pad beneath it, and
   from the shunt's GND pad, poured out beside the battery pads, to the
   ground planes. Pads in a pour get no fanout via; the routers see each
   pour as copper of its net.
4. Routes: the tracks and vias of `routes/<name>.ses`, the Specctra
   session an autorouter wrote, without the dead-end pieces a router's
   clean-up leaves (judged by KiCad's rule for a connected track end).

`route.py <name>` makes the session. It writes the board with steps 1
to 3, lets KiCad export it as a Specctra design, and adapts what the
format cannot carry: vias grown for the router so it keeps the hole
rules, keepouts round plane-net component holes, the outline moved in for
the edge rule, and the pour layers' zones taken out (KiCad exports them
as solid copper) so the router can use those layers. Then it runs Freerouting 1.9 as a separate program
(`KIGEN_FREEROUTING`: the jar; it is GPL and not part of KiGen).
`--resume` starts from the committed session.

Freerouting stops short of the last connections on a board this dense,
so KiGen's finishing router (`kigen.finish`) runs after it and writes
into the same session:

- Connectivity per net by KiCad's rules (checked against KiCad's own
  unconnected count).
- A grid search over the routing layers that keeps net-class clearance,
  keepouts, the edge and the via rules, and checks each segment exactly.
- Negotiated rip-up of the autorouter's tracks over several rounds. A
  ripped net loses its dead branches too, so it is rerouted, not patched
  across the same spot.
- Then a local repair of what is left: everything round the gap goes,
  and the nets it touched are rerouted there in several orders.

`--finish` runs only this step on the committed session; `--polish N`
gives a finished session back to Freerouting (unlocked) and finishes it
again, N times, keeping each result that leaves fewer open. The tests
then check the board with KiCad's DRC: no violation, and nothing
unconnected once routed.

On the ESC the design given to Freerouting also carries:

- The whole pours (the phase and battery pads' pours, the MOSFETs' pad
  pours, the via strips) as pins of their nets: Freerouting would route
  other nets across a pour, and KiCad's fill would then split it.
- Corridors (keepouts, 2 mm wide) on In3 along a tree through the +BATT
  plane's vias, so routes on that layer cannot cut the plane apart. They
  keep it connected; they do not size it for 45 A (open item).
- Every pair of net classes with the larger clearance of the two per
  layer (Freerouting would use the default class's between classes).
- Each channel's nets routed alone first, in turn, from the earlier
  channels' routes; then the whole board, three Freerouting runs with
  different pass limits in parallel, the best kept.

Writing the board then extends each track end that meets its pad or
pour only by its round end (KiCad's connection width), drops stubs that
reach only a via's rim, and turns a via met on one layer into a join of
its tracks.

The FC routes to KiCad DRC 0/0, and so does the ESC. The autorouters
left 4 ESC connections open, all at the rear channels' drivers (U6,
U10), whose MCUs sit closest: ESC_NSLEEP to U10, GL_B to its gate
resistor on both, and esc4's INH_C. Earlier placements left 4 as well;
there every driver now faces its logic side (the MCU's inputs, nSLEEP,
nFAULT) forward, toward its MCU and the stack connector, which cleared
the front channels. The last 4 are drawn as a hand edit,
`routes/esc_4in1.hand.json`, applied over the committed session
(`board.apply_hand`): tracks and vias it removes from the session and
the ones it adds. esc4's INH_C needed the 8 logic lines between U9 and
U10 redrawn together. The edit is checked only by KiCad's DRC (0
violations, warnings included, 0 unconnected, schematic parity), so
rerouting the session means drawing it again. `board.HAND_FINISH`
lists connections still left open (now none; the DRC test requires
exactly those open).

A via field now leaves a way out for any other net's pad it surrounds
(`routing.walled_in`): the battery pad's through vias had sealed the
shunt's ISNS_P sense pad under it on B.Cu.

Writing the board also cuts thin webs out of the zone fills: KiCad's
filler leaves the copper between two other-net knockouts however thin
it comes, so each web under the minimum connection width gets a rule
area keeping fill out across it, and the zones are filled again.

Placement leaves escape room (`Placer.escape`, 0.15 mm on the FC) round
the leadless fine-pitch parts: the IMUs, the barometer and the SOT-583
buck. Courtyards alone left 0.465 mm from their pads to the next part's,
room for one track. On the first FC route, one IMU pad column had three
connections and one track's room past its capacitors, and no router
could finish it.

### Fabrication

`fab.py` writes JLCPCB's files for each routed board into `fab/<name>/`,
all exported by KiCad (`kigen.fab`): a Gerber and drill archive (every
layer, Protel names, drill map), the BOM grouped by value, footprint and
part fields (Comment, Designator, Footprint, Manufacturer Part, LCSC Part
#), and the placement list (Designator, Mid X, Mid Y, Layer, Rotation) of
the parts the BOM holds. The LCSC column is left for JLCPCB's matching
or a later pick. Rotations are KiCad's, so check them in JLCPCB's
preview before ordering.

