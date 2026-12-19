"""
Copyright (C) 2021 Cisco Systems, Inc. and/or its affiliates. All rights reserved.

Integration coverage for tool variables, builds, and SBOM output.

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

import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tarfile

import yaml


def test_build_installs_tool_output_and_rebuilds_readonly_work_tree(tmp_path):
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    data = tmp_path / "data"
    downloads = data / "cache" / "downloads"
    downloads.mkdir(parents=True)

    # Preload the download cache to exercise real archive extraction offline.
    with tarfile.open(downloads / "fixture.tar.gz", "w:gz") as archive:
        payload = b"fixture source"
        source = tarfile.TarInfo("fixture/source.txt")
        source.size = len(payload)
        archive.addfile(source, io.BytesIO(payload))

    tool = {
        "name": "python",
        "version": "3",
        "mussels_version": "0.3",
        "type": "tool",
        "platforms": {},
    }
    recipe = {
        "name": "fixture",
        "version": "1.2.3",
        "mussels_version": "0.3",
        "type": "recipe",
        "source": {"uri": "https://example.com/fixture.tar.gz"},
        "platforms": {},
    }
    for platform in ("Posix", "Windows"):
        tool["platforms"][platform] = {
            "file_checks": [sys.executable],
            "variables": {"message": "Hello World!"},
        }
        recipe["platforms"][platform] = {"host": {
            "build_script": {"make": "echo {python.message}> message.txt"},
            "dependencies": [],
            "required_tools": ["python"],
            "install_paths": {"share": ["message.txt"]},
        }}
    (recipes / "tool.yaml").write_text(yaml.safe_dump(tool), encoding="utf-8")
    (recipes / "recipe.yaml").write_text(yaml.safe_dump(recipe), encoding="utf-8")

    # Keep the data directory local to the test and close build logs when the
    # CLI process exits, which lets Windows clean up the temporary directory.
    invoke = """
from functools import partial
import sys
sys.path.insert(0, sys.argv[1])
from mussels import __main__ as cli
cli.Mussels = partial(cli.Mussels, data_dir=sys.argv[2])
cli.cli(sys.argv[3:], prog_name="msl")
"""
    command = [
        sys.executable, "-c", invoke, str(Path(__file__).resolve().parents[1]),
        str(data), "build", "fixture", "--target", "host", "--sbom",
    ]

    result = subprocess.run(command, cwd=recipes, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr

    install_dir = data / "install" / "host"
    assert (install_dir / "share" / "message.txt").read_text().strip() == "Hello World!"
    sbom_path = install_dir / "sbom.spdx.json"
    sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
    assert sbom["documentDescribes"] == [sbom["packages"][0]["SPDXID"]]
    assert [(package["name"], package["versionInfo"]) for package in sbom["packages"]] == [("fixture", "1.2.3")]

    stale_file = data / "cache" / "work" / "host" / "fixture" / "stale.txt"
    stale_file.write_text("left over from the old build", encoding="utf-8")
    stale_file.chmod(stat.S_IREAD)
    try:
        result = subprocess.run([*command, "--rebuild"], cwd=recipes, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not stale_file.exists()
    finally:
        if stale_file.exists():
            stale_file.chmod(stat.S_IREAD | stat.S_IWRITE)

    rebuilt_sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
    assert rebuilt_sbom["documentNamespace"] != sbom["documentNamespace"]
