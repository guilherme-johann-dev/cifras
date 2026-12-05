#!/bin/bash
# Atualiza o sistema de cifras pela internet, com o codigo do GitHub.
#
# Chamado pela pagina web (aba Sistema -> Atualizar pela internet), que roda:
#     systemd-run --unit=cifras-atualizar --collect /bin/bash /opt/cifras/atualizar.sh
# (fora do servico da pagina, para poder reiniciar a pagina no fim).
#
# Passos: se nao houver internet, desliga o hotspot e conecta no Wi-Fi de casa
# (redes salvas na aba Sistema), baixa o codigo do GitHub, roda o instalar.sh,
# reinicia os servicos e liga o hotspot de novo (sempre, mesmo se der erro).
#
# Para usar outro repositorio/ramo, crie /etc/cifras/atualizar.conf com:
#     REPO=usuario/repositorio
#     RAMO=master
# Repositorio PRIVADO: acrescente um token do GitHub (somente leitura, "Contents: Read"):
#     TOKEN=github_pat_...
# (sudo nano /etc/cifras/atualizar.conf  e depois  sudo chmod 600 /etc/cifras/atualizar.conf)

REPO="guilherme-johann-dev/cifras"
RAMO="master"
TOKEN=""
[ -f /etc/cifras/atualizar.conf ] && . /etc/cifras/atualizar.conf
export TOKEN

IFACE=wlan0
STATUS=/run/cifras/atualizar-status      # etapa atual (a pagina mostra)
RESULTADO=/etc/cifras/ultima-atualizacao # resultado final (fica salvo)
VERSAO=/etc/cifras/versao                # versao instalada
LOG=/var/log/cifras-atualizar.log

mkdir -p /run/cifras /etc/cifras
exec >>"$LOG" 2>&1
echo
echo "===== $(date '+%d/%m/%Y %H:%M:%S') atualizacao ($REPO, ramo $RAMO) ====="

TMP="$(mktemp -d /tmp/cifras-atualizar.XXXXXX)"
hotspot_parado=0

etapa() {
    echo "$1" > "$STATUS"
    echo "-- $1"
}

# fim OK(1/0) "texto"  -> grava o resultado e sai (o trap liga o hotspot de novo)
fim() {
    printf '%s\n%s\n%s\n' "$1" "$(date +%s)" "$2" > "$RESULTADO.tmp" && mv "$RESULTADO.tmp" "$RESULTADO"
    echo "== $2"
    [ "$1" = 1 ] && exit 0
    exit 1
}

voltar_hotspot() {
    if [ "$hotspot_parado" = 1 ]; then
        etapa "Ligando a rede Cifras de novo..."
        nmcli dev disconnect "$IFACE" >/dev/null 2>&1
        systemctl restart cifras-hotspot.service
    fi
    rm -rf "$TMP"
    rm -f "$STATUS"
}
trap voltar_hotspot EXIT
trap 'fim 0 "Atualizacao interrompida."' TERM INT

tem_internet() {
    python3 - <<'EOF'
import sys, urllib.error, urllib.request
try:
    urllib.request.urlopen("https://github.com", timeout=8)
except urllib.error.HTTPError:
    pass  # respondeu: tem internet
except Exception:
    sys.exit(1)
EOF
}

baixar() {  # baixar URL ARQUIVO
    python3 - "$1" "$2" <<'EOF'
import os, sys, urllib.request
req = urllib.request.Request(sys.argv[1], headers={"User-Agent": "cifras-atualizar"})
if os.environ.get("TOKEN"):
    req.add_header("Authorization", "Bearer " + os.environ["TOKEN"])
with urllib.request.urlopen(req, timeout=60) as r, open(sys.argv[2], "wb") as f:
    while True:
        bloco = r.read(65536)
        if not bloco:
            break
        f.write(bloco)
EOF
}

# --- 1. internet ---------------------------------------------------------------
etapa "Verificando a internet..."
if ! tem_internet; then
    if systemctl is-active --quiet cifras-hotspot.service; then
        etapa "Desligando a rede Cifras e conectando no Wi-Fi de casa..."
        hotspot_parado=1
        systemctl stop cifras-hotspot.service
        sleep 2
        ip addr flush dev "$IFACE" 2>/dev/null
        nmcli dev set "$IFACE" managed yes
        sleep 3
        nmcli dev wifi rescan ifname "$IFACE" >/dev/null 2>&1
    fi
    etapa "Conectando no Wi-Fi de casa..."
    conectado=0
    for i in $(seq 1 30); do
        if nmcli -t -f DEVICE,STATE dev 2>/dev/null | grep -q "^$IFACE:connected$"; then
            conectado=1
            break
        fi
        [ "$i" = 12 ] && nmcli dev connect "$IFACE" >/dev/null 2>&1
        sleep 2
    done
    [ "$conectado" = 1 ] || echo "wlan0 nao conectou em nenhuma rede salva"
    etapa "Esperando a internet..."
    ok=0
    for _ in 1 2 3 4 5 6; do
        if tem_internet; then ok=1; break; fi
        sleep 3
    done
    if [ "$ok" != 1 ]; then
        if [ "$conectado" = 1 ]; then
            fim 0 "Conectou no Wi-Fi, mas sem internet. Nada foi alterado."
        fi
        fim 0 "Nao conectou no Wi-Fi de casa (confira o nome e a senha na aba Sistema). Nada foi alterado."
    fi
fi

# --- 2. download ---------------------------------------------------------------
etapa "Baixando a versao nova do GitHub..."
if ! baixar "https://api.github.com/repos/$REPO/tarball/$RAMO" "$TMP/codigo.tar.gz"; then
    if [ -z "$TOKEN" ]; then
        fim 0 "Nao consegui baixar do GitHub ($REPO). Se o repositorio for privado, coloque um TOKEN em /etc/cifras/atualizar.conf. Nada foi alterado."
    fi
    fim 0 "Nao consegui baixar do GitHub ($REPO, ramo $RAMO; confira o TOKEN). Nada foi alterado."
fi
if ! tar -xzf "$TMP/codigo.tar.gz" -C "$TMP"; then
    fim 0 "O arquivo baixado esta com defeito. Nada foi alterado."
fi
DIR="$(find "$TMP" -mindepth 2 -maxdepth 2 -type d -name sistema-cifras | head -n1)"
if [ -z "$DIR" ] || [ ! -f "$DIR/instalar.sh" ] || [ ! -f "$DIR/cifras.py" ]; then
    fim 0 "O codigo baixado nao tem a pasta sistema-cifras. Nada foi alterado."
fi
sed -i 's/\r$//' "$DIR"/*.sh

# confere os programas Python antes de instalar (nao instala versao quebrada)
for arq in "$DIR"/*.py; do
    if ! python3 -m py_compile "$arq"; then
        fim 0 "A versao do GitHub tem erro em $(basename "$arq"). Nada foi alterado."
    fi
done
find "$DIR" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null

COMMIT="$(python3 - "$REPO" "$RAMO" <<'EOF' 2>/dev/null
import json, os, sys, urllib.request
url = "https://api.github.com/repos/%s/commits/%s" % (sys.argv[1], sys.argv[2])
req = urllib.request.Request(url, headers={"User-Agent": "cifras-atualizar"})
if os.environ.get("TOKEN"):
    req.add_header("Authorization", "Bearer " + os.environ["TOKEN"])
print(json.load(urllib.request.urlopen(req, timeout=15))["sha"][:7])
EOF
)"

# --- 3. instalacao -------------------------------------------------------------
etapa "Instalando a versao nova..."
if ! NAO_INTERATIVO=1 SEM_CIFRAS=1 bash "$DIR/instalar.sh" </dev/null; then
    fim 0 "Erro ao instalar (detalhes em $LOG)."
fi

# atualiza tambem a copia do instalador no cartao, se existir
if [ -f /boot/firmware/config.txt ]; then BOOT=/boot/firmware; else BOOT=/boot; fi
if [ -d "$BOOT/sistema-cifras" ]; then
    cp -r "$DIR"/. "$BOOT/sistema-cifras/" 2>/dev/null || echo "aviso: nao copiei para $BOOT/sistema-cifras"
fi
sync

echo "${COMMIT:-?} $(date '+%d/%m/%Y %H:%M')" > "$VERSAO"

etapa "Reiniciando os programas..."
systemctl restart cifras.service cifras-pedal.service cifras-bt-agent.service 2>/dev/null
systemctl restart cifras-web.service

fim 1 "Atualizado com sucesso${COMMIT:+ (versao $COMMIT)}."
