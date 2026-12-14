#!/bin/sh
# The client box: a pretend second machine for the load tools, as a container on this laptop (design note step 5).
#
#   experiments/load-tools/client-box/box.sh up       build and start it; prints the run.py options to use
#   experiments/load-tools/client-box/box.sh down     stop and remove it, and its network
#   experiments/load-tools/client-box/box.sh delay 5 1   fake a slower network: 5 ms more each way out of the box,
#                                                        1 ms jitter (tc netem); round trips grow by about 5 ms
#   experiments/load-tools/client-box/box.sh delay off   back to the plain network
#
# Own network (wseb-client, 172.31.250.0/24): the box is 172.31.250.2, the laptop 172.31.250.1. CPUs 1 and 5 (the
# tool CPUs). SSH key in ~/.cache/wseb-client-box (made once, never in the repository). Nothing is installed on the
# laptop. Like a real client it has none of the repository: run.py copies the tools in before the runs. Native (non-Docker) servers: the laptop's firewall (ufw, incoming DROP) blocks the box from their port;
# Docker's published ports pass. Allow it while testing, e.g.  sudo ufw allow from 172.31.250.0/24 to any port 8001
# (and  sudo ufw delete allow from 172.31.250.0/24 to any port 8001  afterwards). What it cannot show: the box runs on the laptop, so the tools' CPU and energy still land in the laptop's
# numbers; only a real second machine takes them out.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
KEYS="$HOME/.cache/wseb-client-box"
NAME=wseb-client-box
NET=wseb-client
case "$1" in
  up)
    mkdir -p "$KEYS"
    [ -f "$KEYS/id" ] || ssh-keygen -q -t ed25519 -N "" -C "$NAME" -f "$KEYS/id"
    cp "$KEYS/id.pub" "$KEYS/id.pub.box"            # the only file the box sees
    docker network inspect "$NET" >/dev/null 2>&1 || \
      docker network create --subnet 172.31.250.0/24 --gateway 172.31.250.1 "$NET" >/dev/null
    docker build -q -t "$NAME" "$HERE" >/dev/null
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker run -d --name "$NAME" --cap-add NET_ADMIN --network "$NET" --ip 172.31.250.2 --cpuset-cpus 1,5 \
      --ulimit nofile=100000:100000 -v "$KEYS/id.pub.box:/keys/id.pub:ro" "$NAME" >/dev/null
    for i in 1 2 3 4 5 6 7 8 9 10; do
      ssh -i "$KEYS/id" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
          -o LogLevel=ERROR root@172.31.250.2 true 2>/dev/null && break
      sleep 1
    done
    echo "client box up: root@172.31.250.2 (CPUs 1,5), the laptop is 172.31.250.1 from there"
    echo "run.py options:  --client ssh:root@172.31.250.2 --ssh-key $KEYS/id   (the server address is found)"
    ;;
  down)
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
    echo "client box removed"
    ;;
  delay)
    if [ "$2" = off ]; then
      docker exec "$NAME" tc qdisc del dev eth0 root 2>/dev/null || true
      echo "client box: plain network"
    else
      docker exec "$NAME" tc qdisc replace dev eth0 root netem delay "${2:?ms}ms" "${3:-0}ms"
      echo "client box: ${2} ms more delay out of the box, ${3:-0} ms jitter"
    fi
    ;;
  *) echo "usage: $0 up|down|delay MS [JITTER_MS]|delay off"; exit 1 ;;
esac
