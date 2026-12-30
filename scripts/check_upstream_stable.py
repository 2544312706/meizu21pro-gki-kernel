"""Check upstream BakaSU stable releases and decide whether to trigger an automated kernel build.

Rules:
1. Only track official stable releases on GitHub (Baka-SU/BakaSU; non-draft, non-prerelease,
   strict SemVer tag like v1.0.0 / v1.1.0 / v1.0.0-r1; strictly ignores ci, alpha, beta, rc, nightly, dev).
2. Resolve the exact commit SHA of the chosen release tag and probe KERNEL_SU_UAPI_VERSION
   from uapi/supercall.h (supporting `static const __u32`, `#define`, and `DECLARE(...)`).
3. Trigger an automatic build when the stable release tag, resolved tag SHA, or upstream repo changes
   (or when `--force-build` is passed).
4. Compute the next non-colliding repository release tag (e.g. v1.6 -> v1.7) from existing GitHub releases/tags.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE = ROOT / "specs" / "upstream-release-state.json"

STABLE_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?(?:-r(\d+))?$")
# Match `#define KERNEL_SU_UAPI_VERSION 7`, `DECLARE(__u32, KERNEL_SU_UAPI_VERSION, 6)`,
# and `static const __u32 KERNEL_SU_UAPI_VERSION = 7;`, while ignoring comment references
# such as `/* Output: KERNEL_SU_UAPI_VERSION */`.
UAPI_DEFINE_RE = re.compile(r"#\s*define\s+KERNEL_SU_UAPI_VERSION\s*=?\s*(0[xX][0-9a-fA-F]+|\d+)\b")
UAPI_DECLARE_RE = re.compile(r"DECLARE\(\s*[^,]+,\s*KERNEL_SU_UAPI_VERSION\s*,\s*(0[xX][0-9a-fA-F]+|\d+)\s*\)")
UAPI_CONST_RE = re.compile(
    r"(?:^|\n)\s*(?:static\s+)?const\s+[A-Za-z_][A-Za-z0-9_\s]*?\bKERNEL_SU_UAPI_VERSION\s*=\s*(0[xX][0-9a-fA-F]+|\d+)\s*;"
)
RELEASE_VER_RE = re.compile(r"^v(\d+)\.(\d+)$")

GITHUB_REPO = os.environ.get("BAKASU_GITHUB_REPO", "Baka-SU/BakaSU")
SUSFS_GITLAB_API = "https://gitlab.com/api/v4/projects/simonpunk%2Fsusfs4ksu/repository/commits/gki-android14-6.1"

UAPI_CANDIDATE_PATHS = (
    "uapi/supercall.h",
    "kernel/include/uapi/supercall.h",
)


@dataclass
class Candidate:
    source: str
    tag: str
    version_tuple: tuple[int, int, int, int]
    repo_url: str
    ref: str
    sha: str
    uapi: int
    published_at: str
    uapi_path: str = ""


def parse_stable_tag(tag: str) -> tuple[int, int, int, int] | None:
    """Return sortable (major, minor, patch, rev) if tag is a strict stable release, else None."""
    low = tag.lower()
    if any(bad in low for bad in ("ci", "alpha", "beta", "rc", "dev", "nightly", "test", "preview")):
        return None
    m = STABLE_TAG_RE.match(tag.strip())
    if not m:
        return None
    major = int(m.group(1))
    minor = int(m.group(2))
    patch = int(m.group(3) or 0)
    rev = int(m.group(4) or 0)
    return (major, minor, patch, rev)


def http_get_json(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
    retries: int = 2,
) -> object:
    req_headers = {"User-Agent": "KernelGKI-AutoRelease/2.0", "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise
            last_exc = exc
        except Exception as exc:
            last_exc = exc
        if attempt < retries:
            print(f"[info] retry {attempt} for {url}", file=sys.stderr)
    assert last_exc is not None
    raise last_exc


def parse_uapi_version(header_text: str) -> int:
    m = UAPI_CONST_RE.search(header_text) or UAPI_DEFINE_RE.search(header_text) or UAPI_DECLARE_RE.search(header_text)
    if not m:
        return 0
    raw = m.group(1)
    return int(raw, 16) if raw.lower().startswith("0x") else int(raw)


def same_sha(a: str, b: str) -> bool:
    """Prefix-aware SHA comparison supporting both 8+ char short SHAs and full 40-char SHAs."""
    left, right = (a or "").strip().lower(), (b or "").strip().lower()
    if len(left) < 7 or len(right) < 7:
        return False
    return left.startswith(right) or right.startswith(left)


def _github_fetch_content_text(rel_path: str, sha: str, headers: dict[str, str]) -> str | None:
    try:
        sc = http_get_json(
            f"https://api.github.com/repos/{GITHUB_REPO}/contents/{rel_path}?ref={sha}",
            headers=headers,
            timeout=20,
        )
        if isinstance(sc, dict) and sc.get("content"):
            return base64.b64decode(sc["content"]).decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"[info] GitHub contents({rel_path}) failed: {exc}", file=sys.stderr)
    return None


def resolve_github_uapi(sha: str, headers: dict[str, str]) -> tuple[int, str]:
    for cand in UAPI_CANDIDATE_PATHS:
        text = _github_fetch_content_text(cand, sha, headers)
        if text:
            uapi = parse_uapi_version(text)
            if uapi:
                return uapi, cand
    try:
        tree = http_get_json(
            f"https://api.github.com/repos/{GITHUB_REPO}/git/trees/{sha}?recursive=1",
            headers=headers,
            timeout=25,
        )
        paths = [
            str(item["path"])
            for item in (tree.get("tree", []) if isinstance(tree, dict) else [])
            if isinstance(item, dict)
            and item.get("type") == "blob"
            and str(item.get("path", "")).endswith("supercall.h")
            and str(item.get("path", "")) not in UAPI_CANDIDATE_PATHS
        ]
        paths.sort(key=lambda p: ("uapi" not in p.lower(), len(p)))
        for rel_path in paths:
            text = _github_fetch_content_text(rel_path, sha, headers)
            if text:
                uapi = parse_uapi_version(text)
                if uapi:
                    print(f"[info] GitHub UAPI header auto-resolved at {rel_path}", file=sys.stderr)
                    return uapi, rel_path
    except Exception as exc:
        print(f"[warn] GitHub UAPI tree discovery failed: {exc}", file=sys.stderr)
    return 0, ""


def probe_github(token: str | None) -> Candidate | None:
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    releases = http_get_json(
        f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=20",
        headers=headers,
        timeout=20,
    )
    assert isinstance(releases, list)
    best_rel = None
    best_ver: tuple[int, int, int, int] = (-1, -1, -1, -1)
    for rel in releases:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "")
        vt = parse_stable_tag(tag)
        if vt is not None and vt > best_ver:
            best_ver = vt
            best_rel = rel
    if best_rel is None:
        return None

    chosen_tag = str(best_rel["tag_name"])
    commit = http_get_json(
        f"https://api.github.com/repos/{GITHUB_REPO}/commits/{chosen_tag}",
        headers=headers,
        timeout=20,
    )
    assert isinstance(commit, dict)
    sha = str(commit["sha"])

    uapi, uapi_path = resolve_github_uapi(sha, headers)
    if not uapi:
        print("[warn] GitHub UAPI parse failed across candidate paths and tree scan", file=sys.stderr)

    return Candidate(
        source="github",
        tag=chosen_tag,
        version_tuple=best_ver,
        repo_url=f"https://github.com/{GITHUB_REPO}.git",
        ref=chosen_tag,
        sha=sha,
        uapi=uapi,
        published_at=str(best_rel.get("published_at") or ""),
        uapi_path=uapi_path,
    )


def probe_susfs_sha(fallback_sha: str) -> str:
    try:
        data = http_get_json(SUSFS_GITLAB_API, timeout=12)
        if isinstance(data, dict) and data.get("id"):
            return str(data["id"])
    except Exception as exc:
        print(f"[info] GitLab susfs4ksu probe skipped ({exc}); using cached sha", file=sys.stderr)
    return fallback_sha


def get_existing_tags(repo_slug: str | None, token: str | None) -> set[str]:
    tags: set[str] = set()
    try:
        out = subprocess.check_output(["git", "tag", "-l"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL)
        tags.update(t.strip() for t in out.splitlines() if t.strip())
    except Exception:
        pass
    if repo_slug:
        try:
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            rels = http_get_json(
                f"https://api.github.com/repos/{repo_slug}/releases?per_page=30",
                headers=headers,
                timeout=15,
            )
            if isinstance(rels, list):
                for r in rels:
                    if r.get("tag_name"):
                        tags.add(str(r["tag_name"]))
        except Exception as exc:
            print(f"[warn] Failed to list repo releases for tag collision check: {exc}", file=sys.stderr)
    return tags


def compute_next_release_tag(current_ver: str, existing_tags: set[str], override: str | None) -> str:
    if override:
        cand = override.strip()
        if cand in existing_tags:
            print(f"[warn] Explicit release tag {cand} already exists; gh release create will fail", file=sys.stderr)
        return cand
    best_major, best_minor = 1, 6
    for t in [current_ver, *existing_tags]:
        m = RELEASE_VER_RE.match(t.strip())
        if m:
            maj, mn = int(m.group(1)), int(m.group(2))
            if (maj, mn) > (best_major, best_minor):
                best_major, best_minor = maj, mn
    cand = f"v{best_major}.{best_minor + 1}"
    while cand in existing_tags:
        best_minor += 1
        cand = f"v{best_major}.{best_minor + 1}"
    return cand


def main() -> int:
    ap = argparse.ArgumentParser(description="Check BakaSU stable releases for automated GKI builds.")
    ap.add_argument("--state", type=Path, default=DEFAULT_STATE, help="Path to upstream-release-state.json")
    ap.add_argument("--force-build", action="store_true", help="Force build even if stable tag/SHA unchanged")
    ap.add_argument("--dry-run", action="store_true", help="Report decision without setting run_build=true")
    ap.add_argument("--release-tag", default="", help="Optional explicit release tag override (e.g. v1.7)")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""), help="Target GitHub repo owner/name")
    ap.add_argument("--github-output", type=Path, default=None, help="Write outputs to GITHUB_OUTPUT file")
    args = ap.parse_args()

    state = json.loads(args.state.read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None

    chosen = probe_github(token)
    if chosen is None:
        print("ERROR: No upstream BakaSU stable release candidate could be queried.", file=sys.stderr)
        return 1

    cur_tag = str(state.get("bakasu_tag", ""))
    cur_sha = str(state.get("bakasu_sha", ""))
    cur_repo = str(state.get("bakasu_repo", ""))
    cur_uapi = int(state.get("bakasu_uapi", 0) or 0)
    susfs_sha = probe_susfs_sha(str(state.get("susfs_sha", "")))

    # Never emit 0 when UAPI probing fails; carry forward last known value and mark bakasu_uapi_known=false.
    uapi_known = chosen.uapi > 0
    eff_uapi = chosen.uapi if uapi_known else cur_uapi
    if not uapi_known:
        print("[warn] Upstream UAPI probe failed; preserving last known UAPI without overwriting state", file=sys.stderr)

    tag_changed = chosen.tag != cur_tag
    sha_changed = not same_sha(cur_sha, chosen.sha)
    repo_changed = bool(cur_repo) and (cur_repo != chosen.repo_url)

    if args.force_build:
        should_build = True
        reason = f"Manual force_build requested (BakaSU {chosen.tag} @ {chosen.sha[:8]}, UAPI {eff_uapi})"
    elif tag_changed or sha_changed or repo_changed:
        should_build = True
        uapi_note = (
            f"UAPI {cur_uapi} -> {eff_uapi}"
            if uapi_known
            else f"UAPI {cur_uapi} -> {eff_uapi} (probe failed, keeping previous value)"
        )
        prev_desc = f"{cur_tag} @ {cur_sha[:8]}" if cur_tag and cur_sha else "initial BakaSU baseline"
        reason = (
            f"New stable BakaSU release {chosen.tag} @ {chosen.sha[:8]} "
            f"(was {prev_desc}), {uapi_note}"
        )
    else:
        should_build = False
        reason = (
            f"Up to date: stable BakaSU release {chosen.tag} (UAPI {eff_uapi}, "
            f"{chosen.sha[:8]}) already released as {state.get('release_version')}"
        )

    run_build = should_build and (not args.dry_run)
    existing_tags = get_existing_tags(args.repo or None, token)
    next_tag = compute_next_release_tag(
        str(state.get("release_version", "v1.6")),
        existing_tags,
        args.release_tag or None,
    )

    outputs = {
        "should_build": "true" if should_build else "false",
        "run_build": "true" if run_build else "false",
        "reason": reason,
        "release_tag": next_tag,
        "bakasu_source": chosen.source,
        "bakasu_tag": chosen.tag,
        "bakasu_repo": chosen.repo_url,
        "bakasu_ref": chosen.ref,
        "bakasu_sha": chosen.sha,
        "bakasu_short_sha": chosen.sha[:8],
        "bakasu_uapi": str(eff_uapi),
        "bakasu_uapi_known": "true" if uapi_known else "false",
        "bakasu_uapi_path": chosen.uapi_path,
        "susfs_sha": susfs_sha,
        "prev_release_version": str(state.get("release_version", "")),
        "prev_bakasu_tag": cur_tag,
    }

    print(json.dumps(outputs, indent=2, ensure_ascii=False))
    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as fh:
            for k, v in outputs.items():
                fh.write(f"{k}={v}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
