# TAV3000 Bluetooth control protocol

[Français](protocol.fr.md)

Interoperability notes for the Philips TAV3000 "The Stevie" turntable, written for Stevie Control. They are unofficial: Philips and TP Vision neither publish nor endorse them.

The facts below come from observing one turntable (firmware 0.0.55) and from studying how the official mobile app talks to it. They are described in our own words; no vendor code is included. Items marked *unverified* have not been confirmed on a turntable.

Numbers are decimal unless they start with `0x`. A command is written `(main, sub, cmd)`.

## 1. Connection

The turntable is controlled over Bluetooth Low Energy (GATT) only. It advertises as `The Stevie-LE` or `Philips TAV3000-LE`.

| Role | UUID |
|------|------|
| Service | `80727376-7380-8365-8665-658568737983` |
| Characteristic (write and notify) | `80727376-7380-8365-8665-667669658073` |
| Notification descriptor (standard CCCD) | `00002902-0000-1000-8000-00805f9b34fb` |

1. Connect, discover services, and let the system negotiate the MTU (517 observed, so each reply fits in one notification).
2. Enable notifications on the characteristic.
3. Send the access request (section 3).
4. Read the state blocks (section 4).

The control protocol adds no encryption or authentication of its own.

## 2. Frames

Commands and notifications use the same envelope:

| Offset | Size | Content |
|--------|------|---------|
| 0 | 2 | `0x55 0xAA` |
| 2 | 2 | payload length *N*, little-endian |
| 4 | *N* | payload |
| 4+*N* | 1 | checksum: the value that makes the sum of bytes 2 to the end equal 0 modulo 256 |

The payload starts with eight bytes:

| Payload byte | Content |
|--------------|---------|
| 0, 1, 2 | `main`, `sub`, `cmd` |
| 3, 4 | code, low byte then high byte |
| 5, 6 | data, low byte then high byte |
| 7 | BSD checksum (8-bit rotate right, then add) of bytes 0 to 6 |

Some commands add extension bytes after byte 7. Only the envelope checksum covers them.

`cmd` ranges: `0x01`–`0x0F` read, `0x11`–`0x1F` write, `0x2x` spontaneous notification, `0x5x` reply to a read, `0x6x` reply to a write. A few replies use `0x3x`.

In this document, `n[i]` is byte *i* of the whole notification, envelope included: the code starts at `n[7]` and the data at `n[9]`.

## 3. Access and pairing

| Action | Command | Parameters |
|--------|---------|------------|
| Request access | `(3, 3, 8)` | CRC32 of a stable client identifier, 32 bits little-endian |
| Ask for confirmation | `(3, 3, 5)` | zeros |
| Cancel | `(3, 3, 21)` | code `4` |

The reply `(3, 3, 88)` contains `2` in `n[7]` when somebody must press a button on the turntable, and another value when the client is already allowed. The confirmation arrives as `(3, 3, 37)` or `(3, 3, 85)` with `n[7] = 1`. A client should keep the same identifier so that the turntable recognises it next time.

On the turntable tested, reads and a volume write were accepted even before confirmation.

## 4. State blocks

| Block | Command | Reply | Size observed |
|-------|---------|-------|---------------|
| A | `(16, 3, 2)` | `(16, 3, 82)` | 281 bytes |
| B | `(16, 3, 3)` | `(16, 3, 83)` | 133 bytes |
| C | `(16, 3, 4)` | `(16, 3, 84)` | 145 bytes |

Each request has data `4` and the extension `00 00 FF FF FF FF`.

Useful offsets in the block A notification:

| Offset | Content |
|--------|---------|
| 18–19 | available sound styles |
| 20–23 | 7-band equalizer, one 4-bit value per band |
| 24–25 | current sound style |
| 26–27 / 28–29 | maximum volume / current volume |
| 30–31 | mute (`1` muted, `2` not muted) |
| 40–41 / 42–43 | bass / treble |
| 94–97 | feature bits 0 to 31 |
| 100–103 | source list and current source, lower 16 bits |
| 104–113 | feature bits 32 to 111 |
| 114–117 | source list and current source, upper 16 bits |
| 250–255 | Auracast transmission state |

In block B, bytes 102–103 hold the LE Audio state and bytes 122–123 the BT Out state (`1` off, `2` on).

Feature bits set on the turntable tested:

| Bit | Feature | Bit | Feature |
|-----|---------|-----|---------|
| 0 | volume | 32 | Auracast |
| 1 | equalizer | 38 | LE Audio |
| 2 | bass and treble | 47 | additional state data |
| 13 | source selection | 60, 61 | public and private Auracast transmission |
| 15 | additional configuration data | 70 | Sonic |
| 17 | playback control | 71 | BT Out |
| 28 | remote control keys | 82 | equalizer reset |
| 29 | wake up | 83 | bass and treble locked by some sound styles |

It does not report a clock, a general sleep timer or display settings.

## 5. Sound

| Action | Command | Parameters | Reply / notification |
|--------|---------|------------|----------------------|
| Read volume | `(1, 2, 2)` | none | `(1, 2, 50)` / `(1, 2, 34)`, level in `n[9]` |
| Set volume | `(1, 2, 18)` | data = 0–32 | `(1, 2, 98)` / `(1, 2, 34)` |
| Step volume | `(1, 2, 19)` | code: `1` up, `2` down | `(1, 2, 99)` |
| Set mute | `(1, 2, 20)` | code: `1` mute, `2` unmute | `(1, 2, 100)` / `(1, 2, 36)` |
| Read sound style | `(1, 1, 3)` | none | `(1, 1, 83)` / `(1, 1, 35)` |
| Set sound style | `(1, 1, 19)` | code = style | `(1, 1, 99)` |
| Read 7 bands | `(1, 1, 2)` | code: `1` bands 1–4, `2` bands 5–7 | `(1, 1, 82)` |
| Set 7 bands | `(1, 1, 18)` | same code, 4-bit values in the data | `(1, 1, 98)` |
| Reset equalizer | `(1, 1, 20)` | code `0x80` | `(1, 1, 100)` |
| Read bass / treble | `(2, 1, 1)` / `(2, 1, 2)` | none | `(2, 1, 81)` / `(2, 1, 82)` |
| Set bass / treble | `(2, 1, 17)` / `(2, 1, 18)` | data = level | `(2, 1, 97)` / `(2, 1, 98)` |
| Styles that lock bass / treble | `(2, 1, 4)` / `(2, 1, 5)` | none | `(2, 1, 84)` / `(2, 1, 85)` |
| Reset bass and treble | `(2, 1, 19)` | code: `1` bass, `2` treble | `(2, 1, 99)` |

There is no dedicated read-mute command; mute state is read from state block A (offsets 30–31).

Sound styles: `0x01` bright, `0x02` warm, `0x04` balanced, `0x08` powerful, `0x10` clear, `0x80` custom. The TAV3000 uses equalizer type 1, sent in the upper four bits of the high code byte (`0x10`).

Band, bass and treble levels go from 1 to 11 with 6 as the centre, which stands for −5 to +5 dB. Bass and treble can be changed only with the balanced and custom styles.

## 6. Source, playback and LE Audio

| Action | Command | Parameters | Reply / notification |
|--------|---------|------------|----------------------|
| Read source | `(7, 1, 2)` | none | `(7, 1, 82)` |
| Set source | `(7, 1, 18)` | source, 32 bits little-endian across code and data | ACK `(7, 1, 98)` (received, not yet applied), state `(7, 1, 34)` / `(7, 1, 82)`, error `(7, 1, 66)` |
| Read playback state | `(1, 8, 1)` | none | `(1, 8, 81)` / `(1, 8, 33)`, code `1` = playing |
| Playback key | `(1, 8, 17)` | code: `16` play/pause, `8` previous, `4` next | `(1, 8, 97)` |
| Read LE Audio | `(7, 3, 1)` | none | `(7, 3, 81)`, code: `1` off, `2` on |
| Set LE Audio | `(7, 3, 17)` | code: `1` off, `2` on | ACK `(7, 3, 97)` (received, not yet applied), state `(7, 3, 33)` / `(7, 3, 81)` |

Sources: Bluetooth `0x00000008`, Audio In `0x00000040`, Auracast `0x00018000`, phono `0x00048000`. The list of available sources uses `0x10000` for Auracast and `0x40000` for phono, without the `0x8000` bit.

## 7. Sonic

| Action | Command | Parameters |
|--------|---------|------------|
| Read timer / playback | `(7, 4, 3)` / `(7, 4, 5)` | data = soundscape |
| Read volume | `(7, 4, 4)` | code = soundscape |
| Set timer | `(7, 4, 19)` | code = timer, data = soundscape |
| Set volume | `(7, 4, 20)` | code = soundscape, data = level |
| Start or stop | `(7, 4, 21)` | code: `1` stop, `2` play; data = soundscape |

Soundscapes: `1` relaxation (alpha), `2` focus (beta), `4` masking (pink noise). Timer codes: `1`, `2`, `4` for 5, 10, 15 minutes (relaxation and focus); `16`, `64`, `256` for 30 minutes, 1 hour, 1 h 30 min (masking).

## 8. Auracast

Transmission:

| Action | Command | Parameters |
|--------|---------|------------|
| Read state / password | `(17, 3, 7)` / `(17, 3, 11)` | none |
| Set privacy | `(17, 3, 23)` | code: `1` public, `2` private |
| Start or stop | `(17, 3, 24)` | high code byte: `1` start, `2` stop (reply/ACK `(17, 3, 104)`) |
| Set password | `(17, 3, 27)` | code `2`, data = length + 1, extension `00 00 length password` (4 to 16 bytes, UTF-8) |

The turntable takes more than 3 seconds to start transmitting, and loses a stop command received in the meantime. A client must check the state and send the stop again if needed.

Reception:

| Action | Command | Reply / notification |
|--------|---------|----------------------|
| Current broadcast | `(17, 3, 1)` | `(17, 3, 81)` / `(17, 3, 33)`, code `4` = active |
| List of broadcasts | `(17, 3, 2)` | `(17, 3, 82)` / `(17, 3, 34)` |
| Program info | `(17, 3, 5)` | `(17, 3, 85)` / `(17, 3, 37)` |
| Scan | `(17, 3, 20)` | `(17, 3, 100)` / `(17, 3, 36)`: `1` error, `2` scanning, `4` nothing found, `8` found |
| Join | `(17, 3, 19)` | `(17, 3, 99)` / `(17, 3, 35)`: `1` wrong password, `2` not selected, `4` joined, `8` password needed |

The extension of the join command is `00 00`, the broadcast index, the length of the name and the name, followed by the length of the password and the password if there is one.

## 9. Bluetooth output (BT Out)

| Action | Command | Parameters |
|--------|---------|------------|
| Read state | `(1, 12, 1)` | none |
| List paired devices | `(1, 12, 2)` | data `6` |
| Search for devices | `(1, 12, 3)` | data `6` |
| Read connection state | `(1, 12, 4)` | none |
| Turn on or off | `(1, 12, 17)` | code: `1` off, `2` on |
| Connect / disconnect / forget | `(1, 12, 20)` / `(1, 12, 21)` / `(1, 12, 22)` | data `6`, extension `00 00` then the 6-byte address (*disconnect and forget unverified*) |

## 10. Remote control keys

`(9, 2, 17)` with `1` in the low code byte, the key in the high code byte, `1` (short press) or `2` (long press) in the low data byte, and the duration in the high data byte (`0` for a short press, at least `2` for a long press). Reply: `(9, 2, 97)`.

| Key | Code | Key | Code |
|-----|------|-----|------|
| Power | 10 | Mute | 38 |
| Bluetooth | 18 | Volume + | 39 |
| Auracast | 20 | Volume − | 40 |
| Audio In | 22 | Play/Pause | 87 |
| Phono | 29 | Next | 88 |
| BT Out | 37 | Previous | 89 |
| | | Sound style | 128 |

## 11. Firmware

Reading versions changes nothing: `(16, 1, 1)` with code `16` and data `6` returns the detailed versions as text from `n[14]`; with code `1` it returns the short version, six digits without dots.

**The transfer below has only been tested against a simulator, never on a real turntable.** A failed transfer could make the turntable permanently unusable. The official Philips app is the safer choice. Never send these commands from an automated test.

The transfer uses `(16, 1, 4)` for the block size, `(16, 1, 6)` / `(16, 1, 22)` for the resume position, `(16, 1, 9)` / `(16, 1, 25)` for the version being transferred, `(16, 2, 17)` to start, `(16, 2, 18)` for each block with its CRC32, and the notification `(16, 2, 35)` at the end (code `1` = success, followed by a restart).

On firmware 0.0.55, `(16, 1, 22)` ignores the offset sent and resets the resume position to `0`.

In the single image examined, bytes 4–7 hold the CRC32 of bytes 8 to the end and bytes 8–11 the file size, both little-endian.

## 12. Custom firmware extensions (`≥ 00.00.57`)

The custom firmware built with `scripts/patch_firmware.py` (see [custom-firmware.md](custom-firmware.md)) repurposes the unused Wi-Fi stub handler `(5, 1, 2)` to control the built-in speaker amplifier directly without modifying the official mobile app's commands.

| Action | Command | `code_l` (`n[7]`) | Reply |
|--------|---------|-------------------|-------|
| Query status (read-only) | `(5, 1, 2)` | `0` | `(5, 1, 0x52)` |
| Turn built-in speakers ON (guarded by 3.5 mm jack) | `(5, 1, 2)` | `1` | `(5, 1, 0x52)` |
| Turn built-in speakers OFF (mute amplifier; RCA and headphones unaffected) | `(5, 1, 2)` | `2` | `(5, 1, 0x52)` |

The reply uses the standard 13-byte frame (`n[2] = 8`), echoes `code_l` in `n[7]`, and returns a bitfield in `data_l` (`n[9]`):

| Bit | Meaning |
|-----|---------|
| `0x01` (bit 0) | 3.5 mm headphone jack is inserted (built-in speakers are forced off by hardware guard) |
| `0x02` (bit 1) | `ON` was applied (unmute written; always `0` when headphones are plugged in) |
| `0x04` (bit 2) | `OFF` was applied (mute written) |

The mute command is **non-sticky**: waking from standby or switching audio source can re-enable the built-in speakers in firmware. Clients such as Stevie Control implement optional *Keep them muted* behavior by re-sending `OFF` after those events.

### Empirical Bluetooth playback notes

- Tested on a real TAV3000 (firmware `0.0.57`) while music played over Bluetooth: `(1, 8, 1)` returned `(1, 8, 81)` with `PAUSED/STOPPED` and zero spontaneous `(1, 8, 33)` notifications occurred over 6 seconds. The turntable's main MCU does **not** report live A2DP/AVRCP play/pause state from a phone (though `(1, 8, 17)` key presses still work via passthrough).
- No AVRCP track metadata (title, artist, album) command exists in the firmware dispatcher, and the secondary Bluetooth chip does not forward track metadata over BLE.
