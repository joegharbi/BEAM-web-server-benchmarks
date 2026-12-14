# A pretend second machine for the load tools (design note step 5): SSH server, Python with requests, OpenSSL for wrk2,
# iproute2 for a faked network delay (box.sh delay).
# The repository is mounted read-only at the same path, so the tools' commands are the same as on the laptop.
FROM debian:trixie-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends openssh-server python3 python3-requests libssl3t64 ca-certificates iproute2 \
 && rm -rf /var/lib/apt/lists/* && mkdir -p /run/sshd /root/.ssh
# the public key comes in at /keys/id.pub; sshd wants it owned by root with tight permissions
CMD ["sh", "-c", "cp /keys/id.pub /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys && exec /usr/sbin/sshd -D -e -o PasswordAuthentication=no"]
