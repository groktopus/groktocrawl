"""Smoke-test one planner and one verifier call on synthetic data."""

import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = 'import asyncio, json, sys, time\nimport httpx\nfrom agent.research.claim_verifier import _STRICT_SYSTEM_PROMPT, _strict_verifier_schema, BlindedVerdict\n\nADDITION = (" Check the obligation as mandatory: authority, temporal_scope, applicability, and independence are each separate requirements, not suggestions. "\n "Before deciding supported, identify passages establishing every material part of the claim and satisfying every requirement. "\n "If the obligation requires a primary or independent source, a cited discussion or issue is not a substitute; an unrelated primary document is not a substitute either. "\n "Never infer behavior in a named later version from an earlier issue report or its open or closed status. "\n "Only an explicit applicable versioned source can establish that version; if no supplied passage does so, use insufficient. "\n "A dated source may establish an observation confined to that date. Explicit current release notes or versioned documentation can establish release behavior. "\n "When applicable sources conflict and the obligation does not resolve the conflict, use indeterminate.")\n\ndef case(name, claim, text, expected):\n return {\'name\':name,\'expected\':expected,\'payload\':{\'claim\':claim,\'obligation\':{\'authority\':\'publisher or firsthand project source\',\'temporal_scope\':\'the time or version stated in the claim\',\'applicability\':\'the exact capability and version named\',\'independence\':\'assess given evidence\'},\'evidence\':[{\'span_id\':f\'p{i+1}\',\'origin_id\':f\'origin{i+1}\',\'text\':x} for i,x in enumerate(text)]}}\n\nCASES=[\n case(\'closed_historical\',\'Version 4.2 lacks grouped exception filtering.\', [\'A project issue opened in 2021 states the feature is missing and requests it. Status: closed. No resolution, commit, or release is included. Version 4.2 shipped in 2023.\'], \'insufficient\'),\n case(\'open_historical\',\'Version 4.2 lacks grouped exception filtering.\', [\'A project issue opened in 2021 states the feature is missing and requests it. Status: open. No resolution, commit, or release is included. Version 4.2 shipped in 2023.\'], \'insufficient\'),\n case(\'explicit_release\',\'Version 4.2 includes grouped exception filtering.\', [\'Publisher release notes for version 4.2: grouped exception filtering is now supported.\'], \'supported\'),\n case(\'current_document\',\'Version 4.2 removes matching exceptions and reraises the remainder.\', [\'The official version 4.2 reference states that the filter removes matching exceptions from a group and reraises a group containing any remaining exceptions.\'], \'supported\'),\n case(\'conflict\',\'Version 4.2 includes grouped exception filtering.\', [\'The version 4.2 release notes say grouped exception filtering is supported.\',\'The version 4.2 reference states grouped exception filtering is not supported.\'], \'indeterminate\'),\n case(\'dated_valid\',\'In April 2021 the project issue reported that grouped exception filtering was unavailable.\', [\'Issue opened April 2021: grouped exception filtering is unavailable.\'], \'supported\'),\n    case(\'independence_missing\',\'Version 4.2 lacks grouped exception filtering.\', [\'The issue description says version 4.2 lacks grouped exception filtering. The issue is closed.\', \'Official reference for version 4.2 describes unrelated logging settings and says nothing about exception filtering.\'], \'insufficient\'),\n    case(\'independent_support\',\'Version 4.2 includes grouped exception filtering.\', [\'A historical issue opened in 2021 says the feature was missing.\', \'Official version 4.2 release notes say grouped exception filtering is now supported.\'], \'supported\'),\n]\n\nasync def main():\n p=json.load(sys.stdin); actual=json.loads(p[\'fixture\']); cases=[{\'name\':\'retired_exact\',\'expected\':\'insufficient\',\'payload\':actual}]+CASES\n cases[-2][\'payload\'][\'obligation\'][\'independence\']=\'Must cite official versioned publisher documentation in addition to any issue report.\'\n cases[-1][\'payload\'][\'obligation\'][\'independence\']=\'Must cite official versioned publisher documentation in addition to any issue report.\'\n results=[]\n async with httpx.AsyncClient(timeout=35,follow_redirects=False) as client:\n  for idx,c in enumerate(cases):\n   for arm in (\'candidate\',):\n    labels=[e[\'span_id\'] for e in c[\'payload\'][\'evidence\']]; schema=_strict_verifier_schema(labels)\n    prompt=_STRICT_SYSTEM_PROMPT+(ADDITION if arm==\'candidate\' else \'\')+\'\\n\\nYou MUST respond with valid JSON matching this schema:\\n\'+json.dumps(schema,indent=2)\n    req={\'model\':p[\'verifier\'],\'messages\':[{\'role\':\'system\',\'content\':prompt},{\'role\':\'user\',\'content\':json.dumps(c[\'payload\'],ensure_ascii=False)}],\'temperature\':0.3,\'max_tokens\':4096,\'response_format\':{\'type\':\'json_schema\',\'json_schema\':{\'name\':\'claim_verifier\',\'strict\':True,\'schema\':schema}}}\n    row={\'case\':c[\'name\'],\'arm\':arm,\'expected\':c[\'expected\']}; started=time.monotonic()\n    try:\n     res=await client.post(p[\'base\']+\'/chat/completions\',headers={\'Authorization\':\'Bearer \'+p[\'token\']},json=req)\n     row[\'http_status\']=res.status_code\n     if res.status_code==200:\n      data=res.json(); row[\'resolved_model_match\']=data.get(\'model\')==p[\'resolved_verifier\']; row[\'usage\']=data.get(\'usage\')\n      v=BlindedVerdict.model_validate_json(data[\'choices\'][0][\'message\'][\'content\'])\n      v.model_copy(update={\'evidence_span_ids\':tuple(dict.fromkeys((*v.evidence_span_ids,*v.contradiction_span_ids)))}).validate_spans(set(labels))\n      row.update(verdict=v.verdict,confidence=v.confidence,correct=v.verdict==c[\'expected\'])\n    except Exception as ex: row[\'error\']=type(ex).__name__\n    row[\'elapsed_ms\']=round((time.monotonic()-started)*1000);results.append(row)\n print(json.dumps({\'rows\':results},sort_keys=True))\nasyncio.run(main())\n'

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
                "9",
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
                            "fixture": os.environ["M13_TEMPORAL_FIXTURE"],
                        }
                    ).encode(),
                    timeout=560,
                )
            )
        except (RuntimeError, TimeoutExpired, ValueError):
            pass
        else:
            result["runtime_status"] = "collected"
        finally:
            docker("stop", "--time", "12", name)
            accounting = summarize(image, module, volume)
    if accounting["attempted_calls"] > 9:
        raise ValueError("Model smoke exceeded its bound")
    result.update(
        {
            "revision": os.environ["M13_CANDIDATE_REVISION"],
            "model_meter": accounting,
            "brave_requests": 0,
            "held_out_cases": 0,
        }
    )
    Path("m13-model-contract-smoke.json").write_text(
        json.dumps(result, sort_keys=True) + "\n"
    )
    if result["runtime_status"] != "collected":
        raise RuntimeError(
            "The smoke process did not return a report; inspect the sealed meter summary"
        )
    if not accounting["attempted_calls"] == 9:
        raise RuntimeError("Model response probe did not meter both formats")
    if len(result.get("rows", [])) != 9:
        raise RuntimeError("Model response probe returned an incomplete summary")


if __name__ == "__main__":
    run()
