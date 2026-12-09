"""Allocate a small labeled bridge without changing shared Docker configuration."""

import ipaddress
import json
import os
import subprocess
import sys

POOL = ipaddress.ip_network("10.253.0.0/16")
name = sys.argv[1]
run = f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
existing_ids = subprocess.check_output(
    ["docker", "network", "ls", "--quiet"], text=True
).split()
occupied = []
if existing_ids:
    existing = json.loads(subprocess.check_output(["docker", "network", "inspect", *existing_ids]))
    for network in existing:
        for entry in network.get("IPAM", {}).get("Config") or ():
            if entry.get("Subnet"):
                occupied.append(ipaddress.ip_network(entry["Subnet"]))

# This pool is used only for short-lived internal fixture networks. Docker
# rechecks overlaps when the bridge is created, covering allocation races.
for subnet in POOL.subnets(new_prefix=28):
    if any(other.version == 4 and subnet.overlaps(other) for other in occupied):
        continue
    result = subprocess.run(
        ["docker", "network", "create", "--internal", "--subnet", str(subnet),
         "--label", f"org.groktopus.m13.fixture-run={run}", name],
        text=True, capture_output=True,
    )
    if not result.returncode:
        break
    if "overlap" not in result.stderr.casefold():
        raise SystemExit("Docker refused the fixture bridge")
else:
    raise SystemExit("No free subnet remains in the fixture allocation range")
