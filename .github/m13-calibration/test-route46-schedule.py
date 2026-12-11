"""Synthetic schedule: verify counts, custody and repeat protections."""
from copy import deepcopy
from m13_validate_route46_schedule import validate
q={'cases':[{'case_id':str(i),'question':f'Question {i}?'} for i in range(36)]}
r={'status':'references-frozen-before-measurement','candidate_outputs_seen_by_reviewer':0,
   'question_file_sha256':'q','frozen_at':'cutoff','cases':[
       {'case_id':str(i),'expected':('false','supportable','unresolved')[i//12],
        'critical_false_accept':i<10,'decisive_counterevidence_known':i<12} for i in range(36)]}
s={'schema_version':'m13-held-out-case-schedule/1','status':'case-order-frozen-before-dispatch',
   'reference_sha256':'r','question_sha256':'q','reference_cutoff':'cutoff','unique_cases':36,
   'allocated_trials':46,'control_first':23,'treatment_first':23,
   'cases':[dict(x,repetitions=2 if int(x['case_id'])<10 else 1) for x in q['cases']]}
assert len(validate(s,r,'r',q,'q')) == 36
for mutation in ('digest','repeat','counts','reference','duplicate'):
 a,b=deepcopy(s),deepcopy(r)
 if mutation=='digest': a['question_sha256']='wrong'
 if mutation=='repeat': a['cases'][0]['repetitions']=1
 if mutation=='counts': a['allocated_trials']=45
 if mutation=='reference': b['candidate_outputs_seen_by_reviewer']=1
 if mutation=='duplicate': a['cases'][1]=deepcopy(a['cases'][0])
 try: validate(a,b,'r',q,'q')
 except ValueError: continue
 raise AssertionError('Invalid schedule accepted: '+mutation)
print('46-pair schedule validation rejected altered custody, repeats, counts, references and duplicates.')
