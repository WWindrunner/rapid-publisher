import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from prepare.prepare_daily import PrepareError, _largest_overlap, _scene_details, prepare_daily_results, prepare_scene


class PrepareTests(unittest.TestCase):
    def _source_scene(self, root: Path, name: str = "S1C_IW_GRDH_1SDV_20260103T015840_20260103T015905_005733_00B757_5B79") -> Path:
        _, acquired = _scene_details(name)
        scene = root / acquired.strftime("%Y-%m-%d") / name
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
            with rasterio.open(scene / "Morph" / "Morph_final.tif") as result:
                profile = result.profile
            profile.update(nodata=255)
            with rasterio.open(scene / "masks" / f"{scene.name}_{suffix}.tif", "w", **profile) as mask:
                mask.write(np.array([[0, 1, 255], [1, 0, 1]], dtype="uint8"), 1)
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
                        f"{scene.name}_exclusion_masks.tif",
                    ]),
                )
                readme = archive.read("README.txt").decode()
                self.assertIn("5 = Low confidence", readme)
                self.assertIn("255 is NoData", readme)
                with rasterio.MemoryFile(archive.read(f"{scene.name}_exclusion_masks.tif")) as memory:
                    with memory.open() as masks:
                        self.assertEqual(masks.descriptions, ("ice", "cloud", "LIA", "desert"))
                        self.assertEqual(masks.compression.value, "LZW")
                        self.assertEqual(masks.nodata, 255)
                        self.assertEqual(masks.crs.to_epsg(), 4326)
                        for band in range(1, 5):
                            np.testing.assert_array_equal(masks.read(band), [[0, 1, 255], [1, 0, 1]])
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

    def test_missing_mask_still_prepares_both_scenes(self):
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
            self.assertEqual([item["scene_id"] for item in results], [incomplete.name, complete.name])
            with zipfile.ZipFile(output / "2026-01-03" / incomplete.name / f"{incomplete.name}_results.zip") as archive:
                self.assertFalse(any(name.startswith("masks/") for name in archive.namelist()))
                with rasterio.MemoryFile(archive.read(f"{incomplete.name}_exclusion_masks.tif")) as memory:
                    with memory.open() as masks:
                        self.assertEqual(masks.descriptions, ("ice", "LIA", "desert"))

    def test_new_satellites_and_optional_masks(self):
        scenes = (
            ("NISAR_L2_PR_GCOV_024_148_A_021_2005_QPDH_A_20260706T105633_20260706T105657_P05023_N_P_J_001", "NISAR", "2026-07-06T10:56:33Z"),
            ("RS2_OK169887_PK1556976_DK1526200_SCWA_20260420_200024_VV_VH_SCF", "RADARSAT-2", "2026-04-20T20:00:24Z"),
        )
        # Use extended paths for both fixture creation and temporary cleanup on Windows.
        temp_dir = "\\\\?\\" + tempfile.gettempdir() if os.name == "nt" else None
        for name, satellite, timestamp in scenes:
            for mask_count in (0, 1, 4, None):
                with self.subTest(satellite=satellite, masks=mask_count), tempfile.TemporaryDirectory(dir=temp_dir) as tmp:
                    root = Path(tmp)
                    source, output = root / "source", root / "output"
                    scene = self._source_scene(source, name)
                    if mask_count is None:
                        shutil.rmtree(scene / "masks")
                    else:
                        for mask in sorted((scene / "masks").iterdir())[mask_count:]:
                            mask.unlink()
                    results = prepare_daily_results(source, output, location="Test Basin")
                    self.assertEqual(len(results), 1)
                    destination = output / timestamp[:10] / name
                    metadata = json.loads((destination / "metadata.json").read_text())
                    self.assertEqual(metadata["satellite"], satellite)
                    self.assertEqual(metadata["acquisition_time"], timestamp)
                    with zipfile.ZipFile(destination / metadata["result_filename"]) as archive:
                        self.assertIn(f"{name}_result.tif", archive.namelist())
                        self.assertFalse(any(item.startswith("masks/") for item in archive.namelist()))
                        if mask_count:
                            with rasterio.MemoryFile(archive.read(f"{name}_exclusion_masks.tif")) as memory:
                                with memory.open() as masks:
                                    self.assertEqual(masks.count, mask_count)
                                    self.assertEqual(list(masks.descriptions), [band["name"] for band in metadata["exclusion_masks"]["bands"]])
                        else:
                            self.assertNotIn(f"{name}_exclusion_masks.tif", archive.namelist())
                            self.assertNotIn("exclusion_masks", metadata)

    def test_single_scene_rejects_bad_masks_and_preserves_existing_archive(self):
        for invalid in ("grid", "values"):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                scene = self._source_scene(root / "source")
                output = root / "output"
                prepared = prepare_scene(scene, output, location="Test Basin")
                archive = Path(prepared["destination"]) / f"{scene.name}_results.zip"
                original = archive.read_bytes()
                with rasterio.open(scene / "masks" / f"{scene.name}_ice.tif", "r+") as mask:
                    if invalid == "grid":
                        mask.transform = from_origin(-94, 40, 0.1, 0.1)
                    else:
                        mask.write(np.full((2, 3), 2, dtype="uint8"), 1)
                with self.assertRaises(PrepareError):
                    prepare_scene(scene, output, location="Test Basin")
                self.assertEqual(archive.read_bytes(), original)
                self.assertFalse(list(archive.parent.glob("masks-*")))

    def test_invalid_scene_names_raise_prepare_error(self):
        for name in ("unknown", "RS2_TEST_20261320_200024_VV", "NISAR_TEST_20260706T256633_20260706T105657_X"):
            with self.subTest(name=name), self.assertRaises(PrepareError):
                _scene_details(name)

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
