import hashlib, json, tempfile
from pathlib import Path
from unittest.mock import patch
from scripts.prepare_m13_work_order import materialize
from m13_trial_capsule import make_capsule, unpack_capsule, verified_component_entries, verified_entries
from m13_execute_live_trial import isolate_allocation

proposal = {"claim":"A release is available.", "relevance":"Availability matters.",
            "alternatives":["The release is restricted."],
            "disconfirming_or_narrowing_evidence":"The release notes limit availability.",
            "obligation":{"authority":"Publisher", "temporal_scope":"Current",
                          "applicability":"All users", "independence":"Distinct origin"}}
order = {"schema_version":"m13-shadow-work-order/1", "purpose":"calibration", "scope_id":"fixture",
         "policy_version":"fixture", "baseline_revision":"a"*40, "candidate_revision":"b"*40,
         "source_cutoff":"2026-01-01T00:00:00Z", "isolation_receipt_digest":"c"*64,
         "total_searches":2, "total_credits":2, "deadline_ms":10000,
         "reuse_combined_first_pass":True,
         "followup":{"search_queries":1,"fetch_attempts":1,"scrape_credits":1,
                     "model_attempts":2,"elapsed_ms":5000},
         "cases":[{"case_id":"m13-000000000001","question":"Is it available?",
                   "repetitions":1,"component_proposal":proposal}]}
class Arm:
    def seed_volume(self, leaf, image, *, inputs):
        self.inputs=inputs
        return 'fixture-volume','keeper'
with tempfile.TemporaryDirectory() as temp:
    root=Path(temp); launch=root/'source'; materialize(json.dumps(order).encode(),launch)
    raw=(launch/'launch.json').read_bytes(); sha=hashlib.sha256(raw).hexdigest()
    assert len(verified_entries(raw,sha))==len(verified_component_entries(raw,sha))==1
    unpack_capsule(make_capsule(launch,sha),root/'unpacked',sha)
    arm=Arm()
    with patch('m13_execute_live_trial.docker'):
        isolate_allocation(arm,'fixture-image',root/'unpacked','combined')
    assert {target for _,target in arm.inputs} == {'launch.json','cases'}
    assert all('component-proposals' not in target for _,target in arm.inputs)
    proposal_path=next((launch/'component-proposals').iterdir()); proposal_path.write_bytes(b'{}')
    try: make_capsule(launch,sha)
    except ValueError: pass
    else: raise AssertionError('tampered proposal accepted')
print('Sealed component capsule and combined-worker boundary verified without network.')
