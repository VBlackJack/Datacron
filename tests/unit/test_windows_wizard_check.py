# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""The interactive installer check, driven against a wizard made of plain objects.

The real run needs a disposable Windows machine. What can be held here is that
the driver presses its way to the end, stops on a refusal instead of passing,
and never starts on a computer that did not opt in.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import pytest

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_VALIDATOR: Final[Path] = _REPO_ROOT / "scripts" / "verify_windows_install.py"
_WORKFLOW: Final[Path] = _REPO_ROOT / ".github" / "workflows" / "runtime-validation.yml"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_windows_wizard", _VALIDATOR)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _FakeSetup:
    """Pages of texts and buttons; ``refusing`` pages answer Next with a box."""

    def __init__(self, module: ModuleType, *, refusing: tuple[int, ...] = ()) -> None:
        self.control = module.Control
        self.pages = [("Folders", "Next"), ("Ready", "Install"), ("Done", "Finish")]
        self.refusing = set(refusing)
        self.index = 0
        self.boxed = False
        self.running = True
        self.stuck = False
        self.field = "C:\\notes"

    def top_windows(self) -> list[tuple[Any, int]]:
        windows = [(self.control(1, "TWizardForm", "Setup"), 7)] if self.running else []
        if self.boxed:
            windows.append((self.control(2, "#32770", "Setup"), 7))
        return windows

    def children(self, handle: int) -> list[Any]:
        if handle == 2:
            return [self.control(20, "Static", "You must enter a full path")]
        title, button = self.pages[self.index]
        return [
            self.control(10, "TNewStaticText", title),
            self.control(11, "TNewEdit", self.field),
            self.control(12, "TNewButton", f"&{button}"),
        ]

    def click(self, control: Any) -> None:
        if self.stuck:
            return
        if self.index in self.refusing or (self.index == 0 and not self.field):
            self.boxed = True
        elif self.index == len(self.pages) - 1:
            self.running = False
        else:
            self.index += 1

    def set_text(self, control: Any, value: str) -> None:
        self.field = value

    def is_checked(self, control: Any) -> bool:
        return False

    def choose_option(self, control: Any, index: int) -> None:
        raise AssertionError("no option list on these pages")


def _wizard(module: ModuleType, setup: _FakeSetup) -> Any:
    wizard = module.Wizard(setup, lambda: setup.running, timeout=2, step=0.2, poll=0.01)
    wizard.open()
    return wizard


def test_the_driver_presses_next_install_and_finish() -> None:
    module = _module()
    setup = _FakeSetup(module)

    wizard = _wizard(module, setup)
    wizard.forward_until(None)

    assert not setup.running
    assert [page[0] for page in wizard.pages] == ["Folders", "Ready", "Done"]


def test_a_refusing_first_page_fails_the_run_and_keeps_its_texts() -> None:
    module = _module()
    wizard = _wizard(module, _FakeSetup(module, refusing=(0,)))

    with pytest.raises(module.ScenarioError, match="full path") as caught:
        wizard.forward_until(None)

    texts = [text for window in caught.value.evidence["windows"] for text in window["texts"]]
    assert "TNewStaticText: Folders" in texts


def test_an_emptied_folder_is_reported_as_a_refusal_on_the_same_page() -> None:
    module = _module()
    wizard = _wizard(module, _FakeSetup(module))
    first = wizard.page()

    wizard.empty_first_folder()
    box = wizard.forward()

    assert box is not None
    assert "You must enter a full path" in box
    assert wizard.page() == first


def test_a_page_that_never_changes_times_out_instead_of_passing() -> None:
    module = _module()
    setup = _FakeSetup(module)
    setup.stuck = True

    with pytest.raises(module.ScenarioError, match="timed out waiting for the next page"):
        _wizard(module, setup).forward_until(None)


def test_interactive_runs_its_own_scenarios_and_leaves_the_silent_ones_alone() -> None:
    module = _module()
    parser = module._build_parser()
    base = ["--installer", "s.exe", "--sha256", "0" * 64, "--report", "r.json"]

    selected, unavailable = module._select_scenarios(parser.parse_args([*base, "--interactive"]))
    silent, _ = module._select_scenarios(parser.parse_args(base))

    assert [name for name, _run in selected] == [
        "wizard_default_choices_install",
        "wizard_unticked_memory_box_returns_to_one_folder",
        "wizard_empty_notes_folder_refused",
        "wizard_keep_after_resetconfig",
    ]
    assert not unavailable
    assert not {name for name, _run in silent} & {name for name, _run in selected}


def test_interactive_refuses_a_computer_that_did_not_opt_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    monkeypatch.delenv("DATACRON_DISPOSABLE_MACHINE", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "verify",
            "--interactive",
            "--installer",
            str(tmp_path / "missing.exe"),
            "--sha256",
            "0" * 64,
            "--report",
            str(tmp_path / "report.json"),
        ],
    )

    with pytest.raises(RuntimeError, match="DATACRON_DISPOSABLE_MACHINE"):
        module.main()


def test_the_runner_clicks_through_the_wizard_after_the_silent_scenarios() -> None:
    workflow = _WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index("Verify the wizard can be clicked through")
    step = workflow[start : workflow.index("Measure concurrent sessions")]

    assert workflow.index("Verify install and reinstall") < start
    assert "DATACRON_DISPOSABLE_MACHINE: '1'" in step
    assert "--interactive" in step
    assert "install-interactive-evidence.json" in step


def test_the_driver_looks_for_the_texts_the_installer_shows() -> None:
    module = _module()
    installer = (_REPO_ROOT / "packaging" / "windows" / "datacron-installer.iss").read_text(
        encoding="utf-8"
    )

    assert f"english.MemoryCheck={module._MEMORY_CHECKBOX_LABEL}\n" in installer
    assert f"english.ReinstallCaption={module._REINSTALL_PAGE_TITLE}\n" in installer


@pytest.mark.skipif(sys.platform != "win32", reason="reads a real Win32 window")
def test_the_window_reader_reads_the_desktop_window_without_touching_it() -> None:
    if sys.platform == "win32":
        import ctypes

        module = _module()
        handle = ctypes.windll.user32.GetDesktopWindow()

        control = module._desktop()._control(handle)

        assert control.class_name == "#32769"
