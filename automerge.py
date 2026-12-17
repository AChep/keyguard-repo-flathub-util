import argparse
import re
from github import Github, GithubException, Auth


PR_LABEL = "new-release"


VERSION_RE = re.compile(r"\d+(?:\.\d+)*")


def parse_version(version):
    """Turn "3.15.0" into (3, 15, 0) so versions compare as numbers."""
    if not version or not VERSION_RE.fullmatch(version):
        return None
    return tuple(int(part) for part in version.split("."))


def extract_pr_versions(body):
    """Return the set of versions a flathubbot PR updates the keyguard module to.

    The flathubbot body has changed format over time. Older bodies start with
    "keyguard: Update <file> to <version>" lines; newer ones only have a
    markdown table with "<code>old</code> → <code>new</code>" (or a plain
    "Updated" column), with markdown escaping like "3\\.15\\.0".
    """
    text = re.sub(r"\\(.)", r"\1", body or "")
    patterns = [
        r"keyguard: Update \S+ to (\S+)",
        r"→ <code>([^<]+)</code>",
        r"\| keyguard: [^|\n]*\|[^|\n]*\| ([^|\n]+?) \|",
    ]
    versions = set()
    for pattern in patterns:
        for candidate in re.findall(pattern, text):
            if parse_version(candidate.strip()):
                versions.add(candidate.strip())
    return versions


def is_ci_green(pr):
    try:
        last_commit = pr.get_commits().reversed[0]
        combined_status = last_commit.get_combined_status()
        if combined_status.total_count > 0 and combined_status.state != "success":
            return False
        check_runs = last_commit.get_check_runs()
        if combined_status.total_count == 0 and check_runs.totalCount == 0:
            return False
        for cr in check_runs:
            if cr.status != "completed" or cr.conclusion != "success":
                return False
        return True
    except GithubException as e:
        print(f"Error checking CI status: {e}")
        return False


def already_approved_by(pr, login):
    if not login:
        return False
    return any(r.user.login == login and r.state == "APPROVED" for r in pr.get_reviews())


def main():
    parser = argparse.ArgumentParser(description="Flathub Automerge Bot")
    parser.add_argument("--token", required=True, help="GitHub Token")
    parser.add_argument("--source-repo", required=True, help="The repository containing the tracking issues.")
    parser.add_argument("--target-repo", default="flathub/com.artemchep.keyguard", help="The repository containing the PRs.")
    parser.add_argument("--dry-run", action="store_true", help="Only print what would be done.")
    args = parser.parse_args()

    auth = Auth.Token(args.token)
    gh = Github(auth=auth)
    local_repo = gh.get_repo(args.source_repo)
    target_repo = gh.get_repo(args.target_repo)

    def act(description, fn):
        if args.dry_run:
            print(f"       [dry-run] would {description}")
            return
        fn()

    print(f"Pulling issues from {args.source_repo} marked with '{PR_LABEL}'...")

    # Collect the open tracking issues with a parseable version.
    tracked = []  # (version tuple, version string, issue)
    for issue in local_repo.get_issues(state='open', labels=[PR_LABEL]):
        print(f"#{issue.number}: {issue.title}")
        match = re.search(r"Publish release (.*) on Flathub", issue.title)
        if not match:
            print("  -> Skipped: title format mismatch.")
            continue
        version = match.group(1).strip()
        parsed = parse_version(version)
        if not parsed:
            print(f"  -> Skipped: cannot parse version '{version}'.")
            continue
        tracked.append((parsed, version, issue))

    if not tracked:
        print("No open issues found.")
        return

    # Only the newest release is a merge candidate: flathubbot builds each PR
    # against the current master, so the newest PR includes everything older
    # ones would bring, and older PRs conflict with it once it is merged.
    tracked.sort(key=lambda t: t[0], reverse=True)
    target_parsed, target_version, target_issue = tracked[0]
    print(f"Target version: {target_version} (issue #{target_issue.number})")

    prs_query = f"repo:{args.target_repo} is:pr is:open author:flathubbot \"Update keyguard module\""
    open_prs = []  # (pull request, set of versions)
    for result in gh.search_issues(query=prs_query):
        pr = target_repo.get_pull(result.number)
        versions = extract_pr_versions(pr.body)
        print(f"  Flathub PR #{pr.number}: {', '.join(sorted(versions)) or 'no version found'}")
        open_prs.append((pr, versions))

    candidates = [pr for pr, versions in open_prs if target_version in versions]
    if not candidates:
        print(f"  -> No open flathub PR for {target_version} yet.")
        return
    # Should be one; if flathubbot opened several, take the most recent.
    pr = max(candidates, key=lambda p: p.number)

    if not is_ci_green(pr):
        print(f"  -> Waiting: CI checks of #{pr.number} are not passing.")
        return

    print(f"  -> Merging #{pr.number} from {args.target_repo}...")
    try:
        try:
            login = gh.get_user().login
        except GithubException:
            login = None
        if not already_approved_by(pr, login):
            act(f"approve #{pr.number}", lambda: pr.create_review(event="APPROVE"))
        act(f"merge #{pr.number}", lambda: pr.merge(merge_method="merge"))
        print("     success.")
    except GithubException as e:
        print(f"     failure: {e}")
        return

    # Close the tracking issue and every older one it supersedes.
    for parsed, version, issue in tracked:
        if parsed > target_parsed:
            continue
        if issue is target_issue:
            comment = f"Flathub PR for version {version} has been merged."
        else:
            comment = f"Superseded by version {target_version}: flathub PR {args.target_repo}#{pr.number} has been merged."
        print(f"  -> Closing issue #{issue.number} ({version})...")
        act(f"comment on and close issue #{issue.number}",
            lambda issue=issue, comment=comment: (
                issue.create_comment(comment),
                issue.edit(state='closed', state_reason='completed'),
            ))

    # Close older flathubbot PRs that can no longer be merged.
    for other, versions in open_prs:
        if other.number == pr.number:
            continue
        parsed_versions = [parse_version(v) for v in versions]
        if not parsed_versions or max(parsed_versions) >= target_parsed:
            print(f"  -> Leaving flathub PR #{other.number} open.")
            continue
        print(f"  -> Closing superseded flathub PR #{other.number}...")
        try:
            act(f"comment on and close flathub PR #{other.number}",
                lambda other=other: (
                    other.create_issue_comment(f"Superseded by #{pr.number}, which has been merged."),
                    other.edit(state='closed'),
                ))
        except GithubException as e:
            print(f"     failure: {e}")


if __name__ == "__main__":
    main()
