#!/usr/bin/env bash
# Create a new memserv instance for one business on this host.
#   new-instance.sh NAME PORT [--allow-host HOST:PORT ...]
# Creates: user memserv (once), /srv/memserv/NAME/store (git), /var/lib/memserv/NAME (state),
# /etc/memserv/NAME.env, a systemd drop-in, and an admin token written to /root/memserv-NAME-admin-token (0600).
# The token is never printed. Run as root, after the wheel is installed in /opt/memserv/venv.
set -euo pipefail
NAME="${1:?name}"; PORT="${2:?port}"; shift 2
[[ "$NAME" =~ ^[a-z][a-z0-9-]{1,30}$ ]] || { echo "name must be lowercase letters, digits, dashes"; exit 2; }
[[ "$PORT" =~ ^[0-9]+$ ]] || { echo "port must be a number"; exit 2; }
[[ -e /etc/memserv/$NAME.env ]] && { echo "instance $NAME already exists"; exit 3; }
ss -ltn "( sport = :$PORT )" | grep -q LISTEN && { echo "port $PORT is in use"; exit 3; }
IP="$(tailscale ip -4 | head -1)"; [[ -n "$IP" ]] || { echo "no tailscale address"; exit 4; }
HOSTS="$IP:$PORT,$(hostname):$PORT"
while [[ "${1:-}" == "--allow-host" ]]; do HOSTS="$HOSTS,$2"; shift 2; done

id memserv &>/dev/null || useradd --system --home /srv/memserv --shell /usr/sbin/nologin memserv
install -d -o memserv -g memserv -m 0750 "/srv/memserv/$NAME/store" "/var/lib/memserv/$NAME"
install -d -m 0755 /etc/memserv
git -C "/srv/memserv/$NAME/store" init -q 2>/dev/null || runuser -u memserv -- git -C "/srv/memserv/$NAME/store" init -q
cat > "/etc/memserv/$NAME.env" <<ENV
MEMSERV_VAULT=/srv/memserv/$NAME/store
MEMSERV_STATE=/var/lib/memserv/$NAME
MEMSERV_BIND=$IP
MEMSERV_PORT=$PORT
MEMSERV_ALLOWED_HOSTS=$HOSTS
ENV
chmod 0640 "/etc/memserv/$NAME.env"; chgrp memserv "/etc/memserv/$NAME.env"
D="/etc/systemd/system/memserv@$NAME.service.d"; install -d "$D"
printf '[Service]\nUser=memserv\nGroup=memserv\nReadWritePaths=/srv/memserv/%s\n' "$NAME" > "$D/instance.conf"
D2="/etc/systemd/system/memserv-snapshot@$NAME.service.d"; install -d "$D2"
printf '[Service]\nUser=memserv\nGroup=memserv\nReadWritePaths=/srv/memserv/%s\n' "$NAME" > "$D2/instance.conf"
chown -R memserv:memserv "/srv/memserv/$NAME" "/var/lib/memserv/$NAME"
systemctl daemon-reload
# admin token: created as the service user so the token file is owned correctly, written to a 0600 file, never echoed
TF="/root/memserv-$NAME-admin-token"
( set -a; . "/etc/memserv/$NAME.env"; set +a
  runuser -u memserv -- env $(grep -v '^$' "/etc/memserv/$NAME.env" | tr '\n' ' ') \
    /opt/memserv/venv/bin/memserv token create admin --read '**' --write '**' --max-visibility private --admin > "$TF" )
chmod 0600 "$TF"
systemctl enable --now "memserv@$NAME.service" "memserv-snapshot@$NAME.timer"
sleep 3; curl -s -m 5 "http://$IP:$PORT/v1/health"; echo
echo "instance $NAME up on $IP:$PORT; admin token in $TF (mode 0600, not shown)"
