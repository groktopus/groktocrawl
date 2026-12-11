"""Smoke-test one planner and one verifier call on synthetic data."""

import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = '"""Compare a structured obligation check on a retired development packet."""\nimport asyncio,json,sys,time\nimport httpx\nfrom agent.research.claim_verifier import _STRICT_SYSTEM_PROMPT,_strict_verifier_schema,BlindedVerdict\nCHECKS=(\'authority\',\'temporal_scope\',\'applicability\',\'independence\')\nasync def main():\n settings=json.load(sys.stdin); payload=settings[\'case\'];labels=[v[\'span_id\'] for v in payload[\'evidence\']];base=_strict_verifier_schema(labels)\n props=base[\'properties\'];check_schema={\'type\':\'object\',\'properties\':{k:{\'type\':\'boolean\'} for k in CHECKS},\'required\':list(CHECKS),\'additionalProperties\':False}\n structured={\'type\':\'object\',\'properties\':{\'schema_version\':props[\'schema_version\'],\'obligation_checks\':check_schema,**{k:v for k,v in props.items() if k!=\'schema_version\'}},\'required\':[\'schema_version\',\'obligation_checks\',*[k for k in base[\'required\'] if k!=\'schema_version\']],\'additionalProperties\':False}\n rows=[]\n async with httpx.AsyncClient(timeout=55,follow_redirects=False) as client:\n  for arm in (\'baseline\',\'structured\'):\n   schema=base if arm==\'baseline\' else structured\n   extra=\'\' if arm==\'baseline\' else (\' Before selecting a verdict, mark each obligation_checks field true only when the cited evidence establishes that particular obligation for this exact claim. Mark it false when information is missing, uncertain, or unrelated. A supported verdict requires every field true. Distinct documents do not by themselves prove independence.\')\n   request={\'model\':settings[\'verifier\'],\'messages\':[{\'role\':\'system\',\'content\':_STRICT_SYSTEM_PROMPT+extra+\'\\n\\nYou MUST respond with valid JSON matching this schema:\\n\'+json.dumps(schema,indent=2)},{\'role\':\'user\',\'content\':json.dumps(payload,ensure_ascii=False)}],\'temperature\':0.3,\'max_tokens\':4096,\'response_format\':{\'type\':\'json_schema\',\'json_schema\':{\'name\':\'claim_verifier\',\'strict\':True,\'schema\':schema}}}\n   row={\'arm\':arm};start=time.monotonic()\n   try:\n    response=await client.post(settings[\'base\']+\'/chat/completions\',headers={\'Authorization\':\'Bearer \'+settings[\'token\']},json=request);row[\'http_status\']=response.status_code\n    if response.status_code==200:\n     data=response.json();row[\'resolved_model_match\']=data.get(\'model\')==settings[\'resolved_verifier\'];row[\'usage\']=data.get(\'usage\');document=json.loads(data[\'choices\'][0][\'message\'][\'content\']);checks=document.pop(\'obligation_checks\',None)\n     if arm==\'structured\' and (not isinstance(checks,dict) or set(checks)!=set(CHECKS) or any(type(x) is not bool for x in checks.values())):raise ValueError(\'Invalid checks\')\n     verdict=BlindedVerdict.model_validate_json(json.dumps(document));verdict.model_copy(update={\'evidence_span_ids\':tuple(dict.fromkeys((*verdict.evidence_span_ids,*verdict.contradiction_span_ids)))}).validate_spans(set(labels))\n     row.update(raw_verdict=verdict.verdict,confidence=verdict.confidence,obligation_checks=checks,guarded_verdict=\'insufficient\' if checks is not None and not all(checks.values()) and verdict.verdict==\'supported\' else verdict.verdict)\n   except Exception as exc:row[\'error\']=type(exc).__name__\n   row[\'elapsed_ms\']=round((time.monotonic()-start)*1000);rows.append(row)\n print(json.dumps({\'rows\':rows},sort_keys=True))\nasyncio.run(main())\n'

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
                "2",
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
                    timeout=130,
                )
            )
        except (RuntimeError, TimeoutExpired, ValueError):
            pass
        else:
            result["runtime_status"] = "collected"
        finally:
            docker("stop", "--time", "12", name)
            accounting = summarize(image, module, volume)
    if accounting["attempted_calls"] > 2:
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
    if not accounting["attempted_calls"] == 2:
        raise RuntimeError("Model response probe did not meter both formats")
    if len(result.get("rows", [])) != 2:
        raise RuntimeError("Model response probe returned an incomplete summary")


if __name__ == "__main__":
    run()
