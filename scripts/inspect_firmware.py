"""Inspect Meizu 21 Pro OTA zip metadata, Android Boot v4 headers, IKCONFIG, and AVB vbmeta."""

import argparse
import gzip
import re
import struct
import zipfile
from pathlib import Path

from erofs_reader import decompress_lz4_legacy, parse_cpio

ROOT = Path(__file__).resolve().parent.parent


def parse_avb_vbmeta(data: bytes, label: str) -> None:
    if len(data) < 256 or data[:4] != b"AVB0":
        print(f"  [AVB {label}] Not AVB0")
        return
    (
        req_maj,
        req_min,
        auth_size,
        _aux_size,
        algo_type,
        _ho,
        _hs,
        _so,
        _ss,
        _po,
        _ps,
        _pmo,
        _pms,
        desc_off,
        desc_size,
        rollback_idx,
        flags,
        rollback_loc,
    ) = struct.unpack(">IIQQIQQQQQQQQQQQII", data[4:128])
    release = data[128:176].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    algos = {0: "NONE", 1: "SHA256_RSA2048", 2: "SHA256_RSA4096", 5: "SHA512_RSA4096"}
    print(
        f"  [AVB {label}] avb={req_maj}.{req_min}, algo={algos.get(algo_type, algo_type)}, "
        f"flags={flags:#x}, rollback_idx={rollback_idx}, loc={rollback_loc}, release='{release}'"
    )
    pos = 256 + auth_size + desc_off
    end = pos + desc_size
    while pos + 16 <= end and pos + 16 <= len(data):
        tag, num_bytes = struct.unpack(">QQ", data[pos : pos + 16])
        body = data[pos + 16 : pos + 16 + num_bytes]
        if tag == 0:
            klen, vlen = struct.unpack(">QQ", body[:16])
            k = body[16 : 16 + klen].decode("utf-8", errors="replace")
            v = body[16 + klen + 1 : 16 + klen + 1 + vlen].decode("utf-8", errors="replace")
            print(f"    - Prop: {k} = {v}")
        elif tag == 2:
            img_size = struct.unpack(">Q", body[:8])[0]
            alg = body[8:40].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
            plen = struct.unpack(">I", body[40:44])[0]
            pname = body[116 : 116 + plen].decode("utf-8", errors="replace")
            print(f"    - Hash: partition={pname}, img_size={img_size}, alg={alg}")
        elif tag == 4:
            rloc, plen, pklen = struct.unpack(">III", body[:12])
            pname = body[76 : 76 + plen].decode("utf-8", errors="replace")
            print(f"    - Chain: partition={pname}, rollback_loc={rloc}, pk_len={pklen}")
        pos += 16 + num_bytes


def parse_avb_footer(data: bytes, label: str) -> None:
    if len(data) < 64 or data[-64:-60] != b"AVBf":
        return
    maj, min_, orig_sz, voff, vsz = struct.unpack(">IIQQQ", data[-60:-28])
    print(f"  [AVB Footer] v{maj}.{min_}, orig_size={orig_sz}, vbmeta_off={voff}, vbmeta_size={vsz}")
    if 0 < voff < len(data):
        parse_avb_vbmeta(data[voff : voff + vsz], f"{label} embedded")


def extract_kernel_and_ikconfig(boot_img: Path) -> tuple[bytes, str]:
    data = boot_img.read_bytes()
    if data[:8] != b"ANDROID!":
        raise ValueError(f"{boot_img} is not an Android boot image")
    ksize, _rsize, _os_ver, hsize = struct.unpack("<IIII", data[8:24])
    k_off = ((hsize + 4095) // 4096) * 4096
    raw = data[k_off : k_off + ksize]
    st = raw.find(b"IKCFG_ST")
    ed = raw.find(b"IKCFG_ED", st) if st != -1 else -1
    cfg = gzip.decompress(raw[st + 8 : ed]).decode("utf-8", errors="replace") if (st != -1 and ed != -1) else ""
    return raw, cfg


def inspect_boot(path: Path) -> None:
    print(f"\n=== {path.name} ({path.stat().st_size} bytes) ===")
    data = path.read_bytes()
    if data[:8] != b"ANDROID!":
        print("  Not ANDROID! boot image")
        return
    hdr_ver = struct.unpack("<I", data[40:44])[0]
    ksize, rsize, os_ver, hsize = struct.unpack("<IIII", data[8:24])
    os_a, os_b, os_c = (os_ver >> 25) & 0x7F, (os_ver >> 18) & 0x7F, (os_ver >> 11) & 0x7F
    py, pm = ((os_ver >> 4) & 0x7F) + 2000, os_ver & 0xF
    sig_size = struct.unpack("<I", data[1580:1584])[0] if hdr_ver == 4 else 0
    print(
        f"  header_v{hdr_ver}, kernel_size={ksize}, ramdisk_size={rsize}, "
        f"os={os_a}.{os_b}.{os_c}, patch={py:04d}-{pm:02d}, sig_size={sig_size}"
    )
    if ksize > 0:
        raw, cfg = extract_kernel_and_ikconfig(path)
        for b in sorted(set(re.findall(rb"Linux version [^\x00\r\n]{10,300}", raw))):
            print("  Banner:", b.decode("utf-8", errors="replace"))
        if cfg:
            watch = (
                "CONFIG_MODVERSIONS",
                "CONFIG_MODULE_SIG",
                "CONFIG_MODULE_SIG_FORCE",
                "CONFIG_MODULE_SIG_PROTECT",
                "CONFIG_LTO_NONE",
                "CONFIG_CFI_CLANG",
                "CONFIG_KASAN_HW_TAGS",
                "CONFIG_KPROBES",
                "CONFIG_KALLSYMS_ALL",
                "CONFIG_TRIM_UNUSED_KSYMS",
                "CONFIG_ZRAM",
                "CONFIG_CFG80211",
                "CONFIG_ANDROID_VENDOR_OEM_DATA",
                "CONFIG_DEBUG_INFO_BTF",
            )
            print("  Key IKCONFIG:")
            for line in cfg.splitlines():
                for key in watch:
                    if line.startswith(key + "=") or line.startswith("# " + key + " "):
                        print("   ", line)
    if rsize > 0:
        r_off = ((hsize + 4095) // 4096) * 4096 + ((ksize + 4095) // 4096) * 4096
        files = parse_cpio(decompress_lz4_legacy(data[r_off : r_off + rsize]))
        print(f"  Ramdisk entries: {len(files)} (has /init={'init' in files})")
    parse_avb_footer(data, path.name)


def main() -> None:
    ap = argparse.ArgumentParser(description="Inspect Meizu 21 Pro firmware package and unpacked images.")
    ap.add_argument("--zip", type=Path, default=ROOT / "12.7.0.0.zip", help="Path to OTA zip archive")
    ap.add_argument("--output-dir", type=Path, default=ROOT / "output", help="Directory containing unpacked *.img")
    args = ap.parse_args()

    if args.zip.exists():
        print(f"=== OTA Archive: {args.zip.name} ===")
        with zipfile.ZipFile(args.zip, "r") as zf:
            for member in ("META-INF/com/android/metadata", "META-INF/sw_version"):
                if member in zf.namelist():
                    print(f"-- {member} --\n{zf.read(member).decode('utf-8', errors='replace').strip()}")

    for img in ("boot.img", "init_boot.img"):
        p = args.output_dir / img
        if p.exists():
            inspect_boot(p)
    for vb in ("vbmeta.img", "vbmeta_system.img"):
        p = args.output_dir / vb
        if p.exists():
            print(f"\n=== {vb} ===")
            parse_avb_vbmeta(p.read_bytes(), vb)


if __name__ == "__main__":
    main()
