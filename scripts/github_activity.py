#!/usr/bin/env python3
"""Weekly GitHub activity for the profile README (stdlib only).

    python scripts/github_activity.py            # patch README (THIS_WEEK and POSTS blocks), write facts JSON
    python scripts/github_activity.py --print    # print the blocks and facts, change nothing

Reads the last 7 days from the GitHub API with PROFILE_TOKEN (falls back to GITHUB_TOKEN).
Only PUBLIC repositories are ever named; private work is reported as a count.
Writes scripts/.week_facts.json, which generate_profile_comic.py uses for the comic.
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
FACTS = ROOT / "scripts" / ".week_facts.json"
LOGIN = os.environ.get("PROFILE_LOGIN", "yogeshvar")
SITE = os.environ.get("PROFILE_SITE", "https://yogeshvar.github.io")
SKIP_REPOS = {LOGIN, f"{LOGIN}.github.io", "homebrew-tap"}  # bot/site/tap commits aren't "work"
BOTS = ("github-actions", "readme-bot", "dependabot")
# Commit subjects that go to the comic model and README: leave out anything about clients or secrets.
SENSITIVE = re.compile(r"client|employer|customer|secret|token|password|credential|\bsit\b|\.env", re.I)


def tokens() -> list[str]:
    seen = []
    for name in ("PROFILE_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        v = os.environ.get(name, "").strip()
        if v and v not in seen:
            seen.append(v)
    return seen


def request(url: str, body: dict | None = None) -> dict | list:
    last = None
    for tok in tokens() or [""]:
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode() if body else None,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "profile-readme",
                     **({"Authorization": f"Bearer {tok}"} if tok else {})},
            method="POST" if body else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (401, 403):  # expired/limited token: try the next one
                continue
            raise
    raise last  # type: ignore[misc]


def graphql(query: str, **variables) -> dict:
    d = request("https://api.github.com/graphql", {"query": query, "variables": variables})
    if d.get("errors"):
        raise RuntimeError(d["errors"])
    return d["data"]


def week_range(now: datetime) -> tuple[datetime, datetime]:
    end = now.replace(microsecond=0)
    return end - timedelta(days=7), end


def collect(now: datetime) -> dict:
    start, end = week_range(now)
    d = graphql(
        """query($l:String!,$f:DateTime!,$t:DateTime!){user(login:$l){
          contributionsCollection(from:$f,to:$t){
            totalCommitContributions totalPullRequestContributions totalIssueContributions restrictedContributionsCount
            commitContributionsByRepository(maxRepositories:25){
              repository{name isPrivate url description} contributions{totalCount}}}
          repositories(first:60,privacy:PUBLIC,ownerAffiliations:OWNER,isFork:false,orderBy:{field:PUSHED_AT,direction:DESC}){
            nodes{name url description stargazerCount isArchived primaryLanguage{name}
              languages(first:5,orderBy:{field:SIZE,direction:DESC}){edges{size node{name}}}
              latestRelease{tagName name publishedAt url}}}}}""",
        l=LOGIN, f=start.isoformat(), t=end.isoformat(),
    )["user"]
    cc = d["contributionsCollection"]
    by_repo = cc["commitContributionsByRepository"]
    public = [
        {"name": r["repository"]["name"], "url": r["repository"]["url"],
         "description": r["repository"]["description"] or "", "commits": r["contributions"]["totalCount"]}
        for r in by_repo
        if not r["repository"]["isPrivate"] and r["repository"]["name"] not in SKIP_REPOS
    ]
    private_commits = sum(r["contributions"]["totalCount"] for r in by_repo if r["repository"]["isPrivate"])
    private_repos = sum(1 for r in by_repo if r["repository"]["isPrivate"])

    # Commit subjects from public repos only (the comic jokes about these).
    for r in public[:6]:
        try:
            commits = request(
                f"https://api.github.com/repos/{LOGIN}/{r['name']}/commits?author={LOGIN}"
                f"&since={start.isoformat()}&per_page=20")
        except urllib.error.HTTPError:
            commits = []
        r["commit_messages"] = [
            c["commit"]["message"].split("\n")[0][:100] for c in commits
            if not SENSITIVE.search(c["commit"]["message"].split("\n")[0])
            and not any(b in (c.get("commit", {}).get("author", {}).get("name") or "").lower() for b in BOTS)
        ][:8]

    repos = [r for r in d["repositories"]["nodes"] if not r["isArchived"]]
    lang_bytes: dict[str, int] = {}
    for r in repos:
        if r["name"] in SKIP_REPOS:
            continue
        for e in r["languages"]["edges"]:
            lang_bytes[e["node"]["name"]] = lang_bytes.get(e["node"]["name"], 0) + e["size"]
    languages = [k for k, _ in sorted(lang_bytes.items(), key=lambda kv: -kv[1])][:6]

    recent_cut = now - timedelta(days=45)
    releases = sorted(
        [{"repo": r["name"], "tag": r["latestRelease"]["tagName"], "url": r["latestRelease"]["url"],
          "date": r["latestRelease"]["publishedAt"][:10]}
         for r in repos if r["latestRelease"]
         and datetime.fromisoformat(r["latestRelease"]["publishedAt"].replace("Z", "+00:00")) >= recent_cut],
        key=lambda x: x["date"], reverse=True)

    return {
        "week": {"from": start.date().isoformat(), "to": end.date().isoformat()},
        "commits": cc["totalCommitContributions"],
        "pull_requests": cc["totalPullRequestContributions"],
        "issues": cc["totalIssueContributions"],
        "private_commits": private_commits,
        "private_repos": private_repos,
        "public_repos": public,
        "releases": releases,
        "languages": languages,
    }


def fetch_posts(limit: int = 4) -> list[dict]:
    try:
        req = urllib.request.Request(SITE + "/", headers={"User-Agent": "profile-readme"})
        with urllib.request.urlopen(req, timeout=30) as r:
            page = r.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError):
        return []
    posts, seen = [], set()
    for href, title in re.findall(r'href="((?:\./)?posts/[^"]+\.html)"[^>]*>([^<]+)<', page):
        href = href.removeprefix("./")
        if href in seen:
            continue
        seen.add(href)
        posts.append({"title": html.unescape(title).strip(), "url": f"{SITE}/{href}"})
    return posts[:limit]


def fmt_day(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%-d %b")


def week_block(f: dict) -> str:
    lines = [f"**{fmt_day(f['week']['from'])} – {fmt_day(f['week']['to'])}**", ""]
    total = f["commits"]
    if total == 0 and not f["pull_requests"]:
        lines.append("- 🌙 A quiet week on GitHub. Probably tinkering with my dotfiles somewhere offline.")
    else:
        bits = [f"**{total} commit{'s' if total != 1 else ''}**"]
        if f["pull_requests"]:
            bits.append(f"{f['pull_requests']} pull request{'s' if f['pull_requests'] != 1 else ''}")
        n_repos = len(f["public_repos"]) + f["private_repos"]
        where = f" across {n_repos} repo{'s' if n_repos != 1 else ''}" if n_repos else ""
        priv = f" ({f['private_commits']} of them in private repos)" if f["private_commits"] else ""
        lines.append(f"- 🔨 {' and '.join(bits)}{where}{priv}")
        if f["public_repos"]:
            busiest = ", ".join(f"[{r['name']}]({r['url']}) ({r['commits']})" for r in f["public_repos"][:4])
            lines.append(f"- 📂 Busiest public repos: {busiest}")
    if f["releases"]:
        rel = ", ".join(f"[{r['repo']} {r['tag']}]({r['url']}) ({fmt_day(r['date'])})" for r in f["releases"][:3])
        lines.append(f"- 🚀 Recent releases: {rel}")
    if f["languages"]:
        lines.append(f"- 🧰 Most-used languages in my public repos: {' · '.join(f['languages'])}")
    return "\n".join(lines) + "\n"


def posts_block(posts: list[dict]) -> str:
    if not posts:
        return f"- Read the blog at [{SITE.removeprefix('https://')}]({SITE})\n"
    return "\n".join(f"- [{p['title']}]({p['url']})" for p in posts) + f"\n\n[More on the blog →]({SITE})\n"


def replace_block(text: str, name: str, inner: str) -> str:
    start, end = f"<!-- {name}_START -->", f"<!-- {name}_END -->"
    if start not in text or end not in text:
        sys.exit(f"README must contain {start} and {end}")
    return re.sub(re.escape(start) + r".*?" + re.escape(end), lambda _: f"{start}\n{inner}{end}", text, flags=re.S)


def main() -> None:
    now = datetime.now(timezone.utc)
    facts = collect(now)
    posts = fetch_posts()
    wb, pb = week_block(facts), posts_block(posts)
    if "--print" in sys.argv:
        print(wb, pb, json.dumps(facts, indent=2), sep="\n")
        return
    text = README.read_text(encoding="utf-8")
    text = replace_block(text, "THIS_WEEK", wb)
    text = replace_block(text, "POSTS", pb)
    README.write_text(text, encoding="utf-8")
    FACTS.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    print(f"README updated: {facts['commits']} commits, {len(facts['public_repos'])} public repos, {len(posts)} posts")


if __name__ == "__main__":
    main()
