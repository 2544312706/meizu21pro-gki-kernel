"""Verify compiled kernel .config satisfies all Meizu 21 Pro 12.7.0.0A GKI invariants."""

import argparse
import sys
from pathlib import Path

REQUIRED = {
    # BakaSU + SUSFS (SUSFS inline hook choice; KALLSYMS_ALL avoids static_export_check edits)
    "CONFIG_KSU": "y",
    "CONFIG_KSU_MULTI_MANAGER_SUPPORT": "y",
    "CONFIG_KSU_SUSFS": "y",
    "CONFIG_KSU_TRACEPOINT_HOOK": "n",
    "CONFIG_KSU_MANUAL_HOOK": "n",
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
    # Must be disabled (system_dlkm sigs, custom exports, mm_struct/PG_* alignment, external Wi-Fi & stock ZRAM)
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
    # Must stay disabled on GKI (break sched/cgroup/sk_buff KMI CRCs)
    "CONFIG_CFS_BANDWIDTH": "n",
    "CONFIG_CGROUP_PIDS": "n",
    "CONFIG_BRIDGE_NETFILTER": "n",
    # Stock memory / storage runtime deps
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

DROIDSPACES_REQUIRED = {
    # Droidspaces (GKI kABI-safe containerization; paired with patches/10-droidspaces-sysvipc-kabi.patch)
    "CONFIG_SYSVIPC": "y",
    "CONFIG_POSIX_MQUEUE": "y",
    "CONFIG_IPC_NS": "y",
    "CONFIG_PID_NS": "y",
    "CONFIG_USER_NS": "y",
    "CONFIG_DEVTMPFS": "y",
    "CONFIG_DEVTMPFS_MOUNT": "n",
    "CONFIG_NETFILTER_XT_MATCH_ADDRTYPE": "y",
    "CONFIG_IP6_NF_NAT": "y",
    "CONFIG_IP6_NF_TARGET_MASQUERADE": "y",
    "CONFIG_MACVLAN": "y",
    "CONFIG_IP_SET": "y",
    "CONFIG_IP_SET_HASH_IP": "y",
    "CONFIG_IP_SET_HASH_NET": "y",
    "CONFIG_NETFILTER_XT_SET": "y",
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
    ap = argparse.ArgumentParser(description="Verify generated kernel .config against Meizu 21 Pro GKI invariants.")
    ap.add_argument("config_path", type=Path, help="Path to generated kernel .config")
    ap.add_argument("--with-droidspaces", action="store_true", help="Also enforce Droidspaces GKI kABI-safe Kconfig invariants")
    args = ap.parse_args()

    cfg = parse_config(args.config_path)
    expected = dict(REQUIRED)
    if args.with_droidspaces:
        expected.update(DROIDSPACES_REQUIRED)
    failures = []
    for k, want in expected.items():
        got = cfg.get(k, "n")
        if got != want:
            failures.append((k, got, want))

    if failures:
        print(f"KCONFIG GATE FAILED ({len(failures)} violations):")
        for k, got, want in failures:
            print(f"  {k}: got={got!r}, want={want!r}")
        sys.exit(1)
    mode = "with Droidspaces" if args.with_droidspaces else "base (no Droidspaces)"
    print(f"KCONFIG GATE PASSED ({len(expected)}/{len(expected)} invariants satisfied, {mode})")


if __name__ == "__main__":
    main()
