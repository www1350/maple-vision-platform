"""Build an offline player dependency source from already locked local wheels.

This command performs no downloads and installs nothing. It requires the exact
official parser wheel and an explicit target; a successful report is a material
closure check, not an application, Windows or clean-machine qualification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HELPERS = Path(__file__).resolve().parent / "player_preview"
sys.path.insert(0, str(HELPERS))

from manager_dependencies import (  # noqa: E402
    PIP_SHA256,
    WindowsCP312Target,
    _no_links,
    absolute_path,
    build_dependency_source,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--wheels", type=Path, required=True)
    parser.add_argument("--input-lock", type=Path, required=True)
    parser.add_argument("--parser-wheel", type=Path, required=True)
    parser.add_argument("--python-full-version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    arguments = parser.parse_args(argv)
    report_path = absolute_path(arguments.report)
    output = absolute_path(arguments.output)
    _no_links(report_path.parent)
    if report_path == output or report_path.is_relative_to(output):
        raise ValueError("build report must remain outside the wheelhouse")
    if any(
        report_path.is_relative_to(absolute_path(path))
        for path in (arguments.bundle, arguments.wheels)
    ):
        raise ValueError("build report must remain outside the original source directories")
    # Reserve the evidence path first. Never overwrite a prior failure/report.
    with report_path.open("xb") as stream:
        report = {
            "schema_version": 1,
            "scope": "offline_dependency_materials_only",
            "passed": False,
            "parser_wheel_sha256": PIP_SHA256,
            "builder_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "download_performed": False,
            "application_installed": False,
            "native_runtime_verified": False,
            "clean_machine_verified": False,
            "ready_for_user_acceptance": False,
            "output": str(output),
        }
        try:
            source = build_dependency_source(
                bundle=arguments.bundle,
                wheels=arguments.wheels,
                input_lock=arguments.input_lock,
                pip_wheel=arguments.parser_wheel,
                output=output,
                target=WindowsCP312Target(arguments.python_full_version),
            )
            report["dependency_source"] = source.summary
            report["passed"] = True
        except Exception as error:
            report["error"] = type(error).__name__ + ": " + str(error)[:4096]
        stream.write(
            (json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode()
        )
        stream.flush()
    print(json.dumps({"passed": report["passed"], "report": str(report_path)}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
