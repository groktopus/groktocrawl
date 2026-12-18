import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import droid_nous_review as review


class ReviewTests(unittest.TestCase):
    def test_rejects_unknown_files_and_non_json(self) -> None:
        with self.assertRaises(ValueError):
            review.checked_review('{"findings":[{"path":"other","summary":"oops"}]}', {"changed"})
        with self.assertRaises(ValueError):
            review.checked_review("not JSON", {"changed"})

    def test_candidate_is_never_published_if_second_pass_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            packet = Path(temp, "packet")
            output = Path(temp, "result")
            packet.write_text('[{"filename":"changed","patch":"fixture"}]')
            with (
                patch.object(sys, "argv", ["review.py", "/binary", str(packet), str(output)]),
                patch.dict(os.environ, NOUS_API_KEY="fake"),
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

    def test_model_is_pinned_and_inherits_no_factory_or_github_credentials(self) -> None:
        calls = [
            subprocess.CompletedProcess([], 0, '[{"llmId":"Execute","currentlyAllowed":true}]', ""),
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
            self.assertEqual(review.run_droid(Path("/droid"), "fixture", "fake"), "{}")
        for call in invoked.call_args_list:
            self.assertIn("custom:nous-review", call.args[0])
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
            review.run_droid(Path("/droid"), "fixture", "fake")
        self.assertEqual(invoked.call_count, 2)


if __name__ == "__main__":
    unittest.main()
