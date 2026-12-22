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
"""The application icon reaches the executable, the installer and the Companion page."""

from __future__ import annotations

import base64
import re
import struct
from pathlib import Path
from typing import Final

import pytest

from datacron.companion import ui

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_WINDOWS_DIR: Final[Path] = _REPO_ROOT / "packaging" / "windows"
_ICON: Final[Path] = _WINDOWS_DIR / "datacron.ico"
_INSTALLER: Final[Path] = _WINDOWS_DIR / "datacron-installer.iss"
_FAVICON: Final[Path] = _REPO_ROOT / "src" / "datacron" / "companion" / "favicon-32.png"
_RECIPES: Final[tuple[Path, ...]] = (
    _REPO_ROOT / "scripts" / "build_installer.ps1",
    _REPO_ROOT / ".github" / "workflows" / "release.yml",
    _REPO_ROOT / ".github" / "workflows" / "runtime-validation.yml",
)
_REQUIRED_SIZES: Final[frozenset[int]] = frozenset({16, 32, 48, 256})
_ICO_HEADER: Final[struct.Struct] = struct.Struct("<HHH")
_ICO_ENTRY: Final[struct.Struct] = struct.Struct("<BBBBHHII")
_ICO_TYPE_ICON: Final[int] = 1
_PNG_SIGNATURE: Final[bytes] = b"\x89PNG\r\n\x1a\n"
_DIB_HEADER_SIZE: Final[int] = 40
_FAVICON_LINK: Final[re.Pattern[str]] = re.compile(
    r'<link rel="icon" type="image/png" href="data:image/png;base64,([A-Za-z0-9+/=]+)" />'
)


def test_the_icon_file_holds_the_sizes_windows_asks_for() -> None:
    raw = _ICON.read_bytes()
    reserved, kind, count = _ICO_HEADER.unpack_from(raw)
    assert (reserved, kind) == (0, _ICO_TYPE_ICON)

    sizes: set[int] = set()
    for index in range(count):
        width, height, _, _, _, _, length, offset = _ICO_ENTRY.unpack_from(
            raw, _ICO_HEADER.size + index * _ICO_ENTRY.size
        )
        payload = raw[offset : offset + length]
        assert length, "an image is empty"
        assert len(payload) == length, "an image runs past the end of the file"
        assert payload.startswith(_PNG_SIGNATURE) or (
            struct.unpack_from("<I", payload)[0] == _DIB_HEADER_SIZE
        )
        # A zero byte in the directory stands for 256 pixels.
        assert width == height
        sizes.add(width or 256)

    assert sizes >= _REQUIRED_SIZES, f"missing sizes: {sorted(_REQUIRED_SIZES - sizes)}"


@pytest.mark.parametrize("recipe", _RECIPES, ids=lambda path: path.name)
def test_every_build_of_the_windows_program_passes_the_icon(recipe: Path) -> None:
    text = recipe.read_text(encoding="utf-8")
    if recipe.suffix == ".ps1":
        # Absolute, because PyInstaller resolves a relative icon against --specpath.
        assert '$IconPath = Join-Path $RepoRoot "packaging\\windows\\datacron.ico"' in text
        assert '"--icon", $IconPath,' in text
        return
    steps = [s for s in text.split("- name:") if re.search(r"--name datacron\s", s)]
    assert len(steps) == 1
    assert f"--icon {_ICON.relative_to(_REPO_ROOT).as_posix()}" in steps[0]


def test_the_installer_names_the_icon_and_its_shortcuts_show_it() -> None:
    text = _INSTALLER.read_text(encoding="utf-8")
    declared = re.findall(r"^SetupIconFile=(.+)$", text, re.MULTILINE)
    assert len(declared) == 1
    assert (_INSTALLER.parent / declared[0].strip()).is_file()
    assert "UninstallDisplayIcon={app}\\datacron.exe" in text

    shortcuts = re.findall(r'^Name: "\{group\}.*$', text, re.MULTILINE)
    assert shortcuts
    for line in shortcuts:
        # A shortcut through cmd.exe would otherwise show the icon of cmd.exe.
        assert 'Filename: "{app}\\datacron.exe"' in line or (
            'IconFilename: "{app}\\datacron.exe"' in line
        ), line


def test_the_companion_page_declares_the_packaged_favicon() -> None:
    assert _FAVICON.read_bytes().startswith(_PNG_SIGNATURE)

    page = ui.render_companion_html("tok")

    match = _FAVICON_LINK.search(page.split("</head>")[0])
    assert match is not None
    assert base64.b64decode(match[1]) == _FAVICON.read_bytes()


def test_the_companion_page_still_opens_without_the_favicon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ui, "_FAVICON_FILE", "no-such-image.png")

    page = ui.render_companion_html("tok")

    assert 'rel="icon"' not in page
    assert "</html>" in page
