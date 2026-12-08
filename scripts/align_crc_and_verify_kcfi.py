"""Align Meizu 21 Pro __kcrctab CRCs (wait_spam_info) and verify 30 critical kCFI type hashes.

Verifies:
- 15 function inline kCFI pre-4B hashes (6 core + 2 P0 uclamp get/set + 7 dynamically looked-up stock symbols)
- 14 Meizu/SmartSwap vendor hook __traceiter callback kCFI check immediates (9 MM + 2 binder + 3 vmscan/SmartSwap)
- 1 binder_ioctl -> wait_spam_info indirect-call kCFI check immediate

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
    "shrink_slab": 0xC3B4BEAC,                    # mz_kshrink_slabd.ko
    "mem_cgroup_id_remove": 0x7180A14E,           # smartswap_zram.ko compat guard
    "android_debug_symbol": 0x0EC970AB,           # mz_hang_dump.ko
    "sched_show_task": 0x1703DDE1,                # mz_hang_dump.ko
    "setup_per_zone_wmarks": 0xA540670C,          # mz_watermark_opt.ko / mz_hang_dump.ko
    "find_lock_task_mm": 0xEA4A421A,              # mz_hang_dump.ko
    "sysctl_sched_uclamp_get": 0x8D4C5B69,        # mz_thermal_boost.ko / mz_thermal_log.ko
    "sysctl_sched_uclamp_set": 0x06DA45E1,        # mz_thermal_boost.ko
    "kallsyms_lookup_name": 0xAA7E236F,           # mz_hang_dump.ko / mz_freq_qos.ko
    "ufshcd_query_descriptor_retry": 0xCDB46E82,  # ufs_qcom.ko (UFS FBO)
    "ufshcd_query_attr": 0x26D5DF27,              # ufs_qcom.ko (UFS FBO)
    "ufshcd_read_desc_param": 0x7907237A,         # ufs_qcom.ko (UFS health sysfs)
    "end_buffer_write_sync": 0xD2948EB7,          # meizu_private.ko (mzprobe lookup)
    "__brelse": 0xA3E5BFFB,                       # meizu_private.ko (mzprobe lookup)
    "clk_set_duty_cycle": 0x07C4F73F,             # pwm_ir.ko (mzprobe lookup)
}

# Stock Meizu 21 Pro 12.7.0.0A vendor hook __traceiter callback kCFI hashes
# (checked against registered .ko callbacks via movk/movz w17 + cmp w16, w17 inside __traceiter_*).
EXPECTED_TRACEITER_KCFI_HASHES: dict[str, int] = {
    "__traceiter_android_vh_mm_vip_alloc_harder": 0xFAB75373,              # mz_mm_vip.ko
    "__traceiter_android_vh_mm_vip_alloc_harder_stat": 0x82360994,         # mz_mm_vip.ko
    "__traceiter_android_vh_mm_vip_kvmalloc": 0xD25B6965,                  # mz_mm_vip.ko
    "__traceiter_android_vh_memcg_filepages_protect": 0xCACB6617,          # mz_mm_protect.ko
    "__traceiter_android_vh_memcg_protect_lru_gen_add_folio": 0xB2BF7B95,  # mz_mm_protect.ko
    "__traceiter_android_vh_extfrag_for_order": 0x55DDC73D,                # mz_compaction_opt.ko
    "__traceiter_android_vh_tune_watermark_ratio": 0xD25B6965,             # mz_watermark_opt.ko
    "__traceiter_android_vh_watermark_scale_factor": 0xC2E31966,           # mz_watermark_opt.ko
    "__traceiter_android_vh_ra_tuning_max_page": 0x4F5F504F,               # mz_readahead_opt.ko
    "__traceiter_android_vh_binder_alloc": 0x65F310D0,                     # binder_info.ko (wake_up_spam_info)
    "__traceiter_android_vh_binder_ioctl": 0xDA47F60C,                     # binder_info.ko (android_vh_binder_ioctl_handler)
    "__traceiter_android_vh_tune_scan_type": 0xA57A1738,                   # smartswap_zram.ko (tune_scan_type_hook, char *)
    "__traceiter_android_vh_smartzram_tune_swappiness": 0xC2E31966,        # smartswap_zram.ko (smartzram_tune_swappiness_hook)
    "__traceiter_android_vh_shrink_node_memcgs": 0x3C6C12F2,               # mz_mm_protect.ko (mm_protect_allpages, MGLRU shrink_one)
}

# Stock Meizu 21 Pro 12.7.0.0A kernel-to-module indirect-call kCFI checks
# (checked inside the listed kernel function before calling a module-registered function pointer).
EXPECTED_CALLSITE_KCFI_HASHES: dict[str, int] = {
    "binder_ioctl": 0x89FB613D,  # calls wait_spam_info -> binder_info.ko binder_ioctl_wait_for_spam_info
}

# Stock Meizu 21 Pro 12.7.0.0A symbols requiring exact __kcrctab CRC match
# (binder_info.ko imports wait_spam_info with stock CRC 0x337267f8).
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


def resolve_symtab_info(vmlinux: bytes, secs: dict[str, dict], targets: set[str]) -> dict[str, tuple[int, int]]:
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
    info: dict[str, tuple[int, int]] = {}
    base_off = symtab["offset"]
    for i in range(count):
        st_name, _st_info, _st_other, st_shndx, st_value, st_size = struct.unpack_from(
            "<IBBHQQ", vmlinux, base_off + i * entsize
        )
        if st_name == 0 or st_shndx == 0:
            continue
        end = vmlinux.index(b"\x00", str_off + st_name)
        name = vmlinux[str_off + st_name : end].decode("utf-8", "replace")
        if name in targets:
            info[name] = (st_value, st_size)
    return info


def extract_kcfi_check_hashes(image: bytes, off: int, byte_len: int, stop_on_ret: bool = True) -> list[int]:
    """Decode all 32-bit kCFI type hashes checked via `cmp w16, w17; b.eq +8; brk` in a range."""
    regs: dict[int, int] = {}
    found: list[int] = []
    end = min(len(image), off + byte_len)
    for pos in range(off, end - 8, 4):
        (insn,) = struct.unpack_from("<I", image, pos)
        rd = insn & 0x1F
        # 32-bit MOVZ: 0101 0010 1 hw imm16 rd
        if (insn & 0xFF800000) == 0x52800000:
            hw = (insn >> 21) & 0x3
            imm16 = (insn >> 5) & 0xFFFF
            regs[rd] = (imm16 << (hw * 16)) & 0xFFFFFFFF
        # 32-bit MOVN: 0001 0010 1 hw imm16 rd
        elif (insn & 0xFF800000) == 0x12800000:
            hw = (insn >> 21) & 0x3
            imm16 = (insn >> 5) & 0xFFFF
            regs[rd] = (~(imm16 << (hw * 16))) & 0xFFFFFFFF
        # 32-bit MOVK: 0111 0010 1 hw imm16 rd
        elif (insn & 0xFF800000) == 0x72800000:
            hw = (insn >> 21) & 0x3
            imm16 = (insn >> 5) & 0xFFFF
            cur = regs.get(rd, 0)
            mask = ~(0xFFFF << (hw * 16)) & 0xFFFFFFFF
            regs[rd] = (cur & mask) | (imm16 << (hw * 16))
        # cmp w16, w17 (0x6b11021f) followed by b.eq +8 (0x54000040) and kCFI brk
        elif insn == 0x6B11021F:
            nxt1, nxt2 = struct.unpack_from("<II", image, pos + 4)
            if nxt1 == 0x54000040 and (nxt2 & 0xFFE0001F) == 0xD4200000:
                if 17 in regs:
                    found.append(regs[17])
        # Stop at function return (ret = 0xd65f03c0) when scanning small traceiters
        elif stop_on_ret and insn == 0xD65F03C0:
            break
    return found


def verify_kcfi(image: bytes, vmlinux: bytes, secs: dict[str, dict]) -> int:
    targets = (
        set(EXPECTED_KCFI_HASHES)
        | set(EXPECTED_TRACEITER_KCFI_HASHES)
        | set(EXPECTED_CALLSITE_KCFI_HASHES)
        | {"_text"}
    )
    info = resolve_symtab_info(vmlinux, secs, targets)
    if "_text" not in info:
        print("KCFI GATE FAILED: cannot resolve _text from vmlinux", file=sys.stderr)
        return 1
    text_base = info["_text"][0]
    failures = []
    for sym, want in EXPECTED_KCFI_HASHES.items():
        if sym not in info:
            failures.append(f"{sym}: symbol missing from vmlinux")
            continue
        off = info[sym][0] - text_base
        if off < 4 or off + 4 > len(image):
            failures.append(f"{sym}: invalid Image offset {off:#x}")
            continue
        (got,) = struct.unpack_from("<I", image, off - 4)
        status = "MATCH" if got == want else "MISMATCH"
        print(f"  kCFI {sym:28s} @ {off:#010x}: got={got:#010x} want={want:#010x} -> {status}")
        if got != want:
            failures.append(f"{sym}: got {got:#010x}, want {want:#010x}")

    for sym, want in EXPECTED_TRACEITER_KCFI_HASHES.items():
        if sym not in info:
            failures.append(f"{sym}: symbol missing from vmlinux")
            continue
        off = info[sym][0] - text_base
        if off < 0 or off + 16 > len(image):
            failures.append(f"{sym}: invalid Image offset {off:#x}")
            continue
        got_list = extract_kcfi_check_hashes(image, off, 320, stop_on_ret=True)
        got = got_list[0] if got_list else None
        if got is None:
            failures.append(f"{sym}: could not decode kCFI check immediate at {off:#x}")
            print(f"  kCFI-cb {sym:54s} @ {off:#010x}: DECODE_FAILED")
            continue
        status = "MATCH" if got == want else "MISMATCH"
        print(f"  kCFI-cb {sym:54s} @ {off:#010x}: got={got:#010x} want={want:#010x} -> {status}")
        if got != want:
            failures.append(f"{sym}: got {got:#010x}, want {want:#010x}")

    for sym, want in EXPECTED_CALLSITE_KCFI_HASHES.items():
        if sym not in info:
            failures.append(f"{sym}: symbol missing from vmlinux")
            continue
        addr, size = info[sym]
        off = addr - text_base
        scan_len = size if size > 0 else 0x2000
        if off < 0 or off + 16 > len(image):
            failures.append(f"{sym}: invalid Image offset {off:#x}")
            continue
        got_list = extract_kcfi_check_hashes(image, off, scan_len, stop_on_ret=False)
        ok = want in got_list
        status = "MATCH" if ok else "MISMATCH"
        found_str = ", ".join(f"{h:#010x}" for h in dict.fromkeys(got_list)) or "NONE"
        print(f"  kCFI-call {sym:52s} @ {off:#010x}: found=[{found_str}] want={want:#010x} -> {status}")
        if not ok:
            failures.append(f"{sym}: want {want:#010x} not in [{found_str}]")

    total = len(EXPECTED_KCFI_HASHES) + len(EXPECTED_TRACEITER_KCFI_HASHES) + len(EXPECTED_CALLSITE_KCFI_HASHES)
    if failures:
        print(f"KCFI GATE FAILED ({len(failures)} mismatches out of {total}):", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        return 1
    print(
        f"KCFI GATE PASSED ({total}/{total} hashes matched: "
        f"{len(EXPECTED_KCFI_HASHES)} inline + {len(EXPECTED_TRACEITER_KCFI_HASHES)} traceiter callbacks "
        f"+ {len(EXPECTED_CALLSITE_KCFI_HASHES)} callsite checks)"
    )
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
    ap.add_argument("--verify-kcfi", action="store_true", help="Verify all 30 critical kCFI hashes (15 inline + 14 traceiter callbacks + 1 callsite)")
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
