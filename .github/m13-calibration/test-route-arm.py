import json
from unittest.mock import patch
import m13_execute_live_trial as trial


class Arm:
    def __init__(self, prefix, leaf, scratch):
        self.private = "private"
        self.egress = "egress"
        self.model_key = "model-token"
        self.search_key = "search-token"
        self.brokers = []
        self.leaf = leaf

    def seed_volume(self, leaf, image):
        return leaf, leaf + "-keeper"

    def broker(self, leaf, image, module, settings, argv, volume):
        self.brokers.append((leaf, module, settings, argv))

    def acquisition(self, config, *, bing=False):
        self.bing = bing
        return {}

    def name(self, leaf):
        return self.leaf + "-" + leaf


class Stack:
    def enter_context(self, arm):
        return arm

    def callback(self, *args):
        pass


opts = {
    "prefix": "fixture",
    "scratch": "fixture",
    "meter": "meter",
    "candidate": "candidate",
    "provider_url": "fixture",
    "provider_key": "fixture",
    "incumbent": "model-a",
    "verifier": "model-b",
    "brave_key": "fixture",
    "model_max": {"control": 2, "treatment": 2, "components": 2},
    "search_max": {"control": 2, "treatment": 2, "components": 2},
    "split_discovery": True,
    "search_config": "fixture",
    "total_searches": 2,
    "decision_retry_manifest": "a" * 64,
}
with (
    patch.object(trial, "Window", Arm),
    patch.object(trial, "verify_bing_relay"),
    patch.object(trial, "wait_services"),
):
    for engine in ("brave", "bing-rss"):
        for leaf in ("control", "treatment"):
            arm, settings = trial.open_arm(
                Stack(), dict(opts, serving_engine=engine), leaf, "fixture"
            )
            assert settings["AGENT_MAX_SEARCHES_PER_REQUEST"] == "2"
            if engine == "bing-rss":
                assert arm.bing and [x[0] for x in arm.brokers] == [
                    "model-meter",
                    "bing",
                ]
                assert arm.brokers[1][2] == {}
            else:
                assert not arm.bing and [x[0] for x in arm.brokers] == [
                    "model-meter",
                    "brave-meter",
                ]
    arm, _ = trial.open_arm(
        Stack(), dict(opts, serving_engine="brave"), "components", "fixture"
    )
    assert arm.bing
arm = Arm("fixture", "control", "fixture")


def inspect_case(env, extra, ports=None, mounts=None):
    info = {
        "NetworkSettings": {"Networks": {"private": {}, "egress": {}}},
        "HostConfig": {"PortBindings": ports},
        "Mounts": mounts or [{"Destination": "/proof"}],
        "Config": {"Env": env},
    }

    def docker(*args):
        return (
            json.dumps([info]).encode()
            if args[0] == "inspect"
            else (b"unexpected-container" if extra else b"")
        )

    with patch.object(trial, "docker", side_effect=docker):
        try:
            trial.verify_bing_relay(arm, "bing")
        except trial.IsolationFailure:
            return False
        return True


assert inspect_case(["SAFE=value"], False)
for env, extra, ports, mounts in [
    (["BRAVE_KEY=value"], False, None, None),
    (["SAFE=value"], True, None, None),
    (["SAFE=value"], False, {"8080/tcp": []}, None),
    (["SAFE=value"], False, None, [{"Destination": "/unexpected"}]),
]:
    assert not inspect_case(env, extra, ports, mounts)
print(
    "Offline route fixture: both arms use identical selected engine and two-search allocation; Bing relay rejects Brave credentials, Brave sidecar, published ports, and unknown mounts. No provider calls."
)
