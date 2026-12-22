# STM32H753 flight controller with integrated 4-in-1 ESC

## Requirements (decided)

| | |
|---|---|
| Battery | 3-6S LiPo (9.9-25.2 V) |
| Motor current | 45 A continuous per motor, 4 motors |
| Flight firmware | PX4 |
| ESC | 4 separate ESC MCUs running AM32, commanded by DShot |
| Board | All-in-one, 30.5 x 30.5 mm mounting |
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
| IMU 1 | TDK ICM-42688-P (SPI) | to be made | PX4 driver `invensense/icm42688p`. |
| IMU 2 | Bosch BMI088 (SPI) | `Sensor_Motion:BMI088` | PX4 driver `bosch/bmi088`. A second vendor, so the two IMUs don't share failure modes. |
| Barometer | Bosch **BMP390** (I2C) | to be made | Replaces the BMP388 (see below). |
| CAN transceiver | TI TCAN334GDCNR | `Interface_CAN_LIN:TCAN334G` | Runs on 3.3 V (3.0-3.6 V), CAN FD at 5 Mbps, SOT-23-8. |
| 5 V, 3 A | TI LMR33630ADDAR | `Regulator_Switching:LMR33630ADDA` | 36 V input max covers 6S with margin. |
| 9 V, 2 A (VTX) | TI LMR33630ADDAR | same | Stays in regulation down to a sagging 3S pack (150 mV dropout). |
| 3.3 V | TI LMR33630ADDAR | same | An LDO from 5 V would dissipate about 0.6 W. One regulator part number for every buck rail. |
| Sensor 3.3 V | TI LP5907MFX-3.3 | `Regulator_Linear:LP5907MFX-3.3` | Low-noise LDO from 5 V, for the IMUs and barometer. |
| Battery current | TI INA181A2 (gain 50) + 0.25 mOhm shunt | `Amplifier_Current:INA181` | 180 A gives 2.25 V at the ADC. |
| USB | USB-C 16-pin receptacle + ST USBLC6-2SC6 | `Connector:USB_C_Receptacle_USB2.0_16P`, `Power_Protection:USBLC6-2SC6` | |
| microSD | Hirose DM3AT-SF-PEJM5 | `Connector:Micro_SD_Card_Det_Hirose_DM3AT` | PX4 keeps parameters and logs on the SD card. |
| Crystal | 8 MHz, 3225 | `Device:Crystal_GND24` | Exact part chosen with the load capacitors. |

### ESC (x4)

| Role | Part | KiCad symbol | Why |
|---|---|---|---|
| ESC MCU | STM32G051G8U6 (QFN-28) | `MCU_ST_STM32G0:STM32G051G8Ux` | A shipping AM32 target (`TBS_12S_G051`, hardware group G0_A) uses it. The firmware therefore fixes every pin, and the tests check each one against the symbol. |
| Gate driver | TI DRV8328CRUYR (WQFN-28, 4 x 4 mm) | to be made | Runs directly from the battery (4.5-60 V). 6x PWM inputs, matching G0_A's separate high and low lines. Makes its own gate supply (GVDD 11.8-15 V). Bootstrap diodes built in, plus a trickle pump for 100% duty. Its 3.3 V / 80 mA LDO powers the ESC MCU. |
| MOSFETs (x6) | Infineon BSZ018N04LS6 (3.3 x 3.3 mm) | to be made | 40 V, 1.8 mOhm max at 10 V, 31 nC gate charge, ±20 V gate rating. KiCad's 3.3 x 3.3 mm 40 V parts start at 5.8 mOhm. |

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
- The shunt part and its layout.
- The crystal part number.
- Connector part numbers.

Four parts need KiCad symbols made from the pin tables in `parts.py`: ICM-42688-P, BMP390, DRV8328C and BSZ018N04LS6.
