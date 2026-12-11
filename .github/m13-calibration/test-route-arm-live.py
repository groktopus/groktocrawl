"""Exercise both real Bing serving arms without provider calls or credentials."""
import contextlib
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import m13_execute_live_trial as trial

with tempfile.TemporaryDirectory(prefix='m13-route46-topology-') as directory:
    scratch = Path(directory)
    config = scratch / 'unused-search-config.yaml'
    config.write_text('{}\n')
    opts = {
        'prefix': 'm13t' + os.environ['GITHUB_RUN_ID'],
        'scratch': scratch,
        'meter': os.environ['M13_METER_IMAGE'],
        'candidate': os.environ['M13_CANDIDATE_IMAGE'],
        'provider_url': 'https://fixture.invalid/v1',
        'provider_key': 'unused-model-token',
        'incumbent': 'fixture-model',
        'verifier': 'fixture-verifier',
        'brave_key': 'unused-brave-token',
        'model_max': {'control': 2, 'treatment': 2, 'components': 2},
        'search_max': {'control': 2, 'treatment': 2, 'components': 2},
        'split_discovery': True,
        'search_config': config,
        'total_searches': 2,
        'serving_engine': 'bing-rss',
    }
    with contextlib.ExitStack() as stack, patch.object(trial, 'seal_meter_windows'):
        for leaf in ('control', 'treatment'):
            arm, settings = trial.open_arm(stack, opts, leaf, 'unused')
            assert settings['SEARXNG_URL'] == f'http://{arm.name("bing")}:8080'
            assert settings['AGENT_MAX_SEARCHES_PER_REQUEST'] == '2'
            trial.verify_bing_relay(arm, 'bing')
print('Real isolated Bing serving arms started and cleaned up; no provider requests.')
