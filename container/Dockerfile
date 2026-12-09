# Build from the repo root: docker build -f container/Dockerfile .
FROM quay.io/centos/centos:stream9@sha256:712c1f756bf584e0cdb32c8455040904dee860b4b06167aa6c8bebabd34a7b39

ARG CEPH_VERSION=20.2.5
ARG PLACEMENTOPTIMIZER_SHA256=bc7be31da57bed90672c37ba7e1db2f9a387a4446447a28766097fa89d2941ae

LABEL org.opencontainers.image.source="https://github.com/lhns/ceph-balancer" \
      org.opencontainers.image.description="JJ ceph-balancer (placementoptimizer.py) with a gated apply loop, for a cephadm custom container" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

# ceph-common needs liboath, thrift and lttng-ust from EPEL (and some libs from CRB)
RUN dnf install -y dnf-plugins-core epel-release \
 && dnf config-manager --set-enabled crb \
 && printf '%s\n' \
      '[ceph]' \
      'name=Ceph packages for x86_64' \
      "baseurl=https://download.ceph.com/rpm-${CEPH_VERSION}/el9/x86_64" \
      'enabled=1' \
      'gpgcheck=1' \
      'gpgkey=https://download.ceph.com/keys/release.asc' \
      > /etc/yum.repos.d/ceph.repo \
 && dnf install -y --setopt=install_weak_deps=False \
      "ceph-common-2:${CEPH_VERSION}-0.el9" jq time util-linux procps-ng \
 && dnf clean all \
 && rm -rf /var/cache/dnf

# uid/gid 41167: cephadm runs a custom container as the image user, and /etc/ceph of an _admin host holds a
# root-only admin keyring; the balancer keyring is owned by 41167, mode 0400
RUN groupadd -g 41167 balancer \
 && useradd -u 41167 -g 41167 -M -d /tmp -s /sbin/nologin balancer \
 && install -d -o 41167 -g 41167 /var/lib/ceph-balancer /var/lib/ceph-balancer/runs

COPY placementoptimizer.py /usr/local/lib/ceph-balancer/placementoptimizer.py
COPY container/gates.sh /usr/local/lib/ceph-balancer/gates.sh
COPY container/cycle.sh /usr/local/bin/jj-cycle
COPY container/runner.sh /usr/local/bin/jj-runner
COPY container/ceph-via-mon.py /usr/local/bin/ceph
RUN chmod 0755 /usr/local/lib/ceph-balancer/gates.sh /usr/local/bin/jj-cycle /usr/local/bin/jj-runner /usr/local/bin/ceph \
 && chmod 0644 /usr/local/lib/ceph-balancer/placementoptimizer.py \
 && echo "${PLACEMENTOPTIMIZER_SHA256}  /usr/local/lib/ceph-balancer/placementoptimizer.py" | sha256sum -c - \
 && ceph --version | tee /dev/stderr | grep -q "ceph version ${CEPH_VERSION} " \
 && test "$(command -v ceph)" = /usr/local/bin/ceph \
 && python3 -c "import inspect, ceph_argparse; assert \"'mon-mgr'\" in inspect.getsource(ceph_argparse.send_command)" \
 && python3 --version \
 && jq --version && /usr/bin/time --version && flock --version | head -n 1

# fixed hash seed: the balancer breaks ties in the iteration order of string sets, so without it every run on the
# same state picks a different (equally valid) plan, and a manual run can't reproduce a cycle
ENV HOME=/tmp \
    PYTHONHASHSEED=0 \
    CEPH_ARGS="--name client.balancer --keyring /etc/ceph/ceph.client.balancer.keyring"
USER 41167:41167
ENTRYPOINT ["/usr/local/bin/jj-runner"]
