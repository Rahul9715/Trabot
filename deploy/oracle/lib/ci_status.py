"""Print passed, pending or failed for one commit's "Ready to deploy" check on GitHub.

Usage: ci_status.py OWNER/REPO COMMIT. The repository is public, so no key is needed.
"""
import json
import os
import sys
import urllib.request

API = os.getenv("TRABOT_GITHUB_API", "https://api.github.com")
CHECK = "Ready to deploy"


def verdict(runs: list[dict]) -> str:
    """Every run of the check on this commit must have succeeded; no run at all is pending."""
    ours = [r for r in runs if r.get("name") == CHECK
            and (r.get("app") or {}).get("slug") == "github-actions"]
    if not ours or any(r.get("status") != "completed" for r in ours):
        return "pending"
    return "passed" if all(r.get("conclusion") == "success" for r in ours) else "failed"


def main() -> int:
    repo, commit = sys.argv[1:3]
    request = urllib.request.Request(
        f"{API}/repos/{repo}/commits/{commit}/check-runs?per_page=100",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "trabot-deploy"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            print(verdict(json.load(response)["check_runs"]))
    except Exception as exc:
        print(f"Could not read the test result from GitHub ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
