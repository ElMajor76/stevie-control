# Philips TAV3000 (“The Stevie”) Firmware Architecture and Operation

[Français](firmware.fr.md)

Unofficial technical documentation of firmware `Philips_TAV3000_V55_20261123.bin` (version `0.0.55`), compiled from a full static analysis of the binary image, cross-checked against live captures and the [BLE protocol notes](protocol.md). For the hardware-validated `V56` and `V57` custom firmwares, see [custom-firmware.md](custom-firmware.md).

> [!IMPORTANT]
> This document is independent and is neither published, approved nor supported by Philips or TP Vision. It describes observed behavior in our own words, with no vendor source code or raw binary extracts.

Facts verified directly in the binary or on live hardware are explicitly distinguished from **hypotheses** and **unknown / out-of-scope items**.

---

## 1. Hardware Overview and Multi-Chip Architecture

### 1.1 Analyzed Image Profile

| Property | Verified Value |
|---|---|
| Filename | `Philips_TAV3000_V55_20261123.bin` |
| Size | `1,504,278` bytes (`0x16f416`) |
| SHA-256 | `07ab1e43fc6c4be804295646e9c8757292267bf091ba49bcec7feb95b4dadf9b` |
| MD5 | `790870a6bf8abe8181daf8fbdc47650c` |
| Outer CRC32 (`[0x08:]`) | `0x37bcba67` (IEEE, little-endian at `0x04`) |
| Envelope timestamp (`0x0c`) | `1795413295` (`2026-11-23 05:54:55 UTC`) |
| SoC identifier (`chipid`) | `QUEN\x01\x00\x00\x00` — **Bluetrum (`zklx`) BT895x series** |
| Embedded architectures | **RISC-V RV32IC** (with Bluetrum extensions) + **Xtensa HiFi 4 DSP** |

> [!NOTE]
> **FOTA metadata discrepancy**: the official HTTP API (`prod.tpvdevices.com/register`) registers all `BT_SPEAKER` devices with `chipsetvendor = "RSR"` and `chipsetsolution = "JL7012C6"` (a legacy JieLi identifier on the mobile app / server side). The actual binary shipped to and executed by the TAV3000 is a **Bluetrum (`zklx`) BT895x (`QUEN`)** firmware.

### 1.2 Multi-Chip Architecture and Reported Versions

```mermaid
flowchart LR
    APP["BLE Client (mobile app / Stevie Control)"] <-->|"GATT 0x55 0xAA (MTU 517, 1 client)"| BT["Main SoC Bluetrum BT895x (QUEN)<br/>RV32IC + XIP 0x10000000<br/>BT: 0.0.55 (hardcoded)"]
    BT <-->|"Memory IPC<br/>IRAM 0x40000000 / SRAM 0x41000000"| DSP["Xtensa HiFi 4 DSP<br/>Overlays: std / lc3d / lc3e<br/>EQ, MBDRC, Sonic abp, LC3 V1.1"]
    BT <-->|"UART1 (0x99 frames)<br/>status, scan, OTA 14/15, version 17"| BTOUT["BT Out Subsystem<br/>BT OUT: 0.0.36 (dynamic)"]
    BT <-->|"SPI1 (rgb_spi1_init) / UART evt 1941"| MCU["Auxiliary / RGB LED MCU<br/>MCU: 26.11.20 (hardcoded)<br/>ref. 7rgbmcu.bin"]
```

| Component | Version returned by `(16, 1, 1)` | Origin in `xcod_plain.bin` | Verified / Observed Role |
|---|---|---|---|
| **BT** (main SoC) | `0.0.55` (short version `"000055"`) | **Hardcoded** string (`0x100a73c0` / `0x100a7378`) | System control, BLE GATT, BT/LE Audio stack, Auracast, FOTA, audio routing |
| **BT OUT** | `0.0.36` | **Dynamic** (formatted at `0x15574` from `sys_cb.soft_bt_out_ver` received via UART1 cmd `17`) | Classic Bluetooth transmission (A2DP TX) to external speaker/headphones |
| **MCU** | `26.11.20` | **Hardcoded** string (`0x100a73b0`) | Referenced as `7rgbmcu.bin` in `INFO` section (`0x16e53b`); exact interaction (LEDs/buttons/motor/standby) **not fully traced** |
| **HiFi 4 DSP** | *(not exposed over BLE)* | 3 overlays in `XRES` (`LC3_CODEC V1.1`) | Stereo EQ/MBDRC, DAP volume, **Sonic** synthesis (alpha/beta/pink noise), **LC3** encode/decode |

*Hardcoded system strings in `xcod_plain.bin`*: model name `(16, 1, 3)` = **`"TAFA5"`**, serial number `(16, 1, 5)` = **`0x004a3201`**, residual Bluetrum SDK UTF-16LE USB descriptor date = **`"20220701093623"`**. No TP Vision application `__DATE__`/`__TIME__` string is present.

### 1.3 Bluetooth / BLE Identities

All of the following identities appear in the `INFO` section (`0x16e516`–`0x16e815`) or in `.rodata` of `xcod_plain.bin`:

| Identity | Location | Role |
|---|---|---|
| `The Stevie` | `INFO` (`0x16e56f`) | Classic Bluetooth / product name |
| `The Stevie-LE` | `INFO` (`0x16e5b8`) | BLE advertising name observed live, FOTA model marker |
| `The Stevie-TX` | `INFO` (`0x16e5d8`) | BLE identity associated with TX transmitter (exact role not observed live) |
| `The Stevie Broadcast` | `xcod` (`0x0a856c`) | Auracast TX broadcast name |
| `BT-Photo` | `INFO` (`0x16e597`) | SDK leftover (`take_photo.mp3` is a 0-byte stub) |
| `LEA-TEST` | `INFO` (`0x16e5fd`) | Residual / test LE Audio identity |
| `Philips TAV3000-LE` | `protocol.md` | Alternative name accepted by Stevie Control |

*(Residual SDK strings such as `"BT895X-LE_AUD"` and `"bluetrum earbuds"` also remain in `.rodata`.)*

---

## 2. Complete Firmware Container Anatomy

All **`1,504,278` bytes** (`0x000000`–`0x16f415`) are **100% contiguous**, with zero orphan bytes.

### 2.1 Global Container Map

| File Range | Size | Region | Format / Protection / Verification |
|---|---:|---|---|
| `0x000000`–`0x000015` | `22` B | Outer `zklx` envelope | IEEE CRC32 `0x37bcba67` over `fw[0x08:]`, size `0x16f416`, timestamp `2026-11-23 05:54:55 UTC`, ASCII `"000048"` |
| `0x000016`–`0x000215` | `512` B | `FOT\x00` header (#1) | TLV tags `'INFO'\|0x80`, `'DEV\0'\|0x80`, `'DATA'\|0x80` (identical copy of #2) |
| `0x000216`–`0x000e15` | `3,072` B | `XCOD` header (`'XCOD'\|0x80`) | `hsz=0xc00`, `dsz=0xb3e00`, `wtw=0x0010`, header CRC16 `0x4be2`, table of `1,439` per-block CRC16s |
| `0x000e16`–`0x0b4c15` | `736,768` B | `XCOD` data (`1,439 × 512` B) | Layer 1 LFSR (`0xc3ebd2e3 ^ blk_crc`) + Layer 2 periodic 512 B XOR (`seed=0x79d5c85d`); global CRC16 `0x400b` |
| `0x0b4c16`–`0x0b5815` | `3,072` B | `XRES` header (`'XRES'\|0x80`) | `hsz=0xc00`, `dsz=0xb8800`, `wtw=0x0010`, header CRC16 `0x9a4c`, table of `1,476+1` per-block CRC16s |
| `0x0b5816`–`0x16e015` | `755,712` B | `XRES` data (`1,476 × 512` B) | LFSR (`0x00000000 ^ blk_crc`); `1,476/1,476` valid block CRC16s |
| `0x16e016`–`0x16e215` | `512` B | `XRES` block #1476 (padding) | `512 × 0x00` encrypted with `LFSR(0x000077ae)` → exact global CRC16 **`0xbe66`** |
| `0x16e216`–`0x16e415` | `512` B | `FOT\x00` header (#2) | Bit-exact copy of #1 |
| `0x16e416`–`0x16e455` | `64` B | Boot header | Encrypted `LFSR(0x474d564c)`; `hmagic=5a0100a5`, `QUEN\x01\0\0\0`, `bootload=bootentry=0x10800`, `bootoff=0x400`, `bootsz=0xc00`, `bootcrc=0xe130`, CRC16 `0x7d6b` |
| `0x16e456`–`0x16e495` | `64` B | Region table | Encrypted `LFSR(0x50504158 ^ 0x7b307b30)`; CRC16 `0x7b30` |
| `0x16e496`–`0x16e4d5` | `64` B | Meta / summary block | Contains `rt_crc16=0x7b30`, `0x0169d0cb`, `0x0079e037`, `6` |
| `0x16e4d6`–`0x16e515` | `64` B | `DOWN` section (`0xc4cfd7ce`) | Sum mod 256 `== 0`; flash size param `0x0040` → `(0x40 << 15) - 0x2000 = 0x1fe000` (**2 MiB** flash) |
| `0x16e516`–`0x16e815` | `768` B | `INFO` section | Sum mod 256 `== 0`; `7rgbmcu.bin`, 5 BLE names, product/RF parameters |
| `0x16e816`–`0x16f415` | `3,072` B | `boot-code.bin` (`6 × 512` B) | Encrypted `LFSR((0x474d564c ^ 0xe130e130) ^ (i + 1))`; exact CRC16 `0xe130`; `1,628` B RV32IC + zeros |

### 2.2 Flash Layout and Region Table

The decoded region table (`0x16e456`) describes a contiguous flash layout:

| Index | Flash Offset | Size | Global CRC16 | Flags (`+14`/`+15`) | Consistency |
|---:|---|---:|---|---|---|
| 0 (`XCOD`) | `0x002000` | `0x0b3e00` (`736,768` B) | `0x400b` | `0x00` / `0x01` | `0x002000 + 0x0c00 + 0x0b3e00 = 0x0b6a00` |
| 1 (`XRES`) | `0x0b6a00` | `0x0b8800` (`755,712` B) | `0xbe66` | `0x01` / `0x01` | Covers the `1,476` data blocks + block #1476 (`0x00 × 512`) |

### 2.3 Bluetrum Checksum and Scrambling Algorithms

1. **CRC16** (software and hardware accelerator `0x340`/`0x344`): **CRC-16/CCITT-FALSE** (`poly = 0x1021`, `init = 0xffff`, no reflection, no xorout).
   - Each entry `i` in the `XCOD` and `XRES` header tables (`header + 0x10 + 2i`) equals:
     $$\text{CRC16}(\text{block}_i,\ \text{init} = i + 1)$$
   - Exhaustive check: **`0 / 1,439` errors** on `XCOD`, **`0 / 1,476` errors** on `XRES`.
2. **Right-shifting 32-bit Fibonacci LFSR**: polynomial $x^{32} + x^{30} + x^{26} + x^{25} + 1$ (mask `0xc5`). Before emitting bytes, the top byte (`bits 24..31`) undergoes a linear pre-transform from `b0 = seed & 0xff` using masks `[0x00, 0x01, 0x03, 0x06, 0x0c, 0x18, 0x31, 0x62]`.
3. **`XCOD` key derivation (`codekey`)**:
   - The bootloader computes: `key = ((bootcrc << 16) | bootcrc) ^ (codekey ^ MAGICKEY_XAPP)` with `MAGICKEY_XAPP = 0x50504158` and `bootcrc = 0xe130`.
   - From the observed key `0xc3ebd2e3`, we recover exactly `codekey = 0x728b728b` (**symmetric 16-bit key `0x728b`**).
4. **Second `XCOD` layer (full decode)**:
   - After per-block LFSR decryption, `xcod_stage1.bin` still showed entropy `7.9904` (with periodic dips at `7.5665`).
   - It is a **periodic 512-byte XOR** generated by the same LFSR with seed **`0x79d5c85d`** (`0 / 4,096` bit errors).
   - Notable property: **`CRC16(ks512, init = 0) == 0x0000`**, leaving all per-block CRC16s and global CRC16 `0x400b` **strictly invariant**.
   - Once removed, entropy drops to **`6.8317`**, zero regions appear cleanly, and the binary disassembles cleanly into plain **RV32IC** code.

*(Hypothesis: `0x79d5c85d` is a whitening/pre-encryption constant chosen to preserve CRC16s, or a key handled transparently by ROM `0x8402c` / the XIP controller.)*

---

## 3. Boot Sequence and Application Architecture (`RV32IC`)

### 3.1 Bootloader `boot-code.bin` (`0x10800`–`0x10e5c`)

The bootloader (`1,628` B of code followed by `1,444` B of zeros) executes:

1. **Low-level init** (`0x10e40` → `0x10a48`): clocks, IO, registers UART TX callback (`0x10804` via ROM `0x8401c`), SPI/flash init (`0x800b8`).
2. **Region table & `DOWN` section**: reads `bootcrc` at `base+0x80`, decrypts and checks `region_table` (`0x120a0`), reads `DOWN` (`0x12060`), validates magic `0xced7cfc4` and sum mod 256 `== 0`, adjusts offsets for flash size (`2 MiB`).
3. **`XCOD` & `XRES` checks**: verifies headers (`0xc4cfc3d8` / `0xd3c5d2d8`, `wtw = 0x10`, CRC16), fetches `codekey` via ROM `0x800a0`, computes `xcod_key` (`0x12108`), then **only checks the last 512-byte block** of `XCOD` and `XRES` on each boot using hardware CRC16 (`0x340`/`0x344`).
4. **OTP & XIP activation**: reads 32 B of OTP/eFuse (`0x5f4`–`0x5fc`), locks OTP controller (`0x5f4 |= 0x0c`), passes context table (`0x120f0`) to ROM `0x8402c`, enables XIP mapping **`0x3b8 |= 0x10000`**, clears key registers `0x880`/`0x884`, and jumps to **`0x10000000`**.

### 3.2 Memory Map of `xcod_plain.bin` (`736,768` B, XIP `0x10000000`)

| Offset Range | VMA Range | Size | Verified Role |
|---|---|---:|---|
| `0x000000`–`0x00004d` | `0x10000000`–`0x1000004d` | `78` B | `_start`: sets `tp=0x84800`, `sp=0x10c00`, `memset(0x10800, 0x23, 0x400)`, jumps to `0x1004a356` |
| `0x000200`–`0x0014ff` | `0x10000200`–`0x100014ff` | `4,864` B | Copied to RAM **`0x00016d00`** (vectors `0x16da0`, GATT callback `0x17c90`, BLE sub-tables `MAIN 2/5/17`) |
| `0x001500`–`0x002eff` | `0x10001500`–`0x10002eff` | `6,656` B | Copied to fast SRAM **`0x000e0000`** (real-time audio/DSP routines incl. **Sonic `abp`** at `0xe07f4`/`0xe0f70`) |
| `0x002f00`–`0x00caff` | `0x10002f00`–`0x1000caff` | `39,936` B | Copied to RAM **`0x00026000`** (BLE TX buffer `0x26820`, `p_env=0x26a20`, incl. `7,786` B zeros `0x3a06..0x586f`) |
| `0x005870`–`0x0a342d` | `0x10005870`–`0x100a342d` | `646,078` B | Main XIP RV32IC code (BT/LEA stack, TP Vision app, FOTA, drivers, BSP) |
| `0x0a3430`–`0x0b0639` | `0x100a3430`–`0x100b0639` | `53,770` B | `.rodata` (strings, UUIDs `0x0a5040`, dispatch table `0x100a4af0`, 74 feature names `0x100a75ac`, EQ tables `0x100a99d4`/`0x100a99fc`) |
| `0x0b063a`–`0x0b3dff` | `0x100b063a`–`0x100b3dff` | `14,278` B | Trailing zero padding |

Other notable RAM/ROM regions: **BSS 1** `0x15000` (`0x1be0` B, holds `xcfg_cb` at `0x15210`, `func_cb` at `0x16988`, `sys_cb` at `0x169d4`), **BSS 2** `0x40000` (`0x5d94` B), **ROM** jump table pointed to by `tp = 0x84800`, **`XRES`** mapped at `0x11000000+`, **HiFi 4** memories at `0x40000000` (IRAM), `0x40020000` (DRAM), and `0x41000000` (SRAM).

### 3.3 BLE Dispatcher (`0x1002f14c`) and Security Finding

> [!WARNING]
> **Missing RX validation**: neither the GATT callback (`0x1003025a`), the receiver (`0x1002f296`), nor the dispatcher (`0x1002f14c`) checks the `0x55 0xAA` header, frame length, BSD checksum, or envelope checksum on incoming packets (error strings `0x100a4b40..0x100a4bbc` have no code references). Moreover, the dispatcher **does not enforce `(3, 3, *)` pairing authorization** before invoking handlers — explaining why reads and writes are accepted even before Play/Pause is pressed on the turntable.

Outgoing (`TX`) frames always compute both the BSD checksum (`0x1003964c`) and envelope checksum (`0x100395ea`), retrying on error `0x57` (50 ms).

### 3.4 Inter-Chip Communication and NVRAM

- **`BT OUT` over UART1** (`uart1_io_init`, `0x100298da`): binary protocol prefixed with **`0x99`** and a category byte:
  - Cat. `1`: events/status (`14` = OTA in progress, `15` = OTA OK, `17` = dynamic update of `sys_cb.soft_bt_out_ver`).
  - Cat. `2`: scanned / paired device (`addr` + `name`).
  - Cat. `3`: connected device (added to paired list).
  - Outgoing commands identified: `EMIT_BT_OUT_ON`, `EMIT_BT_OUT_OFF`, `EMIT_OPEN_SCAN`, `EMIT_CLOSE_SCAN`, `EMIT_AUTO_CONN`, `EMIT_OPEN_EAR`, `EMIT_CLOSE_EAR`.
- **RGB LEDs / MCU**: direct SPI1 control (`rgb_spi1_init`, `0x10041a52`, divider `25`) and internal event `EVT_RGB_MCU_UART_BLOCK_SEND` (`1941`). `rgb_fw_update_data_set` has **no cross-references** (unwired).
- **NVRAM (`cm_*`)**: Bluetrum flash store (`0x10049744`) holding up to **20 BLE client UUIDs** (`addr 1025`, 80 B), FOTA resume metadata (`addr 227/233/237`), `bass_tre_table`, `custom_eq`, and `compatible_switch`.
- **Reliability**: watchdog refreshed via register `0x68` (`0x0a000110`), reset-cause logging (`UART DET`, `WKO10S`, `WKUP`, `VUSB`, `WDT`, `SW`).

---

## 4. Xtensa HiFi 4 DSP Architecture

The 6 active `hifi4_iram*.bin` / `hifi4_sram*.bin` images total **`561,696` B** (**74.9%** of the `XRES` payload). They are **plaintext** (unencrypted, uncompressed). The 3 `hifi4_dram*.bin` entries are `0` bytes (inactive).

### 4.1 The 3 Overlays Loaded by `bsp_hifi4_init` (`0x10049d66`)

| `bsp_hifi4_init` Mode | Files | SRAM Size | SRAM Entry (`IRAM[0x294]`) | `.bss` (`IRAM[0x540]`) | Role |
|---|---|---|---|---|---|
| Standard (default) | `hifi4_iram.bin` + `hifi4_sram.bin` | `116,736` B | `0x41005540` | `0x410251c0` | Local sources (Bluetooth, Phono, Audio In) + residual SDK voice effects |
| `1` or `3` (**LC3 Dec**) | `hifi4_iram_lc3d.bin` + `hifi4_sram_lc3d.bin` | `264,576` B | `0x41010a40` | `0x410492b0` | **Cadence `xa_lc3`** decoder (`LC3_CODEC V1.1`) — Auracast RX / LE Audio RX |
| `2` (**LC3 Enc**) | `hifi4_iram_lc3e.bin` + `hifi4_sram_lc3e.bin` | `175,680` B | `0x41009870` | `0x410337a0` | **Cadence `xa_lc3`** encoder (`LC3_CODEC V1.1`, `VERIFY_DEVICEID`) — Auracast TX / LE Audio TX |

- The 3 `hifi4_iram*.bin` files (`1,568` B, linked at **`0x40000000`**) contain the standard Xtensa vector table (`WindowOverflow/Underflow 4/8/12`, level 2/3 interrupts, kernel/user exceptions) and differ in only **5 32-bit SRAM pointers** (`0x41000000`).
- **Code sharing**: roughly **77 KiB** shared across all 3 overlays (`std` + `lc3d` + `lc3e`), plus ~**31–32 KiB** shared between both LC3 overlays. The `lc3d - lc3e = 0x15b40` (`88,896` B) gap consists of `+28.6 KiB` tables and `+59.8 KiB` decoder-only code (consistent with PLC / IMDCT / synthesis).
- *Memory hypothesis*: `.bss` pointers reaching `0x41075ee0` suggest `512 KiB` of DSP SRAM.

### 4.2 Identified DSP Functions

- **Common core (all 3 overlays)**: `music_eq_drc_init`, `music_bass_treble_init`, **`msc_stereo_mbdrc_eq_set_param`** (3-band **LP/BP/HP** crossover), `eq_param_set_by_calcula` (dynamic biquad computation), digital volume `dap->vol_l` / `dap->vol_r`, **`alpha_beta_pink_generation` (= Sonic generator)**, plus residual voice modules (`mic_eq_drc_init`, `howling_control`, `MIC AGC` with `2.5 ms` mode).
- **Standard overlay only**: adds `mic_bass_treble_init`, `echo_v2`, `vcc` (pitch/formant), and a Q15 quarter-wave sine table (`std:0x1c330`).
- **Notable absences**: no `SBC`, `AAC`, `MP3`, `Opus`, `ANC`, `AEC`, `V3D`, `spatial`, or `binaural` strings in any of the 6 HiFi 4 images.

---

## 5. Audio Chain, EQ/DRC Profiles, and `XRES` Resources

### 5.1 Complete Inventory of the 180 `ENTR` Entries (`XRES`)

`xres.bin` (`755,712` B) holds an `ENTR` table (`\xc5\xce\xd4\xd2`) of **`180` entries** (`0x0000`–`0x169f`), followed by **`749,792` B** of contiguous data (`0x16a0`–`0xb877f`, **75 unique SHA-256 payloads**) and `128` B of trailing padding.

| Category | Total | Active | Stubs (`0` B) | Active Size | Share |
|---|---:|---:|---:|---:|---:|
| HiFi 4 DSP (`hifi4_*`) | 9 | 6 | 3 | `561,696` B | 74.91% |
| EN voice prompts (`en_*`) | 38 | 24 | 14 | `160,960` B | 21.47% |
| Generic prompts (`max_vol.wav`, etc.) | 9 | 1 | 8 | `12,864` B | 1.72% |
| Audio EQ (`eq_*.eq`) | 36 | 26 | 10 | `7,136` B | 0.95% |
| Audio DRC (`eq_*.drc`) | 22 | 22 | 0 | `2,816` B | 0.38% |
| ANC (`anc_*`, SDK leftovers) | 32 | 29 | 3 | `2,784` B | 0.37% |
| Config/algos (`res2.bin`, etc.) | 3 | 1 | 2 | `1,536` B | 0.20% |
| ZH voice prompts (`zh_*`) | 31 | 0 | 31 | `0` B | 0.00% |
| **Total** | **180** | **109** | **71** | **`749,792` B** | **100%** |

**`res2.bin` (`1,536` B)** is a nested `ENTR` table (entropy `2.40`) listing all 32 ANC entries with **`size = 0`** (`0x11000420`), confirming that ANC is disabled even though 29 residual `anc_*` files remain in the outer table.

### 5.2 Verified `.eq` and `.drc` Binary Formats

- **`Eq` v1 (46/46 valid CRC-16s, 263/263 exact biquads)**: magic `"Eq"`, version `1`, `fs_id` (`0`=44.1 kHz, `1`=48 kHz, `2`=8 kHz, `3`=16 kHz, `5`=384 kHz), `band_count` (`uint32 BE`), `pregain` Q9.23 (`uint32 LE`), biquads in **Q5.27** ordered **`(b0, b2, -a1, b1, -a2)`**, `pregain` in `0.01 dB`, 7 B/band descriptors (`tag` = `(idx<<3)|type`, `fc` Hz, `gain` `0.01 dB`, `Q` with bit 15 = `Q×10` scale used for `Q=12.0` on BT band 17), CRC-16/CCITT-FALSE LE.
  - Filter types: `1`=PEQ, `2`=Low Shelf, `3`=High Shelf, `4`=LP, `5`=HP, `6`=Notch.
- **Legacy `EQ` v0 (1 file: `eq_normal.eq`)**: 10 bands @ 44.1 kHz in Q9.23, extreme test curve (`125 Hz -18 dB`, `4 kHz +13.4 dB`), valid CRC-16 `0xeff9`.
- **`DR` v2 (24/24 valid CRC-16s, `128` B)**: magic `"DR"`, version `2`, `fs_id`, `4` points (`uint32 BE`), 5 IIR constants `alpha = round((1 - exp(-2.2/(t_s·fs))) × 2²³)` exact to **0 LSB** across all 24 files, 4 log2-amplitude Q8.23 segments (final slope toward `-96 dBFS`), timing `t0..t4` (ms/`0.01 ms`), constant byte `0x53 = 0x80` (exact meaning unknown), `(in, out)` curve in `0.01 dB`, CRC-16 LE.

### 5.3 Acoustic Tuning: Bluetooth vs Phono/LP

`music_set_eq_diff_mode` (`0x1002e490`) selects EQ tables based on `func_cb.sta` (`8` = Phono, table `0x100a99d4`; otherwise BT/other, table `0x100a99fc`).

#### Main Pre-EQs (17 bands @ 48 kHz)
| Parameter | `eq_bt_mode_eq.eq` (Bluetooth) | `eq_lp_phono_eq.eq` (Phono/LP) |
|---|---|---|
| Global pre-gain | **`+2.00 dB`** | **`-2.80 dB`** (**4.80 dB** gap) |
| High-pass (B1) | `55 Hz` (Q=0.75) | **`85 Hz`** (Q=0.70, stronger rumble filter) |
| Lows (60–100 Hz) | Boosts (`+2` / `+3` / `+5 dB`) | More restrained (`+1` / `+2` / `+1 dB`) |
| Mids / highs | Moderate dips (`-2` to `-3 dB`), `4.5 kHz +4 dB` boost | Stronger dips `2.8 kHz -3 dB` (Q=6), `3.5 kHz -5.5 dB`, `12.5 kHz -4 dB`; `5.8 kHz +4 dB` boost |
| Narrow notch | **`13 kHz -6.0 dB` (Q=12.0)** | Absent |

#### Post-EQ for the 5 Built-in Sound Styles (`44.1 kHz`, `0 dB` pre-gain)
| Style (BLE code) | Bluetooth | Phono/LP | Identical? |
|---|---|---|---|
| **Balanced** (`0x04`) | 7 flat bands (`0 dB`) | 8 flat bands (`0 dB`) | Functionally identical |
| **Bright** (`0x01`) | LS `200 Hz -4 dB`, HS `7 kHz +3 dB` | *(identical)* | **Yes** |
| **Clear** (`0x10`) | PEQ `1.2 kHz +5 dB` (Q=0.5) | *(identical)* | **Yes** |
| **Powerful** (`0x08`) | LS `200 Hz +4 dB`, PEQ `4 kHz -5 dB`, HS `6 kHz +3 dB` | *(identical)* | **Yes** |
| **Warm** (`0x02`) | LS `120 Hz +6 dB` (Q=1.2) | LS `120 Hz +4 dB` (Q=1.2) + **HP `30 Hz`** (Q=0.75) | **No** |

*(The 6th style, **`Custom` `0x80`**, is computed dynamically on the DSP via `eq_param_set_by_calcula`.)*

#### DRC Architecture
- **Symmetric 3-band Multi-Band DRC** (`eq_dac{l,r}_{lp,bp,hp}.drc` @ 48 kHz):
  - `lp`: ultra-fast limiter (`t0=0.01 ms`), knee `-23.6 dB`, ceiling **`-2.0 dB`**.
  - `bp`: ratio `1.80:1`, knee `-4.5 dB`, ceiling **`-2.0 dB`**.
  - `hp`: ratio `1.38:1`, knee `-18.0 dB`, ceiling **`-5.0 dB`**.
- **Post-source DRC** (`eq_dac_post_*.drc`, `t1=100 ms`): `bt` **`-1.5 dB`**, `aux` **`-3.0 dB`**, `bt1` **`-4.0 dB`**, `cj`/`cj1` **`-6.0 dB`** (*hypothesis: `cj` = 唱机, vinyl turntable*).
- **Anomaly**: `eq_bt_mic_16k.drc` is an exact copy of `eq_bt_mic_8k.drc` (`8 kHz`).

### 5.4 Audio Prompts (`.wav` and `.mp3`)

- **3 valid 16-bit PCM WAVs**: `max_vol.wav` (16 kHz mono, `0.400 s`), `en_max_vol.wav` (16 kHz stereo, `0.504 s`), `en_poweroff.wav` (8 kHz stereo, `0.516 s`).
- **12 plaintext MP3s** (MPEG-2 L3 16 kHz mono, except `en_process_on.mp3` MPEG-2.5 L3 8 kHz tagged ID3 `2023 / Blues`):
  - **Exact duplicate**: `en_bt_mode.mp3` == `en_pairing.mp3` (`20,352` B, `5.076 s`).
  - Coexisting `.mp3`/`.wav` for `max_vol` and `poweroff`; **3 TWS leftovers** (`en_tws_con*.mp3`).
- **10 `en_num_0..9.mp3`**: MPEG-2 L3 `22,050 Hz` `24 kbps` mono (LAME), **obfuscated by segmented XOR** (2 B key on `0x00..0x3f`, 4 B key on `0x40..0x264`, then key change). Full algorithm unknown; likely SDK leftovers.
- *Hardware observation*: a real TAV3000 plays **beeps only** (no voice prompts).

---

## 6. Runtime Logic and BLE Protocol

For wire-level frames, see [docs/protocol.md](protocol.md). This section summarizes cross-referenced findings from `xcod_plain.bin`, live state blocks, and the official mobile app.

### 6.1 GATT Transport and State Blocks A (`sys2`), B (`sys3`), C (`sys4`)

- Service `80727376-7380-8365-8665-658568737983`, single characteristic `80727376-7380-8365-8665-667669658073` (`read`, `write-without-response`, `write`, `notify`), **MTU 517**, **1 active BLE client**, no application-layer encryption.
- **`sys2` (`281` B)**: `eq_type = 1`, available styles `0x009f`, max volume `32`, volume/mute, 7-band EQ, bass/treble (`6` = 0 dB), sources `0x00050048` (`BLUETOOTH`, `AUDIO_IN`, `AURA`, `PHONO`), **17 active capability bits** (`0, 1, 2, 13, 15, 17, 28, 29, 32, 38, 47, 60, 61, 70, 71, 82, 83`), Auracast TX state (`sys2[250..255] = 13 00 01 00 01 00`).
- **`sys3` (`133` B)**: virtual keys ID `1`, playback mask `0x001c` (play/pause, prev, next), `NOT_FIRST_TIME = 2`, LE Audio state (`sys3[102..103]`, `1` = off / `2` = on), BT Out state (`sys3[122..123]`).
- **`sys4` (`145` B)**: all `0x00` between offsets `14` and `143`.
- **Notable absences**: no clock, general sleep timer, alarm, display/LED control, battery, or Wi-Fi. Notably, the dedicated 7-band EQ capability bit (bit `100`) is `0` even though 7-band EQ works.

### 6.2 Dispatcher `0x100a4af0`: The **92 Handlers** and Undocumented Commands

The firmware exposes **10 main entries** (8 active, **92 R/W handlers**). Beyond the commands documented in [protocol.md](protocol.md), the binary contains the following **undocumented** handlers:

- **EQ / Volume / Playback**: `(1, 1, 1)` style list, `(1, 2, 1)` max volume, `(1, 8, 2)` playback action list *(note: `read mute (1, 2, 4)` is absent from `xcod` — mute state comes from block A)*.
- **Capabilities / Access / Room**: `(3, 2, 4/5)` capabilities & channels, `(3, 3, 1/2/3/19/20/22/23)` status/error/room (`Living Room1..2`, etc.)/LE app/connect command.
- **Legacy Wi-Fi stub**: `(5, 1, 1/2)` returns hardcoded dummy IP **`"192.168.2.14"`** (repurposed in custom firmware `V57`, see [custom-firmware.md](custom-firmware.md)).
- **Sources / Sonic**: `(7, 1, 1)` source list, `(7, 4, 1/2)` Sonic type and timer lists.
- **Keys / Wake**: `(9, 1, 1)` virtual key list, `(9, 3, 17)` `wake_up_vai_app_set` (inactive stub still referenced by the official mobile app).
- **System / FOTA**: `(16, 1, 3)` model **`"TAFA5"`**, `(16, 1, 5)` serial **`0x004a3201`**, `(16, 1, 7)` battery, `(16, 1, 8)` OTA mode, `(16, 1, 17/18)`, `(16, 5, 1)` extended features.
- **Extended Auracast**: `(17, 3, 6)` TX mode list, `(17, 3, 8)` TX partylink, `(17, 3, 9/25/26)` TX stereo.

No dedicated factory mode, hardware calibration, or direct LED/RGB command appears in the dispatch table.

### 6.3 Key Subsystem Behaviors

- **Bass / treble lock**: `(2, 1, 4)` and `(2, 1, 5)` return hardcoded constant **`0x101b`** (`eq_type=1`, bits `0x01|0x02|0x08|0x10`): only **Balanced (`0x04`)** and **Custom (`0x80`)** allow bass and treble adjustment.
- **Sonic (real-time synthesis)**: `sonic_playback_ctrl_set (7, 4, 21)` drives `mic_effect_abp_set_type` → `0x1003c5f8` → DSP primitives `0xe0f70` / `0xe07f4` (**no audio files in `XRES`**). Timer codes `1/2/4/16/64/256` map to **`300 / 600 / 900 / 1800 / 3600 / 5400` s** (`0x16ac4`). Initial volumes observed live: `15 / 10 / 20` (UI range `0..100` in the official app).
- **Auracast TX / RX**:
  - **Hardcoded default TX password** (`0x100368f0`): **`"cgmy2025"`**. (Live, an empty password is returned as 8 zero bytes.)
  - Starting TX takes **> 3 s** and the turntable drops a `stop` received during that window (guards: `12 s` in Stevie Control, `15 s` in the official app).
  - Switching to `AURA`: ACK in ~90 ms, but state update delayed up to ~3.7 s with spontaneous `(17, 3, 36)` scans emitted while `AURA` is active.
- **BT Out & LE Audio**: `disconnect (1, 12, 21)` and `unpair (1, 12, 22)` remain *unverified live*; RC key `BT_OUT (37)` is acknowledged with no observed state change. Writing **LE Audio `(7, 3, 17)`** timed out on BlueZ (`5,006 ms`) during live testing.
- **Access / pairing `(3, 3, 8)`**: stores up to **20 client UUIDs** in NVRAM (`addr 1025`).

---

## 7. FOTA Update Mechanism

> [!WARNING]
> BLE OTA transfer is a sensitive operation: an interruption or error can permanently brick the turntable. *(Full transfers to custom firmwares `V56` and `V57` have been validated on a test TAV3000 — see [custom-firmware.md](custom-firmware.md).)*

### 7.1 Server Discovery (`prod.tpvdevices.com`)

1. `POST /register`: sends `deviceid` (BLE MAC), `devicetype="BT_SPEAKER"`, `modelname="TAV3000"`, `chipsetvendor="RSR"`, `chipsetsolution="JL7012C6"`, `fwversion`.
2. `POST /signon`: returns a Bearer token (`expiresIn`).
3. `POST /latestfirmware`: returns `415` when up to date, otherwise download URL, `firmwarehash` (MD5), `fwversion`, `forceupgrade`.

### 7.2 BLE Transfer and Firmware Flashing (`func_philips_ota`)

```mermaid
stateDiagram-v2
    [*] --> GET_SIZE: (16,1,4) -> 489 B
    GET_SIZE --> GET_RBV: (16,1,6) resume offset
    GET_RBV --> GET_VER: (16,1,9) if rbv != 0
    GET_RBV --> SET_VER: (16,1,25) if rbv == 0
    GET_VER --> START: (16,2,17) same version
    GET_VER --> SET_RBV: (16,1,22) reset offset=0
    SET_RBV --> SET_VER: (16,1,25)
    SET_VER --> START: (16,2,17)
    START --> TRANSFERRING: windows (16,2,97/98) + blocks (16,2,18)
    TRANSFERRING --> REBOOT: notif (16,2,35) code=1
    REBOOT --> [*]
```

- **Block size**: **`489` bytes (`0x1e9`)** advertised by `(16, 1, 4)` (512 B GATT limit).
- **First packet `(16, 2, 18)`**: saves `total_len` (`addr 233`), `crc_value` (`addr 237`), and remote version (`addr 227`) in NVRAM, then feeds Bluetrum's **`ota_pack_*`** engine (staging + unpacking while preserving MAC address and drivers — *not* a simple XIP A/B ping-pong).
- **Resume**: `(16, 1, 22)` (`setDeviceRBV`) is encoded **big-endian** by the official app whereas `(16, 1, 6)` (`getDeviceRBVRes`) is **little-endian**; on firmware `0.0.55`, `(16, 1, 22)` ignores the sent offset and resets resume position to `0`.
- **Unused command**: `(16, 2, 19)` (`fw_update_complete`) is never called; the flow waits directly for notification `(16, 2, 35)`.
- **Secondary updates**: the `BT OUT` UART1 parser handles OTA statuses `14` (in progress) and `15` (OK); on the RGB MCU side, `rgb_fw_update_data_set` has no xrefs.

---

## 8. Analysis Limits and Unobservable Areas

| Area | Status | Detail |
|---|---|---|
| **Bluetrum BootROM** (`0x800a0`, `0x84000`–`0x84080`) | Absent | Mask ROM in silicon, not present in the `.bin` file |
| **Generation of seeds `0x171d1714` and `0x79d5c85d`** | Unknown | Not stored verbatim in `boot-code.bin`; internal ROM/packer mechanism |
| **Minor header fields** | Unknown | 12 bytes `fot+0x18..0x23`, 8 bytes `fot+0x38..0x3f`, string `"000048"`, field `w1=0`, unused CRC table tail |
| **Full Xtensa HiFi 4 disassembly** | Limited | No local Xtensa plugin in `rizin`/`objdump` (structure, strings, vectors, constants, and sharing confirmed without exhaustive disassembly) |
| **MBDRC crossover frequencies (`lp`/`bp`/`hp`)** | Unknown | Not stored in `.drc` files; defined in compiled code |
| **`.drc` byte `0x53 = 0x80` and `t0..t4` labels** | Hypothesis | Mathematical formula proven to 0 LSB; UI labels inferred |
| **Full decryption of `en_num_0..9.mp3`** | Partial | MPEG-2 L3 22.05 kHz 24 kbps LAME proven on `0x40..0x264`; key-change algorithm not reversed |
| **`fs_id` gap post-EQ (44.1 kHz) vs pre-EQ (48 kHz)** | Hypothesis | Runtime biquad recalculation or default export setting |
| **15-minute auto-standby timeout** | Unknown | Observed on real hardware, no direct `900` s constant in traced `sys_cb.sleep_time`/`pwroff_time` init (possibly in `xcfg_cb` or external MCU `7rgbmcu.bin`) |
| **Contents of MCU `7rgbmcu.bin` & `BT OUT` chip** | Out of file | Absent from `Philips_TAV3000_V55_20261123.bin`; only the BT895x side of the interface is visible |
| **Real FOTA, `BT Out` disconnect/unpair, LE Audio write** | Partial | FOTA validated to `V56`/`V57` on a test turntable; `BT Out` disconnect/unpair and LE Audio write remain unverified (or timed out during live testing) |
