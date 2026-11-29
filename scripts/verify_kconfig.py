"""Verify compiled kernel .config satisfies all Meizu 21 Pro 12.7.0.0A SmartSwap + SukiSU + SUSFS + KPM invariants."""

import argparse
import sys
from pathlib import Path

REQUIRED = {
    # SukiSU + SUSFS + KPM
    "CONFIG_KSU": "y",
    "CONFIG_KPM": "y",
    "CONFIG_KSU_SUSFS": "y",
    "CONFIG_KALLSYMS": "y",
    "CONFIG_KALLSYMS_ALL": "y",
    # Core KMI / ABI & stock layout alignment
    "CONFIG_MODVERSIONS": "y",
    "CONFIG_CFI_CLANG": "y",
    "CONFIG_KASAN_HW_TAGS": "y",
    "CONFIG_ANDROID_VENDOR_OEM_DATA": "y",
    "CONFIG_DEBUG_INFO_BTF": "y",
    "CONFIG_TMPFS_XATTR": "y",
    "CONFIG_TMPFS_POSIX_ACL": "y",
    # Must be disabled (system_dlkm sigs, custom exports, mm_struct/PG_* alignment, external Wi-Fi & SmartSwap)
    "CONFIG_LOCALVERSION_AUTO": "n",
    "CONFIG_MODULE_SIG_PROTECT": "n",
    "CONFIG_MODULE_SIG_FORCE": "n",
    "CONFIG_TRIM_UNUSED_KSYMS": "n",
    "CONFIG_DAMON": "n",
    "CONFIG_BLK_CGROUP_IOPRIO": "n",
    "CONFIG_PANIC_ON_OOPS": "n",
    "CONFIG_CFG80211": "n",
    "CONFIG_ZRAM": "n",
    "CONFIG_ZSMALLOC": "n",
    # SmartSwap runtime deps
    "CONFIG_MEMCG": "y",
    "CONFIG_LRU_GEN": "y",
    "CONFIG_LRU_GEN_ENABLED": "y",
    "CONFIG_BLK_DEV_LOOP": "y",
    "CONFIG_MQ_IOSCHED_DEADLINE": "y",
    "CONFIG_F2FS_FS": "y",
    "CONFIG_CRYPTO_LZ4": "y",
    # system_dlkm first-module gate & cross-partition modules MUST stay =m
    "CONFIG_IKHEADERS": "m",
    "CONFIG_CRYPTO_LIB_ARC4": "m",
    "CONFIG_MII": "m",
    "CONFIG_RFKILL": "m",
    "CONFIG_BT": "m",
    "CONFIG_BT_QCA": "m",
    "CONFIG_BT_HCIUART": "m",
}


def parse_config(path: Path) -> dict[str, str]:
    cfg: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("CONFIG_") and "=" in line:
            k, v = line.split("=", 1)
            cfg[k] = v
        elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
            cfg[line[2:].replace(" is not set", "")] = "n"
    return cfg


def main() -> None:
    ap = argparse.ArgumentParser(description="Verify generated kernel .config against Meizu 21 Pro SmartSwap invariants.")
    ap.add_argument("config_path", type=Path, help="Path to generated kernel .config")
    args = ap.parse_args()

    cfg = parse_config(args.config_path)
    failures = []
    for k, want in REQUIRED.items():
        got = cfg.get(k, "n")
        if got != want:
            failures.append((k, got, want))

    if failures:
        print(f"KCONFIG GATE FAILED ({len(failures)} violations):")
        for k, got, want in failures:
            print(f"  {k}: got={got!r}, want={want!r}")
        sys.exit(1)
    print(f"KCONFIG GATE PASSED ({len(REQUIRED)}/{len(REQUIRED)} invariants satisfied)")


if __name__ == "__main__":
    main()
