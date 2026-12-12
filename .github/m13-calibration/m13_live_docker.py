"""Disposable Docker resources for one authorized benchmark allocation."""

import contextlib
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STORE = "valkey/valkey@sha256:bed06242130285d540e3ab29a3a4128b72a05aeef0753d89320d5c1bd9a3998f"
SEARCH = "ghcr.io/magnus919/slopsearx@sha256:0f89531014aa9692a555a8549d63f5e38a1f3d6fc56b6512f1af394574ba9c30"
SCRAPER = "ghcr.io/groktopus/groktocrawl-scraper@sha256:2b258a4647defbfdafd43854ae9474891b7f8c7a2fd0e90c6ca2656dab40b3d8"
RESTRICTIONS = ("--cap-drop", "ALL", "--security-opt", "no-new-privileges")

# This volume is provisioned once outside per-job resource cleanup.
# The meter refuses to serve if the existing campaign database is absent.
BRAVE_BUDGET_VOLUME = "groktocrawl-m13-brave-budget"
BRAVE_BUDGET_PATH = "/milestone-budget/brave.sqlite3"
METER_BOOTSTRAP = """
import json, os, runpy, sys
config = json.load(sys.stdin)
os.environ.update(config["env"])
sys.argv = [config["module"], *config["argv"]]
runpy.run_module(config["module"], run_name="__main__")
"""


def docker(*args, stdin=None, fixture_errors=(), timeout=120):
    # The inputs to this wrapper are never included in errors or logs.
    result = subprocess.run(
        ["docker", *args],
        input=stdin,
        capture_output=True,
        timeout=timeout,
    )
    if result.returncode:
        diagnostic = next(
            (line for line in fixture_errors if line.encode() in result.stderr), None
        )
        raise RuntimeError(diagnostic or f"Docker {args[0]} failed")
    return result.stdout


class Window:
    def __init__(self, owner, arm, scratch):
        self.key = f"{owner}-{arm}"
        self.private = f"{self.key}-private"
        self.egress = f"{self.key}-egress"
        self.api_key = secrets.token_urlsafe(24)
        self.model_key = secrets.token_urlsafe(24)
        self.search_key = secrets.token_urlsafe(24)
        self.brave_meter_url = ""
        self.scratch = scratch
        self.resources = contextlib.ExitStack()

    def name(self, leaf):
        return f"{self.key}-{leaf}"

    def __enter__(self):
        try:
            for network, scope in ((self.private, "internal"), (self.egress, "egress")):
                subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "docker-benchmark-network.py"),
                        network,
                        scope,
                    ],
                    stdout=subprocess.DEVNULL,
                    check=True,
                    timeout=25,
                )
                self.resources.callback(docker, "network", "rm", network)
        except BaseException:
            self.resources.close()
            raise
        return self

    def __exit__(self, *exc):
        return self.resources.__exit__(*exc)

    def reserve_container(self, leaf):
        name = self.name(leaf)
        if docker("ps", "-aq", "--filter", f"name=^/{name}$").strip():
            raise RuntimeError("Benchmark container name is already in use")
        self.resources.callback(self.remove_if_present, name)
        return name

    @staticmethod
    def remove_if_present(name):
        matches = docker("ps", "-aq", "--filter", f"name=^/{name}$").strip()
        if matches:
            docker("rm", "-f", "-v", name)

    def seed_volume(self, leaf, image, *, inputs=()):
        volume = self.name(leaf)
        docker("volume", "create", "--label", "org.groktopus.m13.once=true", volume)
        self.resources.callback(docker, "volume", "rm", volume)
        keeper = self.reserve_container(f"{leaf}-keeper")
        docker(
            "run",
            "-d",
            "--name",
            keeper,
            "--network",
            "none",
            "--user",
            "0:0",
            "--mount",
            f"type=volume,source={volume},target=/proof",
            "--entrypoint",
            "sleep",
            image,
            "infinity",
        )
        for source, target in inputs:
            docker("cp", str(source), f"{keeper}:/proof/{target}")
        docker("exec", keeper, "chmod", "0700", "/proof")
        return volume, keeper

    def create_worker(
        self,
        leaf,
        image,
        settings,
        *,
        args=(),
        mounts=(),
        setup=None,
        hosts=(),
        user=None,
    ):
        name = self.reserve_container(leaf)
        # The worker receives only disposable service tokens and internal URLs.
        env_file = self.scratch / f"{name}.env"
        with os.fdopen(
            os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as handle:
            for key, value in sorted(settings.items()):
                if "\n" in value or "\r" in value:
                    raise ValueError("invalid isolated worker setting")
                handle.write(f"{key}={value}\n")
        mount_args = tuple(part for mount in mounts for part in ("--mount", mount))
        host_args = tuple(part for host in hosts for part in ("--add-host", host))
        user_args = ("--user", user) if user else ()
        try:
            docker(
                "create",
                "--name",
                name,
                "--network",
                self.private,
                *RESTRICTIONS,
                "--env-file",
                str(env_file),
                *mount_args,
                *host_args,
                *user_args,
                image,
                *args,
            )
        finally:
            env_file.unlink()
        if setup is not None:
            setup(name)
        docker("start", name)
        return name

    def broker(
        self,
        leaf,
        image,
        module,
        settings,
        argv,
        ledger_volume,
        *,
        alternate_budget=None,
    ):
        name = self.reserve_container(leaf)
        # Production credentials enter the broker over stdin. They never become
        # Docker configuration, shell arguments, receipt fields, or a host file.
        alias = (
            ("--network-alias", "m13-brave-meter.test") if leaf == "brave-meter" else ()
        )
        budget_mount = ()
        if module == "scripts.m13_brave_meter":
            docker("volume", "inspect", BRAVE_BUDGET_VOLUME)
            budget_mount = (
                "--mount",
                f"type=volume,source={BRAVE_BUDGET_VOLUME},target=/milestone-budget",
            )
            argv = (*argv, "--milestone-budget", BRAVE_BUDGET_PATH)
        search_budgets = {
            "scripts.m13_exa_discovery": "exa",
            "scripts.m13_free_web_search": "yahoo",
        }
        route = search_budgets.get(module)
        if route:
            if (
                settings
                or not isinstance(alternate_budget, str)
                or re.fullmatch(rf"m13-{route}-budget-[0-9]+", alternate_budget) is None
            ):
                raise ValueError(
                    "Alternate search requires its disposable budget and no credentials"
                )
            (volume,) = json.loads(docker("volume", "inspect", alternate_budget))
            if (volume.get("Labels") or {}).get(
                f"org.groktopus.m13.{route}-budget"
            ) != "true":
                raise ValueError("Unexpected alternate search budget volume")
            budget_mount = (
                "--mount",
                f"type=volume,source={alternate_budget},target=/alternate-budget",
            )
            argv = (*argv, "--budget", "/alternate-budget/search.sqlite3")
        elif alternate_budget is not None:
            raise ValueError("Unexpected alternate search volume for this broker")
        process = subprocess.Popen(
            [
                "docker",
                "run",
                "-i",
                "--name",
                name,
                "--network",
                self.private,
                *alias,
                "--user",
                "0:0",
                *RESTRICTIONS,
                "--mount",
                f"type=volume,source={ledger_volume},target=/proof",
                *budget_mount,
                "--entrypoint",
                "python",
                image,
                "-c",
                METER_BOOTSTRAP,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if process.stdin is None:
            raise RuntimeError("Credential stream unavailable")
        with process.stdin:
            process.stdin.write(
                json.dumps({"env": settings, "module": module, "argv": argv}).encode()
            )
        try:
            deadline = time.monotonic() + 20
            while not docker("ps", "-q", "--filter", f"name=^/{name}$").strip():
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("Private broker failed to start")
                time.sleep(0.2)
            docker("network", "connect", "--gw-priority", "1", self.egress, name)
        except BaseException:
            self.remove_if_present(name)
            process.wait(timeout=15)
            raise
        if leaf == "brave-meter":
            (info,) = json.loads(docker("inspect", name))
            address = info["NetworkSettings"]["Networks"][self.private]["IPAddress"]
            self.brave_meter_url = (
                f"http://{ipaddress.IPv4Address(address)}:19102/res/v1/web/search"
            )
        return process

    def start_yahoo(self, image):
        name = self.reserve_container("yahoo-backend")
        config = self.scratch / f"{name}.settings.json"
        try:
            with config.open("x") as stream:
                json.dump(
                    {
                        "use_default_settings": {"engines": {"keep_only": ["yahoo"]}},
                        "search": {"formats": ["html", "json"]},
                        "server": {"limiter": False, "image_proxy": False},
                        "engines": [{"name": "yahoo", "disabled": False}],
                    },
                    stream,
                )
            config.chmod(0o644)
            docker(
                "create",
                "--name",
                name,
                "--network",
                self.egress,
                "--security-opt",
                "no-new-privileges",
                "--tmpfs",
                "/var/cache/searxng",
                "-e",
                "FORCE_OWNERSHIP=false",
                "-e",
                f"SEARXNG_SECRET={secrets.token_hex(32)}",
                image,
            )
            docker("cp", str(config), f"{name}:/etc/searxng/settings.yml")
        finally:
            config.unlink(missing_ok=True)
        docker("start", name)
        (info,) = json.loads(docker("inspect", name))
        networks = info["NetworkSettings"]["Networks"]
        if set(networks) != {self.egress} or info["HostConfig"]["PortBindings"]:
            raise RuntimeError("Yahoo backend is reachable outside its egress network")
        return str(ipaddress.IPv4Address(networks[self.egress]["IPAddress"]))

    def _brave_search(self, config_file):
        engine_config = json.loads(config_file.read_text())
        if not self.brave_meter_url:
            raise RuntimeError("The private Brave meter address must be resolved first")
        engine_config["engines"]["brave"]["base_url"] = self.brave_meter_url
        local_cfg = self.scratch / self.key / "slopsearx"
        local_cfg.mkdir(parents=True, mode=0o755)
        local_cfg.chmod(0o755)
        (local_cfg / "config.yaml").write_text(json.dumps(engine_config))
        (local_cfg / "config.yaml").chmod(0o644)
        self.create_worker(
            "search",
            SEARCH,
            {
                "VALKEY_URL": f"redis://{self.name('store')}:6379/2",
                "ENGINE_BRAVE_BASE_URL": self.brave_meter_url,
                "ENGINE_BRAVE_API_KEY": self.search_key,
                "NO_PROXY": "*",
                "HTTP_PROXY": "",
                "HTTPS_PROXY": "",
                "ALL_PROXY": "",
                "http_proxy": "",
                "https_proxy": "",
                "all_proxy": "",
            },
            setup=lambda name: docker("cp", str(local_cfg), f"{name}:/etc/"),
        )
        return f"http://{self.name('search')}:8080"

    def acquisition(self, config_file, *, bing=False, exa=False, free_web=False):
        self.create_worker(
            "store",
            STORE,
            {"NO_PROXY": "*"},
            args=("valkey-server", "--save", "", "--appendonly", "no", "--dir", "/tmp"),
            user="999:1000",
        )
        if sum((bing, exa, free_web)) > 1:
            raise ValueError("A search window cannot use two alternate providers")
        search_url = (
            f"http://{self.name('free-web')}:8080"
            if free_web
            else f"http://{self.name('exa')}:8080"
            if exa
            else f"http://{self.name('bing')}:8080"
            if bing
            else self._brave_search(config_file)
        )
        scraper = self.create_worker(
            "scraper",
            SCRAPER,
            {
                "VALKEY_HOST": self.name("store"),
                "VALKEY_DB": "3",
                "SCRAPER_POLITENESS_ENABLED": "1",
                "NO_PROXY": "*",
            },
        )
        docker("network", "connect", "--gw-priority", "1", self.egress, scraper)
        return {
            "API_KEY": self.api_key,
            "LLM_BASE_URL": f"http://{self.name('model-meter')}:19101/v1",
            "LLM_API_KEY": self.model_key,
            "SEARXNG_URL": search_url,
            "SCRAPER_URL": f"http://{self.name('scraper')}:8001",
            "VALKEY_HOST": self.name("store"),
            "NO_PROXY": "*",
        }
