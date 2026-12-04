FROM node:22-bookworm-slim@sha256:de170b39439eb0e5a3444ad7d60b015614a381e10fecae2e30ec9e735122f38d
# The slim base lacks system trust roots. Use Node's bundled roots to bootstrap APT over HTTPS.
RUN node -p "require('node:tls').rootCertificates.join('\n')" > /tmp/apt-ca.pem \
    && sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::https::CaInfo=/tmp/apt-ca.pem update \
    && apt-get -o Acquire::https::CaInfo=/tmp/apt-ca.pem install -y --no-install-recommends \
    ca-certificates git python3 zstd rsync jq sqlite3 ripgrep less openssh-client procps \
    && apt-get clean && rm -f /tmp/apt-ca.pem
