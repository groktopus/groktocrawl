import base64, hashlib, json, tempfile, zlib
from pathlib import Path
from unittest.mock import patch
from scripts.prepare_m13_work_order import materialize
from m13_trial_capsule import make_capsule, unpack_capsule, make_independent_capsule, unpack_independent_capsule, verified_component_entries, verified_entries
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
    root=Path(temp)
    legacy=json.loads(json.dumps(order));del legacy['cases'][0]['component_proposal']; old=root/'legacy';materialize(json.dumps(legacy).encode(),old)
    old_sha=hashlib.sha256((old/'launch.json').read_bytes()).hexdigest()
    unpack_capsule(make_capsule(old,old_sha),root/'legacy-unpacked',old_sha)
    launch=root/'source'; materialize(json.dumps(order).encode(),launch)
    raw=(launch/'launch.json').read_bytes(); sha=hashlib.sha256(raw).hexdigest()
    assert len(verified_entries(raw,sha))==len(verified_component_entries(raw,sha))==1
    capsule=make_independent_capsule(launch,sha)
    unpack_independent_capsule(capsule,root/'unpacked',sha)
    original=json.loads(zlib.decompress(base64.b64decode(capsule)))
    for mode in ('extra','modified','oversize','trailing'):
        doc=json.loads(json.dumps(original))
        if mode=='extra': doc['files']['outside.json']='e30='
        if mode=='modified': doc['files'][next(k for k in doc['files'] if k.startswith('cases/'))]='e30='
        body=json.dumps(doc).encode() if mode!='oversize' else b'x'*(2*1024*1024+1)
        compressed=zlib.compress(body) + (b'extra' if mode=='trailing' else b'')
        destination=root/('bad-'+mode)
        try: unpack_independent_capsule(base64.b64encode(compressed),destination,sha)
        except ValueError: pass
        else: raise AssertionError('Invalid '+mode+' capsule accepted')
        assert not destination.exists()
    arm=Arm()
    with patch('m13_execute_live_trial.docker'):
        isolate_allocation(arm,'fixture-image',root/'unpacked','combined')
    assert {target for _,target in arm.inputs} == {'launch.json','cases'}
    assert all('component-proposals' not in target for _,target in arm.inputs)
    try: make_capsule(launch,sha)
    except ValueError: pass
    else: raise AssertionError('Legacy capsule accepted independent component inputs')
    proposal_path=next((launch/'component-proposals').iterdir()); proposal_path.write_bytes(b'{}')
    try: make_independent_capsule(launch,sha)
    except ValueError: pass
    else: raise AssertionError('tampered proposal accepted')
print('Sealed component capsule and combined-worker boundary verified without network.')
