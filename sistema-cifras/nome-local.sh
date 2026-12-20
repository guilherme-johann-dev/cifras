#!/bin/bash
# Nome da pagina na rede (ex.: http://cifras.local), para nao precisar do IP.
#   nome-local.sh            aplica o nome salvo (padrao: cifras)
#   nome-local.sh louvor     troca o nome e aplica -> http://louvor.local
#
# O nome funciona de dois jeitos, porque cada celular procura de um modo:
#   - avahi (mDNS): no Wi-Fi de casa, no cabo e tambem no hotspot
#   - dnsmasq (DNS): so no hotspot (celulares que nao usam mDNS)
# O nome do sistema (hostname) nao muda.

DIR="${CIFRAS_ETC:-/etc/cifras}"
AVAHI="${AVAHI_CONF:-/etc/avahi/avahi-daemon.conf}"
ARQ="$DIR/nome-local"
IP=10.42.0.1

valido() {
    local LC_ALL=C
    [[ "$1" =~ ^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$ ]]
}

mkdir -p "$DIR"
if [ -n "$1" ]; then
    NOME="$1"
    if ! valido "$NOME"; then
        echo "Nome invalido: use letras minusculas, numeros e hifen (ate 32)." >&2
        exit 2
    fi
else
    NOME="$(head -n1 "$ARQ" 2>/dev/null | tr -d '[:space:]')"
    valido "$NOME" || NOME=cifras
fi

# --- hotspot: o dnsmasq le este arquivo de novo com o sinal HUP ---
echo "$IP $NOME.local $NOME" > "$DIR/dnsmasq-hosts" || exit 1
chmod 644 "$DIR/dnsmasq-hosts"
pkill -HUP -f "^([^ ]*/)?dnsmasq .*--conf-file=$DIR/dnsmasq.conf" 2>/dev/null

# --- Wi-Fi de casa / cabo / hotspot: avahi ---
if [ ! -f "$AVAHI" ]; then
    echo "Falta $AVAHI (o avahi-daemon esta instalado?)" >&2
    exit 1
fi
if ! grep -qxF "host-name=$NOME" "$AVAHI"; then
    TMP="$(mktemp "$AVAHI.XXXXXX")" || exit 1
    # tira o host-name antigo (ou o exemplo comentado) e poe o novo em [server]
    if ! awk -v n="$NOME" '
            /^[[:space:]]*#?[[:space:]]*host-name[[:space:]]*=/ { next }
            { print }
            /^[[:space:]]*\[server\]/ && !ok { print "host-name=" n; ok = 1 }
            END { if (!ok) print "[server]\nhost-name=" n }
        ' "$AVAHI" > "$TMP" || ! chmod 644 "$TMP" || ! mv "$TMP" "$AVAHI"; then
        rm -f "$TMP"
        exit 1
    fi
    if ! systemctl restart avahi-daemon.service; then
        echo "O avahi-daemon nao reiniciou." >&2
        exit 1
    fi
fi

echo "$NOME" > "$ARQ" || exit 1
chmod 644 "$ARQ"
echo "Pagina em http://$NOME.local"
