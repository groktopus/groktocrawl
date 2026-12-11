"""Simulate an interrupted 46-pair launch with one immutable terminal prefix."""
import hashlib,io,json,os,runpy,tarfile,tempfile
from pathlib import Path
from unittest.mock import patch
import m13_execute_work_order as work
import m13_route46_resume as resume
fixture=runpy.run_path(str(Path(work.__file__).with_name('rehearse-route46.py')))
manifest=fixture['manifest']; launch=fixture['launch']; launch_sha=fixture['launch_sha']; policy=fixture['policy']; first=manifest['trials'][0]
case=f"{first['case_id']}-{first['repetition']:02d}"
with tempfile.TemporaryDirectory() as temp:
 prefix=Path(temp)/'prefix';status=prefix/'trial-status';pair=prefix/'trials'/case/'receipts'/f'deep-{case}';status.mkdir(parents=True);pair.mkdir(parents=True)
 (status/f'{case}.intent.json').write_text(json.dumps({'trial':case,'launch_sha256':launch_sha}))
 (status/f'{case}.result.json').write_text(json.dumps({'trial':case,'outcome':'receipt_collected'}))
 assignment={'launch_sha256':launch_sha,'trial_id':case,'allocation_sha256':first['allocation_sha256'],'candidate_revision':manifest['candidate_revision'],'baseline_revision':manifest['baseline_revision']}
 (pair/'assignment.json').write_text(json.dumps(assignment));(pair/'verified.json').write_text(json.dumps({'endpoint_revisions_verified':True}))
 for arm in ('control','treatment'):(pair/f'{arm}.json').write_text(json.dumps({'status':'completed'}))
 archive=io.BytesIO()
 with tarfile.open(fileobj=archive,mode='w') as t:
  t.add(prefix/'trial-status',arcname='trial-status');t.add(prefix/'trials',arcname='trials')
 raw=archive.getvalue();digest=hashlib.sha256(raw).hexdigest();policy['route46_resume_archive_sha256']=digest
 budget={'phase_allocations':{'calibration':{'ceiling':14,'settled_attempts':9},'requalification':{'ceiling':7},'decision':{'ceiling':315}},'retained_reservations':341,'attempted_requests':341};calls=[]
 def ledger(action,**kwargs):
  if action=='status':return budget
  assert action=='admit' and kwargs['phase']=='route46-resume' and kwargs['projected']==152 and kwargs['decision_retry']['archive_sha256']==digest;calls.append('admit')
 def execute(launch,sha,case,*args,**kwargs):calls.append(case)
 env={'M13_ADMITTED_PHASE':'route46-resume','M13_SEARCH_CONFIG':'/fixture','M13_CANDIDATE_IMAGE':'fixture','M13_MODEL_ALIAS':'incumbent','M13_VERIFIER_ALIAS':'verifier'}
 with tempfile.TemporaryDirectory() as destination, patch.dict(os.environ,env), patch.object(work,'ROUTE46_ARCHIVE',digest),patch.object(resume,'ARCHIVE',digest),patch.object(resume,'LAUNCH',launch_sha),patch.object(work,'load_route46_archive',return_value=raw),patch.object(work,'campaign_ledger',side_effect=ledger),patch.object(work,'execute',side_effect=execute),patch.object(work,'alternate_route_unavailable',return_value=False),patch.object(work,'alternate_serving_unavailable',return_value=False),patch.object(work,'has_component_receipts',return_value=True),patch.object(work,'ungradable_comparisons',return_value=set()),patch.object(work,'combined_accounting_available',return_value=True),patch.object(work,'combined_completion_counts_available',return_value=True),patch.object(work,'estimate_model',return_value=0):
  counts,reason=work.execute_batch(Path(destination),launch,launch_sha,policy)
  assert reason is None and counts['receipt_collected']==46 and calls.count('admit')==1 and len(calls)==46 and case not in calls
 with tempfile.TemporaryDirectory() as dest,patch.object(resume,'ARCHIVE',digest),patch.object(resume,'LAUNCH',launch_sha):
  try:resume.restore(Path(dest),manifest,launch_sha,raw+b'changed')
  except ValueError:pass
  else:raise AssertionError('Changed prefix accepted')
print('Synthetic continuation restored one paid pair and dispatched only the remaining 45.')
