#!/usr/bin/env bash
#
# LunaDAQ installer (Linux / macOS)
# ---------------------------------
# One-shot setup for a fresh Linux/macOS PC. It is idempotent: every step checks
# whether the work is already done before doing it, so re-running is safe.
#
# Acquisition is fully in-process via the caendaq module, installed with
# `pip install` (scikit-build-core builds it via CMake).
#
# The acquisition components are git submodules pinned under server/native/:
#   server/native/caendaq    — CaenDAQ, the CAEN acquisition backend (C++ Python module)
#   server/native/rureader   — RUReader, the offline .caendat → ROOT converter
#   server/native/sis3316daq — SisDAQ, the Struck digitizer backend (pure Python;
#                              SIS3316 over Ethernet/UDP; installed editable)
#
# Steps:
#   1. System build tools (git, cmake, make, g++, curl)
#   2. Check out the git submodules (CaenDAQ, RUReader, SisDAQ)
#   3. Install Miniforge (conda)            — skipped if conda is already present
#   4. Create the conda environment (`webdaq` unless WEBDAQ_CONDA_ENV names
#      another)                             — updated if it already exists
#   5. Build RUReader (offline .caendat → ROOT converter) and the caendaq
#      Python module, and install sis3316daq (into that environment)
#   6. Configure frontend/.env and build the frontend
#   7. Add a `LunaDAQ` command to ~/.bashrc (scripts/lunadaq)
#
# Usage:
#   ./install.sh
#
# Optional environment overrides:
#   NEXT_PUBLIC_API_URL   pre-set the API URL (skips the prompt)
#   WEBDAQ_CONDA_ENV      name of the conda environment to build into
#                         (default: luna). scripts/lunadaq reads the same
#                         variable, so set it where it is started too
#                         (e.g. in ~/.bashrc).
#   WEBDAQ_SRC_DIR        fallback checkout dir, used only when the submodules
#                         are unavailable (default: WebDAQ's parent)
#
# The older names LUNA_CONDA_ENV and LUNA_SRC_DIR are still read.
#
set -eo pipefail

# ── Paths ──────────────────────────────────────────────────────────────────
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND_DIR="$REPO_ROOT/frontend"
ENV_FILE="$FRONTEND_DIR/.env"
NATIVE_DIR="$REPO_ROOT/server/native"
CAENDAQ_DIR="$NATIVE_DIR/caendaq"
RUREADER_DIR="$NATIVE_DIR/rureader"
SISDAQ_DIR="$NATIVE_DIR/sis3316daq"
SRC_DIR="${WEBDAQ_SRC_DIR:-${LUNA_SRC_DIR:-$(dirname "$REPO_ROOT")}}"
# The one place the environment's name is decided: 'webdaq', or 'luna' where an
# older installation already built that one and there is no 'webdaq'.
ENV_NAME="${WEBDAQ_CONDA_ENV:-${LUNA_CONDA_ENV:-$(l="$(conda env list 2>/dev/null)"; for e in webdaq luna; do printf '%s\n' "$l" | grep -Eq "(^|/)$e( |$)" && { echo "$e"; exit; }; for b in "$(dirname "$(dirname "${CONDA_EXE:-/x/bin/conda}")")" "$HOME/miniforge3" "$HOME/miniconda3" "$HOME/anaconda3" "$HOME/mambaforge"; do [ -d "$b/envs/$e" ] && { echo "$e"; exit; }; done; done; echo webdaq)}}"
GITHUB_USER="skowrons94"
MINIFORGE_DIR="$HOME/miniforge3"

# ── Logging helpers ──────────────────────────────────────────────────────────
if [ -t 1 ]; then
    BOLD="\033[1m"; BLUE="\033[34m"; GREEN="\033[32m"; YELLOW="\033[33m"; RED="\033[31m"; RESET="\033[0m"
else
    BOLD=""; BLUE=""; GREEN=""; YELLOW=""; RED=""; RESET=""
fi
step() { echo -e "\n${BOLD}${BLUE}==>${RESET} ${BOLD}$*${RESET}"; }
info() { echo -e "    $*"; }
ok()   { echo -e "    ${GREEN}✓${RESET} $*"; }
warn() { echo -e "    ${YELLOW}!${RESET} $*"; }
die()  { echo -e "\n${RED}✗ $*${RESET}" >&2; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

# sudo only when we are not already root.
SUDO=""
if [ "$(id -u)" -ne 0 ]; then
    have sudo && SUDO="sudo" || warn "sudo not found — steps needing root may fail"
fi

ncpu() { nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4; }

# ── 0. System build tools ────────────────────────────────────────────────────
ensure_build_tools() {
    step "Checking system build tools (git, cmake, make, c++, curl)"
    local missing=()
    have git   || missing+=(git)
    have cmake || missing+=(cmake)
    have make  || missing+=(make)
    have c++   || have g++ || missing+=(g++)
    have curl  || have wget || missing+=(curl)

    if [ ${#missing[@]} -eq 0 ]; then
        ok "All build tools present"
        return
    fi

    warn "Missing: ${missing[*]} — attempting to install"
    if have apt-get; then
        local pkgs=(); for m in "${missing[@]}"; do [ "$m" = "g++" ] && pkgs+=(build-essential) || pkgs+=("$m"); done
        $SUDO apt-get update -qq && $SUDO apt-get install -y "${pkgs[@]}"
    elif have dnf; then
        $SUDO dnf install -y git cmake make gcc-c++ curl
    elif have pacman; then
        $SUDO pacman -Sy --noconfirm git cmake make gcc curl
    else
        die "No supported package manager found. Please install: ${missing[*]}"
    fi
    ok "Build tools installed"
}

# ── 1. Git submodules (CaenDAQ, RUReader) ─────────────────────────────────────
ensure_submodules() {
    step "Checking out the submodules (CaenDAQ, RUReader, SisDAQ)"

    if [ ! -f "$REPO_ROOT/.gitmodules" ]; then
        warn ".gitmodules missing — skipping (sources will be looked up / cloned later)"
        return
    fi
    if [ ! -d "$REPO_ROOT/.git" ] && [ ! -f "$REPO_ROOT/.git" ]; then
        warn "Not a git checkout (downloaded tarball?) — cannot init submodules"
        return
    fi

    # --init creates them on a fresh clone; --recursive picks up nested ones.
    # Not --remote: the superproject pins a known-good commit for each.
    if git -C "$REPO_ROOT" submodule update --init --recursive; then
        ok "Submodules up to date"
    else
        warn "git submodule update failed — falling back to standalone checkouts"
        return
    fi

    local m
    for m in "$CAENDAQ_DIR" "$RUREADER_DIR"; do
        if [ -f "$m/CMakeLists.txt" ]; then
            info "$(basename "$m") @ $(git -C "$m" rev-parse --short HEAD 2>/dev/null || echo '?')"
        else
            warn "$m looks empty — its build step will fall back to a standalone checkout"
        fi
    done
}

# ── 2. Miniforge / conda ──────────────────────────────────────────────────────
ensure_conda() {
    step "Setting up Miniforge (conda)"
    if have conda; then
        ok "conda already on PATH ($(command -v conda))"
    elif [ -d "$MINIFORGE_DIR" ]; then
        ok "Miniforge found at $MINIFORGE_DIR"
    else
        info "Downloading Miniforge installer…"
        local installer="Miniforge3-$(uname)-$(uname -m).sh"
        local url="https://github.com/conda-forge/miniforge/releases/latest/download/$installer"
        local tmp; tmp="$(mktemp -d)"
        if have curl; then curl -fsSL "$url" -o "$tmp/$installer"
        else wget -q "$url" -O "$tmp/$installer"; fi
        info "Installing Miniforge to $MINIFORGE_DIR…"
        bash "$tmp/$installer" -b -p "$MINIFORGE_DIR"
        rm -rf "$tmp"
        ok "Miniforge installed"
    fi

    local conda_base
    conda_base="$( { have conda && conda info --base; } || echo "$MINIFORGE_DIR")"
    # shellcheck disable=SC1091
    source "$conda_base/etc/profile.d/conda.sh"
    ok "conda ready ($conda_base)"
}

# ── 3. conda environment ────────────────────────────────────────────────────────
ensure_conda_env() {
    step "Creating the '$ENV_NAME' conda environment"
    # -n on the commands below overrides the name written in environment.yml.
    if conda env list | awk -v name="$ENV_NAME" '$1 == name { found = 1 } END { exit !found }'; then
        # An existing environment used to be left alone, so a dependency added
        # to environment.yml after the first install never arrived — the
        # failure then surfaced much later as a missing module. Update it.
        info "Environment '$ENV_NAME' exists — updating it from environment.yml…"
        conda env update -n "$ENV_NAME" -f "$REPO_ROOT/environment.yml" --prune \
            || warn "Update failed; the environment is unchanged. Fix the error above and re-run."
        ok "Environment '$ENV_NAME' up to date"
    else
        info "Building environment from environment.yml (this can take several minutes)…"
        conda env create -n "$ENV_NAME" -f "$REPO_ROOT/environment.yml"
        ok "Environment '$ENV_NAME' created"
    fi
    conda activate "$ENV_NAME"
    ok "Activated '$ENV_NAME'"

    verify_env_packages
}

# The packages the server cannot run without. Checked by import, in the
# environment that was just built: a package that conda reports as installed but
# that fails to import (wrong architecture, broken build) is the same problem as
# one that is missing, and both are cheaper to find here than at the first run.
verify_env_packages() {
    local missing=()
    local module
    for module in flask waitress serial elog requests h5py; do
        python -c "import $module" >/dev/null 2>&1 || missing+=("$module")
    done

    if [ ${#missing[@]} -eq 0 ]; then
        ok "All Python packages import correctly (including elog for the logbook)"
        return
    fi

    warn "These modules do not import in '$ENV_NAME': ${missing[*]}"
    for module in "${missing[@]}"; do
        case "$module" in
            elog)
                warn "  elog — the ELOG logbook will not work. It is NOT on PyPI:"
                warn "         conda install -n $ENV_NAME -c paulscherrerinstitute elog"
                ;;
            *)
                warn "  $module — try: conda env update -f environment.yml"
                ;;
        esac
    done
}

# ── Source resolution ────────────────────────────────────────────────────────
# Prefer the pinned submodule under server/native; fall back to a standalone
# checkout beside WebDAQ (cloning it if needed) so the installer still works in
# a tarball / no-submodule checkout. Echoes the directory to use.
resolve_source() {
    local submodule_dir="$1" repo="$2" fallback_dir="$SRC_DIR/$2"

    # A checked-out submodule: a CMake project, or a Python package (SisDAQ).
    if [ -f "$submodule_dir/CMakeLists.txt" ] || [ -f "$submodule_dir/pyproject.toml" ]; then
        echo "$submodule_dir"
        return
    fi
    if [ -d "$fallback_dir/.git" ]; then
        git -C "$fallback_dir" pull --ff-only >/dev/null 2>&1 || true
        echo "$fallback_dir"
        return
    fi
    # In a command substitution `die` would only end the subshell: return
    # non-zero, which ends the script (set -e) at the caller's assignment.
    if ! git clone "https://github.com/$GITHUB_USER/$repo.git" "$fallback_dir" >&2; then
        echo -e "\n${RED}✗ $repo could not be downloaded from https://github.com/$GITHUB_USER/$repo.git${RESET}" >&2
        echo "    No network, a proxy, or GitHub unreachable. Check the connection, or run" >&2
        echo "    git submodule update --init --recursive   in this checkout first." >&2
        rm -rf "$fallback_dir"
        return 1
    fi
    echo "$fallback_dir"
}

# ── 4. RUReader (offline .caendat → ROOT converter) ────────────────────────────
build_rureader() {
    local primary="RUReader"
    local dir; dir="$(resolve_source "$RUREADER_DIR" "RUReader")" || exit 1

    step "Building RUReader → $primary"
    info "Source: $dir"

    # Out-of-tree build dir so the submodule working tree stays clean.
    cmake -S "$dir" -B "$dir/build" >/dev/null
    cmake --build "$dir/build" -j"$(ncpu)"

    local bin; bin="$(find "$dir/build" -maxdepth 3 -type f -name "$primary" 2>/dev/null | head -n1)"
    [ -n "$bin" ] || die "Could not find built '$primary' under $dir/build"
    $SUDO install -m 755 "$bin" "/usr/local/bin/$primary"
    ok "Installed $primary → /usr/local/bin/$primary"
}

# ── 5. caendaq Python module (the acquisition backend) ─────────────────────────
build_caendaq() {
    step "Building the caendaq Python module"

    local dir; dir="$(resolve_source "$CAENDAQ_DIR" "CaenDAQ")" || exit 1
    info "Source: $dir"

    # Install into the active env with pip (scikit-build-core drives CMake).
    # CaenDAQ's CMake defaults to CAENDAQ_WITH_CAEN=AUTO: it links the real
    # backend when libCAENDigitizer + jsoncpp are present and silently falls
    # back to the mock (fully usable with TEST_FLAG=True) when they are not.
    # One install either way — no probing or retrying needed here.
    #
    # If CAEN is installed somewhere find_path does not reach, pass the root:
    #   CAEN_DGTZ_ROOT=/opt/CAEN ./install.sh
    local pip_args=()
    if [[ -n "${CAEN_DGTZ_ROOT:-}" ]]; then
        info "Using CAEN_DGTZ_ROOT=$CAEN_DGTZ_ROOT"
        pip_args+=(--config-settings=cmake.define.CAEN_DGTZ_ROOT="$CAEN_DGTZ_ROOT")
    fi
    pip install "$dir" "${pip_args[@]}" || die "caendaq install failed"

    python -c "import caendaq; print('    caendaq', caendaq.__file__)" \
        || die "caendaq did not import after install (wrong env?)"

    # Report which backend actually got built, so a missing libCAENDigitizer is
    # visible at install time rather than at the first attempt to arm a board.
    if python -c "import caendaq, sys; sys.exit(0 if caendaq.HAS_CAEN else 1)"; then
        ok "caendaq installed WITH CAEN hardware support"
    else
        warn "caendaq installed MOCK-ONLY (no libCAENDigitizer/jsoncpp found)"
        warn "TEST_FLAG=True works; real hardware does not. Install the CAEN"
        warn "libraries (and libjsoncpp-dev), then re-run this script."
    fi
}

# ── 5b. sis3316daq Python module (Struck SIS3316 backend) ───────────────────────
install_sis3316daq() {
    step "Installing the sis3316daq Python module"
    local dir; dir="$(resolve_source "$SISDAQ_DIR" "SisDAQ")" || exit 1
    info "Source: $dir"
    # Editable: pure Python, so updating the submodule needs no re-install.
    pip install --no-deps -e "$dir" || die "sis3316daq install failed"
    python -c "import sis3316daq; print('    sis3316daq', sis3316daq.__file__)" \
        || die "sis3316daq did not import after install (wrong env?)"
    ok "sis3316daq installed (run files need h5py, from environment.yml)"
}

# ── 6. Frontend ────────────────────────────────────────────────────────────────
configure_and_build_frontend() {
    step "Configuring and building the frontend"

    local current_url default_url api_url
    current_url="$(grep -E '^NEXT_PUBLIC_API_URL=' "$ENV_FILE" 2>/dev/null | head -n1 | cut -d= -f2-)"
    default_url="${current_url:-http://127.0.0.1:5001}"

    if [ -n "${NEXT_PUBLIC_API_URL:-}" ]; then
        api_url="$NEXT_PUBLIC_API_URL"
    elif [ -t 0 ]; then
        read -r -p "    Backend API URL [$default_url]: " api_url
        api_url="${api_url:-$default_url}"
    else
        api_url="$default_url"
        warn "Non-interactive shell — using $api_url"
    fi

    if [ -f "$ENV_FILE" ] && grep -qE '^NEXT_PUBLIC_API_URL=' "$ENV_FILE"; then
        local tmp; tmp="$(mktemp)"
        sed "s|^NEXT_PUBLIC_API_URL=.*|NEXT_PUBLIC_API_URL=$api_url|" "$ENV_FILE" > "$tmp" && mv "$tmp" "$ENV_FILE"
    else
        echo "NEXT_PUBLIC_API_URL=$api_url" >> "$ENV_FILE"
    fi
    ok "Set NEXT_PUBLIC_API_URL=$api_url"

    info "Installing npm dependencies…"
    # npm ci: exactly the versions in package-lock.json, as everywhere else.
    ( cd "$FRONTEND_DIR" && { [ -f package-lock.json ] && npm ci || npm install; } )
    info "Building the frontend (npm run build)…"
    ( cd "$FRONTEND_DIR" && npm run build )
    # The pages the DAQ server serves itself: what the service runs. Through
    # standalone.py, which notes what they were built from, so that a later
    # update of the checkout builds them again.
    info "Building the pages the DAQ server serves itself…"
    python "$REPO_ROOT/scripts/standalone.py" pages || warn "They were not built: 'lunadaq serve' or 'python scripts/standalone.py pages' builds them later."
    ok "Frontend built"
}

# ── 7. LunaDAQ alias ────────────────────────────────────────────────────────────
add_alias() {
    step "Adding the 'LunaDAQ' launcher to ~/.bashrc"
    local bashrc="$HOME/.bashrc"
    local script="$REPO_ROOT/scripts/lunadaq"

    chmod +x "$script" 2>/dev/null || true
    touch "$bashrc"

    # The launcher is a one-line delegation to scripts/lunadaq, so its logic can
    # be fixed by updating the repository instead of every shell profile. Older
    # installs wrote the whole function into ~/.bashrc; drop that version (and
    # any previous marker block) before writing the current one.
    if grep -qE '^(alias LunaDAQ=|LunaDAQ\(\)|# >>> WebDAQ launcher >>>)' "$bashrc" 2>/dev/null; then
        cp "$bashrc" "$bashrc.webdaq.bak"
        local tmp; tmp="$(mktemp)"
        awk '
            /^# >>> WebDAQ launcher >>>$/ { inblock = 1; next }
            /^# <<< WebDAQ launcher <<<$/ { inblock = 0; next }
            inblock { next }
            /^# Launch the LunaDAQ frontend \(added by WebDAQ install.sh\)$/ { legacy = 1; next }
            legacy && /^\}$/ { legacy = 0; next }
            legacy { next }
            /^alias LunaDAQ=/ { next }
            { print }
        ' "$bashrc" > "$tmp" && mv "$tmp" "$bashrc"
        info "Replaced the previous launcher (backup: $bashrc.webdaq.bak)"
    fi

    cat >> "$bashrc" <<EOF

# >>> WebDAQ launcher >>>
# start | backend | stop | restart | status  —  see $script
LunaDAQ() { "$script" "\$@"; }
# <<< WebDAQ launcher <<<
EOF
    ok "Command added — 'LunaDAQ serve <directory>' starts the DAQ server, 'LunaDAQ stop' stops it"
}

# ── Run ──────────────────────────────────────────────────────────────────────
main() {
    echo -e "${BOLD}LunaDAQ installer${RESET}"
    info "Repository: $REPO_ROOT"
    info "C++ sources (submodules): $NATIVE_DIR"

    ensure_build_tools
    ensure_submodules
    ensure_conda
    ensure_conda_env
    build_rureader
    build_caendaq
    install_sis3316daq
    configure_and_build_frontend
    add_alias

    step "Done!"
    info "Run it as a service (it starts with the computer and restarts if it fails):"
    info "  ${BOLD}python scripts/standalone.py service install <working directory>${RESET}"
    info "  ${BOLD}python scripts/standalone.py service start${RESET}   then open ${BOLD}http://localhost:5001${RESET}"
    info "To try it first: ${BOLD}LunaDAQ serve <working directory> --test${RESET} (open a new terminal first, or run 'source ~/.bashrc')"
    info "For a hardware-free trial, run the backend with ${BOLD}TEST_FLAG=True${RESET}."
}

main "$@"
