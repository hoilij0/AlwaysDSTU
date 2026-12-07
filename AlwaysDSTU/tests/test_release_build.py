"""Сборка не должна включать рабочую .env, сессии, отчёты или тестовые данные."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from build_windows import SOURCES, stage_sources
from cloud_api import CloudConfig
from portable_main import storage_location


class ReleaseBuildTests(unittest.TestCase):
    def test_only_allowlisted_sources_icons_and_public_config_are_staged(self):
        root = Path(__file__).resolve().parents[1]
        config = CloudConfig("https://test.supabase.co", "sb_publishable_test")
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary) / "stage"
            stage_sources(root, stage, config)
            files = {path.relative_to(stage).as_posix() for path in stage.rglob("*") if path.is_file()}
            self.assertEqual(files, {*SOURCES, "assets/icon.ico", "assets/icon.png", "assets/cloud_public.json"})
            public = json.loads((stage / "assets/cloud_public.json").read_text())
            self.assertEqual(set(public), {"SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY"})
            self.assertEqual(public["SUPABASE_PUBLISHABLE_KEY"], "sb_publishable_test")

    def test_user_data_location_can_be_isolated_and_frozen_is_not_bundle_path(self):
        with patch.dict("os.environ", {"ALWAYS_DSTU_DATA_DIR": "C:/isolated-test"}):
            self.assertEqual(storage_location(), Path("C:/isolated-test"))
        with patch("portable_main.sys.frozen", True, create=True), patch.dict("os.environ", {"LOCALAPPDATA": "C:/LocalData"}, clear=True):
            self.assertEqual(storage_location(), Path("C:/LocalData/AlwaysDSTU/data"))
