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
UAPI_RE = re.compile(r"KERNEL_SU_UAPI_VERSION\s*[,)\s=]+(\d+)")
RELEASE_VER_RE = re.compile(r"^v(\d+)\.(\d+)$")

GITHUB_REPO = "SukiSU-Nova/SukiSU-Nova"
FORGEJO_BASE = "https://git.zako.shirkneko.top:20004"
FORGEJO_REPO = "shirkneko/SukiSU"
SUSFS_GITLAB_API = "https://gitlab.com/api/v4/projects/simonpunk%2Fsusfs4ksu/repository/commits/gki-android14-6.1"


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


def http_get_json(url: str, headers: dict[str, str] | None = None, timeout: int = 15) -> object:
    req_headers = {"User-Agent": "KernelGKI-AutoRelease/1.0", "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def http_get_text(url: str, headers: dict[str, str] | None = None, timeout: int = 15) -> str:
    req_headers = {"User-Agent": "KernelGKI-AutoRelease/1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_uapi_version(header_text: str) -> int:
    m = UAPI_RE.search(header_text)
    return int(m.group(1)) if m else 0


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

    uapi = 0
    try:
        sc = http_get_json(
            f"https://api.github.com/repos/{GITHUB_REPO}/contents/kernel/include/uapi/supercall.h?ref={sha}",
            headers=headers,
            timeout=20,
        )
        assert isinstance(sc, dict)
        raw = base64.b64decode(sc["content"]).decode("utf-8", errors="replace")
        uapi = parse_uapi_version(raw)
    except Exception as exc:
        print(f"[warn] GitHub UAPI parse failed: {exc}", file=sys.stderr)

    return Candidate(
        source="github",
        tag=str(best_rel["tag_name"]),
        version_tuple=best_ver,
        repo_url=f"https://github.com/{GITHUB_REPO}.git",
        branch="builtin",
        builtin_sha=sha,
        uapi=uapi,
        published_at=str(best_rel.get("published_at") or ""),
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

    uapi = 0
    try:
        raw = http_get_text(f"{base_api}/raw/kernel/include/uapi/supercall.h?ref={sha}", timeout=10)
        uapi = parse_uapi_version(raw)
    except Exception as exc:
        print(f"[warn] Forgejo UAPI parse failed: {exc}", file=sys.stderr)

    return Candidate(
        source="forgejo",
        tag=str(best_rel["tag_name"]),
        version_tuple=best_ver,
        repo_url=f"{FORGEJO_BASE}/{FORGEJO_REPO}.git",
        branch="builtin",
        builtin_sha=sha,
        uapi=uapi,
        published_at=str(best_rel.get("published_at") or ""),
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
        return override.strip()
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
    cur_uapi = int(state.get("sukisu_uapi", 0))
    susfs_sha = probe_susfs_sha(str(state.get("susfs_sha", "")))

    tag_changed = chosen.tag != cur_tag
    sha_changed = chosen.builtin_sha != cur_sha

    if args.force_build:
        should_build = True
        reason = f"Manual force_build requested (SukiSU-Nova {chosen.tag} @ {chosen.builtin_sha[:8]}, UAPI {chosen.uapi})"
    elif tag_changed and sha_changed:
        should_build = True
        reason = (
            f"New stable release {chosen.tag} (was {cur_tag}) with updated builtin SHA "
            f"{chosen.builtin_sha[:8]} (was {cur_sha[:8]}), UAPI {cur_uapi} -> {chosen.uapi}"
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
            f"Up to date: stable release {chosen.tag} (UAPI {chosen.uapi}, "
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
        "sukisu_uapi": str(chosen.uapi),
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
