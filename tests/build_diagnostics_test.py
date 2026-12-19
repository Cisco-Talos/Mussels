from collections import defaultdict
import io
import logging
from pathlib import Path
import tarfile

from mussels.mussels import Mussels
from mussels.recipe import BaseRecipe


def test_unknown_cookbook_is_not_saved():
    engine = Mussels.__new__(Mussels)
    engine.cookbooks = defaultdict(dict)
    engine.logger = logging.getLogger("cookbook-test")
    def unexpected_store(*args):
        raise AssertionError("unknown cookbook was saved")
    engine._store_config = unexpected_store
    assert not engine.config_trust_cookbook("missing")
    assert "missing" not in engine.cookbooks


def test_archive_with_unexpected_directory_fails_early(tmp_path, caplog):
    recipe = BaseRecipe.__new__(BaseRecipe)
    recipe.archive = "expected.tar.gz"
    recipe.download_path = str(tmp_path / recipe.archive)
    recipe.work_dir = str(tmp_path / "work")
    recipe.target = "host"
    recipe.builds = {}
    recipe.logger = logging.getLogger("archive-test")
    with tarfile.open(recipe.download_path, "w:gz") as archive:
        member = tarfile.TarInfo("actual/file")
        member.size = 1
        archive.addfile(member, io.BytesIO(b"x"))
    assert not recipe._extract_archive(False)
    assert "archive_name_change" in caplog.text
    assert (Path(recipe.work_dir) / "host" / "actual" / "file").is_file()
