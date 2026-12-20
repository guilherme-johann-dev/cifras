# Instalação do Sistema de Cifras no Raspberry Pi 3

Guia completo: da formatação do cartão SD até o sistema abrindo sozinho com o pedal.
Tempo total: uns 30 minutos.

---

## O que você vai precisar

| Item | Observação |
|---|---|
| Raspberry Pi 3 + fonte | fonte de 5 V / 2,5 A (fonte fraca causa travamentos) |
| Cartão microSD | 8 GB ou mais (classe 10 / A1) |
| Leitor de cartão no PC | o do notebook ou um adaptador USB |
| Monitor Acer X153W + adaptador HDMI→VGA + cabo VGA | |
| Rede Wi‑Fi com internet | só na instalação. Depois o Raspberry cria a **própria rede Wi‑Fi** (hotspot) para o celular |
| PC com Windows | com a pasta `C:\cifras` |
| *(opcional)* Teclado USB | alternativa ao SSH |

---

## Parte 1 – Formatar e gravar o cartão SD (no PC)

O Raspberry Pi Imager **formata e grava o sistema** no cartão de uma vez só – não é preciso
formatar antes no Windows.

### 1.1 Instalar o Raspberry Pi Imager

Baixe em **https://www.raspberrypi.com/software/** (botão *Download for Windows*) e instale.

### 1.2 Escolher dispositivo, sistema e cartão

Coloque o cartão no PC, abra o Imager e escolha:

1. **Dispositivo:** `Raspberry Pi 3`
2. **Sistema operacional:** `Raspberry Pi OS (other)` → **`Raspberry Pi OS Lite (32-bit)`**
   - Precisa ser a versão **Lite** (sem área de trabalho).
3. **Armazenamento:** o seu cartão SD.
   ⚠️ Confira o tamanho para não escolher um pendrive ou HD por engano – **tudo nele será apagado**.

### 1.3 Personalização (muito importante)

Quando o Imager perguntar se quer **personalizar/editar configurações**, escolha **sim**
(em versões antigas: *Editar configurações*; nas novas, as telas aparecem em sequência).
Preencha:

| Campo | O que colocar |
|---|---|
| Nome do host (hostname) | `cifras` |
| Usuário | ex.: `pi` |
| Senha | uma senha que você vá lembrar |
| Wi‑Fi (SSID e senha) | os dados da sua rede |
| País do Wi‑Fi | `BR` |
| Fuso horário | `America/Sao_Paulo` |
| Teclado | `br` |
| **SSH** (aba *Serviços* / *Acesso remoto*) | **Ativar**, usando autenticação por **senha** |

### 1.4 Gravar

Clique em **Gravar / Write**, confirme que o cartão será apagado e aguarde terminar
(gravação + verificação, alguns minutos).

> ⚠️ **Se o Windows mostrar "É preciso formatar o disco na unidade X antes de usá-lo", clique em CANCELAR.**
> É a partição do Linux, que o Windows não sabe ler. Formatar estraga a gravação.

---

## Parte 2 – Copiar o sistema de cifras para o cartão (no PC)

1. Se o cartão foi ejetado pelo Imager, tire e coloque de novo no PC.
2. Abra o **Explorador de Arquivos**: vai aparecer uma unidade chamada **`bootfs`**.
3. Copie para **dentro da `bootfs`** estas duas pastas de `C:\cifras`:
   - `sistema-cifras`
   - `cifras`

   Deve ficar assim:
   ```
   bootfs\
   ├── sistema-cifras\   (cifras.py, cifras-web.py, instalar.sh, pedal-bluetooth.sh, hotspot.sh)
   ├── cifras\           (suas cifras .txt)
   ├── config.txt
   ├── cmdline.txt
   └── ... (outros arquivos do sistema – não mexa)
   ```
4. Clique com o botão direito na unidade `bootfs` → **Ejetar**, e retire o cartão.

---

## Parte 3 – Primeiro boot

1. Coloque o cartão no Raspberry.
2. Ligue o **monitor** (adaptador HDMI→VGA no Raspberry).
3. Ligue a **fonte** do Raspberry.
4. Aguarde **3 a 5 minutos**. No primeiro boot o sistema expande o cartão e **reinicia sozinho**
   uma ou duas vezes. Ao final aparece no monitor algo como `cifras login:` – é normal
   (depois da instalação isso some).

---

## Parte 4 – Instalar o sistema de cifras

Escolha **uma** das opções.

### Opção A – Pelo PC, via SSH (recomendado)

1. No Windows, abra o **PowerShell** e conecte (troque `pi` pelo usuário que você criou):

```powershell
ssh pi@cifras.local
```

2. Na primeira vez ele pergunta `Are you sure you want to continue connecting?` → digite `yes` e Enter.
3. Digite a senha (ela não aparece enquanto você digita – é normal) e Enter.

> Se der erro *"Could not resolve hostname"*, descubra o IP do Raspberry na página do seu
> roteador (dispositivo chamado `cifras`) e use `ssh pi@192.168.x.x`.

### Opção B – Teclado USB direto no Raspberry

Ligue um teclado USB no Raspberry, digite o usuário e a senha no `cifras login:`.

### Rodar o instalador

Em qualquer uma das opções, digite:

```
sudo bash /boot/firmware/sistema-cifras/instalar.sh
```

Ele vai baixar os programas da internet e configurar tudo (5 a 10 minutos).

No meio da instalação ele pede:

1. O **usuário e a senha da página web** (a página para enviar cifras e conectar o pedal –
   veja a Parte 7). Digite um usuário, Enter, a senha duas vezes (ela não aparece enquanto digita).
2. A **senha do Wi‑Fi "Cifras"** – a rede que o Raspberry vai criar para o celular se conectar
   (mínimo 8 caracteres, duas vezes). Prefira só letras minúsculas e números: é mais fácil
   de digitar no celular.

> Para usar outro nome de rede: `sudo HOTSPOT_NOME="Louvor" bash /boot/firmware/sistema-cifras/instalar.sh`

O hotspot **só liga depois do reboot** (para não derrubar o SSH durante a instalação).
A partir daí o Raspberry **não usa mais o Wi‑Fi de casa** – ele vira a própria rede.

Quando aparecer **`==> [6/6] Pronto!`**, reinicie:

```
sudo reboot
```

---

## Parte 5 – Testar

Depois do reboot:

- A tela fica **preta** durante o boot (sem logos nem textos).
- Em uns 30–40 segundos aparece a **lista de cifras**.
- Se tiver um teclado USB ligado, já dá para testar com as setas, Enter e Backspace.

---

## Parte 6 – Parear o Cube Turner

Não precisa configurar nada no pedal: o sistema funciona com o Cube Turner nos dois modos
(paisagem = setas esquerda/direita, retrato = setas cima/baixo).

### Pela página (recomendado)

1. Conecte o celular no Wi‑Fi **Cifras** e abra **http://10.42.0.1** (veja a Parte 7).
2. Toque na aba **Pedal**.
3. Coloque o Cube Turner em **modo de pareamento** e toque em **Procurar pedal**.
4. Quando ele aparecer na lista (nome em amarelo), toque em **Conectar**.
   A página mostra cada passo: *Pareando… → Conectando… → conectado!*
5. Pronto. Das próximas vezes basta ligar o Raspberry e o pedal – ele reconecta sozinho.

Na mesma aba dá para **Desconectar**, **Esquecer** (apagar o pareamento) e
**Reiniciar Bluetooth** se algo travar. Se o pedal não conectar: **Esquecer**, colocar o
pedal em pareamento de novo, **Procurar pedal** e **Conectar**.

### Automático (sem celular)

Se nenhum pedal foi escolhido na página, o Raspberry procura sozinho dispositivos com
"cube", "turner", "m-vave" ou "cuvave" no nome. Acompanhe no **rodapé da lista**:
`Procurando pedal...` → `Pareando pedal...` → **`Pedal conectado`**

| Pedal | Na lista | Na cifra |
|---|---|---|
| Toque no botão **direito** | próxima cifra | próxima página |
| Toque no botão **esquerdo** | cifra anterior | página anterior |
| **Os dois juntos** | abre a cifra | volta para a lista |

"Os dois juntos" = apertar os dois botões ao mesmo tempo (o pedal manda um toque logo
seguido do outro; o sistema junta os dois se vierem em até 200 ms – ajuste `JUNTOS_MS`
no `cifras.conf` se precisar). O Cube Turner não tem "segurar".

> Se ficar parado em *Procurando pedal...*, o nome Bluetooth do pedal provavelmente é diferente.
> Veja a seção **Problemas** do `LEIAME.md`.

---

## Parte 7 – Enviar cifras pela página web (celular ou PC)

O Raspberry cria a própria rede Wi‑Fi – não precisa de roteador nem de internet.
O rodapé da lista mostra o nome da rede e o endereço: `Wi-Fi "Cifras" -> http://cifras.local (ou 10.42.0.1)`.

1. No celular, vá em **Configurações → Wi‑Fi** e conecte na rede **Cifras**
   (senha definida na instalação).
   - Se o celular avisar *"Esta rede não tem acesso à internet"*, escolha
     **Manter conectado / Usar esta rede assim mesmo**. Se a página não abrir,
     desligue os **dados móveis** enquanto usa.
2. Abra o navegador e acesse **http://cifras.local** (ou **http://10.42.0.1**).
3. Entre com o usuário e a senha definidos na instalação.
4. Na aba **Músicas**, toque em **"Toque para escolher arquivos .txt"** (ou arraste os arquivos, no PC).
   Pode mandar vários de uma vez.
5. A cifra aparece na lista do monitor em até 2 segundos – não precisa reiniciar.

Na página também dá para **buscar**, **ver** (toque no nome) e **apagar** cifras.
Se enviar um arquivo com o mesmo nome de um existente, ele pergunta se quer substituir.

**Trocar o nome da página:** aba **Sistema → Endereço da página** (ex.: `louvor` → **http://louvor.local**).
Vale na hora, na rede **Cifras** e no Wi‑Fi de casa; o IP continua funcionando. O endereço do SSH muda junto
(`ssh pi@louvor.local`).

**Trocar usuário/senha da página:** via SSH, rode
`sudo python3 /opt/cifras/cifras-web.py --definir-senha`

**Trocar a senha (ou o nome) do Wi‑Fi:**
`sudo HOTSPOT_SENHA="novasenha" bash /boot/firmware/sistema-cifras/instalar.sh` e reinicie.

**SSH com o hotspot ligado:** conecte o PC no Wi‑Fi **Cifras** e use `ssh pi@10.42.0.1`.

**Usar o Wi‑Fi de casa** (ex.: para ter internet): aba **Sistema → Wi‑Fi de casa**, toque em **Procurar redes**,
escolha a rede, digite a senha e toque em **Salvar e conectar**. A rede **Cifras** desliga: coloque o celular no mesmo
Wi‑Fi e abra **http://cifras.local**. Se não conectar, a rede **Cifras** volta sozinha em uns 3 minutos.
Para voltar, use o botão **Voltar para a rede "Cifras"**.
Também dá pelo cartão: em `bootfs\cifras\cifras.conf`,
apague o `#` da linha `HOTSPOT = 0` e reinicie. Para o hotspot voltar, coloque o `#` de novo.
Se ao ligar nenhuma rede salva conectar em 1 minuto (senha errada, roteador longe…), a rede **Cifras** liga sozinha
e você continua acessando a página. No próximo boot ele tenta o Wi‑Fi de casa de novo.

---

## Uso no dia a dia

### Adicionar, trocar ou apagar cifras

O jeito mais fácil é pela **página web** (Parte 7). Sem rede, dá para fazer pelo cartão:

1. Desligue o Raspberry (pode tirar da tomada).
2. Coloque o cartão no PC → unidade **`bootfs`** → pasta **`cifras`**.
3. Copie/apague os arquivos `.txt`. O nome do arquivo é o nome que aparece na lista.
4. Ejete o cartão, coloque de volta no Raspberry e ligue.

> De novo: se o Windows pedir para formatar alguma unidade, **Cancelar**.

### Sair para o terminal (Ctrl+Q)

Com um **teclado USB** ligado no Raspberry, aperte **Ctrl+Q** (na lista ou na cifra):
o sistema de cifras fecha e aparece o login do terminal no monitor.
Entre com seu usuário e senha.

Para **voltar** ao sistema de cifras, digite no terminal:

```
cifras
```

(ou simplesmente reinicie o Raspberry – ele sempre liga direto nas cifras).

### Ajustar tamanho de letra (e outros ajustes)

Pela página web: aba **Ajustes** (tamanho das letras, margens, negrito, tempos do pedal,
hotspot...). Mude e toque em **Aplicar**: a tela do monitor atualiza sozinha em poucos segundos.

Ou edite `bootfs\cifras\cifras.conf` no Bloco de Notas (apague o `#` da linha que quer ativar).

### Atualizar o programa

**Pela página (mais fácil):** aba **Sistema**.

1. Em **Wi‑Fi de casa**, digite o nome e a senha da rede de casa e toque em **Só salvar**
   (só precisa fazer uma vez).
2. Toque em **Atualizar pela internet**. O Raspberry desliga a rede **Cifras**, conecta no
   Wi‑Fi de casa, baixa a versão nova do GitHub, instala e liga a rede **Cifras** de novo
   (uns 2 a 5 minutos). O celular desconecta nesse tempo: depois conecte de novo na rede
   **Cifras** e recarregue a página para ver o resultado.

Se der erro, nada é alterado e a rede **Cifras** volta sozinha. Detalhes no Raspberry:
`sudo cat /var/log/cifras-atualizar.log`.
Se o repositório do GitHub for **privado**, crie `/etc/cifras/atualizar.conf` com a linha
`TOKEN=github_pat_...` (token só de leitura) e rode `sudo chmod 600 /etc/cifras/atualizar.conf`.
(A primeira vez que esta opção for usada, o sistema precisa ter sido atualizado do jeito
manual abaixo, para o arquivo `atualizar.sh` existir.)

**Manual (pelo SSH):** copie a pasta `sistema-cifras` nova por cima da antiga na `bootfs`, ligue o Raspberry,
conecte o PC no Wi‑Fi **Cifras**, entre por SSH (`ssh pi@10.42.0.1`) e rode de novo
`sudo bash /boot/firmware/sistema-cifras/instalar.sh` e `sudo reboot`.
Só precisa de internet se a atualização trouxer **pacotes novos** (o instalador avisa:
*"Faltando: ... (precisa de internet)"*). Nesse caso, o mais fácil é ligar o Raspberry no
roteador com um **cabo de rede** (o hotspot continua funcionando e a internet vem pelo cabo).
Sem cabo: ative `HOTSPOT = 0` no `cifras.conf` (veja a Parte 7), reinicie, atualize pelo
Wi‑Fi de casa e depois volte o `#`.

---

## Começar do zero

Se algo der muito errado, basta refazer a **Parte 1** em diante: o Imager apaga e regrava o
cartão inteiro. Antes, copie a pasta `bootfs\cifras` para o PC para não perder suas cifras.

Se o cartão estiver com defeito/estranho no Windows, use no Imager:
**Sistema operacional → Erase** (formata em FAT32) e depois grave normalmente.
