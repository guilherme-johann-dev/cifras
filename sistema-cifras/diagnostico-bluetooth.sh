#!/bin/bash
# Diagnostico do Bluetooth/pedal. Uso:  sudo bash diagnostico-bluetooth.sh
# Grava tudo em /tmp/diagnostico-bluetooth.txt (sem senhas).
SAIDA=/tmp/diagnostico-bluetooth.txt
SEG=60

if [ "$(id -u)" -ne 0 ]; then
    echo "Rode com sudo:  sudo bash $0"
    exit 1
fi

{
    echo "===== sistema"
    uname -a
    grep -E '^(PRETTY_NAME|VERSION_CODENAME)=' /etc/os-release
    bluetoothctl --version
    echo; echo "===== servicos"
    echo "bluetooth cifras-bt-agent cifras-pedal cifras-web:"
    systemctl is-active bluetooth cifras-bt-agent cifras-pedal cifras-web 2>&1 | paste -sd' '
    lsmod | grep -E '^(uhid|hidp|btbcm|hci_uart)' || true
    echo; echo "===== adaptador"
    bluetoothctl show
    echo; echo "===== /etc/cifras/pedal.conf"
    cat /etc/cifras/pedal.conf 2>/dev/null
    echo; echo "===== /etc/bluetooth/main.conf (linhas ativas)"
    grep -vE '^\s*(#|$)' /etc/bluetooth/main.conf 2>/dev/null
    echo; echo "===== dispositivos conhecidos"
    for mac in $(bluetoothctl devices | awk '/^Device /{print $2}'); do
        echo "--- $mac"
        bluetoothctl info "$mac"
    done
} > "$SAIDA" 2>&1

echo
echo "=================================================================="
echo " Agora, em ate $SEG segundos:"
echo "  1. coloque o Cube Turner em MODO DE PAREAMENTO"
echo "  2. no celular, aba Pedal: Procurar pedal e depois Conectar nele"
echo "  3. anote a mensagem de erro que aparecer na pagina"
echo " (gravando o trafego Bluetooth por $SEG s...)"
echo "=================================================================="
INICIO="$(date '+%Y-%m-%d %H:%M:%S')"
if command -v btmon >/dev/null 2>&1; then
    timeout "$SEG" btmon > /tmp/btmon.txt 2>&1
else
    echo "(btmon nao instalado)" > /tmp/btmon.txt
    sleep "$SEG"
fi

{
    echo; echo "===== log do bluetoothd desde o inicio da gravacao"
    journalctl -u bluetooth --since "$INICIO" --no-pager
    echo; echo "===== log do agente de pareamento (ultimas 30 linhas)"
    journalctl -u cifras-bt-agent -b --no-pager | tail -n 30
    echo; echo "===== log do servico do pedal (ultimas 30 linhas)"
    journalctl -u cifras-pedal -b --no-pager | tail -n 30
    echo; echo "===== log da pagina (ultimas 30 linhas)"
    journalctl -u cifras-web -b --no-pager | grep -v '"GET /api/bt ' | tail -n 30
    echo; echo "===== dispositivos depois da tentativa"
    for mac in $(bluetoothctl devices | awk '/^Device /{print $2}'); do
        echo "--- $mac"
        bluetoothctl info "$mac" | grep -E 'Name|Paired|Bonded|Trusted|Connected|AddressType|UUID'
    done
    echo; echo "===== dmesg (bluetooth/hid)"
    dmesg | grep -iE 'bluetooth|hci|hid|uhid' | tail -n 40
    echo; echo "===== btmon (trafego durante a tentativa)"
    cat /tmp/btmon.txt
} >> "$SAIDA" 2>&1

chmod 644 "$SAIDA"
echo
echo "Pronto: $SAIDA ($(wc -l < "$SAIDA") linhas)"
