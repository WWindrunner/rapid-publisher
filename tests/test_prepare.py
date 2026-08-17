import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from prepare.prepare_daily import PrepareError, _match_country, prepare_daily_results


class PrepareTests(unittest.TestCase):
    def _source_scene(self, root: Path) -> Path:
        scene = root / "2026-01-03" / "S1C_IW_GRDH_1SDV_20260103T015840_20260103T015905_005733_00B757_5B79"
        (scene / "Morph").mkdir(parents=True)
        with rasterio.open(
            scene / "Morph" / "Morph_final.tif",
            "w",
            driver="GTiff",
            height=2,
            width=3,
            count=1,
            dtype="uint8",
            crs="EPSG:4326",
            transform=from_origin(-95, 40, 0.1, 0.1),
        ) as dataset:
            dataset.write(np.ones((1, 2, 3), dtype="uint8"))
        (scene / "quicklook.png").write_bytes(b"quicklook")
        (scene / "quicklook_map.png").write_bytes(b"map")
        (scene / "Morph" / "debug").mkdir()
        (scene / "Morph" / "debug" / "large.tmp").write_bytes(b"not copied")
        return scene

    def test_normalizes_only_publishable_files_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "daily_results", root / "daily_results_upload"
            scene = self._source_scene(source)
            first = prepare_daily_results(source, output, location="Test Basin")
            destination = output / "2026-01-03" / scene.name
            self.assertEqual(len(first), 1)
            self.assertEqual(
                sorted(path.name for path in destination.iterdir()),
                ["Morph_final.tif", "metadata.json", "quicklook.png", "quicklook_map.png"],
            )
            metadata = json.loads((destination / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["satellite"], "Sentinel-1C")
            self.assertEqual(metadata["acquisition_time"], "2026-01-03T01:58:40Z")
            self.assertEqual(metadata["location"], "Test Basin")
            self.assertEqual(metadata["bbox"], [-95.0, 39.8, -94.7, 40.0])
            second = prepare_daily_results(source, output, location="Test Basin")
            self.assertTrue(all(action == "skipped" for action in second[0]["actions"].values()))

    def test_missing_preview_fails_without_partial_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "daily_results", root / "daily_results_upload"
            scene = self._source_scene(source)
            (scene / "quicklook.png").unlink()
            with self.assertRaises(PrepareError):
                prepare_daily_results(source, output)
            self.assertFalse((output / "2026-01-03" / scene.name).exists())

    def test_country_matching_uses_center_point_and_returns_one_country(self):
        records = (
            ("Country A", "AAA", box(0, 0, 6, 10)),
            ("Country B", "BBB", box(6, 0, 10, 10)),
        )
        label, countries, codes = _match_country([8, 5], records)
        self.assertEqual(label, "Country B")
        self.assertEqual(countries, ["Country B"])
        self.assertEqual(codes, ["BBB"])

    def test_country_matching_labels_no_land_as_offshore(self):
        self.assertEqual(_match_country([0.5, 0.5], []), ("Offshore", [], []))


if __name__ == "__main__":
    unittest.main()
