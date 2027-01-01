#!/usr/bin/env python3
"""Reproducible patcher and verifier for Philips TAV3000 custom firmwares (V56 / V57).

No proprietary firmware binary is included in this repository. Provide your own
official Philips_TAV3000_V55_20261123.bin image (verified by SHA-256).

Usage:
    python3 scripts/patch_firmware.py --roundtrip-test --orig <v55.bin>
    python3 scripts/patch_firmware.py --build-v56 --orig <v55.bin> --out <v56.bin>
    python3 scripts/patch_firmware.py --build-v57 --orig <v55.bin> --out <v57.bin>
    python3 scripts/patch_firmware.py --verify <patched.bin> --orig <v55.bin>
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
from philips_stevie.fota import (  # noqa: E402
    infer_version_from_filename,
    validate_firmware_image,
)

# Container constants (Bluetrum BT895x zklx image)
ENVELOPE_SIZE = 0x16
FOT_SIZE = 0x200
XCOD_BASE_VADDR = 0x10000000
BLOCK_SIZE = 512

FOT_MAGIC = b"FOT\x00"
CHIP_ID = b"QUEN\x01\x00\x00\x00"
XCOD_MAGIC = b"\xd8\xc3\xcf\xc4"
XRES_MAGIC = b"\xd8\xd2\xc5\xd3"
DOWN_MAGIC = b"\xc4\xcf\xd7\xce"
INFO_MAGIC = b"INFO"

BOOT_SEED = 0x474D564C
XAPP_SEED = 0x50504158
CODEKEY_DUP = 0x728B728B
XCOD_STAGE2_SEED = 0x79D5C85D

EXPECTED_V55_SIZE = 0x0016F416
EXPECTED_V55_MD5 = "790870a6bf8abe8181daf8fbdc47650c"
EXPECTED_V55_SHA256 = "07ab1e43fc6c4be804295646e9c8757292267bf091ba49bcec7feb95b4dadf9b"

_B3_DELTA = (0x00, 0x01, 0x03, 0x06, 0x0C, 0x18, 0x31, 0x62)
_B3_XOR = tuple(int(f"{val:08b}"[::-1], 2) for val in reversed(_B3_DELTA))

# Precomputed CRC-16/CCITT-FALSE lookup table
_CRC16_TBL: list[int] = []
for _b in range(256):
    _c = _b << 8
    for _ in range(8):
        _c = ((_c << 1) ^ 0x1021 if _c & 0x8000 else _c << 1) & 0xFFFF
    _CRC16_TBL.append(_c)

# Patch sets (verified on hardware)
XCOD_PATCHES_V56: list[tuple[int, bytes, bytes, str]] = [
    (0x1002C974, bytes.fromhex("7545"), bytes.fromhex("7945"), "keep BLE adv enabled in func_idle"),
    (0x10030294, bytes.fromhex("6305f700"), bytes.fromhex("13000000"), "do not skip BLE adv update in standby"),
    (0x1002F302, bytes.fromhex("dd67"), bytes.fromhex("8280"), "do not wake on bare BLE connect"),
    (0x100A7378, b"000055\x00", b"000056\x00", "short version 000055 -> 000056"),
]

XCOD_PATCHES_V57: list[tuple[int, bytes, bytes, str]] = [
    *XCOD_PATCHES_V56[:3],
    (0x100A7378, b"000055\x00", b"000057\x00", "short version 000055 -> 000057"),
]

# In-place (5,1,2) speaker switch window (prologue and checksum/return tail untouched)
HANDLER_VADDR = 0x1002EEEC
HANDLER_ROOM = 0x1002EFA0 - 0x1002EEEC  # 180 bytes
PROLOGUE_KEEP = bytes.fromhex("e702a207")
TAIL_KEEP = bytes.fromhex(
    "9d4513054400efa0606aa305a400a94513052400efa060632306a400210135456700a20b"
)
CNOP = b"\x01\x00"

# Verified assembled output of scripts/spk_handler.s (RV32IC, 134 bytes)
PREBUILT_HANDLER_HEX = (
    "61113284930750052300f4009307a00aa300f400a1472301f400a301040083c745002302f400"
    "83c75500a302f40083c76500bd8b93e707052303f40083c67500a303d40083c785002304f400"
    "03278064137707109337170009466386c60005466389c60029a809662320c06093e7470039a0"
    "11c709662322c06093e72700a304f40023050400"
)
PREBUILT_HANDLER_SHA256 = "8cbd485794259122b42ec0a35130acedebb07ac23ac767247601b6e62576a632"

# XRES plain offsets (verified)
OFF_AUX = 0x2E020    # eq_dac_post_aux.drc   (128 B, -3.0 dB)
OFF_CJ = 0x2E1A0     # eq_dac_post_cj.drc    (128 B, -6.0 dB)
OFF_CJ1 = 0x2E220    # eq_dac_post_cj1.drc   (128 B, -6.0 dB)
OFF_PHONO = 0x2E2A0  # eq_lp_phono_eq.eq     (480 B, Eq v1, 17 bands)
DRC_LEN = 128
PHONO_LEN = 480


def crc16_ccitt(buf: bytes, init: int = 0xFFFF) -> int:
    crc = init & 0xFFFF
    tbl = _CRC16_TBL
    for byte in buf:
        crc = ((crc << 8) & 0xFFFF) ^ tbl[((crc >> 8) ^ byte) & 0xFF]
    return crc


def lfsr_xor(buf: bytes, seed: int) -> bytes:
    """Bluetrum 32-bit Fibonacci LFSR (x^32 + x^30 + x^26 + x^25 + 1, mask 0xc5)."""
    state = seed & 0xFFFFFFFF
    b0 = state & 0xFF
    b3 = (state >> 24) & 0xFF
    for i, delta in enumerate(_B3_XOR):
        if (b0 >> i) & 1:
            b3 ^= delta
    state = (state & 0x00FFFFFF) | (b3 << 24)
    out = bytearray(len(buf))
    for idx, byte in enumerate(buf):
        out[idx] = byte ^ (state & 0xFF)
        for _ in range(8):
            fb = (state ^ (state >> 2) ^ (state >> 6) ^ (state >> 7)) & 1
            state = (state >> 1) | (fb << 31)
    return bytes(out)


def xor_repeat(data: bytes, pattern: bytes) -> bytes:
    plen = len(pattern)
    out = bytearray(len(data))
    for off in range(0, len(data), plen):
        chunk = data[off : off + plen]
        for j, b in enumerate(chunk):
            out[off + j] = b ^ pattern[j]
    return bytes(out)


KS2_512 = lfsr_xor(b"\x00" * BLOCK_SIZE, XCOD_STAGE2_SEED)
assert crc16_ccitt(KS2_512, 0) == 0


def assemble_speaker_handler(use_prebuilt: bool = False) -> tuple[bytes, int]:
    """Assemble scripts/spk_handler.s (or use verified bytes) and pad with c.nop to 180 B."""
    if use_prebuilt:
        body = bytes.fromhex(PREBUILT_HANDLER_HEX)
        assert hashlib.sha256(body).hexdigest() == PREBUILT_HANDLER_SHA256
    else:
        asm = HERE / "spk_handler.s"
        if not asm.is_file():
            raise FileNotFoundError(f"Missing {asm}")
        with tempfile.TemporaryDirectory() as d:
            obj = Path(d) / "spk.o"
            binp = Path(d) / "spk.bin"
            subprocess.run(
                ["riscv64-linux-gnu-as", "-march=rv32ic", "-o", str(obj), str(asm)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["riscv64-linux-gnu-objcopy", "-O", "binary", str(obj), str(binp)],
                check=True,
                capture_output=True,
            )
            body = binp.read_bytes()
    assert len(body) <= HANDLER_ROOM and len(body) % 2 == 0
    padded = body + CNOP * ((HANDLER_ROOM - len(body)) // 2)
    assert len(padded) == HANDLER_ROOM
    return padded, len(body)


def unpack_container(fw: bytes) -> dict:
    """Decode and verify every region and checksum in a TAV3000 zklx firmware image."""
    assert len(fw) == EXPECTED_V55_SIZE, f"Unexpected size: {len(fw)}"
    assert fw[:4] == b"zklx", f"Bad outer magic: {fw[:4]!r}"
    outer_crc, outer_sz = struct.unpack_from("<II", fw, 4)
    assert outer_sz == len(fw)
    assert outer_crc == (zlib.crc32(fw[8:]) & 0xFFFFFFFF), "Outer CRC32 mismatch"

    body = fw[ENVELOPE_SIZE:]
    fot1 = body[:FOT_SIZE]
    assert fot1[:4] == FOT_MAGIC and fot1[0x10:0x18] == CHIP_ID
    xcod_rel, xres_pad_rel, fot2_rel, boot_rel = struct.unpack_from("<IIII", fot1, 0x60)
    assert (xcod_rel, xres_pad_rel, fot2_rel, boot_rel) == (0x200, 0x16E000, 0x16E200, 0x16E400)
    assert fot1 == body[fot2_rel : fot2_rel + FOT_SIZE], "FOT1 != FOT2"

    f38, f3a, f3c, f3e = struct.unpack_from("<4H", fot1, 0x38)
    assert (f38, f3a, f3c, f3e) == (
        crc16_ccitt(body[0x16E400:0x16E600]),
        crc16_ccitt(body[0x16E600:0x16E800]),
        crc16_ccitt(body[0x000200:0x16E200]),
        crc16_ccitt(body[0x16E400:0x16F400]),
    ), "FOT header CRC16 mismatch"
    assert struct.unpack_from("<H", fot1, 0xFE)[0] == crc16_ccitt(fot1[:0xFE])

    boot_hdr = lfsr_xor(body[boot_rel : boot_rel + 0x40], BOOT_SEED)
    assert boot_hdr[:4] == b"\x5a\x01\x00\xa5" and boot_hdr[4:12] == CHIP_ID
    assert crc16_ccitt(boot_hdr[:62]) == struct.unpack_from("<H", boot_hdr, 62)[0]
    bootoff, bootsz, bootcrc = struct.unpack_from("<IIH", boot_hdr, 0x14)

    rt_crc = struct.unpack_from("<I", body, boot_rel + 0x80)[0] & 0xFFFF
    rt_seed = XAPP_SEED ^ (rt_crc * 0x00010001)
    region_table = lfsr_xor(body[boot_rel + 0x40 : boot_rel + 0x80], rt_seed)
    assert crc16_ccitt(region_table) == rt_crc, "region_table CRC16 mismatch"

    down_sec = body[boot_rel + 0xC0 : boot_rel + 0x100]
    info_sec = body[boot_rel + 0x100 : boot_rel + 0x400]
    assert down_sec[:4] == DOWN_MAGIC and (sum(down_sec) & 0xFF) == 0
    assert info_sec[:4] == INFO_MAGIC and (sum(info_sec) & 0xFF) == 0

    bc_plain = bytearray()
    bc_base_seed = BOOT_SEED ^ (bootcrc * 0x00010001)
    for i in range(bootsz // BLOCK_SIZE):
        blk = body[boot_rel + bootoff + i * BLOCK_SIZE : boot_rel + bootoff + (i + 1) * BLOCK_SIZE]
        bc_plain.extend(lfsr_xor(blk, bc_base_seed ^ (i + 1)))
    assert crc16_ccitt(bc_plain) == bootcrc

    # XCOD
    xcod_hdr = body[xcod_rel : xcod_rel + 0xC00]
    xhsz, xdsz, xwtw, xhcrc = struct.unpack_from("<IIHH", xcod_hdr, 4)
    assert xcod_hdr[:4] == XCOD_MAGIC and xhsz == 0xC00 and xwtw == 0x10
    assert crc16_ccitt(xcod_hdr[:14]) == xhcrc
    n_xcod_blocks = xdsz // BLOCK_SIZE
    xcod_key = (bootcrc * 0x00010001) ^ CODEKEY_DUP ^ XAPP_SEED
    xcod_stage1 = bytearray(xdsz)
    for i in range(n_xcod_blocks):
        bc = struct.unpack_from("<H", xcod_hdr, 0x10 + 2 * i)[0]
        enc = body[xcod_rel + xhsz + i * BLOCK_SIZE : xcod_rel + xhsz + (i + 1) * BLOCK_SIZE]
        dec = lfsr_xor(enc, xcod_key ^ bc)
        assert crc16_ccitt(dec, init=i + 1) == bc, f"XCOD block {i} CRC mismatch"
        xcod_stage1[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE] = dec
    xcod_plain = xor_repeat(bytes(xcod_stage1), KS2_512)
    _, r0_sz, _, r0_crc = struct.unpack_from("<IIIH", region_table, 0)
    assert r0_sz == xdsz and crc16_ccitt(xcod_plain) == r0_crc

    # XRES
    xres_rel = xcod_rel + xhsz + xdsz
    xres_hdr = body[xres_rel : xres_rel + 0xC00]
    rhsz, rdsz, rwtw, rhcrc = struct.unpack_from("<IIHH", xres_hdr, 4)
    assert xres_hdr[:4] == XRES_MAGIC and rhsz == 0xC00 and rwtw == 0x10
    assert crc16_ccitt(xres_hdr[:14]) == rhcrc
    n_xres_blocks = rdsz // BLOCK_SIZE
    xres_plain = bytearray()
    for i in range(n_xres_blocks):
        bc = struct.unpack_from("<H", xres_hdr, 0x10 + 2 * i)[0]
        enc = body[xres_rel + rhsz + i * BLOCK_SIZE : xres_rel + rhsz + (i + 1) * BLOCK_SIZE]
        dec = lfsr_xor(enc, bc)
        assert crc16_ccitt(dec, init=i + 1) == bc, f"XRES block {i} CRC mismatch"
        xres_plain.extend(dec)
    pad_crc = struct.unpack_from("<H", xres_hdr, 0x10 + 2 * n_xres_blocks)[0]
    pad_dec = lfsr_xor(body[xres_pad_rel : xres_pad_rel + BLOCK_SIZE], pad_crc)
    assert pad_dec == b"\x00" * BLOCK_SIZE
    _, _, _, r1_crc = struct.unpack_from("<IIIH", region_table, 16)
    assert crc16_ccitt(bytes(xres_plain) + b"\x00" * BLOCK_SIZE) == r1_crc

    return {
        "fot": fot1,
        "fot2_rel": fot2_rel,
        "boot_rel": boot_rel,
        "region_table": region_table,
        "rt_crc": rt_crc,
        "r0_crc": r0_crc,
        "r1_crc": r1_crc,
        "xcod_rel": xcod_rel,
        "xcod_hdr": xcod_hdr,
        "xcod_key": xcod_key,
        "n_xcod_blocks": n_xcod_blocks,
        "xcod_plain": xcod_plain,
        "xres_rel": xres_rel,
        "xres_hdr": xres_hdr,
        "n_xres_blocks": n_xres_blocks,
        "xres_plain": bytes(xres_plain),
    }


def repack_image(orig_fw: bytes, xcod: bytes, xres: bytes) -> bytes:
    """Repack modified xcod/xres plaintext regions back into a valid zklx image."""
    info = unpack_container(orig_fw)
    out = bytearray(orig_fw)
    bo = ENVELOPE_SIZE

    # XCOD blocks + CRC table
    xcod_stage1 = xor_repeat(xcod, KS2_512)
    xcod_hdr = bytearray(info["xcod_hdr"])
    for i in range(info["n_xcod_blocks"]):
        plain = xcod[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]
        s1 = xcod_stage1[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]
        bc = crc16_ccitt(plain, init=i + 1)
        struct.pack_into("<H", xcod_hdr, 0x10 + 2 * i, bc)
        pos = bo + info["xcod_rel"] + 0xC00 + i * BLOCK_SIZE
        out[pos : pos + BLOCK_SIZE] = lfsr_xor(s1, info["xcod_key"] ^ bc)
    struct.pack_into("<H", xcod_hdr, 14, crc16_ccitt(bytes(xcod_hdr[:14])))
    out[bo + info["xcod_rel"] : bo + info["xcod_rel"] + 0xC00] = xcod_hdr

    # XRES data blocks + CRC table (padding block #1476 unchanged)
    xres_hdr = bytearray(info["xres_hdr"])
    for i in range(info["n_xres_blocks"]):
        plain = xres[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]
        bc = crc16_ccitt(plain, init=i + 1)
        struct.pack_into("<H", xres_hdr, 0x10 + 2 * i, bc)
        pos = bo + info["xres_rel"] + 0xC00 + i * BLOCK_SIZE
        out[pos : pos + BLOCK_SIZE] = lfsr_xor(plain, bc)
    struct.pack_into("<H", xres_hdr, 14, crc16_ccitt(bytes(xres_hdr[:14])))
    out[bo + info["xres_rel"] : bo + info["xres_rel"] + 0xC00] = xres_hdr

    # Region table
    rt = bytearray(info["region_table"])
    new_r0 = crc16_ccitt(xcod)
    new_r1 = crc16_ccitt(xres + b"\x00" * BLOCK_SIZE)
    struct.pack_into("<H", rt, 12, new_r0)
    struct.pack_into("<H", rt, 28, new_r1)
    new_rt = crc16_ccitt(bytes(rt))
    rt_seed = XAPP_SEED ^ (new_rt * 0x00010001)
    boot_rel = info["boot_rel"]
    out[bo + boot_rel + 0x40 : bo + boot_rel + 0x80] = lfsr_xor(bytes(rt), rt_seed)
    struct.pack_into("<I", out, bo + boot_rel + 0x80, new_rt)

    # FOT1 / FOT2 headers
    bv = memoryview(out)[bo:]
    fot = bytearray(info["fot"])
    struct.pack_into(
        "<4H",
        fot,
        0x38,
        crc16_ccitt(bytes(bv[0x16E400:0x16E600])),
        crc16_ccitt(bytes(bv[0x16E600:0x16E800])),
        crc16_ccitt(bytes(bv[0x000200:0x16E200])),
        crc16_ccitt(bytes(bv[0x16E400:0x16F400])),
    )
    struct.pack_into("<H", fot, 0xFE, crc16_ccitt(bytes(fot[:0xFE])))
    out[bo : bo + FOT_SIZE] = fot
    out[bo + info["fot2_rel"] : bo + info["fot2_rel"] + FOT_SIZE] = fot

    # Outer zklx CRC32
    assert len(out) == len(orig_fw)
    struct.pack_into("<I", out, 8, len(out))
    struct.pack_into("<I", out, 4, zlib.crc32(out[8:]) & 0xFFFFFFFF)
    return bytes(out)


def _apply_phono_drc_patches(xres: bytearray) -> None:
    phono = bytearray(xres[OFF_PHONO : OFF_PHONO + PHONO_LEN])
    assert phono[:2] == b"Eq" and phono[2] == 1
    n_bands = struct.unpack_from(">I", phono, 4)[0]
    crc_off = 0x0E + 27 * n_bands
    assert crc16_ccitt(bytes(phono[:crc_off])) == struct.unpack_from("<H", phono, crc_off)[0]
    struct.pack_into("<I", phono, 8, 0x00800000)       # 0.00 dB (Q9.23 1.0)
    struct.pack_into("<h", phono, 0x0C + 20 * n_bands, 0)  # 0.01 dB field
    struct.pack_into("<H", phono, crc_off, crc16_ccitt(bytes(phono[:crc_off])))
    xres[OFF_PHONO : OFF_PHONO + PHONO_LEN] = phono

    aux = bytes(xres[OFF_AUX : OFF_AUX + DRC_LEN])
    assert aux[:2] == b"DR" and crc16_ccitt(aux[:0x6C]) == struct.unpack_from("<H", aux, 0x6C)[0]
    xres[OFF_CJ : OFF_CJ + DRC_LEN] = aux
    xres[OFF_CJ1 : OFF_CJ1 + DRC_LEN] = aux


def build_v56(orig_fw: bytes) -> bytes:
    info = unpack_container(orig_fw)
    xcod = bytearray(info["xcod_plain"])
    for vaddr, old_b, new_b, _desc in XCOD_PATCHES_V56:
        off = vaddr - XCOD_BASE_VADDR
        assert bytes(xcod[off : off + len(old_b)]) == old_b, f"Mismatch @ {vaddr:#x}"
        xcod[off : off + len(new_b)] = new_b
    return repack_image(orig_fw, bytes(xcod), info["xres_plain"])


def build_v57(orig_fw: bytes, use_prebuilt_handler: bool = False) -> bytes:
    info = unpack_container(orig_fw)
    xcod = bytearray(info["xcod_plain"])
    for vaddr, old_b, new_b, _desc in XCOD_PATCHES_V57:
        off = vaddr - XCOD_BASE_VADDR
        assert bytes(xcod[off : off + len(old_b)]) == old_b, f"Mismatch @ {vaddr:#x}"
        xcod[off : off + len(new_b)] = new_b
    assert bytes(xcod[0x1002EEE8 - XCOD_BASE_VADDR : 0x1002EEEC - XCOD_BASE_VADDR]) == PROLOGUE_KEEP
    assert bytes(xcod[0x1002EFA0 - XCOD_BASE_VADDR : 0x1002EFC4 - XCOD_BASE_VADDR]) == TAIL_KEEP
    handler, _asm_len = assemble_speaker_handler(use_prebuilt=use_prebuilt_handler)
    ho = HANDLER_VADDR - XCOD_BASE_VADDR
    xcod[ho : ho + HANDLER_ROOM] = handler

    xres = bytearray(info["xres_plain"])
    _apply_phono_drc_patches(xres)
    return repack_image(orig_fw, bytes(xcod), bytes(xres))


def _check_input_v55(path: Path) -> bytes:
    data = path.read_bytes()
    md5 = hashlib.md5(data).hexdigest()
    sha = hashlib.sha256(data).hexdigest()
    if md5 != EXPECTED_V55_MD5 or sha != EXPECTED_V55_SHA256:
        raise ValueError(f"Unexpected input V55 image hash: md5={md5} sha256={sha}")
    return data


def _verify_pair(patched_path: Path, orig_fw: bytes) -> None:
    patched = patched_path.read_bytes()
    oi = unpack_container(orig_fw)
    ti = unpack_container(patched)
    fota_info = validate_firmware_image(patched, official_md5=None)
    assert fota_info.warnings == (), f"FOTA validator warnings: {fota_info.warnings}"
    xcod_diffs = sum(a != b for a, b in zip(oi["xcod_plain"], ti["xcod_plain"]))
    xres_diffs = sum(a != b for a, b in zip(oi["xres_plain"], ti["xres_plain"]))
    print(f"File: {patched_path.name} ({len(patched)} bytes)")
    print(f"MD5:    {hashlib.md5(patched).hexdigest()}")
    print(f"SHA256: {hashlib.sha256(patched).hexdigest()}")
    print(f"Inferred version: {infer_version_from_filename(patched_path)}")
    print(f"FOTA validator warnings: {fota_info.warnings}")
    print(f"All container CRCs OK | XCOD diff bytes: {xcod_diffs} | XRES diff bytes: {xres_diffs}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Build/verify TAV3000 V56/V57 custom firmwares from official V55.")
    ap.add_argument("--orig", type=Path, required=True, help="Official Philips_TAV3000_V55_20261123.bin")
    ap.add_argument("--roundtrip-test", action="store_true", help="Verify 0-patch byte-exact round-trip")
    ap.add_argument("--build-v56", action="store_true", help="Build V56 (BLE wake from standby)")
    ap.add_argument("--build-v57", action="store_true", help="Build V57 (all-in-one)")
    ap.add_argument("--use-prebuilt-handler", action="store_true", help="Use verified 134 B handler without assembler")
    ap.add_argument("--out", type=Path, help="Output .bin path")
    ap.add_argument("--verify", type=Path, help="Verify a patched .bin against --orig")
    args = ap.parse_args()

    orig_fw = _check_input_v55(args.orig)

    if args.roundtrip_test:
        info = unpack_container(orig_fw)
        rebuilt = repack_image(orig_fw, info["xcod_plain"], info["xres_plain"])
        diffs = sum(a != b for a, b in zip(orig_fw, rebuilt))
        assert diffs == 0 and rebuilt == orig_fw, f"Round-trip failed: {diffs} byte diffs"
        print(f"ROUNDTRIP PASS: byte_diffs=0 md5={hashlib.md5(rebuilt).hexdigest()}")
        return 0

    if args.build_v56:
        if not args.out:
            ap.error("--build-v56 requires --out")
        out_fw = build_v56(orig_fw)
        args.out.write_bytes(out_fw)
        _verify_pair(args.out, orig_fw)
        return 0

    if args.build_v57:
        if not args.out:
            ap.error("--build-v57 requires --out")
        out_fw = build_v57(orig_fw, use_prebuilt_handler=args.use_prebuilt_handler)
        args.out.write_bytes(out_fw)
        _verify_pair(args.out, orig_fw)
        return 0

    if args.verify:
        _verify_pair(args.verify, orig_fw)
        return 0

    ap.error("Specify one of --roundtrip-test, --build-v56, --build-v57, or --verify")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
