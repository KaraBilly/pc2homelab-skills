# Integration test image for PC-to-Homelab.
#
# Debian-based, Python 3.12, deliberately WITHOUT PyYAML so the built-in
# restricted YAML parser is exercised (WorkBuddy's bundled Python behaves the
# same way). Host tooling mirrors a bare Linux server.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      util-linux \
      iproute2 \
      smartmontools \
      ethtool \
      procps \
      findutils \
      coreutils \
 && rm -rf /var/lib/apt/lists/*

# No PyYAML, no psutil: the skill must run on the standard library alone.
RUN python3 -c "import sys; assert sys.version_info >= (3, 9)"

WORKDIR /skill
