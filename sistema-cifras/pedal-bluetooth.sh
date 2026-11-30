#!/bin/bash
# Mantem o pedal Bluetooth (Cube Turner) pareado e conectado.
#
# - Pedal escolhido na pagina web (aba "Pedal", salvo em /etc/cifras/pedal.conf):
#   fica garantindo que ele esta conectado (reconecta quando o pedal e ligado).
# - Sem pedal escolhido: se houver um pareado cujo nome combine com PEDAL_NOME,
#   usa ele; senao procura, pareia, marca como confiavel e conecta sozinho.
# - Enquanto alguem mexe no Bluetooth pela pagina, este servico fica parado.
# O status aparece no rodape da lista de cifras e na pagina web.

PEDAL_NOME="${PEDAL_NOME:-cube|turner|m-?vave|cuvave}"
PEDAL_CONF=/etc/cifras/pedal.conf
STATUS_DIR=/run/cifras
STATUS="$STATUS_DIR/pedal-status"
PAUSA="$STATUS_DIR/bt-manual"
mkdir -p "$STATUS_DIR"

status() {
    echo "$1" > "$STATUS.tmp" && mv -f "$STATUS.tmp" "$STATUS"
}

pausado() {
    # a pagina web atualiza este arquivo enquanto esta configurando o Bluetooth
    [ -f "$PAUSA" ] || return 1
    local idade=$(( $(date +%s) - $(stat -c %Y "$PAUSA" 2>/dev/null || echo 0) ))
    [ "$idade" -lt 60 ]
}

pareados() {
    # BlueZ novo: "devices Paired"; BlueZ antigo: "paired-devices"
    { bluetoothctl devices Paired 2>/dev/null; bluetoothctl paired-devices 2>/dev/null; } \
        | grep '^Device ' | sort -u
}

mac_por_nome() {
    grep -iE "$PEDAL_NOME" | awk '{print $2}' | head -n1
}

mac_salvo() {
    sed -n 's/^PEDAL_MAC=//p' "$PEDAL_CONF" 2>/dev/null | tr -d '"\r ' | head -n1
}

conectado() {
    bluetoothctl info "$1" 2>/dev/null | grep -q "Connected: yes"
}

status "Iniciando Bluetooth..."
rfkill unblock bluetooth 2>/dev/null
modprobe uhid 2>/dev/null

# espera o controlador Bluetooth aparecer
for _ in $(seq 1 30); do
    bluetoothctl show 2>/dev/null | grep -q "Controller" && break
    sleep 1
done
bluetoothctl power on >/dev/null 2>&1
bluetoothctl pairable on >/dev/null 2>&1

falhas=0
while true; do
    if pausado; then
        sleep 3
        continue
    fi

    bluetoothctl show 2>/dev/null | grep -q "Powered: yes" || bluetoothctl power on >/dev/null 2>&1

    mac=$(mac_salvo)
    [ -z "$mac" ] && mac=$(pareados | mac_por_nome)

    if [ -n "$mac" ]; then
        if conectado "$mac"; then
            status "Pedal conectado"
            falhas=0
            sleep 5
        else
            status "Pedal desconectado (ligue o pedal)"
            # garante que esta como confiavel (assim o BlueZ aceita a reconexao do pedal)
            bluetoothctl trust "$mac" >/dev/null 2>&1
            timeout 20 bluetoothctl connect "$mac" >/dev/null 2>&1
            if conectado "$mac"; then
                status "Pedal conectado"
                falhas=0
            else
                falhas=$((falhas + 1))
                # depois de muitas falhas, espera mais (pedal desligado gasta tentativas a toa)
                [ "$falhas" -gt 20 ] && sleep 10
                sleep 3
            fi
        fi
        continue
    fi

    status "Procurando pedal... (modo de pareamento, ou use a pagina: aba Pedal)"
    timeout 25 bluetoothctl --timeout 20 scan on >/dev/null 2>&1 &
    scan_pid=$!
    achado=""
    for _ in $(seq 1 20); do
        sleep 1
        pausado && break
        achado=$(bluetoothctl devices 2>/dev/null | mac_por_nome)
        [ -n "$achado" ] && break
    done

    # para a busca antes de parear (parear durante a busca falha em alguns pedais)
    kill "$scan_pid" 2>/dev/null
    wait "$scan_pid" 2>/dev/null

    if [ -z "$achado" ] || pausado; then
        sleep 2
        continue
    fi

    status "Pareando pedal..."
    timeout 40 bluetoothctl pair "$achado" >/dev/null 2>&1
    sleep 1
    if bluetoothctl info "$achado" 2>/dev/null | grep -q "Paired: yes"; then
        bluetoothctl trust "$achado" >/dev/null 2>&1
        timeout 20 bluetoothctl connect "$achado" >/dev/null 2>&1
        mkdir -p "$(dirname "$PEDAL_CONF")"
        printf '# Pedal pareado automaticamente\nPEDAL_MAC=%s\n' "$achado" > "$PEDAL_CONF"
        status "Pedal pareado"
    else
        bluetoothctl remove "$achado" >/dev/null 2>&1
        status "Falha ao parear, tentando de novo..."
        sleep 3
    fi
done
