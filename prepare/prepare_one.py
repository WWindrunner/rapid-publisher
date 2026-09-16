"""Prepare one RAPID scene and optionally publish it to R2."""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path

from botocore.exceptions import ClientError

from prepare.prepare_daily import PrepareError, _scene_details, prepare_scene
from publisher.publisher import PublishConfig, PublishError, publish_scene


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare one RAPID scene and optionally publish it")
    parser.add_argument("source_scene", type=Path, help="one source S1, NISAR, or RS2 scene directory")
    parser.add_argument("output_root", type=Path, help="daily_results_upload destination root")
    parser.add_argument("--publish", action="store_true", help="upload this scene to R2 after preparation")
    parser.add_argument("--location", default=os.getenv("RAPID_LOCATION"), help="manually override automatic country detection")
    parser.add_argument(
        "--country-boundaries",
        type=Path,
        default=Path(os.environ["RAPID_COUNTRY_BOUNDARIES"]) if os.getenv("RAPID_COUNTRY_BOUNDARIES") else None,
        help="Natural Earth country ZIP/vector file (downloaded to the user cache when omitted)",
    )
    parser.add_argument(
        "--us-state-boundaries",
        type=Path,
        default=Path(os.environ["RAPID_US_STATE_BOUNDARIES"]) if os.getenv("RAPID_US_STATE_BOUNDARIES") else None,
        help="US Census state ZIP/vector file (downloaded to the user cache when needed)",
    )
    parser.add_argument("--overwrite", action="store_true", help="replace prepared files and re-upload unchanged objects")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    try:
        _, acquired = _scene_details(args.source_scene.name)
        output_date_dir = args.output_root / acquired.strftime("%Y-%m-%d")
        prepared = prepare_scene(
            args.source_scene,
            output_date_dir,
            location=args.location,
            country_boundaries=args.country_boundaries,
            us_state_boundaries=args.us_state_boundaries,
            overwrite=args.overwrite,
        )
        result: dict[str, object] = {"prepared": prepared}
        if args.publish:
            result["published"] = publish_scene(
                Path(prepared["destination"]),
                PublishConfig.from_env(),
                overwrite=args.overwrite,
            )
    except (PrepareError, PublishError, ClientError) as exc:
        logging.getLogger("rapid.prepare_one").error("Single-scene operation failed: %s", exc)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
