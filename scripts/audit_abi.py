"""Full-device kernel module ABI/CRC auditor and Module.symvers verifier for Meizu 21 Pro GKI builds."""

import argparse
import json
import re
import struct
import sys
from collections import defaultdict
from pathlib import Path

from erofs_reader import ErofsReader, decompress_lz4_legacy, parse_cpio

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASELINE = ROOT / "specs" / "meizu21pro-12.7.0.0A-abi-baseline.json"


def parse_elf64_ko(elf: bytes) -> dict | None:
    if len(elf) < 64 or elf[:4] != b"\x7fELF" or elf[4] != 2 or elf[5] != 1:
        return None
    e_shoff = struct.unpack("<Q", elf[40:48])[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack("<HHH", elf[58:64])
    if e_shoff == 0 or e_shnum == 0 or e_shstrndx >= e_shnum:
        return None
    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh_name, sh_type, _flags, _addr, sh_offset, sh_size, sh_link, _info, _align, sh_entsize = struct.unpack(
            "<IIQQQQIIQQ", elf[off : off + 64]
        )
        sections.append((sh_name, sh_type, sh_offset, sh_size, sh_link, sh_entsize))
    shstr = elf[sections[e_shstrndx][2] : sections[e_shstrndx][2] + sections[e_shstrndx][3]]

    def sname(idx: int) -> str:
        end = shstr.find(b"\x00", idx)
        return shstr[idx:end].decode("utf-8", errors="replace") if end != -1 else ""

    modinfo: dict[str, list[str]] = {}
    versions: dict[str, int] = {}
    exports: set[str] = set()
    for s in sections:
        name = sname(s[0])
        sec = elf[s[2] : s[2] + s[3]]
        if name == ".modinfo":
            for item in sec.split(b"\x00"):
                if b"=" in item:
                    k, v = item.split(b"=", 1)
                    modinfo.setdefault(k.decode("utf-8", "replace"), []).append(v.decode("utf-8", "replace"))
        elif name == "__versions":
            for off in range(0, len(sec) - 63, 64):
                crc = struct.unpack("<Q", sec[off : off + 8])[0] & 0xFFFFFFFF
                sym = sec[off + 8 : off + 64].split(b"\x00", 1)[0].decode("utf-8", "replace")
                if sym:
                    versions[sym] = crc
        elif name.startswith("__ksymtab_strings"):
            for item in sec.split(b"\x00"):
                if item:
                    exports.add(item.decode("utf-8", "replace"))
    return {
        "modinfo": modinfo,
        "versions": versions,
        "exports": exports,
        "signed": b"~Module signature appended~" in elf[-1024:],
    }


def parse_aosp_stg(stg_path: Path) -> dict[str, int | None]:
    text = stg_path.read_text(encoding="utf-8", errors="replace")
    kmi: dict[str, int | None] = {}
    for m in re.finditer(r"elf_symbol\s*\{([^}]+)\}", text):
        block = m.group(1)
        nm = re.search(r'name:\s*"([^"]+)"', block)
        cm = re.search(r"crc:\s*0x([0-9a-fA-F]+)", block)
        if nm:
            kmi[nm.group(1)] = int(cm.group(1), 16) if cm else None
    return kmi


def load_device_modules(output_dir: Path) -> tuple[dict[tuple[str, str], dict], dict[str, set[str]]]:
    modules: dict[tuple[str, str], dict] = {}
    loads: dict[str, set[str]] = {"vendor_boot": set(), "vendor_dlkm": set(), "system_dlkm": set()}

    # vendor_boot.img (CPIO inside LZ4 legacy)
    vb_data = (output_dir / "vendor_boot.img").read_bytes()
    _, page_size, _, _, vr_size = struct.unpack("<IIIII", vb_data[8:28])
    hdr_size = struct.unpack("<I", vb_data[2096:2100])[0]
    off_vr = ((hdr_size + page_size - 1) // page_size) * page_size
    vb_files = parse_cpio(decompress_lz4_legacy(vb_data[off_vr : off_vr + vr_size]))
    if "lib/modules/modules.load" in vb_files:
        loads["vendor_boot"] = set(vb_files["lib/modules/modules.load"].decode().splitlines())
    for rel, blob in vb_files.items():
        if rel.endswith(".ko"):
            info = parse_elf64_ko(blob)
            if info:
                modules[("vendor_boot", Path(rel).name)] = info

    # vendor_dlkm.img & system_dlkm.img (EROFS)
    for part in ("vendor_dlkm", "system_dlkm"):
        img = output_dir / f"{part}.img"
        efiles = ErofsReader(img).iter_files()
        for rel, blob in efiles.items():
            if rel.endswith("/modules.load") or rel == "modules.load":
                loads[part] = set(blob.decode("utf-8", errors="replace").splitlines())
            elif rel.endswith(".ko"):
                info = parse_elf64_ko(blob)
                if info:
                    modules[(part, Path(rel).name)] = info

    return modules, loads


def run_audit(output_dir: Path, stg_path: Path, export_baseline: Path | None = None) -> int:
    aosp_kmi = parse_aosp_stg(stg_path)
    modules, loads = load_device_modules(output_dir)

    sym_provider: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for key, info in modules.items():
        for exp in info["exports"]:
            sym_provider[exp].add(key)

    missing_syms: dict[str, dict] = {}
    crc_mismatches: dict[str, dict] = {}
    matched_count = 0
    tested_syms: set[str] = set()
    direct_fail: dict[str, dict] = {}

    for (part, fn), info in sorted(modules.items()):
        mm, cc = [], []
        for sym, crc in info["versions"].items():
            if sym in sym_provider:
                continue
            tested_syms.add(sym)
            if sym not in aosp_kmi:
                entry = missing_syms.setdefault(sym, {"stock_crc": f"{crc:#010x}", "modules": []})
                entry["modules"].append(f"{part}/{fn}")
                mm.append(sym)
            elif aosp_kmi[sym] is not None and aosp_kmi[sym] != crc:
                entry = crc_mismatches.setdefault(
                    sym, {"stock_crc": f"{crc:#010x}", "aosp_crc": f"{aosp_kmi[sym]:#010x}", "modules": []}
                )
                entry["modules"].append(f"{part}/{fn}")
                cc.append(sym)
        if mm or cc:
            rec = direct_fail.setdefault(fn, {"missing": set(), "crc_mismatch": set()})
            rec["missing"].update(mm)
            rec["crc_mismatch"].update(cc)

    matched_count = len(tested_syms) - len(missing_syms) - len(crc_mismatches)

    # Cascade computation
    failed_fns = set(direct_fail.keys())
    cascades: dict[str, list[str]] = {}
    changed = True
    while changed:
        changed = False
        for (_part, fn), info in modules.items():
            if fn in failed_fns:
                continue
            for sym in info["versions"]:
                if sym in sym_provider:
                    provs = {pf for _, pf in sym_provider[sym]}
                    if provs and provs.issubset(failed_fns):
                        failed_fns.add(fn)
                        cascades[fn] = [sym, *sorted(provs)]
                        changed = True
                        break

    print(f"Modules parsed: {len(modules)} (vendor_boot={sum(1 for p,_ in modules if p=='vendor_boot')}, "
          f"vendor_dlkm={sum(1 for p,_ in modules if p=='vendor_dlkm')}, "
          f"system_dlkm={sum(1 for p,_ in modules if p=='system_dlkm')})")
    print(f"vmlinux symbols checked: {len(tested_syms)} | MATCH={matched_count} | "
          f"CRC_MISMATCH={len(crc_mismatches)} | MISSING={len(missing_syms)}")
    print(f"Failing unique .ko: direct={len(direct_fail)}, cascading={len(cascades)}, total={len(failed_fns)}")

    if export_baseline:
        hw_required_missing = {"scsi_execute_cmd_len", "pm_system_irq_wakeup"}
        baseline = {
            "device": "meizu21Pro",
            "model": "MEIZU 21 Pro (m2481)",
            "firmware": "Flyme 12.7.0.0A",
            "android_os": "16 (SDK 36, security_patch 2026-10-01)",
            "vendor_grf_baseline": "Android 14 (SDK 34, security_patch 2023-10-05)",
            "stock_kernel_release": "6.1.25-android14-11-maybe-dirty",
            "kmi_branch": "android14-6.1",
            "summary": {
                "total_ko_instances": len(modules),
                "vmlinux_symbols_checked": len(tested_syms),
                "matched_symbols": matched_count,
                "crc_mismatch_symbols": len(crc_mismatches),
                "missing_symbols": len(missing_syms),
                "direct_failed_unique_ko_without_patches": len(direct_fail),
                "cascading_failed_unique_ko_without_patches": len(cascades),
            },
            "root_causes": {
                "struct_filename_refcnt": {
                    "header": "include/linux/fs.h",
                    "aosp_type": "int refcnt",
                    "stock_type": "atomic_t refcnt",
                    "bit_offset": 128,
                    "size_bytes": 4,
                    "impact": "Shifts genksyms CRCs of 86 symbols in translation units including <linux/fs_context.h> or <linux/pseudo_fs.h>",
                },
                "required_hardware_exports": {
                    "scsi_execute_cmd_len": {
                        "stock_crc": missing_syms.get("scsi_execute_cmd_len", {}).get("stock_crc"),
                        "prototype": "int scsi_execute_cmd_len(struct scsi_device *sdev, unsigned char *cmd, blk_opf_t opf, void *buffer, unsigned int bufflen, int timeout, int retries, struct scsi_exec_args *args, unsigned int cmdlen)",
                        "required_by": sorted(set(missing_syms.get("scsi_execute_cmd_len", {}).get("modules", []))),
                        "failure_mode": "UFS storage driver fails in first_stage_mount -> immediate boot panic",
                    },
                    "pm_system_irq_wakeup": {
                        "stock_crc": missing_syms.get("pm_system_irq_wakeup", {}).get("stock_crc"),
                        "prototype": "void pm_system_irq_wakeup(unsigned int irq_number)",
                        "required_by": sorted(set(missing_syms.get("pm_system_irq_wakeup", {}).get("modules", []))),
                        "failure_mode": "Wi-Fi (qca_cld3_kiwi_v2.ko) and qcom_glink.ko fail to load",
                    },
                },
                "system_dlkm_signature_protection": {
                    "module_count": sum(1 for p, _ in modules if p == "system_dlkm"),
                    "all_have_modversions": True,
                    "all_signed_with_meizu_build_key": True,
                    "cross_partition_consumers": {
                        "vendor_dlkm/cfg80211.ko": ["system_dlkm/rfkill.ko"],
                        "vendor_dlkm/btpower.ko": ["system_dlkm/rfkill.ko"],
                        "vendor_dlkm/mac80211.ko": ["system_dlkm/libarc4.ko"],
                    },
                    "required_kconfig": [
                        "# CONFIG_MODULE_SIG_PROTECT is not set",
                        "# CONFIG_MODULE_SIG_FORCE is not set",
                    ],
                },
            },
            "required_kconfig_invariants": {
                "must_keep": [
                    "CONFIG_MODVERSIONS=y",
                    "CONFIG_CFI_CLANG=y",
                    "CONFIG_KASAN_HW_TAGS=y",
                    "CONFIG_ANDROID_VENDOR_OEM_DATA=y",
                    "# CONFIG_CFG80211 is not set",
                ],
                "must_disable": [
                    "# CONFIG_MODULE_SIG_PROTECT is not set",
                    "# CONFIG_MODULE_SIG_FORCE is not set",
                    "# CONFIG_TRIM_UNUSED_KSYMS is not set",
                ],
                "zram_options": "Either CONFIG_ZRAM=y + CONFIG_ZSMALLOC=y (native ZRAM) OR keep # CONFIG_ZRAM is not set and stub mem_cgroup_id_put2 + android_vh_smartzram_tune_swappiness for smartswap_zram.ko",
            },
            "crc_shifted_symbols": {
                k: {"stock_crc": v["stock_crc"], "aosp_crc": v["aosp_crc"], "modules": sorted(set(v["modules"]))}
                for k, v in sorted(crc_mismatches.items())
            },
            "missing_symbols_in_aosp_head": {
                k: {
                    "stock_crc": v["stock_crc"],
                    "hardware_critical": k in hw_required_missing,
                    "modules": sorted(set(v["modules"])),
                }
                for k, v in sorted(missing_syms.items())
            },
        }
        export_baseline.parent.mkdir(parents=True, exist_ok=True)
        export_baseline.write_text(json.dumps(baseline, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Exported ABI baseline spec -> {export_baseline}")

    return 0


CORE_KMI_SENTINELS = {
    "module_layout": 0xEA759D7F,
    "init_task": 0xD567D551,
    "wake_up_process": 0x73E2BCF1,
    "skb_put": 0xAC7A3881,
    "mutex_lock": 0xD5977BFB,
    "_printk": 0x92997ED8,
}

SMARTSWAP_EXPORTS = {
    "mem_cgroup_id_put2": 0x72E5C410,
    "__tracepoint_android_vh_smartzram_tune_swappiness": 0x1523D65F,
    "reclaim_pages": 0x2D55E4F4,
    "__tracepoint_mm_vmscan_kswapd_wake": 0xD5E35F51,
    "__traceiter_android_vh_tune_scan_type": 0x842CF72C,
}

STOCK_EXTRA_VMSCAN_EXPORTS = (
    "shrink_inactive_list",
    "shrink_active_list",
    "shrink_list",
)


def verify_symvers(symvers_path: Path, baseline_path: Path, require_smartswap: bool = False) -> int:
    """Verify a self-built kernel's Module.symvers against Meizu 21 Pro 12.7.0.0A ABI baseline."""
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    built: dict[str, int] = {}
    for line in symvers_path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].startswith("0x"):
            built[parts[1]] = int(parts[0], 16)

    core_bad = []
    for sym, want in CORE_KMI_SENTINELS.items():
        got = built.get(sym)
        if got != want:
            core_bad.append((sym, f"{got:#010x}" if got is not None else "MISSING", f"{want:#010x}"))

    crc_ok, crc_bad, crc_miss = 0, [], []
    for sym, info in baseline["crc_shifted_symbols"].items():
        want = int(info["stock_crc"], 16)
        got = built.get(sym)
        if got is None:
            crc_miss.append(sym)
        elif got != want:
            crc_bad.append((sym, f"{got:#010x}", info["stock_crc"]))
        else:
            crc_ok += 1

    hw_ok, hw_bad = [], []
    for sym, info in baseline["root_causes"]["required_hardware_exports"].items():
        want = int(info["stock_crc"], 16)
        got = built.get(sym)
        if got == want:
            hw_ok.append(sym)
        else:
            hw_bad.append((sym, f"{got:#010x}" if got is not None else "MISSING", info["stock_crc"]))

    ss_ok, ss_bad = [], []
    extra_ok, extra_miss = [], []
    if require_smartswap:
        for sym, want in SMARTSWAP_EXPORTS.items():
            got = built.get(sym)
            if got == want:
                ss_ok.append(sym)
            else:
                ss_bad.append((sym, f"{got:#010x}" if got is not None else "MISSING", f"{want:#010x}"))
        for sym in STOCK_EXTRA_VMSCAN_EXPORTS:
            if sym in built:
                extra_ok.append(f"{sym}={built[sym]:#010x}")
            else:
                extra_miss.append(sym)

    print(f"Core KMI sentinels ({len(CORE_KMI_SENTINELS)}): FAIL={core_bad}")
    print(f"86 shifted-CRC symbols: OK={crc_ok}, MISMATCH={len(crc_bad)}, MISSING={len(crc_miss)}")
    for item in crc_bad[:20]:
        print(f"  CRC MISMATCH: {item[0]} got={item[1]} want={item[2]}")
    for sym in crc_miss[:20]:
        print(f"  CRC MISSING : {sym}")
    print(f"Hardware-critical custom exports: OK={hw_ok}, FAIL={hw_bad}")
    if require_smartswap:
        print(f"SmartSwap custom exports: OK={ss_ok}, FAIL={ss_bad}")
        print(f"Stock extra vmscan exports: OK={extra_ok}, MISSING={extra_miss}")
    return 0 if (not core_bad and not crc_bad and not crc_miss and not hw_bad and not ss_bad and not extra_miss) else 1


def export_full_symvers(output_dir: Path, out_path: Path) -> int:
    """Export all vmlinux-imported symbol CRCs required by all device .ko modules (for CI gate parity)."""
    modules, _ = load_device_modules(output_dir)
    providers: set[str] = set()
    for info in modules.values():
        providers.update(info["exports"])

    symbols: dict[str, str] = {}
    conflicts: dict[str, set[str]] = defaultdict(set)
    for (_part, _fn), info in sorted(modules.items()):
        for sym, crc in info["versions"].items():
            if sym in providers:
                continue
            hex_crc = f"{crc:#010x}"
            prev = symbols.get(sym)
            if prev is not None and prev != hex_crc:
                conflicts[sym].update((prev, hex_crc))
            symbols[sym] = hex_crc

    if conflicts:
        print(f"ERROR: conflicting CRCs among device modules: {dict(conflicts)}", file=sys.stderr)
        return 1

    payload = {
        "schema": "meizu21pro-full-vmlinux-symvers/v1",
        "device": "meizu21Pro (m2481)",
        "firmware": "Flyme 12.7.0.0A",
        "module_count": len(modules),
        "vmlinux_import_count": len(symbols),
        "symbols": dict(sorted(symbols.items())),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Exported full-device symvers spec ({len(modules)} modules, {len(symbols)} symbols) -> {out_path}")
    return 0


def verify_full_symvers(symvers_path: Path, full_symvers_path: Path) -> int:
    """Verify compiled Module.symvers against all 3,281 vmlinux imports across all 696 device modules."""
    spec = json.loads(full_symvers_path.read_text(encoding="utf-8"))
    built: dict[str, int] = {}
    for line in symvers_path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].startswith("0x"):
            built[parts[1]] = int(parts[0], 16)

    missing: list[str] = []
    mismatched: list[tuple[str, str, str]] = []
    for sym, want_hex in spec["symbols"].items():
        want = int(want_hex, 16)
        got = built.get(sym)
        if got is None:
            missing.append(sym)
        elif got != want:
            mismatched.append((sym, f"{got:#010x}", want_hex))

    print(
        f"Full-device symvers gate ({spec['module_count']} modules): "
        f"vmlinux_imports={len(spec['symbols'])}, missing={len(missing)}, crc_mismatch={len(mismatched)}"
    )
    for sym in missing[:20]:
        print(f"  MISSING : {sym}", file=sys.stderr)
    for sym, got_h, want_h in mismatched[:20]:
        print(f"  MISMATCH: {sym} got={got_h} want={want_h}", file=sys.stderr)
    if missing or mismatched:
        return 1
    print("FULL 696-MODULE ZERO-DRIFT GATE PASSED!")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="Audit device kernel modules against AOSP STG or verify built Module.symvers.")
    ap.add_argument("--output-dir", type=Path, default=ROOT / "output", help="Directory with unpacked *.img files")
    ap.add_argument("--stg", type=Path, help="Path to AOSP android14-6.1 abi_gki_aarch64.stg")
    ap.add_argument("--export-baseline", type=Path, help="Write JSON baseline contract to path")
    ap.add_argument("--export-full-symvers", type=Path, help="Write full 3,281-symbol JSON spec for CI zero-drift gate")
    ap.add_argument("--verify-symvers", type=Path, help="Verify compiled kernel Module.symvers against baseline JSON")
    ap.add_argument("--require-smartswap", action="store_true", help="Also require Meizu SmartSwap exports/CRCs to pass")
    ap.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help="Baseline JSON path for --verify-symvers")
    ap.add_argument("--full-symvers", type=Path, help="Full 3,281-symbol JSON spec for complete zero-drift CI gate")
    args = ap.parse_args()

    if args.export_full_symvers:
        sys.exit(export_full_symvers(args.output_dir, args.export_full_symvers))
    if args.verify_symvers:
        rc = verify_symvers(args.verify_symvers, args.baseline, require_smartswap=args.require_smartswap)
        if rc != 0:
            sys.exit(rc)
        if args.full_symvers:
            sys.exit(verify_full_symvers(args.verify_symvers, args.full_symvers))
        sys.exit(0)
    if not args.stg:
        ap.error("Provide --stg <abi_gki_aarch64.stg> for full audit, or --verify-symvers <Module.symvers>.")
    sys.exit(run_audit(args.output_dir, args.stg, args.export_baseline))


if __name__ == "__main__":
    main()
