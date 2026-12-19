"""
Copyright (C) 2026 Cisco Systems, Inc. and/or its affiliates. All rights reserved.

Tests for deterministic recipe patch application.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
"""

from pathlib import Path
import os

from mussels.recipe import BaseRecipe


class PatchOrderRecipe(BaseRecipe):
    name = "patch-order"
    version = "1.0"
    source = {"none": True}
    platforms = {
        "test": {
            "host": {
                "build_script": {},
                "dependencies": [],
                "patches": "patches",
                "required_tools": [],
            }
        }
    }


def test_recipe_copies_auxiliary_files_before_applying_patches(tmp_path, monkeypatch):
    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()
    (patch_dir / "config.txt").write_text("original\n")
    (patch_dir / "0001-update.patch").write_text(
        "--- old/config.txt\n"
        "+++ new/config.txt\n"
        "@@ -1 +1 @@\n"
        "-original\n"
        "+updated\n"
    )
    (patch_dir / "0002-final.diff").write_text(
        "--- old/config.txt\n"
        "+++ new/config.txt\n"
        "@@ -1 +1 @@\n"
        "-updated\n"
        "+final\n"
    )
    listdir = os.listdir
    def reverse_patch_order(path="."):
        if path == str(patch_dir):
            return ["0002-final.diff", "0001-update.patch", "config.txt"]
        return listdir(path)
    monkeypatch.setattr(os, "listdir", reverse_patch_order)
    PatchOrderRecipe.module_file = str(tmp_path / "recipe.yaml")

    recipe = PatchOrderRecipe(
        toolchain={},
        platform="test",
        target="host",
        install_dir=str(tmp_path / "install"),
        data_dir=str(tmp_path),
        work_dir=str(tmp_path / "work"),
        log_dir=str(tmp_path / "logs"),
        download_dir=str(tmp_path / "downloads"),
    )
    recipe.builds = {}
    recipe.variables = {}
    monkeypatch.setattr(recipe, "_install", lambda: True)

    try:
        assert recipe.build()
        assert (Path(recipe.builds["host"]) / "config.txt").read_text() == "final\n"
    finally:
        for handler in recipe.logger.handlers[:]:
            handler.close()
            recipe.logger.removeHandler(handler)
