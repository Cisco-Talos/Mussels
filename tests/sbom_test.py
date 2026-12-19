import importlib
import json
import logging
import platform
from types import SimpleNamespace

from click.testing import CliRunner
import pytest

from mussels.mussels import Mussels
from mussels.utils.sbom import write_sbom
from mussels.utils.versions import NVC


def build_fixture(tmp_path, monkeypatch, custom=True):
    engine = Mussels.__new__(Mussels)
    engine.install_dir = str(tmp_path)
    engine.custom_install_dir = custom
    engine.logger = logging.getLogger("sbom-test")
    root = NVC("bundle", "1", "local")
    dependency = NVC("library", "1", "local")

    def recipe(deps, collection=False, source=None):
        return SimpleNamespace(
            platforms={platform.system(): {"host": {"dependencies": deps}}},
            is_collection=collection,
            source=source or {},
        )

    engine.recipes = {
        "bundle": {"1": {"local": recipe(["library"], collection=True)}},
        "library": {
            "1": {"local": recipe([], source={"uri": "https://example.org/library.tar.gz"})},
            "2": {"other": recipe([])},
        },
    }
    engine.sorted_recipes = {
        name: [
            {"version": version, "cookbooks": {book: cls.platforms for book, cls in books.items()}}
            for version, books in sorted(versions.items(), reverse=True)
        ]
        for name, versions in engine.recipes.items()
    }
    engine.sorted_tools = {}
    engine._build_recipe = lambda *args: {"name": args[0], "version": args[1], "success": True, "time elapsed": 0}
    module = importlib.import_module("mussels.__main__")
    monkeypatch.setattr(module, "Mussels", lambda **kwargs: engine)
    return engine, module.cli, root, dependency


@pytest.mark.parametrize("custom", [True, False])
def test_build_cli_writes_resolved_sbom(tmp_path, monkeypatch, custom):
    _, cli, root, dependency = build_fixture(tmp_path, monkeypatch, custom)
    result = CliRunner().invoke(cli, ["build", root.name, "--sbom", "-t", "host"])
    assert result.exit_code == 0, result.exception
    directory = tmp_path if custom else tmp_path / "host"
    document = json.loads((directory / "sbom.spdx.json").read_text())
    assert document["spdxVersion"] == "SPDX-2.3"
    packages = {package["name"]: package for package in document["packages"]}
    assert packages[dependency.name]["versionInfo"] == dependency.version
    assert document["relationships"] == [{
        "spdxElementId": packages[root.name]["SPDXID"],
        "relationshipType": "DEPENDS_ON",
        "relatedSpdxElement": packages[dependency.name]["SPDXID"],
    }]


@pytest.mark.parametrize("args", [[], ["--sbom", "--dry-run"], ["--sbom"]])
def test_build_leaves_existing_sbom_unless_successfully_requested(tmp_path, monkeypatch, args):
    engine, cli, root, _ = build_fixture(tmp_path, monkeypatch)
    destination = tmp_path / "sbom.spdx.json"
    destination.write_text("previous")
    if "--dry-run" in args:
        def unexpected_build(*args):
            pytest.fail("dry run invoked a recipe")
        engine._build_recipe = unexpected_build
    elif "--sbom" in args:
        engine._build_recipe = lambda *args: {"name": args[0], "version": args[1], "success": False, "time elapsed": 0}
    result = CliRunner().invoke(cli, ["build", root.name, "-t", "host", *args])
    assert result.exit_code == (1 if args == ["--sbom"] else 0)
    assert destination.read_text() == "previous"


def test_sbom_write_failure_fails_build(tmp_path, monkeypatch):
    _, cli, root, _ = build_fixture(tmp_path, monkeypatch)
    (tmp_path / "sbom.spdx.json").mkdir()
    result = CliRunner().invoke(cli, ["build", root.name, "-t", "host", "--sbom"])
    assert result.exit_code == 1
    assert not list(tmp_path.glob(".mussels-sbom-*"))


def test_sbom_omits_authenticated_source_urls(tmp_path):
    root = NVC("bundle", "1", "local")
    library = NVC("library", "2", "local")
    destination = tmp_path / "sbom.spdx.json"
    write_sbom(destination, root, {root: {library}, library: set()}, {
        root: {"git": "https://user:example-password@example.org/repo.git", "tag": "v1"},
        library: {"uri": "https://example.org/library.tar.gz?signature=example-signature"},
    }, "host")

    document = json.loads(destination.read_text(encoding="utf-8"))
    assert len(document["packages"]) == 2
    for package in document["packages"]:
        assert package["downloadLocation"] == "NOASSERTION"
        assert "sourceInfo" not in package


def test_cycle_is_reported_as_recipe_edges():
    one, two = NVC("one", "1", "local"), NVC("two", "1", "local")
    with pytest.raises(ValueError, match=r"local:one-1 -> local:two-1"):
        Mussels._get_build_batches({one: {two}, two: {one}})
