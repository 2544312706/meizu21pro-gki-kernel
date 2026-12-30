"""Check upstream SukiSU-Nova stable releases and decide whether to trigger an automated kernel build.

Rules:
1. Only track official stable releases (non-draft, non-prerelease, semver tag like v3.0.0 / v3.1.0 / v3.0.0-r1;
   strictly ignores manager-ci, alpha, beta, rc, nightly, dev).
2. Query GitHub (SukiSU-Nova/SukiSU-Nova) as primary source and optionally Forgejo
   (git.zako.shirkneko.top:20004/shirkneko/SukiSU) as best-effort secondary source (network errors on Forgejo
   are non-fatal).
3. Require BOTH a new stable release tag AND a new commit on the `builtin` kernel branch before triggering
   an automatic build (prevents wasting CI cycles when only a manager release was cut before `builtin` synced).
4. Compute the next non-colliding repository release tag (e.g. v1.5 -> v1.6) from existing GitHub releases/tags.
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
# Match both legacy `#define KERNEL_SU_UAPI_VERSION 7` and `DECLARE(__u32, KERNEL_SU_UAPI_VERSION, 6)`,
# while ignoring comment references such as `/* Output: KERNEL_SU_UAPI_VERSION */`.
UAPI_DEFINE_RE = re.compile(r"#\s*define\s+KERNEL_SU_UAPI_VERSION\s*=?\s*(0[xX][0-9a-fA-F]+|\d+)\b")
UAPI_DECLARE_RE = re.compile(r"DECLARE\(\s*[^,]+,\s*KERNEL_SU_UAPI_VERSION\s*,\s*(0[xX][0-9a-fA-F]+|\d+)\s*\)")
RELEASE_VER_RE = re.compile(r"^v(\d+)\.(\d+)$")

GITHUB_REPO = os.environ.get("SUKISU_GITHUB_REPO", "SukiSU-Nova/SukiSU-Nova")
FORGEJO_BASE = os.environ.get("FORGEJO_BASE", "https://git.zako.shirkneko.top:20004")
FORGEJO_REPO = os.environ.get("FORGEJO_REPO", "shirkneko/SukiSU")
SUSFS_GITLAB_API = "https://gitlab.com/api/v4/projects/simonpunk%2Fsusfs4ksu/repository/commits/gki-android14-6.1"

UAPI_CANDIDATE_PATHS = (
    "kernel/include/uapi/supercall.h",
    "uapi/supercall.h",
)


@dataclass
class Candidate:
    source: str
    tag: str
    version_tuple: tuple[int, int, int, int]
    repo_url: str
    branch: str
    builtin_sha: str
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
    req_headers = {"User-Agent": "KernelGKI-AutoRelease/1.1", "Accept": "application/json"}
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


def http_get_text(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
    retries: int = 2,
) -> str:
    req_headers = {"User-Agent": "KernelGKI-AutoRelease/1.1"}
    if headers:
        req_headers.update(headers)
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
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
    m = UAPI_DEFINE_RE.search(header_text) or UAPI_DECLARE_RE.search(header_text)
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


def _forgejo_fetch_text(base_api: str, rel_path: str, sha: str) -> str | None:
    raw_urls = (
        f"{FORGEJO_BASE}/{FORGEJO_REPO}/raw/commit/{sha}/{rel_path}",
        f"{base_api}/raw/{rel_path}?ref={sha}",
    )
    for url in raw_urls:
        try:
            return http_get_text(url, timeout=12)
        except Exception as exc:
            print(f"[info] Forgejo raw({rel_path}) failed: {exc}", file=sys.stderr)
    try:
        data = http_get_json(f"{base_api}/contents/{rel_path}?ref={sha}", timeout=12)
        if isinstance(data, dict) and data.get("content"):
            enc = str(data.get("encoding") or "base64").lower()
            body = str(data["content"])
            return body if enc == "none" else base64.b64decode(body).decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"[info] Forgejo contents({rel_path}) failed: {exc}", file=sys.stderr)
    return None


def resolve_forgejo_uapi(base_api: str, sha: str) -> tuple[int, str]:
    for cand in UAPI_CANDIDATE_PATHS:
        text = _forgejo_fetch_text(base_api, cand, sha)
        if text:
            uapi = parse_uapi_version(text)
            if uapi:
                return uapi, cand
    try:
        tree = http_get_json(f"{base_api}/git/trees/{sha}?recursive=true", timeout=15)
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
            text = _forgejo_fetch_text(base_api, rel_path, sha)
            if text:
                uapi = parse_uapi_version(text)
                if uapi:
                    print(f"[info] Forgejo UAPI header auto-resolved at {rel_path}", file=sys.stderr)
                    return uapi, rel_path
    except Exception as exc:
        print(f"[warn] Forgejo UAPI tree discovery failed: {exc}", file=sys.stderr)
    return 0, ""


def probe_github(token: str | None) -> Candidate | None:
    headers = {}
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

    commit = http_get_json(
        f"https://api.github.com/repos/{GITHUB_REPO}/commits/builtin",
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
        tag=str(best_rel["tag_name"]),
        version_tuple=best_ver,
        repo_url=f"https://github.com/{GITHUB_REPO}.git",
        branch="builtin",
        builtin_sha=sha,
        uapi=uapi,
        published_at=str(best_rel.get("published_at") or ""),
        uapi_path=uapi_path,
    )


def probe_forgejo() -> Candidate | None:
    """Best-effort check of SukiSU-Nova Forgejo mirror; returns None on timeout/TLS error."""
    base_api = f"{FORGEJO_BASE}/api/v1/repos/{FORGEJO_REPO}"
    try:
        releases = http_get_json(f"{base_api}/releases?limit=20", timeout=10)
    except Exception as exc:
        print(f"[info] Forgejo unreachable (skipped cleanly): {exc}", file=sys.stderr)
        return None
    if not isinstance(releases, list):
        return None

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

    try:
        br = http_get_json(f"{base_api}/branches/builtin", timeout=10)
        assert isinstance(br, dict)
        sha = str(br["commit"]["id"])
    except Exception as exc:
        print(f"[info] Forgejo builtin branch unavailable (skipped): {exc}", file=sys.stderr)
        return None

    uapi, uapi_path = resolve_forgejo_uapi(base_api, sha)
    if not uapi:
        print("[warn] Forgejo UAPI parse failed across candidate paths and tree scan", file=sys.stderr)

    return Candidate(
        source="forgejo",
        tag=str(best_rel["tag_name"]),
        version_tuple=best_ver,
        repo_url=f"{FORGEJO_BASE}/{FORGEJO_REPO}.git",
        branch="builtin",
        builtin_sha=sha,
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
    best_major, best_minor = 1, 5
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
    ap = argparse.ArgumentParser(description="Check SukiSU-Nova stable releases for automated GKI builds.")
    ap.add_argument("--state", type=Path, default=DEFAULT_STATE, help="Path to upstream-release-state.json")
    ap.add_argument("--force-build", action="store_true", help="Force build even if stable tag/SHA unchanged")
    ap.add_argument("--dry-run", action="store_true", help="Report decision without setting run_build=true")
    ap.add_argument("--release-tag", default="", help="Optional explicit release tag override (e.g. v1.6)")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""), help="Target GitHub repo owner/name")
    ap.add_argument("--no-forgejo", action="store_true", help="Skip Forgejo secondary probe")
    ap.add_argument("--github-output", type=Path, default=None, help="Write outputs to GITHUB_OUTPUT file")
    args = ap.parse_args()

    state = json.loads(args.state.read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None

    candidates: list[Candidate] = []
    gh_cand = probe_github(token)
    if gh_cand is not None:
        candidates.append(gh_cand)
    if not args.no_forgejo:
        fj_cand = probe_forgejo()
        if fj_cand is not None:
            candidates.append(fj_cand)

    if not candidates:
        print("ERROR: No upstream SukiSU-Nova stable release candidate could be queried.", file=sys.stderr)
        return 1

    # Prefer strictly higher semver; on tie, prefer GitHub (more reliable for Actions runners)
    candidates.sort(key=lambda c: (c.version_tuple, 1 if c.source == "github" else 0), reverse=True)
    chosen = candidates[0]

    cur_tag = str(state.get("sukisu_tag", ""))
    cur_sha = str(state.get("sukisu_sha", ""))
    cur_uapi = int(state.get("sukisu_uapi", 0) or 0)
    susfs_sha = probe_susfs_sha(str(state.get("susfs_sha", "")))

    # Never emit 0 when UAPI probing fails; carry forward last known value and mark sukisu_uapi_known=false.
    uapi_known = chosen.uapi > 0
    eff_uapi = chosen.uapi if uapi_known else cur_uapi
    if not uapi_known:
        print("[warn] Upstream UAPI probe failed; preserving last known UAPI without overwriting state", file=sys.stderr)

    tag_changed = chosen.tag != cur_tag
    sha_changed = not same_sha(cur_sha, chosen.builtin_sha)

    if args.force_build:
        should_build = True
        reason = f"Manual force_build requested (SukiSU-Nova {chosen.tag} @ {chosen.builtin_sha[:8]}, UAPI {eff_uapi})"
    elif tag_changed and sha_changed:
        should_build = True
        uapi_note = (
            f"UAPI {cur_uapi} -> {eff_uapi}"
            if uapi_known
            else f"UAPI {cur_uapi} -> {eff_uapi} (probe failed, keeping previous value)"
        )
        reason = (
            f"New stable release {chosen.tag} (was {cur_tag}) with updated builtin SHA "
            f"{chosen.builtin_sha[:8]} (was {cur_sha[:8]}), {uapi_note}"
        )
    elif tag_changed and not sha_changed:
        should_build = False
        reason = (
            f"Stable release {chosen.tag} detected, but builtin branch SHA ({chosen.builtin_sha[:8]}) "
            f"has not updated past {cur_sha[:8]} yet — waiting for kernel branch sync"
        )
    else:
        should_build = False
        reason = (
            f"Up to date: stable release {chosen.tag} (UAPI {eff_uapi}, "
            f"builtin {chosen.builtin_sha[:8]}) already released as {state.get('release_version')}"
        )

    run_build = should_build and (not args.dry_run)
    existing_tags = get_existing_tags(args.repo or None, token)
    next_tag = compute_next_release_tag(
        str(state.get("release_version", "v1.5")),
        existing_tags,
        args.release_tag or None,
    )

    outputs = {
        "should_build": "true" if should_build else "false",
        "run_build": "true" if run_build else "false",
        "reason": reason,
        "release_tag": next_tag,
        "sukisu_source": chosen.source,
        "sukisu_tag": chosen.tag,
        "sukisu_repo": chosen.repo_url,
        "sukisu_branch": chosen.branch,
        "sukisu_sha": chosen.builtin_sha,
        "sukisu_short_sha": chosen.builtin_sha[:8],
        "sukisu_uapi": str(eff_uapi),
        "sukisu_uapi_known": "true" if uapi_known else "false",
        "sukisu_uapi_path": chosen.uapi_path,
        "susfs_sha": susfs_sha,
        "prev_release_version": str(state.get("release_version", "")),
        "prev_sukisu_tag": cur_tag,
    }

    print(json.dumps(outputs, indent=2, ensure_ascii=False))
    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as fh:
            for k, v in outputs.items():
                fh.write(f"{k}={v}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
