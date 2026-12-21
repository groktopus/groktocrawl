"""Require passing evidence for both portal modes and owner types in both browsers."""

import sys
from itertools import product
from pathlib import Path
from xml.etree import ElementTree

ENGINES = ("firefox", "chromium")
CONTRACTS = {
    "Private history": "test_browser_owner_can_reopen_and_delete_only_owned_research",
    "Copy and ZIP": "test_reopen_copy_download_retry_and_reload",
    "One home and session recovery": "test_session_recovery_is_explicit_and_legacy_links_share_the_home",
    "Source limits and cancellation": "test_advanced_cancel_and_confirm_delete",
    "Explicit failures": "test_unavailable_retained_admission_does_not_fall_back",
    "Partial Ask coverage and archive parity": "test_partial_ask_coverage_survives_stream_disconnect_and_reopen",
    "Safe Ask failure and run reference": "test_ask_code_only_failure_keeps_safe_run_reference",
}
NATIVE = "test_native_portal_reopen_export_repeat_and_delete"


def required_cases() -> dict[str, str]:
    cases = {
        f"{test}[{engine}]": outcome
        for outcome, test in CONTRACTS.items()
        for engine in ENGINES
    }
    for owner, profile, engine in product(
        ("browser", "proxy"), ("ask", "deep"), ENGINES
    ):
        cases[f"{NATIVE}[{owner}-{profile}-{engine}]"] = (
            f"{owner} {profile} save, reload, download, Run Again and delete"
        )
    for mode in (
        "slow",
        "restart",
        "transport",
        "timeout",
        "all_good",
        "all_blocked",
        "model_lost",
        "search_lost",
    ):
        cases[f"test_portal_ask_capture_acknowledgement_contract[{mode}]"] = (
            f"Ask capture and recovery via HTTP ({mode})"
        )
    return cases


def check(reports: list[Path]) -> None:
    pending = required_cases()
    for report in reports:
        for case in ElementTree.parse(report).iter("testcase"):
            name = case.attrib["name"]
            if any(
                case.find(tag) is not None for tag in ("error", "failure", "skipped")
            ):
                raise ValueError(f"Portal evidence incomplete for {name}")
            if name in pending:
                print(f"{pending.pop(name)} passed via {name}")
    if pending:
        raise ValueError(f"Missing portal cases: {sorted(pending)}")


if __name__ == "__main__":
    check([Path(arg) for arg in sys.argv[1:]])
