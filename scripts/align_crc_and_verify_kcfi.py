"""Align Meizu 21 Pro __kcrctab CRCs (wait_spam_info) and verify 6 critical kCFI inline type hashes.

Pure Python standard-library ELF64 + ARM64 Image tool (zero external binary dependencies).
Run BEFORE SukiSU patch_linux so section offsets match vmlinux 1:1.
"""

import argparse
import struct
import sys
from pathlib import Path

SHF_ALLOC = 0x2
SHT_SYMTAB = 2

# Stock Meizu 21 Pro 12.7.0.0A vendor module expected inline kCFI type hashes
# (4 bytes immediately preceding function entry in ARM64 Image).
EXPECTED_KCFI_HASHES: dict[str, int] = {
    "shrink_slab": 0xC3B4BEAC,           # mz_kshrink_slabd.ko
    "mem_cgroup_id_remove": 0x7180A14E,  # smartswap_zram.ko
    "android_debug_symbol": 0x0EC970AB,  # mz_hang_dump.ko
    "sched_show_task": 0x1703DDE1,       # mz_hang_dump.ko
    "setup_per_zone_wmarks": 0xA540670C, # mz_watermark_opt.ko / mz_hang_dump.ko
    "find_lock_task_mm": 0xEA4A421A,     # mz_hang_dump.ko
}

# Stock Meizu 21 Pro 12.7.0.0A symbols whose original private C type is absent from stock BTF
# and therefore need exact __kcrctab CRC alignment (binder_info.ko reads 8 zero bytes).
DEFAULT_CRC_OVERRIDES: dict[str, int] = {
    "wait_spam_info": 0x337267F8,
}


def parse_elf64_sections(vmlinux: bytes) -> dict[str, dict]:
    if vmlinux[:4] != b"\x7fELF" or vmlinux[4] != 2:
        raise ValueError("vmlinux is not a 64-bit ELF binary")
    (e_shoff,) = struct.unpack_from("<Q", vmlinux, 0x28)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", vmlinux, 0x3A)
    raw = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        name, typ, flags, addr, offset, size, link, info, align, entsize = struct.unpack_from(
            "<IIQQQQIIQQ", vmlinux, off
        )
        raw.append(
            {
                "name_off": name,
                "typ": typ,
                "flags": flags,
                "addr": addr,
                "offset": offset,
                "size": size,
                "link": link,
                "entsize": entsize,
            }
        )
    shstr = raw[e_shstrndx]
    out: dict[str, dict] = {}
    for s in raw:
        end = vmlinux.index(b"\x00", shstr["offset"] + s["name_off"])
        sname = vmlinux[shstr["offset"] + s["name_off"] : end].decode("utf-8", "replace")
        s["sname"] = sname
        out[sname] = s
    return out


def resolve_symtab_addrs(vmlinux: bytes, secs: dict[str, dict], targets: set[str]) -> dict[str, int]:
    symtab = next((s for s in secs.values() if s["typ"] == SHT_SYMTAB), None)
    if not symtab:
        raise ValueError("vmlinux has no SHT_SYMTAB section")
    # Locate linked strtab by index
    (e_shoff,) = struct.unpack_from("<Q", vmlinux, 0x28)
    e_shentsize, _, _ = struct.unpack_from("<HHH", vmlinux, 0x3A)
    str_hdr_off = e_shoff + symtab["link"] * e_shentsize
    _, _, _, _, str_off, _, _, _, _, _ = struct.unpack_from("<IIQQQQIIQQ", vmlinux, str_hdr_off)

    entsize = symtab["entsize"] or 24
    count = symtab["size"] // entsize
    addrs: dict[str, int] = {}
    base_off = symtab["offset"]
    for i in range(count):
        st_name, _st_info, _st_other, st_shndx, st_value, _st_size = struct.unpack_from(
            "<IBBHQQ", vmlinux, base_off + i * entsize
        )
        if st_name == 0 or st_shndx == 0:
            continue
        end = vmlinux.index(b"\x00", str_off + st_name)
        name = vmlinux[str_off + st_name : end].decode("utf-8", "replace")
        if name in targets:
            addrs[name] = st_value
    return addrs


def verify_kcfi(image: bytes, vmlinux: bytes, secs: dict[str, dict]) -> int:
    targets = set(EXPECTED_KCFI_HASHES) | {"_text"}
    addrs = resolve_symtab_addrs(vmlinux, secs, targets)
    if "_text" not in addrs:
        print("KCFI GATE FAILED: cannot resolve _text from vmlinux", file=sys.stderr)
        return 1
    text_base = addrs["_text"]
    failures = []
    for sym, want in EXPECTED_KCFI_HASHES.items():
        if sym not in addrs:
            failures.append(f"{sym}: symbol missing from vmlinux")
            continue
        off = addrs[sym] - text_base
        if off < 4 or off + 4 > len(image):
            failures.append(f"{sym}: invalid Image offset {off:#x}")
            continue
        (got,) = struct.unpack_from("<I", image, off - 4)
        status = "MATCH" if got == want else "MISMATCH"
        print(f"  kCFI {sym:24s} @ {off:#010x}: got={got:#010x} want={want:#010x} -> {status}")
        if got != want:
            failures.append(f"{sym}: got {got:#010x}, want {want:#010x}")
    if failures:
        print(f"KCFI GATE FAILED ({len(failures)} mismatches):", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        return 1
    print(f"KCFI GATE PASSED ({len(EXPECTED_KCFI_HASHES)}/{len(EXPECTED_KCFI_HASHES)} inline type hashes matched)")
    return 0


def align_kcrctab(
    image_path: Path,
    vmlinux: bytes,
    secs: dict[str, dict],
    symvers_path: Path,
    overrides: dict[str, int],
    symvers_out: Path | None,
) -> int:
    required = ("__ksymtab", "__ksymtab_gpl", "__ksymtab_strings", "__kcrctab", "__kcrctab_gpl")
    missing = [s for s in required if s not in secs]
    if missing:
        print(f"CRC ALIGN FAILED: missing ELF sections {missing}", file=sys.stderr)
        return 1

    img = bytearray(image_path.read_bytes())
    alloc_addrs = [s["addr"] for s in secs.values() if (s["flags"] & SHF_ALLOC) and s["size"] > 0 and s["addr"] > 0]
    base = min(alloc_addrs)

    st = secs["__ksymtab_strings"]
    st_off = st["addr"] - base
    if st_off < 0 or st_off + st["size"] > len(img):
        print("CRC ALIGN FAILED: __ksymtab_strings out of Image range", file=sys.stderr)
        return 1
    if img[st_off : st_off + st["size"]] != vmlinux[st["offset"] : st["offset"] + st["size"]]:
        print("CRC ALIGN FAILED: __ksymtab_strings mismatch between Image and vmlinux", file=sys.stderr)
        return 1

    symvers_lines = symvers_path.read_text(encoding="utf-8", errors="replace").splitlines()
    symvers: dict[str, int] = {}
    for line in symvers_lines:
        parts = line.split("\t")
        if len(parts) >= 2:
            try:
                symvers[parts[1]] = int(parts[0], 16)
            except ValueError:
                pass

    matched = mismatched = 0
    plan: list[tuple[int, str, int, int]] = []
    found_targets: set[str] = set()

    for tab_name, crc_name in (("__ksymtab", "__kcrctab"), ("__ksymtab_gpl", "__kcrctab_gpl")):
        t, c = secs[tab_name], secs[crc_name]
        ents = t["size"] // 12
        if ents != c["size"] // 4:
            print(f"CRC ALIGN FAILED: {tab_name} ({ents}) != {crc_name} ({c['size'] // 4})", file=sys.stderr)
            return 1
        for i in range(ents):
            eo = (t["addr"] - base) + i * 12
            _vo, no, _nso = struct.unpack_from("<iii", img, eo)
            name_off = (t["addr"] + i * 12 + 4 + no) - base
            end = img.index(b"\x00", name_off)
            name = img[name_off:end].decode("utf-8", "replace")
            co = (c["addr"] - base) + i * 4
            (cur,) = struct.unpack_from("<I", img, co)
            if name in symvers:
                if symvers[name] == cur:
                    matched += 1
                else:
                    mismatched += 1
            if name in overrides:
                found_targets.add(name)
                if cur != overrides[name]:
                    plan.append((co, name, cur, overrides[name]))

    missing_targets = sorted(set(overrides) - found_targets)
    if missing_targets:
        print(f"CRC ALIGN FAILED: target symbols not exported in Image: {missing_targets}", file=sys.stderr)
        return 1

    hit_rate = matched * 100.0 / max(1, matched + mismatched)
    print(f"CRC table self-check: matched={matched}, mismatched={mismatched} ({hit_rate:.2f}%)")
    if hit_rate < 99.0:
        print("CRC ALIGN FAILED: __ksymtab/__kcrctab alignment sanity check below 99%", file=sys.stderr)
        return 1

    for co, name, cur, want in plan:
        struct.pack_into("<I", img, co, want)
        print(f"  Aligned __kcrctab {name}: {cur:#010x} -> {want:#010x} @ {co:#010x}")

    image_path.write_bytes(bytes(img))
    verify_bytes = image_path.read_bytes()
    for co, name, _cur, want in plan:
        (now,) = struct.unpack_from("<I", verify_bytes, co)
        if now != want:
            print(f"CRC ALIGN FAILED: readback mismatch for {name}: got {now:#010x}, want {want:#010x}", file=sys.stderr)
            return 1

    if symvers_out is not None:
        out_lines = []
        for line in symvers_lines:
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1] in overrides:
                parts[0] = f"0x{overrides[parts[1]]:08x}"
                line = "\t".join(parts)
            out_lines.append(line)
        symvers_out.write_text("\n".join(out_lines) + "\n", encoding="utf-8", newline="\n")

    print(f"CRC ALIGN PASSED ({len(plan)} symbols aligned, readback OK)")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="Align Meizu 21 Pro __kcrctab CRC overrides and verify kCFI inline hashes.")
    ap.add_argument("--image", type=Path, required=True, help="Uncompressed ARM64 Image (before patch_linux)")
    ap.add_argument("--vmlinux", type=Path, required=True, help="Corresponding vmlinux ELF")
    ap.add_argument("--symvers", type=Path, help="Module.symvers for __kcrctab alignment sanity check")
    ap.add_argument("--symvers-out", type=Path, help="Optional output path for aligned Module.symvers")
    ap.add_argument("--patch-crc", action="store_true", help="Apply Meizu 21 Pro __kcrctab CRC overrides in-place")
    ap.add_argument("--verify-kcfi", action="store_true", help="Verify all 6 critical kCFI inline type hashes")
    args = ap.parse_args()

    vmlinux = args.vmlinux.read_bytes()
    secs = parse_elf64_sections(vmlinux)

    rc = 0
    if args.verify_kcfi:
        rc |= verify_kcfi(args.image.read_bytes(), vmlinux, secs)
    if args.patch_crc:
        if not args.symvers:
            ap.error("--patch-crc requires --symvers")
        rc |= align_kcrctab(args.image, vmlinux, secs, args.symvers, DEFAULT_CRC_OVERRIDES, args.symvers_out)
    sys.exit(rc)


if __name__ == "__main__":
    main()
