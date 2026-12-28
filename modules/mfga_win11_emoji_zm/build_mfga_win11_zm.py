#!/usr/bin/env python3
"""
Build a Win11 Fluent Emoji + SUSFS Zero-Mount MFGA flashable zip from an
upstream MFGA zip and Windows 11's Segoe UI Emoji font (seguiemj.ttf).

Zero third-party Python dependencies (standard library only).
"""

import argparse
import ctypes
import hashlib
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PATCH_PFD = SCRIPT_DIR / "patches" / "post-fs-data.sh"
PATCH_REINFORCE = SCRIPT_DIR / "patches" / "service_reinforce.sh"
DEFAULT_WIN_TTF = Path(r"C:\Windows\Fonts\seguiemj.ttf")
RI_FLAGS = set(range(0x1F1E6, 0x1F200))


def calc_checksum(data: bytes) -> int:
    pad = (-len(data)) & 3
    if pad:
        data = data + b"\x00" * pad
    total = 0
    for (v,) in struct.iter_unpack(">I", data):
        total = (total + v) & 0xFFFFFFFF
    return total


def parse_sfnt(data: bytes):
    sfnt_ver, num_tables = struct.unpack(">IH", data[:6])
    tables = {}
    for i in range(num_tables):
        off = 12 + i * 16
        tag = data[off : off + 4]
        _, toff, tlen = struct.unpack(">III", data[off + 4 : off + 16])
        tables[tag] = data[toff : toff + tlen]
    return sfnt_ver, tables


def read_cmap_fmt12_and_fmt14(cmap_bytes: bytes):
    _, nsub = struct.unpack(">HH", cmap_bytes[:4])
    mapping = {}
    fmt14_raw = None
    for i in range(nsub):
        pid, eid, soff = struct.unpack(">HHI", cmap_bytes[4 + i * 8 : 12 + i * 8])
        fmt = struct.unpack(">H", cmap_bytes[soff : soff + 2])[0]
        if fmt == 12 and (pid, eid) in ((3, 10), (0, 4)) and not mapping:
            ng = struct.unpack(">I", cmap_bytes[soff + 12 : soff + 16])[0]
            pos = soff + 16
            for _ in range(ng):
                s, e, g = struct.unpack(">III", cmap_bytes[pos : pos + 12])
                for c in range(s, e + 1):
                    mapping[c] = g + (c - s)
                pos += 12
        elif fmt == 14 and fmt14_raw is None:
            flen = struct.unpack(">I", cmap_bytes[soff + 2 : soff + 6])[0]
            fmt14_raw = cmap_bytes[soff : soff + flen]
    return mapping, fmt14_raw


def build_cmap_fmt4(bmp_map: dict) -> bytes:
    cps = sorted(bmp_map.keys())
    segs = []
    for c in cps:
        g = bmp_map[c]
        if segs and segs[-1][1] + 1 == c and (segs[-1][2] + (c - segs[-1][0])) == g:
            segs[-1][1] = c
        else:
            segs.append([c, c, g])
    segs.append([0xFFFF, 0xFFFF, None])

    seg_count = len(segs)
    seg_count_x2 = seg_count * 2
    entry_selector = int(math.floor(math.log2(seg_count)))
    search_range = 2 * (1 << entry_selector)
    range_shift = seg_count_x2 - search_range

    end_codes = bytearray()
    start_codes = bytearray()
    id_deltas = bytearray()
    id_range_offsets = bytearray()
    for s, e, g in segs:
        end_codes += struct.pack(">H", e)
        start_codes += struct.pack(">H", s)
        id_deltas += struct.pack(">H", 1 if g is None else ((g - s) & 0xFFFF))
        id_range_offsets += struct.pack(">H", 0)

    body = bytearray(
        struct.pack(">HHHHHHH", 4, 0, 0, seg_count_x2, search_range, entry_selector, range_shift)
        + end_codes
        + struct.pack(">H", 0)
        + start_codes
        + id_deltas
        + id_range_offsets
    )
    if len(body) > 0xFFFF:
        raise ValueError(f"cmap format 4 exceeds 64 KiB: {len(body)}")
    struct.pack_into(">H", body, 2, len(body))
    return bytes(body)


def build_cmap_fmt12(full_map: dict) -> bytes:
    cps = sorted(full_map.keys())
    groups = []
    for c in cps:
        g = full_map[c]
        if groups and groups[-1][1] + 1 == c and (groups[-1][2] + (c - groups[-1][0])) == g:
            groups[-1][1] = c
        else:
            groups.append([c, c, g])
    length = 16 + len(groups) * 12
    out = bytearray(struct.pack(">HHIII", 12, 0, length, 0, len(groups)))
    for s, e, g in groups:
        out += struct.pack(">III", s, e, g)
    return bytes(out)


def build_cmap_table(full_map: dict, fmt14_raw: bytes | None) -> bytes:
    bmp_map = {c: g for c, g in full_map.items() if c <= 0xFFFF}
    f4 = build_cmap_fmt4(bmp_map)
    f12 = build_cmap_fmt12(full_map)

    nrec = 5 if fmt14_raw else 4
    off_f4 = 4 + nrec * 8
    off_f12 = off_f4 + len(f4)
    if off_f12 & 3:
        f4 += b"\x00" * (4 - (off_f12 & 3))
        off_f12 = off_f4 + len(f4)
    off_f14 = off_f12 + len(f12)
    if fmt14_raw and (off_f14 & 3):
        f12 += b"\x00" * (4 - (off_f14 & 3))
        off_f14 = off_f12 + len(f12)

    records = [(0, 3, off_f4), (0, 4, off_f12)]
    if fmt14_raw:
        records.append((0, 5, off_f14))
    records.extend([(3, 1, off_f4), (3, 10, off_f12)])

    out = bytearray(struct.pack(">HH", 0, len(records)))
    for pid, eid, off in records:
        out += struct.pack(">HHI", pid, eid, off)
    out += f4 + f12
    if fmt14_raw:
        out += fmt14_raw
    return bytes(out)


def build_sfnt(sfnt_ver: int, tables: dict) -> bytes:
    tags = sorted(tables.keys())
    num_tables = len(tags)
    entry_selector = int(math.floor(math.log2(num_tables)))
    search_range = (1 << entry_selector) * 16
    range_shift = num_tables * 16 - search_range

    head = bytearray(tables[b"head"])
    struct.pack_into(">I", head, 8, 0)
    tables = dict(tables)
    tables[b"head"] = bytes(head)

    offset = 12 + num_tables * 16
    directory = bytearray()
    body = bytearray()
    head_file_off = None
    for tag in tags:
        tdata = tables[tag]
        tlen = len(tdata)
        directory += struct.pack(">4sIII", tag, calc_checksum(tdata), offset, tlen)
        if tag == b"head":
            head_file_off = offset
        body += tdata
        pad = (-tlen) & 3
        if pad:
            body += b"\x00" * pad
        offset += tlen + pad

    header = struct.pack(">IHHHH", sfnt_ver, num_tables, search_range, entry_selector, range_shift)
    full = bytearray(header + directory + body)
    adj = (0xB1B0AFBA - calc_checksum(bytes(full))) & 0xFFFFFFFF
    struct.pack_into(">I", full, head_file_off + 8, adj)
    return bytes(full)


def filter_seguiemj(seg_raw: bytes, noto_raw: bytes) -> bytes:
    _, noto_tables = parse_sfnt(noto_raw)
    noto_map, _ = read_cmap_fmt12_and_fmt14(noto_tables[b"cmap"])

    sfnt_ver, seg_tables = parse_sfnt(seg_raw)
    seg_map, seg_fmt14 = read_cmap_fmt12_and_fmt14(seg_tables[b"cmap"])

    # Keep only emoji/control codepoints shared with NotoColorEmoji + FE0E/FE0F,
    # stripping Regional Indicators (U+1F1E6..U+1F1FF) and monochrome non-emoji symbols.
    keep_cps = ((set(seg_map.keys()) & set(noto_map.keys())) | {0xFE0E, 0xFE0F}) - RI_FLAGS
    filtered_map = {c: seg_map[c] for c in keep_cps if c in seg_map}

    ri_removed = len(set(seg_map) & RI_FLAGS)
    sym_removed = len(seg_map) - len(filtered_map) - ri_removed
    print(
        f"[font] seguiemj.ttf: orig={len(seg_map)}, kept={len(filtered_map)}, "
        f"removed_flags={ri_removed}, removed_non_emoji={sym_removed}"
    )

    new_tables = dict(seg_tables)
    new_tables[b"cmap"] = build_cmap_table(filtered_map, seg_fmt14)
    out_bytes = build_sfnt(sfnt_ver, new_tables)

    # Verify whole-file SFNT checksum and exact cmap round-trip
    if calc_checksum(out_bytes) != 0xB1B0AFBA:
        raise RuntimeError("SFNT whole-file checksum verification failed")
    _, v_tables = parse_sfnt(out_bytes)
    v_map, _ = read_cmap_fmt12_and_fmt14(v_tables[b"cmap"])
    if v_map != filtered_map:
        raise RuntimeError("Rebuilt cmap format 12 mismatch")
    if set(v_map) & RI_FLAGS:
        raise RuntimeError("Regional Indicator flags were not removed")

    # On Windows, verify GDI accepts the rebuilt font cleanly
    if sys.platform == "win32":
        with tempfile.NamedTemporaryFile(suffix=".ttf", delete=False) as tf:
            tf.write(out_bytes)
            tmp_ttf = tf.name
        try:
            gdi32 = ctypes.windll.gdi32
            added = gdi32.AddFontResourceExW(tmp_ttf, 0x10, 0)
            if added <= 0:
                raise RuntimeError("Windows GDI AddFontResourceExW rejected filtered seguiemj.ttf")
            gdi32.RemoveFontResourceExW(tmp_ttf, 0x10, 0)
        finally:
            os.unlink(tmp_ttf)

    return out_bytes


def patch_fonts_xml(orig_xml: str) -> bytes:
    if "seguiemj.ttf" in orig_xml:
        ET.fromstring(orig_xml)
        return orig_xml.encode("utf-8")

    eol = "\r\n" if "\r\n" in orig_xml else "\n"
    pattern = re.compile(
        r'([ \t]*<family lang="und-Zsye">\r?\n'
        r'[ \t]*<font weight="400" style="normal">NotoColorEmoji\.ttf</font>\r?\n'
        r'[ \t]*</family>)'
    )
    matches = pattern.findall(orig_xml)
    if len(matches) != 1:
        raise RuntimeError(f"Expected 1 NotoColorEmoji family in fonts.xml, found {len(matches)}")

    indent = re.match(r"([ \t]*)", matches[0]).group(1)
    seg_block = (
        f'{indent}<family lang="und-Zsye">{eol}'
        f'{indent}    <font weight="400" style="normal">seguiemj.ttf</font>{eol}'
        f"{indent}</family>{eol}"
    )
    new_xml = pattern.sub(lambda m: seg_block + m.group(1), orig_xml, count=1)
    ET.fromstring(new_xml)
    return new_xml.encode("utf-8")


def patch_action_sh(orig_action: str) -> bytes:
    text = orig_action.replace("\r\n", "\n")
    safe_cmd = "rm -rf /data/fonts/files/* /data/fonts/config/*"
    if safe_cmd in text:
        return text.encode("utf-8")
    old_cmd = "rm -rf /data/fonts/*"
    if old_cmd not in text:
        raise RuntimeError("Expected `rm -rf /data/fonts/*` in action.sh")
    return text.replace(old_cmd, safe_cmd).encode("utf-8")


def patch_service_sh(orig_service: str, reinforce_block: str) -> bytes:
    text = orig_service.replace("\r\n", "\n")
    marker = "# mfga-zm-reinforce:"
    if marker in text:
        text = text[: text.index(marker)].rstrip("\n")
    else:
        text = text.rstrip("\n")
    merged = text + "\n\n" + reinforce_block.replace("\r\n", "\n").strip("\n") + "\n"
    return merged.encode("utf-8")


def patch_module_prop(orig_prop: str, suffix: str) -> bytes:
    lines = []
    updated = False
    for line in orig_prop.splitlines(keepends=True):
        if line.startswith("version=") and suffix not in line:
            eol = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            lines.append(line.rstrip("\r\n") + suffix + eol)
            updated = True
        else:
            lines.append(line)
    if not updated:
        return orig_prop.encode("utf-8")
    return "".join(lines).encode("utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_zip(
    orig_zip: Path,
    win_ttf: Path,
    out_zip: Path,
    enable_zero_mount: bool = True,
) -> str:
    if not orig_zip.is_file():
        raise FileNotFoundError(f"MFGA zip not found: {orig_zip}")
    if not win_ttf.is_file():
        raise FileNotFoundError(f"Windows 11 seguiemj.ttf not found: {win_ttf}")

    pfd_bytes = PATCH_PFD.read_bytes().replace(b"\r\n", b"\n")
    reinforce_text = PATCH_REINFORCE.read_text(encoding="utf-8")

    with zipfile.ZipFile(orig_zip, "r") as zin:
        noto_raw = zin.read("system/fonts/NotoColorEmoji.ttf")
        orig_xml = zin.read("fonts.xml").decode("utf-8")
        orig_action = zin.read("action.sh").decode("utf-8")
        orig_service = zin.read("service.sh").decode("utf-8")
        orig_prop = zin.read("module.prop").decode("utf-8")

        new_ttf = filter_seguiemj(win_ttf.read_bytes(), noto_raw)
        new_xml = patch_fonts_xml(orig_xml)
        new_action = patch_action_sh(orig_action) if enable_zero_mount else orig_action.encode("utf-8")
        new_service = patch_service_sh(orig_service, reinforce_text) if enable_zero_mount else orig_service.encode("utf-8")
        suffix = "-Win11Emoji-ZM" if enable_zero_mount else "-Win11Emoji"
        new_prop = patch_module_prop(orig_prop, suffix)

        out_zip.parent.mkdir(parents=True, exist_ok=True)
        inserted_ttf = False
        has_skip_mount = False
        ref_dt = (2026, 1, 1, 0, 0, 0)

        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zout:
            for item in zin.infolist():
                zi = zipfile.ZipInfo(item.filename, item.date_time)
                zi.external_attr = item.external_attr
                if item.is_dir():
                    zi.compress_type = zipfile.ZIP_STORED
                    zout.writestr(zi, b"")
                    continue

                zi.compress_type = item.compress_type
                if item.filename == "fonts.xml":
                    zout.writestr(zi, new_xml)
                elif item.filename == "module.prop":
                    ref_dt = item.date_time
                    zout.writestr(zi, new_prop)
                elif enable_zero_mount and item.filename == "action.sh":
                    zi.external_attr = 0o100755 << 16
                    zout.writestr(zi, new_action)
                elif enable_zero_mount and item.filename == "post-fs-data.sh":
                    zi.external_attr = 0o100755 << 16
                    zout.writestr(zi, pfd_bytes)
                elif enable_zero_mount and item.filename == "service.sh":
                    zi.external_attr = 0o100755 << 16
                    zout.writestr(zi, new_service)
                elif item.filename == "skip_mount":
                    has_skip_mount = True
                    zi.compress_type = zipfile.ZIP_STORED
                    zout.writestr(zi, b"")
                elif item.filename == "system/fonts/seguiemj.ttf":
                    zi.external_attr = 0o100644 << 16
                    zout.writestr(zi, new_ttf)
                    inserted_ttf = True
                else:
                    zout.writestr(zi, zin.read(item.filename))
                    if item.filename == "system/fonts/NotoColorEmoji.ttf" and not inserted_ttf:
                        zi2 = zipfile.ZipInfo("system/fonts/seguiemj.ttf", item.date_time)
                        zi2.compress_type = item.compress_type
                        zi2.external_attr = 0o100644 << 16
                        zout.writestr(zi2, new_ttf)
                        inserted_ttf = True

            if enable_zero_mount and not has_skip_mount:
                zi_sm = zipfile.ZipInfo("skip_mount", ref_dt)
                zi_sm.compress_type = zipfile.ZIP_STORED
                zi_sm.external_attr = 0o100644 << 16
                zout.writestr(zi_sm, b"")

    if not inserted_ttf:
        raise RuntimeError("Failed to insert system/fonts/seguiemj.ttf")

    with zipfile.ZipFile(out_zip, "r") as zc:
        bad = zc.testzip()
        if bad is not None:
            raise RuntimeError(f"Corrupted zip entry: {bad}")
        entries = len(zc.namelist())

    digest = sha256_file(out_zip)
    print(f"[zip] OK: {out_zip} ({out_zip.stat().st_size} bytes, {entries} entries)")
    print(f"[sha256] {digest}")
    return digest


def push_to_phone(local_zip: Path, remote_dir: str, expected_sha: str):
    remote_path = f"{remote_dir.rstrip('/')}/{local_zip.name}"
    r = subprocess.run(["adb", "push", str(local_zip), remote_path], check=False)
    if r.returncode != 0:
        raise RuntimeError(f"adb push failed (rc={r.returncode})")
    out = subprocess.check_output(["adb", "shell", f"sha256sum '{remote_path}'"], text=True)
    remote_sha = out.strip().split()[0]
    if remote_sha != expected_sha:
        raise RuntimeError(f"Remote SHA-256 mismatch: {remote_sha} != {expected_sha}")
    print(f"[adb] Verified remote copy: {remote_path} (SHA-256 matched)")


def main():
    ap = argparse.ArgumentParser(description="Patch an MFGA zip with Win11 Fluent Emoji + SUSFS Zero-Mount")
    ap.add_argument("input_zip", type=Path, help="Path to stock MFGA .zip")
    ap.add_argument("-o", "--output", type=Path, help="Output .zip path (default: <stem>-Win11Emoji-ZM.zip)")
    ap.add_argument("--seguiemj", type=Path, default=DEFAULT_WIN_TTF, help="Path to Win11 seguiemj.ttf")
    ap.add_argument("--no-zero-mount", action="store_true", help="Only inject Win11 Emoji without zero-mount scripts")
    ap.add_argument("--push", action="store_true", help="Push built zip to phone via ADB and verify SHA-256")
    ap.add_argument("--remote-dir", default="/sdcard/Download", help="Phone target directory for --push")
    args = ap.parse_args()

    enable_zm = not args.no_zero_mount
    if args.output:
        out_zip = args.output
    else:
        tag = "-Win11Emoji-ZeroMount" if enable_zm else "-Win11Emoji"
        out_zip = args.input_zip.with_name(args.input_zip.stem + tag + ".zip")

    digest = build_zip(args.input_zip, args.seguiemj, out_zip, enable_zero_mount=enable_zm)
    if args.push:
        push_to_phone(out_zip, args.remote_dir, digest)


if __name__ == "__main__":
    main()
