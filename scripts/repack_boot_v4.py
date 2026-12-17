"""Repack stock Meizu 21 Pro Boot Header v4 boot.img with a new ARM64 kernel Image.

Automatically strips the stale stock AVB footer/vbmeta tail so Qualcomm ABL never reads
corrupted AVB metadata when the new kernel size differs from stock. Optionally appends a
clean unsigned AVB0 SHA-256 hash footer (--with-unsigned-avb) if ABL expects a valid
AVB footer structure on the boot chain partition.
"""

import argparse
import base64
import hashlib
import json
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


def build_unsigned_avb_boot(
    boot_body: bytes,
    partition_size: int,
    stock: bytes = b"",
    avb_meta: tuple[int, int, bytes] | None = None,
) -> bytes:
    """Append a valid unsigned AVB0 hash descriptor + stock AVB properties + AVBf footer."""
    rb_idx, rb_loc, extra_descs = avb_meta if avb_meta is not None else extract_stock_avb_metadata(stock)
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


def parse_avb_properties(extra_descs: bytes) -> dict[str, str]:
    """Decode tag=0 AvbPropertyDescriptor entries for human-readable inspection."""
    props: dict[str, str] = {}
    pos = 0
    while pos + 16 <= len(extra_descs):
        tag, nb = struct.unpack(">QQ", extra_descs[pos : pos + 16])
        body = extra_descs[pos + 16 : pos + 16 + nb]
        if tag == 0 and len(body) >= 16:
            ksz, vsz = struct.unpack(">QQ", body[:16])
            key = body[16 : 16 + ksz].decode("utf-8", errors="replace")
            val = body[16 + ksz + 1 : 16 + ksz + 1 + vsz].decode("utf-8", errors="replace")
            props[key] = val
        pos += 16 + nb
    return props


def export_template(stock_boot: Path, out_template: Path) -> None:
    """Export minimal (~2.5 KB) Header v4 + AVB0 metadata template without any kernel binary."""
    stock = stock_boot.read_bytes()
    if stock[:8] != b"ANDROID!":
        raise ValueError(f"{stock_boot} does not start with ANDROID! magic")
    hdr_ver = struct.unpack("<I", stock[40:44])[0]
    ksize_old, rsize_old, os_ver, hsize_old = struct.unpack("<IIII", stock[8:24])
    if hdr_ver != 4 or rsize_old != 0 or hsize_old != BOOT_HDR_V4_SIZE:
        raise ValueError(
            f"Unexpected stock boot.img layout: v{hdr_ver}, ramdisk_size={rsize_old}, header_size={hsize_old}"
        )
    rb_idx, rb_loc, extra_descs = extract_stock_avb_metadata(stock)
    if rb_idx == 0 or not extra_descs:
        raise ValueError(f"{stock_boot} does not contain valid stock AVB0 rollback_index / property descriptors")
    tpl = {
        "schema": "meizu21pro-boot-v4-avb0-template/v1",
        "partition_size": len(stock),
        "header_version": hdr_ver,
        "header_size": hsize_old,
        "stock_kernel_size": ksize_old,
        "os_version_raw": f"{os_ver:#010x}",
        "header_v4_b64": base64.b64encode(stock[:BOOT_HDR_V4_SIZE]).decode("ascii"),
        "avb_rollback_index": rb_idx,
        "avb_rollback_index_location": rb_loc,
        "avb_extra_descriptors_b64": base64.b64encode(extra_descs).decode("ascii"),
        "avb_properties": parse_avb_properties(extra_descs),
    }
    out_template.parent.mkdir(parents=True, exist_ok=True)
    out_template.write_text(json.dumps(tpl, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Exported boot v4 + AVB0 template ({out_template.stat().st_size} B) -> {out_template}")
    print(f"  partition_size={len(stock)}, rollback_index={rb_idx}, props={tpl['avb_properties']}")


def repack(
    stock_boot: Path | None,
    kernel_image: Path,
    out_boot: Path,
    with_unsigned_avb: bool,
    boot_template: Path | None = None,
) -> None:
    if boot_template is not None:
        tpl = json.loads(boot_template.read_text(encoding="utf-8"))
        hdr_bytes = base64.b64decode(tpl["header_v4_b64"])
        if len(hdr_bytes) != BOOT_HDR_V4_SIZE or hdr_bytes[:8] != b"ANDROID!":
            raise ValueError(f"Invalid header_v4_b64 in template {boot_template}")
        hdr_ver = struct.unpack("<I", hdr_bytes[40:44])[0]
        ksize_old, rsize_old, _os_ver, hsize_old = struct.unpack("<IIII", hdr_bytes[8:24])
        if hdr_ver != 4 or rsize_old != 0 or hsize_old != BOOT_HDR_V4_SIZE:
            raise ValueError(f"Unexpected template boot layout: v{hdr_ver}, ramdisk={rsize_old}, hdr={hsize_old}")
        partition_size = int(tpl["partition_size"])
        avb_meta: tuple[int, int, bytes] | None = (
            int(tpl["avb_rollback_index"]),
            int(tpl["avb_rollback_index_location"]),
            base64.b64decode(tpl["avb_extra_descriptors_b64"]),
        )
        stock = b""
    else:
        assert stock_boot is not None
        stock = stock_boot.read_bytes()
        if stock[:8] != b"ANDROID!":
            raise ValueError(f"{stock_boot} does not start with ANDROID! magic")
        hdr_ver = struct.unpack("<I", stock[40:44])[0]
        ksize_old, rsize_old, _os_ver, hsize_old = struct.unpack("<IIII", stock[8:24])
        if hdr_ver != 4 or rsize_old != 0 or hsize_old != BOOT_HDR_V4_SIZE:
            raise ValueError(
                f"Unexpected stock boot.img layout: v{hdr_ver}, ramdisk_size={rsize_old}, header_size={hsize_old}"
            )
        hdr_bytes = stock[:BOOT_HDR_V4_SIZE]
        partition_size = len(stock)
        avb_meta = None

    kernel = kernel_image.read_bytes()
    if len(kernel) < 0x40 or kernel[0x38:0x3C] != b"ARM\x64":
        raise ValueError(f"{kernel_image} is not an uncompressed ARM64 kernel Image (missing ARM\\x64 magic @ 0x38)")

    # Build fresh Boot Header v4 preserving os_version, cmdline, and header_size, with signature_size=0
    hdr = bytearray(PAGE_SIZE)
    hdr[:BOOT_HDR_V4_SIZE] = hdr_bytes
    struct.pack_into("<I", hdr, 8, len(kernel))   # kernel_size
    struct.pack_into("<I", hdr, 12, 0)            # ramdisk_size = 0
    struct.pack_into("<I", hdr, 1580, 0)          # signature_size = 0 (strip GKI v4 boot sig if any)

    kernel_padded_len = align_up(len(kernel), PAGE_SIZE)
    boot_body = bytes(hdr) + kernel + b"\x00" * (kernel_padded_len - len(kernel))

    if len(boot_body) > partition_size - 4096:
        raise ValueError(f"New boot body ({len(boot_body)} bytes) too large for stock partition ({partition_size} bytes)")

    if with_unsigned_avb:
        final_bytes = build_unsigned_avb_boot(boot_body, partition_size, stock=stock, avb_meta=avb_meta)
        mode = f"unsigned AVB0 SHA256 footer + stock AVB props (padded to {partition_size}B)"
    else:
        final_bytes = boot_body
        mode = f"clean stripped Header v4 (no stale AVB footer, {len(final_bytes)}B)"

    out_boot.parent.mkdir(parents=True, exist_ok=True)
    out_boot.write_bytes(final_bytes)
    print(f"Repacked {out_boot}")
    print(f"  stock kernel_size={ksize_old} -> new kernel_size={len(kernel)}")
    print(f"  mode: {mode}")


def verify_boot(boot_path: Path, boot_template: Path) -> None:
    """Verify repacked boot.img matches Header v4, AVB0 rollback/SPL properties, and SHA-256 digest."""
    tpl = json.loads(boot_template.read_text(encoding="utf-8"))
    raw = boot_path.read_bytes()
    want_part_sz = int(tpl["partition_size"])
    if len(raw) != want_part_sz:
        raise ValueError(f"Partition size mismatch: got {len(raw)}, want {want_part_sz}")
    if raw[:8] != b"ANDROID!":
        raise ValueError("Missing ANDROID! magic")
    ksize, rsize, os_ver, hsize = struct.unpack_from("<4I", raw, 8)
    hdr_ver = struct.unpack_from("<I", raw, 40)[0]
    sig_size = struct.unpack_from("<I", raw, 1580)[0]
    if hdr_ver != 4 or rsize != 0 or hsize != BOOT_HDR_V4_SIZE or sig_size != 0:
        raise ValueError(f"Bad Boot Header v4 fields: hdr_ver={hdr_ver}, rsize={rsize}, hsize={hsize}, sig={sig_size}")
    want_os_ver = int(tpl["os_version_raw"], 16)
    if os_ver != want_os_ver:
        raise ValueError(f"os_version mismatch: got {os_ver:#010x}, want {want_os_ver:#010x}")
    if raw[PAGE_SIZE + 0x38 : PAGE_SIZE + 0x3C] != b"ARM\x64":
        raise ValueError("Embedded kernel missing ARM64 magic @ 0x38")

    footer = raw[-64:]
    fmagic, _fmaj, _fmin, orig_img_sz, vb_off, vb_sz = struct.unpack_from(">4sIIQQQ", footer, 0)
    if fmagic != b"AVBf":
        raise ValueError(f"Missing AVBf footer magic: {fmagic!r}")
    expected_body_sz = PAGE_SIZE + align_up(ksize, PAGE_SIZE)
    if orig_img_sz != expected_body_sz:
        raise ValueError(f"AVBf original_image_size ({orig_img_sz}) != boot body ({expected_body_sz})")
    vb = raw[vb_off : vb_off + vb_sz]
    if vb[:4] != b"AVB0":
        raise ValueError("Missing AVB0 header")

    rb_idx, rb_loc, extra_descs = extract_stock_avb_metadata(raw)
    want_rb = int(tpl["avb_rollback_index"])
    want_rb_loc = int(tpl["avb_rollback_index_location"])
    want_extra = base64.b64decode(tpl["avb_extra_descriptors_b64"])
    if rb_idx != want_rb or rb_loc != want_rb_loc:
        raise ValueError(f"AVB0 rollback mismatch: got ({rb_idx}, {rb_loc}), want ({want_rb}, {want_rb_loc})")
    if extra_descs != want_extra:
        raise ValueError("AVB0 property descriptors do not match stock template")

    # Verify AvbHashDescriptor SHA-256 against actual boot_body
    auth_sz, aux_sz = struct.unpack(">QQ", vb[12:28])
    desc_off, desc_sz = struct.unpack(">QQ", vb[96:112])
    aux = vb[256 + auth_sz : 256 + auth_sz + aux_sz]
    pos, end = desc_off, desc_off + desc_sz
    hash_verified = False
    while pos + 16 <= end:
        tag, nb = struct.unpack(">QQ", aux[pos : pos + 16])
        if tag == 2:
            body = aux[pos + 16 : pos + 16 + nb]
            img_sz, alg_raw, pname_len, salt_len, digest_len = struct.unpack_from(">Q32sIII", body, 0)
            alg = alg_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
            off = 116
            pname = body[off : off + pname_len]
            off += pname_len
            salt = body[off : off + salt_len]
            off += salt_len
            digest = body[off : off + digest_len]
            actual = hashlib.sha256(salt + raw[:img_sz]).digest()
            if img_sz != orig_img_sz or alg != "sha256" or pname != b"boot" or digest != actual:
                raise ValueError(f"AVB0 hash verification failed (alg={alg}, img_sz={img_sz})")
            hash_verified = True
        pos += 16 + nb
    if not hash_verified:
        raise ValueError("AVB0 missing AvbHashDescriptor (tag=2)")

    props = parse_avb_properties(extra_descs)
    print(
        f"AVB0 BOOT GATE PASSED: {boot_path.name} "
        f"(size={len(raw)}B, kernel={ksize}B, rollback={rb_idx}, SPL={props.get('com.android.build.boot.security_patch')})"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Repack Meizu 21 Pro boot.img (Header v4) with new ARM64 Image.")
    ap.add_argument("--stock-boot", type=Path, default=ROOT / "output" / "boot.img", help="Stock boot.img path")
    ap.add_argument(
        "--boot-template",
        type=Path,
        default=None,
        help="Lightweight JSON Header v4 + AVB0 metadata template (replaces --stock-boot in CI)",
    )
    ap.add_argument(
        "--export-template",
        type=Path,
        default=None,
        help="Extract minimal Header v4 + AVB0 JSON template from --stock-boot and exit",
    )
    ap.add_argument(
        "--verify-boot",
        type=Path,
        default=None,
        help="Verify a repacked boot.img against --boot-template (size, Header v4, AVB0 SPL & SHA-256)",
    )
    ap.add_argument("--kernel", type=Path, help="Compiled ARM64 Image (after KPM patch_linux)")
    ap.add_argument("--out", type=Path, help="Output repacked boot.img path")
    ap.add_argument(
        "--with-unsigned-avb",
        action="store_true",
        help="Append a clean unsigned AVB0 SHA256 hash footer (use only if ABL rejects footer-less boot.img)",
    )
    args = ap.parse_args()
    if args.export_template is not None:
        export_template(args.stock_boot, args.export_template)
        return
    if args.verify_boot is not None:
        tpl_path = args.boot_template or (ROOT / "specs" / "meizu21pro-12.7.0.0A-boot-v4-template.json")
        verify_boot(args.verify_boot, tpl_path)
        return
    if args.kernel is None or args.out is None:
        ap.error("--kernel and --out are required unless --export-template or --verify-boot is specified.")
    repack(args.stock_boot, args.kernel, args.out, args.with_unsigned_avb, boot_template=args.boot_template)


if __name__ == "__main__":
    main()
