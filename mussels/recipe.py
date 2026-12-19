"""
Copyright (C) 2019-2020 Cisco Systems, Inc. and/or its affiliates. All rights reserved.

This module provides the base class for every Recipe.

This includes the logic for how to perform a build and how to relocate (or "install")
select files to a directory structure where other recipes can find & depend on them.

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

import datetime
from distutils import dir_util
import glob
import inspect
from io import StringIO
import logging
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import zipfile

import git
import requests
import urllib.request
import patch

from mussels.utils.filesystem import remove_tree
from mussels.utils.versions import pick_platform, nvc_str


class BaseRecipe(object):
    """
    Base class for Mussels recipe.
    """

    name = "sample"
    version = "1.2.3"

    # Set collection to True if this is just a collection of recipes to build, and not an actual recipe.
    # If True, only `dependencies` and `required_tools` matter. Everything else should be omited.
    is_collection = False

    url = ""  # Optional: URL can be specified directly here instead of in source.uri
    source = {"uri": "https://sample.com/sample.tar.gz"}  # Source location: can be 'uri', 'git' (with 'tag' or 'branch'), or 'none': true

    # archive_name_change is a tuple of strings to replace.
    # For example:
    #     ("v", "nghttp2-")
    # will change:
    #     v2.3.4  to  nghttp2-2.3.4.
    # This hack is necessary because archives with changed names will extract to their original directory name.
    archive_name_change: tuple = ("", "")

    platforms: dict = {}  # Dictionary of recipe instructions for each platform.

    builds: dict = {}  # Dictionary of build paths.

    module_file: str = ""

    variables: dict = {} # variables that will be evaluated in build scripts

    def __init__(
        self,
        toolchain: dict,
        platform: str,
        target: str,
        install_dir: str = "",
        data_dir: str = "",
        work_dir: str = "",
        log_dir: str = "",
        download_dir: str = "",
        log_level: str = "DEBUG",
    ):
        """
        Download the archive (if necessary) to the Downloads directory.
        Extract the archive to the temp directory so it is ready to build.
        """
        self.toolchain = toolchain
        self.platform = platform
        self.target = target

        if data_dir == "":
            # No temp dir provided, build in the current working directory.
            self.data_dir = os.getcwd()
        else:
            self.data_dir = os.path.abspath(data_dir)

        self.install_dir = install_dir

        if download_dir != "":
            self.download_dir = download_dir
        else:
            self.download_dir = os.path.join(self.data_dir, "cache", "downloads")

        if log_dir != "":
            self.log_dir = log_dir
        else:
            self.log_dir = os.path.join(self.data_dir, "logs", "recipes")

        if work_dir != "":
            self.work_dir = work_dir
        else:
            self.work_dir = os.path.join(self.data_dir, "cache", "work")

        self.module_dir = os.path.split(self.module_file)[0]

        if "patches" in self.platforms[self.platform][self.target]:
            self.patch_dir = os.path.join(
                self.module_dir, self.platforms[self.platform][self.target]["patches"]
            )
        else:
            self.patch_dir = ""

        self._init_logging(log_level)

    def _init_logging(self, level="DEBUG"):
        """
        Initializes the logging parameters
        """
        levels = {
            "DEBUG": logging.DEBUG,
            "INFO": logging.INFO,
            "WARN": logging.WARNING,
            "WARNING": logging.WARNING,
            "ERROR": logging.ERROR,
        }

        os.makedirs(self.log_dir, exist_ok=True)

        self.logger = logging.getLogger(f"{nvc_str(self.name, self.version)}")

        formatter = logging.Formatter(
            fmt="%(asctime)s - %(levelname)s:  %(message)s",
            datefmt="%m/%d/%Y %I:%M:%S %p",
        )

        self.log_file = os.path.join(
            self.log_dir,
            f"{nvc_str(self.name, self.version)}.{datetime.datetime.now()}.log".replace(
                ":", "_"
            ),
        )
        filehandler = logging.FileHandler(filename=self.log_file)
        filehandler.setLevel(logging.DEBUG)
        filehandler.setFormatter(formatter)

        self.logger.addHandler(filehandler)
        self.logger.setLevel(levels[os.environ.get("LOG_LEVEL", level)])

    def _download_archive(self) -> bool:
        """
        Use the URI to download the archive if it doesn't already exist in the Downloads directory.
        """
        os.makedirs(self.download_dir, exist_ok=True)

        # Determine download path from URI & possible archive name change.
        uri = self.source.get('uri', '')
        self.archive = uri.split("/")[-1]
        if self.archive_name_change[0] != "":
            self.archive = self.archive.replace(
                self.archive_name_change[0], self.archive_name_change[1]
            )
        self.download_path = os.path.join(
            self.download_dir, self.archive
        )

        # Exit early if we already have the archive.
        if os.path.exists(self.download_path):
            self.logger.debug(f"Archive already downloaded.")
            return True

        self.logger.info(f"Downloading {uri}")
        self.logger.info(f"         to {self.download_path} ...")

        if uri.startswith("ftp"):
            try:
                urllib.request.urlretrieve(uri, self.download_path)
            except Exception as exc:
                self.logger.info(f"Failed to download archive from {uri}, {exc}!")
                return False
        else:
            try:
                r = requests.get(uri)
                with open(self.download_path, "wb") as f:
                    f.write(r.content)
            except Exception:
                self.logger.info(f"Failed to download archive from {uri}!")
                return False

        return True

    def _create_none_build_dir(self, rebuild: bool) -> bool:
        """
        Create an empty build directory for recipes with source: none: true.
        Source will be obtained manually during build scripts.
        """
        self.builds[self.target] = os.path.join(
            self.work_dir, self.target, f"{self.name}-{self.version}"
        )

        self.prior_build_exists = os.path.exists(self.builds[self.target])

        if self.prior_build_exists:
            if not rebuild:
                # Build directory already exists. We're good.
                self.logger.debug(f"Build directory already exists.")
                return True

            # Remove previous build, start over.
            self.logger.info(
                f"--rebuild: Removing previous {self.target} build directory:"
            )
            self.logger.info(f"   {self.builds[self.target]}")
            remove_tree(self.builds[self.target])
            self.prior_build_exists = False

        # Create empty build directory
        os.makedirs(self.builds[self.target], exist_ok=True)
        self.logger.info(
            f"Created build directory for 'source: none' recipe: {self.builds[self.target]}"
        )
        self.logger.info(
            f"Source will be obtained manually during build scripts."
        )

        return True

    def _clone_git_repo(self, rebuild: bool) -> bool:
        """
        Clone the git repository to the work directory.
        """
        os.makedirs(os.path.join(self.work_dir, self.target), exist_ok=True)

        git_url = self.source.get('git', '')
        git_tag = self.source.get('tag', '')
        git_branch = self.source.get('branch', '')

        # Determine the build directory name from the repo URL
        repo_name = git_url.rstrip('/').split('/')[-1]
        if repo_name.endswith('.git'):
            repo_name = repo_name[:-4]

        # Use tag or branch for directory name
        ref_name = git_tag if git_tag else git_branch
        self.builds[self.target] = os.path.join(
            self.work_dir, self.target, f"{repo_name}-{ref_name}"
        )

        self.prior_build_exists = os.path.exists(self.builds[self.target])

        if self.prior_build_exists:
            if not rebuild:
                # Build directory already exists. We're good.
                self.logger.debug(f"Git repository already cloned.")
                return True

            # Remove previous build, start over.
            self.logger.info(
                f"--rebuild: Removing previous {self.target} build directory:"
            )
            self.logger.info(f"   {self.builds[self.target]}")
            remove_tree(self.builds[self.target])
            self.prior_build_exists = False

        # Clone the repository
        self.logger.info(f"Cloning git repository {git_url}")
        self.logger.info(f"         to {self.builds[self.target]} ...")

        try:
            repo = git.Repo.clone_from(git_url, self.builds[self.target])

            # Checkout the specified tag or branch
            if git_tag:
                self.logger.info(f"Checking out tag: {git_tag}")
                repo.git.checkout(git_tag)
            elif git_branch:
                self.logger.info(f"Checking out branch: {git_branch}")
                repo.git.checkout(git_branch)

        except Exception as exc:
            self.logger.error(f"Failed to clone git repository {git_url}: {exc}")
            return False

        return True

    def _extract_archive(self, rebuild: bool) -> bool:
        """
        Extract the archive found in Downloads directory, if necessary.
        """
        if self.archive.endswith(".tar.gz"):
            self.builds[self.target] = os.path.join(
                self.work_dir, self.target, f"{self.archive[:-len('.tar.gz')]}"
            )
        elif self.archive.endswith(".zip"):
            self.builds[self.target] = os.path.join(
                self.work_dir, self.target, f"{self.archive[:-len('.zip')]}"
            )
        elif self.archive.endswith(".tar.xz"):
            self.builds[self.target] = os.path.join(
                self.work_dir, self.target, f"{self.archive[:-len('.tar.xz')]}"
            )
        else:
            self.logger.error(
                f"Unexpected archive extension. Currently only supports .tar.gz and .zip!"
            )
            return False

        self.prior_build_exists = os.path.exists(self.builds[self.target])

        if self.prior_build_exists:
            if not rebuild:
                # Build directory already exists.  We're good.
                return True

            # Remove previous built, start over.
            self.logger.info(
                f"--rebuild: Removing previous {self.target} build directory:"
            )
            self.logger.info(f"   {self.builds[self.target]}")
            remove_tree(self.builds[self.target])
            self.prior_build_exists = False

        os.makedirs(os.path.join(self.work_dir, self.target), exist_ok=True)

        # Make our own copy of the extracted source so we don't dirty the original.
        self.logger.debug(f"Preparing {self.target} build directory:")
        self.logger.debug(f"   {self.builds[self.target]}")

        if self.archive.endswith(".tar.gz"):
            # Un-tar
            self.logger.info(
                f"Extracting tarball archive {self.archive} to {self.builds[self.target]} ..."
            )

            tar = tarfile.open(self.download_path, "r:gz")
            tar.extractall(os.path.join(self.work_dir, self.target))
            tar.close()
        elif self.archive.endswith(".zip"):
            # Un-zip
            self.logger.info(
                f"Extracting zip archive {self.archive} to {self.builds[self.target]} ..."
            )

            zip_ref = zipfile.ZipFile(self.download_path, "r")
            zip_ref.extractall(os.path.join(self.work_dir, self.target))
            zip_ref.close()
        elif self.archive.endswith(".tar.xz"):
            # Un-tar
            self.logger.info(
                f"Extracting tarball archive {self.archive} to {self.builds[self.target]} ..."
            )

            tar = tarfile.open(self.download_path, "r:xz")
            tar.extractall(os.path.join(self.work_dir, self.target))
            tar.close()

        if not os.path.isdir(self.builds[self.target]):
            self.logger.error(
                f"Archive {self.archive} did not extract the expected directory "
                f"{self.builds[self.target]}. Set archive_name_change in the recipe "
                "if the source directory has a different name."
            )
            return False

        return True

    def _run_script(self, target, name, script) -> bool:
        """
        Run a script in the current working directory.
        """
        # Create a build script.
        if platform.system() == "Windows":
            script_name = f"_{name}.bat"
            newline = "\r\n"
        else:
            script_name = f"_{name}.sh"
            newline = "\n"

        with open(os.path.join(os.getcwd(), script_name), "w", newline=newline) as fd:
            # Evaluate "".format() syntax in the build script
            script = script.format(**self.variables)

            # Write the build commands to a file
            build_lines = script.splitlines()
            for line in build_lines:
                line = line.strip()
                if platform.system() == "Windows" and line.endswith("\\"):
                    fd.write(line.rstrip("\\") + " ")
                else:
                    fd.write(line + "\n")

        if platform.system() != "Windows":
            st = os.stat(script_name)
            os.chmod(script_name, st.st_mode | stat.S_IEXEC)

        # Run the build script.
        process = subprocess.Popen(
            os.path.join(os.getcwd(), script_name),
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        with process.stdout:
            for line in iter(process.stdout.readline, b""):
                self.logger.debug(line.decode("utf-8", errors='replace').strip())
        process.wait()
        if process.returncode != 0:
            self.logger.warning(
                f"{nvc_str(self.name, self.version)} {target} build failed!"
            )
            self.logger.warning(f"Command:")
            for line in script.splitlines():
                self.logger.warning(line)
            self.logger.warning(f"Exit code: {process.returncode}")
            self.logger.error(f'"{name}" script failed for {target} build')
            return False

        return True

    def build(self, rebuild: bool = False) -> bool:
        """
        Patch source materials if not already patched.
        Then, for each architecture, run the build commands if the output files don't already exist.
        """
        if self.is_collection:
            self.logger.debug(
                f"Build completed for recipe collection {nvc_str(self.name, self.version)}"
            )
            return True

        os.makedirs(self.work_dir, exist_ok=True)

        # Determine if we're using a git repository, URI archive, or none
        if 'git' in self.source:
            # Clone git repository
            if not self._clone_git_repo(rebuild):
                self.logger.error(
                    f"Failed to clone git repository for {nvc_str(self.name, self.version)}"
                )
                return False
        elif 'none' in self.source and self.source['none']:
            # none: true - create empty directory, source obtained manually in build scripts
            if not self._create_none_build_dir(rebuild):
                self.logger.error(
                    f"Failed to create build directory for {nvc_str(self.name, self.version)}"
                )
                return False
        elif 'uri' in self.source:
            # Download and extract archive
            if not self._download_archive():
                self.logger.error(
                    f"Failed to download source archive for {nvc_str(self.name, self.version)}"
                )
                return False

            # Extract to the work_dir.
            if not self._extract_archive(rebuild):
                self.logger.error(
                    f"Failed to extract source archive for {nvc_str(self.name, self.version)}"
                )
                return False
        else:
            self.logger.error(
                f"Invalid source configuration for {nvc_str(self.name, self.version)}. "
                f"Must specify 'uri', 'git', or 'none'."
            )
            return False

        if not os.path.isdir(self.patch_dir):
            self.logger.debug(f"No patch directory found.")
        else:
            # Patches exists for this recipe.
            self.logger.debug(
                f"Patch directory found for {nvc_str(self.name, self.version)}."
            )
            if not os.path.exists(
                os.path.join(self.builds[self.target], "_mussles.patched")
            ):
                # Not yet patched. Apply patches.
                self.logger.info(
                    f"Applying patches to {nvc_str(self.name, self.version)} ({self.target}) build directory ..."
                )
                patchfiles = sorted(os.listdir(self.patch_dir))
                for patchfile in patchfiles:
                    if not (patchfile.endswith(".diff") or patchfile.endswith(".patch")):
                        self.logger.info(
                            f"Copying new file {patchfile} to {nvc_str(self.name, self.version)} ({self.target}) build directory ..."
                        )
                        shutil.copyfile(
                            os.path.join(self.patch_dir, patchfile),
                            os.path.join(self.builds[self.target], patchfile),
                        )

                for patchfile in patchfiles:
                    if patchfile.endswith(".diff") or patchfile.endswith(".patch"):
                        self.logger.info(f"Attempting to apply patch: {patchfile}")
                        pset = patch.fromfile(os.path.join(self.patch_dir, patchfile))
                        patched = pset.apply(1, root=self.builds[self.target])
                        if not patched:
                            self.logger.error(f"Patch failed!")
                            return False

                with open(
                    os.path.join(self.builds[self.target], "_mussles.patched"), "w"
                ) as patchmark:
                    patchmark.write("patched")

        build_scripts = self.platforms[self.platform][self.target]["build_script"]

        self.logger.info(
            f"Attempting to build {nvc_str(self.name, self.version)} for {self.target}"
        )

        self.variables["name"] = self.name
        self.variables["version"] = self.version
        self.variables["includes"] = os.path.join(self.install_dir, "include").replace("\\", "/")
        self.variables["libs"] = os.path.join(self.install_dir, "lib").replace("\\", "/")
        self.variables["install"] = os.path.join(self.install_dir).replace("\\", "/")
        self.variables["build"] = os.path.join(self.builds[self.target]).replace("\\", "/")
        self.variables["target"] = self.target

        for tool in self.toolchain:
            # Add each tool from the toolchain to the PATH environment variable.
            if self.toolchain[tool].tool_path != "":
                self.logger.debug(
                    f"Adding tool {tool} path {self.toolchain[tool].tool_path} to PATH"
                )
                os.environ["PATH"] = (
                    self.toolchain[tool].tool_path + os.pathsep + os.environ["PATH"]
                )

            # Collect tool variables for use in the build.
            platform_options = self.toolchain[tool].platforms.keys()
            matching_platform = pick_platform(platform.system(), platform_options)

            if "variables" in self.toolchain[tool].platforms[matching_platform]:
                # The following will allow us to format strings like "echo {tool.variable}"
                tool_vars = lambda: None
                for variable in self.toolchain[tool].platforms[matching_platform]["variables"]:
                    setattr(tool_vars, variable, self.toolchain[tool].platforms[matching_platform]["variables"][variable])
                self.variables[tool] = tool_vars

        cwd = os.getcwd()
        os.chdir(self.builds[self.target])

        if not self.prior_build_exists:
            # Run "configure" script, if exists.
            if "configure" in build_scripts.keys():
                if not self._run_script(
                    self.target, "configure", build_scripts["configure"]
                ):
                    self.logger.error(
                        f"{nvc_str(self.name, self.version)} {self.target} build failed."
                    )
                    os.chdir(cwd)
                    return False

        else:
            os.chdir(self.builds[self.target])

        # Run "make" script, if exists.
        if "make" in build_scripts.keys():
            if not self._run_script(self.target, "make", build_scripts["make"]):
                self.logger.error(
                    f"{nvc_str(self.name, self.version)} {self.target} build failed."
                )
                os.chdir(cwd)
                return False

        # Run "install" script, if exists.
        if "install" in build_scripts.keys():
            if not self._run_script(self.target, "install", build_scripts["install"]):
                self.logger.error(
                    f"{nvc_str(self.name, self.version)} {self.target} build failed."
                )
                os.chdir(cwd)
                return False

        self.logger.info(
            f"{nvc_str(self.name, self.version)} {self.target} build succeeded."
        )
        os.chdir(cwd)

        if not self._install():
            return False

        return True

    def _install(self):
        """
        Copy the headers and libs to an install directory.
        """
        os.makedirs(self.install_dir, exist_ok=True)

        self.logger.info(
            f"Copying {nvc_str(self.name, self.version)} install files to: {self.install_dir}."
        )

        if 'install_paths' not in self.platforms[self.platform][self.target]:
            self.logger.info(
                f"{nvc_str(self.name, self.version)} {self.target} nothing additional to install."
            )

        else:
            install_paths = self.platforms[self.platform][self.target]["install_paths"]

            for install_path in install_paths:

                for install_item in install_paths[install_path]:
                    item_installed = False
                    src_path = os.path.join(self.builds[self.target], install_item)

                    for src_filepath in glob.glob(src_path):
                        dst_path = os.path.join(
                            self.install_dir, install_path, os.path.basename(src_filepath)
                        )

                        # Remove prior installation, if exists.
                        if os.path.isdir(dst_path):
                            shutil.rmtree(dst_path)
                        elif os.path.isfile(dst_path):
                            os.remove(dst_path)

                        # Create the target install paths, if it doesn't already exist.
                        os.makedirs(os.path.split(dst_path)[0], exist_ok=True)

                        self.logger.debug(f"Copying: {src_filepath}")
                        self.logger.debug(f"     to: {dst_path}")

                        # Now copy the file or directory.
                        if os.path.isdir(src_filepath):
                            dir_util.copy_tree(src_filepath, dst_path)
                        else:
                            shutil.copyfile(src_filepath, dst_path)

                        item_installed = True

                    # Globbing only shows us files that actually exists.
                    # It's possible we didn't install anything at all.
                    # Verify that we installed at least one item.
                    if not item_installed:
                        self.logger.error(
                            f"Required target install files do not exist:  {src_path}"
                        )
                        return False

            self.logger.info(
                f"{nvc_str(self.name, self.version)} {self.target} install succeeded."
            )
        return True
