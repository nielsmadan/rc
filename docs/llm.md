# LLM host (`llm` profile)

A Linux machine with an NVIDIA GPU that serves an OpenAI-compatible API to the fleet over Tailscale. Hosts live in `llm/hosts/<name>/`; today the only one is `gx10`, the ASUS Ascent GX10 (DGX OS). The machine's setup history, measurements and open steps live in the notes vault (`work/localllm/gx10-setup.md`); this file is how the repo side works.

## What runs

- **`llm.service`**: `docker compose up` in `/srv/llm`. `llm/compose.yaml` is shared by every host: the nginx proxy (`llm/nginx.conf`), its port bindings and the `br-llm` network. It includes `engine.yaml`, the host's `llm/hosts/<name>/engine.yaml`, which defines one service named `engine` that nginx proxies to on port 8000. On the GX10 that is vLLM (pinned image digest and model revision) as the `vllm` system user, all capabilities dropped. nginx publishes on the Tailscale address and `127.0.0.1`, port 8000, and passes only `/v1/{chat/completions,completions,models,messages,messages/count_tokens,responses}` and `/health`; vLLM's other routes (`/invocations`, `/pause`, `/update_weights`, ...) have no authentication, so they get 404. The unit waits for the Tailscale address and restarts on failure.
- **`llm-router.service`** (hosts with `llm/hosts/<name>/router.yaml`): `docker compose up` in `/srv/llm/router`, compose project `llm-router` (`llm/router/`). Three containers:
  - `tailscale`: its own node, `llm-router`, tagged `tag:llm-router`, in userspace mode with no capabilities. Its state lives in `/srv/llm/router/tailscale`. In userspace mode tailnet connections reach only listeners on this container's localhost.
  - `gate`: nginx in the `tailscale` container's network namespace, on `127.0.0.1:4000`. It passes only `/v1/{chat/completions,messages,messages/count_tokens,models}` and `/health/liveliness` to LiteLLM; LiteLLM's key, config and admin routes get 404.
  - `litellm`: the LiteLLM proxy (LTS line, `non_root` image, pinned by digest, cosign-verified), one worker, no database, so only the master key and the config's models exist. The config is the host's `router.yaml`, installed as `/srv/llm/router/config.yaml`. It reaches vLLM through the main project's nginx (`llm-proxy:8080`) on `llm-front`, an internal network that `llm-install` creates once and both projects use as external, so neither project's `down` removes it. Message logging, telemetry, the admin UI and the API docs are off.

  Models on the GX10: `qwen3.8-flash-next` goes to vLLM only, with no cap (vLLM queues). `qwen3.8-flash` goes to vLLM with at most 3 requests in flight; the rest go straight to OpenRouter's `qwen/qwen3.8-flash` (`qwen3.8-flash-hosted`), with no retries. `/v1/messages` is passed to vLLM's own Anthropic endpoint untranslated (`supported_endpoints`). The router's node accepts connections and opens none: the policy gives `tag:llm-router` no grants as a source.
- **`/etc/llm/router.env`** (root, 0600): `LITELLM_MASTER_KEY` (generated on the first run, `sk-` prefixed; clients read it as `LLM_ROUTER_KEY`), `OPENROUTER_API_KEY` (a separate key with a monthly limit) and `TS_AUTHKEY` (a tagged, non-ephemeral auth key, needed only until the node has logged in). `llm-install` starts the router once the OpenRouter key and either the auth key or a logged-in state are there; edit it with `sudoedit` and re-run. After changing a key in it, `sudo systemctl restart llm-router`.
- **`llm-egress.service`**: loads `llm/egress.nft`, table `inet llm_egress`. No new connections from the host or its containers to the home network (RFC 1918, link-local, ULA, multicast, IPv6 reached on-link whatever the prefix, and tailnet addresses in 100.64.0.0/10, which belong on `tailscale0` and would otherwise leave by the LAN default route while tailscaled is down; Tailscale's IPv6 range is ULA), except DNS and DHCP to the router, ping to the router, mDNS, and tailscaled's port 41641. It also drops new LAN connections to published container ports. Rejects are logged as `llm-egress-drop`. It does not stop root.
- **`/etc/llm/llm.env`** (root, 0600): `TS_IP`, the `vllm` IDs, and `VLLM_API_KEY`, generated on the first run and never printed. Clients read the same key from `GX10_API_KEY` in their own secrets.
- **`/etc/llm/host`**: the host name, written by `--host` on the first run; it picks `llm/hosts/<name>/engine.yaml`.
- **`/etc/llm/egress-local.nft`**: the machine's `LAN_IFS`, `ROUTER4`, `ROUTER_LL` and `ROUTER_IID`, written from the routes on the first run and kept out of this public repo. When the router or the interfaces change (another network, a cable, the CX7), delete it and re-run `llm-install`, which detects it again and reloads the block; after a hand edit, run `systemctl reload llm-egress`. `ROUTER_LL` must be the router's current link-local address or IPv6 internet stops; IPv4 keeps working.
- NetworkManager's connected LAN connections get `ipv6.ignore-auto-dns yes`: the router keeps advertising its DNS address from the previous IPv6 prefix, which changes daily, and `systemd-resolved` got stuck on it (SERVFAIL for everything). DNS goes to the router's IPv4 address instead. A connection that comes up later (a new cable) needs another `llm-install` run. Without NetworkManager (WSL2) this step is skipped, and `egress-local.nft` must be written by hand before the first run, since route detection needs `nmcli` and an IPv6 default route.

## Install and update

The machine runs a root-owned checkout at `/opt/rc`, so nothing the login user or an agent can write runs as root.

```
sudo git clone https://github.com/nielsmadan/rc /opt/rc
sudo /opt/rc/bin/llm-install --check --profile llm --host gx10
sudo /opt/rc/bin/llm-install --profile llm --host gx10
```

Prerequisites: Docker with the NVIDIA runtime (DGX OS ships both), nftables, Tailscale logged in, and NetworkManager where there is one. The first start downloads the vLLM image and the model; follow it with `journalctl -u llm -f`.

After a push: `sudo git -C /opt/rc pull --ff-only && sudo /opt/rc/bin/llm-install --check`, then without `--check`. It installs only files that differ, reloads the egress table when it changed, and restarts `llm.service` only when `compose.yaml`, the host's `engine.yaml`, `nginx.conf`, the unit, the Tailscale address or the `llm-front` network changed (pulling images only for a compose or engine change). The router restarts on its own files and unit only, never with vLLM, and pulls on a compose change or when it is not running yet. Test a change from a clone first: `llm-install` takes its files from the checkout it runs from.

Check with the key: `sudo bash /opt/rc/llm/test-with-key.sh`. Undo the egress block: `sudo systemctl disable --now llm-egress`.

Tests: `python3 bin/test_llm_install.py` (stubs for systemctl, nmcli, ip, docker, nft and the rest, runs on the Mac).

A new host: add `llm/hosts/<name>/engine.yaml` with a service named `engine` that listens on port 8000 on the `llm` network and serves the OpenAI API; keep the image pinned by digest for that host's architecture. Machines installed before hosts existed record theirs with one `--host` run.

## Gotchas

- Hugging Face's Xet downloader stalled twice on an idle connection with no timeout during the first model download; `HF_HUB_DISABLE_XET=1` in the compose file makes it plain HTTPS, which times out and resumes.
- `llm-install` retires the earlier `gx10-egress.service` (`/etc/gx10-egress.nft`, table `gx10_egress`) after `llm_egress` is loaded, so there is no gap.
- The router's Tailscale port mapping (NAT-PMP/PCP 5351, UPnP 1900/49000) is blocked on purpose; direct paths rely on hole punching.
