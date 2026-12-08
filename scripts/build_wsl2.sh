#!/usr/bin/env bash
# Meizu 21 Pro (m2481 / Flyme 12.7.0.0A) Local WSL2 Accelerated GKI Build Script
# Release variants (stock SmartSwap & Meizu hooks always preserved by default):
#   1. Droidspaces-KPM  (SukiSU-Nova + SUSFS + Droidspaces + KPM)
#   2. Droidspaces      (SukiSU-Nova + SUSFS + Droidspaces, no KPM)
#   3. KPM              (SukiSU-Nova + SUSFS + KPM)
#   4. noKPM            (SukiSU-Nova + SUSFS, no KPM)
#
# Usage:
#   bash scripts/build_wsl2.sh [options]
#     --all-variants    Build all 4 Release variants & generate dist/SHA256SUMS.txt
#     --no-droidspaces  Build base KPM & noKPM variants (skip patch 10 & droidspaces.fragment)
#     --no-kpm          Skip KPM injection (only emit non-KPM image for the selected track)
#     --no-repack       Skip 96MB AVB0 boot.img repacking
#     --clean-out       Wipe out/ before compiling (default keeps out/ for fast incremental builds)
#     --update-upstream Pull latest SukiSU-Nova & susfs4ksu (default uses cached verified commits)
#     --version TAG     Optional suffix for output filenames (e.g. --version v1.4)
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
DIST_DIR="${DIST_DIR:-$REPO_DIR/dist}"
STOCK_BOOT="${STOCK_BOOT:-$REPO_DIR/output/boot.img}"
LOCALVERSION="${LOCALVERSION:--android14-11-maybe-dirty}"
JOBS="${JOBS:-$(nproc)}"

CLEAN_OUT=0
ENABLE_KPM=1
ENABLE_DROIDSPACES=1
ALL_VARIANTS=0
ENABLE_REPACK=1
UPDATE_UPSTREAM=0
VERSION_TAG=""

while [ $# -gt 0 ]; do
  case "$1" in
    --all-variants) ALL_VARIANTS=1 ;;
    --no-droidspaces) ENABLE_DROIDSPACES=0 ;;
    --no-kpm) ENABLE_KPM=0 ;;
    --no-repack) ENABLE_REPACK=0 ;;
    --clean-out) CLEAN_OUT=1 ;;
    --update-upstream) UPDATE_UPSTREAM=1 ;;
    --version)
      shift
      VERSION_TAG="${1:-}"
      [ -n "$VERSION_TAG" ] || { echo "[ERROR] --version requires a tag (e.g. v1.4)" >&2; exit 1; }
      ;;
    -h|--help)
      sed -n '2,23p' "$0"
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
  git -C "$SUKISU_DIR" pull --ff-only
fi

if [ ! -d "$SUSFS_DIR/.git" ]; then
  log "Cloning susfs4ksu (gki-android14-6.1) -> $SUSFS_DIR"
  git clone --depth=1 -b gki-android14-6.1 https://gitlab.com/simonpunk/susfs4ksu.git "$SUSFS_DIR"
elif [ "$UPDATE_UPSTREAM" -eq 1 ]; then
  log "Updating susfs4ksu (gki-android14-6.1)"
  git -C "$SUSFS_DIR" pull --ff-only
fi

if [ "$ENABLE_KPM" -eq 1 ] && { [ ! -x "$KPM_DIR/kptools-linux" ] || [ ! -s "$KPM_DIR/kpimg" ]; }; then
  log "Downloading SukiSU-Nova KPM ABI v2 tools -> $KPM_DIR"
  mkdir -p "$KPM_DIR"
  curl -fsSL "https://raw.githubusercontent.com/SukiSU-Nova/SukiSU_patch/main/kpm/kptools-linux" -o "$KPM_DIR/kptools-linux"
  curl -fsSL "https://raw.githubusercontent.com/SukiSU-Nova/SukiSU_patch/main/kpm/kpimg" -o "$KPM_DIR/kpimg"
  chmod +x "$KPM_DIR/kptools-linux"
fi

export PATH="$CLANG_DIR/bin:$PATH"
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

GENERATED_BOOTS=()

build_track() {
  local with_ds="$1"   # 1 = Droidspaces track, 0 = base track
  local do_clean="$2"
  local track_label="base"
  local kpm_variant="KPM"
  local nokpm_variant="noKPM"
  if [ "$with_ds" -eq 1 ]; then
    track_label="Droidspaces"
    kpm_variant="Droidspaces-KPM"
    nokpm_variant="Droidspaces"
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

  ln -sfn "$SUKISU_DIR" "$KERNEL_DIR/KernelSU"
  ln -sfn ../KernelSU/kernel drivers/kernelsu
  grep -q "kernelsu" drivers/Makefile || printf '\nobj-$(CONFIG_KSU) += kernelsu/\n' >> drivers/Makefile
  grep -q 'source "drivers/kernelsu/Kconfig"' drivers/Kconfig || \
    sed -i '/endmenu/i\source "drivers/kernelsu/Kconfig"' drivers/Kconfig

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

  local img_nokpm="$DIST_DIR/Image-${nokpm_variant}${ver_suffix}"
  local img_kpm="$DIST_DIR/Image-${kpm_variant}${ver_suffix}"
  cp "$KERNEL_DIR/out/arch/arm64/boot/Image" "$img_nokpm"
  cp "$KERNEL_DIR/out/Module.symvers" "$DIST_DIR/Module.symvers-${track_label}${ver_suffix}"
  cp "$KERNEL_DIR/out/.config" "$DIST_DIR/kernel.config-${track_label}${ver_suffix}"

  if [ "$ENABLE_KPM" -eq 1 ]; then
    log "Injecting SukiSU-Nova KPM ABI v2 -> $(basename "$img_kpm")"
    local skey
    skey="$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
    "$KPM_DIR/kptools-linux" -p \
      -i "$img_nokpm" \
      -k "$KPM_DIR/kpimg" \
      -o "$img_kpm" \
      -s "$skey"
    test -s "$img_kpm"
    "$KPM_DIR/kptools-linux" -l -i "$img_kpm"
  fi

  if [ "$ENABLE_REPACK" -eq 1 ] && [ -f "$STOCK_BOOT" ]; then
    log "Repacking 96MB AVB0 boot images (${track_label})"
    local boot_nokpm="$DIST_DIR/boot-meizu21Pro-12.7.0.0A-6.1.25-SukiSU-Nova-SUSFS-${nokpm_variant}${ver_suffix}.img"
    local boot_kpm="$DIST_DIR/boot-meizu21Pro-12.7.0.0A-6.1.25-SukiSU-Nova-SUSFS-${kpm_variant}${ver_suffix}.img"
    if [ "$ENABLE_KPM" -eq 1 ]; then
      python3 "$REPO_DIR/scripts/repack_boot_v4.py" \
        --stock-boot "$STOCK_BOOT" \
        --kernel "$img_kpm" \
        --out "$boot_kpm" \
        --with-unsigned-avb
      GENERATED_BOOTS+=("$(basename "$boot_kpm")")
    fi
    python3 "$REPO_DIR/scripts/repack_boot_v4.py" \
      --stock-boot "$STOCK_BOOT" \
      --kernel "$img_nokpm" \
      --out "$boot_nokpm" \
      --with-unsigned-avb
    GENERATED_BOOTS+=("$(basename "$boot_nokpm")")
  fi
}

if [ "$ALL_VARIANTS" -eq 1 ]; then
  ENABLE_KPM=1
  build_track 1 "$CLEAN_OUT"
  build_track 0 0
else
  build_track "$ENABLE_DROIDSPACES" "$CLEAN_OUT"
fi

if [ "${#GENERATED_BOOTS[@]}" -gt 0 ]; then
  log "Writing SHA256SUMS.txt"
  (cd "$DIST_DIR" && sha256sum "${GENERATED_BOOTS[@]}" > SHA256SUMS.txt)
  cat "$DIST_DIR/SHA256SUMS.txt"
fi

END_TS="$(date +%s)"
ELAPSED=$((END_TS - START_TS))
log "ALL DONE in $((ELAPSED / 60))m$((ELAPSED % 60))s! Artifacts in: $DIST_DIR"
ls -lh "$DIST_DIR"
