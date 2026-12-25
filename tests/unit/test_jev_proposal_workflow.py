"""Run the real workflow shell against a disposable Git remote and mock gh."""

import os
import subprocess
from pathlib import Path

import yaml

WORKFLOW = Path(".github/workflows/jev-compatibility.yml")
PIN = Path("agent-svc/agent/research/jev_filter.py")
PROPOSAL = "refs/heads/automation/pin-jev-1.14.0"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def test_compatibility_job_uses_the_dedicated_environment_credential():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    jobs = workflow["jobs"]
    compatibility = jobs["compatibility"]
    probe = next(step for step in compatibility["steps"] if step.get("id") == "probe")

    assert compatibility["environment"] == "jev-ci"
    assert probe["env"]["JEV_CI_API_KEY"] == "${{ secrets.JEV_COMPATIBILITY_API_KEY }}"
    assert "environment" not in jobs["propose"]
    assert "secrets." not in repr(jobs["propose"])


def test_proposal_recovers_verified_push_and_refuses_modified_branch(tmp_path):
    repo = tmp_path / "workspace"
    remote = tmp_path / "remote"
    repo.mkdir()
    remote.mkdir()
    git(remote, "init", "--bare")
    git(repo, "init", "--initial-branch=main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.org")
    (repo / PIN).parent.mkdir(parents=True)
    (repo / PIN).write_text('PINNED_JEV_MODEL = "jev-1.13.0"\n')
    git(repo, "add", ".")
    git(repo, "commit", "-m", "baseline")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "origin", "main")

    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/bash\n"
        'case "$1 $2" in\n'
        '  "pr list") exit 0 ;;\n'
        '  "api repos/example/test/git/ref/heads/main") echo "$GITHUB_SHA" ;;\n'
        '  "pr create") [[ "$FAIL_CREATE" == "0" ]] ;;\n'
        "  *) exit 2 ;;\n"
        "esac\n"
    )
    gh.chmod(0o700)
    workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["propose"]["steps"]
    script = next(step["run"] for step in steps if "run" in step)

    def run_proposal(*, fail_create):
        env = os.environ | {
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "CANDIDATE": "jev-1.14.0",
            "GITHUB_SHA": git(repo, "rev-parse", "HEAD"),
            "GITHUB_REPOSITORY": "example/test",
            "GITHUB_RUN_ID": "1",
            "FAIL_CREATE": str(int(fail_create)),
        }
        return subprocess.run(
            ["bash", "-s"],
            cwd=repo,
            env=env,
            input=script,
            capture_output=True,
            text=True,
        )

    # First run pushes, then the PR API returns an error.
    assert run_proposal(fail_create=True).returncode != 0
    original = git(remote, "rev-parse", PROPOSAL)
    git(repo, "switch", "main")
    (repo / "unrelated.txt").write_text("main advanced between runs")
    git(repo, "add", "unrelated.txt")
    git(repo, "commit", "-m", "advance main")
    git(repo, "push", "origin", "main")

    recovered = run_proposal(fail_create=False)
    assert recovered.returncode == 0, recovered.stderr
    assert "Reusing the existing verified proposal branch." in recovered.stdout
    assert git(remote, "rev-parse", PROPOSAL) == original
    git(repo, "restore", str(PIN))

    # The branch also must not be reused if someone added other changes.
    git(repo, "switch", "automation/pin-jev-1.14.0")
    (repo / "extra.txt").write_text("unexpected change")
    git(repo, "add", "extra.txt")
    git(repo, "commit", "-m", "unexpected proposal edit")
    git(repo, "push", "origin", f"HEAD:{PROPOSAL}")
    unexpected = git(remote, "rev-parse", PROPOSAL)
    git(repo, "switch", "main")

    rejected = run_proposal(fail_create=False)
    assert rejected.returncode != 0
    assert "does not match the tested pin change" in rejected.stdout
    assert git(remote, "rev-parse", PROPOSAL) == unexpected
