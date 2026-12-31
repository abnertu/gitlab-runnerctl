#!/usr/bin/env bash
# Runs as root in the demo guest, from the directory that holds this file.
# It installs runnerctl, a throwaway CA, a local HTTPS health endpoint, a local mirror
# with the manager image and the declarations. Arguments: the runnerctl source directory, the host-engine archive URL.
set -euo pipefail
source=$1 adapter=$2
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

python -m venv /opt/runnerctl
/opt/runnerctl/bin/pip install --quiet --disable-pip-version-check "$adapter" "$source"
ln -sf /opt/runnerctl/bin/runnerctl /usr/local/bin/runnerctl

# The CA key never leaves the guest, and the guest disk is deleted after the run.
install -d -m 0755 /opt/demo-health /etc/runnerctl
cd /opt/demo-health
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=Demo throwaway CA" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -keyout ca.key -out ca.crt 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=gitlab.demo.test" \
  -keyout server.key -out server.csr 2>/dev/null
printf '%s\n' 'subjectAltName=DNS:gitlab.demo.test' 'basicConstraints=CA:FALSE' \
  'extendedKeyUsage=serverAuth' >ext.cnf
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 30 \
  -extfile ext.cnf -out server.crt 2>/dev/null
chmod 600 ca.key server.key
install -m 0644 "$here/health.py" health.py

cat >/etc/systemd/system/demo-health.service <<'UNIT'
[Unit]
Description=Local HTTPS health endpoint of the demo

[Service]
ExecStart=/usr/bin/python3 /opt/demo-health/health.py /opt/demo-health/server.crt /opt/demo-health/server.key
Restart=always

[Install]
WantedBy=multi-user.target
UNIT
printf '127.0.0.1 gitlab.demo.test\n' >>/etc/hosts
systemctl daemon-reload
systemctl enable --quiet --now demo-health.service

install -m 0644 ca.crt "$here"/*.toml /etc/runnerctl/

# A mirror on the loopback address holds the manager image, so the recorded
# `reconcile` pulls the image without a download from Docker Hub.
image=$(/opt/runnerctl/bin/python -c 'from runnerctl.config import MANAGER_IMAGE; print(MANAGER_IMAGE)')
podman run --quiet --detach --network host --env REGISTRY_HTTP_ADDR=127.0.0.1:5000 \
  docker.io/library/registry:2.8.3 >/dev/null
podman pull --quiet "$image" >/dev/null
podman push --quiet --tls-verify=false --retry 5 "$image" "127.0.0.1:5000/${image#docker.io/}"
cat >/etc/containers/registries.conf.d/demo-mirror.conf <<'CONF'
[[registry]]
location = "docker.io"

[[registry.mirror]]
location = "127.0.0.1:5000"
insecure = true
CONF
for _ in {1..50}; do
  if curl --cacert ca.crt -fs -o /dev/null https://gitlab.demo.test/users/sign_in; then
    exit 0
  fi
  sleep 0.2
done
printf 'The health endpoint did not answer\n' >&2
exit 1
