import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import alert  # noqa: E402

MARKER = "<!-- splent-ci-alert:CI:main -->"


class FakeForge:
    def __init__(self, issues=None):
        self.issues = issues or []
        self.calls = []

    def __call__(self, api, repository, token):
        self.token = token
        return self

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "POST" and path == "/issues":
            return {"number": 7}
        return None

    def open_issue_with(self, marker):
        return next((i for i in self.issues if marker in i["body"]), None)


@pytest.fixture
def run(monkeypatch):
    def _run(needs, forge=None, **overrides):
        forge = forge or FakeForge()
        values = {
            "INPUT_NEEDS": json.dumps(needs),
            "INPUT_TOKEN": "t",
            "INPUT_BRANCHES": "main",
            "ALERT_SERVER": "https://forge.test",
            "ALERT_API": "https://forge.test/api/v1",
            "ALERT_REPOSITORY": "org/repo",
            "ALERT_WORKFLOW": "CI",
            "ALERT_EVENT": "push",
            "ALERT_REF_TYPE": "branch",
            "ALERT_REF_NAME": "main",
            "ALERT_SHA": "0123456789abcdef",
            "ALERT_RUN_NUMBER": "42",
            "ALERT_ACTOR": "dev",
        }
        values.update(overrides)
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(alert, "Forge", forge)
        assert alert.main() == 0
        return forge.calls

    return _run


def test_verdict():
    assert (
        alert.verdict({"a": {"result": "success"}, "b": {"result": "failure"}})
        == "failing"
    )
    assert (
        alert.verdict({"a": {"result": "success"}, "b": {"result": "skipped"}})
        == "passing"
    )
    assert alert.verdict({"a": {"result": "cancelled"}}) is None
    assert alert.verdict({}) is None


def test_failure_opens_an_issue_with_the_marker(run):
    calls = run({"lint": {"result": "success"}, "test": {"result": "failure"}})
    [(method, path, body)] = calls
    assert (method, path) == ("POST", "/issues")
    assert body["title"] == "CI is failing on main"
    assert body["body"].startswith(MARKER)
    assert "- test" in body["body"] and "- lint" not in body["body"]
    assert "https://forge.test/org/repo/actions/runs/42" in body["body"]


def test_failure_comments_on_the_open_issue(run):
    forge = FakeForge([{"number": 3, "body": MARKER}])
    calls = run({"test": {"result": "failure"}}, forge)
    [(method, path, body)] = calls
    assert (method, path) == ("POST", "/issues/3/comments")
    assert body["body"].startswith("Still failing.")


def test_success_closes_the_open_issue(run):
    forge = FakeForge([{"number": 3, "body": MARKER}])
    calls = run({"test": {"result": "success"}}, forge)
    assert [(m, p) for m, p, _ in calls] == [
        ("POST", "/issues/3/comments"),
        ("PATCH", "/issues/3"),
    ]
    assert calls[1][2] == {"state": "closed"}


def test_success_without_issue_does_nothing(run):
    assert run({"test": {"result": "success"}}) == []


def test_issue_of_another_workflow_is_left_alone(run):
    forge = FakeForge([{"number": 3, "body": "<!-- splent-ci-alert:Docs:main -->"}])
    calls = run({"test": {"result": "success"}}, forge)
    assert calls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"ALERT_EVENT": "pull_request"},
        {"ALERT_REF_NAME": "feature-x"},
        {"ALERT_REF_TYPE": "tag", "ALERT_REF_NAME": "main"},
    ],
)
def test_unwatched_runs_are_ignored(run, overrides):
    assert run({"test": {"result": "failure"}}, **overrides) == []


def test_cancelled_run_is_ignored(run):
    assert run({"test": {"result": "cancelled"}}) == []


def test_other_watched_branches(run):
    calls = run(
        {"test": {"result": "failure"}},
        INPUT_BRANCHES="main release",
        ALERT_REF_NAME="release",
    )
    assert calls[0][2]["title"] == "CI is failing on release"


def test_a_repository_on_master_is_watched_without_saying_so(run):
    """A product whose branch is master failed for weeks and nobody was told."""
    action = (Path(alert.__file__).parent / "action.yml").read_text(encoding="utf-8")
    branches = re.search(r"branches:\n.*\n\s+default: (.+)", action).group(1)
    for branch in ("main", "master"):
        calls = run(
            {"test": {"result": "failure"}},
            INPUT_BRANCHES=branches,
            ALERT_REF_NAME=branch,
        )
        assert calls, branch
    assert not run(
        {"test": {"result": "failure"}},
        INPUT_BRANCHES=branches,
        ALERT_REF_NAME="a-fix",
    )
