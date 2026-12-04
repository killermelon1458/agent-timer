#!/usr/bin/env bash
# Install Agent Timer for the current Linux user.
set -euo pipefail

if (( EUID == 0 )); then
    printf '%s\n' 'Run this installer as your normal user, not with sudo.' >&2
    exit 1
fi

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source_file="$repo_dir/agent-timer.py"
bin_dir="$HOME/.local/bin"
target="$bin_dir/agent-timer"
login_shell="${SHELL:-/bin/bash}"
shell_name="${login_shell##*/}"

if [[ ! -f "$source_file" ]]; then
    printf 'Missing source file: %s\n' "$source_file" >&2
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    printf 'Python 3 is required. Install using apt-get? [y/N]: '
    read -r reply
    case "$reply" in
        y|Y|yes|YES|Yes) ;;
        *) echo 'Installation cancelled.'; exit 1 ;;
    esac
    if ! command -v apt-get >/dev/null || ! command -v sudo >/dev/null; then
        echo 'apt-get or sudo unavailable; install Python 3 manually.' >&2
        exit 1
    fi
    sudo apt-get install -y python3
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else "Python 3.8 or newer is required.")'

# Reuse the utility's own interactive dependency and atd checks.
python3 "$source_file" check

mkdir -p -- "$bin_dir"
# Copy rather than symlink: pending at jobs refer to the stable installed path.
# Atomic replacement avoids partially written executables during an upgrade.
tmp="$(mktemp "$bin_dir/.agent-timer.XXXXXXXX")"
trap 'rm -f -- "$tmp"' EXIT
install -m 755 -- "$source_file" "$tmp"
mv -fT -- "$tmp" "$target"
trap - EXIT
printf '\n[OK] Installed %s\n' "$target"

add_posix_path() {
    local rc="$1"
    if [[ -f "$rc" ]] && grep -Fq '# Agent Timer: add user bin to PATH' "$rc"; then
        return
    fi
    printf '\n%s\n' '# Agent Timer: add user bin to PATH' >> "$rc"
    cat >> "$rc" <<'PATH_EOF'
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) export PATH="$HOME/.local/bin:$PATH" ;;
esac
PATH_EOF
    printf '[OK] Updated %s\n' "$rc"
}

case ":$PATH:" in
    *":$bin_dir:"*) echo '[OK] User bin directory is already on PATH.' ;;
    *)
        case "$shell_name" in
            bash|sh|'')
                # Bash reads only the first existing login startup file.
                login_rc="$HOME/.profile"
                if [[ -f "$HOME/.bash_profile" ]]; then
                    login_rc="$HOME/.bash_profile"
                elif [[ -f "$HOME/.bash_login" ]]; then
                    login_rc="$HOME/.bash_login"
                fi
                add_posix_path "$login_rc"
                add_posix_path "$HOME/.bashrc"
                ;;
            zsh)
                add_posix_path "${ZDOTDIR:-$HOME}/.zshrc"
                ;;
            fish)
                fish_config="${XDG_CONFIG_HOME:-$HOME/.config}/fish/conf.d"
                mkdir -p -- "$fish_config"
                printf '%s\n' 'fish_add_path --path "$HOME/.local/bin"' > "$fish_config/agent-timer.fish"
                printf '[OK] Updated %s\n' "$fish_config/agent-timer.fish"
                ;;
            *) echo '[WARNING] Unrecognized login shell; add ~/.local/bin to PATH manually.' ;;
        esac
        printf '\nTo use Agent Timer in your existing shell immediately:\n'
        if [[ "$shell_name" == fish ]]; then
            printf '%s\n' '  fish_add_path --path "$HOME/.local/bin"'
        else
            printf '%s\n' '  export PATH="$HOME/.local/bin:$PATH"'
        fi
        printf 'Or open a new terminal / SSH session.\n'
        ;;
esac
printf '\nLaunch: agent-timer\nHelp:   agent-timer --help\n'
