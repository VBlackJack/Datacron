#!/usr/bin/env bash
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
#
# Build the standalone Datacron executable (Linux/macOS) with PyInstaller.
# Produces a single-file `datacron` binary bundling the CLI, its Python runtime,
# and the packaged data files. Requires the `[build]` extra (PyInstaller):
#   pip install -e ".[build]"
# It stays one-file, unlike the Windows build: these platforms publish one binary.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
readonly SCRIPT_DIR
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." >/dev/null 2>&1 && pwd)"
readonly REPO_ROOT
readonly ENTRY="${REPO_ROOT}/packaging/datacron_launcher.py"
readonly EXE_NAME="datacron"

PYTHON="python3"
OUTPUT_DIR="dist"
CLEAN=0

log()  { printf '[build] %s\n' "$*" >&2; }
fail() { printf '[build] ERROR: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
Usage: build_installer.sh [--python PATH] [--output DIR] [--clean] [--help]

  --python PATH   Python interpreter used to run PyInstaller (default: python3)
  --output DIR    Output directory for the executable (default: dist)
  --clean         Remove the build work folder and the built program first
  --help          Show this help and exit
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --python) PYTHON="${2:?--python requires a value}"; shift 2 ;;
    --output) OUTPUT_DIR="${2:?--output requires a value}"; shift 2 ;;
    --clean)  CLEAN=1; shift ;;
    --help)   usage; exit 0 ;;
    *)        usage; fail "Unknown argument: $1" ;;
  esac
done

readonly WORK_PATH="${REPO_ROOT}/build/pyinstaller"
if [[ "${OUTPUT_DIR}" = /* ]]; then
  readonly DIST_PATH="${OUTPUT_DIR}"
else
  readonly DIST_PATH="${REPO_ROOT}/${OUTPUT_DIR}"
fi

command -v "${PYTHON}" >/dev/null 2>&1 || fail "Python interpreter not found: ${PYTHON}"
[[ -f "${ENTRY}" ]] || fail "Entry script not found: ${ENTRY}"
"${PYTHON}" -c "import PyInstaller" >/dev/null 2>&1 \
  || fail "PyInstaller is not installed. Run: ${PYTHON} -m pip install -e \".[build]\""

if [[ "${CLEAN}" -eq 1 ]]; then
  # Only what this script builds: the output folder is whatever the caller named.
  log "Removing prior artifacts: ${WORK_PATH} ${DIST_PATH}/${EXE_NAME}"
  rm -rf -- "${WORK_PATH}"
  if [[ -f "${DIST_PATH}/${EXE_NAME}" ]]; then
    rm -f -- "${DIST_PATH}/${EXE_NAME}"
  fi
fi

if [[ "$(uname -s)" == "Linux" ]] && [[ -f "${REPO_ROOT}/scripts/clear_execstack.py" ]]; then
  log "Clearing executable-stack requests from Python runtime shared libraries."
  BASE_PREFIX="$("${PYTHON}" -c 'import sys; print(sys.base_prefix)')"
  "${PYTHON}" "${REPO_ROOT}/scripts/clear_execstack.py" clear "${BASE_PREFIX}"
  ENV_PREFIX="$("${PYTHON}" -c 'import sys; print(sys.prefix)')"
  if [[ -n "${ENV_PREFIX}" ]] && [[ "${ENV_PREFIX}" != "${BASE_PREFIX}" ]]; then
    "${PYTHON}" "${REPO_ROOT}/scripts/clear_execstack.py" clear "${ENV_PREFIX}"
  fi
fi

log "Running PyInstaller."
"${PYTHON}" -m PyInstaller \
  --noconfirm \
  --onefile \
  --name "${EXE_NAME}" \
  --collect-data datacron \
  --collect-submodules datacron \
  --collect-submodules pydantic \
  --hidden-import pydantic_settings \
  --hidden-import truststore \
  --distpath "${DIST_PATH}" \
  --workpath "${WORK_PATH}" \
  --specpath "${WORK_PATH}" \
  "${ENTRY}"

if [[ "$(uname -s)" == "Linux" ]] && [[ -f "${REPO_ROOT}/scripts/clear_execstack.py" ]]; then
  "${PYTHON}" "${REPO_ROOT}/scripts/clear_execstack.py" check-toc "${WORK_PATH}/${EXE_NAME}/PKG-00.toc"
fi

readonly EXE_PATH="${DIST_PATH}/${EXE_NAME}"
[[ -f "${EXE_PATH}" ]] || fail "Build reported success but ${EXE_PATH} is missing."
log "Built standalone executable: ${EXE_PATH}"
