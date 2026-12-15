#!/usr/bin/env bash
# Make sure the codespace's Docker-in-Docker daemon is running (D31).
#
# testbed/kind/cluster.yaml bind-mounts the host path /run/containerd/containerd.sock into the
# kind nodes (the original D2 plumbing; unused since chaos-daemon reads the in-node socket).
# On the laptop that path is the system containerd socket. In a codespace it does not exist,
# so docker creates an empty DIRECTORY there; after the codespace restarts, dockerd sees that
# path, tries to use it as an external containerd, and exits ("containerd.sock: connection
# refused"). Remove the stale directory and start the daemon again.
set -uo pipefail

docker info >/dev/null 2>&1 && exit 0

if [ -d /run/containerd/containerd.sock ]; then
  sudo rm -rf /run/containerd/containerd.sock
  echo "[ensure-docker] removed the stale /run/containerd/containerd.sock directory"
fi

sudo /usr/local/share/docker-init.sh >/dev/null 2>&1 &
for _ in $(seq 1 30); do
  if docker info >/dev/null 2>&1; then
    echo "[ensure-docker] docker is running"
    exit 0
  fi
  sleep 2
done
echo "[ensure-docker] FAIL: docker did not start; see /tmp/dockerd.log" >&2
exit 1
