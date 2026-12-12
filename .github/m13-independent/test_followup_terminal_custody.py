"""Prove that the follow-up entry point sends terminal details only to CMS custody."""

import hashlib
import io
import json
import subprocess
import sys
import tarfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import m13_execute_work_order as work

RUN_REVISION = "a" * 40
LAUNCH_DIGEST = "b" * 64
SYNTHETIC_PRIVATE_REASON = "synthetic marker that must stay in private custody"


def unpack(_capsule, launch, digest):
    assert digest == LAUNCH_DIGEST
    launch.mkdir()
    (launch / "launch.json").write_text(
        json.dumps({"purpose": "decision", "candidate_revision": RUN_REVISION})
    )


def rehearse(directory, certificate, key, *, failure, free_web):
    evidence = directory / "evidence"
    encrypted = directory / "receipt.cms"
    policy = directory / "policy.json"
    body = b"{}"
    policy_sha = hashlib.sha256(body).hexdigest()
    policy.write_bytes(body)
    args = [
        "runner",
        "--root",
        str(evidence),
        "--policy",
        str(policy),
        "--policy-sha256",
        policy_sha,
        "--launch-sha256",
        LAUNCH_DIGEST,
        "--certificate",
        str(certificate),
        "--encrypted-output",
        str(encrypted),
    ]
    env = {
        "M13_ADMITTED_PHASE": "free-web46" if free_web else "followup-split46",
        "M13_CANDIDATE_REVISION": RUN_REVISION,
        "M13_TRIAL_CAPSULE": "fixture",
    }
    if free_web:
        provider = directory / "provider-env.json"
        provider.write_text(
            json.dumps(
                {
                    "M13_MODEL_BASE": "https://fixture.invalid/v1",
                    "M13_MODEL_KEY": "synthetic-token",
                    "M13_MODEL_ALIAS": "synthetic-model",
                    "M13_VERIFIER_ALIAS": "synthetic-verifier",
                    "M13_VERIFIER_RESOLVED": "synthetic-verifier",
                }
            )
        )
        provider.chmod(0o600)
        args.extend(("--free-provider-config", str(provider)))
    stdout, stderr = io.StringIO(), io.StringIO()
    with (
        patch.object(sys, "argv", args),
        patch.dict(work.os.environ, env),
        patch.object(work, "unpack_independent_capsule", unpack),
        patch.object(work, "campaign_ledger", return_value={"attempts": 481}) as ledger,
        patch.object(work, "execute_batch") as batch,
        redirect_stdout(stdout),
        redirect_stderr(stderr),
    ):
        if failure:
            batch.side_effect = ValueError(SYNTHETIC_PRIVATE_REASON)
            try:
                work.main()
            except SystemExit as error:
                assert (
                    str(error)
                    == "Follow-up qualification failed. See the encrypted receipt."
                )
            else:
                raise AssertionError("The exceptional run returned success")
        else:
            batch.return_value = ({"synthetic_trial": 1}, SYNTHETIC_PRIVATE_REASON)
            work.main()
        if free_web:
            assert work.os.environ["M13_MODEL_KEY"] == "synthetic-token"
            ledger.assert_not_called()
            provider.unlink()
    assert stdout.getvalue() == stderr.getvalue() == ""
    assert not evidence.exists()
    assert not encrypted.with_suffix(".partial").exists()
    assert SYNTHETIC_PRIVATE_REASON.encode() not in encrypted.read_bytes()

    opened = subprocess.run(
        [
            "openssl",
            "cms",
            "-decrypt",
            "-binary",
            "-inform",
            "DER",
            "-in",
            str(encrypted),
            "-recip",
            str(certificate),
            "-inkey",
            str(key),
        ],
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(opened)) as archive:
        receipt = archive.extractfile("trial-status/runner-terminal.private.json")
        assert receipt is not None
        terminal = json.load(receipt)
    assert terminal["launch_sha256"] == LAUNCH_DIGEST
    if failure:
        assert terminal["error_type"] == "ValueError"
    else:
        assert terminal["stop_reason"] == SYNTHETIC_PRIVATE_REASON
        assert terminal["trial_outcomes"] == {"synthetic_trial": 1}
        if free_web:
            assert terminal["brave_attempts"] == 0
            assert "brave_campaign" not in terminal
        else:
            assert terminal["brave_campaign"] == {"attempts": 481}
    encrypted.unlink()


def test_terminal_stays_in_encrypted_custody():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        certificate = root / "operator.crt"
        key = root / "operator.key"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-subj",
                "/CN=synthetic",
                "-days",
                "1",
                "-keyout",
                str(key),
                "-out",
                str(certificate),
            ],
            capture_output=True,
            check=True,
            timeout=30,
        )
        for free_web in (False, True):
            for failure in (False, True):
                rehearse(root, certificate, key, failure=failure, free_web=free_web)


if __name__ == "__main__":
    test_terminal_stays_in_encrypted_custody()
    sys.stdout.write(
        "Synthetic follow-up terminal evidence stayed encrypted on completion and failure.\n"
    )
