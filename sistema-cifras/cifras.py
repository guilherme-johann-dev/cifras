#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Visualizador de cifras para Raspberry Pi (tela cheia, sem desktop).

- Lista em ordem alfabetica os arquivos .txt da pasta de cifras.
- Pedal de 2 botoes (setas esquerda/direita ou cima/baixo):
    lista: toque = cifra anterior/proxima, os dois juntos = abre a cifra,
           segurar = anda rapido pela lista
    cifra: toque = pagina anterior/proxima, segurar o esquerdo (ou os dois
           juntos) = volta para a lista
- Teclado: PageDown / PageUp movem; Enter abre; Backspace/Esc voltam.
- Texto branco em fundo preto. A fonte e ajustada para que a linha mais
  larga da cifra (ex.: duas colunas lado a lado) caiba inteira na tela.

No Raspberry o desenho e feito direto no framebuffer (/dev/fb0) e as teclas
sao lidas direto de /dev/input (funciona com o pedal Bluetooth, teclado USB...).
No PC da para testar em janela:  python cifras.py --janela --pasta .\\cifras
"""

import argparse
import glob
import os
import re
import select
import struct
import subprocess
import sys
import time
import unicodedata

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

# ----------------------------------------------------------------------------
# Configuracao (pode ser sobrescrita pelo arquivo "cifras.conf" na pasta)
# ----------------------------------------------------------------------------
CONFIG = {
    "FONTE_LISTA": 34,      # tamanho da fonte na lista de cifras
    "FONTE_MIN": 12,        # menor fonte permitida na cifra
    "FONTE_MAX": 44,        # maior fonte permitida na cifra
    "FONTE_RODAPE": 18,     # fonte do rodape (pagina 1/3, status do pedal)
    "MARGEM_X": 14,         # margem lateral em pixels
    "MARGEM_Y": 8,          # margem superior/inferior em pixels
    "NEGRITO": 1,           # 1 = fonte em negrito (le melhor de longe), 0 = normal
    "VOLTAR_AO_TOPO": 1,    # 1 = na lista, passar do ultimo volta para o primeiro
    "JUNTOS_MS": 200,       # pedal: toque num botao e no outro em ate X ms = "os dois juntos"
    "SEGURAR_MS": 800,      # pedal: tempo segurando um botao para contar como "segurar"
    "REPETIR_MS": 150,      # pedal: na lista, segurando, anda uma cifra a cada X ms
    "DEBUG_TECLAS": 0,      # 1 = registra cada tecla recebida (journalctl -u cifras)
    "ORIENTACAO": 0,        # 0 = paisagem (padrao), 1 = retrato (monitor girado para a
                            # direita), 2 = retrato (monitor girado para a esquerda)
    "DUAS_COLUNAS": 1,      # 1 = cifra de uma coluna que nao cabe na tela usa duas colunas
                            # (a segunda continua a cifra); so com a tela em paisagem
}

# Textos aceitos no cifras.conf alem dos numeros
ORIENTACAO_TEXTOS = {"paisagem": 0, "retrato": 1, "retrato_direita": 1,
                     "retrato_esquerda": 2}

PASTA_PADRAO = "/boot/firmware/cifras"
ARQ_STATUS_PEDAL = "/run/cifras/pedal-status"
EXTENSOES = (".txt",)

PRETO = (0, 0, 0)
BRANCO = (255, 255, 255)
CINZA = (120, 120, 120)

# Codigos de tecla do Linux (input-event-codes.h) -> acao imediata
TECLAS_LINUX = {
    109: "proximo",   # KEY_PAGEDOWN
    57: "proximo",    # KEY_SPACE
    104: "anterior",  # KEY_PAGEUP
    28: "entrar",     # KEY_ENTER
    96: "entrar",     # KEY_KPENTER
    14: "voltar",     # KEY_BACKSPACE
    1: "voltar",      # KEY_ESC
}

# Setas = os 2 botoes do pedal (Cube Turner: modo paisagem manda esquerda/direita,
# modo retrato manda cima/baixo). Passam pelo tradutor de gestos (classe Pedal).
PEDAL_LINUX = {
    105: "esq",  # KEY_LEFT
    103: "esq",  # KEY_UP
    106: "dir",  # KEY_RIGHT
    108: "dir",  # KEY_DOWN
}


class Pedal:
    """Transforma os 2 botoes do pedal em gestos.

    - toque rapido num botao  -> "toque_esq" / "toque_dir"   (ao soltar)
    - os dois juntos          -> "ambos"                     (ao apertar o segundo)
    - segurar um botao        -> "segurar_esq" / "segurar_dir" (depois de SEGURAR_MS)
      e, continuando a segurar, "repetir_esq" / "repetir_dir" a cada REPETIR_MS
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.apertados = {}   # botao -> instante em que foi apertado
        self.combo = False    # os dois foram apertados juntos neste gesto
        self.segurando = set()
        self.prox_rep = {}

    def ativo(self):
        return bool(self.apertados)

    def apertar(self, botao, agora):
        if botao in self.apertados:  # repeticao automatica do teclado: ignora
            return []
        self.apertados[botao] = agora
        if len(self.apertados) == 2 and not self.combo and not self.segurando:
            self.combo = True
            return ["ambos"]
        return []

    def soltar(self, botao, agora):
        if botao not in self.apertados:
            return []
        del self.apertados[botao]
        saida = []
        if not self.combo and botao not in self.segurando:
            saida.append("toque_" + botao)
        self.segurando.discard(botao)
        self.prox_rep.pop(botao, None)
        if not self.apertados:
            self.combo = False
        return saida

    def tick(self, agora):
        if self.combo:
            return []
        saida = []
        segurar = CONFIG["SEGURAR_MS"] / 1000.0
        repetir = max(0.05, CONFIG["REPETIR_MS"] / 1000.0)
        for botao, inicio in sorted(self.apertados.items()):
            if botao not in self.segurando:
                if agora - inicio >= segurar:
                    self.segurando.add(botao)
                    self.prox_rep[botao] = agora + repetir
                    saida.append("segurar_" + botao)
            elif agora >= self.prox_rep[botao]:
                self.prox_rep[botao] = agora + repetir
                saida.append("repetir_" + botao)
        return saida


CONFIG_PADRAO = dict(CONFIG)


def ler_conf_bruto(pasta):
    """Conteudo do cifras.conf (para perceber quando a pagina web o altera)."""
    try:
        with open(os.path.join(pasta, "cifras.conf"), "rb") as f:
            return f.read()
    except OSError:
        return None


def carregar_config(pasta):
    caminho = os.path.join(pasta, "cifras.conf")
    CONFIG.clear()
    CONFIG.update(CONFIG_PADRAO)  # linha apagada do arquivo = volta ao padrao
    try:
        with open(caminho, encoding="utf-8", errors="replace") as f:
            for linha in f:
                linha = linha.split("#", 1)[0].strip()
                if "=" not in linha:
                    continue
                chave, valor = [p.strip() for p in linha.split("=", 1)]
                chave = chave.upper()
                if chave == "ORIENTACAO":
                    texto = valor.strip().strip('"').strip("'").lower()
                    if texto in ORIENTACAO_TEXTOS:
                        CONFIG[chave] = ORIENTACAO_TEXTOS[texto]
                        continue
                if chave in CONFIG:
                    try:
                        CONFIG[chave] = int(valor)
                    except ValueError:
                        pass
    except OSError:
        pass


import pygame  # noqa: E402  (depois do PYGAME_HIDE_SUPPORT_PROMPT)

# ----------------------------------------------------------------------------
# Fontes
# ----------------------------------------------------------------------------
FONTES_MONO = {
    True: [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "C:/Windows/Fonts/consolab.ttf",
    ],
    False: [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "C:/Windows/Fonts/consola.ttf",
    ],
}
_cache_fontes = {}


def fonte(tamanho, negrito=None):
    if negrito is None:
        negrito = bool(CONFIG["NEGRITO"])
    chave = (tamanho, negrito)
    if chave in _cache_fontes:
        return _cache_fontes[chave]
    f = None
    for caminho in FONTES_MONO[negrito] + FONTES_MONO[not negrito]:
        if os.path.exists(caminho):
            try:
                f = pygame.font.Font(caminho, tamanho)
                break
            except Exception:
                pass
    if f is None:
        f = pygame.font.SysFont("dejavusansmono,consolas,couriernew,monospace",
                                tamanho, bold=negrito)
    _cache_fontes[chave] = f
    return f


def cortar(texto, f, largura):
    """Corta o texto com reticencias para caber na largura."""
    if f.size(texto)[0] <= largura:
        return texto
    while texto and f.size(texto + "…")[0] > largura:
        texto = texto[:-1]
    return texto + "…"


# ----------------------------------------------------------------------------
# Leitura e paginacao das cifras
# ----------------------------------------------------------------------------
ARQ_HOTSPOT = "/etc/cifras/hotspot-nome"
ARQ_NOME_LOCAL = "/etc/cifras/nome-local"  # escrito pelo nome-local.sh
IP_HOTSPOT = "10.42.0.1"


def ip_local():
    """IP do Raspberry (para mostrar o endereco da pagina web).

    Com o hotspot ligado o IP e 10.42.0.1 (nao ha rota padrao, entao o truque
    do socket falha e usamos a lista de IPs da maquina).
    """
    import socket
    ips = []
    try:
        if not sys.platform.startswith("linux"):
            raise OSError
        saida = subprocess.run(["hostname", "-I"], capture_output=True, text=True,
                               timeout=2).stdout
        ips = [i for i in saida.split() if "." in i and not i.startswith("127.")]
    except (OSError, subprocess.SubprocessError):
        pass
    if IP_HOTSPOT in ips:
        return IP_HOTSPOT
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.254.254.254", 1))  # nao envia nada, so escolhe a interface
            ip = s.getsockname()[0]
        finally:
            s.close()
        if not ip.startswith("127.") and ip != "0.0.0.0":
            return ip
    except OSError:
        pass
    return ips[0] if ips else ""


def texto_endereco(ip):
    """Texto do rodape: rede Wi-Fi do hotspot + endereco da pagina."""
    if not ip:
        return ""
    try:
        with open(ARQ_NOME_LOCAL, encoding="utf-8") as f:
            nome = f.read().strip()
    except OSError:
        nome = ""
    endereco = "http://%s.local (ou %s)" % (nome, ip) if nome else "http://%s" % ip
    if ip == IP_HOTSPOT:
        try:
            with open(ARQ_HOTSPOT, encoding="utf-8") as f:
                rede = f.read().strip()
        except OSError:
            rede = ""
        if rede:
            return "Wi-Fi \"%s\" -> %s" % (rede, endereco)
    return "Pagina: %s" % endereco


def chave_ordem(nome):
    sem_acento = unicodedata.normalize("NFKD", nome)
    sem_acento = "".join(c for c in sem_acento if not unicodedata.combining(c))
    return sem_acento.casefold()


def exibir(nome):
    """Nome para mostrar na tela. Arquivo com acento copiado direto no cartao
    (particao FAT) pode vir com caracteres invalidos, que travariam o desenho."""
    nome = os.path.splitext(nome)[0]
    if any("\udc80" <= c <= "\udcff" for c in nome):
        nome = os.fsencode(nome).decode("cp1252", "replace")
    return nome


def listar_cifras(pasta):
    try:
        nomes = [n for n in os.listdir(pasta)
                 if n.lower().endswith(EXTENSOES) and not n.startswith(".")
                 and os.path.isfile(os.path.join(pasta, n))]
    except OSError:
        return []
    return sorted(nomes, key=chave_ordem)


def ler_texto(caminho):
    with open(caminho, "rb") as f:
        bruto = f.read()
    texto = None
    for cod in ("utf-8-sig", "cp1252"):
        try:
            texto = bruto.decode(cod)
            break
        except UnicodeDecodeError:
            pass
    if texto is None:
        texto = bruto.decode("latin-1")
    texto = texto.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    linhas = []
    for l in texto.split("\n"):
        l = l.expandtabs(8).rstrip()
        l = "".join(c for c in l if c >= " " and c != "\x7f")
        linhas.append(l)
    while linhas and not linhas[0].strip():
        linhas.pop(0)
    while linhas and not linhas[-1].strip():
        linhas.pop()
    return linhas or ["(arquivo vazio)"]


_RE_ACORDE = re.compile(
    r"^\(?[A-G][#b]?(?:maj|min|dim|aug|sus|add|m|M|[0-9]|[+°º#b()\-])*"
    r"(?:/[A-G][#b]?)?\)?$")


def linha_de_acordes(linha):
    tokens = [t for t in linha.split() if t not in ("(", ")", "|", "-", "/")]
    return bool(tokens) and all(_RE_ACORDE.match(t) for t in tokens)


_RE_TITULO = re.compile(r"^\s*\[[^\]]+\](\s+\[[^\]]+\])*\s*$")


def linha_titulo(linha):
    """Ex.: '[Refrão]' ou '[Refrão]        [Refrão]' (duas colunas)."""
    return bool(_RE_TITULO.match(linha))


def paginar(linhas, por_pagina):
    """Divide em paginas enchendo a tela toda (sem deixar espaco em branco no
    fim da pagina). So recua poucas linhas para nunca separar uma linha de
    acordes da letra logo abaixo nem deixar um titulo tipo "[Refrao]" sozinho
    no fim da pagina."""
    paginas = []
    i, n = 0, len(linhas)
    while i < n:
        cheia = min(i + por_pagina, n)
        fim = cheia
        if fim < n:
            while fim - 1 > i and (linha_de_acordes(linhas[fim - 1])
                                   or linha_titulo(linhas[fim - 1])
                                   or not linhas[fim - 1].strip()):
                fim -= 1
            if fim - i < max(1, por_pagina // 2):
                fim = cheia  # trecho estranho (so acordes?): usa a pagina cheia
        paginas.append(linhas[i:fim])
        i = fim
        while i < n and not linhas[i].strip():
            i += 1
    return paginas or [[]]


def tem_duas_colunas(linhas):
    """True se o arquivo ja vem em duas colunas lado a lado (ex.: dois tons):
    existe uma coluna "vazia" no meio (2 espacos) em quase todas as linhas que
    passam dela, e muitas linhas passam dela."""
    cheias = [l for l in linhas if l.strip()]
    if not cheias:
        return False
    maior = max(len(l) for l in cheias)
    for c in range(20, maior - 4):
        longas = [l for l in cheias if len(l) > c + 1]
        if len(longas) < 0.25 * len(cheias):
            break
        vazias = sum(1 for l in longas if l[c - 2:c] == "  ")
        if vazias >= 0.95 * len(longas):
            return True
    return False


def fonte_que_cabe(linhas, largura):
    maior = max(linhas, key=len) if linhas else ""
    lo, hi = CONFIG["FONTE_MIN"], max(CONFIG["FONTE_MIN"], CONFIG["FONTE_MAX"])
    melhor = lo
    while lo <= hi:
        meio = (lo + hi) // 2
        if fonte(meio).size(maior)[0] <= largura:
            melhor = meio
            lo = meio + 1
        else:
            hi = meio - 1
    return fonte(melhor)


# ----------------------------------------------------------------------------
# Aplicacao (desenha numa Surface; quem mostra e o "backend" de tela)
# ----------------------------------------------------------------------------
class App:
    def __init__(self, tamanho, pasta, pode_sair=False):
        self.tamanho_tela = tamanho  # tamanho fisico do monitor (sempre paisagem)
        self.pasta = pasta
        self.pode_sair = pode_sair
        self.orientacao = None
        self.aplicar_orientacao()
        self.modo = "lista"
        self.arquivos = []
        self.sel = 0
        self.topo = 0
        self.status_pedal = ""
        self.endereco = texto_endereco(ip_local())
        self.ultimo_tick = 0.0
        self.cifra_nome = ""
        self.paginas = [[[]]]  # paginas -> colunas -> linhas
        self.duas_colunas = False
        self.larg_coluna = 0
        self.pagina = 0
        self.fonte_cifra = None
        self.rep_lista = False
        self.ultimo_toque = None  # (gesto, instante, estado antes) p/ detectar "ambos"
        self.conf_bruto = ler_conf_bruto(pasta)
        self.escanear()
        self.ler_status_pedal()

    # --- orientacao da tela ---
    def aplicar_orientacao(self):
        """Paisagem desenha direto; retrato desenha numa area "em pe" (altura e
        largura trocadas) que e girada 90 graus antes de ir para o monitor."""
        o = CONFIG["ORIENTACAO"] if CONFIG["ORIENTACAO"] in (0, 1, 2) else 0
        if o == self.orientacao:
            return False
        self.orientacao = o
        lw, lh = self.tamanho_tela
        if o:
            lw, lh = lh, lw
        self.w, self.h = lw, lh
        self.surf = pygame.Surface((self.w, self.h), 0, 32)
        return True

    def imagem(self):
        """Superficie pronta para o monitor (girada se estiver em retrato)."""
        if self.orientacao == 1:
            return pygame.transform.rotate(self.surf, 90)   # monitor girado p/ direita
        if self.orientacao == 2:
            return pygame.transform.rotate(self.surf, -90)  # monitor girado p/ esquerda
        return self.surf

    # --- dados ---
    def escanear(self):
        atual = self.arquivos[self.sel] if self.arquivos else None
        novos = listar_cifras(self.pasta)
        if novos == self.arquivos:
            return False
        self.arquivos = novos
        if atual in novos:
            self.sel = novos.index(atual)
        else:
            self.sel = min(self.sel, max(0, len(novos) - 1))
        return True

    def ler_status_pedal(self):
        try:
            with open(ARQ_STATUS_PEDAL, encoding="utf-8", errors="replace") as f:
                s = f.read().strip()
        except OSError:
            s = ""
        if s != self.status_pedal:
            self.status_pedal = s
            return True
        return False

    def tick(self):
        agora = time.monotonic()
        if agora - self.ultimo_tick < 2.0:
            return False
        self.ultimo_tick = agora
        if self.recarregar_config():
            return True
        mudou = self.ler_status_pedal()
        endereco = texto_endereco(ip_local())
        if endereco != self.endereco:
            self.endereco = endereco
            mudou = True
        if self.modo == "lista":
            mudou = self.escanear() or mudou
        return mudou and self.modo == "lista"

    def recarregar_config(self):
        """Aplica na hora as mudancas feitas no cifras.conf (ex.: pela pagina web)."""
        bruto = ler_conf_bruto(self.pasta)
        if bruto == self.conf_bruto:
            return False
        self.conf_bruto = bruto
        carregar_config(self.pasta)
        _cache_fontes.clear()
        self.aplicar_orientacao()
        print("cifras.conf alterado: configuracoes recarregadas", flush=True)
        if self.modo == "cifra" and self.arquivos:
            pagina = self.pagina
            self.abrir()  # recalcula fonte e paginas com os novos valores
            self.pagina = min(pagina, len(self.paginas) - 1)
        return True

    def abrir(self):
        if not self.arquivos:
            return
        nome = self.arquivos[self.sel]
        try:
            linhas = ler_texto(os.path.join(self.pasta, nome))
        except OSError as e:
            linhas = ["Erro ao abrir o arquivo:", str(e)]
        self.cifra_nome = exibir(nome)
        mx, my = CONFIG["MARGEM_X"], CONFIG["MARGEM_Y"]
        rodape = fonte(CONFIG["FONTE_RODAPE"], False).get_linesize() + 2
        largura = self.w - 2 * mx
        altura = self.h - 2 * my - rodape
        self.fonte_cifra = fonte_que_cabe(linhas, largura)
        por_pagina = max(1, altura // self.fonte_cifra.get_linesize())
        self.larg_coluna = largura
        # cifra de uma coluna que nao cabe numa tela so: divide a tela em duas
        # colunas e a segunda coluna continua a cifra (so com a tela deitada)
        if (CONFIG["DUAS_COLUNAS"] and self.w > self.h and len(linhas) > por_pagina
                and not tem_duas_colunas(linhas)):
            larg2 = (largura - self.vao_colunas()) // 2
            fonte2 = fonte_que_cabe(linhas, larg2)
            por2 = max(1, altura // fonte2.get_linesize())
            blocos = paginar(linhas, por2)
            # so vale se ainda precisar de mais de uma coluna e a letra nao ficar
            # pequena demais (linha muito comprida na cifra encolheria tudo)
            if len(blocos) > 1 and fonte2.get_height() * 2 >= self.fonte_cifra.get_height():
                self.larg_coluna = larg2
                self.fonte_cifra = fonte2
                self.paginas = [blocos[k:k + 2] for k in range(0, len(blocos), 2)]
                self.duas_colunas = True
                self.pagina = 0
                self.modo = "cifra"
                return
        self.duas_colunas = False
        self.paginas = [[p] for p in paginar(linhas, por_pagina)]
        self.pagina = 0
        self.modo = "cifra"

    # --- teclas ---
    def acao(self, a, repeticao=False):
        """Retorna True se precisa redesenhar, 'sair' para encerrar."""
        if self.modo == "lista":
            n = len(self.arquivos)
            if a == "proximo" and n:
                if self.sel < n - 1:
                    self.sel += 1
                elif CONFIG["VOLTAR_AO_TOPO"] and not repeticao:
                    self.sel = 0
                return True
            if a == "anterior" and n:
                if self.sel > 0:
                    self.sel -= 1
                elif CONFIG["VOLTAR_AO_TOPO"] and not repeticao:
                    self.sel = n - 1
                return True
            if a == "entrar" and not repeticao:
                self.abrir()
                return True
            if a == "voltar" and self.pode_sair and not repeticao:
                return "sair"
            return False
        # modo cifra (repeticao ignorada para nao pular paginas sem querer)
        if repeticao:
            return False
        if a == "proximo" and self.pagina < len(self.paginas) - 1:
            self.pagina += 1
            return True
        if a == "anterior" and self.pagina > 0:
            self.pagina -= 1
            return True
        if a == "voltar":
            self.modo = "lista"
            self.escanear()
            return True
        return False

    def estado(self):
        return (self.modo, self.sel, self.topo, self.pagina)

    def restaurar(self, estado):
        self.modo, self.sel, self.topo, self.pagina = estado

    def gesto(self, g, agora=None):
        """Gestos do pedal de 2 botoes (veja a classe Pedal).

        O Cube Turner nao manda os dois botoes apertados ao mesmo tempo: manda um
        toque e logo em seguida o outro. Entao "toque num botao + toque no outro em
        ate JUNTOS_MS" tambem vale como "ambos". O primeiro toque age na hora (sem
        atraso para passar pagina) e e desfeito se o segundo chegar a tempo.
        """
        if agora is None:
            agora = time.monotonic()
        if g in ("toque_esq", "toque_dir"):
            ult = self.ultimo_toque
            if (ult and ult[0] != g
                    and agora - ult[1] <= CONFIG["JUNTOS_MS"] / 1000.0):
                if CONFIG["DEBUG_TECLAS"]:
                    print("os dois juntos (intervalo %d ms)" % ((agora - ult[1]) * 1000),
                          flush=True)
                self.restaurar(ult[2])
                self.ultimo_toque = None
                g = "ambos"
            else:
                self.ultimo_toque = (g, agora, self.estado())
        else:
            self.ultimo_toque = None
        if g.startswith("segurar_"):
            # a repeticao (segurando) so anda na lista se o "segurar" comecou nela;
            # assim, segurar a esquerda na cifra volta para a lista e para ali
            self.rep_lista = self.modo == "lista"
        if self.modo == "lista":
            mapa = {"toque_esq": ("anterior", False), "toque_dir": ("proximo", False),
                    "ambos": ("entrar", False),
                    "segurar_esq": ("anterior", True), "segurar_dir": ("proximo", True)}
            if g in ("repetir_esq", "repetir_dir") and self.rep_lista:
                mapa[g] = ("anterior" if g.endswith("esq") else "proximo", True)
        else:
            mapa = {"toque_esq": ("anterior", False), "toque_dir": ("proximo", False),
                    "ambos": ("voltar", False), "segurar_esq": ("voltar", False)}
        if g not in mapa:
            return g == "ambos"  # pode ter desfeito o primeiro toque: redesenha
        return self.acao(*mapa[g]) or g == "ambos"

    # --- desenho ---
    def desenhar(self):
        self.surf.fill(PRETO)
        if self.modo == "lista":
            self.desenhar_lista()
        else:
            self.desenhar_cifra()

    def rodape(self, esquerda, direita):
        f = fonte(CONFIG["FONTE_RODAPE"], False)
        y = self.h - f.get_linesize() - 2
        mx = CONFIG["MARGEM_X"]
        if direita:
            img = f.render(direita, True, CINZA, PRETO)
            self.surf.blit(img, (self.w - mx - img.get_width(), y))
            larg_dir = img.get_width() + 30
        else:
            larg_dir = 0
        if esquerda:
            txt = cortar(esquerda, f, self.w - 2 * mx - larg_dir)
            self.surf.blit(f.render(txt, True, CINZA, PRETO), (mx, y))

    def desenhar_lista(self):
        f = fonte(CONFIG["FONTE_LISTA"])
        mx, my = CONFIG["MARGEM_X"], CONFIG["MARGEM_Y"]
        alt = f.get_linesize() + 8
        area = self.h - 2 * my - (fonte(CONFIG["FONTE_RODAPE"], False).get_linesize() + 6)
        visiveis = max(1, area // alt)
        n = len(self.arquivos)

        if not n:
            msgs = ["Nenhuma cifra encontrada.", "",
                    "Coloque os arquivos .txt na pasta:", self.pasta]
            for k, m in enumerate(msgs):
                self.surf.blit(f.render(cortar(m, f, self.w - 2 * mx), True, BRANCO, PRETO),
                               (mx, my + k * alt))
            self.rodape(self.endereco, self.status_pedal)
            return

        if self.sel < self.topo:
            self.topo = self.sel
        if self.sel >= self.topo + visiveis:
            self.topo = self.sel - visiveis + 1
        self.topo = max(0, min(self.topo, max(0, n - visiveis)))

        for i in range(self.topo, min(n, self.topo + visiveis)):
            y = my + (i - self.topo) * alt
            nome = cortar(exibir(self.arquivos[i]), f, self.w - 2 * mx - 8)
            if i == self.sel:
                pygame.draw.rect(self.surf, BRANCO, (0, y, self.w, alt))
                img = f.render(nome, True, PRETO, BRANCO)
            else:
                img = f.render(nome, True, BRANCO, PRETO)
            self.surf.blit(img, (mx + 4, y + (alt - img.get_height()) // 2))

        esquerda = "%d / %d" % (self.sel + 1, n)
        if self.endereco:
            esquerda += "     " + self.endereco
        self.rodape(esquerda, self.status_pedal)

    def vao_colunas(self):
        """Espaco entre as duas colunas (com uma linha fina no meio)."""
        return max(24, (self.w - 2 * CONFIG["MARGEM_X"]) // 25)

    def desenhar_cifra(self):
        f = self.fonte_cifra
        mx, my = CONFIG["MARGEM_X"], CONFIG["MARGEM_Y"]
        alt = f.get_linesize()
        colunas = self.paginas[self.pagina]
        vao = self.vao_colunas()
        for c, bloco in enumerate(colunas):
            x = mx + c * (self.larg_coluna + vao)
            for k, linha in enumerate(bloco):
                if linha.strip():
                    self.surf.blit(f.render(linha, True, BRANCO, PRETO), (x, my + k * alt))
        if self.duas_colunas:  # linha divisoria entre as colunas
            meio = mx + self.larg_coluna + vao // 2
            base = self.h - fonte(CONFIG["FONTE_RODAPE"], False).get_linesize() - 2 - my
            pygame.draw.line(self.surf, (60, 60, 60), (meio, my), (meio, base))
        total = len(self.paginas)
        self.rodape(self.cifra_nome, "%d / %d" % (self.pagina + 1, total))


# ----------------------------------------------------------------------------
# Backend 1: framebuffer + /dev/input (Raspberry, sem desktop)
# ----------------------------------------------------------------------------
class TecladoLinux:
    FMT = "llHHi"
    TAM = struct.calcsize(FMT)
    EVIOCGRAB = 0x40044590

    CTRL = (29, 97)   # KEY_LEFTCTRL, KEY_RIGHTCTRL
    TECLA_Q = 16      # KEY_Q

    def __init__(self):
        self.fds = {}  # caminho -> fd
        self.ultima_busca = 0.0
        self.ctrl = set()  # Ctrl seguros no momento

    def buscar(self):
        import fcntl
        self.ultima_busca = time.monotonic()
        for caminho in glob.glob("/dev/input/event*"):
            if caminho in self.fds:
                continue
            try:
                fd = os.open(caminho, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            try:
                # exclusivo: as teclas nao vao para o console de texto
                fcntl.ioctl(fd, self.EVIOCGRAB, 1)
            except OSError:
                pass
            self.fds[caminho] = fd

    def fechar(self, caminho):
        fd = self.fds.pop(caminho, None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def ler(self, espera):
        if time.monotonic() - self.ultima_busca > 2.0:
            self.buscar()
        if not self.fds:
            time.sleep(espera)
            return []
        por_fd = {fd: c for c, fd in self.fds.items()}
        try:
            prontos, _, _ = select.select(list(por_fd), [], [], espera)
        except (OSError, ValueError):
            for c in list(self.fds):
                self.fechar(c)
            return []
        acoes = []
        for fd in prontos:
            try:
                dados = os.read(fd, self.TAM * 64)
            except BlockingIOError:
                continue
            except OSError:  # dispositivo desconectado (pedal desligou)
                self.fechar(por_fd[fd])
                self.ctrl = {k for k in self.ctrl if k[0] != fd}
                acoes.append(("pedal_reset", False))  # esquece botoes "presos"
                continue
            for i in range(0, len(dados) - self.TAM + 1, self.TAM):
                seg, useg, tipo, codigo, valor = struct.unpack_from(self.FMT, dados, i)
                if tipo != 1:
                    continue
                if CONFIG["DEBUG_TECLAS"]:
                    # instante com milissegundos (hora do kernel), para medir intervalos
                    print("%s.%03d tecla %d %s (%s)" % (
                        time.strftime("%H:%M:%S", time.localtime(seg)), useg // 1000, codigo,
                        ("solta", "apertada", "repete")[min(valor, 2)], por_fd[fd]), flush=True)
                if codigo in PEDAL_LINUX:
                    # instante real da tecla (o laco pode demorar desenhando a tela),
                    # convertido para o relogio monotonic usado no resto do programa
                    atraso = max(0.0, time.time() - (seg + useg / 1e6))
                    t_ev = time.monotonic() - min(atraso, 5.0)
                    if valor == 1:
                        acoes.append(("+" + PEDAL_LINUX[codigo], False, t_ev))
                    elif valor == 0:
                        acoes.append(("-" + PEDAL_LINUX[codigo], False, t_ev))
                    continue
                if codigo in self.CTRL:
                    chave = (fd, codigo)
                    if valor == 0:
                        self.ctrl.discard(chave)
                    else:
                        self.ctrl.add(chave)
                    continue
                if codigo == self.TECLA_Q and valor == 1 and self.ctrl:
                    acoes.append(("terminal", False))  # Ctrl+Q
                    continue
                if valor in (1, 2) and codigo in TECLAS_LINUX:
                    acoes.append((TECLAS_LINUX[codigo], valor == 2))
        return acoes


class TelaFramebuffer:
    FBIOGET_VSCREENINFO = 0x4600
    KDSETMODE = 0x4B3A
    KD_TEXT, KD_GRAPHICS = 0, 1

    def __init__(self, dispositivo="/dev/fb0"):
        import fcntl
        self.fb = open(dispositivo, "r+b", buffering=0)
        info = fcntl.ioctl(self.fb, self.FBIOGET_VSCREENINFO, bytes(160))
        xres, yres, _xv, _yv, xoff, yoff, bpp = struct.unpack_from("7I", info)
        nome = os.path.basename(dispositivo)
        try:
            with open("/sys/class/graphics/%s/stride" % nome) as f:
                stride = int(f.read().strip())
        except (OSError, ValueError):
            stride = xres * bpp // 8
        if bpp not in (16, 24, 32):
            raise RuntimeError("framebuffer com %d bits nao suportado" % bpp)
        self.tamanho = (xres, yres)
        self.bpp = bpp
        self.stride = stride
        self.inicio = yoff * stride + xoff * bpp // 8
        if bpp == 16:
            self.tmp = pygame.Surface(self.tamanho, 0, 16, (0xF800, 0x07E0, 0x001F, 0))
        elif bpp == 24:
            self.tmp = pygame.Surface(self.tamanho, 0, 24)
        else:
            self.tmp = None
        # desliga o console de texto (cursor, mensagens) enquanto o programa roda
        self.tty = None
        for t in ("/dev/tty1", "/dev/tty0"):
            try:
                self.tty = os.open(t, os.O_RDWR | os.O_NOCTTY)
                fcntl.ioctl(self.tty, self.KDSETMODE, self.KD_GRAPHICS)
                break
            except OSError:
                if self.tty is not None:
                    os.close(self.tty)
                self.tty = None
        self.teclado = TecladoLinux()

    def mostrar(self, surf):
        if self.tmp is not None:
            self.tmp.blit(surf, (0, 0))
            s = self.tmp
        else:
            s = surf
        dados = s.get_buffer().raw
        pitch = s.get_pitch()
        linha = self.tamanho[0] * self.bpp // 8
        if pitch == self.stride:
            self.fb.seek(self.inicio)
            self.fb.write(dados[: pitch * self.tamanho[1]])
        else:
            for y in range(self.tamanho[1]):
                self.fb.seek(self.inicio + y * self.stride)
                self.fb.write(dados[y * pitch: y * pitch + linha])

    def eventos(self, espera):
        return self.teclado.ler(espera)

    def fechar(self):
        if self.tty is not None:
            try:
                import fcntl
                fcntl.ioctl(self.tty, self.KDSETMODE, self.KD_TEXT)
            except OSError:
                pass


# ----------------------------------------------------------------------------
# Backend 2: janela / tela cheia do pygame (PC ou alternativa no Raspberry)
# ----------------------------------------------------------------------------
TECLAS_PYGAME = {
    pygame.K_PAGEDOWN: "proximo", pygame.K_SPACE: "proximo",
    pygame.K_PAGEUP: "anterior",
    pygame.K_RETURN: "entrar", pygame.K_KP_ENTER: "entrar",
    pygame.K_BACKSPACE: "voltar", pygame.K_ESCAPE: "voltar",
}
PEDAL_PYGAME = {
    pygame.K_LEFT: "esq", pygame.K_UP: "esq",
    pygame.K_RIGHT: "dir", pygame.K_DOWN: "dir",
}


class TelaPygame:
    def __init__(self, janela, tamanho=(1280, 720)):
        pygame.display.init()
        if janela:
            self.tela = pygame.display.set_mode(tamanho)
        else:
            self.tela = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
            pygame.mouse.set_visible(False)
        pygame.display.set_caption("Cifras")
        self.tamanho = self.tela.get_size()

    def mostrar(self, surf):
        self.tela.blit(surf, (0, 0))
        pygame.display.flip()

    def eventos(self, espera):
        evs = [pygame.event.wait(int(espera * 1000))] + pygame.event.get()
        acoes = []
        for ev in evs:
            if ev.type == pygame.QUIT:
                acoes.append(("sair", False))
            elif (ev.type == pygame.KEYDOWN and ev.key == pygame.K_q
                  and ev.mod & pygame.KMOD_CTRL):
                acoes.append(("terminal", False))  # Ctrl+Q
            elif ev.type in (pygame.KEYDOWN, pygame.KEYUP) and ev.key in PEDAL_PYGAME:
                sinal = "+" if ev.type == pygame.KEYDOWN else "-"
                acoes.append((sinal + PEDAL_PYGAME[ev.key], False, time.monotonic()))
            elif ev.type == pygame.KEYDOWN and ev.key in TECLAS_PYGAME:
                acoes.append((TECLAS_PYGAME[ev.key], False))
        return acoes

    def fechar(self):
        pygame.display.quit()


# ----------------------------------------------------------------------------
def ir_para_terminal(tela):
    """Ctrl+Q: fecha o visualizador e mostra o login do terminal (tty1).
    Para voltar: digite 'cifras' no terminal (ou reinicie)."""
    tela.fechar()
    if not os.environ.get("INVOCATION_ID"):
        return  # rodando na mao (fora do systemd): so sai
    try:
        with open("/dev/tty1", "w") as tty:
            tty.write("\033[2J\033[H\033[?25h")  # limpa a tela e mostra o cursor
            tty.write("Sistema de cifras fechado. Para voltar, digite: cifras\n\n")
    except OSError:
        pass
    import subprocess
    # o servico cifras tem Conflicts=getty@tty1: ao iniciar o login,
    # o systemd para este programa (sem reiniciar sozinho)
    subprocess.run(["systemctl", "--no-block", "start", "getty@tty1.service"])
    time.sleep(30)


def main():
    padrao = os.environ.get("CIFRAS_PASTA") or (
        PASTA_PADRAO if os.name == "posix"
        else os.path.join(os.path.dirname(os.path.abspath(__file__)), "cifras"))
    ap = argparse.ArgumentParser(description="Visualizador de cifras")
    ap.add_argument("--pasta", default=padrao, help="pasta com os arquivos .txt")
    ap.add_argument("--janela", action="store_true",
                    help="abre numa janela 1280x720 (para testar no PC)")
    args = ap.parse_args()

    carregar_config(args.pasta)
    pygame.font.init()

    tela = None
    if not args.janela and sys.platform.startswith("linux"):
        # no boot o driver de video pode demorar alguns segundos para subir
        limite = time.monotonic() + 20
        while not os.path.exists("/dev/fb0") and time.monotonic() < limite:
            time.sleep(0.2)
        try:
            tela = TelaFramebuffer()
        except Exception as e:
            print("Framebuffer indisponivel (%s); tentando SDL/kmsdrm" % e, flush=True)
            os.environ.setdefault("SDL_VIDEODRIVER", "kmsdrm")
    if tela is None:
        tela = TelaPygame(args.janela)

    app = App(tela.tamanho, args.pasta, pode_sair=args.janela)
    pedal = Pedal()
    try:
        app.desenhar()
        tela.mostrar(app.imagem())
        while True:
            redesenhar = False
            # com botao do pedal apertado, acorda rapido para medir o "segurar"
            eventos = tela.eventos(0.03 if pedal.ativo() else 0.5)
            agora = time.monotonic()
            gestos = []  # (gesto, instante)
            for ev in eventos:
                acao, rep = ev[0], ev[1]
                t_ev = ev[2] if len(ev) > 2 else agora
                if acao == "sair":
                    return
                if acao == "terminal":
                    ir_para_terminal(tela)
                    return
                if acao == "pedal_reset":
                    pedal.reset()
                    continue
                if acao[0] in "+-":
                    if acao[0] == "+":
                        novos = pedal.apertar(acao[1:], t_ev)
                    else:
                        novos = pedal.soltar(acao[1:], t_ev)
                    gestos += [(g, t_ev) for g in novos]
                    continue
                r = app.acao(acao, rep)
                if r == "sair":
                    return
                redesenhar = redesenhar or bool(r)
            gestos += [(g, agora) for g in pedal.tick(agora)]
            for g, t_g in gestos:
                if CONFIG["DEBUG_TECLAS"]:
                    print("gesto %s (tela: %s)" % (g, app.modo), flush=True)
                redesenhar = app.gesto(g, t_g) or redesenhar
            if app.tick():
                redesenhar = True
            if redesenhar:
                app.desenhar()
                tela.mostrar(app.imagem())
    finally:
        tela.fechar()


if __name__ == "__main__":
    main()
