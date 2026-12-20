#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pagina web para enviar / apagar cifras (.txt) no Raspberry, com usuario e senha.

Conecte o celular no Wi-Fi do Raspberry (hotspot "Cifras") e abra http://10.42.0.1
(ou http://cifras.local). Tambem da para configurar/conectar o pedal Bluetooth.

Definir/trocar usuario e senha:
    sudo python3 /opt/cifras/cifras-web.py --definir-senha
"""

import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PASTA = os.environ.get("CIFRAS_PASTA", "/boot/firmware/cifras")
CONF = os.environ.get("CIFRAS_WEB_CONF", "/etc/cifras/web.conf")
PORTA = int(os.environ.get("CIFRAS_WEB_PORTA", "80"))
MAX_ARQUIVO = 2 * 1024 * 1024
SESSAO_SEG = 30 * 24 * 3600
ITERACOES = 100_000
COOKIE = "cifras"


# ----------------------------------------------------------------------------
# Usuario e senha
# ----------------------------------------------------------------------------
def hash_senha(senha, salt):
    return hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), salt, ITERACOES).hex()


def definir_senha():
    usuario = os.environ.get("WEB_USUARIO", "").strip()
    senha = os.environ.get("WEB_SENHA", "")
    while not usuario:
        usuario = input("Usuario da pagina web: ").strip()
    while not senha:
        s1 = getpass.getpass("Senha: ")
        s2 = getpass.getpass("Repita a senha: ")
        if s1 != s2:
            print("As senhas nao conferem, tente de novo.")
        elif len(s1) < 4:
            print("Use pelo menos 4 caracteres.")
        else:
            senha = s1
    salt = secrets.token_bytes(16)
    dados = {
        "usuario": usuario,
        "salt": salt.hex(),
        "hash": hash_senha(senha, salt),
        "segredo": secrets.token_hex(32),  # trocar a senha derruba sessoes antigas
    }
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    tmp = CONF + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(dados, f)
    os.replace(tmp, CONF)
    print("Usuario e senha salvos.")
    try:  # aplica na pagina que ja esta rodando
        subprocess.run(["systemctl", "try-restart", "cifras-web.service"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def carregar_conf():
    try:
        with open(CONF, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# ----------------------------------------------------------------------------
# Arquivos
# ----------------------------------------------------------------------------
PROIBIDOS = set('/\\:*?"<>|')


def nome_valido(nome):
    nome = unicodedata.normalize("NFC", nome or "").strip()
    if not nome or len(nome) > 150 or nome.startswith("."):
        return None
    if any(c in PROIBIDOS or ord(c) < 32 for c in nome):
        return None
    if not nome.lower().endswith(".txt"):
        return None
    return nome


def chave_ordem(nome):
    s = unicodedata.normalize("NFKD", nome)
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


TROCAS = {"–": "-", "—": "-", "‘": "'", "’": "'", "´": "'"}


def sem_acento(texto):
    """'Canção é Fé' -> 'Cancao e Fe'. A pasta das cifras fica na particao FAT
    do cartao SD, que nao aceita bem acentos/ç no nome; entao o nome e salvo
    so com letras simples (o conteudo do arquivo continua com acentos)."""
    s = unicodedata.normalize("NFKD", texto or "")
    s = "".join(TROCAS.get(c, c) for c in s if not unicodedata.combining(c))
    s = "".join(c for c in s if 32 <= ord(c) < 127)
    return re.sub(r"\s+", " ", s).strip()


def corrigir_nome(n):
    """Arquivo copiado direto no cartao (ex.: pelo Windows) com acento no nome
    aparece com caracteres invalidos no Linux: renomeia para a versao sem acento."""
    if not any("\udc80" <= c <= "\udcff" for c in n):
        return n
    novo = nome_valido(sem_acento(os.fsencode(n).decode("cp1252", "replace")))
    if not novo or os.path.exists(os.path.join(PASTA, novo)):
        return None
    try:
        os.rename(os.path.join(PASTA, n), os.path.join(PASTA, novo))
    except OSError:
        return None
    return novo


def listar():
    itens = []
    try:
        nomes = os.listdir(PASTA)
    except OSError:
        return itens
    for n in nomes:
        if n.startswith(".") or not n.lower().endswith(".txt"):
            continue
        n = corrigir_nome(n)
        if not n:
            continue
        p = os.path.join(PASTA, n)
        if os.path.isfile(p):
            st = os.stat(p)
            itens.append({"nome": n, "tamanho": st.st_size, "data": int(st.st_mtime)})
    itens.sort(key=lambda i: chave_ordem(i["nome"]))
    return itens


def ler_texto(caminho):
    with open(caminho, "rb") as f:
        bruto = f.read()
    for cod in ("utf-8-sig", "cp1252"):
        try:
            return bruto.decode(cod)
        except UnicodeDecodeError:
            pass
    return bruto.decode("latin-1")


def salvar(nome, dados):
    os.makedirs(PASTA, exist_ok=True)
    tmp = os.path.join(PASTA, ".envio-%s.tmp" % secrets.token_hex(4))
    with open(tmp, "wb") as f:
        f.write(dados)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, os.path.join(PASTA, nome))
    try:
        os.sync()
    except AttributeError:
        pass


# ----------------------------------------------------------------------------
# Bluetooth (pedal). Le o estado pelo D-Bus (busctl) e age por busctl/bluetoothctl.
# Pareamento sem agente => BlueZ usa "NoInputNoOutput" (Just Works), que e o que
# um pedal sem teclado/tela precisa.
# ----------------------------------------------------------------------------
BT_CONF = os.environ.get("CIFRAS_PEDAL_CONF", "/etc/cifras/pedal.conf")
BT_PAUSA = "/run/cifras/bt-manual"          # pausa o servico automatico do pedal
BT_STATUS = "/run/cifras/pedal-status"      # escrito pelo pedal-bluetooth.sh
RE_MAC = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")
RE_PEDAL = re.compile(r"cube|turner|m-?vave|cuvave|pedal|page", re.I)


def _rodar(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or ""), (r.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "%s nao encontrado" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "demorou demais (tempo esgotado)"


def _erro_bt(texto):
    """Deixa a mensagem de erro do BlueZ mais legivel."""
    t = (texto or "").replace("Call failed:", "").strip()
    trad = {
        "Authentication Failed": "falha na autenticacao (coloque o pedal em modo de pareamento)",
        "Authentication Canceled": "pareamento cancelado",
        "Authentication Rejected": "o Raspberry recusou o pareamento (agente parado? toque em Reiniciar Bluetooth)",
        "Page Timeout": "o pedal nao respondeu (esta ligado e perto?)",
        "Connection Timeout": "o pedal nao respondeu (esta ligado e perto?)",
        "Host is down": "o pedal nao respondeu (esta ligado e perto?)",
        "Software caused connection abort": "conexao interrompida, tente de novo",
        "In Progress": "ja tem uma operacao em andamento, aguarde",
        "Does Not Exist": "dispositivo sumiu da lista; procure de novo",
        "Unknown object": "dispositivo sumiu da lista; procure de novo",
    }
    for k, v in trad.items():
        if k.lower() in t.lower():
            return v
    return t or "erro desconhecido"


def bt_pausar():
    try:
        os.makedirs(os.path.dirname(BT_PAUSA), exist_ok=True)
        with open(BT_PAUSA, "w") as f:
            f.write(str(int(time.time())))
    except OSError:
        pass


def bt_salvo():
    try:
        with open(BT_CONF, encoding="utf-8") as f:
            for linha in f:
                if linha.startswith("PEDAL_MAC="):
                    mac = linha.split("=", 1)[1].strip().strip('"').upper()
                    return mac if RE_MAC.match(mac) else ""
    except OSError:
        pass
    return ""


def bt_salvar(mac):
    os.makedirs(os.path.dirname(BT_CONF), exist_ok=True)
    tmp = BT_CONF + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# Pedal escolhido pela pagina web (o servico mantem ele conectado)\n")
        if mac:
            f.write("PEDAL_MAC=%s\n" % mac)
    os.replace(tmp, BT_CONF)


def _variante(v):
    return v.get("data") if isinstance(v, dict) else v


def _objetos_dbus():
    """Adaptador e dispositivos via D-Bus. Retorna (adaptador, [dispositivos]) ou None."""
    cod, out, _ = _rodar(["busctl", "--json=short", "call", "org.bluez", "/",
                          "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"], 8)
    if cod != 0:
        return None
    try:
        objs = json.loads(out)["data"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    adaptador, devs = None, []
    for caminho, ifaces in objs.items():
        if "org.bluez.Adapter1" in ifaces and adaptador is None:
            a = ifaces["org.bluez.Adapter1"]
            adaptador = {"caminho": caminho,
                         "ligado": bool(_variante(a.get("Powered", False))),
                         "procurando": bool(_variante(a.get("Discovering", False)))}
        if "org.bluez.Device1" in ifaces:
            d = ifaces["org.bluez.Device1"]
            mac = str(_variante(d.get("Address", ""))).upper()
            nome = _variante(d.get("Name")) or ""
            alias = _variante(d.get("Alias")) or ""
            devs.append({
                "caminho": caminho, "mac": mac,
                "nome": nome or (alias if alias.replace("-", ":").upper() != mac else ""),
                "pareado": bool(_variante(d.get("Paired", False))),
                "confiavel": bool(_variante(d.get("Trusted", False))),
                "conectado": bool(_variante(d.get("Connected", False))),
                "rssi": _variante(d.get("RSSI")),
                "icone": _variante(d.get("Icon")) or "",
            })
    return adaptador, devs


def _objetos_bluetoothctl():
    """Plano B (sem busctl --json): le tudo pelo bluetoothctl."""
    cod, out, err = _rodar(["bluetoothctl", "show"], 8)
    if cod != 0 or "Controller" not in out:
        return None
    adaptador = {"caminho": "/org/bluez/hci0",
                 "ligado": "Powered: yes" in out, "procurando": "Discovering: yes" in out}
    _, lista, _ = _rodar(["bluetoothctl", "devices"], 8)
    devs = []
    for linha in lista.splitlines()[:40]:
        partes = linha.split(" ", 2)
        if len(partes) < 2 or partes[0] != "Device":
            continue
        mac = partes[1].upper()
        _, info, _ = _rodar(["bluetoothctl", "info", mac], 5)
        campos = {}
        for l in info.splitlines():
            if ":" in l:
                k, v = l.strip().split(":", 1)
                campos[k.strip()] = v.strip()
        rssi = None
        m = re.search(r"(-?\d+)\)?\s*$", campos.get("RSSI", ""))
        if m:
            rssi = int(m.group(1))
        devs.append({
            "caminho": "%s/dev_%s" % (adaptador["caminho"], mac.replace(":", "_")),
            "mac": mac, "nome": campos.get("Name", ""),
            "pareado": campos.get("Paired") == "yes",
            "confiavel": campos.get("Trusted") == "yes",
            "conectado": campos.get("Connected") == "yes",
            "rssi": rssi, "icone": campos.get("Icon", ""),
        })
    return adaptador, devs


class Bluetooth:
    lock = threading.Lock()
    tarefa = {"rodando": False, "texto": "", "ok": None, "quando": 0}
    scan = None  # processo "bluetoothctl scan on"

    @classmethod
    def ler(cls):
        r = _objetos_dbus() or _objetos_bluetoothctl()
        if not r or not r[0]:
            return None, []
        return r

    @classmethod
    def estado(cls):
        adaptador, devs = cls.ler()
        salvo = bt_salvo()
        try:
            with open(BT_STATUS, encoding="utf-8", errors="replace") as f:
                status = f.read().strip()
        except OSError:
            status = ""
        saida = []
        for d in devs:
            saida.append({
                "mac": d["mac"], "nome": d["nome"], "pareado": d["pareado"],
                "conectado": d["conectado"], "rssi": d["rssi"],
                "salvo": d["mac"] == salvo,
                "pedal": bool(RE_PEDAL.search(d["nome"])) or d["icone"] in ("input-keyboard", "input-gaming"),
            })
        saida.sort(key=lambda d: (not d["conectado"], not d["salvo"], not d["pareado"],
                                  not d["pedal"], not d["nome"],
                                  -(d["rssi"] if isinstance(d["rssi"], int) else -999),
                                  chave_ordem(d["nome"] or d["mac"])))
        with cls.lock:
            tarefa = dict(cls.tarefa)
        return {
            "disponivel": adaptador is not None,
            "ligado": bool(adaptador and adaptador["ligado"]),
            "procurando": bool(adaptador and adaptador["procurando"]),
            "status": status, "salvo": salvo, "tarefa": tarefa, "dispositivos": saida,
        }

    # --- tarefas em segundo plano (uma por vez) ---
    @classmethod
    def _msg(cls, texto, ok=None, fim=False):
        with cls.lock:
            cls.tarefa.update(texto=texto, ok=ok, quando=int(time.time()))
            if fim:
                cls.tarefa["rodando"] = False

    @classmethod
    def iniciar(cls, funcao, *args):
        with cls.lock:
            if cls.tarefa["rodando"]:
                return False
            cls.tarefa.update(rodando=True, texto="Aguarde...", ok=None, quando=int(time.time()))

        def rodar():
            bt_pausar()
            try:
                funcao(*args)
            except Exception as e:  # nunca deixa a tarefa "presa"
                cls._msg("Erro: %s" % e, False, True)
            finally:
                bt_pausar()
                with cls.lock:
                    cls.tarefa["rodando"] = False
        threading.Thread(target=rodar, daemon=True).start()
        return True

    @classmethod
    def _parar_scan(cls):
        p = cls.scan
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                p.kill()
        cls.scan = None
        _rodar(["bluetoothctl", "scan", "off"], 5)

    @classmethod
    def _dispositivo(cls, mac):
        _, devs = cls.ler()
        for d in devs:
            if d["mac"] == mac:
                return d
        return None

    @classmethod
    def _ligar(cls):
        _rodar(["rfkill", "unblock", "bluetooth"], 5)
        _rodar(["bluetoothctl", "power", "on"], 8)
        _rodar(["bluetoothctl", "pairable", "on"], 5)

    @classmethod
    def t_procurar(cls):
        cls._ligar()
        cls._parar_scan()
        try:
            cls.scan = subprocess.Popen(["bluetoothctl", "--timeout", "30", "scan", "on"],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
        except OSError as e:
            return cls._msg("Nao consegui procurar: %s" % e, False, True)
        # a busca continua sozinha por 30 s; a tarefa termina ja, para o usuario
        # poder tocar em "Conectar" assim que o pedal aparecer na lista
        cls._msg("Procurando por 30 s... coloque o pedal em modo de pareamento e toque em "
                 "Conectar quando ele aparecer.", None, True)
        proc = cls.scan

        def manter_pausa():
            while proc.poll() is None:
                bt_pausar()
                time.sleep(2)
        threading.Thread(target=manter_pausa, daemon=True).start()

    @classmethod
    def t_conectar(cls, mac):
        cls._ligar()
        cls._parar_scan()
        d = cls._dispositivo(mac)
        if not d:
            return cls._msg("Dispositivo nao encontrado; toque em Procurar de novo.", False, True)
        nome = d["nome"] or mac
        if not d["pareado"]:
            cls._msg("Pareando com %s..." % nome)
            cod, _, err = _rodar(["busctl", "--timeout=45", "call", "org.bluez", d["caminho"],
                                  "org.bluez.Device1", "Pair"], 50)
            if cod == 127:  # sem busctl
                cod, out, err = _rodar(["bluetoothctl", "pair", mac], 50)
                if "successful" in out or "AlreadyExists" in out:
                    cod = 0
                linhas = out.strip().splitlines()
                err = err or (linhas[-1] if linhas else "")
            if cod != 0 and "AlreadyExists" not in err:
                d2 = cls._dispositivo(mac)
                if not (d2 and d2["pareado"]):
                    return cls._msg("Nao pareou com %s: %s" % (nome, _erro_bt(err)), False, True)
        cls._msg("Marcando %s como confiavel..." % nome)
        cod, _, _ = _rodar(["busctl", "set-property", "org.bluez", d["caminho"],
                            "org.bluez.Device1", "Trusted", "b", "true"], 8)
        if cod != 0:
            _rodar(["bluetoothctl", "trust", mac], 8)
        d = cls._dispositivo(mac) or d
        if not d["conectado"]:
            cls._msg("Conectando em %s..." % nome)
            cod, _, err = _rodar(["busctl", "--timeout=30", "call", "org.bluez", d["caminho"],
                                  "org.bluez.Device1", "Connect"], 35)
            if cod == 127:
                cod, out, err = _rodar(["bluetoothctl", "connect", mac], 35)
                cod = 0 if "successful" in out else (cod or 1)
            if cod != 0:
                time.sleep(2)
                d2 = cls._dispositivo(mac)
                if not (d2 and d2["conectado"]):
                    return cls._msg("Pareado, mas nao conectou: %s" % _erro_bt(err), False, True)
        try:
            bt_salvar(mac)
        except OSError:
            pass
        cls._msg("%s conectado! Ele vai reconectar sozinho das proximas vezes." % nome, True, True)

    @classmethod
    def t_desconectar(cls, mac):
        d = cls._dispositivo(mac)
        if not d:
            return cls._msg("Dispositivo nao encontrado.", False, True)
        cls._msg("Desconectando...")
        cod, _, err = _rodar(["busctl", "--timeout=15", "call", "org.bluez", d["caminho"],
                              "org.bluez.Device1", "Disconnect"], 20)
        if cod == 127:
            cod, _, err = _rodar(["bluetoothctl", "disconnect", mac], 20)
        cls._msg("Desconectado." if cod == 0 else "Erro: %s" % _erro_bt(err), cod == 0, True)

    @classmethod
    def t_esquecer(cls, mac):
        adaptador, devs = cls.ler()
        d = next((x for x in devs if x["mac"] == mac), None)
        if not d or not adaptador:
            return cls._msg("Dispositivo nao encontrado.", False, True)
        cls._msg("Esquecendo %s..." % (d["nome"] or mac))
        cod, _, err = _rodar(["busctl", "call", "org.bluez", adaptador["caminho"],
                              "org.bluez.Adapter1", "RemoveDevice", "o", d["caminho"]], 15)
        if cod == 127:
            cod, _, err = _rodar(["bluetoothctl", "remove", mac], 15)
        if bt_salvo() == mac:
            try:
                bt_salvar("")
            except OSError:
                pass
        cls._msg("Esquecido. Para usar de novo: Procurar e Conectar." if cod == 0
                 else "Erro: %s" % _erro_bt(err), cod == 0, True)

    @classmethod
    def t_reiniciar(cls):
        cls._parar_scan()
        cls._msg("Reiniciando o Bluetooth...")
        _rodar(["systemctl", "restart", "bluetooth.service"], 30)
        time.sleep(3)
        cls._ligar()
        cls._msg("Bluetooth reiniciado.", True, True)


# ----------------------------------------------------------------------------
# Wi-Fi de casa (redes salvas no NetworkManager). Enquanto o hotspot esta ligado
# o wlan0 fica fora do NetworkManager, entao salvar uma rede nao derruba nada:
# ela e usada na atualizacao pela internet ou com HOTSPOT = 0.
# ----------------------------------------------------------------------------
RE_UUID = re.compile(r"^[0-9a-fA-F-]{36}$")


def _nm_campos(linha):
    """Separa uma linha do 'nmcli -t' (':' separa campos; '\\:' e '\\\\' sao escapes)."""
    campos, atual, esc = [], "", False
    for c in linha:
        if esc:
            atual += c
            esc = False
        elif c == "\\":
            esc = True
        elif c == ":":
            campos.append(atual)
            atual = ""
        else:
            atual += c
    campos.append(atual)
    return campos


def _nm_valor(texto):
    return texto.strip().replace("\\:", ":").replace("\\\\", "\\")


def wifi_salvos():
    """Lista [{uuid, ssid}] das redes Wi-Fi salvas (sem o hotspot antigo)."""
    cod, out, err = _rodar(["nmcli", "-t", "-f", "UUID,TYPE", "con", "show"], 10)
    if cod != 0:
        raise OSError(err or "nmcli nao respondeu")
    redes = []
    for linha in out.splitlines():
        c = _nm_campos(linha)
        if len(c) < 2 or c[1] != "802-11-wireless":
            continue
        cod, info, _ = _rodar(["nmcli", "-g", "802-11-wireless.ssid,802-11-wireless.mode",
                               "con", "show", c[0]], 10)
        if cod != 0:
            continue
        partes = info.splitlines() + ["", ""]
        ssid, modo = _nm_valor(partes[0]), _nm_valor(partes[1])
        if modo == "ap" or not ssid:
            continue
        redes.append({"uuid": c[0], "ssid": ssid})
    redes.sort(key=lambda r: chave_ordem(r["ssid"]))
    return redes


def wifi_adicionar(ssid, senha):
    """Salva (ou troca a senha de) uma rede. Retorna mensagem de erro ou None."""
    ssid = (ssid or "").strip()
    senha = senha or ""
    if not ssid or len(ssid.encode("utf-8")) > 32 or any(ord(c) < 32 for c in ssid):
        return "Nome da rede invalido (1 a 32 caracteres)."
    if senha and not (8 <= len(senha) <= 63 and all(32 <= ord(c) < 127 for c in senha)):
        return "A senha do Wi-Fi deve ter de 8 a 63 caracteres (sem acentos)."
    try:
        antigas = [r["uuid"] for r in wifi_salvos() if r["ssid"] == ssid]
    except OSError as e:
        return "Erro no NetworkManager: %s" % e
    cmd = ["nmcli", "con", "add", "type", "wifi", "ifname", "wlan0", "con-name", ssid,
           "ssid", ssid, "connection.autoconnect", "yes"]
    if senha:
        cmd += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", senha]
    cod, _, err = _rodar(cmd, 15)
    if cod != 0:
        return "Nao consegui salvar: %s" % (err or "erro do nmcli")
    for uuid in antigas:  # so apaga a versao antiga depois que a nova foi criada
        _rodar(["nmcli", "con", "delete", "uuid", uuid], 10)
    return None


def wifi_remover(uuid):
    try:
        if uuid not in [r["uuid"] for r in wifi_salvos()]:
            return "Rede nao encontrada."
    except OSError as e:
        return "Erro no NetworkManager: %s" % e
    cod, _, err = _rodar(["nmcli", "con", "delete", "uuid", uuid], 10)
    return None if cod == 0 else "Erro ao apagar: %s" % err


WIFI_PEDIDO = "/run/cifras/wifi-conectar"     # lido pelo hotspot.sh
WIFI_RESULTADO = "/run/cifras/wifi-resultado"  # escrito pelo hotspot.sh


def wifi_estado():
    """Redes salvas + o que o wlan0 esta usando agora."""
    redes = wifi_salvos()
    _, out, _ = _rodar(["nmcli", "-t", "-f", "UUID,DEVICE,STATE", "con", "show", "--active"], 10)
    ativas = [c[0] for c in map(_nm_campos, out.splitlines())
              if len(c) >= 3 and c[1] == "wlan0" and c[2] == "activated"]
    for r in redes:
        r["conectada"] = r["uuid"] in ativas
    hotspot = (not any(r["conectada"] for r in redes) and
               _rodar(["systemctl", "is-active", "--quiet", "cifras-hotspot.service"], 5)[0] == 0)
    return {"redes": redes, "hotspot": hotspot, "erro": _ler(WIFI_RESULTADO)}


def _ler_iw(texto):
    """Saida do 'iw scan' -> [(ssid, sinal 0-100, tem senha)]."""
    redes = []
    for bloco in re.split(r"(?m)^BSS ", texto)[1:]:
        m = re.search(r"(?m)^\s+SSID: (.*)$", bloco)
        if not m:
            continue
        ssid = re.sub(rb"\\x([0-9a-fA-F]{2})", lambda x: bytes([int(x.group(1), 16)]),
                      m.group(1).encode("utf-8")).decode("utf-8", "replace")
        s = re.search(r"signal: (-?[\d.]+)", bloco)
        sinal = max(0, min(100, int(2 * (float(s.group(1)) + 100)))) if s else 0
        redes.append((ssid, sinal, bool(re.search(r"(?m)^\s+(RSN|WPA):|Privacy", bloco))))
    return redes


def wifi_procurar():
    """Redes por perto. Com o hotspot ligado o NetworkManager nao controla o wlan0,
    entao a busca e feita pelo iw sem derrubar o hotspot. Levanta OSError se falhar."""
    achadas = []
    cod, out, _ = _rodar(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "dev", "wifi", "list",
                          "ifname", "wlan0", "--rescan", "yes"], 25)
    if cod == 0:
        for c in map(_nm_campos, out.splitlines()):
            if len(c) >= 3:
                achadas.append((c[0], int(c[1]) if c[1].isdigit() else 0, c[2] not in ("", "--")))
    if not achadas:
        cod, out, err = _rodar(["iw", "dev", "wlan0", "scan", "ap-force"], 25)
        if cod != 0:
            raise OSError(err or "o Wi-Fi nao respondeu")
        achadas = _ler_iw(out)
    proprio = _ler("/etc/cifras/hotspot-nome")
    melhores = {}
    for ssid, sinal, senha in achadas:
        if ssid.strip("\0 ") and ssid != proprio and sinal >= melhores.get(ssid, (-1,))[0]:
            melhores[ssid] = (sinal, senha)
    return [{"ssid": k, "sinal": v[0], "senha": v[1]}
            for k, v in sorted(melhores.items(), key=lambda i: -i[1][0])]


def wifi_trocar(uuid):
    """Conecta na rede salva 'uuid', ou liga a rede propria se uuid for vazio. Quem faz
    a troca e o hotspot.sh (se nao conectar, ele liga o hotspot de novo)."""
    if atualizacao_rodando():
        return "Espere a atualizacao terminar."
    try:
        if uuid and uuid not in [r["uuid"] for r in wifi_salvos()]:
            return "Rede nao encontrada."
        valores = ler_ajustes()
        valores["HOTSPOT"] = 0 if uuid else 1
        salvar_ajustes(valores)
        if uuid:
            os.makedirs(os.path.dirname(WIFI_PEDIDO), exist_ok=True)
            with open(WIFI_PEDIDO, "w") as f:
                f.write(uuid)
        elif os.path.exists(WIFI_PEDIDO):
            os.remove(WIFI_PEDIDO)
    except OSError as e:
        return "Erro: %s" % e

    def executar():
        time.sleep(1.5)  # da tempo da resposta chegar no celular
        _rodar(["systemctl", "--no-block", "restart", "cifras-hotspot.service"], 15)
    threading.Thread(target=executar, daemon=True).start()
    return None


# ----------------------------------------------------------------------------
# Nome da pagina na rede (http://cifras.local). Quem aplica e o nome-local.sh:
# avahi (Wi-Fi de casa, cabo e hotspot) e dnsmasq (hotspot).
# ----------------------------------------------------------------------------
NOME_LOCAL_SH = "/opt/cifras/nome-local.sh"
NOME_LOCAL = "/etc/cifras/nome-local"
RE_NOME_LOCAL = re.compile(r"[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?")


def limpar_nome_local(texto):
    """'http://Louvor.local/' -> 'louvor'. Retorna None se o nome nao servir."""
    nome = re.sub(r"^https?://", "", sem_acento(texto).lower()).rstrip("/")
    if nome.endswith(".local"):
        nome = nome[:-len(".local")]
    return nome if RE_NOME_LOCAL.fullmatch(nome) else None


def estado_nome_local():
    """Nome escolhido e o que esta valendo: se outro aparelho da rede ja usa o
    nome, o avahi muda sozinho (ex.: cifras-2.local)."""
    cod, out, _ = _rodar(["busctl", "call", "org.freedesktop.Avahi", "/",
                          "org.freedesktop.Avahi.Server", "GetHostNameFqdn"], 5)
    m = re.match(r's "([^"]+)"', out) if cod == 0 else None
    return {"nome": _ler(NOME_LOCAL), "ativo": m.group(1) if m else ""}


def trocar_nome_local(texto):
    """Retorna mensagem de erro ou None."""
    nome = limpar_nome_local(texto)
    if not nome:
        return "Nome invalido: use letras, numeros e hifen, sem espacos (ate 32)."
    cod, _, err = _rodar(["/bin/bash", NOME_LOCAL_SH, nome], 30)
    return None if cod == 0 else "Nao consegui trocar o nome: %s" % (err or "erro desconhecido")


# ----------------------------------------------------------------------------
# Atualizacao pela internet (atualizar.sh roda numa unidade separada do systemd,
# para continuar rodando quando esta pagina for reiniciada no fim).
# ----------------------------------------------------------------------------
ATUALIZAR = "/opt/cifras/atualizar.sh"
ATU_UNIDADE = "cifras-atualizar"
ATU_STATUS = "/run/cifras/atualizar-status"
ATU_RESULTADO = "/etc/cifras/ultima-atualizacao"
ATU_VERSAO = "/etc/cifras/versao"


def _ler(caminho):
    try:
        with open(caminho, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def atualizacao_rodando():
    return _rodar(["systemctl", "is-active", "--quiet", ATU_UNIDADE + ".service"], 5)[0] == 0


def estado_atualizacao():
    rodando = atualizacao_rodando()
    resultado = None
    linhas = _ler(ATU_RESULTADO).splitlines()
    if len(linhas) >= 3:
        try:
            resultado = {"ok": linhas[0] == "1", "quando": int(linhas[1]),
                         "texto": "\n".join(linhas[2:])}
        except ValueError:
            pass
    return {"rodando": rodando, "status": _ler(ATU_STATUS) if rodando else "",
            "resultado": resultado, "versao": _ler(ATU_VERSAO)}


def iniciar_atualizacao():
    if not os.path.isfile(ATUALIZAR):
        return "Falta %s (rode o instalar.sh de novo pelo SSH)." % ATUALIZAR
    if atualizacao_rodando():
        return "A atualizacao ja esta rodando."
    cod, _, err = _rodar(["systemd-run", "--unit=" + ATU_UNIDADE, "--collect",
                          "--description=Atualizar o sistema de cifras",
                          "-p", "RuntimeMaxSec=1800", "/bin/bash", ATUALIZAR], 15)
    return None if cod == 0 else "Nao consegui iniciar: %s" % (err or "erro do systemd-run")


# ----------------------------------------------------------------------------
# Ajustes (arquivo cifras.conf na pasta das cifras). O visualizador (cifras.py)
# percebe a mudanca no arquivo e aplica sozinho em ~2 s; HOTSPOT vale no proximo boot.
# ----------------------------------------------------------------------------
AJUSTES = [
    {"chave": "ORIENTACAO", "padrao": 0, "min": 0, "max": 2, "tipo": "opcoes",
     "opcoes": [[0, "Paisagem"], [1, "Retrato (monitor girado para a direita)"],
                [2, "Retrato (monitor girado para a esquerda)"]],
     "grupo": "Tela", "titulo": "Orientação da tela",
     "desc": "Use Retrato com o monitor em pé. Se a cifra aparecer de cabeça para baixo, "
             "escolha o outro lado."},
    {"chave": "FONTE_LISTA", "padrao": 34, "min": 12, "max": 120, "tipo": "num", "unidade": "px",
     "grupo": "Tela", "titulo": "Tamanho da letra na lista",
     "desc": "Tamanho dos nomes das cifras na tela de escolha."},
    {"chave": "FONTE_MAX", "padrao": 44, "min": 12, "max": 160, "tipo": "num", "unidade": "px",
     "grupo": "Tela", "titulo": "Maior letra na cifra",
     "desc": "A cifra usa a maior letra que cabe na largura da tela, até este limite."},
    {"chave": "FONTE_MIN", "padrao": 12, "min": 8, "max": 80, "tipo": "num", "unidade": "px",
     "grupo": "Tela", "titulo": "Menor letra na cifra",
     "desc": "Mesmo com linhas compridas, a letra nunca fica menor que isto (pode cortar o fim da linha)."},
    {"chave": "FONTE_RODAPE", "padrao": 18, "min": 10, "max": 60, "tipo": "num", "unidade": "px",
     "grupo": "Tela", "titulo": "Letra do rodapé",
     "desc": "Rodapé com página (1 / 3), endereço da página e status do pedal."},
    {"chave": "MARGEM_X", "padrao": 14, "min": 0, "max": 200, "tipo": "num", "unidade": "px",
     "grupo": "Tela", "titulo": "Margem lateral", "desc": "Espaço nas laterais da tela."},
    {"chave": "MARGEM_Y", "padrao": 8, "min": 0, "max": 200, "tipo": "num", "unidade": "px",
     "grupo": "Tela", "titulo": "Margem de cima e de baixo", "desc": "Espaço no topo e no fim da tela."},
    {"chave": "NEGRITO", "padrao": 1, "min": 0, "max": 1, "tipo": "bool",
     "grupo": "Tela", "titulo": "Letra em negrito", "desc": "Negrito lê melhor de longe."},
    {"chave": "DUAS_COLUNAS", "padrao": 1, "min": 0, "max": 1, "tipo": "bool",
     "grupo": "Tela", "titulo": "Duas colunas",
     "desc": "Cifra de uma coluna só que não cabe na tela é mostrada em duas colunas: a da direita "
             "continua a cifra (cabe o dobro por página). Cifras que já vêm em duas colunas não mudam. "
             "Só com a tela em paisagem."},
    {"chave": "VOLTAR_AO_TOPO", "padrao": 1, "min": 0, "max": 1, "tipo": "bool",
     "grupo": "Lista", "titulo": "Lista circular",
     "desc": "Depois da última cifra volta para a primeira (e vice-versa)."},
    {"chave": "JUNTOS_MS", "padrao": 200, "min": 50, "max": 1000, "tipo": "num", "unidade": "ms",
     "grupo": "Pedal", "titulo": "Tempo para \"os dois juntos\"",
     "desc": "Um botão e depois o outro dentro deste tempo conta como apertar os dois juntos (abrir / voltar)."},
    {"chave": "SEGURAR_MS", "padrao": 800, "min": 200, "max": 3000, "tipo": "num", "unidade": "ms",
     "grupo": "Pedal", "titulo": "Tempo para \"segurar\"",
     "desc": "Quanto tempo segurando um botão para contar como segurar."},
    {"chave": "REPETIR_MS", "padrao": 150, "min": 50, "max": 1000, "tipo": "num", "unidade": "ms",
     "grupo": "Pedal", "titulo": "Velocidade ao segurar na lista",
     "desc": "Segurando o botão na lista, anda uma cifra a cada X ms (menor = mais rápido)."},
    {"chave": "HOTSPOT", "padrao": 1, "min": 0, "max": 1, "tipo": "bool", "reboot": True,
     "grupo": "Rede", "titulo": "Criar a rede Wi-Fi própria (hotspot)",
     "desc": "Desligado, o Raspberry usa o Wi-Fi de casa e a rede \"Cifras\" some. "
             "Se ao ligar nenhum Wi-Fi salvo conectar em 1 minuto, a rede \"Cifras\" volta sozinha. "
             "Vale a partir do próximo boot."},
    {"chave": "DEBUG_TECLAS", "padrao": 0, "min": 0, "max": 1, "tipo": "bool",
     "grupo": "Avançado", "titulo": "Registrar teclas do pedal",
     "desc": "Grava cada tecla recebida no log (journalctl -u cifras -f). Só para diagnóstico."},
]
AJUSTES_POR_CHAVE = {a["chave"]: a for a in AJUSTES}
CONF_CIFRAS = os.path.join(PASTA, "cifras.conf")


def _valor_conf(chave, texto):
    texto = texto.strip().strip('"').strip("'").lower()
    if chave == "HOTSPOT" and texto in ("nao", "não", "off", "no", "false"):
        return 0
    if chave == "ORIENTACAO":
        textos = {"paisagem": 0, "retrato": 1, "retrato_direita": 1, "retrato_esquerda": 2}
        if texto in textos:
            return textos[texto]
    try:
        return int(texto)
    except ValueError:
        return None


def ler_ajustes():
    """Valores atuais (padrao quando a linha nao existe ou esta comentada)."""
    valores = {a["chave"]: a["padrao"] for a in AJUSTES}
    try:
        with open(CONF_CIFRAS, encoding="utf-8", errors="replace") as f:
            for linha in f:
                linha = linha.split("#", 1)[0].strip()
                if "=" not in linha:
                    continue
                chave, valor = [p.strip() for p in linha.split("=", 1)]
                chave = chave.upper()
                if chave in valores:
                    v = _valor_conf(chave, valor)
                    if v is not None:
                        valores[chave] = v
    except OSError:
        pass
    return valores


def validar_ajustes(novos):
    """Recebe {CHAVE: valor}; retorna (valores completos, erro)."""
    if not isinstance(novos, dict):
        return None, "dados invalidos"
    valores = ler_ajustes()
    for chave, v in novos.items():
        a = AJUSTES_POR_CHAVE.get(str(chave).upper())
        if not a:
            continue
        if isinstance(v, bool):
            v = int(v)
        if not isinstance(v, int):
            try:
                v = int(str(v).strip())
            except ValueError:
                return None, "%s: valor invalido" % a["titulo"]
        if not a["min"] <= v <= a["max"]:
            return None, "%s: use um valor entre %d e %d" % (a["titulo"], a["min"], a["max"])
        valores[a["chave"]] = v
    if valores["FONTE_MAX"] < valores["FONTE_MIN"]:
        return None, "A maior letra da cifra nao pode ser menor que a menor letra."
    return valores, None


def salvar_ajustes(valores):
    """Reescreve o cifras.conf com todos os ajustes (mantem linhas de chaves desconhecidas)."""
    extras = []
    try:
        with open(CONF_CIFRAS, encoding="utf-8", errors="replace") as f:
            for linha in f:
                util = linha.split("#", 1)[0].strip()
                if "=" in util and util.split("=", 1)[0].strip().upper() not in AJUSTES_POR_CHAVE:
                    extras.append(linha.rstrip("\n"))
    except OSError:
        pass
    largura = max(len(a["chave"]) for a in AJUSTES)
    linhas = ["# Ajustes do visualizador de cifras (alterados pela pagina web, aba Ajustes).",
              "# Pode editar a mao tambem; o visualizador aplica sozinho em poucos segundos.", ""]
    grupo = None
    for a in AJUSTES:
        if a["grupo"] != grupo:
            if grupo is not None:
                linhas.append("")
            grupo = a["grupo"]
            linhas.append("# --- %s ---" % unicodedata.normalize("NFKD", grupo)
                          .encode("ascii", "ignore").decode())
        nota = a["titulo"] + (" (vale no proximo boot)" if a.get("reboot") else "")
        nota = unicodedata.normalize("NFKD", nota).encode("ascii", "ignore").decode()
        linhas.append("%s = %-5d # %s (padrao %d)" % (a["chave"].ljust(largura), valores[a["chave"]],
                                                     nota, a["padrao"]))
    if extras:
        linhas += ["", "# --- outros ---"] + extras
    salvar("cifras.conf", ("\n".join(linhas) + "\n").encode("utf-8"))


# ----------------------------------------------------------------------------
# Paginas
# ----------------------------------------------------------------------------
CSS = """
*{box-sizing:border-box}
body{margin:0;background:#000;color:#fff;font:16px/1.4 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:#fff}
main{max-width:760px;margin:0 auto;padding:16px}
header{display:flex;justify-content:space-between;align-items:center;padding:12px 16px;border-bottom:1px solid #333}
h1{font-size:22px;margin:0}
input,button{font:inherit}
input[type=text],input[type=password],input[type=search]{width:100%;padding:12px;border-radius:8px;border:1px solid #555;background:#111;color:#fff}
button,.botao{padding:10px 16px;border-radius:8px;border:1px solid #fff;background:#fff;color:#000;font-weight:600;cursor:pointer}
button.sec{background:#000;color:#fff;border-color:#555}
button.perigo{background:#000;color:#ff6b6b;border-color:#5a2a2a}
.login{max-width:360px;margin:12vh auto;padding:16px}
.login label{display:block;margin:14px 0 6px;color:#bbb}
.login button{width:100%;margin-top:20px;padding:12px}
.erro{color:#ff6b6b}
.zona{display:flex;flex-direction:column;align-items:center;gap:4px;padding:28px 16px;border:2px dashed #555;border-radius:12px;text-align:center;cursor:pointer}
.zona.sobre{border-color:#fff;background:#111}
.zona span{color:#999}
#msgs{margin:12px 0}
.msg{padding:8px 12px;border-radius:8px;margin-bottom:6px;background:#111}
.msg.ok{color:#7ee787}
.msg.erro{color:#ff6b6b}
.barra{display:flex;gap:12px;align-items:center;margin:16px 0 8px}
.barra span{white-space:nowrap;color:#999}
ul{list-style:none;margin:0;padding:0}
li{display:flex;align-items:center;gap:10px;padding:10px 0;border-bottom:1px solid #222}
li .nome{flex:1;min-width:0;background:none;border:0;color:#fff;text-align:left;padding:4px 0;font-weight:500;overflow-wrap:anywhere}
li .tam{color:#888;font-size:13px;white-space:nowrap}
li.vazio{color:#888;justify-content:center}
dialog{background:#000;color:#fff;border:1px solid #444;border-radius:12px;padding:0;width:min(1100px,96vw);max-height:92vh}
dialog::backdrop{background:rgba(0,0,0,.7)}
dialog .topo{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:10px 14px;border-bottom:1px solid #333}
dialog pre{margin:0;padding:14px;overflow:auto;max-height:80vh;font:13px/1.35 ui-monospace,Consolas,"DejaVu Sans Mono",monospace}
header nav{display:flex;gap:6px;align-items:center}
.aba{background:#000;color:#bbb;border-color:#333;padding:8px 12px}
.aba.ativa{background:#fff;color:#000;border-color:#fff}
header a{margin-left:8px}
.cartao{padding:14px;border:1px solid #333;border-radius:12px;margin-bottom:12px}
.cartao p{margin:0 0 10px}
.botoes{display:flex;gap:8px;flex-wrap:wrap}
.tag{display:inline-block;font-size:12px;padding:1px 7px;border-radius:10px;border:1px solid #444;color:#bbb;margin:2px 4px 0 0}
.tag.verde{color:#7ee787;border-color:#2f5a35}
.tag.amarelo{color:#f2cc60;border-color:#5a4c22}
.dispositivo{flex-wrap:wrap}
.dispositivo .info{flex:1;min-width:160px}
.dispositivo .info b{display:block;overflow-wrap:anywhere}
.dispositivo .info small{color:#777}
.dispositivo.pedal .info b{color:#f2cc60}
.dica{color:#888;font-size:14px}
button:disabled{opacity:.45;cursor:default}
header{flex-wrap:wrap;gap:8px}
.cartao h2{font-size:13px;margin:0 0 2px;color:#999;text-transform:uppercase;letter-spacing:.06em}
.ajuste{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;padding:12px 0;border-bottom:1px solid #222}
.ajuste:last-child{border-bottom:0;padding-bottom:2px}
.ajuste .info{flex:1;min-width:220px}
.ajuste .info b{display:block}
.ajuste .info small{color:#888;display:block}
.ajuste.mudou .info b{color:#f2cc60}
.ajuste.mudou .info b::after{content:" (alterado)";font-weight:400;font-size:13px}
.ajuste .ctrl{display:flex;align-items:center;gap:8px}
.ajuste input[type=range]{width:170px;accent-color:#fff}
.ajuste input[type=number]{width:80px;padding:8px;border-radius:8px;border:1px solid #555;background:#111;color:#fff;font:inherit}
.ajuste select{padding:8px;border-radius:8px;border:1px solid #555;background:#111;color:#fff;font:inherit;max-width:100%}
.ajuste .un{color:#888;font-size:13px;min-width:22px}
.ajuste input[type=checkbox]{appearance:none;-webkit-appearance:none;width:54px;height:30px;border-radius:15px;background:#333;position:relative;cursor:pointer;margin:0;transition:background .15s}
.ajuste input[type=checkbox]::before{content:"";position:absolute;top:3px;left:3px;width:24px;height:24px;border-radius:50%;background:#999;transition:transform .15s}
.ajuste input[type=checkbox]:checked{background:#fff}
.ajuste input[type=checkbox]:checked::before{transform:translateX(24px);background:#000}
.form label{display:block;margin:12px 0 6px;color:#bbb}
.form label.check{display:flex;align-items:center;gap:8px;margin:10px 0}
.form .botoes{margin-top:12px}
.acoes{position:sticky;bottom:0;background:#000;padding:12px 0;border-top:1px solid #333;margin-top:4px}
.novo{margin-top:10px;width:100%}
#editor{display:none;flex-direction:column;height:92vh}
#editor[open]{display:flex}
#editor .topo input{flex:1;min-width:0;padding:8px 10px}
#editor textarea{flex:1;width:100%;margin:0;padding:12px 14px;border:0;resize:none;background:#000;color:#fff;
  font:15px/1.35 ui-monospace,Consolas,"DejaVu Sans Mono",monospace;white-space:pre;overflow:auto;outline:none;tab-size:4}
#editor .rodape{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:10px 14px;border-top:1px solid #333}
#editor .rodape .msg{flex:1;margin:0;min-width:180px}
#editor .rodape .dica{flex:1;min-width:180px}
"""

PAGINA_LOGIN = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Cifras - Entrar</title>
<style>%(css)s</style></head><body>
<form class="login" method="post" action="/login">
<h1>Cifras</h1>
<label for="u">Usuário</label><input type="text" id="u" name="usuario" autocomplete="username" autofocus required>
<label for="s">Senha</label><input type="password" id="s" name="senha" autocomplete="current-password" required>
<p class="erro">%(erro)s</p>
<button type="submit">Entrar</button>
</form></body></html>"""

PAGINA_SEM_SENHA = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Cifras</title>
<style>%(css)s</style></head><body><main><h1>Cifras</h1>
<p>Usuário e senha ainda não foram definidos. No Raspberry, rode:</p>
<pre>sudo python3 /opt/cifras/cifras-web.py --definir-senha</pre></main></body></html>"""

PAGINA_PRINCIPAL = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Cifras</title>
<style>%(css)s</style></head><body>
<header><h1>Cifras</h1><nav><button class="aba ativa" id="abaCifras">Músicas</button><button class="aba" id="abaPedal">Pedal</button><button class="aba" id="abaAjustes">Ajustes</button><button class="aba" id="abaSistema">Sistema</button><a href="/sair">Sair</a></nav></header>
<main id="sistema" hidden>
<div class="cartao"><h2>Wi-Fi de casa (internet)</h2>
<p id="wfAtual"></p>
<p class="dica">Toque em <b>Conectar</b> para o Raspberry usar o Wi-Fi de casa no lugar da rede "Cifras".
Se não conseguir, a rede "Cifras" liga de novo sozinha. As redes salvas também são usadas para <b>atualizar</b>.</p>
<ul id="wfLista"><li class="vazio">Carregando...</li></ul>
<div class="botoes" style="margin-top:12px"><button type="button" id="wfProcurar">Procurar redes</button><button type="button" class="sec" id="wfHotspot" hidden>Voltar para a rede "Cifras"</button></div>
<ul id="wfAchadas"></ul>
<form id="wfForm" class="form">
<label for="wfSsid">Nome da rede (como aparece no celular)</label>
<input type="text" id="wfSsid" maxlength="32" autocomplete="off" autocapitalize="none" spellcheck="false" required>
<label for="wfSenha">Senha do Wi-Fi (vazio se a rede não tem senha)</label>
<input type="password" id="wfSenha" maxlength="63" autocomplete="new-password">
<label class="check"><input type="checkbox" id="wfMostrar"> mostrar a senha</label>
<p id="wfMsg" class="msg" hidden></p>
<div class="botoes"><button type="submit" id="wfSalvar">Salvar e conectar</button><button type="button" class="sec" id="wfSoSalvar">Só salvar</button></div>
</form>
</div>
<div class="cartao"><h2>Endereço da página</h2>
<p class="dica">Abra a página por um nome, sem precisar do IP. Vale no Wi-Fi de casa e na rede "Cifras".
O endereço com o IP continua funcionando.</p>
<p>Endereço atual: <a id="nmAtual"></a></p>
<form id="nmForm" class="form">
<label for="nmNome">Nome (letras, números e hífen; o <b>.local</b> entra sozinho)</label>
<input type="text" id="nmNome" maxlength="50" placeholder="cifras" autocomplete="off" autocapitalize="none" spellcheck="false" required>
<p id="nmMsg" class="msg" hidden></p>
<div class="botoes"><button type="submit" id="nmSalvar">Salvar nome</button></div>
</form>
</div>
<div class="cartao"><h2>Atualizar o sistema</h2>
<p id="atVersao" class="dica"></p>
<p class="dica">Baixa a versão mais nova do GitHub. O Raspberry desliga a rede "Cifras", conecta no Wi-Fi de casa,
atualiza e liga a rede "Cifras" de novo (leva uns 2 a 5 minutos). Nesse tempo o celular desconecta:
depois conecte de novo na rede "Cifras" e recarregue esta página para ver o resultado.</p>
<p id="atMsg" class="msg" hidden></p>
<div class="botoes"><button id="atBotao">Atualizar pela internet</button></div>
</div>
<div class="cartao"><h2>Raspberry</h2>
<p class="dica">Desligue por aqui antes de tirar da tomada: evita estragar o cartão SD.</p>
<p id="sisMsg" class="msg" hidden></p>
<div class="botoes"><button class="perigo" id="sisDesligar">Desligar o Raspberry</button><button class="sec" id="sisReiniciar">Reiniciar</button></div>
</div>
</main>
<main id="ajustes" hidden>
<p class="dica">Ajustes da tela do Raspberry e do pedal. Mude o que quiser e toque em <b>Aplicar</b>:
a tela atualiza sozinha em poucos segundos (a cifra aberta continua aberta).</p>
<div id="ajLista"><p>Carregando...</p></div>
<div class="acoes">
<p id="ajMsg" class="msg" hidden></p>
<div class="botoes"><button id="ajAplicar" disabled>Aplicar</button><button class="sec" id="ajDesfazer" disabled>Desfazer alterações</button><button class="perigo" id="ajPadrao">Restaurar padrões</button></div>
</div>
</main>
<main id="pedal" hidden>
<div class="cartao">
<p id="btStatus">Carregando...</p>
<p id="btTarefa" class="msg" hidden></p>
<div class="botoes"><button id="btProcurar">Procurar pedal</button><button class="sec" id="btReiniciar">Reiniciar Bluetooth</button></div>
</div>
<ul id="btLista"></ul>
<p class="dica">Como conectar: ligue o Cube Turner em <b>modo de pareamento</b>, toque em <b>Procurar pedal</b>
e depois em <b>Conectar</b> no nome dele (aparece em amarelo). Depois disso ele reconecta sozinho sempre que for ligado.
Se não conectar, toque em <b>Esquecer</b>, coloque o pedal em pareamento de novo e repita.</p>
</main>
<main id="cifras">
<label id="zona" class="zona"><input type="file" id="arq" multiple accept=".txt,text/plain" hidden>
<b>Toque para escolher arquivos .txt</b><span>ou arraste e solte aqui (pode ser vários)</span></label>
<button class="sec novo" id="novaCifra">Escrever uma cifra nova</button>
<div id="msgs"></div>
<div class="barra"><input id="busca" type="search" placeholder="Buscar cifra..."><span id="total"></span></div>
<ul id="lista"></ul>
</main>
<dialog id="ver"><div class="topo"><b id="vtitulo"></b><div class="botoes"><button id="veditar">Editar</button><button class="sec" id="fechar">Fechar</button></div></div><pre id="vtexto"></pre></dialog>
<dialog id="editor"><div class="topo"><input type="text" id="edNome" maxlength="140" placeholder="Nome da música" aria-label="Nome da música" autocomplete="off"></div>
<textarea id="edTexto" wrap="off" spellcheck="false" autocapitalize="off" autocomplete="off" aria-label="Texto da cifra"
 placeholder="Escreva a cifra aqui: a linha dos acordes em cima da linha da letra. Use espaços para alinhar os acordes."></textarea>
<div class="rodape"><p id="edMsg" class="msg" hidden></p><span id="edDica" class="dica">Ctrl+S salva.</span>
<div class="botoes"><button id="edSalvar">Salvar</button><button class="sec" id="edCancelar">Cancelar</button></div></div></dialog>
<script>
var arquivos = [];
function $(id){ return document.getElementById(id); }
function norm(s){ return s.normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').toLowerCase(); }
function semAcento(s){
  return s.normalize('NFKD').replace(/[\\u0300-\\u036f]/g,'').replace(/[\\u2013\\u2014]/g,'-')
          .replace(/[\\u2018\\u2019\\u00b4]/g,"'").replace(/[^\\x20-\\x7e]/g,'').replace(/\\s+/g,' ').trim();
}
function tamanho(b){ return b < 1024 ? b + ' B' : (b/1024).toFixed(1) + ' KB'; }
async function api(url, opt){
  var r = await fetch(url, Object.assign({credentials:'same-origin'}, opt || {}));
  if (r.status === 401) { location.href = '/'; throw new Error('login'); }
  return r;
}
function msg(t, ok){
  var d = document.createElement('div'); d.className = 'msg ' + (ok ? 'ok' : 'erro'); d.textContent = t;
  $('msgs').prepend(d); setTimeout(function(){ d.remove(); }, 8000);
}
async function carregar(){
  var r = await api('/api/lista'); arquivos = await r.json(); mostrar();
}
function mostrar(){
  var q = norm($('busca').value.trim()), ul = $('lista');
  ul.textContent = '';
  $('total').textContent = arquivos.length + (arquivos.length === 1 ? ' cifra' : ' cifras');
  var lista = arquivos.filter(function(a){ return norm(a.nome).indexOf(q) >= 0; });
  lista.forEach(function(a){
    var li = document.createElement('li');
    var nome = document.createElement('button'); nome.className = 'nome';
    nome.textContent = a.nome.replace(/\\.txt$/i, ''); nome.title = 'Ver cifra';
    nome.onclick = function(){ ver(a.nome); };
    var tam = document.createElement('span'); tam.className = 'tam'; tam.textContent = tamanho(a.tamanho);
    var ed = document.createElement('button'); ed.className = 'sec'; ed.textContent = 'Editar';
    ed.onclick = function(){ editar(a.nome); };
    var del = document.createElement('button'); del.className = 'perigo'; del.textContent = 'Apagar';
    del.onclick = function(){ apagar(a.nome); };
    li.append(nome, tam, ed, del); ul.append(li);
  });
  if (!lista.length) {
    var li = document.createElement('li'); li.className = 'vazio';
    li.textContent = arquivos.length ? 'Nenhuma cifra encontrada na busca.' : 'Nenhuma cifra ainda. Envie arquivos .txt acima.';
    ul.append(li);
  }
}
async function enviar(files){
  for (var i = 0; i < files.length; i++) {
    var f = files[i];
    if (!/\\.txt$/i.test(f.name)) { msg(f.name + ': só arquivos .txt', false); continue; }
    if (f.size > %(max)d) { msg(f.name + ': arquivo grande demais', false); continue; }
    var salvo = semAcento(f.name);
    var existe = arquivos.some(function(a){ return a.nome.toLowerCase() === salvo.toLowerCase(); });
    if (existe && !confirm('"' + salvo + '" já existe. Substituir?')) continue;
    try {
      var r = await api('/api/enviar?nome=' + encodeURIComponent(f.name), {method:'POST', body:f});
      var t = await r.text();
      msg(r.ok ? 'Enviado: ' + t : f.name + ': ' + t, r.ok);
    } catch (e) { if (e.message !== 'login') msg(f.name + ': falha no envio', false); }
  }
  $('arq').value = '';
  carregar();
}
async function apagar(nome){
  if (!confirm('Apagar "' + nome + '"?')) return;
  var r = await api('/api/apagar?nome=' + encodeURIComponent(nome), {method:'POST'});
  msg(r.ok ? 'Apagado: ' + nome : nome + ': ' + await r.text(), r.ok);
  carregar();
}
var verNome = null;
async function ver(nome){
  var r = await api('/api/ver?nome=' + encodeURIComponent(nome));
  verNome = r.ok ? nome : null; $('veditar').hidden = !r.ok;
  $('vtitulo').textContent = nome.replace(/\\.txt$/i, '');
  $('vtexto').textContent = r.ok ? await r.text() : 'Erro ao abrir.';
  $('ver').showModal();
}
$('fechar').onclick = function(){ $('ver').close(); };
$('veditar').onclick = function(){ if (verNome) editar(verNome); };

/* ---------- Editor de cifras ---------- */
var edNome = null, edOriginal = '', edTitulo = '';
function tituloDe(nome){ return nome.replace(/\\.txt$/i, ''); }
async function editar(nome){
  var texto = '';
  if (nome) {
    var r;
    try { r = await api('/api/ver?nome=' + encodeURIComponent(nome)); } catch (e) { return; }
    if (!r.ok) { msg(nome + ': não consegui abrir', false); return; }
    texto = await r.text();
  }
  edNome = nome || null; edOriginal = texto; edTitulo = nome ? tituloDe(nome) : '';
  $('edNome').value = edTitulo; $('edTexto').value = texto;
  caixaMsg('edMsg', ''); $('edDica').hidden = false; $('edSalvar').disabled = false;
  if ($('ver').open) $('ver').close();
  $('editor').showModal();
  var foco = nome ? $('edTexto') : $('edNome');
  foco.focus(); if (nome) { foco.setSelectionRange(0, 0); foco.scrollTop = 0; }
}
function edMudou(){
  return $('editor').open && ($('edTexto').value !== edOriginal || $('edNome').value.trim() !== edTitulo);
}
function edFechar(){
  if (edMudou() && !confirm('Sair sem salvar as alterações?')) return;
  $('editor').close();
}
function edAviso(t, ok){ caixaMsg('edMsg', t, ok); $('edDica').hidden = !!t; }
async function edSalvar(){
  var titulo = tituloDe($('edNome').value.trim());
  if (!titulo) { edAviso('Digite o nome da música.', false); $('edNome').focus(); return; }
  var salvo = semAcento(titulo) + '.txt';
  var outro = arquivos.some(function(a){
    return a.nome.toLowerCase() === salvo.toLowerCase() && (!edNome || a.nome.toLowerCase() !== edNome.toLowerCase());
  });
  if (outro && !confirm('Já existe outra cifra "' + tituloDe(salvo) + '". Substituir ela por esta?')) return;
  var url = '/api/salvar?novo=' + encodeURIComponent(titulo + '.txt') +
            (edNome ? '&nome=' + encodeURIComponent(edNome) : '') + (outro ? '&substituir=1' : '');
  $('edSalvar').disabled = true; edAviso('Salvando...');
  try {
    var r = await api(url, {method: 'POST', headers: {'Content-Type': 'text/plain; charset=utf-8'},
                            body: $('edTexto').value});
    var t = await r.text();
    if (!r.ok) { edAviso(t, false); $('edSalvar').disabled = false; return; }
    edOriginal = $('edTexto').value; edTitulo = $('edNome').value.trim();
    $('editor').close(); msg('Salvo: ' + t, true); carregar();
  } catch (e) {
    if (e.message !== 'login') edAviso('Falha ao falar com o Raspberry. Nada foi perdido: tente de novo.', false);
    $('edSalvar').disabled = false;
  }
}
$('novaCifra').onclick = function(){ editar(null); };
$('edSalvar').onclick = edSalvar;
$('edCancelar').onclick = edFechar;
$('editor').addEventListener('cancel', function(e){ e.preventDefault(); edFechar(); });
$('editor').addEventListener('keydown', function(e){
  if ((e.ctrlKey || e.metaKey) && (e.key === 's' || e.key === 'S')) { e.preventDefault(); if (!$('edSalvar').disabled) edSalvar(); }
});
$('edNome').addEventListener('keydown', function(e){ if (e.key === 'Enter') { e.preventDefault(); $('edTexto').focus(); } });
$('edTexto').addEventListener('keydown', function(e){  /* Tab vira espacos (alinhar acordes) */
  if (e.key !== 'Tab' || e.shiftKey || e.ctrlKey || e.altKey) return;
  e.preventDefault(); document.execCommand('insertText', false, '    ');
});
$('arq').onchange = function(){ enviar(this.files); };
$('busca').oninput = mostrar;
var zona = $('zona');
['dragenter','dragover'].forEach(function(ev){ zona.addEventListener(ev, function(e){ e.preventDefault(); zona.classList.add('sobre'); }); });
['dragleave','drop'].forEach(function(ev){ zona.addEventListener(ev, function(e){ e.preventDefault(); zona.classList.remove('sobre'); }); });
zona.addEventListener('drop', function(e){ enviar(e.dataTransfer.files); });
document.addEventListener('dragover', function(e){ e.preventDefault(); });
document.addEventListener('drop', function(e){ e.preventDefault(); });

/* ---------- Pedal Bluetooth ---------- */
var btTimer = null, btOcupado = false;
var ABAS = {cifras: 'abaCifras', pedal: 'abaPedal', ajustes: 'abaAjustes', sistema: 'abaSistema'};
function aba(qual){
  Object.keys(ABAS).forEach(function(k){
    $(k).hidden = k !== qual; $(ABAS[k]).classList.toggle('ativa', k === qual);
  });
  clearInterval(btTimer); btTimer = null;
  if (qual === 'pedal') { btAtualizar(); btTimer = setInterval(btAtualizar, 2000); }
  if (qual === 'sistema') { wfCarregar(); nmCarregar(); atEstado(); btTimer = setInterval(atEstado, 3000); }
  if (qual === 'ajustes' && !ajPendentes().length) ajCarregar();
  try { history.replaceState(null, '', qual === 'cifras' ? '#' : '#' + qual); } catch (e) {}
}
$('abaCifras').onclick = function(){ aba('cifras'); };
$('abaPedal').onclick = function(){ aba('pedal'); };
$('abaAjustes').onclick = function(){ aba('ajustes'); };
$('abaSistema').onclick = function(){ aba('sistema'); };
function tag(texto, cor){ var s = document.createElement('span'); s.className = 'tag ' + (cor || ''); s.textContent = texto; return s; }
function sinal(r){ if (typeof r !== 'number') return ''; return r > -60 ? 'sinal forte' : r > -80 ? 'sinal médio' : 'sinal fraco'; }
async function btAtualizar(){
  var r; try { r = await api('/api/bt'); } catch (e) { return; }
  if (!r.ok) { $('btStatus').textContent = 'Erro ao ler o Bluetooth.'; return; }
  var e = await r.json(), t = e.tarefa || {};
  btOcupado = !!t.rodando;
  var st = !e.disponivel ? 'Bluetooth não encontrado neste Raspberry.' :
           !e.ligado ? 'Bluetooth desligado (toque em Procurar para ligar).' :
           (e.status || 'Bluetooth ligado.');
  if (e.procurando) st += ' — procurando...';
  $('btStatus').textContent = st;
  var tt = $('btTarefa');
  if (t.texto && (t.rodando || Date.now() / 1000 - t.quando < 60)) {
    tt.hidden = false; tt.textContent = t.texto;
    tt.className = 'msg' + (t.ok === true ? ' ok' : t.ok === false ? ' erro' : '');
  } else tt.hidden = true;
  $('btProcurar').disabled = btOcupado; $('btReiniciar').disabled = btOcupado;
  $('btProcurar').textContent = e.procurando ? 'Procurando...' : 'Procurar pedal';
  var ul = $('btLista'); ul.textContent = '';
  e.dispositivos.forEach(function(d){
    var li = document.createElement('li'); li.className = 'dispositivo' + (d.pedal ? ' pedal' : '');
    var info = document.createElement('div'); info.className = 'info';
    var b = document.createElement('b'); b.textContent = d.nome || '(sem nome)';
    var sm = document.createElement('small'); sm.textContent = d.mac;
    info.append(b, sm, document.createElement('br'));
    if (d.conectado) info.append(tag('conectado', 'verde'));
    if (d.salvo) info.append(tag('pedal escolhido', 'amarelo'));
    if (d.pareado && !d.conectado) info.append(tag('pareado'));
    if (sinal(d.rssi)) info.append(tag(sinal(d.rssi)));
    var bts = document.createElement('div'); bts.className = 'botoes';
    li.append(info, bts);
    function botao(txt, cls, acao, pergunta){
      var x = document.createElement('button'); x.textContent = txt; if (cls) x.className = cls;
      x.disabled = btOcupado;
      x.onclick = function(){ if (!pergunta || confirm(pergunta)) btAcao(acao, d.mac); };
      bts.append(x);
    }
    if (!d.conectado) botao('Conectar', '', 'conectar');
    else botao('Desconectar', 'sec', 'desconectar');
    if (d.pareado || d.salvo) botao('Esquecer', 'perigo', 'esquecer', 'Esquecer "' + (d.nome || d.mac) + '"? Vai precisar parear de novo.');
    ul.append(li);
  });
  if (!e.dispositivos.length) {
    var li = document.createElement('li'); li.className = 'vazio';
    li.textContent = 'Nenhum dispositivo. Coloque o pedal em modo de pareamento e toque em Procurar pedal.';
    ul.append(li);
  }
}
async function btAcao(acao, mac){
  var url = '/api/bt/' + acao + (mac ? '?mac=' + encodeURIComponent(mac) : '');
  try {
    var r = await api(url, {method:'POST'});
    if (!r.ok) { alert(await r.text()); return; }
  } catch (e) { if (e.message !== 'login') alert('Falha ao falar com o Raspberry'); return; }
  btAtualizar();
}
$('btProcurar').onclick = function(){ btAcao('procurar'); };
$('btReiniciar').onclick = function(){ btAcao('reiniciar'); };

/* ---------- Ajustes ---------- */
var ajDados = [], ajCampos = {};
function ajMsg(t, ok){
  var p = $('ajMsg'); p.hidden = !t; p.textContent = t || '';
  p.className = 'msg' + (ok === true ? ' ok' : ok === false ? ' erro' : '');
}
function ajFmt(a, v){
  if (a.tipo === 'bool') return v ? 'ligado' : 'desligado';
  if (a.tipo === 'opcoes') {
    var op = (a.opcoes || []).filter(function(o){ return o[0] === v; })[0];
    return op ? op[1] : String(v);
  }
  return v + ' ' + (a.unidade || '');
}
async function ajCarregar(){
  var r; try { r = await api('/api/ajustes'); } catch (e) { return; }
  if (!r.ok) { ajMsg('Erro ao ler os ajustes.', false); return; }
  ajDados = await r.json(); ajMostrar();
}
function ajMostrar(){
  var box = $('ajLista'), grupo = null, cartao = null;
  box.textContent = ''; ajCampos = {};
  ajDados.forEach(function(a){
    if (a.grupo !== grupo) {
      grupo = a.grupo; cartao = document.createElement('div'); cartao.className = 'cartao';
      var h = document.createElement('h2'); h.textContent = grupo; cartao.append(h); box.append(cartao);
    }
    var linha = document.createElement('div'); linha.className = 'ajuste';
    var info = document.createElement('div'); info.className = 'info';
    var b = document.createElement('b'); b.textContent = a.titulo;
    var sm = document.createElement('small'); sm.textContent = a.desc + ' Padrão: ' + ajFmt(a, a.padrao) + '.';
    info.append(b, sm);
    var ctrl = document.createElement('div'); ctrl.className = 'ctrl';
    var campo;
    if (a.tipo === 'bool') {
      var cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = !!a.valor;
      cb.setAttribute('aria-label', a.titulo); cb.onchange = ajMarcar; ctrl.append(cb);
      campo = {ler: function(){ return cb.checked ? 1 : 0; }, escrever: function(v){ cb.checked = !!v; }};
    } else if (a.tipo === 'opcoes') {
      var sel = document.createElement('select'); sel.setAttribute('aria-label', a.titulo);
      (a.opcoes || []).forEach(function(o){
        var op = document.createElement('option'); op.value = o[0]; op.textContent = o[1]; sel.append(op);
      });
      sel.value = a.valor; sel.onchange = ajMarcar; ctrl.append(sel);
      campo = {ler: function(){ return Number(sel.value); }, escrever: function(v){ sel.value = v; }};
    } else {
      var rg = document.createElement('input'); rg.type = 'range';
      var nb = document.createElement('input'); nb.type = 'number'; nb.inputMode = 'numeric';
      [rg, nb].forEach(function(x){ x.min = a.min; x.max = a.max; x.step = 1; x.value = a.valor; x.setAttribute('aria-label', a.titulo); });
      rg.oninput = function(){ nb.value = rg.value; ajMarcar(); };
      nb.oninput = function(){ if (nb.value !== '') rg.value = nb.value; ajMarcar(); };
      var un = document.createElement('span'); un.className = 'un'; un.textContent = a.unidade || '';
      ctrl.append(rg, nb, un);
      campo = {ler: function(){ return nb.value === '' ? NaN : Number(nb.value); },
               escrever: function(v){ nb.value = v; rg.value = v; }};
    }
    campo.a = a; campo.linha = linha; ajCampos[a.chave] = campo;
    linha.append(info, ctrl); cartao.append(linha);
  });
  ajMarcar();
}
function ajPendentes(){
  return Object.keys(ajCampos).filter(function(k){ return ajCampos[k].ler() !== ajCampos[k].a.valor; });
}
function ajMarcar(){
  Object.keys(ajCampos).forEach(function(k){
    var c = ajCampos[k]; c.linha.classList.toggle('mudou', c.ler() !== c.a.valor);
  });
  var n = ajPendentes().length;
  $('ajAplicar').disabled = !n; $('ajDesfazer').disabled = !n;
  $('ajAplicar').textContent = n ? 'Aplicar (' + n + ')' : 'Aplicar';
}
async function ajAplicar(){
  var valores = {}, erro = '';
  Object.keys(ajCampos).forEach(function(k){
    var c = ajCampos[k], v = c.ler();
    if (!erro && (!Number.isInteger(v) || v < c.a.min || v > c.a.max))
      erro = c.a.titulo + ': use um número entre ' + c.a.min + ' e ' + c.a.max + '.';
    valores[k] = v;
  });
  if (erro) { ajMsg(erro, false); return; }
  var hs = ajCampos.HOTSPOT;
  if (hs && hs.a.valor === 1 && valores.HOTSPOT === 0 &&
      !confirm('Desligar a rede Wi-Fi própria? Depois de reiniciar, o Raspberry usa o Wi-Fi de casa. Se nenhuma rede salva conectar em 1 minuto, a rede própria liga de novo.')) return;
  var reboot = ajDados.some(function(a){ return a.reboot && valores[a.chave] !== a.valor; });
  $('ajAplicar').disabled = true; ajMsg('Salvando...');
  try {
    var r = await api('/api/ajustes', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(valores)});
    if (!r.ok) { ajMsg(await r.text(), false); ajMarcar(); return; }
    ajDados = await r.json(); ajMostrar();
    ajMsg('Aplicado! A tela do Raspberry atualiza em alguns segundos.' +
          (reboot ? ' A mudança da rede Wi-Fi vale depois de reiniciar o Raspberry.' : ''), true);
  } catch (e) { if (e.message !== 'login') ajMsg('Falha ao falar com o Raspberry.', false); ajMarcar(); }
}
$('ajAplicar').onclick = ajAplicar;
$('ajDesfazer').onclick = function(){
  Object.keys(ajCampos).forEach(function(k){ ajCampos[k].escrever(ajCampos[k].a.valor); });
  ajMarcar(); ajMsg('');
};
$('ajPadrao').onclick = function(){
  if (!confirm('Voltar todos os ajustes para o padrão e aplicar?')) return;
  Object.keys(ajCampos).forEach(function(k){ ajCampos[k].escrever(ajCampos[k].a.padrao); });
  ajMarcar();
  if (ajPendentes().length) ajAplicar(); else ajMsg('Já está tudo no padrão.', true);
};
/* ---------- Wi-Fi de casa ---------- */
var wfRedes = [];
function caixaMsg(id, t, ok){
  var p = $(id); p.hidden = !t; p.textContent = t || '';
  p.className = 'msg' + (ok === true ? ' ok' : ok === false ? ' erro' : '');
}
async function wfCarregar(){
  var r; try { r = await api('/api/wifi'); } catch (e) { return; }
  var ul = $('wfLista'); ul.textContent = '';
  if (!r.ok) { caixaMsg('wfMsg', await r.text(), false); return; }
  var est = await r.json(), usando = est.redes.find(function(w){ return w.conectada; });
  wfRedes = est.redes;
  $('wfAtual').textContent = usando ? 'Conectado no Wi-Fi "' + usando.ssid + '".'
    : est.hotspot ? 'Usando a rede própria "Cifras".' : 'Wi-Fi desconectado.';
  $('wfHotspot').hidden = est.hotspot;
  if (est.erro && !$('wfMsg').textContent) caixaMsg('wfMsg', est.erro, false);
  wfRedes.forEach(function(w){
    var li = document.createElement('li');
    var b = document.createElement('b'); b.className = 'nome'; b.textContent = w.ssid;
    var x = document.createElement('button'); x.className = 'perigo'; x.textContent = 'Esquecer';
    x.onclick = function(){ wfRemover(w); };
    if (w.conectada) {
      var t = document.createElement('span'); t.className = 'tag verde'; t.textContent = 'conectada'; li.append(b, t, x);
    } else {
      var c = document.createElement('button'); c.textContent = 'Conectar';
      c.onclick = function(){ wfConectar(w); }; li.append(b, c, x);
    }
    ul.append(li);
  });
  if (!wfRedes.length) {
    var li = document.createElement('li'); li.className = 'vazio';
    li.textContent = 'Nenhuma rede salva. Adicione o Wi-Fi de casa abaixo.'; ul.append(li);
  }
}
async function wfTrocar(url, aviso, pronto){
  if (!confirm(aviso)) return;
  caixaMsg('wfMsg', 'Aguarde...');
  try {
    var r = await api(url, {method: 'POST'});
    caixaMsg('wfMsg', r.ok ? pronto : await r.text(), r.ok);
  } catch (e) { if (e.message !== 'login') caixaMsg('wfMsg', 'Falha ao falar com o Raspberry.', false); }
}
function wfEndereco(){ return $('nmAtual').href || 'http://cifras.local'; }
function wfConectar(w){
  return wfTrocar('/api/wifi/conectar?uuid=' + encodeURIComponent(w.uuid),
    'Conectar o Raspberry no Wi-Fi "' + w.ssid + '"? A rede atual desliga e esta página sai do ar.',
    'Conectando... Coloque o celular no Wi-Fi "' + w.ssid + '" e abra ' + wfEndereco() +
    '. Se a rede "Cifras" aparecer de novo em uns 3 minutos, não deu certo: conecte nela para ver o motivo.');
}
$('wfHotspot').onclick = function(){
  wfTrocar('/api/wifi/hotspot', 'Desligar o Wi-Fi de casa e ligar a rede própria "Cifras"?',
    'Trocando... Conecte o celular na rede "Cifras" e abra ' + wfEndereco() + '.');
};
$('wfProcurar').onclick = async function(){
  var bt = this, ul = $('wfAchadas'); bt.disabled = true; bt.textContent = 'Procurando...'; ul.textContent = '';
  try {
    var r = await api('/api/wifi/procurar');
    if (!r.ok) caixaMsg('wfMsg', await r.text(), false);
    else {
      var redes = await r.json(); caixaMsg('wfMsg', redes.length ? '' : 'Nenhuma rede encontrada. Digite o nome abaixo.', false);
      redes.forEach(function(w){
        var li = document.createElement('li'), b = document.createElement('button'), s = document.createElement('span');
        b.type = 'button'; b.className = 'nome'; b.textContent = w.ssid;
        s.className = 'tam'; s.textContent = (w.senha ? 'com senha' : 'aberta') + ' - sinal ' + w.sinal;
        b.onclick = function(){ $('wfSsid').value = w.ssid; $('wfSenha').value = ''; $(w.senha ? 'wfSenha' : 'wfSalvar').focus(); };
        li.append(b, s); ul.append(li);
      });
    }
  } catch (e) { if (e.message !== 'login') caixaMsg('wfMsg', 'A busca falhou. Digite o nome da rede abaixo.', false); }
  bt.disabled = false; bt.textContent = 'Procurar redes';
};
async function wfRemover(w){
  if (!confirm('Esquecer a rede "' + w.ssid + '"?')) return;
  try {
    var r = await api('/api/wifi/remover?uuid=' + encodeURIComponent(w.uuid), {method: 'POST'});
    caixaMsg('wfMsg', r.ok ? 'Rede "' + w.ssid + '" esquecida.' : await r.text(), r.ok);
  } catch (e) { if (e.message !== 'login') caixaMsg('wfMsg', 'Falha ao falar com o Raspberry.', false); }
  wfCarregar();
}
$('wfMostrar').onchange = function(){ $('wfSenha').type = this.checked ? 'text' : 'password'; };
$('wfForm').onsubmit = function(ev){ ev.preventDefault(); wfGravar(true); };
$('wfSoSalvar').onclick = function(){ if ($('wfForm').reportValidity()) wfGravar(false); };
async function wfGravar(conectar){
  var salva = false;
  var ssid = $('wfSsid').value.trim(), senha = $('wfSenha').value;
  if (senha && (senha.length < 8 || senha.length > 63)) { caixaMsg('wfMsg', 'A senha do Wi-Fi tem de 8 a 63 caracteres.', false); return; }
  if (!senha && !confirm('Salvar a rede "' + ssid + '" sem senha (rede aberta)?')) return;
  $('wfSalvar').disabled = true; caixaMsg('wfMsg', 'Salvando...');
  try {
    var r = await api('/api/wifi/adicionar', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                             body: JSON.stringify({ssid: ssid, senha: senha})});
    if (r.ok) {
      caixaMsg('wfMsg', 'Rede "' + ssid + '" salva.', true); salva = true;
      $('wfSsid').value = ''; $('wfSenha').value = '';
    } else caixaMsg('wfMsg', await r.text(), false);
  } catch (e) { if (e.message !== 'login') caixaMsg('wfMsg', 'Falha ao falar com o Raspberry.', false); }
  $('wfSalvar').disabled = false;
  await wfCarregar();
  var w = wfRedes.find(function(x){ return x.ssid === ssid; });
  if (salva && conectar && w) await wfConectar(w);
}

/* ---------- Nome da pagina (cifras.local) ---------- */
function nmMostrar(e){
  var end = e.ativo || (e.nome ? e.nome + '.local' : ''), a = $('nmAtual');
  a.textContent = end ? 'http://' + end : 'só pelo IP';
  if (end) a.href = 'http://' + end; else a.removeAttribute('href');
  $('nmNome').value = e.nome;
  return end;
}
async function nmCarregar(){
  try { var r = await api('/api/nome'); if (r.ok) nmMostrar(await r.json()); } catch (e) {}
}
$('nmForm').onsubmit = async function(ev){
  ev.preventDefault();
  $('nmSalvar').disabled = true; caixaMsg('nmMsg', 'Salvando...');
  try {
    var r = await api('/api/nome', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                    body: JSON.stringify({nome: $('nmNome').value})});
    if (r.ok) {
      var e = await r.json(), end = nmMostrar(e);
      caixaMsg('nmMsg', 'Pronto! Abra http://' + end + ' (vai pedir usuário e senha de novo).' +
        (e.ativo && e.ativo !== e.nome + '.local' ? ' Outro aparelho da rede já usa "' + e.nome + '", por isso o nome mudou.' : ''), true);
    } else caixaMsg('nmMsg', await r.text(), false);
  } catch (e) { if (e.message !== 'login') caixaMsg('nmMsg', 'Falha ao falar com o Raspberry.', false); }
  $('nmSalvar').disabled = false;
};

/* ---------- Atualizar pela internet ---------- */
async function atEstado(){
  var r; try { r = await api('/api/atualizar'); } catch (e) { return; }  /* fora do ar durante a atualizacao */
  if (!r.ok) return;
  var e = await r.json();
  $('atVersao').textContent = e.versao ? 'Versão instalada: ' + e.versao
                                       : 'Versão instalada: ainda não foi atualizado pela internet.';
  if (e.rodando) caixaMsg('atMsg', 'Atualizando: ' + (e.status || 'aguarde...'));
  else if (e.resultado) caixaMsg('atMsg', 'Última atualização (' +
      new Date(e.resultado.quando * 1000).toLocaleString('pt-BR') + '): ' + e.resultado.texto, e.resultado.ok);
  else caixaMsg('atMsg', '');
  $('atBotao').disabled = e.rodando;
}
$('atBotao').onclick = async function(){
  var aviso = wfRedes.length ? '' : '\\n\\nATENÇÃO: nenhum Wi-Fi de casa salvo. Só vai funcionar com o cabo de rede ligado.';
  if (!confirm('Atualizar o sistema pela internet agora?\\n\\nA rede "Cifras" desliga por alguns minutos e o celular desconecta. ' +
               'Depois conecte de novo na rede "Cifras" e recarregue a página.' + aviso)) return;
  $('atBotao').disabled = true;
  try {
    var r = await api('/api/atualizar', {method: 'POST'});
    if (!r.ok) { caixaMsg('atMsg', await r.text(), false); $('atBotao').disabled = false; return; }
    caixaMsg('atMsg', 'Atualizando... A rede "Cifras" vai desligar agora. Em uns 2 a 5 minutos conecte de novo nela e recarregue a página.');
  } catch (e) {
    if (e.message !== 'login') { caixaMsg('atMsg', 'Falha ao falar com o Raspberry.', false); $('atBotao').disabled = false; }
  }
};

/* ---------- Desligar / reiniciar ---------- */
async function sistema(acao){
  var desligar = acao === 'desligar';
  if (!confirm(desligar ? 'Desligar o Raspberry agora? Para ligar de novo, tire da tomada e coloque de volta.'
                        : 'Reiniciar o Raspberry agora? A página volta em cerca de 1 minuto.')) return;
  $('sisDesligar').disabled = true; $('sisReiniciar').disabled = true;
  var p = $('sisMsg');
  try {
    var r = await api('/api/sistema/' + acao, {method: 'POST'});
    if (!r.ok) throw new Error(await r.text());
    p.className = 'msg ok';
    p.textContent = desligar ? 'Desligando... Espere uns 20 segundos (a luz verde do Raspberry para de piscar) e pode tirar da tomada.'
                             : 'Reiniciando... Reconecte no Wi-Fi e recarregue a página em cerca de 1 minuto.';
  } catch (e) {
    if (e.message === 'login') return;
    p.className = 'msg erro'; p.textContent = 'Falha ao falar com o Raspberry.';
    $('sisDesligar').disabled = false; $('sisReiniciar').disabled = false;
  }
  p.hidden = false;
}
$('sisDesligar').onclick = function(){ sistema('desligar'); };
$('sisReiniciar').onclick = function(){ sistema('reiniciar'); };

window.addEventListener('beforeunload', function(e){
  if (ajPendentes().length || edMudou()) { e.preventDefault(); e.returnValue = ''; }
});

if (ABAS[location.hash.slice(1)]) aba(location.hash.slice(1));
carregar();
</script></body></html>"""


# ----------------------------------------------------------------------------
# Servidor
# ----------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "Cifras"
    sys_version = ""
    conf = None

    # --- utilitarios ---
    def responder(self, codigo, corpo, tipo="text/html; charset=utf-8", extras=None):
        if isinstance(corpo, str):
            corpo = corpo.encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extras or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corpo)

    def redirecionar(self, destino, extras=None):
        self.send_response(303)
        self.send_header("Location", destino)
        self.send_header("Content-Length", "0")
        for k, v in (extras or []):
            self.send_header(k, v)
        self.end_headers()

    def ler_corpo(self, limite):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if n < 0 or n > limite:
            return None
        return self.rfile.read(n)

    def assinatura(self, exp):
        c = self.conf
        msg = ("%s|%d" % (c["usuario"], exp)).encode("utf-8")
        return hmac.new(bytes.fromhex(c["segredo"]), msg, hashlib.sha256).hexdigest()

    def logado(self):
        if not self.conf:
            return False
        try:
            valor = SimpleCookie(self.headers.get("Cookie", ""))[COOKIE].value
            exp_txt, sig = valor.split(".", 1)
            exp = int(exp_txt)
        except (KeyError, ValueError, CookieError):
            return False
        return exp > time.time() and hmac.compare_digest(sig, self.assinatura(exp))

    def json_ajustes(self):
        valores = ler_ajustes()
        return json.dumps([dict(a, valor=valores[a["chave"]]) for a in AJUSTES])

    def nome_da_url(self):
        q = parse_qs(urlparse(self.path).query)
        return nome_valido(q.get("nome", [""])[0])

    def salvar_editado(self):
        """Editor da pagina: grava o texto de uma cifra (nova ou existente), podendo
        trocar o nome. ?nome=<arquivo atual> (vazio = cifra nova) &novo=<nome desejado>."""
        def erro(codigo, texto):
            return self.responder(codigo, texto, "text/plain; charset=utf-8")
        q = parse_qs(urlparse(self.path).query)
        pedido_antigo = q.get("nome", [""])[0]
        pedido_novo = q.get("novo", [""])[0] or pedido_antigo
        antigo = nome_valido(pedido_antigo) if pedido_antigo else None
        if pedido_antigo and (not antigo or not os.path.isfile(os.path.join(PASTA, antigo))):
            return erro(404, "A cifra original nao existe mais (foi apagada ou renomeada?).")
        if antigo and nome_valido(pedido_novo) == antigo:
            novo = antigo  # mesmo nome: mantem como esta (mesmo se tiver acento)
        else:
            novo = nome_valido(sem_acento(pedido_novo))
        if not novo:
            return erro(400, "Nome invalido (use letras e numeros, sem / \\ : * ? \" < > |).")
        mesmo_arquivo = bool(antigo) and novo.lower() == antigo.lower()
        if (not mesmo_arquivo and os.path.exists(os.path.join(PASTA, novo))
                and q.get("substituir", [""])[0] != "1"):
            return erro(409, "Ja existe uma cifra chamada \"%s\"." % novo[:-4])
        dados = self.ler_corpo(MAX_ARQUIVO)
        if dados is None:
            return erro(413, "Texto grande demais.")
        try:
            texto = dados.decode("utf-8")
        except UnicodeDecodeError:
            return erro(400, "Texto invalido.")
        texto = texto.replace("\r\n", "\n").replace("\r", "\n")
        crlf = False  # mantem o fim de linha do Windows se o arquivo ja usava
        if antigo:
            try:
                with open(os.path.join(PASTA, antigo), "rb") as f:
                    crlf = b"\r\n" in f.read()
            except OSError:
                pass
        if crlf:
            texto = texto.replace("\n", "\r\n")
        try:
            if antigo and novo != antigo:
                # renomeia antes de gravar: num cartao FAT, "musica.txt" -> "Musica.txt"
                # e o mesmo arquivo, entao gravar e apagar o antigo apagaria tudo
                os.replace(os.path.join(PASTA, antigo), os.path.join(PASTA, novo))
            salvar(novo, texto.encode("utf-8"))
        except OSError as e:
            return erro(500, "Erro ao salvar: %s" % e)
        return self.responder(200, novo, "text/plain; charset=utf-8")

    # --- rotas ---
    def do_GET(self):
        rota = urlparse(self.path).path
        if not self.conf:
            return self.responder(503, PAGINA_SEM_SENHA % {"css": CSS})
        if rota == "/sair":
            return self.redirecionar("/", [("Set-Cookie", "%s=; Path=/; Max-Age=0" % COOKIE)])
        if not self.logado():
            if rota.startswith("/api/"):
                return self.responder(401, "login necessario", "text/plain; charset=utf-8")
            return self.responder(200, PAGINA_LOGIN % {"css": CSS, "erro": ""})
        if rota == "/":
            return self.responder(200, PAGINA_PRINCIPAL % {"css": CSS, "max": MAX_ARQUIVO})
        if rota == "/api/lista":
            return self.responder(200, json.dumps(listar()), "application/json")
        if rota == "/api/ver":
            nome = self.nome_da_url()
            caminho = os.path.join(PASTA, nome) if nome else None
            if not caminho or not os.path.isfile(caminho):
                return self.responder(404, "nao encontrado", "text/plain; charset=utf-8")
            return self.responder(200, ler_texto(caminho), "text/plain; charset=utf-8")
        if rota == "/api/bt":
            return self.responder(200, json.dumps(Bluetooth.estado()), "application/json")
        if rota == "/api/ajustes":
            return self.responder(200, self.json_ajustes(), "application/json")
        if rota == "/api/wifi":
            try:
                return self.responder(200, json.dumps(wifi_estado()), "application/json")
            except OSError as e:
                return self.responder(500, "Erro no NetworkManager: %s" % e, "text/plain; charset=utf-8")
        if rota == "/api/wifi/procurar":
            try:
                return self.responder(200, json.dumps(wifi_procurar()), "application/json")
            except OSError as e:
                return self.responder(500, "Nao consegui procurar (%s). Digite o nome da rede." % e,
                                      "text/plain; charset=utf-8")
        if rota == "/api/nome":
            return self.responder(200, json.dumps(estado_nome_local()), "application/json")
        if rota == "/api/atualizar":
            return self.responder(200, json.dumps(estado_atualizacao()), "application/json")
        self.responder(404, "nao encontrado", "text/plain; charset=utf-8")

    def do_POST(self):
        rota = urlparse(self.path).path
        if not self.conf:
            return self.responder(503, PAGINA_SEM_SENHA % {"css": CSS})
        if rota == "/login":
            corpo = self.ler_corpo(4096) or b""
            dados = parse_qs(corpo.decode("utf-8", "replace"))
            usuario = dados.get("usuario", [""])[0]
            senha = dados.get("senha", [""])[0]
            c = self.conf
            ok_usuario = hmac.compare_digest(usuario.encode("utf-8"), c["usuario"].encode("utf-8"))
            ok_senha = hmac.compare_digest(hash_senha(senha, bytes.fromhex(c["salt"])), c["hash"])
            if ok_usuario and ok_senha:
                exp = int(time.time()) + SESSAO_SEG
                cookie = "%s=%d.%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Strict" % (
                    COOKIE, exp, self.assinatura(exp), SESSAO_SEG)
                return self.redirecionar("/", [("Set-Cookie", cookie)])
            time.sleep(1.5)  # dificulta tentativas de adivinhar a senha
            return self.responder(401, PAGINA_LOGIN % {"css": CSS, "erro": "Usuário ou senha incorretos."})

        if not self.logado():
            return self.responder(401, "login necessario", "text/plain; charset=utf-8")

        if rota == "/api/enviar":
            q = parse_qs(urlparse(self.path).query)
            nome = nome_valido(sem_acento(q.get("nome", [""])[0]))
            if not nome:
                return self.responder(400, "nome de arquivo invalido (use .txt, sem / \\ : * ? \" < > |)",
                                      "text/plain; charset=utf-8")
            dados = self.ler_corpo(MAX_ARQUIVO)
            if dados is None:
                return self.responder(413, "arquivo grande demais", "text/plain; charset=utf-8")
            try:
                salvar(nome, dados)
            except OSError as e:
                return self.responder(500, "erro ao salvar: %s" % e, "text/plain; charset=utf-8")
            return self.responder(200, nome, "text/plain; charset=utf-8")

        if rota == "/api/salvar":
            return self.salvar_editado()

        if rota == "/api/apagar":
            nome = self.nome_da_url()
            caminho = os.path.join(PASTA, nome) if nome else None
            if not caminho or not os.path.isfile(caminho):
                return self.responder(404, "nao encontrado", "text/plain; charset=utf-8")
            try:
                os.remove(caminho)
                os.sync()
            except OSError as e:
                return self.responder(500, "erro ao apagar: %s" % e, "text/plain; charset=utf-8")
            return self.responder(200, "ok", "text/plain; charset=utf-8")

        if rota == "/api/ajustes":
            corpo = self.ler_corpo(16384)
            try:
                novos = json.loads((corpo or b"").decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self.responder(400, "dados invalidos", "text/plain; charset=utf-8")
            valores, erro = validar_ajustes(novos)
            if erro:
                return self.responder(400, erro, "text/plain; charset=utf-8")
            try:
                salvar_ajustes(valores)
            except OSError as e:
                return self.responder(500, "erro ao salvar: %s" % e, "text/plain; charset=utf-8")
            return self.responder(200, self.json_ajustes(), "application/json")

        if rota == "/api/wifi/adicionar":
            try:
                dados = json.loads((self.ler_corpo(4096) or b"").decode("utf-8"))
                ssid, senha = str(dados.get("ssid", "")), str(dados.get("senha", ""))
            except (ValueError, UnicodeDecodeError, AttributeError):
                return self.responder(400, "dados invalidos", "text/plain; charset=utf-8")
            erro = wifi_adicionar(ssid, senha)
            if erro:
                return self.responder(400, erro, "text/plain; charset=utf-8")
            return self.responder(200, "ok", "text/plain; charset=utf-8")

        if rota in ("/api/wifi/conectar", "/api/wifi/hotspot"):
            uuid = ""
            if rota.endswith("conectar"):
                uuid = parse_qs(urlparse(self.path).query).get("uuid", [""])[0]
                if not RE_UUID.match(uuid):
                    return self.responder(400, "rede invalida", "text/plain; charset=utf-8")
            erro = wifi_trocar(uuid)
            if erro:
                return self.responder(409, erro, "text/plain; charset=utf-8")
            return self.responder(200, "ok", "text/plain; charset=utf-8")

        if rota == "/api/wifi/remover":
            uuid = parse_qs(urlparse(self.path).query).get("uuid", [""])[0]
            if not RE_UUID.match(uuid):
                return self.responder(400, "rede invalida", "text/plain; charset=utf-8")
            erro = wifi_remover(uuid)
            if erro:
                return self.responder(400, erro, "text/plain; charset=utf-8")
            return self.responder(200, "ok", "text/plain; charset=utf-8")

        if rota == "/api/nome":
            try:
                nome = str(json.loads((self.ler_corpo(4096) or b"").decode("utf-8")).get("nome", ""))
            except (ValueError, UnicodeDecodeError, AttributeError):
                return self.responder(400, "dados invalidos", "text/plain; charset=utf-8")
            erro = trocar_nome_local(nome)
            if erro:
                return self.responder(400, erro, "text/plain; charset=utf-8")
            return self.responder(200, json.dumps(estado_nome_local()), "application/json")

        if rota == "/api/atualizar":
            erro = iniciar_atualizacao()
            if erro:
                return self.responder(409, erro, "text/plain; charset=utf-8")
            return self.responder(200, "ok", "text/plain; charset=utf-8")

        if rota in ("/api/sistema/desligar", "/api/sistema/reiniciar"):
            desligar = rota.endswith("desligar")

            def executar():
                time.sleep(1.5)  # da tempo da resposta chegar no celular
                try:
                    os.sync()
                except AttributeError:
                    pass
                if desligar:
                    cod, _, _ = _rodar(["sudo", "shutdown", "0"], 30)
                    if cod != 0:  # sem sudo: tenta direto
                        _rodar(["systemctl", "poweroff"], 30)
                else:
                    _rodar(["systemctl", "reboot"], 30)
            threading.Thread(target=executar, daemon=True).start()
            return self.responder(200, "ok", "text/plain; charset=utf-8")

        if rota.startswith("/api/bt/"):
            acao = rota[len("/api/bt/"):]
            q = parse_qs(urlparse(self.path).query)
            mac = q.get("mac", [""])[0].strip().upper()
            tarefas = {"procurar": Bluetooth.t_procurar, "reiniciar": Bluetooth.t_reiniciar,
                       "conectar": Bluetooth.t_conectar, "desconectar": Bluetooth.t_desconectar,
                       "esquecer": Bluetooth.t_esquecer}
            if acao not in tarefas:
                return self.responder(404, "nao encontrado", "text/plain; charset=utf-8")
            args = ()
            if acao in ("conectar", "desconectar", "esquecer"):
                if not RE_MAC.match(mac):
                    return self.responder(400, "endereco invalido", "text/plain; charset=utf-8")
                args = (mac,)
            if not Bluetooth.iniciar(tarefas[acao], *args):
                return self.responder(409, "Aguarde terminar a operacao atual.",
                                      "text/plain; charset=utf-8")
            return self.responder(200, "ok", "text/plain; charset=utf-8")

        self.responder(404, "nao encontrado", "text/plain; charset=utf-8")


def main():
    ap = argparse.ArgumentParser(description="Pagina web das cifras")
    ap.add_argument("--definir-senha", action="store_true", help="define usuario e senha")
    args = ap.parse_args()
    if args.definir_senha:
        definir_senha()
        return
    Handler.conf = carregar_conf()
    if not Handler.conf:
        print("Aviso: usuario/senha nao definidos (%s)" % CONF, flush=True)
    servidor = ThreadingHTTPServer(("", PORTA), Handler)
    servidor.daemon_threads = True
    print("Pagina das cifras em http://0.0.0.0:%d  pasta=%s" % (PORTA, PASTA), flush=True)
    servidor.serve_forever()


if __name__ == "__main__":
    main()
