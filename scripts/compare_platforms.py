#!/usr/bin/env python3
"""Compare Mac and CUDA validation runs with the conservative parity gate."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kernel.consistency import parity  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("mac_run", type=Path)
    parser.add_argument("pod_run", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = parity.compare_runs(args.mac_run, args.pod_run)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for prompt, item in report.items():
            print(
                f"{prompt}: {item['verdict']} "
                f"(mac={item['mac']}, pod={item['pod']}) — {item['reason']}")
    return 0 if all(
        item["verdict"] == "parity_success" for item in report.values()
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
