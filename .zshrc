# ---------------------------------------------------------------------------
#  Environment Variables and Path
# ---------------------------------------------------------------------------
# If you come from bash you might have to change your $PATH.
# export PATH=$HOME/bin:/usr/local/bin:$PATH

# Keep brew auto-update, but silence the env-hint footer it prints
export HOMEBREW_NO_ENV_HINTS=1

# ~/.colima/default/colima.yaml links into rc, and `colima start` would rewrite it in
# its own format (on the Studio the link is read-only, so the start fails instead).
export COLIMA_SAVE_CONFIG=0

# Keep PATH de-duplicated. Several dirs get prepended more than once (here, in
# ~/.zprofile, and by third-party installers), and a nested shell re-runs the lot,
# so without this they accumulate. Set before the first assignment to cover them all.
typeset -U path PATH

export PATH="$HOME/development/flutter/bin:$HOME/.local/bin:$PATH"

# ---------------------------------------------------------------------------
#  Completions, plugins & shell sugar (framework-free — no oh-my-zsh)
# ---------------------------------------------------------------------------

# Homebrew's completion functions, on fpath before compinit. Paths are
# hardcoded (Apple-Silicon / Intel) to avoid forking `brew --prefix` at startup.
for _d in /opt/homebrew/share/zsh/site-functions /usr/local/share/zsh/site-functions; do
  [[ -d $_d ]] && fpath=("$_d" $fpath)
done
unset _d

# Completion functions for CLIs that ship their own zsh completion generator but
# install via mise or uv — so they have no Homebrew site-functions/_<tool> file the way
# git/docker/npm do. Each is generated once into a cache dir on fpath. The
# generators run ONLY when a file is missing, so a normal startup forks nothing.
# Cobra/clap scripts bake in the tool's subcommands/flags, so after a major
# upgrade `rm ~/.zsh/completions/_<tool>` (or the whole dir) to refresh them.
_zcompcache=~/.zsh/completions
typeset -A _zcompgen=(
  just     'just --completions zsh'
  gh       'gh completion -s zsh'
  cf       'cf complete zsh'
  glab     'glab completion -s zsh'
  kubectl  'kubectl completion zsh'
  pnpm     'pnpm completion zsh'
  bun      'bun completions'
  deno     'deno completions zsh'
  lefthook 'lefthook completion zsh'
  railway  'railway completion zsh'
  sops     'sops completion zsh'
  tart     'tart --generate-completion-script zsh'
  rustup   'rustup completions zsh'
  cargo    'rustup completions zsh cargo'
  prat     'prat completion zsh'
  witr     'witr completion zsh'
)
for _t in "${(@k)_zcompgen}"; do
  [[ -e $_zcompcache/_$_t ]] && continue
  command -v "$_t" >/dev/null 2>&1 || continue
  mkdir -p $_zcompcache
  # Strip leading blank lines so the `#compdef` tag lands on line 1 (sops emits a
  # blank first line otherwise, which makes compinit skip it). Drop empties so a
  # failed generation retries next startup instead of caching a broken file.
  eval "${_zcompgen[$_t]}" 2>/dev/null | sed '/./,$!d' >| "$_zcompcache/_$_t"
  [[ -s $_zcompcache/_$_t ]] || rm -f "$_zcompcache/_$_t"
done
unset _t _zcompgen
[[ -d $_zcompcache ]] && fpath=("$_zcompcache" $fpath)
unset _zcompcache

# Completion styling (set before compinit)
zstyle ':completion:*' matcher-list 'm:{a-zA-Z}={A-Za-z}'
zstyle ':completion:*' menu select
zstyle ':completion:*' use-cache on
zstyle ':completion:*' cache-path ~/.zsh/cache

# compinit, but skip the slow security audit when the dump is fresh (<24h).
# The glob qualifier (#qNmh-24) = "exists and modified within the last 24 hours".
autoload -Uz compinit
if [[ -n ~/.zcompdump(#qNmh-24) ]]; then
  compinit -C
else
  compinit
fi
# Byte-compile the dump so future startups load the compiled .zwc instead of
# re-parsing ~51k of text. Done in a disowned background job so it never blocks
# the prompt; zsh auto-prefers the .zwc on the next shell once it's newer.
if [[ -s ~/.zcompdump && (! -s ~/.zcompdump.zwc || ~/.zcompdump -nt ~/.zcompdump.zwc) ]]; then
  { zcompile ~/.zcompdump } &!
fi

# git: `g` is the one oh-my-zsh git alias worth keeping; the rest of the git
# shortcuts (ca, co, ci, po, d, ...) live in ~/.gitconfig.
alias g='git'
github() {
  local url
  url=$(git remote get-url "${1:-origin}") || return
  url=${url%.git}
  case $url in
    git@*:*) url="https://${${url#git@}/://}" ;;
    ssh://*) url="https://${${url#ssh://}#*@}" ;;
    http*://*@*) url="https://${url#*@}" ;;
  esac
  open "$url"
}

# up N directories: `..` is built into zsh's cd, these add deeper hops
# (replaces oh-my-zsh's lost `...`/`....`/`.....` aliases).
alias ..='cd ..'
alias ...='cd ../..'
alias ....='cd ../../..'
alias .....='cd ../../../..'

# eza (ls replacement). When stdin is no terminal, eza without a path reads file
# names from it, and hangs if it never closes, as in an agent's shell.
unalias ls 2>/dev/null
function ls {
  if [[ -t 0 ]]; then eza -g "$@"; else command ls "$@"; fi
}
compdef ls=eza
alias ll='ls -l'
alias la='ls -la'
alias l='ls -lah'

# zoxide (smarter cd); the `j` alias for `z` is defined further down.
eval "$(zoxide init zsh)"

# extract <archive> ... — unpack common archive formats. Compact replacement
# for oh-my-zsh's extract plugin (which we no longer load).
extract() {
  setopt localoptions noautopushd
  (( $# )) || { echo "usage: extract <archive> [...]" >&2; return 1; }
  local f
  for f in "$@"; do
    [[ -f $f ]] || { echo "extract: '$f' is not a file" >&2; continue; }
    case "${f:l}" in
      *.tar.gz|*.tgz)         tar xzvf "$f" ;;
      *.tar.bz2|*.tbz|*.tbz2) tar xjvf "$f" ;;
      *.tar.xz|*.txz)         tar xJvf "$f" ;;
      *.tar.zst|*.tzst)       tar --zstd -xvf "$f" ;;
      *.tar)                  tar xvf "$f" ;;
      *.gz)                   gunzip -k "$f" ;;
      *.bz2)                  bunzip2 -k "$f" ;;
      *.xz)                   unxz -k "$f" ;;
      *.zst)                  unzstd -k "$f" ;;
      *.zip|*.jar|*.war)      unzip "$f" ;;
      *.rar)                  unrar x "$f" ;;
      *.7z)                   7z x "$f" ;;
      *) echo "extract: don't know how to extract '$f'" >&2 ;;
    esac
  done
}

# ---------------------------------------------------------------------------
#  Tool & Language Version Managers (mise)
# ---------------------------------------------------------------------------

# mise
eval "$(mise activate zsh)"

# Android SDK tools (only when the SDK is actually present)
if [[ -d "$ANDROID_HOME" ]]; then
  export PATH="$PATH:$ANDROID_HOME/emulator"
  export PATH="$PATH:$ANDROID_HOME/tools"
  export PATH="$PATH:$ANDROID_HOME/tools/bin"
  export PATH="$PATH:$ANDROID_HOME/platform-tools"
fi

# flutterfire CLI
export PATH="$PATH":"$HOME/.pub-cache/bin"

# ---------------------------------------------------------------------------
#  Custom Aliases and Settings
# ---------------------------------------------------------------------------
# Preferred editor for local and remote sessions
if [[ -n $SSH_CONNECTION ]]; then
  export EDITOR='vim'
elif command -v mvim >/dev/null 2>&1; then
  export EDITOR='mvim'
else
  export EDITOR='vim'
fi

unsetopt correct_all
setopt correct

setopt no_share_history
setopt inc_append_history
setopt append_history
setopt HIST_IGNORE_ALL_DUPS
setopt HIST_IGNORE_SPACE
setopt HIST_VERIFY
setopt EXTENDED_HISTORY

setopt AUTO_CD
setopt AUTO_PUSHD
setopt PUSHD_IGNORE_DUPS
setopt PUSHD_SILENT

# Custom function to search global history with fzf.
fzf-global-history-widget() {
    local selected
    [[ -r $HISTFILE ]] || return
    selected=$(
        sed 's/^: [0-9]*:[0-9]*;//' "$HISTFILE" \
            | awk '{ l[NR]=$0 } END { for (i=NR;i>=1;i--) if (!seen[l[i]]++) print l[i] }' \
            | fzf --no-sort --exact
    )
    BUFFER=$selected
    zle end-of-line
}

zle -N fzf-global-history-widget
bindkey '^R' fzf-global-history-widget

alias j="z"

alias n="neovide &"

# MacVim-only. `mvim` is the MacVim GUI launcher; also prefer MacVim's
# full-featured CLI vim for the terminal (Apple's /usr/bin/vim is stripped).
# MacVim ships either as a .app bundle (cask) under /Applications or as a
# Homebrew formula on PATH — handle both, else the `m` alias silently vanishes.
if [[ "$OSTYPE" == darwin* ]]; then
  if [[ -x /Applications/MacVim.app/Contents/bin/vim ]]; then
    alias vim="/Applications/MacVim.app/Contents/bin/vim"
    alias m="mvim"
  elif command -v mvim >/dev/null; then
    # Homebrew formula: mvim/vim are on PATH, but /usr/bin may shadow vim.
    [[ -x /opt/homebrew/bin/vim ]] && alias vim="/opt/homebrew/bin/vim"
    alias m="mvim"
  fi
fi

loadenv() {
  local envfile="${1:-.env}"
  if [[ -f "$envfile" ]]; then
    set -a && source "$envfile" && set +a
    echo "Loaded $envfile"
  else
    echo "File not found: $envfile"
    return 1
  fi
}

alias flt="flutter"
alias sm="slimemold"
alias sma="slimemold attach"
alias st="slimetrail"
alias sts="slimetrail search"

alias rc="cd ~/rc"
alias srcz="source ~/.zshrc"
alias zshrc="mvim ~/.zshrc"

# Inside kitty, route ssh through the kitten so xterm-kitty terminfo gets
# installed on the remote — otherwise prompt redraws produce garbled output.
# WezTerm uses TERM=xterm-256color by default, so no wrapper needed.
if [[ "$TERM" == "xterm-kitty" ]] && command -v kitten >/dev/null 2>&1; then
  alias ssh="kitten ssh"
fi

tailssh() {
  local tailscale_host
  case "${1-}" in
    mini) tailscale_host=100.65.206.80 ;;
    studio|studioadmin) tailscale_host=100.93.179.100 ;;
    *)
      print -u2 'Usage: tailssh mini|studio|studioadmin [command ...]'
      return 2
      ;;
  esac
  ssh -o "HostName=$tailscale_host" "$@"
}

mold() {
  local usage='Usage: mold attach [<name>] | mold go <name> [<topic>] | mold fork <name> [--new]'
  if (( $# == 0 )); then
    print -u2 $usage
    return 2
  fi
  local verb=$1 ssh_status
  shift
  case $verb in
    attach)
      # -q: an error from a port forward on this connection would be printed over the tmux screen.
      ssh -q -t studio slimemold attach "${(q)@}"
      ssh_status=$?
      (( ssh_status == 255 )) && print -u2 "mold: ssh failed; run 'ssh studio true' to see why"
      return $ssh_status
      ;;
    go)
      if (( $# == 0 )); then
        print -u2 $usage
        return 2
      fi
      local name=$1
      shift
      local -a topic
      [[ -n $* ]] && topic=("--topic=${(q)*}")
      ssh -o ClearAllForwardings=yes -t studio slimemold attach "${(q)name}" --side "${topic[@]}"
      ;;
    fork)
      if (( $# == 0 )); then
        print -u2 $usage
        return 2
      fi
      ssh -o ClearAllForwardings=yes -t studio slimemold attach "${(q)@}" --fork
      ;;
    *)
      print -u2 $usage
      return 2
      ;;
  esac
}

# Agent tooling (~/ac): PATH, the sandboxed claude/codex/opencode/pi wrappers,
# and the SOPS_* paths below them. Sourced first so anything here can override
# it — but do not redefine those four wrappers, or the sandbox stops applying.
[ -f ~/.airc ] && source ~/.airc

# `sops edit` shells out to $EDITOR and waits for it to exit. Plain `mvim`
# (our $EDITOR) spawns its GUI in the background and returns instantly, which
# makes sops think the user saved an empty file. Force a terminal nvim for
# sops specifically.
export SOPS_EDITOR=nvim

alias sec='sops edit $SOPS_SECRETS'
alias secx='sops-exec'
# The fleet's own store, on the Studio only.
[[ -f ~/fleet/secrets.yaml ]] && alias fleet-sec='sops edit ~/fleet/secrets.yaml'

# Dev helper functions (mksim, etc.)
[ -f ~/.devrc ] && source ~/.devrc

# Local config (not checked in)
[ -f ~/.zshrc.local ] && source ~/.zshrc.local

# ---------------------------------------------------------------------------
#  Tool-specific Completions (e.g. gcloud)
#  NOTE: It is recommended to install gcloud via Homebrew to manage this automatically.
# ---------------------------------------------------------------------------
# The next line updates PATH for the Google Cloud SDK.
if [ -f "$HOME/google-cloud-sdk/path.zsh.inc" ]; then . "$HOME/google-cloud-sdk/path.zsh.inc"; fi

# The next line enables shell command completion for gcloud.
if [ -f "$HOME/google-cloud-sdk/completion.zsh.inc" ]; then . "$HOME/google-cloud-sdk/completion.zsh.inc"; fi

# Apple-Silicon Homebrew keg-only libpq (path only exists on such machines)
[[ -d /opt/homebrew/opt/libpq/bin ]] && export PATH="/opt/homebrew/opt/libpq/bin:$PATH"

# increase resources for reliable watchman
ulimit -n 65536
ulimit -S -u "$(ulimit -Hu)"

# docker context use mac-mini

alias setdockerlocal='docker context use default && echo "✅ Docker now using LOCAL (MacBook)"'
alias setdockermini='docker context use mac-mini && echo "✅ Docker now using MAC MINI"'
alias dockerwhere='docker context show'

bindkey '^[b' backward-word  # ESC+b
bindkey '^[f' forward-word   # ESC+f

# pure: Homebrew's on the Studio (its site-functions is on fpath above), else the
# clone install.sh makes.

fpath+=("$HOME/.zsh/pure")
autoload -U promptinit; promptinit
prompt pure
# Newer Pure builds user@host into PROMPT, older versions into prompt_pure_state.
if (( UID )); then
  pure_ident='%F{$prompt_pure_colors[user]}%n%f%F{$prompt_pure_colors[host]}@%m%f'
  pure_badge='%B%K{magenta}%F{black} %n@%m %f%k%b'
  PROMPT=${PROMPT/"$pure_ident"/$pure_badge}
  [[ -n $prompt_pure_state[username] ]] && prompt_pure_state[username]=$pure_badge
  unset pure_ident pure_badge
fi

## [Completion]
## Completion scripts setup. Remove the following line to uninstall
[[ -f "$HOME/.dart-cli-completion/zsh-config.zsh" ]] && . "$HOME/.dart-cli-completion/zsh-config.zsh" || true
## [/Completion]

set_tab_title() {
  echo -ne "\033]0;${PWD##*/}\033\\"
}

precmd_functions+=(set_tab_title)

# In tmux, a shell can outlive the ssh connection whose forwarded agent socket
# it captured, leaving SSH_AUTH_SOCK dead. Repull tmux's value, but only when the
# current socket is dead — avoids needless forks and won't clobber a live agent.
if [[ -n "$TMUX" ]]; then
  refresh_ssh_auth_sock() {
    [[ -S "$SSH_AUTH_SOCK" ]] && return  # current socket alive -> leave it
    local line
    line=$(tmux show-environment SSH_AUTH_SOCK 2>/dev/null) || return
    [[ "$line" == SSH_AUTH_SOCK=/* ]] && export SSH_AUTH_SOCK="${line#SSH_AUTH_SOCK=}"
  }
  precmd_functions+=(refresh_ssh_auth_sock)
fi


# opencode
export PATH="$HOME/.opencode/bin:$PATH"

# The Mac Studio's deployed tools (studio-deploy <tool>) stay ahead of ~/.local/bin.
[[ -d /opt/bin ]] && path=(/opt/bin $path)

# The Studio's weekly system-upgrade (bin/system-upgrade): say so once it has run
# but not succeeded for 8 days.
_upgrade=/usr/local/var/studio-upgrade
if [[ -o interactive && -r $_upgrade/last-run ]]; then
  if [[ ! -e $_upgrade/last-success || -n $(find $_upgrade/last-success -mtime +8 2>/dev/null) ]]; then
    print -u2 "system-upgrade: no successful run in 8 days; last: $(<$_upgrade/last-run) (log: $_upgrade/upgrade.log)"
  fi
fi
unset _upgrade

# ---------------------------------------------------------------------------
#  zsh-autosuggestions + zsh-syntax-highlighting
# ---------------------------------------------------------------------------
# Sourced directly (no plugin framework). These MUST come last — after every
# custom ZLE widget and bindkey above — so syntax-highlighting can wrap them
# all. autosuggestions is sourced before syntax-highlighting.
# Homebrew's copy on the Studio, else the clone install.sh makes.
for _p in zsh-autosuggestions zsh-syntax-highlighting; do
  for _f in "/opt/homebrew/share/$_p/$_p.zsh" "$HOME/.zsh/$_p/$_p.zsh"; do
    [[ -f $_f ]] && { source "$_f"; break; }
  done
done
unset _p _f

autoload -U +X bashcompinit && bashcompinit
# vault ships no zsh completion — it completes itself via `complete -C`. Point at
# the mise shim rather than the versioned install path: that survives a pin bump
# and carries no username, so this file stays portable across machines.
[[ -x "$HOME/.local/share/mise/shims/vault" ]] && \
  complete -o nospace -C "$HOME/.local/share/mise/shims/vault" vault

# iTerm2 can start the saved login shell before consulting the pane profile.
if [[ $ZSH_EVAL_CONTEXT == file && -o login && -t 0 && -z ${ZSH_EXECUTION_STRING+x} &&
      $TERM_PROGRAM == iTerm.app && -n $ITERM_SESSION_ID && -z $SSH_CONNECTION && -z $TMUX &&
      -z $RC_ITERM_STARTUP_CHECKED && -x ~/.local/bin/iterm-agent-resume &&
      -f ~/.local/state/iterm-agent-resume/signing-key &&
      -S ~/Library/'Application Support'/iTerm2/private/socket ]]; then
  export RC_ITERM_STARTUP_CHECKED=1
  _iterm_resume_python=(~/Library/'Application Support'/iTerm2/uv/venvs/*/bin/python(Nom))
  if (( $#_iterm_resume_python )) && [[ -x $_iterm_resume_python[1] ]]; then
    "$_iterm_resume_python[1]" ~/.local/bin/iterm-agent-resume --shell-startup
  fi
  unset _iterm_resume_python
fi

# SaveWindowArrangement.py touches its heartbeat every 30s while connected to iTerm2.
# Checked from a shell at least two minutes old, so iTerm2's startup can't trip it, and
# a stale heartbeat must still be stale a minute later, so waking from sleep can't either.
if [[ -o interactive && $TERM_PROGRAM == iTerm.app && -z $SSH_CONNECTION && -z $TMUX &&
      -e ~/Library/'Application Support'/iTerm2/Scripts/AutoLaunch/SaveWindowArrangement.py ]]; then
  zmodload zsh/datetime
  zmodload -F zsh/stat b:zstat
  _saver_checked_at=0
  _saver_stale_since=
  _saver_warned=
  check_arrangement_saver() {
    local interval=$(( _saver_stale_since ? 60 : 300 ))
    (( SECONDS >= 120 && EPOCHSECONDS - _saver_checked_at >= interval )) || return
    _saver_checked_at=$EPOCHSECONDS
    local -a mtime
    if zstat -A mtime +mtime ~/.local/state/iterm-agent-resume/saver.heartbeat 2>/dev/null &&
        (( EPOCHSECONDS - mtime[1] < 180 )); then
      _saver_stale_since=
      _saver_warned=
      return
    fi
    if [[ -z $_saver_stale_since ]]; then
      _saver_stale_since=$EPOCHSECONDS
      return
    fi
    [[ -n $_saver_warned ]] && return
    _saver_warned=1
    print -u2 "iTerm2 arrangement saver is not running: window layouts are not being saved."
    print -u2 "  Start it: Scripts > AutoLaunch > SaveWindowArrangement. Log: ~/.local/state/iterm-agent-resume/saver.log"
  }
  precmd_functions+=(check_arrangement_saver)
fi
