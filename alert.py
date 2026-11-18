"""Turn the result of a workflow run into an issue that tracks the failure.

A failed run opens an issue (or comments on the one already open for the same
workflow and branch). A passing run closes it with a comment. Issue
notifications then reach whoever watches the repository, by email too when
the forge has mail set up.
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

FAILED = {"failure"}
PASSED = {"success", "skipped"}


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def verdict(needs: dict) -> str | None:
    """'failing', 'passing' or None when the run says nothing (cancelled)."""
    results = {name: job.get("result", "") for name, job in needs.items()}
    if any(r in FAILED for r in results.values()):
        return "failing"
    if results and all(r in PASSED for r in results.values()):
        return "passing"
    return None


class Forge:
    def __init__(self, api: str, repository: str, token: str):
        self.base = f"{api.rstrip('/')}/repos/{repository}"
        self.token = token

    def call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"token {self.token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            sys.exit(f"{method} {path} answered {exc.code}: {detail}")
        return json.loads(raw) if raw else None

    def open_issue_with(self, marker: str) -> dict | None:
        page = 1
        while True:
            query = urllib.parse.urlencode(
                {"state": "open", "type": "issues", "limit": 50, "page": page}
            )
            issues = self.call("GET", f"/issues?{query}") or []
            for issue in issues:
                if marker in (issue.get("body") or ""):
                    return issue
            if len(issues) < 50:
                return None
            page += 1


def main() -> int:
    if env("ALERT_EVENT") == "pull_request":
        print("Pull request run, nothing to report.")
        return 0
    branch = env("ALERT_REF_NAME")
    if env("ALERT_REF_TYPE") == "tag" or branch not in env("INPUT_BRANCHES").split():
        print(f"{branch} is not a watched branch, nothing to report.")
        return 0

    try:
        needs = json.loads(env("INPUT_NEEDS") or "{}")
    except json.JSONDecodeError:
        sys.exit("needs is not JSON; pass it as ${{ toJSON(needs) }}")
    state = verdict(needs)
    if state is None:
        print("The run was cancelled or gave no result, nothing to report.")
        return 0

    server = env("ALERT_SERVER").rstrip("/")
    repository = env("ALERT_REPOSITORY")
    workflow = env("ALERT_WORKFLOW")
    sha = env("ALERT_SHA")
    run_url = f"{server}/{repository}/actions/runs/{env('ALERT_RUN_NUMBER')}"
    commit_url = f"{server}/{repository}/commit/{sha}"
    forge = Forge(
        env("ALERT_API") or f"{server}/api/v1", repository, env("INPUT_TOKEN")
    )

    marker = f"<!-- splent-ci-alert:{workflow}:{branch} -->"
    issue = forge.open_issue_with(marker)

    if state == "passing":
        if issue is None:
            print(f"{workflow} passes on {branch}.")
            return 0
        forge.call(
            "POST",
            f"/issues/{issue['number']}/comments",
            {
                "body": f"Passing again with [{sha[:10]}]({commit_url}) in [this run]({run_url})."
            },
        )
        forge.call("PATCH", f"/issues/{issue['number']}", {"state": "closed"})
        print(f"Closed #{issue['number']}, {workflow} passes again on {branch}.")
        return 0

    failed = sorted(name for name, job in needs.items() if job.get("result") in FAILED)
    jobs = "\n".join(f"- {name}" for name in failed)
    report = (
        f"[Run]({run_url}) on [{sha[:10]}]({commit_url}) by {env('ALERT_ACTOR')}.\n\n"
        f"Failed jobs\n\n{jobs}\n"
    )
    if issue is None:
        created = forge.call(
            "POST",
            "/issues",
            {
                "title": f"{workflow} is failing on {branch}",
                "body": (
                    f"{marker}\n{report}\n"
                    "This issue closes by itself once the workflow passes again."
                ),
            },
        )
        print(f"Opened #{created['number']}, {workflow} fails on {branch}.")
    else:
        forge.call(
            "POST",
            f"/issues/{issue['number']}/comments",
            {"body": f"Still failing. {report}"},
        )
        print(f"Commented on #{issue['number']}, {workflow} still fails on {branch}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
