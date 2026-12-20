#!/bin/sh
set -eu
cd "$(dirname "$0")"
case "${1:-manual}" in
  manual) mode=manual ;;
  stubborn-zero)
    /usr/bin/python3 -c 'import gpiozero' || {
      echo 'Instala python3-gpiozero antes de activar el SAI.' >&2
      exit 1
    }
    mode=stubborn-zero ;;
  *) echo 'Uso: sudo sh scripts/install_power.sh [manual|stubborn-zero]' >&2; exit 2 ;;
esac
install -D -m 0644 jarvis_power.py /usr/local/lib/jarvis_power.py
install -m 0644 jarvis-power.service /etc/systemd/system/jarvis-power.service
if [ ! -s /etc/jarvis-power.key ]; then
    (umask 077; /usr/bin/python3 -c 'import secrets; print(secrets.token_hex(10))' > /etc/jarvis-power.key)
fi
chmod 600 /etc/jarvis-power.key
echo "JARVIS_UPS=$mode" > /etc/default/jarvis-power
systemctl daemon-reload
systemctl enable jarvis-power.service
systemctl restart jarvis-power.service
systemctl is-active jarvis-power.service
echo 'Consulta la clave con sudo cat /etc/jarvis-power.key'
