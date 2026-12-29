#!/usr/bin/env python3
"""
Render Windows 11 Segoe UI Emoji (COLRv1) into 64x64 transparent PNGs via
Direct2D/DirectWrite and deploy them to Sogou IME Meizu edition on a rooted
Android device (without touching or re-signing the system APK).

Requirements on Windows 11 host:
  - g++ (MinGW-w64) on PATH (for compiling render_win11_emoji.cpp)
  - Pillow (`pip install pillow`)
  - adb with rooted phone connected
"""

import argparse
import glob
import hashlib
import io
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
from pathlib import Path

from PIL import Image

SCRIPT_DIR = Path(__file__).resolve().parent
CPP_SRC = SCRIPT_DIR / "render_win11_emoji.cpp"
PKG = "com.sohu.inputmethod.sogou.meizu"
APK_PATH = "/system/app/SogouInputMz/SogouInputMz.apk"
STORE_DIR = "/data/adb/sogou_win11_emoji"
BACKUP_PATH = f"{STORE_DIR}/sogou_emoji_backup.tar.gz"
LEGACY_BACKUP_PATH = "/data/adb/MFGA/sogou_emoji_backup.tar.gz"
OVERLAY_PATH = f"{STORE_DIR}/sogou_win11_emoji.tar.gz"
SKIN_HEXES = ["1F3FB", "1F3FC", "1F3FD", "1F3FE", "1F3FF"]
BASE_EM_PX = 148.0  # Measured full-em emoji extent at 150pt on 256x256 canvas


def run_adb_su(script: str) -> str:
    res = subprocess.run(["adb", "shell", "su"], input=script.encode("utf-8"), capture_output=True)
    out = (res.stdout + res.stderr).decode("utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(f"adb su failed (rc={res.returncode}):\n{out}")
    return out


def parse_axml(path: Path) -> dict:
    data = path.read_bytes()
    pos, strings, mapping = 8, [], {}
    while pos < len(data):
        ctype, _, csize = struct.unpack("<HHI", data[pos : pos + 8])
        if ctype == 0x0001:
            scnt, _, flags, sstart, _ = struct.unpack("<IIIII", data[pos + 8 : pos + 28])
            is_utf8 = bool(flags & (1 << 8))
            offs = struct.unpack(f"<{scnt}I", data[pos + 28 : pos + 28 + 4 * scnt])
            base = pos + sstart
            for o in offs:
                p2 = base + o
                if is_utf8:
                    l1 = data[p2]
                    p2 += 1
                    if l1 & 0x80:
                        p2 += 1
                    l2 = data[p2]
                    p2 += 1
                    if l2 & 0x80:
                        l2 = ((l2 & 0x7F) << 8) | data[p2]
                        p2 += 1
                    strings.append(data[p2 : p2 + l2].decode("utf-8", errors="replace"))
                else:
                    l1 = struct.unpack("<H", data[p2 : p2 + 2])[0]
                    p2 += 2
                    if l1 & 0x8000:
                        l1 = ((l1 & 0x7FFF) << 16) | struct.unpack("<H", data[p2 : p2 + 2])[0]
                        p2 += 2
                    strings.append(data[p2 : p2 + l1 * 2].decode("utf-16-le", errors="replace"))
        elif ctype == 0x0102:
            _, _, astart, asize, acnt = struct.unpack("<IIHHH", data[pos + 16 : pos + 30])
            attrs = {}
            apos = pos + 16 + astart
            for _ in range(acnt):
                _, aname, araw, _, _, ttype, tdata = struct.unpack("<IIIHBBi", data[apos : apos + 20])
                k = strings[aname] if 0 <= aname < len(strings) else ""
                if ttype == 3 and 0 <= tdata < len(strings):
                    v = strings[tdata]
                elif araw != 0xFFFFFFFF and 0 <= araw < len(strings):
                    v = strings[araw]
                else:
                    v = str(tdata)
                attrs[k] = v
                apos += asize
            if "name" in attrs and "unified" in attrs:
                mapping[attrs["name"]] = attrs
        pos += csize
    return mapping


def is_flag(unified: str) -> bool:
    cps = [int(p, 16) for p in re.split(r"[_\-\s]+", unified.strip()) if p]
    return any(0x1F1E6 <= c <= 0x1F1FF for c in cps) or any(0xE0020 <= c <= 0xE007F for c in cps)


def compile_renderer(work_dir: Path) -> Path:
    if not shutil.which("g++"):
        raise RuntimeError("g++ (MinGW-w64) not found on PATH")
    exe = work_dir / "render_win11_emoji.exe"
    r = subprocess.run(
        ["g++", "-O2", str(CPP_SRC), "-o", str(exe), "-ld2d1", "-ldwrite", "-lwindowscodecs", "-lole32"],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"g++ compile failed:\n{r.stderr}")
    return exe


def cmd_deploy(version_tag: str, skip_backup: bool):
    with tempfile.TemporaryDirectory(prefix="sogou_win11_") as tmp:
        work = Path(tmp)
        print("[1/5] Pulling Sogou emoji mappings & backing up originals on device...")
        backup_line = (
            ""
            if skip_backup
            else (
                f'mkdir -p "{STORE_DIR}"\n'
                f'if [ ! -f "{BACKUP_PATH}" ]; then\n'
                f'  if [ -f "{LEGACY_BACKUP_PATH}" ]; then cp -f "{LEGACY_BACKUP_PATH}" "{BACKUP_PATH}"; '
                f'else tar -czf "{BACKUP_PATH}" -C "$D" sogou/emojipackage expression/candidate_emoji; fi\n'
                f"fi"
            )
        )
        pull_sh = f"""
set -e
D=/data/data/{PKG}/files
TMP=/data/local/tmp/sogou_extract
rm -rf "$TMP"
mkdir -p "$TMP/packs"
{backup_line}
for d in "$D/sogou/emojipackage"/*; do
  [ -d "$d" ] || continue
  bn=$(basename "$d")
  [ "$bn" = "emojidownload" ] && continue
  mkdir -p "$TMP/packs/$bn"
  [ -f "$d/info.xml" ] && cp "$d/info.xml" "$TMP/packs/$bn/"
done
ls "$D/expression/candidate_emoji/default" > "$TMP/candidate_default_list.txt"
BB=/data/adb/ksu/bin/busybox
[ -x "$BB" ] || BB=busybox
"$BB" unzip -p "{APK_PATH}" r/a3/emoji.xml > "$TMP/apk_emoji.xml"
"$BB" unzip -p "{APK_PATH}" r/a3/preemoji.xml > "$TMP/apk_preemoji.xml"
chmod -R a+rX "$TMP"
"""
        run_adb_su(pull_sh)
        pulled = work / "pulled"
        subprocess.run(["adb", "pull", "/data/local/tmp/sogou_extract", str(pulled)], check=True)
        run_adb_su("rm -rf /data/local/tmp/sogou_extract")

        print("[2/5] Parsing AXML and emojipackage info.xml mappings...")
        apk_map = {}
        apk_map.update(parse_axml(pulled / "apk_emoji.xml"))
        apk_map.update(parse_axml(pulled / "apk_preemoji.xml"))

        all_map = {k: v["unified"] for k, v in apk_map.items()}
        pack_entries = {}
        for x in sorted(glob.glob(str(pulled / "packs" / "*" / "info.xml"))):
            pack = Path(x).parent.name
            txt = Path(x).read_text(encoding="utf-8", errors="replace")
            entries = {}
            for attr_s in re.findall(r"<exp\s+([^>]+)/>", txt):
                attrs = dict(re.findall(r'(\w+)="([^"]*)"', attr_s))
                if "name" not in attrs or "unified" not in attrs:
                    continue
                nm, u = attrs["name"], attrs["unified"]
                entries[nm] = u
                all_map[nm] = u
                if attrs.get("supportSkin") == "1":
                    base_nm = re.sub(r"_[1-5]$", "", nm)
                    parts = [p for p in re.split(r"[_\-\s]+", u.strip()) if p]
                    base_parts = [p for p in parts if p.upper() not in SKIN_HEXES]
                    base_u = "_".join(base_parts)
                    entries[base_nm] = base_u
                    all_map[base_nm] = base_u
                    no_fe = [p for p in base_parts if p.upper() != "FE0F"]
                    for idx, sh in enumerate(SKIN_HEXES, 1):
                        sk_nm = f"{base_nm}_{idx}"
                        sk_u = no_fe[0] + "_" + sh + ("_" + "_".join(no_fe[1:]) if len(no_fe) > 1 else "")
                        entries[sk_nm] = sk_u
                        all_map[sk_nm] = sk_u
            if entries:
                pack_entries[pack] = entries

        jobs = {"__TOFU__": "1F6D9"}
        flag_ids = set()
        for k, u in sorted(all_map.items()):
            if is_flag(u):
                flag_ids.add(k)
                continue
            parts = [p.upper() for p in re.split(r"[_\-\s]+", u.strip()) if p]
            if len(parts) == 1 and int(parts[0], 16) <= 0xFFFF:
                parts.append("FE0F")
            jobs[k] = "_".join(parts)

        print(f"[3/5] Compiling Direct2D renderer & rendering {len(jobs) - 1} Win11 emojis...")
        exe = compile_renderer(work)
        raw_dir = work / "raw"
        png_dir = work / "png"
        raw_dir.mkdir()
        png_dir.mkdir()
        job_file = work / "jobs.tsv"
        with job_file.open("w", encoding="utf-8") as f:
            for k, u in jobs.items():
                f.write(f"{k}\t{u}\n")

        r = subprocess.run([str(exe), str(job_file), str(raw_dir)], capture_output=True, text=True)
        print(" ", r.stdout.strip())
        if r.returncode != 0:
            raise RuntimeError(f"Renderer failed: {r.stderr}")

        tofu_hash = hashlib.sha256((raw_dir / "__TOFU__.rgba").read_bytes()).hexdigest()
        rendered_ok = skipped = 0
        for k in jobs:
            if k == "__TOFU__":
                continue
            rp = raw_dir / f"{k}.rgba"
            if not rp.exists():
                skipped += 1
                continue
            raw = rp.read_bytes()
            if hashlib.sha256(raw).hexdigest() == tofu_hash:
                skipped += 1
                continue
            im = Image.frombytes("RGBA", (256, 256), raw)
            bbox = im.getbbox()
            if not bbox:
                skipped += 1
                continue
            crop = im.crop(bbox)
            bw, bh = crop.size
            scale = min(60.0 / max(bw, bh), 60.0 / BASE_EM_PX)
            nw = max(1, int(round(bw * scale)))
            nh = max(1, int(round(bh * scale)))
            resized = crop.resize((nw, nh), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            canvas.paste(resized, ((64 - nw) // 2, (64 - nh) // 2), resized)
            canvas.save(png_dir / f"{k}.png", format="PNG", optimize=True)
            rendered_ok += 1
        print(f"  Generated {rendered_ok} 64x64 RGBA PNGs (skipped={skipped}, flags_preserved={len(flag_ids)})")

        print("[4/5] Packing overlay tarball & deploying to Sogou IME...")
        cand_files = [
            l.strip()
            for l in (pulled / "candidate_default_list.txt").read_text(encoding="utf-8").splitlines()
            if l.strip().endswith(".png")
        ]
        tar_path = work / "sogou_win11_emoji.tar.gz"
        ver_xml = f"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<Version text=\"{version_tag}\" />\n".encode("utf-8")

        pack_cnt = cand_cnt = 0
        with tarfile.open(tar_path, "w:gz") as tf:
            for pack, entries in sorted(pack_entries.items()):
                for eid in sorted(entries.keys()):
                    src = png_dir / f"{eid}.png"
                    if src.exists():
                        tf.add(src, arcname=f"sogou/emojipackage/{pack}/emoji/{eid}.png")
                        pack_cnt += 1
                ti = tarfile.TarInfo(name=f"sogou/emojipackage/{pack}/version.json")
                ti.size = len(ver_xml)
                ti.mode = 0o600
                tf.addfile(ti, io.BytesIO(ver_xml))

            for fn in cand_files:
                eid = fn[:-4]
                if eid in flag_ids:
                    continue
                src = png_dir / fn
                if src.exists():
                    tf.add(src, arcname=f"expression/candidate_emoji/default/{fn}")
                    cand_cnt += 1

        subprocess.run(["adb", "push", str(tar_path), "/data/local/tmp/sogou_win11_emoji.tar.gz"], check=True)
        deploy_sh = f"""
set -e
D=/data/data/{PKG}/files
OWNER=$(stat -c '%u:%g' "$D/sogou/emojipackage")
CTX=$(stat -c '%C' "$D/sogou/emojipackage")
mkdir -p "{STORE_DIR}"
cp -f /data/local/tmp/sogou_win11_emoji.tar.gz "{OVERLAY_PATH}"
tar -xzf "{OVERLAY_PATH}" -C "$D"
rm -f /data/local/tmp/sogou_win11_emoji.tar.gz
chown -R "$OWNER" "$D/sogou/emojipackage" "$D/expression/candidate_emoji/default"
find "$D/sogou/emojipackage" -type d -exec chmod 0700 {{}} +
find "$D/sogou/emojipackage" -type f -exec chmod 0600 {{}} +
find "$D/expression/candidate_emoji/default" -type f -exec chmod 0600 {{}} +
chcon -R "$CTX" "$D/sogou/emojipackage" "$D/expression/candidate_emoji/default"
am force-stop {PKG}
echo "DEPLOY_OK owner=$OWNER ctx=$CTX"
"""
        out = run_adb_su(deploy_sh)
        print("[5/5]", out.strip())
        print(f"Done! Deployed {pack_cnt} pack PNGs across {len(pack_entries)} categories + {cand_cnt} candidate PNGs.")


def cmd_restore():
    restore_sh = f"""
set -e
BK="{BACKUP_PATH}"
[ -f "$BK" ] || BK="{LEGACY_BACKUP_PATH}"
[ -f "$BK" ] || {{ echo "Backup not found: {BACKUP_PATH} / {LEGACY_BACKUP_PATH}"; exit 1; }}
D=/data/data/{PKG}/files
OWNER=$(stat -c '%u:%g' "$D/sogou/emojipackage")
CTX=$(stat -c '%C' "$D/sogou/emojipackage")
rm -rf "$D/sogou/emojipackage" "$D/expression/candidate_emoji"
tar -xzf "$BK" -C "$D"
chown -R "$OWNER" "$D/sogou/emojipackage" "$D/expression/candidate_emoji"
chcon -R "$CTX" "$D/sogou/emojipackage" "$D/expression/candidate_emoji"
am force-stop {PKG}
echo "RESTORE_OK backup=$BK owner=$OWNER ctx=$CTX"
"""
    print(run_adb_su(restore_sh).strip())


def main():
    ap = argparse.ArgumentParser(description="Deploy or restore Win11 Fluent Emoji PNGs in Sogou IME (Meizu)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_dep = sub.add_parser("deploy", help="Render Win11 emojis and deploy to phone")
    p_dep.add_argument("--version", default="99", help="version.json value to prevent cloud overwrite (default: 99)")
    p_dep.add_argument("--skip-backup", action="store_true", help="Skip creating backup if absent")
    sub.add_parser("restore", help="Restore original Sogou emojis from device backup")
    args = ap.parse_args()

    if args.cmd == "deploy":
        cmd_deploy(args.version, args.skip_backup)
    else:
        cmd_restore()


if __name__ == "__main__":
    main()
