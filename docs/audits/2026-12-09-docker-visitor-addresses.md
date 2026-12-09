# Docker / Podman: does the container see the visitor's real address?

Studio treats loopback and private addresses as **local** for sign-in (`starr_studio/auth.py`: `is_local`, `Caller.local`). When every visitor appears as a private/gateway address, a fresh install accepts anyone who can reach the port.

This note records what each runtime passes through to the container for **published ports** (`-p` / `compose` `ports:`), with sources and what we tested locally.

## Summary table

| Setup | Real visitor address visible? | Notes |
| --- | --- | --- |
| **Rootful Docker on Linux, IPv4, remote/LAN client** | **Yes** (typical) | Kernel DNAT (`iptables`/`nftables`); destination rewritten, source kept. [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/) |
| **Rootful Docker on Linux, IPv4, client on same host via `127.0.0.1`** | **No** | `docker-proxy` (userland proxy) accepts and re-connects; container sees bridge gateway (e.g. `172.17.0.1`). [RunBook: userland proxy](https://runbook.academy/courses/docker/lessons/docker-published-ports-userland-proxy/) |
| **Rootful Docker on Linux, IPv6 host → IPv4-only bridge, `userland-proxy=true` (default)** | **No** | Proxy maps IPv6 to container IPv4; source becomes gateway. [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/), [moby discussion](https://github.com/netbirdio/netbird/discussions/7027), [ipSpace IPv6 blog](https://blog.ipspace.net/kb/DockerSvc/50-ipv6/) |
| **Rootful Docker on Linux, IPv6 with IPv6 on bridge + ip6tables DNAT** | **Yes** (IPv6 clients) | Enable IPv6 on the network; avoids userland proxy for forwarded IPv6. [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/) |
| **Docker Desktop (Mac / Windows)** | **No** | Backend relays published ports into the Linux VM; container sees an internal address (e.g. `192.168.65.1`). [Docker Desktop networking](https://docs.docker.com/desktop/features/networking/), [roadmap #157](https://github.com/docker/roadmap/issues/157) |
| **Rootless Docker, RootlessKit `builtin` port driver (default)** | **Often no** | Without source-IP transparency + `userland-proxy: false`, gateway/internal address. **Yes** for remote TCP since RootlessKit v3.0 with `userland-proxy: false`. [Rootless troubleshoot](https://docs.docker.com/engine/security/rootless/troubleshoot/), [RootlessKit port drivers](https://github.com/rootless-containers/rootlesskit/blob/master/docs/port.md) |
| **Rootless Docker, RootlessKit `slirp4netns` port driver** | **Yes** | Slower; propagates source IP. Set `DOCKERD_ROOTLESS_ROOTLESSKIT_PORT_DRIVER=slirp4netns`. [moby PR #41146](https://github.com/moby/moby/pull/41146), [RootlessKit port.md](https://github.com/rootless-containers/rootlesskit/blob/master/docs/port.md) |
| **Rootless Docker, `pasta` network + `implicit`/`pesto` port** | **Yes** | Experimental; needs recent passt. [Rootless troubleshoot](https://docs.docker.com/engine/security/rootless/troubleshoot/) |
| **Rootless Podman, default `pasta` (single container)** | **Yes** | Port forwarding preserves source IP per Podman docs. [podman network options](https://docs.podman.io/en/v5.8.1/markdown/podman-pod-create.1.html) |
| **Rootless Podman, `slirp4netns` + `port_handler=slirp4netns`** | **Yes** | Not for user-defined bridge networks. Same doc |
| **Rootless Podman, bridge + default `rootlessport`** | **Unreliable** | Userspace proxy; remote TCP may preserve IP when nft/iptables available; loopback/same-host often rewritten. [Podman basic networking tutorial](https://github.com/containers/podman/blob/main/docs/tutorials/basic_networking.md), [containers.conf `rootless_port_forwarder`](https://github.com/containers/container-libs/blob/main/common/docs/containers.conf.5.md) |
| **Rootless Podman, bridge + `rootless_port_forwarder=pasta`** | **Yes** (experimental) | Kernel-level pesto/pasta forwarding. [Podman PR #28478](https://github.com/containers/podman/pull/28478) |

## Local tests

Environment: **rootful Docker 29.9.2** on **Linux (WSL2)**. Bridge `172.17.0.0/16`, gateway `172.17.0.1`. `EnableUserlandProxy: true`. Bridge **IPv6 disabled**.

Throwaway container: `python:3.12-alpine` with `python -m http.server`, published `-p 19998:8000`.

| Client connected to | Address logged inside container |
| --- | --- |
| `http://127.0.0.1:19998/` (same host, loopback) | `172.17.0.1` (bridge gateway) |
| `http://172.26.46.247:19998/` (host's LAN address on WSL) | `172.26.46.247` (real client) |

Interpretation: on this stack, **LAN clients keep their address**; **loopback via published port does not**. Setups that relay *all* traffic (Docker Desktop, some rootless proxies) behave like the loopback case for every visitor.

Throwaway containers were removed after the test.

## Product implication

Do not promise “internet refused” on Docker without checking. Users should set sign-in (or `STUDIO_ALLOW_LOCAL=false`) before exposing the port when Settings → General shows the same private address from more than one device.