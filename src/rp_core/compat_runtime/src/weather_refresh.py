# SPDX-License-Identifier: AGPL-3.0-only
"""Refresh the persisted natural-language weather snapshot for one private instance."""

from __future__ import annotations

import json
import logging
import os
import sys

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import weather_utils
from error_text import format_exception_inline

logger = logging.getLogger("TenshiWeatherRefresh")


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        snapshot = weather_utils.refresh_weather_snapshot()
    except weather_utils.WeatherNotConfigured as exc:
        logger.warning("天气快照刷新跳过：%s", exc)
        print(json.dumps({"status": "skipped", "reason": "weather_not_configured"}))
        return 0
    except Exception as exc:
        logger.error("天气快照刷新失败：%s", format_exception_inline(exc))
        return 1
    location = snapshot.get("location") or {}
    print(
        json.dumps(
            {
                "status": "completed",
                "provider": snapshot.get("provider"),
                "generated_at": snapshot.get("generated_at"),
                "latitude": location.get("latitude"),
                "longitude": location.get("longitude"),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
