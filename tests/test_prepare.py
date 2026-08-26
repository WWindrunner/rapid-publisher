import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from prepare.prepare_daily import PrepareError, _largest_overlap, prepare_daily_results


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
        (scene / "masks").mkdir()
        for suffix in ("ice", "cloud", "LIA", "desert"):
            (scene / "masks" / f"{scene.name}_{suffix}.tif").write_bytes(suffix.encode())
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
                [f"{scene.name}_results.zip", "metadata.json", "quicklook.png", "quicklook_map.png"],
            )
            metadata = json.loads((destination / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["satellite"], "Sentinel-1C")
            self.assertEqual(metadata["acquisition_time"], "2026-01-03T01:58:40Z")
            self.assertEqual(metadata["location"], "Test Basin")
            self.assertEqual(metadata["result_filename"], f"{scene.name}_results.zip")
            self.assertEqual(metadata["bbox"], [-95.0, 39.8, -94.7, 40.0])
            with zipfile.ZipFile(destination / metadata["result_filename"]) as archive:
                self.assertEqual(
                    sorted(archive.namelist()),
                    sorted([
                        f"{scene.name}_result.tif",
                        "metadata.json",
                        "README.txt",
                        *(f"masks/{scene.name}_{suffix}.tif" for suffix in ("ice", "cloud", "LIA", "desert")),
                    ]),
                )
                readme = archive.read("README.txt").decode()
                self.assertIn("5 = Low confidence", readme)
                self.assertIn("255 is NoData", readme)
            second = prepare_daily_results(source, output, location="Test Basin")
            self.assertTrue(all(action == "skipped" for action in second[0]["actions"].values()))

    def test_missing_preview_fails_without_partial_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "daily_results", root / "daily_results_upload"
            scene = self._source_scene(source)
            (scene / "quicklook.png").unlink()
            self.assertEqual(prepare_daily_results(source, output), [])
            self.assertFalse((output / "2026-01-03" / scene.name).exists())

    def test_missing_mask_skips_scene_without_stopping_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "daily_results", root / "daily_results_upload"
            incomplete = self._source_scene(source)
            complete = source / "2026-01-03" / incomplete.name.replace("5B79", "5B80")
            complete.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(incomplete, complete)
            (incomplete / "masks" / f"{incomplete.name}_cloud.tif").unlink()
            for suffix in ("ice", "cloud", "LIA", "desert"):
                old = complete / "masks" / f"{incomplete.name}_{suffix}.tif"
                old.rename(complete / "masks" / f"{complete.name}_{suffix}.tif")
            results = prepare_daily_results(source, output, location="Test Basin")
            self.assertEqual([item["scene_id"] for item in results], [complete.name])
            self.assertFalse((output / "2026-01-03" / incomplete.name).exists())

    def test_country_matching_returns_largest_bbox_overlap(self):
        records = (
            ("Country A", "AAA", box(0, 0, 6, 10)),
            ("Country B", "BBB", box(6, 0, 10, 10)),
        )
        self.assertEqual(_largest_overlap([0, 0, 10, 10], records), ("Country A", "AAA"))

    def test_country_matching_labels_no_land_as_offshore(self):
        self.assertIsNone(_largest_overlap([0, 0, 1, 1], []))


if __name__ == "__main__":
    unittest.main()
