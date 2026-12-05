#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
[ "$(pwd -P)" = /opt/shiritori ] || { echo 'Install repository at /opt/shiritori (or adapt unit WorkingDirectory and paths)' >&2; exit 1; }
install -d -m 700 /etc/shiritori
uid=$(stat -c %u .); gid=$(stat -c %g .)
[ "$uid" != 0 ] || { echo 'Repository should be owned by the deployment user, not root' >&2; exit 1; }
install -m 644 deploy/systemd/shiritori-monitor.* deploy/systemd/shiritori-monitor-test.service /etc/systemd/system/
for service in shiritori-monitor shiritori-monitor-test; do
    install -d -m 755 "/etc/systemd/system/$service.service.d"
    printf '[Service]\nUser=%s\nGroup=%s\n' "$uid" "$gid" > "/etc/systemd/system/$service.service.d/identity.conf"
done
interval=$(sed -n 's/^MONITOR_INTERVAL_SECONDS=//p' .env | tail -1); interval=${interval:-60}
case "$interval" in *[!0-9]*|'') exit 1;; esac
[ "$interval" -ge 30 ] && [ "$interval" -le 3600 ]
install -d -m 755 /etc/systemd/system/shiritori-monitor.timer.d
printf '[Timer]\nOnUnitActiveSec=\nOnUnitActiveSec=%ss\n' "$interval" > /etc/systemd/system/shiritori-monitor.timer.d/interval.conf
if [ "${1:-}" = --offsite ]; then
    command -v restic >/dev/null
    test -s /etc/shiritori/offsite.env
    install -m 644 deploy/systemd/shiritori-offsite.* /etc/systemd/system/
    printf '[Service]\nEnvironment=MONITOR_OFFSITE_ENABLED=1\n' > /etc/systemd/system/shiritori-monitor.service.d/offsite.conf
fi
systemctl daemon-reload
systemctl enable --now shiritori-monitor.timer
systemctl restart shiritori-monitor.timer
if [ "${1:-}" = --offsite ]; then systemctl enable --now shiritori-offsite.timer; fi
