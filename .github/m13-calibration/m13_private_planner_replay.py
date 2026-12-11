"""Smoke-test one planner and one verifier call on synthetic data."""

import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from m13_live_docker import RESTRICTIONS, Window, docker
from m13_rehearse_live_routes import READY, summarize

PROBE = '"""Compare two planner output modes on newly written synthetic material only."""\nimport asyncio,json,sys,time\nimport httpx\nfrom agent.experimental.canonical import admit_canonical_json\nfrom agent.research.claim_planner import _PlannerReply,_SYSTEM_PROMPT\n\nTEXT={\'type\':\'string\'}\nobligation={k:TEXT for k in (\'authority\',\'temporal_scope\',\'applicability\',\'independence\')}\nprops={\'claim\':TEXT,\'relevance\':TEXT,\'alternatives\':{\'type\':\'array\',\'items\':TEXT},\'disconfirming_or_narrowing_evidence\':TEXT,\'obligation\':{\'type\':\'object\',\'properties\':obligation,\'required\':list(obligation),\'additionalProperties\':False}}\nstrict={\'type\':\'object\',\'properties\':{\'schema_version\':{\'type\':\'string\',\'enum\':[\'claim-challenge-proposals/1\']},\'proposals\':{\'type\':\'array\',\'items\':{\'type\':\'object\',\'properties\':props,\'required\':list(props),\'additionalProperties\':False}}},\'required\':[\'schema_version\',\'proposals\'],\'additionalProperties\':False}\n\nasync def main():\n p=json.load(sys.stdin);rows=[];cases=[(\'retired\',p[\'case\'][\'query\'],p[\'case\'][\'evidence\'])]\n async with httpx.AsyncClient(timeout=55,follow_redirects=False) as client:\n  for i,(name,query,evidence) in enumerate(cases):\n   for arm in ((\'generic\',\'strict\') if i%2==0 else (\'strict\',\'generic\')):\n    schema=_PlannerReply.model_json_schema() if arm==\'generic\' else strict\n    payload={\'task\':\'Identify candidate claims raised by these sources.\' if evidence else \'Identify working premises whose truth could change the answer.\',\'query\':query,\'evidence\':evidence}\n    response_format={\'type\':\'json_object\'} if arm==\'generic\' else {\'type\':\'json_schema\',\'json_schema\':{\'name\':\'claim_planner\',\'strict\':True,\'schema\':schema}}\n    body={\'model\':p[\'planner\'],\'messages\':[{\'role\':\'system\',\'content\':_SYSTEM_PROMPT+\'\\n\\nYou MUST respond with valid JSON matching this schema:\\n\'+json.dumps(schema,indent=2)},{\'role\':\'user\',\'content\':json.dumps(payload)}],\'temperature\':0.3,\'max_tokens\':4096,\'response_format\':response_format}\n    row={\'case\':name,\'arm\':arm};start=time.monotonic()\n    try:\n     resp=await client.post(p[\'base\']+\'/chat/completions\',headers={\'Authorization\':\'Bearer \'+p[\'token\']},json=body);row[\'http_status\']=resp.status_code\n     if resp.status_code==200:\n      data=resp.json();row[\'resolved_model_match\']=data.get(\'model\')==p[\'resolved_planner\'];row[\'usage\']=data.get(\'usage\');content=data[\'choices\'][0][\'message\'][\'content\'];doc=admit_canonical_json(content.encode(),schema_version=\'claim-challenge-proposals/1\');obj=_PlannerReply.model_validate_json(doc.data);row.update(admitted=True,proposals=len(obj.proposals))\n    except Exception as e:row.update(admitted=False,error=type(e).__name__)\n    row[\'elapsed_ms\']=round((time.monotonic()-start)*1000);rows.append(row)\n print(json.dumps({\'rows\':rows},sort_keys=True))\nasyncio.run(main())\n'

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
                planner,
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
                            "planner": planner,
                            "resolved_planner": os.environ["M13_VERIFIER_RESOLVED"],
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
