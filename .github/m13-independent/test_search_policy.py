import hashlib,json,tempfile
from pathlib import Path
from scripts.prepare_m13_work_order import materialize
from m13_capped_search_policy import validate_search_plan
proposal={"claim":"A release is available.","relevance":"Availability matters.","alternatives":[],"disconfirming_or_narrowing_evidence":"A restriction is documented.","obligation":{"authority":"Publisher","temporal_scope":"Current","applicability":"All users","independence":"Distinct origin"}}
cases=[{"case_id":f"m13-{i:012x}","question":f"Synthetic case {i}?","repetitions":2 if i<10 else 1,"component_proposal":proposal} for i in range(36)]
order={"schema_version":"m13-shadow-work-order/1","purpose":"decision","scope_id":"fixture","policy_version":"fixture","baseline_revision":"a"*40,"candidate_revision":"b"*40,"source_cutoff":"2026-01-01T00:00:00Z","isolation_receipt_digest":"c"*64,"reference_freeze_digest":"d"*64,"total_searches":2,"total_credits":10,"deadline_ms":120000,"reuse_combined_first_pass":True,"followup":{"search_queries":1,"fetch_attempts":3,"scrape_credits":3,"model_attempts":3,"elapsed_ms":45000},"cases":cases}
with tempfile.TemporaryDirectory() as temp:
 root=Path(temp)/'launch';m=materialize(json.dumps(order).encode(),root)
 m['qualification_route_overlay']={'schema_version':'m13-paired-route-overlay/1','default_serving_engine':'brave','alternate_serving_engine':'bing-rss','alternate_allocation_paths':[x['allocation_path'] for x in m['trials'][:9]]}
 body=json.dumps(m,sort_keys=True).encode();(root/'launch.json').write_bytes(body);digest=hashlib.sha256(body).hexdigest()
 limits={'control':2,'treatment':2,'components':2}
 kwargs=dict(require_reuse=True,split_discovery=True,paired_route=True,frozen_components=True)
 assert validate_search_plan(root,digest,limits,345,**kwargs)==148
 try:validate_search_plan(root,digest,limits,345,**(kwargs|{'frozen_components':False}))
 except ValueError:pass
 else:raise AssertionError('Legacy policy admitted independent component input')
 p=root/m['trials'][0]['component_proposal_path'];p.write_bytes(p.read_bytes()+b' ')
 try:validate_search_plan(root,digest,limits,345,**kwargs)
 except ValueError:pass
 else:raise AssertionError('Tampered component input accepted')
print('Independent component budget remains 148 attempts and rejects changed input.')
