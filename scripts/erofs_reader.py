"""Pure-Python read-only EROFS extractor supporting Android 4KB LZ4 + ZERO_PADDING images."""

import struct
from pathlib import Path


def lz4_decompress_partial(src: bytes, target_size: int) -> bytes:
    """Decompress raw LZ4 block up to exact target_size bytes (EROFS LZ4_decompress_safe_partial)."""
    out = bytearray()
    i = 0
    n = len(src)
    while i < n and len(out) < target_size:
        token = src[i]
        i += 1
        lit_len = token >> 4
        if lit_len == 15:
            while i < n:
                b = src[i]
                i += 1
                lit_len += b
                if b != 255:
                    break
        need = target_size - len(out)
        if lit_len >= need:
            out.extend(src[i : i + need])
            break
        out.extend(src[i : i + lit_len])
        i += lit_len
        if i + 2 > n or len(out) >= target_size:
            break
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        if offset == 0 or offset > len(out):
            break
        match_len = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while i < n:
                b = src[i]
                i += 1
                match_len += b
                if b != 255:
                    break
        need = target_size - len(out)
        if match_len > need:
            match_len = need
        start = len(out) - offset
        if offset >= match_len:
            out.extend(out[start : start + match_len])
        else:
            for j in range(match_len):
                out.append(out[start + j])
    return bytes(out)


def decompress_lz4_legacy(blob: bytes) -> bytes:
    """Decompress LZ4 legacy framed stream (used by Android boot/vendor_boot ramdisks)."""
    if blob[:4] != b"\x02\x21\x4c\x18":
        raise ValueError(f"Not LZ4 legacy magic: {blob[:4].hex()}")
    pos = 4
    chunks = []
    while pos + 4 <= len(blob):
        bsz = struct.unpack("<I", blob[pos : pos + 4])[0]
        pos += 4
        if bsz == 0 or pos + bsz > len(blob):
            break
        chunks.append(lz4_decompress_partial(blob[pos : pos + bsz], 64 * 1024 * 1024))
        pos += bsz
    return b"".join(chunks)


def parse_cpio(raw: bytes) -> dict[str, bytes]:
    """Parse SVR4 newc CPIO archive into {path: bytes}."""
    pos = 0
    files: dict[str, bytes] = {}
    while pos + 110 <= len(raw) and raw[pos : pos + 6] == b"070701":
        namesize = int(raw[pos + 94 : pos + 102], 16)
        filesize = int(raw[pos + 54 : pos + 62], 16)
        name_start = pos + 110
        fname = raw[name_start : name_start + namesize - 1].decode("utf-8", errors="replace")
        if fname == "TRAILER!!!":
            break
        data_start = ((name_start + namesize + 3) // 4) * 4
        files[fname] = raw[data_start : data_start + filesize]
        pos = ((data_start + filesize + 3) // 4) * 4
    return files


class ErofsReader:
    """Read-only parser for EROFS v1 images (PLAIN, INLINE, COMPRESSED_FULL, COMPRESSED_COMPACT)."""

    def __init__(self, path: Path):
        self.data = path.read_bytes()
        sb = self.data[1024 : 1024 + 128]
        (
            magic,
            _csum,
            self.feat_compat,
            self.blkszbits,
            _ext_slots,
            self.root_nid,
            self.inos,
            _bt,
            _bt_ns,
            self.blocks,
            self.meta_blkaddr,
            self.xattr_blkaddr,
        ) = struct.unpack("<IIIBBHQQIIII", sb[:48])
        if magic != 0xE0F5E1E2:
            raise ValueError(f"Invalid EROFS magic in {path}: {magic:#x}")
        self.blksz = 1 << self.blkszbits
        self.feat_incompat, self.compr_algs = struct.unpack("<IH", sb[80:86])
        self.zero_padding = bool(self.feat_incompat & 0x1)

    def iloc(self, nid: int) -> int:
        return self.meta_blkaddr * self.blksz + nid * 32

    def read_inode(self, nid: int) -> dict:
        off = self.iloc(nid)
        i_format, i_xattr_icount, i_mode = struct.unpack("<HHH", self.data[off : off + 6])
        ver = i_format & 1
        layout = (i_format >> 1) & 7
        if ver == 0:
            isize_hdr = 32
            i_size, _, i_u, _i_ino = struct.unpack("<IIII", self.data[off + 8 : off + 24])
        else:
            isize_hdr = 64
            i_size = struct.unpack("<Q", self.data[off + 8 : off + 16])[0]
            i_u, _i_ino = struct.unpack("<II", self.data[off + 16 : off + 24])
        xattr_size = 0 if i_xattr_icount == 0 else 12 + (i_xattr_icount - 1) * 4
        return {
            "nid": nid,
            "off": off,
            "ver": ver,
            "layout": layout,
            "mode": i_mode,
            "size": i_size,
            "u": i_u,
            "isize_hdr": isize_hdr,
            "xattr_size": xattr_size,
        }

    def read_file(self, ino: dict) -> bytes:
        layout = ino["layout"]
        size = ino["size"]
        if size == 0:
            return b""
        if layout == 0:  # FLAT_PLAIN
            start = ino["u"] * self.blksz
            return self.data[start : start + size]
        if layout == 2:  # FLAT_INLINE
            full = (size // self.blksz) * self.blksz
            rem = size % self.blksz
            parts = []
            if full:
                start = ino["u"] * self.blksz
                parts.append(self.data[start : start + full])
            if rem:
                inline_off = ino["off"] + ino["isize_hdr"] + ino["xattr_size"]
                parts.append(self.data[inline_off : inline_off + rem])
            return b"".join(parts)
        if layout in (1, 3):  # COMPRESSED_FULL / COMPRESSED_COMPACT
            return self._read_compressed(ino)
        raise ValueError(f"Unsupported EROFS datalayout {layout} for nid {ino['nid']}")

    @staticmethod
    def _decode_compactedbits(lobits: int, buf: bytes, bitpos: int) -> tuple[int, int]:
        byte_off = bitpos // 8
        chunk = buf[byte_off : byte_off + 4]
        if len(chunk) < 4:
            chunk += b"\x00" * (4 - len(chunk))
        v = struct.unpack("<I", chunk)[0] >> (bitpos & 7)
        return v & ((1 << lobits) - 1), (v >> lobits) & 3

    def _read_compressed(self, ino: dict) -> bytes:
        size = ino["size"]
        m_pos = ((ino["off"] + ino["isize_hdr"] + ino["xattr_size"] + 7) // 8) * 8
        _h_res, h_advise, _h_algtype, h_cbits = struct.unpack("<IHBB", self.data[m_pos : m_pos + 8])
        lclusterbits = self.blkszbits + (h_cbits & 7)
        lclustersz = 1 << lclusterbits
        totalidx = (size + lclustersz - 1) // lclustersz
        ebase = m_pos + 8
        compacted_2b_flag = bool(h_advise & 1)
        if h_advise & 2:
            raise NotImplementedError("BIG_PCLUSTER is not supported by this lightweight reader")

        clusters = []
        if ino["layout"] == 1:
            for lcn in range(totalidx):
                p = ebase + lcn * 8
                di_advise, di_cofs, di_u = struct.unpack("<HHI", self.data[p : p + 8])
                ctype = di_advise & 3
                clusters.append((ctype, lclustersz if ctype == 2 else di_cofs, 0 if ctype == 2 else di_u))
        else:
            c4b_init = (32 - (ebase % 32)) // 4
            if c4b_init == 8:
                c4b_init = 0
            c2b = ((totalidx - c4b_init) // 16) * 16 if (compacted_2b_flag and c4b_init < totalidx) else 0
            lobits = max(lclusterbits, 12)
            for lcn in range(totalidx):
                pos = ebase
                rem_lcn = lcn
                if rem_lcn < c4b_init:
                    ashift = 2
                else:
                    pos += c4b_init * 4
                    rem_lcn -= c4b_init
                    if rem_lcn < c2b:
                        ashift = 1
                    else:
                        pos += c2b * 2
                        rem_lcn -= c2b
                        ashift = 2
                pos += rem_lcn * (1 << ashift)
                vcnt = 2 if ashift == 2 else 16
                pack_sz = vcnt << ashift
                encodebits = ((pack_sz - 4) * 8) // vcnt
                pack_base = (pos // pack_sz) * pack_sz
                idx_in_pack = (pos - pack_base) >> ashift
                pack_buf = self.data[pack_base : pack_base + pack_sz]
                lo, ctype = self._decode_compactedbits(lobits, pack_buf, encodebits * idx_in_pack)
                if ctype == 2:
                    clusters.append((ctype, lclustersz, 0))
                else:
                    nblk = 1
                    i = idx_in_pack
                    while i > 0:
                        i -= 1
                        lo2, ct2 = self._decode_compactedbits(lobits, pack_buf, encodebits * i)
                        if ct2 == 2:
                            i -= lo2
                        if i >= 0:
                            nblk += 1
                    base_blk = struct.unpack("<I", pack_buf[pack_sz - 4 : pack_sz])[0]
                    clusters.append((ctype, lo, base_blk + nblk))

        heads = [(lcn * lclustersz + cofs, ctype, pblk) for lcn, (ctype, cofs, pblk) in enumerate(clusters) if ctype != 2]
        out = bytearray(size)
        for idx, (la_start, ctype, pblk) in enumerate(heads):
            la_end = min(heads[idx + 1][0] if idx + 1 < len(heads) else size, size)
            ext_len = la_end - la_start
            if ext_len <= 0:
                continue
            pbuf = self.data[pblk * self.blksz : (pblk + 1) * self.blksz]
            if ctype == 0:
                out[la_start:la_end] = pbuf[:ext_len]
            else:
                nz = 0
                if self.zero_padding:
                    while nz < len(pbuf) and pbuf[nz] == 0:
                        nz += 1
                dec = lz4_decompress_partial(pbuf[nz:], ext_len)
                if len(dec) != ext_len:
                    raise ValueError(f"LZ4 decode mismatch: got {len(dec)} != {ext_len} at nid={ino['nid']}")
                out[la_start:la_end] = dec
        return bytes(out)

    def list_dir(self, nid: int) -> list[tuple[str, int, int]]:
        raw = self.read_file(self.read_inode(nid))
        entries = []
        pos = 0
        while pos < len(raw):
            blk = raw[pos : pos + self.blksz]
            if len(blk) < 12:
                break
            _fnid, first_nameoff, _fftype, _ = struct.unpack("<QHBB", blk[:12])
            if first_nameoff < 12 or first_nameoff > len(blk):
                break
            ndirents = first_nameoff // 12
            dirents = [struct.unpack("<QHBB", blk[i * 12 : (i + 1) * 12]) for i in range(ndirents)]
            for i, (dnid, dnoff, dftype, _) in enumerate(dirents):
                end = dirents[i + 1][1] if i + 1 < len(dirents) else len(blk)
                name = blk[dnoff:end].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
                if name and name not in (".", ".."):
                    entries.append((name, dnid, dftype))
            pos += self.blksz
        return entries

    def iter_files(self) -> dict[str, bytes]:
        """Read all regular files in the EROFS image into {posix_relpath: bytes}."""
        files: dict[str, bytes] = {}

        def walk(nid: int, prefix: str) -> None:
            for name, cnid, _ftype in self.list_dir(nid):
                ino = self.read_inode(cnid)
                rel = f"{prefix}/{name}" if prefix else name
                ftype = ino["mode"] & 0xF000
                if ftype == 0x4000:
                    walk(cnid, rel)
                elif ftype == 0x8000:
                    files[rel] = self.read_file(ino)

        walk(self.root_nid, "")
        return files
