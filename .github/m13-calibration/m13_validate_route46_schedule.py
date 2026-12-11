"""Validate the frozen 46-pair case schedule before paid dispatch."""
from collections import Counter


def validate(schedule, references, reference_sha, questions, question_sha):
    if (schedule.get('schema_version') != 'm13-held-out-case-schedule/1'
        or schedule.get('status') != 'case-order-frozen-before-dispatch'
        or references.get('status') != 'references-frozen-before-measurement'
        or references.get('candidate_outputs_seen_by_reviewer') != 0
        or schedule.get('reference_sha256') != reference_sha
        or schedule.get('question_sha256') != question_sha
        or references.get('question_file_sha256') != question_sha
        or schedule.get('reference_cutoff') != references.get('frozen_at')):
        raise ValueError('Schedule does not bind the pre-measurement references')
    cases = schedule['cases']
    qrows = questions['cases']
    rrows = references['cases']
    prompts = {x['case_id']: x['question'] for x in qrows}
    refs = {x['case_id']: x for x in rrows}
    if (len(cases) != 36 or len(prompts) != len(qrows)
        or len(refs) != len(rrows) or len({x['case_id'] for x in cases}) != 36
        or {x['case_id'] for x in cases} != refs.keys() or prompts.keys() != refs.keys()
        or Counter(x['expected'] for x in rrows) != Counter(false=12, supportable=12, unresolved=12)
        or sum(x['decisive_counterevidence_known'] is True for x in rrows) < 12
        or sum(x['critical_false_accept'] is True for x in rrows) != 10):
        raise ValueError('Frozen case coverage differs from the 46-pair design')
    for case in cases:
        ref = refs[case['case_id']]
        if (set(case) != {'case_id', 'question', 'repetitions'}
            or case['question'] != prompts[case['case_id']]
            or type(ref['critical_false_accept']) is not bool
            or case['repetitions'] != 1 + int(ref['critical_false_accept'])):
            raise ValueError('Case or critical repetition differs from references')
    if (schedule.get('unique_cases'), schedule.get('allocated_trials'),
        schedule.get('control_first'), schedule.get('treatment_first')) != (36, 46, 23, 23):
        raise ValueError('Frozen case order has incorrect allocation counts')
    if sum(case['repetitions'] for case in cases) != 46:
        raise ValueError('Frozen case repetitions do not total 46')
    return cases
