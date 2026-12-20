"""Synthetic regression tests: no accounts, photos or network required."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from photo_sorter import core, origin


class SyncRootTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "FamilyArchive"
        self.root.mkdir()
        self.ev = {"roots": {"onedrive": [str(self.root)]},
                   "processes": set(), "config_dirs": {}}

    def test_custom_name_and_root_itself_are_protected(self):
        for path in (self.root, self.root / "Pictures" / "photo.jpg"):
            self.assertTrue(origin.is_active_synced_path(path, self.ev))
        info = origin.classify_folder(self.root, self.ev, sample=False)
        self.assertEqual(info["kind"], "synced_active")
        self.assertEqual(info["provider"], "onedrive")
        self.assertEqual(info["scan_route"], "cloud_api")

    def test_registered_provider_overrides_misleading_name(self):
        info = origin.classify_folder(self.root / "Dropbox", self.ev,
                                      sample=False)
        self.assertEqual(info["provider"], "onedrive")

    def test_nearest_registered_root_wins(self):
        inner = self.root / "OtherAccount"
        self.ev["roots"]["dropbox"] = [str(inner)]
        info = origin.classify_folder(inner / "Pictures", self.ev,
                                      sample=False)
        self.assertEqual(info["provider"], "dropbox")

    def test_similar_prefix_is_not_inside_root(self):
        self.assertFalse(origin.is_active_synced_path(
            self.base / "FamilyArchive-old" / "photo.jpg", self.ev))

    def test_old_named_folder_is_local_even_when_client_runs(self):
        old = self.base / "OneDrive"
        old.mkdir()
        self.ev["processes"] = {"onedrive.exe"}
        self.assertFalse(origin.is_active_synced_path(old, self.ev))
        self.assertEqual(origin.classify_folder(old, self.ev)["kind"],
                         "synced_disconnected")

    def test_guard_does_not_enumerate_registered_root(self):
        with patch.object(origin, "_placeholder_sample",
                          side_effect=AssertionError("must not enumerate")):
            self.assertTrue(origin.is_active_synced_path(self.root, self.ev))

    def test_scan_skips_registered_root_without_opening_content(self):
        (self.root / "synthetic.jpg").write_bytes(b"not a real photo")
        with patch.object(origin, "evidence_cached", return_value=self.ev), \
             patch.object(core, "sha256_file",
                          side_effect=AssertionError("must not read")), \
             patch.object(core, "image_info",
                          side_effect=AssertionError("must not decode")):
            stats = {}
            self.assertEqual(list(core.scan_folder(self.root,
                                                  stats_out=stats)), [])
            self.assertEqual(stats["synced_skipped"], 1)


if __name__ == "__main__":
    unittest.main()
