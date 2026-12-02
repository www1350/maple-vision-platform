"""Passively audit one frozen successful Windows CI artifact.

Only Python standard-library byte/JSON/XML inspection and read-only GitHub GETs
are used. No application imports, subprocesses, tests, models, or builds run.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PurePosixPath

REPOSITORY = "www1350/maple-vision-platform"
API = "https://api.github.com/repos/" + REPOSITORY
RUN_ID = 46885897384
JOB_ID = 143476850424
ARTIFACT_ID = 15617660233
ARTIFACT_BYTES = 9463127
ARTIFACT_SHA256 = "07917941b26f7521d49de7dfd01335cf1086344aba6f9e1d2f9797e303682d5f"
HEAD = "5ad35012aecaa00c262c9edc0cf7423d28fddc4e"
TREE = "f9e225254edb155e55c1cd2aa93b584efd28fcd8"
CI_MERGE = "fff22928199054518d2d5889f452e63717668ef9"
OUTPUT = Path("artifacts/passive-5ad-windows-audit")
EXPECTED_SOURCE = {"commit": CI_MERGE, "tree": TREE, "tracked_dirty": False}
PHASE = "initialization"


class AuditError(ValueError):
    """A fixed, non-secret audit condition failed."""


def require(condition: object, message: str) -> None:
    if not condition:
        raise AuditError(message)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)
    require(path.read_bytes() == data, "saved bytes differ from original")


def save_json(path: Path, value: object) -> None:
    save(path, (json.dumps(value, ensure_ascii=True, indent=2) + "\n").encode("utf-8"))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect())


def api_headers() -> dict[str, str]:
    token = os.environ.get("GITHUB_TOKEN")
    require(bool(token), "read-only GitHub token is missing")
    return {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "maple-frozen-evidence-audit",
    }


def read_api(path: str, filename: str, maximum: int = 4 * 1024 * 1024):
    require(path.startswith("/") and "://" not in path, "API path is not relative")
    request = urllib.request.Request(API + path, headers=api_headers())
    with OPENER.open(request, timeout=30) as response:
        require(response.status == 200, "metadata HTTP status is not 200")
        raw = response.read(maximum + 1)
    require(len(raw) <= maximum, "metadata exceeds its byte bound")
    save(OUTPUT / filename, raw)
    return json.loads(raw)


def download(path: str, destination: Path, maximum: int) -> int:
    """Follow API download redirects without forwarding the GitHub token."""
    require(path.startswith("/") and "://" not in path, "download API path is not relative")
    url = API + path
    authenticated = True
    for _ in range(5):
        headers = api_headers() if authenticated else {"User-Agent": "maple-frozen-evidence-audit"}
        request = urllib.request.Request(url, headers=headers)
        try:
            response = OPENER.open(request, timeout=30)
        except urllib.error.HTTPError as error:
            if error.code not in {301, 302, 303, 307, 308}:
                raise
            location = error.headers.get("Location")
            require(isinstance(location, str) and bool(location), "download redirect is missing")
            target = urllib.parse.urlsplit(location)
            require(
                target.scheme == "https" and bool(target.hostname)
                and target.username is None and target.password is None,
                "download redirect is not a credential-free HTTPS URL",
            )
            # The signed Location is held only in memory. Do not log or save it.
            url = location
            authenticated = False
            continue
        with response:
            require(response.status == 200, "download HTTP status is not 200")
            declared = response.headers.get("Content-Length")
            if declared is not None:
                require(int(declared) <= maximum, "download declared size exceeds bound")
            count = 0
            with destination.open("xb") as output:
                while chunk := response.read(1024 * 1024):
                    count += len(chunk)
                    require(count <= maximum, "download exceeds byte bound")
                    output.write(chunk)
            return count
    raise AuditError("download exceeded redirect bound")


def member_path(name: str) -> PurePosixPath:
    require(isinstance(name, str) and "\\" not in name and ":" not in name, "unsafe ZIP member name")
    path = PurePosixPath(name)
    require(not path.is_absolute() and bool(path.parts) and ".." not in path.parts, "unsafe ZIP member path")
    return path


def source_checkouts(value: object) -> list[object]:
    result: list[object] = []
    if isinstance(value, dict):
        if "source_checkout" in value:
            result.append(value["source_checkout"])
        for child in value.values():
            result.extend(source_checkouts(child))
    elif isinstance(value, list):
        for child in value:
            result.extend(source_checkouts(child))
    return result


def audit() -> dict:
    global PHASE
    PHASE = "official metadata"
    run = read_api(f"/actions/runs/{RUN_ID}", "workflow-run-original.json")
    require(
        run["id"] == RUN_ID and run["head_sha"] == HEAD
        and run["status"] == "completed" and run["conclusion"] == "success"
        and run["run_attempt"] == 1 and run["repository"]["full_name"] == REPOSITORY,
        "frozen workflow run identity or success mismatch",
    )
    jobs = read_api(f"/actions/runs/{RUN_ID}/jobs?per_page=100", "workflow-jobs-original.json")
    require(jobs["total_count"] == len(jobs["jobs"]) == 3, "workflow job inventory mismatch")
    require(
        all(j["run_id"] == RUN_ID and j["status"] == "completed" and j["conclusion"] == "success"
            for j in jobs["jobs"]),
        "not every original workflow job succeeded",
    )
    job = next(j for j in jobs["jobs"] if j["id"] == JOB_ID)
    require(job["name"] == "Python 3.12 / windows-latest", "frozen Windows job identity mismatch")
    artifacts = read_api(
        f"/actions/runs/{RUN_ID}/artifacts?per_page=100", "workflow-artifacts-original.json"
    )
    require(artifacts["total_count"] == len(artifacts["artifacts"]), "artifact inventory is incomplete")
    artifact = next(a for a in artifacts["artifacts"] if a["id"] == ARTIFACT_ID)
    require(
        artifact["name"] == "platform-evidence-windows-latest-attempt-1"
        and artifact["size_in_bytes"] == ARTIFACT_BYTES
        and artifact["digest"] == "sha256:" + ARTIFACT_SHA256
        and artifact["expired"] is False
        and artifact["workflow_run"]["id"] == RUN_ID
        and artifact["workflow_run"]["head_sha"] == HEAD
        and artifact["workflow_run"]["repository_id"] == run["repository"]["id"],
        "frozen artifact metadata mismatch",
    )
    save_json(OUTPUT / "selected-artifact-metadata.json", artifact)
    merge = read_api(f"/git/commits/{CI_MERGE}", "ci-merge-commit-original.json")
    head = read_api(f"/git/commits/{HEAD}", "application-head-commit-original.json")
    require(
        merge["sha"] == CI_MERGE and merge["tree"]["sha"] == TREE
        and HEAD in [p["sha"] for p in merge["parents"]]
        and head["sha"] == HEAD and head["tree"]["sha"] == TREE,
        "official merge and application tree binding mismatch",
    )

    PHASE = "original archive download"
    archive_path = OUTPUT / "platform-evidence-windows-5ad3501.zip"
    count = download(f"/actions/artifacts/{ARTIFACT_ID}/zip", archive_path, ARTIFACT_BYTES)
    require(count == ARTIFACT_BYTES, "original archive byte size mismatch")
    with archive_path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    require(digest == ARTIFACT_SHA256, "original archive SHA-256 mismatch")

    PHASE = "original job log download"
    log_path = OUTPUT / "original-windows-job.log"
    download(f"/actions/jobs/{JOB_ID}/logs", log_path, 4 * 1024 * 1024)
    log_bytes = log_path.read_bytes()
    log = log_bytes.decode("utf-8-sig")
    require("5791 passed, 80 skipped" in log, "original job log test summary mismatch")
    runner_cleanup = [line for line in log.splitlines() if "Terminate orphan process:" in line]
    require(len(runner_cleanup) == 4 and all("(msedge)" in line for line in runner_cleanup),
            "original runner orphan cleanup record mismatch")

    PHASE = "archive CRC and passive report inspection"
    retained: dict[str, dict] = {}
    retained_bytes = 0
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        names = archive.namelist()
        require(len(names) == len(set(names)) and len(names) <= 20000, "ZIP member inventory invalid")
        require(sum(e.file_size for e in entries) <= 512 * 1024 * 1024, "ZIP expanded bound exceeded")
        for entry in entries:
            member_path(entry.filename)
            require(not stat.S_ISLNK(entry.external_attr >> 16), "ZIP contains a symbolic link")
        require(archive.testzip() is None, "original ZIP CRC check failed")

        def retain(name: str) -> bytes:
            nonlocal retained_bytes
            member_path(name)
            info = archive.getinfo(name)
            require(not info.is_dir() and info.file_size <= 3 * 1024 * 1024,
                    "small original report exceeds bound")
            raw = archive.read(name)
            if name not in retained:
                retained_bytes += len(raw)
                require(retained_bytes <= 32 * 1024 * 1024, "retained report total exceeds bound")
                save(OUTPUT / "original-reports" / name, raw)
                retained[name] = {"member": name, "bytes": len(raw), "sha256": sha(raw)}
            return raw

        wheel = json.loads(retain("wheel-smoke.json"))
        scenario_name = "player-version-manager/native-version-manager.json"
        exit_name = "player-version-manager-driver-exit/driver-exit.json"
        scenario = json.loads(retain(scenario_name))
        exit_report = json.loads(retain(exit_name))
        require(wheel["passed"] is True and wheel["source_checkout"] == EXPECTED_SOURCE,
                "installed wheel source or success mismatch")
        require(scenario["passed"] is True, "native maintenance scenario did not pass")
        require(scenario["versions"] == ["0.13.0", "0.16.0", "0.13.0", "0.16.0"],
                "native A/B/A/B version sequence mismatch")
        for key in ("candidate_zip_unchanged", "new_b_data_preserved", "old_snapshots_immutable",
                    "old_task_not_resumed", "stale_plan_rejected_without_retry",
                    "explicit_same_code_reinstall_not_a_new_version"):
            require(scenario[key] is True, "native maintenance invariant failed: " + key)
        sources = source_checkouts(scenario)
        require(EXPECTED_SOURCE in sources, "native maintenance lacks matching source checkout")
        require(scenario["real_client_execution"] is False and scenario["ready_for_user_acceptance"] is False,
                "scenario scope was broadened")
        require(exit_report["passed"] is True and exit_report["held_Popen_exit_code"] == 0
                and type(exit_report["held_Popen_exit_code"]) is int
                and exit_report["normal_exit_observed"] is True
                and not exit_report["failure"] and not exit_report["operation_timeouts"]
                and exit_report["cleanup"]["kill_requested"] is False
                and exit_report["cleanup"]["terminate_requested"] is False,
                "driver did not satisfy actual normal-exit contract")
        require(exit_report["lifecycle_stages"] == [
            "main_started", "post_verify", "main_returning", "atexit_reached"
        ], "driver lifecycle sequence mismatch")
        items = exit_report["retained_artifacts"] + exit_report["lifecycle_files"] + [exit_report["scenario_report"]]
        for item in items:
            normalized = item["path"].replace("\\", "/")
            require("/artifacts/" in normalized, "retained receipt path lacks original artifacts root")
            name = normalized.split("/artifacts/", 1)[1]
            raw = retain(name)
            require(len(raw) == item["bytes"] and sha(raw) == item["sha256"],
                    "retained original bytes do not match driver receipt")
        require(exit_report["scenario_report"]["path"].replace("\\", "/").endswith("/" + scenario_name),
                "driver receipt names a different scenario")

        expected_xml = {
            "pytest.xml": (5791, 80),
            "pytest-windows-owned-process-and-handles.xml": (17, 0),
            "pytest-windows-manager-tk-lifecycle.xml": (7, 0),
            "pytest-windows-manager-stdio.xml": (4, 0),
            "pytest-test_native_external_window_capture_focus_and_resume.xml": (1, 0),
            "pytest-test_native_external_window_pixels_feed_player_visible_observation.xml": (1, 0),
            "pytest-test_native_continuous_readonly_observation_capture_and_focus_stop.xml": (4, 0),
            "pytest-test_windows_first_use_replay.xml": (1, 0),
            "pytest-test_player_can_export_their_own_trial.xml": (1, 0),
        }
        require(set(expected_xml).issubset(names), "a required original JUnit report is missing")
        counts = {}
        regressions = []
        required_names = {
            "test_windows_publication_holds_ancestors_and_directory_against_rename",
            "test_cached_directory_metadata_does_not_replace_real_map_file_identity",
            "test_external_replace_at_retention_boundary_preserves_actual_foreign_inode",
            "test_io_after_receipt_rename_reports_unconfirmed_without_rollback_or_retry",
            "test_dense_300_frame_series_keeps_full_records_and_bounded_playback",
        }
        seen_required = set()
        for name in sorted(n for n in names if n.endswith(".xml")):
            root = ET.fromstring(retain(name))
            cases = list(root.iter("testcase"))
            suites = list(root.iter("testsuite"))
            require(bool(suites), "JUnit file has no test suite")
            counts[name] = {
                "tests": len(cases),
                "passed": sum(not any(c.find(k) is not None for k in ("skipped", "failure", "error")) for c in cases),
                "skipped": sum(c.find("skipped") is not None for c in cases),
                "failures": sum(c.find("failure") is not None for c in cases),
                "errors": sum(c.find("error") is not None for c in cases),
            }
            actual = counts[name]
            require(actual["failures"] == actual["errors"] == 0, "original JUnit contains failure/error")
            for key in ("tests", "skipped", "failures", "errors"):
                require(actual[key] == sum(int(s.attrib[key]) for s in suites), "JUnit counters disagree with cases")
            if name in expected_xml:
                require((actual["passed"], actual["skipped"]) == expected_xml[name], "frozen JUnit case count mismatch")
            for case in cases:
                test = case.attrib.get("name", "")
                if test in required_names or "diagnostic_before_total_deadline" in test:
                    require(not any(case.find(k) is not None for k in ("skipped", "failure", "error")),
                            "required regression was not actually passed")
                    regressions.append({"report": name, **case.attrib, "result": "passed"})
                    if name == "pytest.xml":
                        seen_required.add(test)
        require(required_names.issubset(seen_required), "a required map/continuous regression did not run")

    return {
        "schema_version": 1,
        "passed": True,
        "audit_scope": "passive original artifact inspection; no application, tests, models, or builds executed",
        "observed_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "audit_execution": {
            "run_id": os.environ.get("GITHUB_RUN_ID"),
            "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
            "workflow_sha": os.environ.get("GITHUB_SHA"),
            "script_sha256": sha(Path(__file__).read_bytes()),
        },
        "original_run": {"id": RUN_ID, "url": run["html_url"], "head_sha": HEAD,
                         "conclusion": run["conclusion"], "run_attempt": 1},
        "original_windows_job": {"id": JOB_ID, "url": job["html_url"],
                                 "completed_at": job["completed_at"], "conclusion": job["conclusion"],
                                 "maintenance_step": next(s for s in job["steps"] if s["number"] == 22)},
        "original_artifact": {"id": ARTIFACT_ID, "bytes": count, "sha256": digest,
                              "members": len(entries), "expanded_bytes": sum(e.file_size for e in entries),
                              "all_crc_verified": True},
        "source_checkout": EXPECTED_SOURCE,
        "official_application_and_merge_tree_verified": True,
        "wheel_sha256": wheel["wheel_sha256"],
        "maintenance_candidate_zip_sha256": scenario["candidate_zip_sha256"],
        "maintenance_source_checkouts": sources,
        "junit_counts": counts,
        "required_regressions": regressions,
        "maintenance": {k: scenario[k] for k in (
            "passed", "versions", "candidate_zip_unchanged", "new_b_data_preserved",
            "old_snapshots_immutable", "old_task_not_resumed", "stale_plan_rejected_without_retry",
            "explicit_same_code_reinstall_not_a_new_version", "driver_cleanup")},
        "maintenance_and_recovery": {
            k: v for k, v in scenario["actual_program_maintenance_and_data_recovery"].items()
            if not isinstance(v, (dict, list))
        },
        "legacy_import": {
            k: v for k, v in scenario["actual_standalone_legacy_preview_import"].items()
            if not isinstance(v, (dict, list))
        },
        "driver_exit": {k: exit_report[k] for k in (
            "passed", "held_Popen_exit_code", "normal_exit_observed", "elapsed_seconds",
            "lifecycle_stages", "operation_timeouts", "failure", "cleanup")},
        "original_job_log": {"bytes": len(log_bytes), "sha256": sha(log_bytes)},
        "runner_postjob_orphan_cleanup": runner_cleanup,
        "retained_original_members": sorted(retained.values(), key=lambda item: item["member"]),
        "boundaries": [
            "Driver normal exit is distinct from the runner's later cleanup of four Edge orphan processes.",
            "This is the full-CI maintenance build, not a replacement for the independently frozen private application ZIP.",
            "No real client execution, clean-machine claim, actual user acceptance, or new application qualification is added.",
            "The independent workbench observation UI increment is not included in this frozen application tree.",
        ],
        "real_client_execution": False,
        "ready_for_user_acceptance": False,
    }


def main() -> int:
    OUTPUT.mkdir(parents=True)
    try:
        summary = audit()
        save_json(OUTPUT / "passive-summary.json", summary)
    except Exception as error:
        # Do not include a signed redirect URL, Authorization header, or token.
        failure = {
            "passed": False, "phase": PHASE, "error_type": type(error).__name__,
            "condition": str(error) if isinstance(error, AuditError) else None,
            "http_status": error.code if isinstance(error, urllib.error.HTTPError) else None,
            "original_artifact_id": ARTIFACT_ID,
            "scope": "passive audit failed; no application or test rerun occurred; existing bytes retained",
        }
        save_json(OUTPUT / "passive-failure.json", failure)
        print(json.dumps(failure, ensure_ascii=True, sort_keys=True), flush=True)
        return 1
    print("PASSIVE_AUDIT_SUMMARY_BEGIN", flush=True)
    print(json.dumps(summary, ensure_ascii=True, sort_keys=True), flush=True)
    print("PASSIVE_AUDIT_SUMMARY_END", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
