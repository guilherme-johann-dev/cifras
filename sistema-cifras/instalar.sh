#!/bin/bash
# Instalador do sistema de cifras para Raspberry Pi OS Lite (Bookworm/Trixie).
# Uso:  sudo bash instalar.sh
# Opcional: RESOLUCAO=1280x720@60 sudo -E bash instalar.sh
set -e

if [ "$(id -u)" -ne 0 ]; then
    echo "Rode com sudo:  sudo bash $0"
    exit 1
fi

ORIGEM="$(cd "$(dirname "$0")" && pwd)"
RESOLUCAO="${RESOLUCAO:-1280x720@60}"

if [ -f /boot/firmware/config.txt ]; then BOOT=/boot/firmware; else BOOT=/boot; fi
CONFIG="$BOOT/config.txt"
CMDLINE="$BOOT/cmdline.txt"
PASTA="$BOOT/cifras"

PACOTES="python3-pygame fonts-dejavu-core bluez rfkill network-manager dnsmasq-base avahi-daemon hostapd bluez-tools iw"
echo "==> [1/6] Instalando pacotes..."
faltando=""
for p in $PACOTES; do
    dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "install ok installed" || faltando="$faltando $p"
done
# pacotes que vem junto na pasta (pacotes/<versao>/), para instalar sem internet
if [ -n "$faltando" ]; then
    versao="$(. /etc/os-release && echo "$VERSION_CODENAME")"
    arch="$(dpkg --print-architecture)"
    resto=""
    for p in $faltando; do
        deb="$(ls "$ORIGEM/pacotes/$versao/${p}_"*"_$arch.deb" 2>/dev/null | head -n1 || true)"
        if [ -n "$deb" ] && dpkg -i "$deb"; then
            echo "    $p instalado da pasta pacotes/ (sem internet)"
        else
            resto="$resto $p"
        fi
    done
    faltando="$resto"
fi
if [ -n "$faltando" ]; then
    echo "    Faltando:$faltando  (precisa de internet)"
    if ! apt-get update || ! apt-get install -y $faltando; then
        echo
        echo "ERRO: nao consegui baixar:$faltando"
        echo "Ligue o Raspberry no roteador com um cabo de rede (ou use HOTSPOT = 0) e rode de novo."
        exit 1
    fi
else
    echo "    Todos os pacotes ja estao instalados (nao precisa de internet)."
fi

echo "==> [2/6] Copiando o programa para /opt/cifras..."
install -d /opt/cifras
for arq in cifras.py pedal-bluetooth.sh cifras-web.py hotspot.sh atualizar.sh nome-local.sh; do
    install -m 755 "$ORIGEM/$arq" "/opt/cifras/$arq"
    # remove quebras de linha do Windows (CRLF), se houver
    sed -i 's/\r$//' "/opt/cifras/$arq"
done

echo "==> [3/6] Criando a pasta de cifras em $PASTA..."
install -d "$PASTA"
# SEM_CIFRAS=1 (atualizacao pela internet): nao copia as cifras de exemplo
# (senao voltariam as cifras que foram apagadas pela pagina)
if [ -z "$SEM_CIFRAS" ] && [ -d "$ORIGEM/../cifras" ]; then
    cp -n "$ORIGEM"/../cifras/*.txt "$PASTA"/ 2>/dev/null || true
fi

echo "==> [4/6] Criando servicos (inicio automatico)..."
cat > /etc/systemd/system/cifras.service <<EOF
[Unit]
Description=Visualizador de cifras
After=systemd-udev-trigger.service systemd-user-sessions.service
RequiresMountsFor=$BOOT
Conflicts=getty@tty1.service
StartLimitIntervalSec=0

[Service]
Type=simple
Environment=CIFRAS_PASTA=$PASTA
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 /opt/cifras/cifras.py
Restart=always
RestartSec=2
StandardInput=null
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/cifras-pedal.service <<EOF
[Unit]
Description=Pareamento automatico do pedal Bluetooth (Cube Turner)
After=bluetooth.service
Wants=bluetooth.service

[Service]
Type=simple
ExecStart=/opt/cifras/pedal-bluetooth.sh
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/cifras-hotspot.service <<EOF
[Unit]
Description=Hotspot Wi-Fi das cifras (hostapd + dnsmasq)
After=NetworkManager.service sys-subsystem-net-devices-wlan0.device
Wants=NetworkManager.service
RequiresMountsFor=$BOOT
StartLimitIntervalSec=0

[Service]
Type=simple
Environment=CIFRAS_PASTA=$PASTA
ExecStart=/opt/cifras/hotspot.sh
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

# Agente de pareamento: o BlueZ so aceita parear (mesmo pedais "sem codigo",
# como o Cube Turner) se houver um agente para confirmar. O bt-agent no modo
# daemon RECUSA esses pedidos; no modo interativo ele pergunta "yes/no" e o
# "yes" que entra pelo pipe responde sempre sim.
cat > /etc/systemd/system/cifras-bt-agent.service <<'EOF'
[Unit]
Description=Agente de pareamento Bluetooth (aceita o pedal sem codigo)
After=bluetooth.service
Requires=bluetooth.service
PartOf=bluetooth.service
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart=/bin/sh -c 'yes yes | /usr/bin/bt-agent -c NoInputNoOutput'
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/cifras-web.service <<EOF
[Unit]
Description=Pagina web para enviar cifras
After=network.target
RequiresMountsFor=$BOOT

[Service]
Type=simple
Environment=CIFRAS_PASTA=$PASTA
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 /opt/cifras/cifras-web.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

# comando "cifras": volta do terminal para o sistema de cifras
cat > /usr/local/bin/cifras <<'EOF'
#!/bin/sh
# Volta para o sistema de cifras (fecha o terminal do monitor).
exec sudo systemctl start cifras.service
EOF
chmod 755 /usr/local/bin/cifras

# usuario e senha da pagina web (so pergunta se ainda nao existir)
if [ ! -f /etc/cifras/web.conf ] && [ -n "$NAO_INTERATIVO" ]; then
    echo "AVISO: usuario/senha da pagina nao definidos; rode: sudo python3 /opt/cifras/cifras-web.py --definir-senha"
elif [ ! -f /etc/cifras/web.conf ]; then
    echo
    echo "------------------------------------------------------------"
    echo " Defina o USUARIO e a SENHA da pagina para enviar cifras"
    echo "------------------------------------------------------------"
    if [ -n "$WEB_USUARIO" ] && [ -n "$WEB_SENHA" ]; then
        python3 /opt/cifras/cifras-web.py --definir-senha
    else
        python3 /opt/cifras/cifras-web.py --definir-senha < /dev/tty
    fi
fi

# ---------------------------------------------------------------------------
# Hotspot Wi-Fi (hostapd + dnsmasq): o Raspberry cria a propria rede; o celular
# conecta nela e abre http://10.42.0.1. Nao e ligado agora (derrubaria o SSH):
# so no proximo boot.
#   sudo HOTSPOT_NOME=... HOTSPOT_SENHA=... bash instalar.sh   (para trocar)
#   HOTSPOT_PAIS=BR (codigo do pais do Wi-Fi)
# ---------------------------------------------------------------------------
HOTSPOT_CONF=/etc/cifras/hostapd.conf
HOTSPOT_CON_ANTIGA=cifras-hotspot   # hotspot antigo, do NetworkManager
install -d -m 755 /etc/cifras

# aproveita nome/senha que ja existem (hostapd atual ou hotspot antigo do NetworkManager)
if [ -z "$HOTSPOT_NOME" ] && [ -f "$HOTSPOT_CONF" ]; then
    HOTSPOT_NOME="$(sed -n 's/^ssid=//p' "$HOTSPOT_CONF" | head -n1)"
fi
if [ -z "$HOTSPOT_SENHA" ] && [ -f "$HOTSPOT_CONF" ]; then
    HOTSPOT_SENHA="$(sed -n 's/^wpa_passphrase=//p' "$HOTSPOT_CONF" | head -n1)"
fi
if command -v nmcli >/dev/null 2>&1 && \
        nmcli -t -f NAME con show 2>/dev/null | grep -qx "$HOTSPOT_CON_ANTIGA"; then
    [ -z "$HOTSPOT_NOME" ] && HOTSPOT_NOME="$(nmcli -g 802-11-wireless.ssid con show "$HOTSPOT_CON_ANTIGA" 2>/dev/null || true)"
    [ -z "$HOTSPOT_SENHA" ] && HOTSPOT_SENHA="$(nmcli -s -g 802-11-wireless-security.psk con show "$HOTSPOT_CON_ANTIGA" 2>/dev/null || true)"
    # o hotspot antigo nao liga mais sozinho; ele e apagado pelo hotspot.sh no proximo
    # boot (apagar agora derrubaria o SSH de quem esta conectado pelo proprio hotspot)
    nmcli con modify "$HOTSPOT_CON_ANTIGA" connection.autoconnect no >/dev/null 2>&1 || true
fi
rm -f /etc/NetworkManager/dnsmasq-shared.d/cifras.conf

HOTSPOT_NOME="${HOTSPOT_NOME:-Cifras}"
HOTSPOT_PAIS="${HOTSPOT_PAIS:-BR}"
if { [ "${#HOTSPOT_SENHA}" -lt 8 ] || [ "${#HOTSPOT_SENHA}" -gt 63 ]; } && [ -n "$NAO_INTERATIVO" ]; then
    echo "ERRO: senha do hotspot nao encontrada; rode o instalar.sh no terminal (ssh)."
    exit 1
fi
if [ "${#HOTSPOT_SENHA}" -lt 8 ] || [ "${#HOTSPOT_SENHA}" -gt 63 ]; then
    echo
    echo "------------------------------------------------------------"
    echo " Senha da rede Wi-Fi \"$HOTSPOT_NOME\" que o Raspberry vai criar"
    echo " (o celular conecta nela para abrir a pagina das cifras)"
    echo " Dica: use so letras minusculas e numeros (facil de digitar no celular)"
    echo "------------------------------------------------------------"
    while :; do
        read -r -s -p "Senha do Wi-Fi (8 a 63 caracteres): " s1 < /dev/tty; echo
        read -r -s -p "Repita a senha: " s2 < /dev/tty; echo
        if [ "$s1" != "$s2" ]; then echo "As senhas nao conferem."
        elif [ "${#s1}" -lt 8 ] || [ "${#s1}" -gt 63 ]; then echo "Use de 8 a 63 caracteres."
        else HOTSPOT_SENHA="$s1"; break; fi
    done
fi

umask 077
cat > "$HOTSPOT_CONF" <<EOF
# Gerado pelo instalar.sh (para trocar: sudo HOTSPOT_SENHA=... bash instalar.sh)
interface=wlan0
driver=nl80211
ssid=$HOTSPOT_NOME
country_code=$HOTSPOT_PAIS
hw_mode=g
channel=6
ieee80211n=1
wmm_enabled=1
auth_algs=1
ignore_broadcast_ssid=0
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
ieee80211w=0
wpa_passphrase=$HOTSPOT_SENHA
EOF
umask 022
chmod 600 "$HOTSPOT_CONF"

cat > /etc/cifras/dnsmasq.conf <<'EOF'
# DHCP/DNS do hotspot das cifras
interface=wlan0
bind-interfaces
except-interface=lo
listen-address=10.42.0.1
dhcp-range=10.42.0.10,10.42.0.250,255.255.255.0,12h
dhcp-option=option:router,10.42.0.1
dhcp-option=option:dns-server,10.42.0.1
dhcp-leasefile=/run/cifras/dnsmasq.leases
pid-file=
user=root
no-resolv
no-hosts
addn-hosts=/etc/cifras/dnsmasq-hosts
EOF

echo "$HOTSPOT_NOME" > /etc/cifras/hotspot-nome
echo "Hotspot \"$HOTSPOT_NOME\" configurado (vale a partir do proximo boot)."

# modulo necessario para teclados/pedais Bluetooth LE
echo uhid > /etc/modules-load.d/cifras.conf
modprobe uhid 2>/dev/null || true

systemctl daemon-reload
systemctl enable bluetooth.service
systemctl enable cifras.service cifras-pedal.service cifras-web.service cifras-hotspot.service \
    cifras-bt-agent.service
# o agente nao mexe na rede: pode ligar ja (o pedal pareia sem precisar reiniciar)
systemctl restart cifras-bt-agent.service 2>/dev/null || true
systemctl enable avahi-daemon.service 2>/dev/null || true
# nome da pagina na rede (http://cifras.local, ou o nome escolhido na aba Sistema)
bash /opt/cifras/nome-local.sh || echo "AVISO: nome da pagina nao configurado; use o IP."
# o hostapd e iniciado pelo cifras-hotspot.service, nao pelo servico padrao dele
systemctl disable --now hostapd.service 2>/dev/null || true
systemctl mask hostapd.service 2>/dev/null || true
# sem tela de login no monitor
systemctl disable getty@tty1.service 2>/dev/null || true

echo "==> [5/6] Configurando boot silencioso e resolucao $RESOLUCAO..."
cp -n "$CONFIG" "$CONFIG.antes-cifras"
cp -n "$CMDLINE" "$CMDLINE.antes-cifras"

if ! grep -q "# >>> cifras" "$CONFIG"; then
cat >> "$CONFIG" <<'EOF'

# >>> cifras
[all]
disable_splash=1
avoid_warnings=1
boot_delay=0
# monitor VGA via adaptador HDMI->VGA: forca saida HDMI 1280x720 60Hz
hdmi_force_hotplug=1
hdmi_group=2
hdmi_mode=85
# <<< cifras
EOF
fi

linha="$(tr -d '\r\n' < "$CMDLINE")"
novo=""
for p in $linha; do
    case "$p" in
        console=tty[0-9]*|quiet|splash|loglevel=*|logo.nologo|vt.global_cursor_default=*|\
        consoleblank=*|video=HDMI-A-1:*|systemd.show_status=*|rd.systemd.show_status=*|\
        rd.udev.log_level=*|udev.log_level=*) ;;
        *) novo="$novo $p" ;;
    esac
done
novo="$novo console=tty3 quiet loglevel=0 logo.nologo vt.global_cursor_default=0"
novo="$novo consoleblank=0 systemd.show_status=false rd.udev.log_level=0 udev.log_level=0"
novo="$novo video=HDMI-A-1:${RESOLUCAO}D"
echo "${novo# }" > "$CMDLINE"

echo "==> [6/6] Pronto!"
echo
echo "Cifras ficam em: $PASTA  (no Windows: unidade 'bootfs' -> pasta 'cifras')"
echo "Depois do reboot o Raspberry cria a rede Wi-Fi \"$(cat /etc/cifras/hotspot-nome 2>/dev/null)\"."
echo "No celular: conecte nessa rede e abra  http://$(cat /etc/cifras/nome-local 2>/dev/null || echo cifras).local  (ou http://10.42.0.1)"
echo "(o SSH passa a ser:  ssh $(logname 2>/dev/null || echo pi)@10.42.0.1  conectado nessa rede)"
echo "Trocar usuario/senha da pagina: sudo python3 /opt/cifras/cifras-web.py --definir-senha"
echo "Reinicie com:  sudo reboot"
