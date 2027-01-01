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

import dataclasses
import importlib.util
import sys
import threading
import time
import zlib
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Final

import pytest
import yaml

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

    def __init__(
        self,
        module: ModuleType,
        *,
        refusing: tuple[int, ...] = (),
        edit_class: str = "TNewPathEdit",
    ) -> None:
        self.edit_class = edit_class
        self.control = module.Control
        self.pages = [("Folders", "Next"), ("Ready", "Install"), ("Done", "Finish")]
        self.refusing = set(refusing)
        self.index = 0
        self.boxed = False
        self.running = True
        self.stuck = False
        self.field = "C:\\notes"
        # Texts of pages a box opens over, or none.
        self.question = False
        self.answers: list[int] = []

    def top_windows(self) -> list[tuple[Any, int]]:
        windows = [(self.control(1, "TWizardForm", "Setup"), 7)] if self.running else []
        if self.boxed:
            windows.append((self.control(2, "#32770", "Setup"), 7))
        return windows

    def children(self, handle: int) -> list[Any]:
        if handle == 2:
            return [self.control(20, "Static", "You must enter a full path")]
        title, button = self.pages[self.index]
        back = [self.control(13, "TNewButton", "< &Back")] if self.index else []
        return [
            *back,
            self.control(10, "TNewStaticText", title),
            self.control(11, self.edit_class, self.field),
            self.control(12, "TNewButton", f"&{button}"),
        ]

    def click(self, control: Any) -> None:
        if self.stuck:
            return
        if control.handle == 13:
            self.index -= 1
            return
        if self.index in self.refusing or (self.index == 0 and not self.field):
            self.boxed = True
        elif self.index == len(self.pages) - 1:
            self.running = False
        else:
            self.index += 1

    def answer(self, box: Any, choice: int) -> None:
        self.answers.append(choice)
        self.boxed = False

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


@pytest.mark.parametrize("edit_class", ["TNewPathEdit", "TNewEdit"])
def test_an_emptied_folder_is_reported_as_a_refusal_on_the_same_page(edit_class: str) -> None:
    module = _module()
    wizard = _wizard(module, _FakeSetup(module, edit_class=edit_class))
    first = wizard.page()

    wizard.empty_first_folder()
    box = wizard.forward()

    assert box is not None
    assert "You must enter a full path" in box
    assert wizard.page() == first
    texts = [text for window in wizard.snapshot()["windows"] for text in window["texts"]]
    assert f"{edit_class}: " in texts, "the emptied field is part of the evidence"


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
        "wizard_update_reaches_the_folder_probe",
        "wizard_cancel_on_first_page_changes_nothing",
        "wizard_update_keeps_the_folder_of_the_assistants",
        "wizard_unrecorded_memory_box_is_a_choice",
        "wizard_runbooks_outside_the_notes_refused",
        "wizard_write_request_waits_for_an_assistant",
        "wizard_french_pages",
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
            "--allow-install",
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


def _probe_context(module: ModuleType, tmp_path: Path) -> Any:
    return module.Context(installer=tmp_path / "s.exe", root=tmp_path, env={}, timeout=5)


@pytest.mark.parametrize(
    ("log", "passes"),
    [
        ("Datacron folder probe returned a failure.", False),
        ("Datacron folder probe state: none", True),
        ("Datacron folder probe failed: boom", False),
        ("Datacron folder probe timed out.", False),
        ("nothing was asked", False),
    ],
)
def test_the_probe_scenario_requires_a_clean_probe_in_the_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log: str, passes: bool
) -> None:
    module = _module()
    started: list[tuple[str, ...]] = []

    def click_through(
        _context: object, destination: Path, _drive: object, *, extra: tuple[str, ...]
    ) -> dict[str, Any]:
        started.append(extra)
        destination.with_suffix(".interactive.log").write_text(log, encoding="utf-8")
        return {}

    monkeypatch.setattr(module, "_install", lambda *_a, **_k: SimpleNamespace(returncode=0))
    monkeypatch.setattr(module, "_click_through", click_through)
    monkeypatch.setattr(module, "_uninstall", lambda *_a: 0)
    monkeypatch.setattr(module, "_registry_value", lambda *_a: str(tmp_path / "probe-vault"))
    scenario = module.scenario_wizard_update_reaches_the_folder_probe

    if passes:
        assert scenario(_probe_context(module, tmp_path))["probe_log"] == [log]
    else:
        with pytest.raises(module.ScenarioError, match="did not run cleanly"):
            scenario(_probe_context(module, tmp_path))
    assert started == [()], "no /VAULT=, or the installer never probes"


@pytest.mark.skipif(sys.platform != "win32", reason="reads a real Win32 window")
def test_the_window_reader_reads_the_desktop_window_without_touching_it() -> None:
    if sys.platform == "win32":
        import ctypes

        module = _module()
        handle = ctypes.windll.user32.GetDesktopWindow()

        control = module._desktop()._control(handle)

        assert control.class_name == "#32769"


def test_the_driver_answers_a_box_and_goes_back() -> None:
    module = _module()
    setup = _FakeSetup(module, refusing=(1,))
    wizard = _wizard(module, setup)

    wizard.forward()
    assert wizard.first_folder() == "C:\\notes"
    assert wizard.ask() == ["Setup", "You must enter a full path"]
    wizard.answer(module._ANSWER_OK)
    wizard.back()

    assert setup.answers == [module._ANSWER_OK]
    assert setup.index == 0
    wizard.wait_for_page("Folders")


def test_the_driver_waits_for_a_box_that_opens_after_a_progress_page() -> None:
    module = _module()

    class Probing(_FakeSetup):
        """Next shows a progress page first, and the question a little later."""

        question = False
        reads = 0

        def click(self, control: Any) -> None:
            self.pages[0] = ("Checking", "Next")
            self.question = True

        def top_windows(self) -> list[tuple[Any, int]]:
            if self.question:
                self.reads += 1
                self.boxed = self.reads > 3
            return super().top_windows()

    wizard = _wizard(module, Probing(module))

    assert wizard.ask() == ["Setup", "You must enter a full path"]


def test_the_probe_of_an_update_without_a_state_line_is_not_clean(tmp_path: Path) -> None:
    module = _module()
    destination = tmp_path / "app"
    log = destination.with_suffix(".interactive.log")
    log.write_text("Datacron folder probe returned a failure.", encoding="utf-8")

    with pytest.raises(module.ScenarioError, match="did not run cleanly"):
        module._clean_probe_log(destination)

    log.write_text("Datacron folder probe state: agreed", encoding="utf-8")
    assert module._clean_probe_log(destination) == ["Datacron folder probe state: agreed"]


def test_an_entry_is_moved_as_another_program_would(tmp_path: Path) -> None:
    module = _module()
    config = tmp_path / "mcp.json"
    config.write_text(
        '{"mcpServers": {"datacron": {"env": {"DATACRON_VAULT_ROOT": "C:/a"}}}}',
        encoding="utf-8",
    )

    module._edit_entry(config, "DATACRON_VAULT_ROOT", "C:/b")
    module._edit_entry(config, "DATACRON_MEMORY_ROOT", "C:/m")

    assert module._entry_vault(config) == "C:/b"
    assert module._entry_memory(config) == "C:/m"


def test_the_check_expects_the_setup_shortcut_the_installer_writes() -> None:
    module = _module()
    installer = (_REPO_ROOT / "packaging" / "windows" / "datacron-installer.iss").read_text(
        encoding="utf-8"
    )

    assert f"ShortcutParameters('{module._SETUP_SHORTCUT}')" in installer
    for label in (module._RUNBOOK_CHECKBOX_LABEL, module._MEMORY_CHECKBOX_LABEL):
        assert f"={label}\n" in installer
    assert f"english.MemoryPageCaption={module._MEMORY_PAGE_TITLE}\n" in installer
    assert f"english.RunbookPageCaption={module._RUNBOOK_PAGE_TITLE}\n" in installer


def test_the_check_reads_what_the_installer_records_of_a_waiting_request(tmp_path: Path) -> None:
    module = _module()
    installer = (_REPO_ROOT / "packaging" / "windows" / "datacron-installer.iss").read_text(
        encoding="utf-8"
    )
    assert f"InstallerWriteValue = '{module._WRITE_TOOLS_VALUE}';" in installer
    assert f"InstallerWritePending = '{module._WRITE_PENDING}';" in installer

    config = tmp_path / "mcp.json"
    assert module._entry_writes(config) is None
    config.write_text('{"mcpServers": {"datacron": {"env": {}}}}', encoding="utf-8")
    assert module._entry_writes(config) is None
    module._edit_entry(config, module._ENV_WRITE_PATHS, "C:/a/_memory")
    assert module._entry_writes(config) == "C:/a/_memory"


@pytest.mark.skipif(sys.platform != "win32", reason="opens a real Win32 message box")
def test_the_driver_closes_a_real_box_that_offers_ok_alone(tmp_path: Path) -> None:
    """The only button of such a box is IDCANCEL to Windows: IDOK is ignored.

    The same box shows that a real window can be drawn into a picture.

    The box lives on a desktop of its own, which is never the one displayed.
    """
    if sys.platform == "win32":
        import ctypes
        import os
        import threading
        from ctypes import wintypes

        module = _module()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.CreateDesktopW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        user32.CreateDesktopW.restype = wintypes.HANDLE
        user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
        user32.CloseDesktop.argtypes = [wintypes.HANDLE]
        user32.MessageBoxW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.UINT,
        ]
        user32.PostMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        all_access = 0x000F01FF
        wm_close = 0x0010
        desktop = user32.CreateDesktopW(
            f"datacron-test-{os.getpid()}", None, None, 0, all_access, None
        )
        assert desktop, ctypes.get_last_error()
        camera = module.Camera(tmp_path, "real", seconds=10)
        results: list[int] = []
        problems: list[BaseException] = []

        def show() -> None:
            if user32.SetThreadDesktop(desktop):
                results.append(user32.MessageBoxW(None, "Folder refused", "Setup", 0))

        def drive() -> None:
            # Windows are listed and messages posted within one desktop only.
            if not user32.SetThreadDesktop(desktop):
                problems.append(OSError("the thread could not join the desktop"))
                return
            wizard = module.Wizard(
                module._desktop(), lambda: True, timeout=10, step=5, poll=0.05, camera=camera
            )
            wizard._process = os.getpid()
            box = threading.Thread(target=show, daemon=True)
            box.start()
            try:
                wizard._wait(lambda: wizard._box() is not None, "a message box", 5)
                wizard.answer(module._ANSWER_OK)
            except BaseException as exc:
                problems.append(exc)
            finally:
                window = wizard._box()
                if window is not None:
                    user32.PostMessageW(window.handle, wm_close, 0, 0)
                box.join(timeout=5)
                if box.is_alive():
                    problems.append(AssertionError("the box is still open"))

        driver = threading.Thread(target=drive, daemon=True)
        try:
            driver.start()
            driver.join(timeout=30)
            assert not driver.is_alive()
        finally:
            user32.CloseDesktop(desktop)

        assert not problems, problems
        assert results, "the box never returned"
        (record,) = camera.records
        assert set(record) == {"picture"}, record
        picture = (tmp_path / record["picture"]).read_bytes()
        width = int.from_bytes(picture[16:20], "big")
        height = int.from_bytes(picture[20:24], "big")
        assert width > 100
        assert height > 50
        length = int.from_bytes(picture[33:37], "big")
        rows = zlib.decompress(picture[41 : 41 + length])
        assert len(set(rows)) > 2, "the picture holds one flat colour"


def test_a_picture_is_a_png_of_the_pixels_of_the_window() -> None:
    module = _module()
    # Two rows of two pixels, blue green red and an unused byte each.
    pixels = bytes((1, 2, 3, 0, 4, 5, 6, 0, 7, 8, 9, 0, 10, 11, 12, 0))

    picture = module._png(2, 2, pixels)

    assert picture[:8] == b"\x89PNG\r\n\x1a\n"
    chunks: dict[bytes, bytes] = {}
    offset = 8
    while offset < len(picture):
        length = int.from_bytes(picture[offset : offset + 4], "big")
        checked = picture[offset + 4 : offset + 8 + length]
        stored = picture[offset + 8 + length : offset + 12 + length]
        assert int.from_bytes(stored, "big") == zlib.crc32(checked)
        chunks[checked[:4]] = checked[4:]
        offset += 12 + length
    assert list(chunks) == [b"IHDR", b"IDAT", b"IEND"]
    assert chunks[b"IHDR"] == bytes((0, 0, 0, 2, 0, 0, 0, 2, 8, 2, 0, 0, 0))
    assert zlib.decompress(chunks[b"IDAT"]) == bytes((0, 3, 2, 1, 6, 5, 4, 0, 9, 8, 7, 12, 11, 10))
    with pytest.raises(ValueError, match="pixels"):
        module._png(3, 2, pixels)


def test_every_page_and_answered_box_is_kept_as_a_picture(tmp_path: Path) -> None:
    module = _module()
    setup = _FakeSetup(module, refusing=(1,))
    camera = module.Camera(
        tmp_path / "pictures", "demo", grab=lambda _h: (1, 1, bytes(4)), seconds=30
    )
    wizard = module.Wizard(
        setup, lambda: setup.running, timeout=2, step=0.2, poll=0.01, camera=camera
    )
    wizard.open()

    wizard.forward()
    wizard.ask()
    wizard.answer(module._ANSWER_OK)
    wizard.back()

    names = [record["picture"] for record in camera.records]
    assert names == [
        "demo-01-folders.png",
        "demo-02-ready.png",
        "demo-03-box-you-must-enter-a-full-path.png",
        "demo-04-ready.png",
    ]
    assert sorted(path.name for path in (tmp_path / "pictures").iterdir()) == sorted(names)
    assert all(set(record) == {"picture"} for record in camera.records)


class _BusySetup(_FakeSetup):
    """A page without a button stands between the first page and the next one."""

    def __init__(self, module: ModuleType) -> None:
        super().__init__(module)
        self.busy = 0

    def click(self, control: Any) -> None:
        super().click(control)
        if self.index == 1:
            self.busy = 20

    def children(self, handle: int) -> list[Any]:
        if handle == 1 and self.busy:
            self.busy -= 1
            return [self.control(30, "TNewStaticText", "Installing")]
        return super().children(handle)


def test_a_page_that_passes_by_itself_is_pictured_once(tmp_path: Path) -> None:
    module = _module()
    setup = _BusySetup(module)
    camera = module.Camera(tmp_path, "demo", grab=lambda _h: (1, 1, bytes(4)), seconds=30)
    wizard = module.Wizard(
        setup, lambda: setup.running, timeout=5, step=2, poll=0.01, camera=camera
    )
    wizard.open()

    wizard.forward_until(None)

    names = [record["picture"] for record in camera.records]
    assert [name for name in names if "installing" in name] == ["demo-02-installing.png"]


@pytest.mark.parametrize("failure", [None, RuntimeError("boom")])
def test_a_failing_scenario_keeps_a_picture_of_what_it_saw(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: Exception | None
) -> None:
    module = _module()
    setup = _FakeSetup(module)
    process = SimpleNamespace(poll=lambda: None, returncode=None)
    monkeypatch.setattr(module, "_desktop", lambda: setup)
    monkeypatch.setattr(module.subprocess, "Popen", lambda *_a, **_k: process)
    monkeypatch.setattr(module, "_stop_tree", lambda _p: None)
    real = module.Camera
    monkeypatch.setattr(
        module,
        "Camera",
        lambda folder, name: real(folder, name, grab=lambda _h: (1, 1, bytes(4)), seconds=30),
    )
    pictures = tmp_path / "pictures"
    context = dataclasses.replace(
        _probe_context(module, tmp_path), pictures=pictures, scenario="demo"
    )

    def fail(_wizard: Any) -> None:
        raise failure or module.ScenarioError("not what was expected")

    with pytest.raises(type(failure) if failure else module.ScenarioError):
        module._click_through(context, tmp_path / "app", fail, extra=())

    assert [path.name for path in pictures.iterdir()] == ["demo-01-folders.png"]


def test_the_check_does_not_claim_to_take_no_picture() -> None:
    text = " ".join((_module().__doc__ or "").split())

    assert "no screenshot" not in text
    assert "keeps a picture of the wizard's own windows" in text


def test_a_picture_that_cannot_be_taken_is_noted_and_costs_no_more_than_its_budget(
    tmp_path: Path,
) -> None:
    module = _module()

    def refuse(_handle: int) -> tuple[int, int, bytes]:
        raise OSError("the window could not be drawn")

    failing = module.Camera(tmp_path, "demo", grab=refuse, seconds=30)
    failing.shoot(1, "Dossier de la mémoire")
    assert failing.records == [
        {
            "picture": "demo-01-dossier-de-la-memoire.png",
            "error": "OSError: the window could not be drawn",
        }
    ]

    release = threading.Event()
    asked: list[int] = []

    def hang(handle: int) -> tuple[int, int, bytes]:
        asked.append(handle)
        release.wait(30)
        return 1, 1, bytes(4)

    stuck = module.Camera(tmp_path, "stuck", grab=hang, seconds=0.2)
    started = time.monotonic()
    try:
        stuck.shoot(1, "first")
        stuck.shoot(2, "second")
        spent = time.monotonic() - started
    finally:
        release.set()

    assert spent < 5
    assert asked == [1], "once the budget is spent nothing more is asked of the window"
    assert [record["error"] for record in stuck.records] == [
        "not taken in time",
        "not taken: the time for pictures is spent",
    ]
    assert module._PICTURE_SECONDS <= 1.0


def test_a_passing_page_that_hangs_leaves_time_for_the_later_pictures(tmp_path: Path) -> None:
    module = _module()
    release = threading.Event()

    def grab(handle: int) -> tuple[int, int, bytes]:
        if handle == 1:
            release.wait(30)
        return 1, 1, bytes(4)

    camera = module.Camera(tmp_path, "demo", grab=grab, seconds=30)
    started = time.monotonic()
    try:
        camera.shoot(1, "installing", at_most=0.2)
        spent = time.monotonic() - started
        camera.shoot(2, "finished")
    finally:
        release.set()

    assert spent < 5, "a passing page waits for its own part, not for the whole budget"
    assert camera.records[0]["error"] == "not taken in time"
    assert camera.records[1] == {"picture": "demo-02-finished.png"}
    assert 0 < module._PASSING_PICTURE_SECONDS < module._PICTURE_SECONDS / 2


def test_only_a_passing_page_is_held_to_a_part_of_the_time(tmp_path: Path) -> None:
    module = _module()
    setup = _BusySetup(module)
    limits: list[tuple[str, float | None]] = []

    def record(_handle: int, name: str, *, at_most: float | None = None) -> None:
        limits.append((name, at_most))

    camera = module.Camera(tmp_path, "demo")
    camera.shoot = record
    wizard = module.Wizard(
        setup, lambda: setup.running, timeout=5, step=2, poll=0.01, camera=camera
    )
    wizard.open()

    wizard.forward_until(None)

    assert ("Installing", module._PASSING_PICTURE_SECONDS) in limits
    assert {limit for name, limit in limits if name != "Installing"} == {None}


def test_the_pictures_are_uploaded_with_the_evidence_of_the_wizard() -> None:
    steps = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["windows-install"][
        "steps"
    ]
    (upload,) = [step for step in steps if step.get("with", {}).get("name") == "runtime-evidence"]

    assert upload["if"] == "always()"
    assert upload["with"]["path"].split() == [
        "*-evidence.json",
        "install-interactive-evidence-pictures/",
        "*-evidence-logs/",
    ]


def test_the_french_scenario_reads_the_french_words_of_the_installer() -> None:
    module = _module()
    french = (_REPO_ROOT / "packaging" / "windows" / "datacron-french.isl").read_text(
        encoding="utf-8"
    )

    for label in (module._FRENCH_MEMORY_CHECKBOX_LABEL, module._FRENCH_RUNBOOK_CHECKBOX_LABEL):
        assert f"={label}\n" in french
    # The buttons of the French wizard, as the driver reads them without "&" and ">".
    for label in ("Suivant", "Installer", "Terminer"):
        assert label in module._FORWARD_BUTTONS
