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

"""Contains the Tool project item class."""

from __future__ import annotations
import os
from pathlib import Path
from typing import TYPE_CHECKING
from PySide6.QtCore import QItemSelection, Slot
from PySide6.QtGui import QAction
from spine_engine.config import TOOL_OUTPUT_DIR
from spine_engine.project_item.project_item_resource import CmdLineArg, LabelArg, make_cmd_line_arg
from spine_engine.utils.helpers import ExecutionDirection
from spine_engine.utils.serialization import deserialize_path
from spinetoolbox.helpers import SealCommand, open_url, same_path, select_directory_with_dialog
from spinetoolbox.mvcmodels.file_list_models import FileListModel
from spinetoolbox.project import SpineToolboxProject
from ..commands import UpdateCmdLineArgsCommand, UpdateText
from ..db_writer_item_base import DBWriterItemBase
from ..models import ToolCommandLineArgsModel
from .commands import (
    UpdateKillCompletedProcesses,
    UpdateLogProcessOutput,
    UpdateToolExecuteInWorkCommand,
    UpdateToolOptionsCommand,
)
from .executable_item import ExecutableItem
from .item_info import ItemInfo
from .output_resources import scan_for_resources
from .tool_specifications import ToolSpecification
from .utils import OptionsDict, find_file, flatten_file_path_duplicates
from .widgets.custom_menus import ToolSpecificationMenu
from .widgets.options_widgets import ExecutableOptionsWidget, JuliaOptionsWidget, PythonOptionsWidget

if TYPE_CHECKING:
    from spinetoolbox.ui_main import ToolboxUI

COMMAND_ID_UPDATE_RESULT_DIR = UpdateText.generate_unique_id()
COMMAND_ID_UPDATE_GROUP_ID = UpdateText.generate_unique_id()
COMMAND_ID_UPDATE_ROOT_DIR = UpdateText.generate_unique_id()


class Tool(DBWriterItemBase):
    def __init__(
        self,
        name: str,
        description: str,
        x: float,
        y: float,
        toolbox: ToolboxUI,
        project: SpineToolboxProject,
        *,
        specification_name: str = "",
        execute_in_work: bool = True,
        cmd_line_args: list[CmdLineArg] | None = None,
        options: OptionsDict | None = None,
        kill_completed_processes: bool = False,
        log_process_output: bool = False,
        group_id: str | None = None,
        root_dir: str = "",
        output_dir: str = "",
    ):
        """
        Args:
            name: Object name
            description: Object description
            x: Initial X coordinate of item icon
            y: Initial Y coordinate of item icon
            toolbox: QMainWindow instance
            project: The project this item belongs to
            specification_name: Name of this Tool's Tool specification
            execute_in_work: Execute associated Tool specification in work (True) or source directory (False)
            cmd_line_args: Tool command line arguments
            options: Tool type specific options
            kill_completed_processes: Whether to kill completed persistent processes
            log_process_output: Whether to log process output to a file
            group_id: Execution group id
            root_dir: Root directory for the Tool Spec's program
            output_dir: Output directory if not the default one.
        """
        super().__init__(name, description, x, y, project)
        self._toolbox = toolbox
        self._models = self._toolbox.execution_models
        self.execute_in_work = execute_in_work
        if cmd_line_args is None:
            cmd_line_args = []
        self.cmd_line_args = cmd_line_args
        self._cmdline_args_model = ToolCommandLineArgsModel(self)
        self._specification = self._project.get_specification(specification_name)
        if specification_name and not self._specification:
            self._logger.msg_error.emit(
                f"Tool <b>{self.name}</b> should have a Tool specification "
                f"<b>{specification_name}</b> but it was not found"
            )
        self._group_id = group_id
        self._root_directory = deserialize_path(root_dir, self._project.project_dir)
        self._cmdline_args_model.args_updated.connect(self._push_update_cmd_line_args_command)
        self._populate_cmdline_args_model()
        self._input_file_model = FileListModel(header_label="Available resources", draggable=True)
        self._specification_menu = None
        self._options = options if options is not None else {}
        self._output_dir = output_dir
        self._kill_completed_processes = kill_completed_processes
        self._log_process_output = log_process_output
        self._resources_from_upstream = []
        self._resources_from_downstream = []
        self._available_resources = []
        self._req_file_paths = set()
        self._input_files_not_found = None
        self.models.path_entry_removed.connect(self._on_path_entry_removed)

    @property
    def group_id(self):
        return self._group_id

    @property
    def root_dir(self):
        return self._root_directory

    @property
    def models(self):
        return self._models

    @property
    def options(self):
        return self._options

    @property
    def executable_class(self):
        return ExecutableItem

    @property
    def default_output_dir(self):
        return os.path.join(self.data_dir, TOOL_OUTPUT_DIR)

    def set_up(self):
        execute_in_work = self.execute_in_work
        super().set_up()
        self.do_update_execution_mode(execute_in_work)

    def setup_specification_icon(self, spec_icon_path):
        """Adds a specification icon as the child of this item's icon."""
        if not self._specification:
            return
        icon = self.get_icon()
        icon.add_specification_icon(spec_icon_path)

    def update_specification_icon(self):
        """Updates the spec icon when a Tool is selected or when the specification is changed."""
        icon = self.get_icon()
        if icon.spec_item is not None:
            icon.remove_specification_icon()
        spec_icon = ItemInfo.specification_icon(self.specification())
        self.setup_specification_icon(spec_icon)

    def resolve_output_dir(self) -> str:
        return self._output_dir if self._output_dir else self.default_output_dir

    def make_options_widget(self):
        """Returns a widget to specify extra options for this tool depending on specification type.
        It is embedded in the ui in ``self._update_tool_ui()``.

        Returns:
            OptionsWidget: Options widget or None
        """
        constructors = {
            "julia": JuliaOptionsWidget,
            "python": PythonOptionsWidget,
            "executable": ExecutableOptionsWidget,
        }
        tooltype = self.specification().tooltype
        constructor = constructors.get(tooltype)
        if not constructor:
            return None
        if tooltype not in self._properties_ui.options_widgets:
            self._properties_ui.options_widgets[tooltype] = constructor(self.models)
        self._properties_ui.options_widgets[tooltype].tool = self
        self._properties_ui.options_widgets[tooltype].do_update_options_widget(self._options)
        return self._properties_ui.options_widgets[tooltype]

    @staticmethod
    def item_type():
        """See base class."""
        return ItemInfo.item_type()

    def make_signal_handler_dict(self):
        """Returns a dictionary of all shared signals and their handlers.
        This is to enable simpler connecting and disconnecting."""
        s = super().make_signal_handler_dict()
        s[self._properties_ui.toolButton_tool_specification.clicked] = self.show_specification_window
        s[self._properties_ui.pushButton_tool_results.clicked] = self._open_results_directory
        s[self._properties_ui.comboBox_tool.textActivated] = self.update_specification
        s[self._properties_ui.radioButton_execute_in_work.toggled] = self.update_execution_mode
        s[self._properties_ui.toolButton_add_file_path_arg.clicked] = self._add_selected_file_path_args
        s[self._properties_ui.toolButton_remove_arg.clicked] = self._remove_arg
        s[self._properties_ui.treeView_input_files.selectionModel().selectionChanged] = (
            self._update_add_args_button_enabled
        )
        s[self._properties_ui.treeView_cmdline_args.selectionModel().selectionChanged] = (
            self._update_remove_args_button_enabled
        )
        s[self._properties_ui.lineEdit_group_id.textChanged] = self._update_group_id
        s[self._properties_ui.lineEdit_group_id.editingFinished] = self._finish_updating_group_id
        s[self._properties_ui.lineEdit_root_directory.textChanged] = self._update_root_directory
        s[self._properties_ui.lineEdit_root_directory.editingFinished] = self._finish_updating_root_directory
        s[self._properties_ui.toolButton_browse_root_directory.clicked] = self._browse_root_directory
        s[self._properties_ui.lineEdit_result_directory.textChanged] = self._update_result_directory
        s[self._properties_ui.lineEdit_result_directory.editingFinished] = self._finish_updating_result_directory
        s[self._properties_ui.toolButton_browse_result_directory.clicked] = self._browse_result_directory
        s[self._properties_ui.kill_consoles_check_box.clicked] = self._set_kill_completed_processes
        s[self._properties_ui.log_process_output_check_box.clicked] = self._set_log_process_output
        return s

    @Slot(str)
    def _update_group_id(self, text: str) -> None:
        if text == self._group_id or (not text and self._group_id is None):
            return
        command_text = f"change group identifier of {self.name}"
        self._toolbox.undo_stack.push(
            UpdateText(
                self.name,
                text,
                self._group_id if self._group_id else "",
                command_text,
                COMMAND_ID_UPDATE_GROUP_ID,
                self.do_set_group_id.__name__,
                self._project,
            )
        )

    @Slot()
    def _finish_updating_group_id(self) -> None:
        """Pushes a command to update group id whenever the user edits the line edit."""
        self._toolbox.undo_stack.push(SealCommand(COMMAND_ID_UPDATE_GROUP_ID))

    def do_set_group_id(self, group_id: str) -> None:
        """Sets group id."""
        self._group_id = group_id if group_id else None
        if self._active:
            self._properties_ui.lineEdit_group_id.setText(group_id)

    @Slot(QItemSelection, QItemSelection)
    def _update_add_args_button_enabled(self, _selected, _deselected):
        self._do_update_add_args_button_enabled()

    def _do_update_add_args_button_enabled(self):
        enabled = self._properties_ui.treeView_input_files.selectionModel().hasSelection()
        self._properties_ui.toolButton_add_file_path_arg.setEnabled(enabled)

    @Slot(QItemSelection, QItemSelection)
    def _update_remove_args_button_enabled(self, _selected, _deselected):
        self._do_update_remove_args_button_enabled()

    def _do_update_remove_args_button_enabled(self):
        enabled = self._properties_ui.treeView_cmdline_args.selectionModel().hasSelection()
        self._properties_ui.toolButton_remove_arg.setEnabled(enabled)

    def _update_kill_consoles_check_box_enabled(self):
        """Updates the enabled state of 'Kill consoles after execution' check box."""
        enabled = self._specification is None or self._specification.tooltype in ("python", "julia")
        self._properties_ui.kill_consoles_check_box.setEnabled(enabled)

    def restore_selections(self):
        """Restore selections into shared widgets when this project item is selected."""
        self._properties_ui.treeView_input_files.setModel(self._input_file_model)
        self._properties_ui.treeView_cmdline_args.setModel(self._cmdline_args_model)
        self._properties_ui.treeView_cmdline_args.expandAll()
        self.update_execute_in_work_button()
        self._update_tool_ui()
        self._do_update_add_args_button_enabled()
        self._do_update_remove_args_button_enabled()
        self._properties_ui.lineEdit_group_id.setText(self._group_id)
        self._properties_ui.lineEdit_root_directory.setText(self._root_directory)
        self._properties_ui.lineEdit_result_directory.setPlaceholderText(self.default_output_dir)
        self._update_result_directory_line_edit()

    @Slot(bool)
    def _browse_root_directory(self, _=False):
        """Calls static method that shows a file browser for selecting a Tool spec main program file root directory."""
        select_directory_with_dialog(
            self._toolbox,
            "Select root directory",
            self._properties_ui.lineEdit_root_directory,
            self._project.project_dir,
        )

    @Slot(str)
    def _update_root_directory(self, new_dir: str) -> None:
        if same_path(new_dir, self._root_directory):
            return
        command_text = f"change root directory of {self.name}"
        self._toolbox.undo_stack.push(
            UpdateText(
                self.name,
                new_dir,
                self._root_directory,
                command_text,
                COMMAND_ID_UPDATE_ROOT_DIR,
                self.do_set_root_directory.__name__,
                self._project,
            )
        )

    @Slot()
    def _finish_updating_root_directory(self):
        """Seals any related update commands on the undo stack."""
        self._toolbox.undo_stack.push(SealCommand(COMMAND_ID_UPDATE_ROOT_DIR))

    def do_set_root_directory(self, root_dir: str) -> None:
        """Sets root directory."""
        self._root_directory = root_dir
        if self._active:
            self._properties_ui.lineEdit_root_directory.setText(root_dir)

    @Slot(bool)
    def _browse_result_directory(self, _=False):
        """Calls static method that shows a file browser for selecting a result directory."""
        select_directory_with_dialog(
            self._toolbox,
            "Select result directory",
            self._properties_ui.lineEdit_result_directory,
            self._project.project_dir,
        )
        self._finish_updating_result_directory()

    @Slot(str)
    def _update_result_directory(self, new_path: str) -> None:
        if same_path(self._output_dir, new_path):
            return
        command_text = f"change result directory of {self.name}"
        self._toolbox.undo_stack.push(
            UpdateText(
                self.name,
                new_path,
                self._output_dir,
                command_text,
                COMMAND_ID_UPDATE_RESULT_DIR,
                self.do_set_result_directory.__name__,
                self._project,
            )
        )

    @Slot()
    def _finish_updating_result_directory(self):
        """Seals any update commands on the undo stack."""
        self._toolbox.undo_stack.push(SealCommand(COMMAND_ID_UPDATE_RESULT_DIR))

    def do_set_result_directory(self, result_dir):
        """Sets results directory."""
        self._output_dir = result_dir
        if self._active:
            self._update_result_directory_line_edit()

    def _update_result_directory_line_edit(self) -> None:
        self._properties_ui.lineEdit_result_directory.setText(self._output_dir)
        self._properties_ui.lineEdit_result_directory.setToolTip(self.resolve_output_dir())

    @Slot(bool)
    def show_specification_window(self, _=True):
        """Opens the settings window."""
        self._toolbox.show_specification_form(self.item_type(), self.specification(), self)

    @Slot(bool)
    def update_execution_mode(self, checked):
        """Pushes a new UpdateToolExecuteInWorkCommand to the toolbox stack."""
        self._toolbox.undo_stack.push(UpdateToolExecuteInWorkCommand(self.name, checked, self._project))

    def do_update_execution_mode(self, execute_in_work):
        """Updates execute_in_work setting."""
        if self.execute_in_work == execute_in_work:
            return
        self.execute_in_work = execute_in_work
        self.update_execute_in_work_button()

    def update_execute_in_work_button(self):
        """Sets execute in work radio button check state according to
        execute_in_work instance variable."""
        if not self._active:
            return
        self._properties_ui.radioButton_execute_in_work.blockSignals(True)
        self._properties_ui.radioButton_execute_in_source.blockSignals(True)
        if self.execute_in_work:
            self._properties_ui.radioButton_execute_in_work.setChecked(True)
        else:
            self._properties_ui.radioButton_execute_in_source.setChecked(True)
        self._properties_ui.radioButton_execute_in_work.blockSignals(False)
        self._properties_ui.radioButton_execute_in_source.blockSignals(False)

    @Slot(str)
    def update_specification(self, text):
        """Update Tool specification according to selection in the specification comboBox.

        Args:
            text (str): Tool specification name in the comboBox
        """
        spec = self._project.get_specification(text)
        self._options = {}
        self.set_specification(spec)

    @Slot(bool)
    def _remove_arg(self, _=False):
        removed_rows = [index.row() for index in self._properties_ui.treeView_cmdline_args.selectedIndexes()]
        cmd_line_args = [arg for row, arg in enumerate(self.cmd_line_args) if row not in removed_rows]
        self._push_update_cmd_line_args_command(cmd_line_args)

    @Slot(bool)
    def _add_selected_file_path_args(self, _=False):
        new_args = [LabelArg(index.data()) for index in self._properties_ui.treeView_input_files.selectedIndexes()]
        self._push_update_cmd_line_args_command(self.cmd_line_args + new_args)

    @Slot(list)
    def _push_update_cmd_line_args_command(self, cmd_line_args):
        if self.cmd_line_args == cmd_line_args:
            return
        self._toolbox.undo_stack.push(UpdateCmdLineArgsCommand(self.name, cmd_line_args, self._project))

    def update_cmd_line_args(self, cmd_line_args):
        """Updates instance cmd line args list and sets the list as text to the line edit widget.

        Args:
            cmd_line_args (list): Tool cmd line args
        """
        self.cmd_line_args = cmd_line_args
        self._populate_cmdline_args_model()
        self._check_notifications()

    def _populate_cmdline_args_model(self):
        spec_args = [CmdLineArg(arg) for arg in self._specification.cmdline_args] if self._specification else []
        tool_args = self.cmd_line_args
        self._cmdline_args_model.reset_model(spec_args, tool_args)
        if self._active:
            self._properties_ui.treeView_cmdline_args.setFocus()

    def undo_specification(self):
        if self._specification is None:
            return None
        undo_spec = self._specification.clone()
        return undo_spec

    def do_set_specification(self, specification):
        """see base class"""
        if not super().do_set_specification(specification):
            return False
        self._populate_cmdline_args_model()
        if self._active:
            self._update_tool_ui()
        self._resources_to_successors_changed()
        self._check_notifications()
        self.update_specification_icon()
        return True

    def update_options(self, options=None, remove_keys=None):
        """Pushes a new UpdateToolOptionsCommand to the toolbox undo stack."""
        if options is None:
            options = {}
        if remove_keys is None:
            remove_keys = []
        self._toolbox.undo_stack.push(
            UpdateToolOptionsCommand(
                self.name,
                options,
                self._options,
                self._project,
                remove_keys,
            )
        )

    def do_set_options(self, options):
        """Sets options for this tool.

        Args:
            options (dict): The new options dictionary, must include *ALL* the options, not only changed ones.
        """
        self._options = options
        if self._active:
            _ = self.make_options_widget()
            self._check_notifications()

    def do_set_executable_tool_command(self, cmd):
        self._options["cmd"] = cmd
        if self._active:
            _ = self.make_options_widget()

    @Slot(str, str)
    def _on_path_entry_removed(self, removed_item_type, p):
        """Sets the default option selected when a Python interpreter, a Julia executable, or
        a Julia project is removed (in Settings->Tools) from the model."""
        if self.specification() is None:
            return
        mapping = {
            "python_interpreter": ("python", "executable"),
            "julia_executable": ("julia", "executable"),
            "julia_project": ("julia", "project"),
        }
        tooltype, option_name = mapping[removed_item_type]
        if self.specification().tooltype != tooltype:
            return
        current = self.options.get(option_name)
        if current and same_path(current, p):
            self.update_options({option_name: ""})

    @Slot(bool)
    def _set_kill_completed_processes(self, kill_completed_processes):
        """Pushes a UpdateKillCompletedProcesses to the undo stack

        Args:
            kill_completed_processes (bool): whether to kill completed persistent processes after execution
        """
        self._toolbox.undo_stack.push(UpdateKillCompletedProcesses(self.name, kill_completed_processes, self._project))

    def do_update_kill_completed_processes(self, kill_completed_processes):
        """Updates the kill_completed_processes flag.

        Args:
            kill_completed_processes (bool): whether to kill completed persistent processes after execution
        """
        self._kill_completed_processes = kill_completed_processes
        if self._active:
            self._properties_ui.kill_consoles_check_box.setChecked(kill_completed_processes)

    @Slot(bool)
    def _set_log_process_output(self, log_process_output):
        """Pushes a UpdateLogProcessOutput to the undo stack

        Args:
            log_process_output (bool): whether to kill completed persistent processes after execution
        """
        self._toolbox.undo_stack.push(UpdateLogProcessOutput(self.name, log_process_output, self._project))

    def do_update_log_process_output(self, log_process_output):
        """Updates the log_process_output flag.

        Args:
            log_process_output (bool): whether to kill completed persistent processes after execution
        """
        self._log_process_output = log_process_output
        if self._active:
            self._properties_ui.log_process_output_check_box.setChecked(log_process_output)

    def _update_tool_ui(self):
        """Updates Tool properties UI."""
        options_widget = self._properties_ui.horizontalLayout_options.takeAt(0)
        if options_widget:
            options_widget.widget().hide()
        if not self.specification():
            self._properties_ui.comboBox_tool.setCurrentIndex(-1)
            self.do_update_execution_mode(True)
            self._properties_ui.toolButton_tool_specification.setMenu(None)
            return
        self._properties_ui.comboBox_tool.setCurrentText(self.specification().name)
        self._update_specification_menu()
        self._properties_ui.toolButton_tool_specification.setMenu(self._specification_menu)
        options_widget = self.make_options_widget()
        if options_widget:
            self._properties_ui.horizontalLayout_options.addWidget(options_widget)
            options_widget.show()
        self._properties_ui.kill_consoles_check_box.setChecked(self._kill_completed_processes)
        self._update_kill_consoles_check_box_enabled()
        self._properties_ui.log_process_output_check_box.setChecked(self._log_process_output)

    def _update_specification_menu(self):
        spec_model_index = self._toolbox.specification_model.specification_index(self.specification().name)
        self._specification_menu = ToolSpecificationMenu(self._toolbox, spec_model_index, self)
        self._specification_menu.setTitle("Specification...")

    @Slot(bool)
    def _open_results_directory(self, _):
        """Open output directory in file browser."""
        output_dir = self.resolve_output_dir()
        if not os.path.exists(output_dir):
            self._logger.msg_warning.emit(f"Tool <b>{self.name}</b> has no results. Execute the item to generate them.")
            return
        url = "file:///" + output_dir
        # noinspection PyTypeChecker, PyCallByClass, PyArgumentList
        res = open_url(url)
        if not res:
            self._logger.msg_error.emit(f"Failed to open directory: {output_dir}")

    def specification(self) -> ToolSpecification | None:
        """Returns Tool specification."""
        return self._specification

    def resources_for_direct_successors(self):
        """See base class"""
        return scan_for_resources(self, self.specification(), self.resolve_output_dir())

    def _find_input_files(self, resources):
        """Iterates files in required input files model and looks for them in the given resources.

        Args:
            resources (list): resources available

        Returns:
            Dictionary mapping required files to path where they are found, or to None if not found
        """
        if not self.specification():
            return {}
        file_paths = {}
        for req_file_path in self.specification().inputfiles:
            # Just get the filename if there is a path attached to the file
            _, filename = os.path.split(req_file_path)
            if not filename:
                # It's a directory
                continue
            file_paths[req_file_path] = find_file(filename, resources, one_file=True)
        return file_paths

    def _check_notifications(self):
        """See base class."""
        self.clear_notifications()
        self._check_write_index()
        if not self.specification():
            self.add_notification("This Tool does not have a specification. Set it in the Tool Properties Panel.")
        elif self.specification().includes and not self.specification().path:
            n = self.specification().name
            self.add_notification(
                f"Tool specification <b>{n}</b> path does not exist. Fix this in Tool specification editor."
            )
        resources = self._resources_from_upstream + self._resources_from_downstream
        resources_changed = resources != self._available_resources
        required_files = set()
        req_files_changed = False
        if self.specification():
            required_files = self.specification().inputfiles
            req_files_changed = required_files != self._req_file_paths
            # No need to perform slow check for if all the file requirements are/aren't still satisfied
            # if no changes have been made to the Tool's requirements or available resources
            if required_files and (req_files_changed or resources_changed):
                file_paths = self._find_input_files(resources)
                file_paths = flatten_file_path_duplicates(file_paths, self._logger)
                self._input_files_not_found = [k for k, v in file_paths.items() if v is None]
            elif not required_files:
                self._input_files_not_found = []
            # Check that main program file exists. If not, log a message with an anchor to find it
            if len(self.specification().includes) > 0:
                filename = self.specification().includes[0]
                full_path = os.path.join(self.specification().path, filename)
                if not os.path.isfile(full_path):
                    self.add_notification(
                        f"Tool spec <b>{self.specification().name}</b> won't work because "
                        f"main program file <b>{full_path}</b> doesn't exist."
                    )
            if self.specification().tooltype == "python":
                if self.options.get("use_jupyter_console") and self.options.get("kernel_spec_name") is not None:
                    kernel_index = self.models.find_python_kernel_index(self.options["kernel_spec_name"])
                    if not kernel_index.isValid():
                        self.add_notification(
                            f"Python kernel {self.options['kernel_spec_name']} does not "
                            f"exist. Install the kernel or select another one in Tool Properties."
                        )
                if not self.options.get("use_jupyter_console") and self.options.get("executable") is not None:
                    exec_index = self.models.find_python_interpreter_index(self.options["executable"])
                    if self.options["executable"] != "" and (
                        not exec_index.isValid() or not Path(self.options["executable"]).is_file()
                    ):
                        self.add_notification(
                            f"Python interpreter {self.options['executable']} does not "
                            f"exist. Please install it or select another one in Tool Properties."
                        )
            elif self.specification().tooltype == "julia":
                if self.options.get("use_jupyter_console") and self.options.get("kernel_spec_name") is not None:
                    kernel_index = self.models.find_julia_kernel_index(self.options["kernel_spec_name"])
                    if not kernel_index.isValid():
                        self.add_notification(
                            f"Julia kernel {self.options['kernel_spec_name']} does not "
                            f"exist. Please check execution settings in Tool Properties."
                        )
                if not self.options.get("use_jupyter_console") and self.options.get("executable") is not None:
                    exec_index = self.models.find_julia_executable_index(self.options["executable"])
                    if self.options["executable"] != "" and (
                        not exec_index.isValid() or not Path(self.options["executable"]).is_file()
                    ):
                        self.add_notification(
                            f"Julia executable {self.options['executable']} does not "
                            f"exist. Please install it or select another one in Tool Properties."
                        )
                if (
                    not self.options.get("use_jupyter_console")
                    and self.options.get("project") is not None
                    and self.options.get("project") != ""
                ):
                    exec_index = self.models.find_julia_project_index(self.options["project"])
                    if not exec_index.isValid():
                        self.add_notification(
                            f"Julia project {self.options['project']} does not "
                            f"exist. Make the project or select another one in Tool Properties."
                        )
        if self._input_files_not_found:
            self.add_notification(
                f"File(s) {', '.join(self._input_files_not_found)} needed to execute this Tool are not provided"
                f"by any input item. Connect items that provide the required files to this Tool."
            )
        if resources_changed or req_files_changed:
            # Only check for duplicate files in available resources when the resources have changed
            if resources_changed:
                self._available_resources = resources
                duplicates = self._input_file_model.duplicate_paths()
                if duplicates:
                    self.add_notification(f"Duplicate input files:<br>{'<br>'.join(duplicates)}")
            if req_files_changed:
                self._req_file_paths = required_files
        missing_args = ", ".join(arg.arg for arg in self.cmd_line_args if isinstance(arg, LabelArg) and arg.missing)
        if missing_args:
            self.add_notification(
                f"The following command line argument(s) don't match any available resources: {missing_args}"
            )

    def handle_execution_successful(self, execution_direction):
        """See base class."""
        super().handle_execution_successful(execution_direction)
        if execution_direction != ExecutionDirection.FORWARD:
            return
        self._resources_to_successors_changed()

    def upstream_resources_updated(self, resources):
        """See base class."""
        self._resources_from_upstream = resources
        self._update_files_and_cmd_line_args()

    def replace_resources_from_upstream(self, old, new):
        """See base class."""
        self._replace_resources(old, new, self._resources_from_upstream)

    def downstream_resources_updated(self, resources):
        """See base class."""
        self._resources_from_downstream = resources
        self._update_files_and_cmd_line_args()

    def replace_resources_from_downstream(self, old, new):
        """See base class."""
        self._replace_resources(old, new, self._resources_from_downstream)

    def _replace_resources(self, old_resources, new_resources, resource_list):
        """Replaces resources.

        Modifies ``resource_list`` in-place!

        Args:
            old_resources (list of ProjectItemResource): old resources
            new_resources (list of ProjectItemResource): new resources
            resource_list (list of ProjectItemResource): current downstream or upstream resources
        """
        for old, new in zip(old_resources, new_resources):
            for i, resource in enumerate(resource_list):
                if resource == old:
                    resource_list[i] = new
                    break
            for i, arg in enumerate(self.cmd_line_args):
                if arg.arg == old.label:
                    self.cmd_line_args[i] = LabelArg(new.label)
        self._input_file_model.update(self._resources_from_upstream + self._resources_from_downstream)
        self.update_cmd_line_args(self.cmd_line_args)

    def _update_files_and_cmd_line_args(self):
        """Updates the file model and command line arguments."""
        resources = self._resources_from_upstream + self._resources_from_downstream
        self._input_file_model.update(resources)
        update_args = []
        resource_labels = {resource.label for resource in resources}
        for arg in self.cmd_line_args:
            if arg.arg in resource_labels:
                arg.missing = False
            elif isinstance(arg, LabelArg):
                # Arg may refer to legacy Data connection resource labels that weren't prefixed by <project> or <data>
                legacy_arg_converted = False
                for label in resource_labels:
                    if label.startswith("<") and label.endswith(arg.arg):
                        legacy_arg_converted = True
                        arg.arg = label
                        break
                if not legacy_arg_converted:
                    arg.missing = True
            update_args.append(arg)
        self.update_cmd_line_args(update_args)

    def item_dict(self):
        """Returns a dictionary corresponding to this item."""
        d = super().item_dict()
        if not self.specification():
            d["specification"] = ""
        else:
            d["specification"] = self.specification().name
        d["execute_in_work"] = self.execute_in_work
        d["cmd_line_args"] = [arg.to_dict() for arg in self.cmd_line_args]
        if self._options:
            d["options"] = self._options
        d["kill_completed_processes"] = self._kill_completed_processes
        d["log_process_output"] = self._log_process_output
        if self._group_id:
            d["group_id"] = self._group_id
        if self._root_directory:
            d["root_directory"] = self._project.serialize_path(self._root_directory)
        if self._output_dir and not same_path(self._output_dir, self.default_output_dir):
            d["output_directory"] = self._project.serialize_path(self._output_dir)
        return d

    @staticmethod
    def item_dict_local_entries():
        """See base class."""
        return [("root_directory",), ("options",), ("output_directory",)]

    @staticmethod
    def from_dict(name, item_dict, toolbox, project):
        """See base class."""
        description, x, y = DBWriterItemBase.parse_item_dict(item_dict)
        specification_name = item_dict.get("specification", "")
        execute_in_work = item_dict.get("execute_in_work", True)
        cmd_line_args = item_dict.get("cmd_line_args", [])
        cmd_line_args = [make_cmd_line_arg(arg) for arg in cmd_line_args]
        options = item_dict.get("options", {})
        if "output_directory" in options:
            # legacy
            output_dir = deserialize_path(options.pop("output_directory", ""), project.project_dir)
        else:
            output_dir = deserialize_path(item_dict.get("output_directory", ""), project.project_dir)
        kill_completed_processes = item_dict.get("kill_completed_processes", False)
        log_process_output = item_dict.get("log_process_output", False)
        group_id = item_dict.get("group_id")
        root_dir = item_dict.get("root_directory", "")
        return Tool(
            name,
            description,
            x,
            y,
            toolbox,
            project,
            specification_name=specification_name,
            execute_in_work=execute_in_work,
            cmd_line_args=cmd_line_args,
            options=options,
            kill_completed_processes=kill_completed_processes,
            log_process_output=log_process_output,
            group_id=group_id,
            root_dir=root_dir,
            output_dir=output_dir,
        )

    def rename(self, new_name, rename_data_dir_message):
        """See base class."""
        if not super().rename(new_name, rename_data_dir_message):
            return False
        if self._active:
            self._update_result_directory_line_edit()
        return True

    def notify_destination(self, source_item):
        """See base class."""
        if source_item.item_type() == "Data Store":
            self._logger.msg.emit(
                f"Link established. Data Store <b>{source_item.name}</b> url will "
                f"be passed to Tool <b>{self.name}</b> when executing."
            )
        elif source_item.item_type() == "Data Connection":
            self._logger.msg.emit(
                f"Link established. Tool <b>{self.name}</b> will look for input "
                f"files from <b>{source_item.name}</b>'s references and data directory."
            )
        elif source_item.item_type() == "Exporter":
            self._logger.msg.emit(
                f"Link established. The file exported by <b>{source_item.name}</b> are now "
                f"available in <b>{self.name}</b>."
            )
        elif source_item.item_type() in ["Data Transformer", "Tool"]:
            self._logger.msg.emit("Link established")
        else:
            super().notify_destination(source_item)

    def actions(self):
        # pylint: disable=attribute-defined-outside-init
        if self.specification() is not None:
            if self._specification_menu is None:
                self._update_specification_menu()
            self._actions = [self._specification_menu.menuAction()]
        else:
            action = QAction("New specification")
            action.triggered.connect(self.show_specification_window)
            self._actions = [action]
        self._actions.append(QAction("Open results directory"))
        self._actions[-1].triggered.connect(self._open_results_directory)
        return self._actions

    @staticmethod
    def upgrade_v1_to_v2(item_name, item_dict):
        """Upgrades item's dictionary from v1 to v2.

        Changes:
        - 'tool' key is renamed to 'specification'

        Args:
            item_name (str): item's name
            item_dict (dict): Version 1 item dictionary

        Returns:
            dict: Version 2 Tool dictionary
        """
        item_dict["specification"] = item_dict.pop("tool", "")
        return item_dict
