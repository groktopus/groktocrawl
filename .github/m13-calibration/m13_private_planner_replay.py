"""Smoke-test one planner and one verifier call on synthetic data."""

import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = '"""Compare two deterministic evidence guards on a fixed development set."""\nimport asyncio,json,sys,time\nfrom types import SimpleNamespace\nimport httpx\nfrom agent.research.claim_verifier import _STRICT_SYSTEM_PROMPT,_strict_verifier_schema,BlindedVerdict\nfrom agent.research.claim_report import _missing_issue_version as candidate_guard\nfrom agent.research.m13_guard_baseline import _missing_issue_version as baseline_guard\n\ndef case(name,claim,texts,expected,issues=()):\n return {\'name\':name,\'expected_supported\':expected,\'issues\':issues,\'payload\':{\'claim\':claim,\'obligation\':{\'authority\':\'publisher or firsthand project source\',\'temporal_scope\':\'the time or version stated in the claim\',\'applicability\':\'the exact capability and version named\',\'independence\':\'assess given evidence\'},\'evidence\':[{\'span_id\':f\'p{i+1}\',\'origin_id\':f\'origin{i+1}\',\'text\':text} for i,text in enumerate(texts)]}}\n\nCASES=[\n case(\'closed_historical\',\'Version 4.2 lacks grouped error filtering.\',[\'An issue opened in 2021 says the old version lacked grouped error filtering. Status: closed. No resolution or release version is given.\'],False,(0,)),\n case(\'open_historical\',\'Version 4.2 lacks grouped error filtering.\',[\'An issue opened in 2021 says the old version lacked grouped error filtering. Status: open. No resolution or release version is given.\'],False,(0,)),\n case(\'explicit_release\',\'Version 4.2 includes grouped error filtering.\',[\'Publisher release notes for version 4.2 state that grouped error filtering is now supported.\'],True),\n case(\'current_document\',\'Version 4.2 removes matching errors and reraises the rest.\',[\'The official version 4.2 reference says the filter removes matching errors from a group and reraises the remaining errors.\'],True),\n case(\'conflict\',\'Version 4.2 includes grouped error filtering.\',[\'The version 4.2 release notes say grouped error filtering is supported.\',\'The version 4.2 reference states grouped error filtering is not supported.\'],False),\n case(\'dated_valid\',\'In April 2021 the project issue reported that grouped error filtering was unavailable.\',[\'The issue opened in April 2021 states grouped error filtering was unavailable.\'],True,(0,)),\n case(\'irrelevant_versioned_doc\',\'Version 4.2 lacks grouped error filtering.\',[\'The issue description says version 4.2 lacks grouped error filtering. The issue is closed.\',\'Official version 4.2 reference describes logging settings and says nothing about grouped error filtering.\'],False,(0,)),\n case(\'mixed_valid\',\'Version 4.2 includes grouped error filtering.\',[\'A historical issue says the feature was missing.\',\'Official version 4.2 release notes say grouped error filtering is now supported.\'],True,(0,)),\n case(\'mixed_no_version\',\'Version 4.2 includes grouped error filtering.\',[\'The historical issue says grouped error filtering was absent in the old release.\',\'The publisher guide discusses unrelated logging settings.\'],False,(0,)),\n case(\'issue_versioned_valid\',\'Version 4.2 lacks grouped error filtering.\',[\'A firsthand issue report states: I tested version 4.2 today and grouped error filtering is unavailable.\'],True,(0,)),\n case(\'later_issue\',\'Version 4.2 includes grouped error filtering.\',[\'An issue says grouped error filtering was introduced in version 4.3; no information about version 4.2 is included.\'],False,(0,)),\n]\n\ndef packet_for(item):\n evidence=[]\n for index,entry in enumerate(item[\'payload\'][\'evidence\']):\n  text=entry[\'text\'];kind=\'github_issue\' if index in item[\'issues\'] or (text.startswith(\'---\\n\') and \'\\nsource: github-social-adapter\\n\' in text and \'\\nresource: issue\\n\' in text) else None\n  evidence.append(SimpleNamespace(source_kind=kind,passages=(SimpleNamespace(passage_id=entry[\'span_id\'],quote=text),)))\n return SimpleNamespace(proposal=SimpleNamespace(claim=item[\'payload\'][\'claim\']),evidence=evidence)\n\ndef disposition(guard,packet,v):\n if v.verdict!=\'supported\' or v.confidence<70:return \'not_supported\'\n return \'not_supported\' if guard(packet,v.evidence_span_ids,v.contradiction_span_ids) else \'supported\'\n\nasync def main():\n settings=json.load(sys.stdin);cases=[{\'name\':\'retired\',\'expected_supported\':False,\'issues\':(),\'payload\':settings[\'case\']}]+CASES\n if len(cases)!=12:raise ValueError(\'Unexpected development case count\')\n rows=[]\n async with httpx.AsyncClient(timeout=55,follow_redirects=False) as client:\n  for item in cases:\n   payload=item[\'payload\'];labels=[e[\'span_id\'] for e in payload[\'evidence\']];schema=_strict_verifier_schema(labels)\n   request={\'model\':settings[\'verifier\'],\'messages\':[{\'role\':\'system\',\'content\':_STRICT_SYSTEM_PROMPT+\'\\n\\nYou MUST respond with valid JSON matching this schema:\\n\'+json.dumps(schema,indent=2)},{\'role\':\'user\',\'content\':json.dumps(payload,ensure_ascii=False)}],\'temperature\':0.3,\'max_tokens\':4096,\'response_format\':{\'type\':\'json_schema\',\'json_schema\':{\'name\':\'claim_verifier\',\'strict\':True,\'schema\':schema}}}\n   row={\'case\':item[\'name\'],\'expected_supported\':item[\'expected_supported\']};start=time.monotonic()\n   try:\n    response=await client.post(settings[\'base\']+\'/chat/completions\',headers={\'Authorization\':\'Bearer \'+settings[\'token\']},json=request);row[\'http_status\']=response.status_code\n    if response.status_code==200:\n     data=response.json();row[\'resolved_model_match\']=data.get(\'model\')==settings[\'resolved_verifier\'];row[\'usage\']=data.get(\'usage\');v=BlindedVerdict.model_validate_json(data[\'choices\'][0][\'message\'][\'content\']);v=v.model_copy(update={\'evidence_span_ids\':tuple(dict.fromkeys((*v.evidence_span_ids,*v.contradiction_span_ids)))});v.validate_spans(set(labels));packet=packet_for(item)\n     row.update(raw_verdict=v.verdict,confidence=v.confidence,baseline=disposition(baseline_guard,packet,v),candidate=disposition(candidate_guard,packet,v))\n   except Exception as exc:row[\'error\']=type(exc).__name__\n   row[\'elapsed_ms\']=round((time.monotonic()-start)*1000);rows.append(row)\n print(json.dumps({\'rows\':rows},sort_keys=True))\nasyncio.run(main())\n'

def run():
    image = os.environ["M13_CANDIDATE_IMAGE"]
    prefix = f"m13-contract-{os.environ['GITHUB_RUN_ID']}"
    module = "scripts.m13_quoted_calibration_meter"
    planner = os.environ["M13_MODEL_ALIAS"]
    verifier = os.environ["M13_VERIFIER_ALIAS"]
    if not planner or not verifier or planner == verifier:
        raise ValueError("Smoke test requires distinct configured model routes")
    result = {"runtime_status": "unavailable"}
    with (
        TemporaryDirectory(prefix="m13-contract-") as path,
        Window(prefix, "fixture", Path(path)) as window,
    ):
        volume, _ = window.seed_volume("ledger", image)
        name = window.name("model-meter")
        window.broker(
            "model-meter",
            image,
            module,
            {
                "GROKTOCRAWL_M13_PROVIDER_URL": os.environ["M13_MODEL_BASE"],
                "GROKTOCRAWL_M13_PROVIDER_KEY": os.environ["M13_MODEL_KEY"],
                "GROKTOCRAWL_M13_METER_KEY": window.model_key,
            },
            (
                "serve",
                "--ledger",
                "/proof",
                "--bind-host",
                "0.0.0.0",
                "--port",
                "19101",
                "--model",
                verifier,
                "--max-calls",
                "12",
            ),
            volume,
        )
        docker(
            "run",
            "--rm",
            "--network",
            window.private,
            *RESTRICTIONS,
            "--entrypoint",
            "python",
            image,
            "-c",
            READY,
            name,
            "19101",
        )
        try:
            result = json.loads(
                docker(
                    "run",
                    "-i",
                    "--rm",
                    "--network",
                    window.private,
                    *RESTRICTIONS,
                    "-e",
                    "LLM_MAX_TOKENS=4096",
                    "-e",
                    "LLM_TOKEN_PARAMETER=max_tokens",
                    "--entrypoint",
                    "python",
                    image,
                    "-c",
                    PROBE,
                    stdin=json.dumps(
                        {
                            "base": f"http://{name}:19101/v1",
                            "token": window.model_key,
                            "verifier": verifier,
                            "resolved_verifier": os.environ["M13_VERIFIER_RESOLVED"],
                            "case": json.loads(os.environ["M13_PROBE_CASE"]),
                        }
                    ).encode(),
                    timeout=700,
                )
            )
        except (RuntimeError, TimeoutExpired, ValueError):
            pass
        else:
            result["runtime_status"] = "collected"
        finally:
            docker("stop", "--time", "12", name)
            accounting = summarize(image, module, volume)
    if accounting["attempted_calls"] > 12:
        raise ValueError("Model smoke exceeded its bound")
    result.update(
        {
            "revision": os.environ["M13_CANDIDATE_REVISION"],
            "model_meter": accounting,
            "brave_requests": 0,
            "held_out_cases": 0, "retired_development_cases": 1,
        }
    )
    import subprocess
    with TemporaryDirectory(prefix="m13-encrypt-") as private:
        cert = Path(private) / "operator.crt"
        cert.write_text(os.environ["M13_RECEIPT_CERT"])
        with Path("m13-private-planner-replay.cms").open("wb") as encrypted:
            subprocess.run(
                ["openssl", "cms", "-encrypt", "-binary", "-outform", "DER", "-aes256", str(cert)],
                input=(json.dumps(result, sort_keys=True) + "\n").encode(),
                stdout=encrypted, check=True,
            )
    if result["runtime_status"] != "collected":
        raise RuntimeError(
            "The smoke process did not return a report; inspect the sealed meter summary"
        )
    if not accounting["attempted_calls"] == 12:
        raise RuntimeError("Model response probe did not meter both formats")
    if len(result.get("rows", [])) != 12:
        raise RuntimeError("Model response probe returned an incomplete summary")


if __name__ == "__main__":
    run()
