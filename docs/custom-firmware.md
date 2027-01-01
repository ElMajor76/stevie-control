# Philips TAV3000 Custom Firmwares (`V56` & `V57`)

[Français](custom-firmware.fr.md)

This guide documents the custom firmwares developed for the Philips TAV3000 (“The Stevie”) turntable, the hardware findings behind them, and how to reproduce them locally from your own official `V55` firmware image using [`scripts/patch_firmware.py`](../scripts/patch_firmware.py).

> [!CAUTION]
> **Flashing custom firmware can permanently brick your turntable if interrupted or misapplied.** No proprietary firmware binary is included in this repository. Only flash a turntable you accept risking, and keep the original official `V55` image ready for rollback. This project is independent and is neither made, approved nor supported by Philips or TP Vision.

---

## 1. Verified Hardware & Firmware Findings

The following facts were confirmed from static analysis of `V55` (`0.0.55`) and live hardware tests on a real TAV3000:

- **No Wi-Fi chip**: handler group `MAIN 5` (`0x1002eee8` / `0x1002efc4`) is a dead SDK stub returning hardcoded dummy IP `"192.168.2.14"`.
- **No voice prompts**: the TAV3000 plays **beeps only** (the `en_*.mp3`/`.wav` assets in `XRES` are unused).
- **Secondary BT & BT Out chips**: `BT: 0.0.55` and `BT OUT: 0.0.36` live outside the main `XCOD` image. In live Bluetooth playback testing, `(1, 8, 1)` returned `PAUSED/STOPPED` with zero `(1, 8, 33)` notifications, and no AVRCP track metadata (title/artist/album) reaches BLE.
- **RCA output & volume**: passive 2-pin RCA output (no insertion-detect GPIO) follows the main volume control.
- **Amplifier & headphone GPIOs**:
  - `0x600` (SET) / `0x604` (CLR) bit 13 (`0x2000`) = `AMP_MUTE` / `AMP_UNMUTE` — shared GPIOA registers with **53 write sites** across `XCOD`.
  - `0x648` bit 8 (`0x100`) = 3.5 mm headphone jack detection (`1` = unplugged, `0` = headphones inserted).
  - `0x680` / `0x684` bit 9 (`0x200`) = `EARPHONE_UNMUTE` / `EARPHONE_MUTE` (separate from the built-in speakers).
- **Command `(9, 3, 17)` is occupied**: it is used by the official mobile app (`wake_up_vai_app_set`), so it was rejected for custom commands.
- **Official image `XRES` CRC**: region-table entry 1 (`0xbe66`) covers the 1,476 `XRES` data blocks **plus** block #1476 (512 zero bytes). Repacking `XRES` is bit-exact and fully verified.

---

## 2. Custom Firmware `V56` — BLE Wake from Standby

Stock `V55` disables BLE advertising when entering standby, making the turntable unreachable from a phone or PC until someone presses a physical button.

`V56` applies **3 minimal RV32IC patches** to keep BLE advertising active during standby while keeping the turntable in low-power idle until a control command wakes it (plus short version `"000055" → "000056"`):

| Address | Stock (`V55`) | Patched (`V56`) | Effect |
|---|---|---|---|
| `0x1002c974` | `75 45` (`c.li a0, 29`) | `79 45` (`c.li a0, 30`) | Keep BLE advertising enabled when entering `func_idle` |
| `0x10030294` | `63 05 f7 00` (`beq a4, a5, skip`) | `13 00 00 00` (`nop`) | Do not skip advertising updates in standby |
| `0x1002f302` | `dd 67` (`c.lui a5, 0x17`) | `82 80` (`ret`) | Connecting via BLE does not wake the turntable until a command is sent |
| `0x100a7378` | `"000055\0"` | `"000056\0"` | Update short version reported by `(16, 1, 1)` |

**Reference output hashes** (when built from stock `V55` SHA-256 `07ab1e43…f9b`):
- Size: `1,504,278` bytes
- MD5: `220264bf6505f4a5e10b90505e42bd53`
- SHA-256: `79b848521a64b0246df590130de18d0bec7251a8c30b1728a33a433ede8c3d1a`

**Hardware validation**: flashed via BLE FOTA, version `00.00.56` reported, remains discoverable in standby, wakes on command (e.g. `POWER` / source switch), and stays reachable after unplugging and re-plugging mains power.

---

## 3. Custom Firmware `V57` — All-in-One (`V56` + Phono Audio + Built-in Speakers)

`V57` builds on `V56` and adds two features:

### 3.1 Phono / Vinyl Level Alignment & DRC (`XRES`)

Stock `V55` attenuates Phono input well below Bluetooth (`-2.80 dB` pre-gain vs `+2.00 dB`, plus a `-6.0 dB` post-DRC ceiling vs `-1.5 dB` for Bluetooth):

| `XRES` Resource | Offset | Stock (`V55`) | Patched (`V57`) | Internal CRC-16 |
|---|---:|---|---|---|
| `eq_lp_phono_eq.eq` | `0x2e2a0` | pre-gain `0x005cba51` (`-2.80 dB`, `-280`) | pre-gain `0x00800000` (`0.00 dB`, `0`; 17 biquads intact) | `0x7d95 → 0xfc09` |
| `eq_dac_post_cj.drc` | `0x2e1a0` | `-6.00 dB` ceiling | copied from `eq_dac_post_aux.drc` (`-3.00 dB`) | `0xf08a → 0x68ba` |
| `eq_dac_post_cj1.drc` | `0x2e220` | `-6.00 dB` ceiling | copied from `eq_dac_post_aux.drc` (`-3.00 dB`) | `0xf08a → 0x68ba` |

> [!NOTE]
> At `0.00 dB` pre-gain, the cumulative peak of the 17-biquad Phono EQ reaches `0.000 dBFS` (zero headroom above the filter cascade, protected by the `-3.0 dB` DRC limiter).

### 3.2 Non-Sticky Built-in Speakers Switch (`(5, 1, 2)`)

Because `0x600`/`0x604` are shared GPIOA registers with **53 write sites** (SPI, UART, LEDs, etc.), hooking all `AMP_UNMUTE` calls to enforce a “sticky OFF” carries an unacceptable risk of corrupting unrelated hardware with only static verification available.

Instead, `V57` uses a **minimal, non-sticky, on-demand** switch written **in place** inside the dead `(5, 1, 2)` Wi-Fi stub (`0x1002eeec..0x1002ef9f`, 134 bytes RV32IC assembled from [`scripts/spk_handler.s`](../scripts/spk_handler.s) + 23 `c.nop` instructions = 180 bytes):

- **Zero code cave, zero BSS variable, untouched dispatch table.**
- **Stock prologue (`0x1002eee8..0x1002eeeb`) and stock 13-byte checksum/return tail (`0x1002efa0..0x1002efc3`) kept 100% intact.**
- **Action in `code_l` (`frame[7]`)**:
  - `0` → **STATUS** (no GPIO write).
  - `1` → **ON** (`AMP_UNMUTE` `0x604` bit 13, **only** if `0x648` bit 8 indicates no headphones plugged in).
  - `2` → **OFF** (`AMP_MUTE` `0x600` bit 13; RCA and headphones unaffected).
- **13-byte reply `(5, 1, 0x52)`** with bitfield in `data_l` (`frame[9]`): `0x01` = 3.5 mm jack inserted, `0x02` = `ON` applied, `0x04` = `OFF` applied.
- **“Keep them muted” lives in software**: Stevie Control `1.0.6+` hides the section on firmware `< 00.00.57` and optionally re-sends `OFF` after waking from standby or switching source — zero persistent risk in the firmware itself.

Short version string at `0x100a7378` is updated to `"000057\0"` (`BT: 0.0.55` for the secondary chip stays unchanged).

**Reference output hashes** (when built from stock `V55` SHA-256 `07ab1e43…f9b`):
- Size: `1,504,278` bytes
- MD5: `df51fa2aa04df27143c25b3598b57e7d`
- SHA-256: `8d01026f27ad89e31f95393bbe7d9263a52a00a85849f27ed0598b620dca743b`

**Real-hardware validation** (all confirmed on a test TAV3000):
- Reports `FW (FOTA): 00.00.57` (`BT: 0.0.55` intact).
- `(5, 1, 2)` `status` → `0b000`; `off` → `0b100` (built-in speakers audibly muted); `on` → `0b010` (speakers audibly restored).
- With 3.5 mm headphones plugged in: `status` → `0b001` (`jack_inserted=True`); `on` → `0b001` (`on_applied=False`, unmute blocked by hardware guard).

---

## 4. Building Locally with `scripts/patch_firmware.py`

Obtain your own official `V55` firmware image (`Philips_TAV3000_V55_20261123.bin`, SHA-256 `07ab1e43fc6c4be804295646e9c8757292267bf091ba49bcec7feb95b4dadf9b`). The script verifies the input hash before doing anything.

```bash
# 1. Verify lossless round-trip (0 patches -> byte-exact match with V55)
python3 scripts/patch_firmware.py --roundtrip-test --orig Philips_TAV3000_V55_20261123.bin

# 2. Build V56 (BLE wake from standby)
python3 scripts/patch_firmware.py --build-v56 \
  --orig Philips_TAV3000_V55_20261123.bin \
  --out Philips_TAV3000_V56_custom.bin

# 3. Build V57 (all-in-one; requires riscv64-linux-gnu-as, or add --use-prebuilt-handler)
python3 scripts/patch_firmware.py --build-v57 \
  --orig Philips_TAV3000_V55_20261123.bin \
  --out Philips_TAV3000_V57_custom.bin

# 4. Independently verify container CRCs and strict diff boundaries
python3 scripts/patch_firmware.py --verify Philips_TAV3000_V57_custom.bin \
  --orig Philips_TAV3000_V55_20261123.bin
```

To flash, open **Stevie Control** → **Turntable** → **Firmware update** → select your generated `.bin` file, and wait until the turntable reboots without interrupting power or Bluetooth.

### Using the Built-in Speakers Control (`V57+`)

- **GUI (Linux & Windows)**: open **Turntable** → **Built-in speakers** (automatically hidden on older/official firmware).
- **CLI**:

```bash
stevie-ctl speakers status   # reads 3.5 mm jack state (exit code 4 if firmware < 00.00.57)
stevie-ctl speakers off      # mutes built-in speakers (RCA & headphones keep playing)
stevie-ctl speakers on       # unmutes built-in speakers (blocked if headphones are plugged in)
```

### Rolling Back

Keep your original `Philips_TAV3000_V55_20261123.bin` (or `V56`). Flashing it back via **Stevie Control** restores the stock firmware completely.
