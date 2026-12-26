import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import droid_nous_review as review

BASE_URL = "https://inference.example/v1"
MODEL = "review-model"


class ReviewTests(unittest.TestCase):
    def test_rejects_unknown_files_and_non_json(self) -> None:
        with self.assertRaises(ValueError):
            review.checked_review(
                '{"findings":[{"path":"other","summary":"oops"}]}', {"changed"}
            )
        with self.assertRaises(ValueError):
            review.checked_review("not JSON", {"changed"})

    def test_candidate_is_never_published_if_second_pass_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            packet = Path(temp, "packet")
            output = Path(temp, "result")
            packet.write_text('[{"filename":"changed","patch":"fixture"}]')
            with (
                patch.object(
                    sys, "argv", ["review.py", "/binary", str(packet), str(output)]
                ),
                patch.dict(
                    os.environ,
                    LITELLM_API_KEY="fake",
                    LITELLM_BASE_URL=BASE_URL,
                    LITELLM_MODEL=MODEL,
                ),
                patch.object(
                    review,
                    "run_droid",
                    side_effect=[
                        '{"findings":[{"path":"changed","summary":"candidate"}]}',
                        subprocess.CalledProcessError(1, "/binary"),
                    ],
                ),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                review.main()
            self.assertFalse(output.exists())

    def test_uses_configured_gateway_and_inherits_no_factory_or_github_credentials(
        self,
    ) -> None:
        calls = [
            subprocess.CompletedProcess(
                [], 0, '[{"llmId":"Execute","currentlyAllowed":true}]', ""
            ),
            subprocess.CompletedProcess(
                [], 0, '[{"llmId":"TodoWrite","currentlyAllowed":true}]', ""
            ),
            subprocess.CompletedProcess(
                [], 0, json.dumps({"subtype": "success", "result": "{}"}), ""
            ),
        ]
        with (
            patch.dict(os.environ, FACTORY_API_KEY="fake", GH_TOKEN="fake"),
            patch("droid_nous_review.subprocess.run", side_effect=calls) as invoked,
        ):
            self.assertEqual(
                review.run_droid(Path("/droid"), "fixture", "fake", BASE_URL, MODEL),
                "{}",
            )
        for call in invoked.call_args_list:
            self.assertIn("custom:litellm-review", call.args[0])
            self.assertEqual(call.kwargs["env"]["LITELLM_API_KEY"], "fake")
            self.assertNotIn("FACTORY_API_KEY", call.kwargs["env"])
            self.assertNotIn("GH_TOKEN", call.kwargs["env"])

    def test_unexpected_tool_stops_before_inference(self) -> None:
        result = subprocess.CompletedProcess(
            [], 0, '[{"llmId":"Execute","currentlyAllowed":true}]', ""
        )
        with (
            patch("droid_nous_review.subprocess.run", return_value=result) as invoked,
            self.assertRaisesRegex(ValueError, "tool permissions"),
        ):
            review.run_droid(Path("/droid"), "fixture", "fake", BASE_URL, MODEL)
        self.assertEqual(invoked.call_count, 2)

    def test_non_https_gateway_stops_before_reading_a_patch(self) -> None:
        with (
            patch.object(sys, "argv", ["review.py", "/binary", "unused", "unused"]),
            patch.dict(
                os.environ,
                LITELLM_API_KEY="fake",
                LITELLM_BASE_URL="http://inference.example/v1",
                LITELLM_MODEL=MODEL,
            ),
            patch.object(review, "run_droid") as invoked,
            self.assertRaisesRegex(ValueError, "expected an HTTPS LiteLLM base URL"),
        ):
            review.main()
        invoked.assert_not_called()

    def test_provider_model_id_is_rejected_before_inference(self) -> None:
        with (
            patch.object(sys, "argv", ["review.py", "/binary", "unused", "unused"]),
            patch.dict(
                os.environ,
                LITELLM_API_KEY="fake",
                LITELLM_BASE_URL=BASE_URL,
                LITELLM_MODEL="openai/gpt-6-luna",
            ),
            patch.object(review, "run_droid") as invoked,
            self.assertRaisesRegex(ValueError, "expected a LiteLLM model alias"),
        ):
            review.main()
        invoked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
