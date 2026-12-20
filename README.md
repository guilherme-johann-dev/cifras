# Sistema de Cifras – Raspberry Pi 3

Ligou o Raspberry → aparece a lista de cifras (texto branco, fundo preto).
O pedal Cube Turner navega na lista e passa as páginas da cifra.

```
C:\cifras\
├── sistema-cifras\       programa + instalador (vai para o cartão SD)
│   ├── cifras.py
│   ├── cifras-web.py     página web: enviar cifras + conectar o pedal (com login)
│   ├── pedal-bluetooth.sh
│   ├── hotspot.sh        liga a rede Wi‑Fi própria do Raspberry (hostapd)
│   ├── nome-local.sh     nome da página na rede (http://cifras.local)
│   ├── pacotes\          hostapd do Debian, para instalar sem internet
│   └── instalar.sh
├── cifras\               suas cifras .txt (vai para o cartão SD)
│   └── cifras.conf       ajustes opcionais (tamanho de fonte etc.)
└── LEIAME.md
```

## 1. Gravar o cartão SD (no PC)

1. Instale o **Raspberry Pi Imager**.
2. Dispositivo: *Raspberry Pi 3*. Sistema: **Raspberry Pi OS Lite** (em *Raspberry Pi OS (other)*, a versão **sem desktop**).
3. Em **Editar configurações**: defina usuário/senha, a rede **Wi‑Fi** e, na aba *Serviços*, **ative o SSH**.
4. Grave o cartão.

## 2. Copiar os arquivos para o cartão

Ainda no PC, abra a unidade **bootfs** do cartão e copie para dentro dela as pastas
`sistema-cifras` e `cifras` (as duas inteiras).

## 3. Instalar (uma vez só)

Coloque o cartão no Raspberry, ligue com monitor e internet (Wi‑Fi configurado no passo 1).
Aguarde uns 2 minutos no primeiro boot e entre via SSH do PC (PowerShell):

```powershell
ssh SEU_USUARIO@raspberrypi.local
```

No Raspberry rode:

```
sudo bash /boot/firmware/sistema-cifras/instalar.sh
sudo reboot
```

(Também dá para fazer com um teclado USB ligado direto no Raspberry, antes de reiniciar.)

A partir daí, ao ligar, a tela fica preta durante o boot (sem textos/logos) e abre direto a lista.

O instalador pede a senha da página e a senha do **Wi‑Fi "Cifras"**: depois do reboot o
Raspberry cria essa rede própria (hotspot) e não usa mais o Wi‑Fi de casa.

## 4. Parear o Cube Turner

Pelo celular: conecte no Wi‑Fi **Cifras**, abra **http://cifras.local** (ou **http://10.42.0.1**), aba **Pedal**.
Coloque o Cube Turner em **modo de pareamento**, toque em **Procurar pedal** e depois em
**Conectar** no nome dele. Esse pedal fica salvo e reconecta sozinho sempre que for ligado.

Sem celular, o serviço do pedal também procura sozinho (nomes com "cube", "turner", "m-vave",
"cuvave"); o rodapé da lista mostra *Procurando pedal…* → *Pareando…* → **Pedal conectado**.

O Cube Turner funciona nos dois modos dele, sem configurar nada
(paisagem = setas esquerda/direita, retrato = setas cima/baixo).

## Pedal (2 botões)

| Pedal | Na lista | Na cifra |
|---|---|---|
| Toque no botão **direito** | próxima cifra | próxima página |
| Toque no botão **esquerdo** | cifra anterior | página anterior |
| **Os dois juntos** | abre a cifra | volta para a lista |

O Cube Turner não manda os dois botões ao mesmo tempo: ele manda um toque e logo em seguida
o outro. Por isso, **um toque num botão seguido do outro em até 200 ms** vale como
"os dois juntos" (o primeiro toque é desfeito). Se abrir/voltar falhar ou acontecer sem
querer, ajuste `JUNTOS_MS` no `cifras.conf` (maior = mais fácil de acertar os dois juntos).

Teclados e pedais que avisam quando o botão fica apertado também aceitam **segurar**
(~1 s): na lista anda rápido; na cifra, segurar o esquerdo volta. O Cube Turner não avisa,
então nele não existe "segurar". Ajustes: `SEGURAR_MS` (padrão 800) e `REPETIR_MS` (150).
Se algum gesto não funcionar, ative `DEBUG_TECLAS = 1` e veja `journalctl -u cifras -f`
enquanto aperta o pedal.

Teclado USB também funciona: setas = botões do pedal, Page Up/Down = anterior/próximo,
Enter abre, Backspace/Esc voltam.

**Ctrl+Q** (teclado) fecha o sistema e mostra o login do terminal no monitor.
Para voltar, digite `cifras` no terminal (ou reinicie).

## Adicionar / remover cifras

**Pela página web (recomendado):** no celular/PC, conecte no Wi‑Fi **Cifras** e acesse
**http://cifras.local** ou **http://10.42.0.1** (o rodapé da lista mostra a rede e o endereço), entre com usuário e senha
e envie os `.txt` na aba **Músicas**. A lista do monitor atualiza sozinha.
Para corrigir uma cifra, toque em **Editar** ao lado dela (ou dentro dela, ao ver): dá para mudar o
texto e o nome e tocar em **Salvar** (Ctrl+S no PC). **Escrever uma cifra nova** cria uma cifra do zero.
Se a cifra estiver aberta no monitor, volte para a lista e abra de novo para ver a mudança.
Se o celular disser que a rede não tem internet, escolha **manter conectado**
(e, se precisar, desligue os dados móveis).
Trocar a senha da página: `sudo python3 /opt/cifras/cifras-web.py --definir-senha`.
Trocar a senha do Wi‑Fi: `sudo HOTSPOT_SENHA="nova" bash /boot/firmware/sistema-cifras/instalar.sh`.
Usar o Wi‑Fi de casa em vez do hotspot: aba **Sistema → Wi‑Fi de casa → Conectar**, ou `HOTSPOT = 0` no `cifras.conf` (ou na aba **Ajustes**) e reiniciar.
Se ao ligar nenhuma rede salva conectar em 1 minuto, o hotspot liga sozinho (no próximo boot ele tenta o Wi‑Fi de novo).

**Nome da página:** `http://cifras.local` vale no Wi‑Fi de casa e na rede **Cifras**. Para usar outro
nome, aba **Sistema → Endereço da página**. O SSH também usa esse nome: depois de instalar é
`ssh SEU_USUARIO@cifras.local` (o `raspberrypi.local` deixa de responder).

**Ajustes pela página:** a aba **Ajustes** lista tudo o que dá para mudar no `cifras.conf`
(orientação da tela, tamanho das letras, margens, negrito, lista circular, tempos do pedal, hotspot, registro de teclas).
Toque em **Aplicar** e o monitor atualiza sozinho em ~2 s, sem reiniciar (só o hotspot vale no próximo boot).

**Monitor em pé (retrato):** na aba **Ajustes**, em *Orientação da tela*, escolha **Retrato**
(ou no `cifras.conf`: `ORIENTACAO = 1`). O padrão é sempre **Paisagem** (`ORIENTACAO = 0`).
Se a cifra aparecer de cabeça para baixo, use o outro lado (`ORIENTACAO = 2`).

**Pelo cartão:** desligue o Raspberry, coloque o cartão no PC e edite a pasta **bootfs → cifras**.
Só arquivos `.txt` aparecem, em ordem alfabética (o nome do arquivo é o nome exibido).
Arquivos salvos no Bloco de Notas (UTF‑8 ou ANSI) funcionam, com acentos.

A cifra é mostrada com a fonte no maior tamanho em que a **linha mais larga** cabe na
tela – então as duas colunas lado a lado aparecem inteiras. As páginas são quebradas
preferencialmente em linhas vazias (entre estrofes), nunca separando o acorde da letra.

## Testar no PC (opcional)

Com Python instalado: `pip install pygame` e depois:

```powershell
python C:\cifras\sistema-cifras\cifras.py --janela --pasta C:\cifras\cifras
```

Abre uma janela 1280×720 igual ao monitor. Esc na lista fecha.

## Problemas

**Pedal não pareia** – o serviço `cifras-bt-agent` precisa estar rodando (ele é quem aceita o
pareamento; confira com `systemctl status cifras-bt-agent`). Para coletar tudo de uma vez:
`sudo bash /boot/firmware/sistema-cifras/diagnostico-bluetooth.sh`. Depois, use a aba **Pedal** da página: *Esquecer* o pedal, colocar ele em
pareamento, *Procurar pedal* e *Conectar*; a página mostra o motivo se falhar. Se nada
funcionar, *Reiniciar Bluetooth*. Para escolher o pedal pela página o nome não importa.
No modo automático (sem página) o nome precisa conter "cube", "turner", "m-vave" ou "cuvave";
se for outro nome, edite `/etc/systemd/system/cifras-pedal.service` e acrescente na seção
`[Service]` a linha `Environment=PEDAL_NOME=nome-do-pedal`, depois
`sudo systemctl daemon-reload; sudo systemctl restart cifras-pedal`.

Parear na mão:
```
bluetoothctl
  scan on        (espere aparecer o pedal e anote o endereço XX:XX:...)
  pair XX:XX:XX:XX:XX:XX
  trust XX:XX:XX:XX:XX:XX
  connect XX:XX:XX:XX:XX:XX
  quit
```

**Imagem cortada/sem sinal no monitor** – rode o instalador com outra resolução, ex.:
`sudo RESOLUCAO=1024x768@60 bash /boot/firmware/sistema-cifras/instalar.sh`
(ou edite `video=HDMI-A-1:...` em `/boot/firmware/cmdline.txt`).
Os arquivos originais ficaram salvos como `config.txt.antes-cifras` e `cmdline.txt.antes-cifras`.

**Celular não acha ou não entra na rede "Cifras"** – o hotspot usa hostapd + dnsmasq
(configuração em `/etc/cifras/hostapd.conf` e `/etc/cifras/dnsmasq.conf`). Veja
`journalctl -u cifras-hotspot -b` (mostra cada celular que tenta entrar) e confira se
`HOTSPOT = 0` não está ativo no `cifras.conf`. Senha recusada aparece como
`AP-STA-POSSIBLE-PSK-MISMATCH`.

**O nome `cifras.local` não abre** – digite com `http://` na frente; se não abrir, desligue os dados
móveis e a VPN do celular, ou use o IP do rodapé. Alguns roteadores (rede de convidados,
"isolamento de clientes") bloqueiam nomes `.local`. Confira com `systemctl status avahi-daemon`.

**Ver erros do programa** – `journalctl -u cifras -b`, `journalctl -u cifras-pedal -b`,
`journalctl -u cifras-web -b` e `journalctl -u cifras-hotspot -b`.

**Desligar** – pode tirar da tomada; o programa só lê os arquivos.
