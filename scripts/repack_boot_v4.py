"""Repack stock Meizu 21 Pro Boot Header v4 boot.img with a new ARM64 kernel Image.

Automatically strips the stale stock AVB footer/vbmeta tail so Qualcomm ABL never reads
corrupted AVB metadata when the new kernel size differs from stock. Optionally appends a
clean unsigned AVB0 SHA-256 hash footer (--with-unsigned-avb) if ABL expects a valid
AVB footer structure on the boot chain partition.
"""

import argparse
import hashlib
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE_SIZE = 4096
BOOT_HDR_V4_SIZE = 1584


def align_up(val: int, align: int) -> int:
    return ((val + align - 1) // align) * align


def extract_stock_avb_metadata(stock: bytes) -> tuple[int, int, bytes]:
    """Extract (rollback_index, rollback_index_location, extra_descriptors) from stock AVB0 footer.

    Preserving stock rollback_index and AvbPropertyDescriptors (especially
    com.android.build.boot.os_version and com.android.build.boot.security_patch)
    is mandatory on Meizu 21 Pro / Android 14: ABL passes the footer SPL to QTEE
    KeyMint, and omitting security_patch drops SPL from 0x297A (2023-10-05) to
    0x17A (2023-10-00), causing KeyMint to refuse metadata-key unwrap and
    fs_mgr_mount_all to fall back to Recovery.
    """
    if len(stock) < 64 or stock[-64:-60] != b"AVBf":
        return 0, 0, b""
    _, _, _, _, vb_off, vb_sz = struct.unpack(">4sIIQQQ", stock[-64:-28])
    if vb_off + vb_sz > len(stock) - 64 or stock[vb_off : vb_off + 4] != b"AVB0":
        return 0, 0, b""
    vb = stock[vb_off : vb_off + vb_sz]
    auth_sz, aux_sz = struct.unpack(">QQ", vb[12:28])
    desc_off, desc_sz = struct.unpack(">QQ", vb[96:112])
    rb_idx, _flags, rb_loc = struct.unpack(">QII", vb[112:128])
    aux = vb[256 + auth_sz : 256 + auth_sz + aux_sz]
    extra = bytearray()
    pos = desc_off
    end = desc_off + desc_sz
    while pos + 16 <= end:
        tag, nb = struct.unpack(">QQ", aux[pos : pos + 16])
        entry = aux[pos : pos + 16 + nb]
        if tag != 2:  # Preserve all non-hash descriptors (e.g. AvbPropertyDescriptor tag=0)
            extra.extend(entry)
        pos += 16 + nb
    return rb_idx, rb_loc, bytes(extra)


def build_unsigned_avb_boot(boot_body: bytes, partition_size: int, stock: bytes = b"") -> bytes:
    """Append a valid unsigned AVB0 hash descriptor + stock AVB properties + AVBf footer."""
    rb_idx, rb_loc, extra_descs = extract_stock_avb_metadata(stock)
    salt = hashlib.sha256(b"meizu21pro-sukisu-gki-boot").digest()
    digest = hashlib.sha256(salt + boot_body).digest()
    part_name = b"boot"
    hash_alg = b"sha256" + b"\x00" * 26

    # AvbHashDescriptor (tag=2): 116-byte fixed body + part_name + salt + digest, 8B padded
    desc_fixed = struct.pack(
        ">Q32sIIII60s",
        len(boot_body),
        hash_alg,
        len(part_name),
        len(salt),
        len(digest),
        0,  # flags
        b"\x00" * 60,
    )
    desc_payload = desc_fixed + part_name + salt + digest
    pad_len = align_up(len(desc_payload), 8) - len(desc_payload)
    desc_payload += b"\x00" * pad_len
    hash_descriptor = struct.pack(">QQ", 2, len(desc_payload)) + desc_payload

    all_descriptors = hash_descriptor + extra_descs
    aux_block = all_descriptors + b"\x00" * (align_up(len(all_descriptors), 64) - len(all_descriptors))

    # 256-byte AvbVBMetaImageHeader (algo=0 NONE, flags=0, preserving stock rollback_index)
    release = b"avbtool 1.3.0"
    release_padded = release + b"\x00" * (48 - len(release))
    header = struct.pack(
        ">4sIIQQIQQQQQQQQQQQII48s80s",
        b"AVB0",
        1,  # required_libavb_version_major
        0,  # required_libavb_version_minor
        0,  # authentication_data_block_size
        len(aux_block),  # auxiliary_data_block_size
        0,  # algorithm_type = NONE
        0, 0,  # hash offset/size
        0, 0,  # sig offset/size
        0, 0,  # pk offset/size
        0, 0,  # pk_meta offset/size
        0, len(all_descriptors),  # descriptors offset/size
        rb_idx,  # rollback_index (preserved from stock)
        0,  # flags
        rb_loc,  # rollback_index_location
        release_padded,
        b"\x00" * 80,
    )
    assert len(header) == 256
    vbmeta_blob = header + aux_block
    vbmeta_offset = align_up(len(boot_body), PAGE_SIZE)
    vbmeta_end = vbmeta_offset + len(vbmeta_blob)
    if vbmeta_end + 64 > partition_size:
        raise ValueError(f"Repacked boot + AVB ({vbmeta_end + 64}) exceeds partition size ({partition_size})")

    footer = struct.pack(
        ">4sIIQQQ28s",
        b"AVBf",
        1,  # version_major
        0,  # version_minor
        len(boot_body),  # original_image_size
        vbmeta_offset,
        len(vbmeta_blob),
        b"\x00" * 28,
    )
    assert len(footer) == 64

    out = bytearray(partition_size)
    out[0 : len(boot_body)] = boot_body
    out[vbmeta_offset : vbmeta_offset + len(vbmeta_blob)] = vbmeta_blob
    out[partition_size - 64 : partition_size] = footer
    return bytes(out)


def repack(stock_boot: Path, kernel_image: Path, out_boot: Path, with_unsigned_avb: bool) -> None:
    stock = stock_boot.read_bytes()
    if stock[:8] != b"ANDROID!":
        raise ValueError(f"{stock_boot} does not start with ANDROID! magic")
    hdr_ver = struct.unpack("<I", stock[40:44])[0]
    ksize_old, rsize_old, _os_ver, hsize_old = struct.unpack("<IIII", stock[8:24])
    if hdr_ver != 4 or rsize_old != 0 or hsize_old != BOOT_HDR_V4_SIZE:
        raise ValueError(
            f"Unexpected stock boot.img layout: v{hdr_ver}, ramdisk_size={rsize_old}, header_size={hsize_old}"
        )

    kernel = kernel_image.read_bytes()
    if len(kernel) < 0x40 or kernel[0x38:0x3C] != b"ARM\x64":
        raise ValueError(f"{kernel_image} is not an uncompressed ARM64 kernel Image (missing ARM\\x64 magic @ 0x38)")

    # Build fresh Boot Header v4 preserving os_version, cmdline, and header_size, with signature_size=0
    hdr = bytearray(PAGE_SIZE)
    hdr[:BOOT_HDR_V4_SIZE] = stock[:BOOT_HDR_V4_SIZE]
    struct.pack_into("<I", hdr, 8, len(kernel))   # kernel_size
    struct.pack_into("<I", hdr, 12, 0)            # ramdisk_size = 0
    struct.pack_into("<I", hdr, 1580, 0)          # signature_size = 0 (strip GKI v4 boot sig if any)

    kernel_padded_len = align_up(len(kernel), PAGE_SIZE)
    boot_body = bytes(hdr) + kernel + b"\x00" * (kernel_padded_len - len(kernel))

    partition_size = len(stock)
    if len(boot_body) > partition_size - 4096:
        raise ValueError(f"New boot body ({len(boot_body)} bytes) too large for stock partition ({partition_size} bytes)")

    if with_unsigned_avb:
        final_bytes = build_unsigned_avb_boot(boot_body, partition_size, stock=stock)
        mode = f"unsigned AVB0 SHA256 footer + stock AVB props (padded to {partition_size}B)"
    else:
        final_bytes = boot_body
        mode = f"clean stripped Header v4 (no stale AVB footer, {len(final_bytes)}B)"

    out_boot.parent.mkdir(parents=True, exist_ok=True)
    out_boot.write_bytes(final_bytes)
    print(f"Repacked {out_boot}")
    print(f"  stock kernel_size={ksize_old} -> new kernel_size={len(kernel)}")
    print(f"  mode: {mode}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Repack Meizu 21 Pro boot.img (Header v4) with new ARM64 Image.")
    ap.add_argument("--stock-boot", type=Path, default=ROOT / "output" / "boot.img", help="Stock boot.img path")
    ap.add_argument("--kernel", type=Path, required=True, help="Compiled ARM64 Image (after KPM patch_linux)")
    ap.add_argument("--out", type=Path, required=True, help="Output repacked boot.img path")
    ap.add_argument(
        "--with-unsigned-avb",
        action="store_true",
        help="Append a clean unsigned AVB0 SHA256 hash footer (use only if ABL rejects footer-less boot.img)",
    )
    args = ap.parse_args()
    repack(args.stock_boot, args.kernel, args.out, args.with_unsigned_avb)


if __name__ == "__main__":
    main()
