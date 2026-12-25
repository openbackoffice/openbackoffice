"""Publish a blog post to the company site as a GitHub pull request (tenant B-WEB-1).

Replaces the WordPress draft push (content_wordpress, D2/D3). The contract is
`docs/content-contract.md` in the site's repository (the bot: tenant B-site):

  * branch `erp/post-<slug>-<yyyymmddhhmm>` from `main`, ONE commit per publish,
    built through the Git Data API (blobs → tree → commit → ref)
  * only paths under `src/content/`: the entry in `posts.json`, the two body
    files, the picture originals under `media/`
  * a pull request to `main`, title `Post: <EN title>`; the operator merges, the
    ERP never merges and never pushes to `main`
  * an OPEN pull request for the same slug is updated (a new commit on its
    branch), not doubled

Every HTTP call goes through `company_website.github` → `company_website._http`,
the one door the test suite closes.
"""
from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from app.services.company_website import WebsiteConfig, WebsiteError, github

logger = logging.getLogger(__name__)

CONTENT_ROOT = "src/content"
POSTS_JSON = f"{CONTENT_ROOT}/posts.json"
BRANCH_PREFIX = "erp/post-"

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
#: The site's reserved paths (tools/check_content.py RESERVED, kept in step).
RESERVED_SLUGS = frozenset({
    "about", "blog", "gallery", "imprint", "privacy-policy", "de", "en", "api", "assets",
    "oauth-callback", "wp-content", "feed", "category", "tag", "author", "page",
})
MEDIA_KEY_RE = re.compile(r"^[a-z0-9-]{3,81}$")


def slugify(text: str) -> str:
    """'Fynbos is back!' → 'fynbos-is-back'. Umlauts spelled out, never dropped."""
    text = (text or "").lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss"), ("é", "e"), ("è", "e")):
        text = text.replace(a, b)
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return re.sub(r"-{2,}", "-", text)[:80].strip("-")


def check_slug(slug: str) -> Optional[str]:
    """None when fine, else the sentence for the screen."""
    if not SLUG_RE.match(slug or ""):
        return "The address may only use a-z, 0-9 and single dashes."
    if slug in RESERVED_SLUGS:
        return f"'{slug}' is a reserved address on the site."
    return None


@dataclass
class PostFiles:
    """Everything one post consists of, ready to commit."""

    slug: str
    entry: dict            # the posts.json object
    body_en: str
    body_de: str
    #: media key with extension ("fynbos-is-back-01.jpg") → bytes
    media: dict[str, bytes]


@dataclass
class PullRequestResult:
    number: int
    url: str
    branch: str
    updated: bool          # True = an open PR for this slug got a new commit


async def _json(response, what: str, ok: tuple[int, ...] = (200, 201)) -> dict:
    if response.status_code not in ok:
        raise WebsiteError(f"GitHub {what}: {response.status_code} {response.text[:200]}")
    return response.json()


async def _find_open_pr(config: WebsiteConfig, slug: str) -> Optional[dict]:
    owner = config.repo.split("/", 1)[0]
    pulls = await _json(
        await github(config, "GET", "/pulls", params={"state": "open", "per_page": 100}),
        "list pull requests",
    )
    prefix = f"{BRANCH_PREFIX}{slug}-"
    for pr in pulls:
        head = pr.get("head") or {}
        if (head.get("ref") or "").startswith(prefix) and (
            (head.get("repo") or {}).get("owner", {}).get("login", owner) == owner
        ):
            return pr
    return None


async def _read_posts(config: WebsiteConfig, ref: str) -> list:
    data = await _json(
        await github(config, "GET", f"/contents/{POSTS_JSON}", params={"ref": ref}),
        "read posts.json",
    )
    try:
        raw = base64.b64decode(data.get("content") or "").decode("utf-8")
        posts = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise WebsiteError(f"posts.json on {ref} is not readable JSON: {exc}") from exc
    if not isinstance(posts, list):
        raise WebsiteError("posts.json is not a list.")
    return posts


def merge_entry(posts: list, entry: dict) -> list:
    """Replace the object with the same slug, or append. Order is the site's
    business (build.py sorts by date), so an existing entry keeps its place."""
    out, replaced = [], False
    for p in posts:
        if isinstance(p, dict) and p.get("slug") == entry["slug"]:
            out.append(entry)
            replaced = True
        else:
            out.append(p)
    if not replaced:
        out.append(entry)
    return out


async def _blob(config: WebsiteConfig, data: bytes) -> str:
    created = await _json(
        await github(config, "POST", "/git/blobs", json={
            "content": base64.b64encode(data).decode("ascii"), "encoding": "base64",
        }),
        "create blob",
    )
    return created["sha"]


def pr_body(excerpt_en: str, item_id: int, pushed_by: str, item_url: str) -> str:
    return (
        f"{excerpt_en.strip()}\n\n"
        f"ERP item: {item_id} · published by {pushed_by}\n\n"
        "Merge = goes live within about ten minutes (cron on the web server).\n\n"
        f"{item_url}"
    )


async def open_or_update_pr(
    config: WebsiteConfig,
    files: PostFiles,
    *,
    title_en: str,
    body: str,
    now: Optional[datetime] = None,
) -> PullRequestResult:
    """One commit with every file of the post, on a fresh branch or on the open
    PR's branch, then the PR itself. Raises WebsiteError on any refusal."""
    now = now or datetime.utcnow()
    existing = await _find_open_pr(config, files.slug)
    if existing is not None:
        branch = existing["head"]["ref"]
        parent = existing["head"]["sha"]
    else:
        branch = f"{BRANCH_PREFIX}{files.slug}-{now:%Y%m%d%H%M}"
        main = await _json(await github(config, "GET", "/git/ref/heads/main"), "read main")
        parent = main["object"]["sha"]
    parent_commit = await _json(await github(config, "GET", f"/git/commits/{parent}"), "read commit")
    base_tree = parent_commit["tree"]["sha"]

    posts = merge_entry(await _read_posts(config, parent), files.entry)
    contents: dict[str, bytes] = {
        POSTS_JSON: (json.dumps(posts, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        f"{CONTENT_ROOT}/posts/{files.slug}.en.html": files.body_en.encode("utf-8"),
        f"{CONTENT_ROOT}/posts/{files.slug}.de.html": files.body_de.encode("utf-8"),
    }
    for name, data in files.media.items():
        contents[f"{CONTENT_ROOT}/media/{name}"] = data
    for path in contents:
        # The contract's hard line: a PR that touches anything else is a human's.
        if not path.startswith(f"{CONTENT_ROOT}/") or ".." in path:
            raise WebsiteError(f"Refusing to write outside {CONTENT_ROOT}/: {path}")

    tree_items = [
        {"path": path, "mode": "100644", "type": "blob", "sha": await _blob(config, data)}
        for path, data in contents.items()
    ]
    tree = await _json(
        await github(config, "POST", "/git/trees", json={"base_tree": base_tree, "tree": tree_items}),
        "create tree",
    )
    commit = await _json(
        await github(config, "POST", "/git/commits", json={
            "message": f"Post: {title_en}" + (" (update)" if existing else ""),
            "tree": tree["sha"],
            "parents": [parent],
        }),
        "create commit",
    )
    if existing is not None:
        await _json(
            await github(config, "PATCH", f"/git/refs/heads/{branch}",
                         json={"sha": commit["sha"], "force": False}),
            "move branch",
        )
        pr = await _json(
            await github(config, "PATCH", f"/pulls/{existing['number']}",
                         json={"title": f"Post: {title_en}", "body": body}),
            "update pull request",
        )
        return PullRequestResult(number=pr["number"], url=pr["html_url"], branch=branch, updated=True)

    await _json(
        await github(config, "POST", "/git/refs",
                     json={"ref": f"refs/heads/{branch}", "sha": commit["sha"]}),
        "create branch",
    )
    pr = await _json(
        await github(config, "POST", "/pulls", json={
            "title": f"Post: {title_en}", "head": branch, "base": "main", "body": body,
        }),
        "open pull request",
    )
    return PullRequestResult(number=pr["number"], url=pr["html_url"], branch=branch, updated=False)


async def pr_state(config: WebsiteConfig, number: int) -> str:
    """'open' | 'merged' | 'closed' for the status line in the ERP."""
    pr = await _json(await github(config, "GET", f"/pulls/{number}"), "read pull request")
    if pr.get("merged_at"):
        return "merged"
    return pr.get("state") or "open"


@dataclass
class BuildStatus:
    #: 'pending' | 'success' | 'failure' | 'unknown' | 'merged' | 'closed'
    state: str
    url: str
    #: The failing check's own one-line summary, where GitHub gives one.
    detail: str = ""


async def pr_build(config: WebsiteConfig, number: int) -> BuildStatus:
    """The site build for a pull request (BLOG-STREAMLINE).

    The publish answered "Opening…" for twenty seconds and then nothing, while
    the real verdict (PR #21: "unknown image key") came minutes later on
    GitHub. This reads the site's workflow runs for the PR's head commit.

    ⚠️ **Actions, not check runs.** The first cut read `/check-runs` and asked
    for a token with "Checks: read", which a fine-grained token cannot have
    (that permission exists for GitHub Apps only; found when the operator looked
    for it, 2026-11-19). The site builds with GitHub Actions, and
    "Actions: Read-only" IS a fine-grained permission. Check runs stay as the
    fallback for a classic token. Neither readable: 'unknown' with the link,
    never a guess.
    """
    pr = await _json(await github(config, "GET", f"/pulls/{number}"), "read pull request")
    url = f"{pr.get('html_url') or ''}/checks" if pr.get("html_url") else ""
    if pr.get("merged_at"):
        return BuildStatus("merged", pr.get("html_url") or "")
    if pr.get("state") == "closed":
        return BuildStatus("closed", pr.get("html_url") or "")
    sha = (pr.get("head") or {}).get("sha")
    if not sha:
        return BuildStatus("unknown", url)
    actions = await github(config, "GET", "/actions/runs", params={"head_sha": sha, "per_page": 20})
    if actions.status_code == 200:
        runs = (actions.json() or {}).get("workflow_runs") or []
        if not runs:
            return BuildStatus("pending", url)
        failed = [r for r in runs if r.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required")]
        if failed:
            # The run's own name ("build"); the failing step's message lives
            # in the job log, which this permission cannot read without
            # downloading it. The link goes straight to the run.
            return BuildStatus("failure", failed[0].get("html_url") or url,
                               f"workflow '{failed[0].get('name') or 'build'}' failed")
        if any(r.get("status") != "completed" for r in runs):
            return BuildStatus("pending", url)
        return BuildStatus("success", url)
    response = await github(config, "GET", f"/commits/{sha}/check-runs", params={"per_page": 50})
    if response.status_code != 200:
        logger.info("website build status: check-runs answered %s", response.status_code)
        return BuildStatus("unknown", url)
    runs = (response.json() or {}).get("check_runs") or []
    if not runs:
        return BuildStatus("pending", url)
    failed = [r for r in runs if r.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required")]
    if failed:
        output = failed[0].get("output") or {}
        detail = (output.get("title") or output.get("summary") or failed[0].get("name") or "")[:200]
        return BuildStatus("failure", failed[0].get("html_url") or url, detail)
    if any(r.get("status") != "completed" for r in runs):
        return BuildStatus("pending", url)
    return BuildStatus("success", url)


async def check_access(config: WebsiteConfig) -> str:
    """The arming probe: token valid AND repo readable. Returns the repo name."""
    repo = await _json(await github(config, "GET", ""), "read repository")
    perms = repo.get("permissions") or {}
    if perms and not perms.get("push"):
        raise WebsiteError("The token can read the repository but not write to it.")
    return repo.get("full_name") or config.repo
