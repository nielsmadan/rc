# Secrets (SOPS + age)

What the store is for, what may go in it, and how nested agents get credentials are in
`AGENTS.md` § Secrets management. This doc covers how the pieces fit together and the
day-to-day procedures.

## Architecture

- **`.sops.yaml`** (repo root) — SOPS creation rules. Lists allowed age recipients (public keys, one per Mac). Plaintext, committed.
- **`secrets/secrets.yaml`** (repo) — encrypted YAML. Variable names are visible (diff-friendly); values are AES-256-GCM ciphertext, decryptable only by listed recipients. Committed.
- **`secrets/secrets-mini.yaml`** (repo) — encrypted YAML scoped to the Mac mini only (its recipient list in `.sops.yaml` is deliberately limited to the mini's age key). Holds secrets that should not exist on any other machine. When adding a new Mac to `.sops.yaml`, **do not** add it as a recipient of `secrets-mini.yaml` — leave that file's recipient list alone.
- **`SOPS_AGE_KEY_FILE`** / **`SOPS_SECRETS`** — set in `~/ac/.airc.d/04-sops.zsh`, which `.zshrc` picks up when it sources `~/.airc`. macOS' default location for SOPS is `~/Library/Application Support/sops/age/keys.txt` (path with spaces); we use the cleaner XDG location.
- **CLI wrappers** invoke each tool through `sops-exec` (`~/ac/bin/sops-exec`, linked into `~/.local/bin`), which wraps `sops exec-env` so keys land only in that subprocess. `~/ac` owns the agent wrappers (`claude`, `codex`, `opencode`, `pi`). It is a script, not a shell function, so launchers that never read `.zshrc` can reach it.
- **HTTP-based MCP servers** (e.g. Jina, Todoist) in `~/.claude.json` use `${ENV_VAR}` headers; Claude Code interpolates those at startup. Since our `claude` wrapper goes through `sops exec-env`, Claude Code receives the env var. The parent shell does not.
- **stdio MCP servers** with env-var deps can use `command: "sops"` `args: ["exec-env", "<repo>/secrets/secrets.yaml", "--", "<server>"]` directly, so even Claude Code's own process never sees their keys.

Which env-var slot fits a new variable, `sops-exec` included, is in [env-vars.md](env-vars.md).

## Fresh-machine bootstrap

1. Clone the repo and run `install.sh` — generates an age identity at `~/.config/sops/age/keys.txt` if missing and prints the public key.
2. On a Mac that already decrypts: append the new public key to `.sops.yaml`, then `sops updatekeys ~/rc/secrets/secrets.yaml`. Commit + push.
3. On the new Mac: `git pull`. Verify with `sops -d --extract '["JINA_API_KEY"]' ~/rc/secrets/secrets.yaml`.

## Adding a new secret

1. `sops edit ~/rc/secrets/secrets.yaml` — opens `$EDITOR` (mvim) on plaintext.
2. Add a line: `OPENAI_API_KEY: sk-xxx`. Save & exit; SOPS re-encrypts in place.
3. `git add secrets/secrets.yaml && git commit && git push` so other Macs can pull.
4. If the new env var is referenced by a CLI tool that doesn't auto-receive env from the wrappers, add a wrapper function in `.zshrc`.

## Rotation

`sops edit ~/rc/secrets/secrets.yaml`, change the value, save. Commit + push. No restart needed; SOPS reads the file each call. The entry's old ciphertext disappears from the file (history lives in `git log`).

## Migration status

Keys still in `~/.airc` work via the legacy plain-env path. Once a key is in `secrets.yaml` and verified via `sops -d --extract`, remove the corresponding `export` line from `~/.airc` so it's not duplicated in shell env.

## Personal-life secrets

The file at `~/syncthing/keepass/dev-secrets.kdbx` is left in place for personal-life secrets browsed via KeePassXC (different security/UX posture from dev secrets).
