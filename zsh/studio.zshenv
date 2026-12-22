# The Mac Studio shared user's ~/.zshenv (install.sh links it), which install.sh and
# studio-deploy also source: `ssh studio <cmd>` and non-login shells start with only
# /usr/bin:/bin:/usr/sbin:/sbin. POSIX sh, for those bash scripts.
# Each one goes in front, so the last wins: the deployed tools (studio-deploy <tool>) beat ~/.local/bin.
for _d in /opt/homebrew/sbin /opt/homebrew/bin "${MISE_SYSTEM_DATA_DIR:-/usr/local/share/mise}/shims" "$HOME/.local/bin" /opt/bin; do
  case ":$PATH:" in
    *":$_d:"*) ;;
    *) if [ -d "$_d" ]; then PATH="$_d:$PATH"; fi ;;
  esac
done
unset _d
export PATH
# ~/.colima/default/colima.yaml links to the deploy-owned copy, which `colima start` would rewrite.
export COLIMA_SAVE_CONFIG=0
# The deploy pins claude, pi, opencode and agy; these stop their own updates and checks for a newer release.
export DISABLE_UPDATES=1
export PI_SKIP_VERSION_CHECK=1
export OPENCODE_DISABLE_AUTOUPDATE=1
export AGY_CLI_DISABLE_AUTO_UPDATE=true
# A forwarded agent socket dies with its ssh connection, while tmux panes and what runs in them
# keep its path. A terminal login over ssh points a fixed path at its live socket and uses that.
_s="$HOME/.local/state/ssh-agent/current"
if [ -n "${SSH_TTY:-}" ] && [ -z "${TMUX:-}" ] && [ -S "${SSH_AUTH_SOCK:-}" ] && [ "$SSH_AUTH_SOCK" != "$_s" ]; then
  mkdir -p "${_s%/*}" && ln -sfn "$SSH_AUTH_SOCK" "$_s" && export SSH_AUTH_SOCK="$_s"
fi
unset _s
