import argparse
import re
import sys
import os
from github import Github, GithubException, Auth


PR_LABEL = "new-release"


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


def main():
    parser = argparse.ArgumentParser(description="Flathub Automerge Bot")
    parser.add_argument("--token", required=True, help="GitHub Token")
    parser.add_argument("--source-repo", required=True, help="The repository containing the tracking issues.")
    parser.add_argument("--target-repo", default="flathub/com.artemchep.keyguard", help="The repository containing the PRs.")
    args = parser.parse_args()

    auth = Auth.Token(args.token)
    gh = Github(auth=auth)
    local_repo = gh.get_repo(args.source_repo)
    target_repo = gh.get_repo(args.target_repo)

    print(f"Pulling issues from {args.source_repo} marked with '{PR_LABEL}'...")

    # Get Issues
    issues = local_repo.get_issues(state='open', labels=[PR_LABEL])
    if issues.totalCount == 0:
        print("No open issues found.")
        return

    for issue in issues:
        print(f"#{issue.number}: {issue.title}")

        match = re.search(r"Publish release (.*) on Flathub", issue.title)
        if not match:
            print("  -> Skipped: title format mismatch.")
            continue
        version = match.group(1)
        print(f"  -> Target Version: {version}")

        merged_something = False

        # Get PRs in Flathub Repo
        prs_query = f"repo:{args.target_repo} is:pr is:open author:flathubbot \"Update keyguard module\""
        prs = gh.search_issues(query=prs_query)
        for result in prs:
            # Convert search result to full object
            pr = target_repo.get_pull(result.number)
            if f"keyguard: Update " not in pr.body or f" to {version}" not in pr.body:
                continue

            if not is_ci_green(pr):
                print(f"    -> Skipping #{pr.number}: CI checks not passing.")
                continue
            # Approve and Merge
            print(f"    -> Merging #{pr.number} from {args.target_repo}...")
            try:
                pr.create_review(event="APPROVE")
                pr.merge(merge_method="merge")
                print(f"       success.")
                merged_something = True
            except GithubException as e:
                print(f"       failure: {e}")

        # 6. Close Local Issue
        if merged_something:
            print(f"  -> Closing the issue...")
            issue.create_comment(f"Flathub PR for version {version} has been merged.")
            issue.edit(state='closed', state_reason='completed')
            print(f"     success.")

if __name__ == "__main__":
    main()
