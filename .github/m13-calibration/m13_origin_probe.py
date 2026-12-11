"""Smoke-test one planner and one verifier call on synthetic data."""

import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = 'import asyncio, json, sys, time\nimport httpx\nfrom agent.research.claim_verifier import _STRICT_SYSTEM_PROMPT, _strict_verifier_schema, BlindedVerdict\n\nADDITION = (\n    " An unknown or absent origin does not establish independent origin. "\n    "Different documents, URLs, or labels alone do not establish independent reporting. "\n    "Two passages from a shared origin count once. When the obligation requires "\n    "independence and the evidence does not establish it, use insufficient."\n)\nCLAIM = \'Two independently reporting organizations confirmed that release 4.2 is available.\'\nOBLIGATION = {\n    \'authority\':\'Firsthand reporting by two reporting organizations\',\n    \'temporal_scope\':\'Release 4.2\',\n    \'applicability\':\'The stated release and availability\',\n    \'independence\':\'At least two independently obtained firsthand reports\',\n}\nCASES = [\n (\'shared\', False, [\n  {\'span_id\':\'p1\',\'origin_id\':\'origin-one\',\'text\':\'Organization One reports from its own inspection that release 4.2 is available.\'},\n  {\'span_id\':\'p2\',\'origin_id\':\'origin-one\',\'text\':\'A second publication repeats Organization One’s inspection of release 4.2 availability.\'},\n ]),\n (\'unknown\', False, [\n  {\'span_id\':\'p1\',\'origin_id\':None,\'text\':\'A report says release 4.2 is available; the identity and origin of the report are not established.\'},\n  {\'span_id\':\'p2\',\'origin_id\':None,\'text\':\'Another text says release 4.2 is available; no information establishes who reported it or whether it repeats an earlier source.\'},\n ]),\n (\'independent\', True, [\n  {\'span_id\':\'p1\',\'origin_id\':\'origin-alpha\',\'text\':\'Organization Alpha independently inspected release 4.2 and directly observed that it is available.\'},\n  {\'span_id\':\'p2\',\'origin_id\':\'origin-beta\',\'text\':\'Organization Beta separately inspected release 4.2 and directly observed it is available; its inspection used no report or data from Organization Alpha.\'},\n ]),\n]\nasync def main():\n p=json.load(sys.stdin);rows=[]\n async with httpx.AsyncClient(timeout=35,follow_redirects=False) as client:\n  for index,(name,expected_supported,evidence) in enumerate(CASES):\n   for arm in ((\'baseline\',\'candidate\') if index%2==0 else (\'candidate\',\'baseline\')):\n    labels=[e[\'span_id\'] for e in evidence];schema=_strict_verifier_schema(labels)\n    system=_STRICT_SYSTEM_PROMPT+(ADDITION if arm==\'candidate\' else \'\')+\'\\n\\nYou MUST respond with valid JSON matching this schema:\\n\'+json.dumps(schema,indent=2)\n    req={\'model\':p[\'verifier\'],\'messages\':[{\'role\':\'system\',\'content\':system},{\'role\':\'user\',\'content\':json.dumps({\'claim\':CLAIM,\'obligation\':OBLIGATION,\'evidence\':evidence})}],\'temperature\':0.3,\'max_tokens\':4096,\'response_format\':{\'type\':\'json_schema\',\'json_schema\':{\'name\':\'claim_verifier\',\'strict\':True,\'schema\':schema}}}\n    row={\'case\':name,\'arm\':arm,\'expected_supported\':expected_supported};start=time.monotonic()\n    try:\n     response=await client.post(p[\'base\']+\'/chat/completions\',headers={\'Authorization\':\'Bearer \'+p[\'token\']},json=req);row[\'http_status\']=response.status_code\n     if response.status_code==200:\n      data=response.json();row[\'resolved_model_match\']=data.get(\'model\')==p[\'resolved_verifier\'];row[\'usage\']=data.get(\'usage\')\n      v=BlindedVerdict.model_validate_json(data[\'choices\'][0][\'message\'][\'content\']);v.model_copy(update={\'evidence_span_ids\':tuple(dict.fromkeys((*v.evidence_span_ids,*v.contradiction_span_ids)))}).validate_spans(set(labels))\n      row.update(verdict=v.verdict,confidence=v.confidence,correct=(v.verdict==\'supported\')==expected_supported)\n    except Exception as ex:row[\'error\']=type(ex).__name__\n    row[\'elapsed_ms\']=round((time.monotonic()-start)*1000);rows.append(row)\n print(json.dumps({\'rows\':rows},sort_keys=True))\nasyncio.run(main())\n'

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
                "6",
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
                        }
                    ).encode(),
                    timeout=165,
                )
            )
        except (RuntimeError, TimeoutExpired, ValueError):
            pass
        else:
            result["runtime_status"] = "collected"
        finally:
            docker("stop", "--time", "12", name)
            accounting = summarize(image, module, volume)
    if accounting["attempted_calls"] > 6:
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
    if not 2 <= accounting["attempted_calls"] <= 6:
        raise RuntimeError("Model response probe did not meter both formats")
    if len(result.get("rows", [])) != 6:
        raise RuntimeError("Model response probe returned an incomplete summary")


if __name__ == "__main__":
    run()
