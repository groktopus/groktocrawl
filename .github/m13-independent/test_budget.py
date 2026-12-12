"""Check split-route Brave custody at 180 paid attempts under concurrency."""

import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from m13_brave_budget import BraveBudget

initial, retry, dossier, launch, proof, split = (ch * 64 for ch in "abcdef")
os.umask(0o077)
with TemporaryDirectory(dir=sys.argv[1]) as temp:
    ledger = BraveBudget.initialize(Path(temp) / "brave.sqlite3")
    with closing(ledger.connect()) as db, db:
        db.execute(
            "INSERT INTO milestone_launches VALUES('decision', ?, 315, 0)", (initial,)
        )
    for index in range(31):
        assert ledger.reserve(f"initial-{index}")
    ledger.admit_decision_retry(retry, initial, dossier, 270, 31)
    for index in range(83):
        assert ledger.reserve(f"retry-{index}", decision_retry=retry)
    ledger.admit_decision_extension(launch, retry, dossier)
    for index in range(15):
        assert ledger.reserve(f"extension-{index}", decision_retry=launch)
    ledger.admit_decision_continuation(launch, proof, 129, 246)
    for index in range(28):
        assert ledger.reserve(f"continuation-{index}", decision_retry=proof)

    for token, binding, allowance in ((split, retry, 180), (split, proof, 181)):
        try:
            ledger.admit_split_decision(token, binding, allowance)
        except ValueError:
            continue
        raise AssertionError("Invalid split launch admitted")

    ledger.admit_split_decision(split, proof, 180)
    assert not ledger.reserve("prior-launch", decision_retry=proof)
    with closing(ledger.connect()) as db, db:
        try:
            db.execute(
                "INSERT INTO dispatches(request_id, extension_launch, continuation_proof) VALUES (?, ?, ?)",
                ("stale", launch, proof),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Stale dispatcher bypassed the split fence")

    for index in range(9):
        assert ledger.reserve(f"stopped-{index}", decision_retry=split)
    replacement = "7" * 64
    try:
        ledger.admit_split_recovery(replacement, split, proof, 181)
    except ValueError:
        pass
    else:
        raise AssertionError("Replacement admitted above its attempt ceiling")
    ledger.admit_split_recovery(replacement, split, proof, 180)
    assert not ledger.reserve("stale-split", decision_retry=split)
    with closing(ledger.connect()) as db, db:
        try:
            db.execute(
                "INSERT INTO dispatches(request_id, extension_launch, continuation_proof, split_launch)"
                " VALUES (?, ?, ?, ?)",
                ("stale-split-insert", launch, proof, split),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Stopped split launch bypassed the fence")

    for index in range(12):
        assert ledger.reserve(
            f"stopped-replacement-{index}", decision_retry=replacement
        )
    repaired = "8" * 64
    for token, prior, allowance in (
        (repaired, split, 180),
        (repaired, replacement, 181),
    ):
        try:
            ledger.admit_split_repair(token, prior, proof, allowance)
        except ValueError:
            continue
        raise AssertionError("Invalid repaired candidate admission")
    ledger.admit_split_repair(repaired, replacement, proof, 180)
    assert not ledger.reserve("stale-replacement", decision_retry=replacement)
    with closing(ledger.connect()) as db, db:
        try:
            db.execute(
                "INSERT INTO dispatches(request_id, extension_launch, continuation_proof, split_launch)"
                " VALUES (?, ?, ?, ?)",
                ("stale-replacement-insert", launch, proof, replacement),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Stopped replacement bypassed the repair spend fence")

    for index in range(22):
        assert ledger.reserve(f"stopped-repair-{index}", decision_retry=repaired)
    strict = "9" * 64
    for token, prior, allowance in (
        (strict, replacement, 180),
        (strict, repaired, 181),
    ):
        try:
            ledger.admit_split_strict(token, prior, proof, allowance)
        except ValueError:
            continue
        raise AssertionError("Invalid strict verifier admission")
    ledger.admit_split_strict(strict, repaired, proof, 180)
    assert not ledger.reserve("stale-repair", decision_retry=repaired)
    with closing(ledger.connect()) as db, db:
        for token, binding in ((repaired, proof), (strict, launch)):
            try:
                db.execute(
                    "INSERT INTO dispatches(request_id, extension_launch, continuation_proof, split_launch)"
                    " VALUES (?, ?, ?, ?)",
                    ("stale-repair-insert", launch, binding, token),
                )
            except sqlite3.IntegrityError:
                continue
            raise AssertionError("Stale identity bypassed the strict spend fence")

    for index in range(26):
        assert ledger.reserve(f"stopped-strict-{index}", decision_retry=strict)
    confidence = "0" * 64
    for token, prior, allowance in (
        (confidence, repaired, 180),
        (confidence, strict, 181),
    ):
        try:
            ledger.admit_split_confidence(token, prior, proof, allowance)
        except ValueError:
            continue
        raise AssertionError("Invalid confidence-scale admission")
    ledger.admit_split_confidence(confidence, strict, proof, 180)
    assert not ledger.reserve("stale-strict", decision_retry=strict)
    with closing(ledger.connect()) as db, db:
        for stale_launch, stale_proof, stale_extension in (
            (strict, proof, launch),
            (confidence, launch, launch),
            (confidence, proof, strict),
        ):
            try:
                db.execute(
                    "INSERT INTO dispatches(request_id, extension_launch, continuation_proof, split_launch)"
                    " VALUES (?, ?, ?, ?)",
                    ("stale-strict-insert", stale_extension, stale_proof, stale_launch),
                )
            except sqlite3.IntegrityError:
                continue
            raise AssertionError(
                "Stale identity bypassed the confidence-scale spend fence"
            )
    for index in range(18):
        assert ledger.reserve(f"stopped-confidence-{index}", decision_retry=confidence)
    plan_reuse = "1" * 64
    for token, prior, allowance in (
        (plan_reuse, strict, 180),
        (plan_reuse, confidence, 181),
    ):
        try:
            ledger.admit_split_plan_reuse(token, prior, proof, allowance)
        except ValueError:
            continue
        raise AssertionError("Invalid retained-plan admission")
    ledger.admit_split_plan_reuse(plan_reuse, confidence, proof, 180)
    assert not ledger.reserve("stale-confidence", decision_retry=confidence)
    with closing(ledger.connect()) as db, db:
        for stale_launch, stale_proof, stale_extension in (
            (confidence, proof, launch),
            (plan_reuse, launch, launch),
            (plan_reuse, proof, confidence),
        ):
            try:
                db.execute(
                    "INSERT INTO dispatches(request_id, extension_launch, continuation_proof, split_launch)"
                    " VALUES (?, ?, ?, ?)",
                    (
                        "stale-confidence-insert",
                        stale_extension,
                        stale_proof,
                        stale_launch,
                    ),
                )
            except sqlite3.IntegrityError:
                continue
            raise AssertionError(
                "Stale identity bypassed the retained-plan spend fence"
            )
    for index in range(4):
        assert ledger.reserve(f"before-continuation-{index}", decision_retry=plan_reuse)
    archive = "2" * 64
    try:
        ledger.resume_split_plan(plan_reuse, archive, 180)
    except ValueError:
        pass
    else:
        raise AssertionError("The continuation repriced the completed serving pair")
    ledger.resume_split_plan(plan_reuse, archive, 176)
    try:
        ledger.resume_split_plan(plan_reuse, archive, 176)
    except ValueError:
        pass
    else:
        raise AssertionError("The continuation could be admitted twice")
    for index in range(12):
        assert ledger.reserve(
            f"continuation-consumed-{index}", decision_retry=plan_reuse
        )
    new_launch = "3" * 64
    for token, prior, allowance in (
        (new_launch, confidence, 180),
        (new_launch, plan_reuse, 181),
    ):
        try:
            ledger.admit_split_post796(token, prior, proof, allowance)
        except ValueError:
            continue
        raise AssertionError("Invalid fresh decision admitted")
    ledger.admit_split_post796(new_launch, plan_reuse, proof, 180)
    assert not ledger.reserve("stale-old-launch", decision_retry=plan_reuse)
    try:
        ledger.admit_split_post796(new_launch, plan_reuse, proof, 180)
    except ValueError:
        pass
    else:
        raise AssertionError("Fresh decision was admitted twice")
    with closing(ledger.connect()) as db, db:
        for stale_extension, stale_proof in ((confidence, proof), (launch, confidence)):
            try:
                db.execute(
                    "INSERT INTO dispatches(request_id, extension_launch, continuation_proof, split_launch)"
                    " VALUES (?, ?, ?, ?)",
                    ("wrong-custody", stale_extension, stale_proof, new_launch),
                )
            except sqlite3.IntegrityError:
                continue
            raise AssertionError("Prior custody bindings were bypassed")
    with closing(ledger.connect()) as db, db:
        try:
            db.execute(
                "INSERT INTO dispatches(request_id, extension_launch, continuation_proof, split_launch)"
                " VALUES (?, ?, ?, ?)",
                ("stale-direct", launch, proof, plan_reuse),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Old launch escaped the database fence")
    for index in range(55):
        assert ledger.reserve(f"post796-retained-{index}", decision_retry=new_launch)
    previous_launch = new_launch
    new_launch = "4" * 64
    ledger.admit_split_post800(new_launch, previous_launch, proof, 180)
    assert not ledger.reserve("post796-stale", decision_retry=previous_launch)
    for index in range(22):
        assert ledger.reserve(f"post800-retained-{index}", decision_retry=new_launch)
    previous_launch = new_launch
    new_launch = "6" * 64
    for wrong_previous, wrong_allowance in (
        ("7" * 64, 156),
        (previous_launch, 155),
        (previous_launch, 157),
    ):
        try:
            ledger.admit_split_route46(new_launch, wrong_previous, wrong_allowance)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid fresh39 admission")
    ledger.admit_split_route46(new_launch, previous_launch, 156)
    assert not ledger.reserve("stale-post800", decision_retry=previous_launch)
    try:
        ledger.admit_split_route46(new_launch, previous_launch, 156)
    except ValueError:
        pass
    else:
        raise AssertionError("Route46 admitted twice")
    for index in range(4):
        assert ledger.reserve(f"retained-{index}", decision_retry=new_launch)
    archive = "530d79adcb403e05ef67eb004b4dd36a27702768ee5ae611cc42965cc2d4e091"
    for bad_archive, bad_allowance in (("0" * 64, 152), (archive, 153)):
        try: ledger.admit_route46_resume(new_launch, bad_archive, bad_allowance)
        except ValueError: continue
        raise AssertionError("Invalid continuation admitted")
    ledger.admit_route46_resume(new_launch, archive, 152)
    try: ledger.admit_route46_resume(new_launch, archive, 152)
    except ValueError: pass
    else: raise AssertionError("Continuation admitted twice")
    for index in range(4):
        assert ledger.reserve(f"retained-next-{index}", decision_retry=new_launch)
    fresh_launch = "a1" * 32
    for previous, allowance in (("0" * 64,148),(new_launch,149)):
        try: ledger.admit_fresh46(fresh_launch,previous,allowance)
        except ValueError: continue
        raise AssertionError("Invalid fresh admission accepted")
    ledger.admit_fresh46(fresh_launch,new_launch,148)
    assert not ledger.reserve("stale-route46", decision_retry=new_launch)
    try: ledger.admit_fresh46(fresh_launch,new_launch,148)
    except ValueError: pass
    else: raise AssertionError("Fresh admission accepted twice")
    independent = "b2" * 32
    for prior, amount in (("0" * 64, 148), (fresh_launch, 149)):
        try: ledger.admit_independent46(independent, prior, amount)
        except ValueError: continue
        raise AssertionError("Invalid independent admission accepted")
    ledger.admit_independent46(independent, fresh_launch, 148)
    assert not ledger.reserve("stale-fresh", decision_retry=fresh_launch)
    try: ledger.admit_independent46(independent, fresh_launch, 148)
    except ValueError: pass
    else: raise AssertionError("Independent admission accepted twice")
    successor = "c3" * 32
    for prior, amount in (("0" * 64, 148), (independent, 149)):
        try: ledger.admit_successor46(successor, prior, amount)
        except ValueError: continue
        raise AssertionError("Invalid successor admission accepted")
    ledger.admit_successor46(successor, independent, 148)
    assert not ledger.reserve("stale-independent", decision_retry=independent)
    try: ledger.admit_successor46(successor, independent, 148)
    except ValueError: pass
    else: raise AssertionError("Successor admitted twice")
    ledger.resume_successor46(successor, "a" * 64, 148)
    try:
        ledger.resume_successor46(successor, "a" * 64, 148)
    except ValueError:
        pass
    else:
        raise AssertionError("Continuation admitted twice")
    fresh_launch = successor
    with ThreadPoolExecutor(max_workers=8) as pool:
        admitted = list(
            pool.map(
                lambda index: ledger.reserve(
                    f"fresh-{index}", decision_retry=fresh_launch
                ),
                range(200),
            )
        )
    assert sum(admitted) == 148
    ledger.release_nonbillable(f"fresh-{admitted.index(True)}")
    assert not ledger.reserve("over-cap", decision_retry=fresh_launch)
    with closing(ledger.connect()) as db, db:
        try:
            db.execute(
                "INSERT INTO dispatches(request_id, extension_launch, continuation_proof, split_launch) VALUES (?, ?, ?, ?)",
                ("direct-over-cap", launch, proof, fresh_launch),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Direct dispatch exceeded the attempt limit")
    assert (
        ledger.status()["attempted_requests"] == ledger.status()["request_limit"] == 493
    )
print(
    "Disposable ledger admitted 148 fresh attempts after eight retained; rejected stale and excess dispatches."
)
