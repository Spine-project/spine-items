######################################################################################################################
# Copyright (C) 2017-2022 Spine project consortium
# Copyright Spine Items contributors
# This file is part of Spine Items.
# Spine Items is free software: you can redistribute it and/or modify it under the terms of the GNU Lesser General
# Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option)
# any later version. This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
# without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Lesser General
# Public License for more details. You should have received a copy of the GNU Lesser General Public License along with
# this program. If not, see <http://www.gnu.org/licenses/>.
######################################################################################################################

"""Utility functions for the Tool project item."""

from datetime import datetime
from enum import Enum
import glob
import json
import os.path
from pathlib import Path
import re
from typing import TypedDict
from typing_extensions import NotRequired
from spine_engine.logger_interface import LoggerInterface
from spine_engine.project_item.project_item_resource import ProjectItemResource
from spine_engine.utils.helpers import (
    AppSettings,
    custom_find_kernel_specs,
    resolve_current_python_interpreter,
    resolve_default_julia_executable,
    resolve_julia_project,
)


class ShellOptions(Enum):
    """Contains the Shell Options for Executable Tool types. The values here are stored into the json file."""

    DIRECT = ""
    CMD = "cmd.exe"
    POWERSHELL = "powershell.exe"
    BASH = "bash"


class OptionsDict(TypedDict):
    """Additional tool type specific options."""

    julia_sysimage: NotRequired[str]


def get_julia_path_and_project(exec_settings: dict) -> list[str] | None:
    """Returns path to Julia and --project=path/to/project in a list based on given execution settings.

    Args:
        exec_settings: Execution settings.

    Returns:
        E.g. ["path/to/julia", "--project=path/to/project/"] or None if kernel does not exist.
    """
    use_jupyter_console = exec_settings["use_jupyter_console"]
    if use_jupyter_console:
        kernel_name = exec_settings["kernel_spec_name"]
        resource_dir = custom_find_kernel_specs().get(kernel_name)
        if resource_dir is None:
            return None
        filepath = os.path.join(resource_dir, "kernel.json")
        with open(filepath, "r") as fh:
            try:
                kernel_spec = json.load(fh)
            except json.decoder.JSONDecodeError:
                return None
        julia = kernel_spec["argv"].pop(0)
        project_arg = next((arg for arg in kernel_spec["argv"] if arg.startswith("--project=")), None)
        project = "" if project_arg is None else project_arg.split("--project=")[1]
        retval = [julia]
        if project:
            retval.append(f"--project={project}")
        return retval
    julia = exec_settings.get("executable")
    if julia is None:
        raise RuntimeError("'executable' key missing from Julia execution settings")
    if julia == "":
        julia = resolve_default_julia_executable()
    project = exec_settings.get("project")
    if project is None:
        raise RuntimeError("'project' key missing from Julia execution settings")
    if project == "":
        retval = [julia]
    else:
        retval = [julia, f"--project={project}"]
    return retval


def flatten_file_path_duplicates(
    file_paths: dict[str, list[str]], logger: LoggerInterface, log_duplicates: bool = False
) -> dict[str, str | None]:
    """Flattens the extra duplicate dimension in file_paths."""
    flattened = {}
    for required_file, paths in file_paths.items():
        if paths is not None:
            pick = paths[0]
            if len(paths) > 1 and log_duplicates:
                logger.msg_warning.emit(f"Multiple input files satisfy {required_file}; using {pick}")
            flattened[required_file] = pick
        else:
            flattened[required_file] = None
    return flattened


def file_paths_from_resources(resources: list[ProjectItemResource]) -> list[str]:
    """
    Returns file paths from given resources.

    Args:
        resources: resources available

    Returns:
        a list of file paths, possibly including patterns
    """
    file_paths = []
    glob_chars = ("*", "?", "[")
    for resource in resources:
        if resource.hasfilepath:
            path = resource.path
            if any(char in path for char in glob_chars):
                file_paths += glob.glob(path)
            else:
                file_paths.append(path)
        elif resource.type_ == "file":
            file_paths.append(resource.label)
    return file_paths


def find_file(filename: str, resources: list[ProjectItemResource], one_file: bool = False) -> list[str] | None:
    """
    Returns all occurrences of full paths to given file name in resources available.

    Args:
        filename: Searched file name (no path)
        resources: list of resources available from upstream items
        one_file: If True, a list containing only the first found matching file is returned

    Returns:
        list: Full paths to file if found, None if not found
    """
    filename = os.path.normcase(filename)
    found_file_paths = []
    for file_path in file_paths_from_resources(resources):
        _, file_candidate = os.path.split(file_path)
        if os.path.normcase(file_candidate) == filename:
            found_file_paths.append(file_path)
            if one_file:
                break
    return found_file_paths if found_file_paths else None


def find_last_output_files(output_files: list[str], output_dir: str | Path) -> dict[str, str]:
    """
    Returns latest output files.

    Args:
        output_files: output file patterns from tool specification
        output_dir: path to the execution output directory

    Returns:
        a mapping from a file name pattern to the path of the most recent files in the results archive.
    """
    if not os.path.exists(output_dir):
        return {}
    recent_output_files = {}
    file_patterns = list(output_files)
    result = _find_last_output_dir(output_dir)
    if result is None:
        return {}
    full_archive_path = result[1]
    for pattern in list(file_patterns):
        full_path_pattern = os.path.join(full_archive_path, pattern)
        files_found = False
        for path in glob.glob(full_path_pattern):
            if os.path.exists(path):
                files_found = True
                file_list = recent_output_files.setdefault(pattern, [])
                file_list.append(os.path.normpath(path))
        if files_found:
            file_patterns.remove(pattern)
        if not file_patterns:
            return recent_output_files
    return recent_output_files


def _find_last_output_dir(output_dir: str | Path, depth: int = 0) -> tuple[datetime, Path] | None:
    """Searches for the latest output archive directory recursively.

    Args:
        output_dir:  path to the execution output directory
        depth: current recursion depth

    Returns:
        creation datetime and directory path or None if no archive was found
    """
    latest = None
    result_directory_pattern = re.compile(r"^\d\d\d\d-\d\d-\d\dT\d\d.\d\d.\d\d")
    for path in Path(output_dir).iterdir():
        if not path.is_dir() or path.name == "failed":
            continue
        if result_directory_pattern.match(path.name) is not None:
            time_stamp = datetime.fromisoformat(path.name.replace(".", ":"))
            if latest is None:
                latest = (time_stamp, path)
            elif latest[0] < time_stamp:
                latest = (time_stamp, path)
        elif depth < 1:
            subdir_latest = _find_last_output_dir(path, depth + 1)
            if latest is None:
                latest = subdir_latest
            elif subdir_latest is not None and latest[0] < subdir_latest[0]:
                latest = subdir_latest
    return latest


def is_pattern(file_name: str) -> bool:
    """Returns True if file_name is actually a file pattern."""
    return "*" in file_name or "?" in file_name


def make_dir_if_necessary(d: dict, directory: str | Path) -> bool:
    """Creates a directory if given dictionary contains any items.

    Args:
        d: Dictionary to check
        directory: Absolute path to directory that shall be created if necessary

    Returns:
        True if directory was created successfully or dictionary is empty,
        False if creating the directory failed.
    """
    if d:
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError:
            return False
    return True


def check_options(tooltype, current_options, logger, qsettings=None):
    """Returns the default options based on given tool type if options are
    missing. If some but not all options are available, fills in the missing
    key-value pairs with default values.

    Args:
        tooltype (str): Tool spec type
        current_options (dict): Options dict to check
        logger (LoggerInterface): For logging
        qsettings (QSettings): Toolbox settings

    Returns:
        dict: Original or modified dict depending on if required key-values are present
    """
    if tooltype == "python":
        defaults = default_python_execution_settings(qsettings)
    elif tooltype == "julia":
        defaults = default_julia_execution_settings(qsettings)
    elif tooltype == "executable":
        defaults = default_executable_execution_settings()
    else:
        logger.msg_error.emit(f"Default execution settings for {tooltype} do not exist")
        return {}
    if not current_options:
        return defaults
    # If key is missing, insert the key and the default value
    for key in defaults.keys():
        if key not in current_options.keys():
            current_options[key] = defaults[key]
    # Check python executable consistency
    # If default Python interpreter (in Settings->Tools) is not the current Python interpreter, selecting the
    # current Python interpreter in Tool properties and executing doesn't work as expected.
    if tooltype == "python":
        if current_options["executable"] == "" and defaults["executable"] != "":
            current_options["executable"] = resolve_current_python_interpreter()
    return current_options


def default_python_execution_settings(qsettings):
    """Returns default Python Tool execution settings."""
    d = dict()
    is_conda = qsettings.value("appSettings/pythonCondaKernel", defaultValue="0")
    use_jupyter_console = qsettings.value("appSettings/usePythonKernel", defaultValue="0") != "0"
    d["kernel_spec_name"] = qsettings.value("appSettings/pythonKernel", defaultValue="")
    d["env"] = "" if is_conda == "0" else "conda"
    d["use_jupyter_console"] = use_jupyter_console
    d["executable"] = qsettings.value("appSettings/pythonPath", defaultValue="")
    return d


def default_julia_execution_settings(qsettings):
    """Returns default Julia Tool execution settings."""
    d = dict()
    is_conda = qsettings.value("appSettings/juliaCondaKernel", defaultValue="0")
    use_jupyter_console = qsettings.value("appSettings/useJuliaKernel", defaultValue="0") != "0"
    d["kernel_spec_name"] = qsettings.value("appSettings/juliaKernel", defaultValue="")
    d["env"] = "" if is_conda == "0" else "conda"
    d["use_jupyter_console"] = use_jupyter_console
    d["executable"] = qsettings.value("appSettings/juliaPath", defaultValue="")
    d["project"] = qsettings.value("appSettings/juliaProjectPath", defaultValue="")
    return d


def default_executable_execution_settings():
    """Returns default Executable Tool execution settings."""
    d = dict()
    d["cmd"] = ""
    d["shell"] = ShellOptions.DIRECT.value
    return d
