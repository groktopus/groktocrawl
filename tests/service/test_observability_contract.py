"""Contract tests for public GroktoCrawl observability source artifacts."""

import json
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DASHBOARDS = {
    "agent-svc": ROOT / "docs/grafana/agent-svc-dashboard.json",
    "scraper-svc": ROOT / "docs/grafana/scraper-svc-dashboard.json",
    "semantic-svc": ROOT / "docs/grafana/semantic-svc-dashboard.json",
}
RUNBOOK_URL = "https://github.com/groktopus/groktocrawl/blob/main/"


class ObservabilityContractTests(unittest.TestCase):
    def test_dashboards_are_portable_and_owned(self) -> None:
        for service, path in DASHBOARDS.items():
            with self.subTest(dashboard=path.name):
                dashboard = json.loads(path.read_text())
                self.assertIn("owner:groktocrawl-maintainers", dashboard["tags"])
                self.assertIn(
                    "Owner: GroktoCrawl maintainers", dashboard["description"]
                )
                self.assertEqual(dashboard["refresh"], "30s")
                self.assertEqual(dashboard["time"], {"from": "now-6h", "to": "now"})

                variables = dashboard["templating"]["list"]
                self.assertTrue(
                    any(
                        variable.get("name") == "datasource"
                        and variable.get("type") == "datasource"
                        and variable.get("query") == "prometheus"
                        for variable in variables
                    )
                )

                for panel in dashboard["panels"]:
                    self.assertEqual(panel["datasource"]["uid"], "$datasource")
                    self.assertNotEqual(
                        panel.get("fieldConfig", {})
                        .get("defaults", {})
                        .get("color", {})
                        .get("mode"),
                        "background",
                    )
                    for target in panel.get("targets", []):
                        expression = target["expr"]
                        self.assertIn(f'job="{service}"', expression)
                        self.assertNotIn("instance=", expression)

    def test_scrape_fragment_has_only_owned_service_jobs(self) -> None:
        fragment = (ROOT / "docs/prometheus/scrape-config.yml").read_text()
        jobs = yaml.safe_load(fragment)["scrape_configs"]
        self.assertEqual(
            [job["job_name"] for job in jobs],
            ["agent-svc", "scraper-svc", "semantic-svc"],
        )
        for job in jobs:
            for target in job["static_configs"]:
                self.assertEqual(target["labels"]["owner"], "groktocrawl-maintainers")
                self.assertEqual(target["labels"]["service"], job["job_name"])

    def test_internal_scrape_jobs_use_distinct_service_credentials(self) -> None:
        fragment = (ROOT / "docs/prometheus/scrape-config.yml").read_text()
        jobs = {
            job["job_name"]: job for job in yaml.safe_load(fragment)["scrape_configs"]
        }
        self.assertNotIn("http_headers", jobs["agent-svc"])
        for service, port in (("scraper", 8001), ("semantic", 8003)):
            with self.subTest(service=service):
                job = jobs[f"{service}-svc"]
                self.assertEqual(
                    job["static_configs"][0]["targets"], [f"{service}-svc:{port}"]
                )
                self.assertEqual(
                    job["http_headers"],
                    {
                        "X-GroktoCrawl-Service-Token": {
                            "files": [f"/run/service-auth/{service}/token"]
                        }
                    },
                )
                self.assertIs(job["follow_redirects"], False)
                self.assertNotIn("authorization", job)

    def test_alerts_have_owner_and_existing_runbooks(self) -> None:
        alerts = (ROOT / "docs/prometheus/alerts.yml").read_text()
        blocks = re.split(r"(?m)^      - alert: ", alerts)[1:]
        self.assertEqual(len(blocks), 3)

        for block in blocks:
            alert_name = block.splitlines()[0]
            with self.subTest(alert=alert_name):
                self.assertIn("owner: groktocrawl-maintainers", block)
                match = re.search(r'runbook_url: "([^"]+)"', block)
                self.assertIsNotNone(match)
                assert match is not None
                self.assertTrue(match.group(1).startswith(RUNBOOK_URL))
                runbook_path = match.group(1).removeprefix(RUNBOOK_URL)
                self.assertTrue((ROOT / runbook_path).is_file())


if __name__ == "__main__":
    unittest.main()
