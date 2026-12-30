#!/usr/bin/env bash
# Meizu 21 Pro (m2481 / Flyme 12.7.0.0A) Local WSL2 Accelerated GKI Build Script
# Release variants (KPM & stock SmartSwap/Meizu hooks always included; only differ by Droidspaces):
#   1. Droidspaces-KPM  (SukiSU-Nova + SUSFS + KPM + Droidspaces)
#   2. KPM              (SukiSU-Nova + SUSFS + KPM, no Droidspaces)
#
# Usage:
#   bash scripts/build_wsl2.sh [options]
#     --all-variants    Build both Release variants (Droidspaces-KPM & KPM) & generate dist/SHA256SUMS.txt
#     --no-droidspaces  Build KPM variant without Droidspaces (skip patch 10 & droidspaces.fragment)
#     --no-repack       Skip 96MB AVB0 boot.img repacking
#     --clean-out       Wipe out/ before compiling (default keeps out/ for fast incremental builds)
#     --update-upstream Pull latest SukiSU-Nova & susfs4ksu (default uses cached verified commits)
#     --version TAG     Optional suffix for output filenames (e.g. --version v1.5)
#
# Environment overrides:
#   BUILD_ROOT=$HOME/kgki_build   JOBS=$(nproc)   LOCALVERSION=-android14-11-maybe-dirty

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

BUILD_ROOT="${BUILD_ROOT:-$HOME/kgki_build}"
KERNEL_DIR="${KERNEL_DIR:-$BUILD_ROOT/kernel}"
CLANG_DIR="${CLANG_DIR:-$BUILD_ROOT/clang}"
SUKISU_DIR="${SUKISU_DIR:-$BUILD_ROOT/SukiSU-Nova}"
SUSFS_DIR="${SUSFS_DIR:-$BUILD_ROOT/susfs4ksu}"
KPM_DIR="${KPM_DIR:-$BUILD_ROOT/kpm_nova}"
KPM_PATCH_SHA="${KPM_PATCH_SHA:-4ee085a39e3c95e44c9cac7af040e83bf926e6fa}"
CLANG_EXPECTED_LLVM_SHA="${CLANG_EXPECTED_LLVM_SHA:-d9f89f4d16663d5012e5c09495f3b30ece3d2362}"
DIST_DIR="${DIST_DIR:-$REPO_DIR/dist}"
STOCK_BOOT="${STOCK_BOOT:-$REPO_DIR/output/boot.img}"
LOCALVERSION="${LOCALVERSION:--android14-11-maybe-dirty}"
JOBS="${JOBS:-$(nproc)}"

CLEAN_OUT=0
ENABLE_DROIDSPACES=1
ALL_VARIANTS=0
ENABLE_REPACK=1
UPDATE_UPSTREAM=0
VERSION_TAG=""

while [ $# -gt 0 ]; do
  case "$1" in
    --all-variants) ALL_VARIANTS=1 ;;
    --no-droidspaces) ENABLE_DROIDSPACES=0 ;;
    --no-repack) ENABLE_REPACK=0 ;;
    --clean-out) CLEAN_OUT=1 ;;
    --update-upstream) UPDATE_UPSTREAM=1 ;;
    --version)
      shift
      VERSION_TAG="${1:-}"
      [ -n "$VERSION_TAG" ] || { echo "[ERROR] --version requires a tag (e.g. v1.5)" >&2; exit 1; }
      ;;
    -h|--help)
      sed -n '2,18p' "$0"
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown argument: $1" >&2
      exit 1
      ;;
  esac
  shift
done

START_TS="$(date +%s)"
log() { printf '\n[%s] ==> %s\n' "$(date +%H:%M:%S)" "$*"; }

# ---------- 1. Ensure toolchain & cached sources ----------
mkdir -p "$BUILD_ROOT" "$DIST_DIR"

if [ ! -x "$CLANG_DIR/bin/clang" ]; then
  log "Downloading AOSP prebuilt clang-r487747c -> $CLANG_DIR"
  mkdir -p "$CLANG_DIR"
  curl -fsSL "https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86/+archive/refs/heads/android14-release/clang-r487747c.tar.gz" \
    | tar -xz -C "$CLANG_DIR"
fi

if [ ! -d "$KERNEL_DIR/.git" ]; then
  if [ -d "$BUILD_ROOT/kernel_pure/.git" ]; then
    log "Cloning local kernel_pure -> $KERNEL_DIR"
    git clone "$BUILD_ROOT/kernel_pure" "$KERNEL_DIR"
  else
    log "Cloning AOSP deprecated/android14-6.1-2023-10 -> $KERNEL_DIR"
    git clone --depth=1 -b deprecated/android14-6.1-2023-10 \
      https://android.googlesource.com/kernel/common.git "$KERNEL_DIR"
  fi
fi

if [ ! -d "$SUKISU_DIR/.git" ]; then
  log "Cloning SukiSU-Nova (builtin) -> $SUKISU_DIR"
  git clone --depth=1 -b builtin https://github.com/SukiSU-Nova/SukiSU-Nova.git "$SUKISU_DIR"
elif [ "$UPDATE_UPSTREAM" -eq 1 ]; then
  log "Updating SukiSU-Nova (builtin)"
  git -C "$SUKISU_DIR" checkout -- kernel/feature/sucompat.c kernel/Kbuild kernel/Makefile 2>/dev/null || true
  git -C "$SUKISU_DIR" pull --ff-only
fi

if [ ! -d "$SUSFS_DIR/.git" ]; then
  log "Cloning susfs4ksu (gki-android14-6.1) -> $SUSFS_DIR"
  git clone --depth=1 -b gki-android14-6.1 https://gitlab.com/simonpunk/susfs4ksu.git "$SUSFS_DIR"
elif [ "$UPDATE_UPSTREAM" -eq 1 ]; then
  log "Updating susfs4ksu (gki-android14-6.1)"
  git -C "$SUSFS_DIR" pull --ff-only
fi

if [ ! -x "$KPM_DIR/kptools-linux" ] || [ ! -s "$KPM_DIR/kpimg" ]; then
  log "Downloading pinned SukiSU-Nova KPM ABI v2 tools (${KPM_PATCH_SHA:0:8}) -> $KPM_DIR"
  mkdir -p "$KPM_DIR"
  curl -fsSL "https://raw.githubusercontent.com/SukiSU-Nova/SukiSU_patch/${KPM_PATCH_SHA}/kpm/kptools-linux" -o "$KPM_DIR/kptools-linux"
  curl -fsSL "https://raw.githubusercontent.com/SukiSU-Nova/SukiSU_patch/${KPM_PATCH_SHA}/kpm/kpimg" -o "$KPM_DIR/kpimg"
  chmod +x "$KPM_DIR/kptools-linux"
fi

CLANG_VERSION="$("$CLANG_DIR/bin/clang" --version)"
if [ "${SKIP_CLANG_REV_CHECK:-0}" != "1" ] && ! grep -Fq "$CLANG_EXPECTED_LLVM_SHA" <<< "$CLANG_VERSION"; then
  echo "[ERROR] Unexpected Clang build; expected LLVM revision $CLANG_EXPECTED_LLVM_SHA" >&2
  printf '%s\n' "$CLANG_VERSION" >&2
  exit 1
fi

export PATH="$CLANG_DIR/bin:$PATH"
export CCACHE_COMPILERCHECK="${CCACHE_COMPILERCHECK:-content}"
export KBUILD_BUILD_USER="build-user"
export KBUILD_BUILD_HOST="build-host"
export KBUILD_BUILD_VERSION="1"
export KBUILD_BUILD_TIMESTAMP="Mon Oct 26 18:22:00 UTC 2026"

MAKE_ARGS=(
  O=out
  ARCH=arm64
  LLVM=1
  LLVM_IAS=1
  CROSS_COMPILE=aarch64-linux-gnu-
)
if command -v ccache >/dev/null 2>&1; then
  MAKE_ARGS+=(CC="ccache clang")
  log "ccache detected: enabled CC=\"ccache clang\""
fi

GENERATED_ARTIFACTS=()

build_track() {
  local with_ds="$1"   # 1 = Droidspaces track, 0 = base track
  local do_clean="$2"
  local track_label="base"
  local variant="KPM"
  if [ "$with_ds" -eq 1 ]; then
    track_label="Droidspaces"
    variant="Droidspaces-KPM"
  fi
  local ver_suffix=""
  if [ -n "$VERSION_TAG" ]; then
    ver_suffix="-${VERSION_TAG}"
  fi

  log "=== Building track: ${track_label} (JOBS=$JOBS, CLEAN_OUT=$do_clean) ==="
  cd "$KERNEL_DIR"
  if [ "$do_clean" -eq 1 ]; then
    rm -rf out
  fi
  git reset --hard HEAD
  git clean -fd -e out -e 'out/**'

  if [ -d "$KERNEL_DIR/KernelSU" ] && [ ! -L "$KERNEL_DIR/KernelSU" ]; then
    rm -rf "$KERNEL_DIR/KernelSU"
  fi
  ln -sfn "$SUKISU_DIR" "$KERNEL_DIR/KernelSU"
  # Idempotently keep built-in Kbuild target as ksu.o (never kernelsu.o) without touching mtime if already ksu.o
  python3 - "$SUKISU_DIR" <<'PYEOF'
import pathlib, re, sys
root = pathlib.Path(sys.argv[1])
candidates = [root / "kernel" / "Kbuild", root / "kernel" / "Makefile"]
candidates += sorted(
    p for p in root.rglob("*")
    if p.is_file() and p.name in ("Kbuild", "Makefile")
)
seen = set()
target_file = None
text = None
for cand in candidates:
    if cand in seen or not cand.is_file():
        continue
    seen.add(cand)
    content = cand.read_text(encoding="utf-8")
    if "obj-$(CONFIG_KSU)" in content:
        target_file, text = cand, content
        break
if target_file is None or text is None:
    sys.exit("ERROR: could not locate SukiSU Kbuild/Makefile defining obj-$(CONFIG_KSU)")
if re.search(r"^obj-\$\(CONFIG_KSU\)\s*[:+]=\s*ksu\.o\b", text, re.MULTILINE):
    print(f"  {target_file.name}: built-in target already ksu.o")
    sys.exit(0)
replacements = (
    ("obj-$(CONFIG_KSU) := kernelsu.o", "obj-$(CONFIG_KSU) := ksu.o"),
    ("obj-$(CONFIG_KSU) += kernelsu.o", "obj-$(CONFIG_KSU) += ksu.o"),
    ("kernelsu-y :=", "ksu-y :="),
    ("kernelsu-y +=", "ksu-y +="),
)
if not any(old in text for old, _ in replacements):
    sys.exit(f"ERROR: unexpected obj-$(CONFIG_KSU) target layout in {target_file}")
updated = text
for old, new in replacements:
    updated = updated.replace(old, new)
if not re.search(r"^obj-\$\(CONFIG_KSU\)\s*[:+]=\s*ksu\.o\b", updated, re.MULTILINE) or "kernelsu.o" in updated:
    sys.exit(f"ERROR: ksu.o rename verification failed in {target_file}")
target_file.write_text(updated, encoding="utf-8", newline="\n")
print(f"  {target_file}: renamed kernelsu.o -> ksu.o (/sys/module/kernelsu suppressed)")
PYEOF
  ln -sfn ../KernelSU/kernel drivers/kernelsu
  grep -q "kernelsu" drivers/Makefile || printf '\nobj-$(CONFIG_KSU) += kernelsu/\n' >> drivers/Makefile
  grep -q 'source "drivers/kernelsu/Kconfig"' drivers/Kconfig || \
    sed -i '/endmenu/i\source "drivers/kernelsu/Kconfig"' drivers/Kconfig
  # Silence 235+ per-exec boot pr_info spam from sucompat.c without touching mtime if already patched
  python3 - "$SUKISU_DIR/kernel/feature/sucompat.c" <<'PYEOF'
import sys
from pathlib import Path
p = Path(sys.argv[1])
if p.is_file():
    s = p.read_text(encoding="utf-8")
    old = 'pr_info("susfs: mark no sucompat checks for pid:'
    new = 'pr_debug("susfs: mark no sucompat checks for pid:'
    if old in s:
        p.write_text(s.replace(old, new, 1), encoding="utf-8", newline="\n")
        print("  silenced sucompat.c boot pr_info spam")
PYEOF

  if command -v rsync >/dev/null 2>&1; then
    rsync -rc "$SUSFS_DIR/kernel_patches/fs/" fs/
    rsync -rc "$SUSFS_DIR/kernel_patches/include/linux/" include/linux/
  else
    cp -r "$SUSFS_DIR/kernel_patches/fs/"* fs/
    cp -r "$SUSFS_DIR/kernel_patches/include/linux/"* include/linux/
  fi

  local patches=(
    "00-susfs-gki-android14-6.1.25.patch"
    "01-meizu-filename-refcnt-abi.patch"
    "02-meizu-qcom-hw-exports.patch"
    "03-meizu-smartswap-zram.patch"
    "04-meizu21pro-kmi-and-kcfi.patch"
    "05-susfs-hotpath-perf.patch"
    "06-meizu-uclamp-and-mm-hooks.patch"
    "07-selinux-hide-access-seqno.patch"
    "08-meizu-binder-spam-hooks.patch"
    "09-susfs-vfs-inline-fastpath.patch"
    "11-boot-cpufreq-boost.patch"
    "12-mm-compaction-and-haptic-swap-opt.patch"
    "13-silence-sigurg-and-bpf-audit-spam.patch"
    "14-susfs-default-priority-uid-isolation.patch"
  )
  if [ "$with_ds" -eq 1 ]; then
    patches+=("10-droidspaces-sysvipc-kabi.patch")
  fi

  log "Applying ${#patches[@]} patches (${track_label})"
  for name in "${patches[@]}"; do
    local p="$REPO_DIR/patches/$name"
    echo "  -> $name"
    git apply --check "$p"
    git apply "$p"
  done
  rm -f android/abi_gki_protected_exports_*
  touch .scmversion

  log "Configuring kernel & running verify_kconfig.py (${track_label})"
  mkdir -p out
  if [ -f out/.config ]; then
    cp out/.config out/.config.prev
  fi
  make "${MAKE_ARGS[@]}" gki_defconfig
  ./scripts/kconfig/merge_config.sh -m -O out out/.config \
    "$REPO_DIR/configs/meizu21pro-smartswap-sukisu.fragment"
  if [ "$with_ds" -eq 1 ]; then
    ./scripts/kconfig/merge_config.sh -m -O out out/.config \
      "$REPO_DIR/configs/droidspaces.fragment"
  fi
  ./scripts/config --file out/.config --set-str CONFIG_LOCALVERSION "$LOCALVERSION"
  ./scripts/config --file out/.config --disable CONFIG_LOCALVERSION_AUTO
  make "${MAKE_ARGS[@]}" olddefconfig
  if [ -f out/.config.prev ]; then
    if cmp -s out/.config out/.config.prev; then
      mv out/.config.prev out/.config
      echo "  .config unchanged (preserving incremental build timestamps)"
    else
      rm -f out/.config.prev
      echo "  .config updated (Kbuild will rebuild affected objects)"
    fi
  fi
  if [ "$with_ds" -eq 1 ]; then
    python3 "$REPO_DIR/scripts/verify_kconfig.py" --with-droidspaces out/.config
  else
    python3 "$REPO_DIR/scripts/verify_kconfig.py" out/.config
  fi

  log "Installing UAPI headers & compiling Image + modules (-j$JOBS)"
  make "${MAKE_ARGS[@]}" headers_install INSTALL_HDR_PATH="$KERNEL_DIR/out/usr"
  test -f out/usr/include/linux/unistd.h
  make "${MAKE_ARGS[@]}" KCFLAGS="-D__ANDROID_COMMON_KERNEL__" -j"$JOBS" Image modules
  if command -v ccache >/dev/null 2>&1; then
    ccache --show-stats
  fi

  log "Running 30-item kCFI gate & __kcrctab alignment check (${track_label})"
  python3 "$REPO_DIR/scripts/align_crc_and_verify_kcfi.py" \
    --image "$KERNEL_DIR/out/arch/arm64/boot/Image" \
    --vmlinux "$KERNEL_DIR/out/vmlinux" \
    --symvers "$KERNEL_DIR/out/Module.symvers" \
    --symvers-out "$KERNEL_DIR/out/Module.symvers.patched" \
    --verify-kcfi \
    --patch-crc
  cp "$KERNEL_DIR/out/Module.symvers.patched" "$KERNEL_DIR/out/Module.symvers"

  log "Running audit_abi.py (--require-smartswap)"
  python3 "$REPO_DIR/scripts/audit_abi.py" \
    --verify-symvers "$KERNEL_DIR/out/Module.symvers" \
    --require-smartswap

  if [ -f "$REPO_DIR/output/vendor_boot.img" ] && [ -f "$REPO_DIR/output/vendor_dlkm.img" ] && [ -f "$REPO_DIR/output/system_dlkm.img" ]; then
    log "Running full 696-module zero-drift verification (${track_label})"
    python3 - "$REPO_DIR" "$KERNEL_DIR/out/Module.symvers" <<'PYEOF'
import sys
from pathlib import Path
repo = Path(sys.argv[1])
symvers_path = Path(sys.argv[2])
sys.path.insert(0, str(repo / "scripts"))
from audit_abi import load_device_modules

built = {}
for line in symvers_path.read_text(encoding="utf-8", errors="replace").splitlines():
    parts = line.strip().split()
    if len(parts) >= 2 and parts[0].startswith("0x"):
        built[parts[1]] = int(parts[0], 16)

modules, _ = load_device_modules(repo / "output")
providers = set()
for info in modules.values():
    providers.update(info["exports"])

checked = set()
missing = {}
mismatched = {}
for (part, fn), info in sorted(modules.items()):
    for sym, want in info["versions"].items():
        if sym in providers:
            continue
        checked.add(sym)
        got = built.get(sym)
        if got is None:
            missing.setdefault(sym, []).append(f"{part}/{fn}")
        elif got != want:
            mismatched[sym] = (hex(got), hex(want), f"{part}/{fn}")

print(f"Full-device audit: modules={len(modules)}, vmlinux_imports={len(checked)}, missing={len(missing)}, crc_mismatch={len(mismatched)}")
if missing:
    print("MISSING SYMBOLS:", list(missing.items())[:20], file=sys.stderr)
if mismatched:
    print("CRC MISMATCHES:", list(mismatched.items())[:20], file=sys.stderr)
if missing or mismatched:
    sys.exit(1)
print("FULL 696-MODULE ZERO-DRIFT GATE PASSED!")
PYEOF
  fi

  local img_out="$DIST_DIR/Image-${variant}${ver_suffix}"
  cp "$KERNEL_DIR/out/Module.symvers" "$DIST_DIR/Module.symvers-${track_label}${ver_suffix}"
  cp "$KERNEL_DIR/out/.config" "$DIST_DIR/kernel.config-${track_label}${ver_suffix}"
  GENERATED_ARTIFACTS+=(
    "$(basename "$img_out")"
    "Module.symvers-${track_label}${ver_suffix}"
    "kernel.config-${track_label}${ver_suffix}"
  )

  log "Injecting SukiSU-Nova KPM ABI v2 -> $(basename "$img_out")"
  local skey
  skey="$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
  "$KPM_DIR/kptools-linux" -p \
    -i "$KERNEL_DIR/out/arch/arm64/boot/Image" \
    -k "$KPM_DIR/kpimg" \
    -o "$img_out" \
    -s "$skey"
  test -s "$img_out"
  "$KPM_DIR/kptools-linux" -l -i "$img_out"
  python3 - "$img_out" <<'PYEOF'
import sys
from pathlib import Path
image = Path(sys.argv[1]).read_bytes()
marker = b"mark no sucompat checks"
offset = image.find(marker)
if offset != -1:
    sys.exit(f"ERROR: sucompat boot spam marker still present at byte {offset}")
print("sucompat_boot_spam_check: PASS (marker absent)")
PYEOF

  if [ "$ENABLE_REPACK" -eq 1 ] && [ -f "$STOCK_BOOT" ]; then
    log "Repacking 96MB AVB0 boot image (${variant})"
    local boot_out="$DIST_DIR/boot-meizu21Pro-12.7.0.0A-6.1.25-SukiSU-Nova-SUSFS-${variant}${ver_suffix}.img"
    python3 "$REPO_DIR/scripts/repack_boot_v4.py" \
      --stock-boot "$STOCK_BOOT" \
      --kernel "$img_out" \
      --out "$boot_out" \
      --with-unsigned-avb
    GENERATED_ARTIFACTS+=("$(basename "$boot_out")")
  fi
}

if [ "$ALL_VARIANTS" -eq 1 ]; then
  build_track 1 "$CLEAN_OUT"
  build_track 0 0
else
  build_track "$ENABLE_DROIDSPACES" "$CLEAN_OUT"
fi

SUKISU_UAPI="$(python3 - "$SUKISU_DIR" <<'PYUAPI'
import pathlib, re, sys
define_pat = re.compile(r"#\s*define\s+KERNEL_SU_UAPI_VERSION\s*=?\s*(0[xX][0-9a-fA-F]+|\d+)\b")
declare_pat = re.compile(r"DECLARE\(\s*[^,]+,\s*KERNEL_SU_UAPI_VERSION\s*,\s*(0[xX][0-9a-fA-F]+|\d+)\s*\)")
root = pathlib.Path(sys.argv[1])
cands = [root / "kernel" / "include" / "uapi" / "supercall.h", root / "uapi" / "supercall.h"]
cands += sorted(root.rglob("supercall.h"), key=lambda p: ("uapi" not in str(p).lower(), len(p.parts)))
seen = set()
for p in cands:
    if p in seen or not p.is_file():
        continue
    seen.add(p)
    text = p.read_text(errors="replace")
    m = define_pat.search(text) or declare_pat.search(text)
    if m:
        v = m.group(1)
        print(int(v, 16) if v.lower().startswith("0x") else int(v))
        break
else:
    print("unknown")
PYUAPI
)"

log "Writing BUILD_INFO.txt"
{
  echo "repository_sha=$(git -C "$REPO_DIR" rev-parse HEAD)"
  echo "kernel_sha=$(git -C "$KERNEL_DIR" rev-parse HEAD)"
  echo "sukisu_sha=$(git -C "$SUKISU_DIR" rev-parse HEAD)"
  echo "sukisu_uapi=$SUKISU_UAPI"
  echo "susfs_sha=$(git -C "$SUSFS_DIR" rev-parse HEAD)"
  echo "clang_version=$(printf '%s\n' "$CLANG_VERSION" | sed -n '1p')"
  echo "kptools_sha256=$(sha256sum "$KPM_DIR/kptools-linux" | awk '{print $1}')"
  echo "kpimg_sha256=$(sha256sum "$KPM_DIR/kpimg" | awk '{print $1}')"
} > "$DIST_DIR/BUILD_INFO.txt"
GENERATED_ARTIFACTS+=("BUILD_INFO.txt")

log "Writing SHA256SUMS.txt"
(cd "$DIST_DIR" && sha256sum "${GENERATED_ARTIFACTS[@]}" > SHA256SUMS.txt)
cat "$DIST_DIR/SHA256SUMS.txt"

END_TS="$(date +%s)"
ELAPSED=$((END_TS - START_TS))
log "ALL DONE in $((ELAPSED / 60))m$((ELAPSED % 60))s! Artifacts in: $DIST_DIR"
ls -lh "$DIST_DIR"
