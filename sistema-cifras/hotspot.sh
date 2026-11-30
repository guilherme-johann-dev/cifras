#!/bin/bash
# Hotspot Wi-Fi do Raspberry (rede propria, sem precisar de roteador).
# O celular conecta nessa rede e abre http://10.42.0.1 (ou http://cifras.local).
#
# Usa hostapd (Wi-Fi com senha) + dnsmasq (entrega os enderecos), que funcionam
# com mais celulares do que o hotspot do NetworkManager. O NetworkManager deixa
# de mexer no wlan0 enquanto o hotspot roda (o cabo de rede continua com ele).
#
# Para NAO ligar o hotspot (usar o Wi-Fi de casa, ex.: para atualizar),
# coloque "HOTSPOT = 0" no arquivo cifras.conf da pasta de cifras.

PASTA="${CIFRAS_PASTA:-/boot/firmware/cifras}"
DIR=/etc/cifras
IFACE=wlan0
IP=10.42.0.1

if grep -qiE '^[[:space:]]*HOTSPOT[[:space:]]*=[[:space:]]*(0|nao|off)' \
        "$PASTA/cifras.conf" 2>/dev/null; then
    echo "Hotspot desativado em $PASTA/cifras.conf (HOTSPOT = 0): usando o Wi-Fi de casa"
    nmcli dev set "$IFACE" managed yes 2>/dev/null
    exit 0
fi

if [ ! -f "$DIR/hostapd.conf" ]; then
    echo "Falta $DIR/hostapd.conf (rode o instalar.sh de novo)"
    exit 0
fi

# espera o wlan0 aparecer
for _ in $(seq 1 30); do
    [ -e "/sys/class/net/$IFACE" ] && break
    sleep 1
done

rfkill unblock wifi 2>/dev/null

# apaga o hotspot antigo do NetworkManager (versao anterior deste sistema), se existir
nmcli con delete cifras-hotspot >/dev/null 2>&1

# tira o wlan0 do NetworkManager (so ate o proximo boot) e do wpa_supplicant
nmcli dev set "$IFACE" managed no 2>/dev/null
sleep 1
wpa_cli -i "$IFACE" status >/dev/null 2>&1 && wpa_cli interface_remove "$IFACE" >/dev/null 2>&1

ip link set "$IFACE" down 2>/dev/null
ip addr flush dev "$IFACE"
ip link set "$IFACE" up
ip addr add "$IP/24" dev "$IFACE"

mkdir -p /run/cifras
# enderecos para os celulares (DHCP) e nomes cifras / cifras.local
dnsmasq --keep-in-foreground --conf-file="$DIR/dnsmasq.conf" &

# hostapd fica em primeiro plano; se ele cair, o systemd reinicia tudo
exec hostapd "$DIR/hostapd.conf"
