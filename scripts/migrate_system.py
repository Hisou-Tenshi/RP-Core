# SPDX-License-Identifier: AGPL-3.0-only
"""Run once in an idle, private tenshi-v1 checkout, then commit both directories."""

import argparse
from pathlib import Path

from rp_core.storage import migrate_system

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", required=True, type=Path)
    args = parser.parse_args()
    print("System files moved:", migrate_system(args.data_root.resolve()))
