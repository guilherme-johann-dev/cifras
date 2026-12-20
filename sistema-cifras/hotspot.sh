#!/bin/bash
# Hotspot Wi-Fi do Raspberry (rede propria, sem precisar de roteador).
# O celular conecta nessa rede e abre http://10.42.0.1 (ou http://cifras.local).
#
# Usa hostapd (Wi-Fi com senha) + dnsmasq (entrega os enderecos), que funcionam
# com mais celulares do que o hotspot do NetworkManager. O NetworkManager deixa
# de mexer no wlan0 enquanto o hotspot roda (o cabo de rede continua com ele).
#
# Para NAO ligar o hotspot (usar o Wi-Fi de casa, ex.: para atualizar),
# coloque "HOTSPOT = 0" no arquivo cifras.conf da pasta de cifras. Nesse caso, se
# nenhuma rede salva conectar em ESPERA_WIFI segundos, o hotspot liga assim mesmo
# (senao nao haveria como abrir a pagina). No proximo boot ele tenta o Wi-Fi de novo.

PASTA="${CIFRAS_PASTA:-/boot/firmware/cifras}"
DIR=/etc/cifras
IFACE=wlan0
IP=10.42.0.1
ESPERA_WIFI=60
PEDIDO=/run/cifras/wifi-conectar    # uuid da rede escolhida na pagina (botao Conectar)
RESULTADO=/run/cifras/wifi-resultado # motivo da falha, para a pagina mostrar

mkdir -p /run/cifras
rm -f "$RESULTADO"

# 0 = conectou em alguma rede Wi-Fi salva; 1 = nao conectou
conectar_wifi() {
    ip addr del "$IP/24" dev "$IFACE" 2>/dev/null   # resto de um hotspot anterior
    nmcli dev set "$IFACE" managed yes 2>/dev/null
    if ! nmcli -t -f TYPE con show 2>/dev/null | grep -qx "802-11-wireless"; then
        echo "Nenhuma rede Wi-Fi salva"
        return 1
    fi
    if [ -f "$PEDIDO" ]; then
        uuid="$(cat "$PEDIDO")"
        rm -f "$PEDIDO"
        for _ in 1 2 3 4; do  # logo depois do hotspot a rede pode demorar a aparecer
            sleep 3
            nmcli dev wifi rescan ifname "$IFACE" >/dev/null 2>&1
            sleep 2
            nmcli -w 30 con up uuid "$uuid" ifname "$IFACE" && return 0
        done
        echo "Nao consegui conectar na rede escolhida (confira a senha e o sinal)." > "$RESULTADO"
    fi
    for ((i = 0; i < ESPERA_WIFI; i += 2)); do
        nmcli -t -f DEVICE,STATE dev 2>/dev/null | grep -qx "$IFACE:connected" && return 0
        # o NetworkManager conecta sozinho; de vez em quando da um empurrao
        [ $((i % 20)) -eq 10 ] && nmcli -w 0 dev connect "$IFACE" >/dev/null 2>&1
        sleep 2
    done
    echo "Nenhuma rede Wi-Fi salva conectou em $ESPERA_WIFI s"
    return 1
}

# espera o wlan0 aparecer
for _ in $(seq 1 30); do
    [ -e "/sys/class/net/$IFACE" ] && break
    sleep 1
done

rfkill unblock wifi 2>/dev/null

# apaga o hotspot antigo do NetworkManager (versao anterior deste sistema), se existir
nmcli con delete cifras-hotspot >/dev/null 2>&1

if grep -qiE '^[[:space:]]*HOTSPOT[[:space:]]*=[[:space:]]*(0|nao|off)' \
        "$PASTA/cifras.conf" 2>/dev/null; then
    echo "Hotspot desativado em $PASTA/cifras.conf (HOTSPOT = 0): usando o Wi-Fi de casa"
    if conectar_wifi; then
        echo "Conectado no Wi-Fi de casa"
        exit 0
    fi
    echo "Ligando o hotspot para a pagina continuar acessivel"
fi

if [ ! -f "$DIR/hostapd.conf" ]; then
    echo "Falta $DIR/hostapd.conf (rode o instalar.sh de novo)"
    exit 0
fi

# tira o wlan0 do NetworkManager (so ate o proximo boot) e do wpa_supplicant
nmcli dev set "$IFACE" managed no 2>/dev/null
sleep 1
wpa_cli -i "$IFACE" status >/dev/null 2>&1 && wpa_cli interface_remove "$IFACE" >/dev/null 2>&1

ip link set "$IFACE" down 2>/dev/null
ip addr flush dev "$IFACE"
ip link set "$IFACE" up
ip addr add "$IP/24" dev "$IFACE"

# enderecos para os celulares (DHCP) e nome da pagina (dnsmasq-hosts, ver nome-local.sh)
dnsmasq --keep-in-foreground --conf-file="$DIR/dnsmasq.conf" &

# hostapd fica em primeiro plano; se ele cair, o systemd reinicia tudo
exec hostapd "$DIR/hostapd.conf"
