<!-- translated from docs/install.md @ f3ef48f -->
> Tradução do inglês. Em caso de divergência, vale o [texto em inglês](../../install.md).

# Instalar o AIPossum Manager no DGX OS

Um só comando, com ou sem acesso à internet. São dois passos: gerar um pacote onde há internet e depois instalá-lo no
nó.

## 1. O pacote (`scripts/release.sh`)

Numa máquina arm64 com Docker e internet (o próprio Spark serve, a partir da pasta do código-fonte):

```bash
bash scripts/release.sh                                   # código, agente, UI, wheels Python, imagens dos serviços
bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 # mais as imagens dos motores, para um nó sem nenhuma rede (dezenas de GB)
bash scripts/release.sh --no-images                       # sem imagens: o install.sh baixa as mesmas versões sozinho
```

Para cada versão depois da v0.4.0, o GitHub também gera um pacote sem imagens: Releases → Assets. Ao lado ficam uma
soma de verificação (`.sha256`) e a assinatura do proprietário (`.sha256.sig`). Num nó onde o gerenciador já roda,
verifique um pacote baixado com `~/dgx/.venv/bin/dgx-cp verify-package <pacote>.tar`. Antes da primeira instalação,
use o OpenSSH:

```bash
P=dgx-spark-manager-<version>-<commit>-arm64.tar
echo 'aipossum-release ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E' > signers
ssh-keygen -Y verify -f signers -I aipossum-release -n aipossum-release -s $P.sha256.sig < $P.sha256 && sha256sum -c $P.sha256
```

O resultado é `dist/dgx-spark-manager-<version>-<commit>-arm64.tar`. Ele contém:

| | |
|---|---|
| `agent/dgx-agent` | o binário estático do agente |
| `ui/dist` | o painel compilado |
| `wheels/` | o plano de controle e todas as suas dependências (cp312, aarch64), para `pip install --no-index` |
| `cp/`, `db/`, `scripts/`, `openapi.yaml` | código do plano de controle, migrações, scripts auxiliares |
| `images/` + `manifest` | `docker save` das imagens dos serviços: o gateway (LiteLLM), Postgres 16, Prometheus, o sandbox dos benchmarks python:3.12-slim, SearXNG; com `--engine`, também os motores |
| `install.sh`, `SHA256SUMS`, `VERSION` | instalador, somas de verificação, versão |

## 2. Instalação (`install.sh`)

Como usuário comum do grupo `docker` (não root):

```bash
tar -xf dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check     # só verificações, não muda nada
bash install.sh             # instala em ~/dgx; rodar de novo com o mesmo pacote ou um mais novo atualiza
```

**Novas versões.** Uma vez por dia o gerenciador pergunta ao GitHub o número da versão mais recente e mostra aos admins
a barra «Version … is available». O GitHub só vê o endereço da requisição; nada é baixado nem instalado sozinho. Para
desativar: Nodes → «Manager version», ou `DGX_UPDATE_CHECK=0` em `cp.local.env`.

**Atualização com um clique** (admins): Nodes → «Manager version» → «Update to …». O gerenciador baixa o pacote da
versão, verifica a assinatura do proprietário e o instala com o mesmo `install.sh`. O painel fica indisponível por um ou
dois minutos; os modelos e o gateway continuam rodando. Se a nova versão precisar reiniciar o gateway, ela pergunta
antes. Se a nova versão não iniciar, não ficar pronta ou o agente do nó não se reconectar em três minutos, voltam o
programa, as configurações e o registro anteriores; o mesmo acontece depois de uma queda de energia no meio de uma
instalação. Num nó sem internet, use «Update from a file…» com os três arquivos da página da versão (`.tar`, `.sha256`,
`.sha256.sig`); se a versão mudar a do Prometheus, carregue a imagem dele antes. O log da instalação é
`data/updates/install.log`. O botão só existe em instalações feitas a partir de um pacote (`install.sh`). Os agentes
dos outros nós são atualizados depois pela mesma tabela de Nodes.

Verifique um pacote baixado com a assinatura dele (seção 1): o `SHA256SUMS` dentro do arquivo protege contra dados
corrompidos, não contra substituição.

Verificações: arm64, Docker sem sudo, o runtime nvidia, python3 ≥ 3.12 com venv, ≥ 10 GB de disco, portas livres
(plano de controle 8080, HTTPS 8443, ComfyUI/MCP 8444, gRPC 18443, gateway 4000 e seu banco 15432, Prometheus
9090/9091), systemd `--user`, linger, as somas de verificação do pacote. A pasta `--dir` precisa ser nova, vazia ou uma
instalação anterior; o instalador não muda nada numa pasta que pertence a outra coisa.

Depois: `docker load` das imagens → código em `~/dgx` → um venv a partir dos wheels do pacote → `cp.env` → o Postgres
próprio do gateway (`dgx-gateway-db`, 127.0.0.1:15432) e a chave mestra (gerada no nó, `data/gateway/*.env`, 0600) →
o primeiro admin (senha em `~/dgx/admin.pw`, 0600) → as unidades `dgx-cp` e `dgx-agent` (systemd `--user`) →
pareamento do agente → `/readyz` e o nó online. Segredos nunca são impressos. Se a instalação for interrompida, rode o
mesmo comando de novo: cada passo confere o próprio resultado e continua de onde falhou.

**Atualização**: o mesmo `install.sh` a partir de um pacote novo. Os serviços param, o registro é copiado para
`data/backups/pre-upgrade-*.sqlite` (com o `cp.env` anterior ao lado) e o código é substituído. `data/`, as chaves, o
estado do agente, os usuários, todos os endereços e portas e a imagem do gateway são mantidos, então os clientes do
gateway não percebem nada. Modelos e gateway são contêineres; uma atualização não os reinicia. A senha de admin não é
necessária.

Desde a 0.4.3, uma atualização pelo console é tão segura quanto o botão: a versão anterior é guardada primeiro, e se a
nova não iniciar, não ficar pronta ou seu agente não se reconectar, voltam o programa, as configurações e o registro
anteriores. Ctrl+C também os traz de volta; uma sessão SSH que cai não interrompe a atualização.

**Quem escuta depois da instalação** (o instalador imprime a mesma lista):

| Endereço | O quê | Com `--lan` |
|---|---|---|
| `127.0.0.1:8080` | painel e API por HTTP, gateway pelo plano de controle em `/gateway/v1` | sem mudança |
| `127.0.0.1:8443` | painel por HTTPS, também `/gateway/v1` | `0.0.0.0` |
| `127.0.0.1:8444` | ComfyUI e MCP por HTTPS | `0.0.0.0` |
| `127.0.0.1:4000` | gateway de modelos (LiteLLM), HTTP | `0.0.0.0` |
| `127.0.0.1:18443` | canal dos agentes, mTLS | sem mudança |
| `127.0.0.1:15432`, `9090`, `9091`, `18000…` | banco do gateway, Prometheus, métricas do plano de controle, motores dos modelos | sem mudança |

Por padrão nada é acessível pela rede. De um PC, use um túnel: `ssh -L 8443:127.0.0.1:8443 <usuário>@<nó>` e abra
`https://localhost:8443`. Para abrir o nó à rede local: `bash install.sh --lan` (fechar de novo com `--no-lan`); um a
um: `--https ADDR:PORT|off`, `--comfy ADDR:PORT|off`, `--gateway-host ADDR`. Na `:4000` as chaves dos clientes
trafegam sem criptografia; pela rede, `https://<nó>:8443/gateway/v1` é mais seguro. `--link-addr` abre também 8080 e
18443 no endereço do link direto.

**Suas próprias configurações do plano de controle** ficam em `~/dgx/cp.local.env` (linhas `KEY=value`, depois
`systemctl --user restart dgx-cp`). Elas têm precedência sobre o `cp.env`, e as atualizações nunca mexem nesse arquivo;
linhas adicionadas antes ao `cp.env` são movidas para lá automaticamente. Exemplos: `DGX_LOG_FORMAT=text` para um log em
texto em vez de JSON (`journalctl --user -u dgx-cp`); `DGX_TRUSTED_PROXIES=10.0.0.5` para o endereço do seu proxy
reverso, a única origem da qual o plano de controle aceita `X-Forwarded-For` e `X-Forwarded-Proto`. O proxy precisa
repassar o `Host` original, porque o `Origin` é conferido com ele.

**Uma vez, com sudo:** `sudo loginctl enable-linger $USER` (os serviços sobem no boot sem login); se faltar venv,
`sudo apt install python3-venv`; se o Docker pedir sudo, `sudo usermod -aG docker $USER`. O usuário precisa estar no
grupo docker **antes** de o `user@UID` (o gerenciador systemd `--user`) iniciar; senão seu shell usa o Docker, mas o
agente não («permission denied … docker.sock» ao instalar um ambiente). O install.sh confere isso e pede
`sudo reboot` (ou `sudo systemctl restart user@$(id -u)`). Num nó isolado, ambientes com origem pull (por exemplo
`llama.cpp:cuda13` do ghcr.io) não podem ser instalados; use imagens do pacote ou do kit
(`docker images | grep dgx-kit`, origem build).

**Opções:** `--dir`, `--cp-port`, `--grpc-port`, `--gateway-port 0` (sem gateway), `--no-prometheus`, `--node-name`,
`--suffix` (nomes de unidades e rótulo de contêineres do agente próprios, para uma segunda instalação ao lado da
primeira), os endereços acima.

**Desinstalar:** `bash install.sh --uninstall` para e remove tudo o que pertence a esta instalação: unidades, o
gateway, o banco dele, o Prometheus, o serviço de busca do chat e os contêineres dos modelos (`--keep-models` os
mantém). A pasta de dados e os volumes do Docker ficam, e a lista deles é impressa no fim; rodar `install.sh` de novo
continua com eles. `--uninstall --purge` apaga também os dados (registro, chaves, backups, volumes) depois de uma
confirmação (sem terminal, `--yes`). Pesos dos modelos e imagens do Docker nunca são apagados.

### Uma instalação de teste ao lado de um sistema rodando

Uma segunda instalação no mesmo Spark não atrapalha a que está rodando: pasta, portas, unidades e rótulos de
contêineres do agente próprios (`DGX_AGENT_SCOPE`). O gateway e o Prometheus são um por nó, então ficam desligados:

```bash
bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
  --suffix -test --node-name spark-test
bash install.sh --uninstall --purge --dir ~/dgx-test --suffix -test
```

<a id="a-second-node-two-sparks-direct-qsfp-link"></a>

## Um segundo nó (dois Spark, link QSFP direto)

Até dois Spark ligados por um cabo QSFP. O plano de controle, o gateway e o Prometheus rodam só no primeiro nó; o
segundo roda só o agente. O agente do segundo nó e seus motores usam o link direto: o gRPC (mTLS) e o pareamento do
agente vão para o endereço de link do primeiro nó, e os motores escutam no endereço de link do segundo
(`DGX_AGENT_BIND`), onde o gateway, o Prometheus, o chat e o benchmark os alcançam. Nada novo é aberto na rede local.

1. **Endereços do link** (sudo, uma vez; sobrevivem a reinicializações). A interface é a porta ConnectX com o cabo
   (`ip -br link`, por exemplo `enp1s0f0np0`):

   ```
   # primeiro nó
   sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name dgx-link ipv4.method manual \
     ipv4.addresses 10.10.10.1/30 ipv6.method link-local 802-3-ethernet.mtu 9000
   sudo nmcli con up dgx-link
   # segundo nó: o mesmo com 10.10.10.2/30
   ```
   Confira com `ping -c 3 10.10.10.2` a partir do primeiro nó.

2. **O primeiro nó aceita o segundo:** `bash install.sh --link-addr 10.10.10.1` (uma atualização mantém os dados). O
   plano de controle passa a escutar em `10.10.10.1:18443` (gRPC) e `10.10.10.1:8080` (a API de pareamento); o gateway
   e os modelos não são reiniciados.

3. **Código de pareamento:** no painel do primeiro nó → Nodes → «Add node», nome `spark-2`. O código é de uso único e
   vale 15 minutos. O código em si nunca passa pela rede: os dois nós o usam para provar quem são, então ninguém no link
   consegue enfiar a própria chave ou certificado. Para isso, os dois lados precisam estar na 0.4.3 ou mais nova.

4. **O segundo nó:** a partir do pacote (ou com o binário do agente do primeiro nó, `--agent-bin`):
   `bash install.sh --join 10.10.10.1 --code <código>`. O endereço para os motores é detectado automaticamente
   (`ip route get`); se não, `--bind 10.10.10.2`. Se o segundo nó já roda um sistema independente, rode lá antes
   `bash install.sh --uninstall`.

   Depois disso o agente é atualizado sem console: assim que o primeiro nó for atualizado, a página Nodes mostra
   «Update to …» para o segundo. Os modelos continuam rodando; se a nova versão não se reconectar em um minuto, o agente
   volta sozinho para a anterior.

5. **Imagens e pesos:** o segundo nó precisa dos seus. As imagens dos motores são instaladas como de costume (Engines →
   instalar no nó); imagens compiladas localmente são copiadas automaticamente do primeiro nó. Pesos de modelos locais:
   `rsync` para o mesmo caminho; os pesos do Hugging Face o agente baixa.

## O painel na rede local (HTTPS)

Uma instalação nova serve HTTPS só em `127.0.0.1:8443`; para a rede local use `bash install.sh --lan` ou
`--https 0.0.0.0:8443`. Uma atualização não muda o endereço nem liga o HTTPS sozinha.

- O HTTP em `127.0.0.1:8080` continua (túneis, scripts, o agente do nó de controle); o HTTPS é o mesmo plano de
  controle no mesmo processo.
- O certificado do nó `data/pki/web.pem` (folha + raiz, público) com a chave `data/pki/web.key` (0600) é assinado pela
  raiz local do painel `data/pki/web-ca.pem` (chave `web-ca.key`, 0600, nunca a copie). Não é a CA do cluster. A raiz
  é limitada por NameConstraints aos nomes deste nó, a localhost e às redes em que o nó está, então nem a chave dela
  consegue falsificar o site de outra pessoa. Raízes criadas antes da 0.4.3 cobrem também todos os endereços privados e
  `.local`; continuam como estão. O SAN da folha contém o hostname, hostname.local, localhost e os endereços IPv4 das
  interfaces físicas; adicione nomes com `DGX_CP_TLS_NAMES=a,b` em `cp.local.env`. A folha é reemitida quando o plano
  de controle inicia a menos de 30 dias do vencimento ou vê um endereço novo (DHCP do Wi-Fi, o link QSFP). Enquanto o
  nó continuar nas mesmas redes, não há nada a fazer no PC: a confiança na raiz (10 anos) continua.
- Mudou para outra rede, ou quer restringir uma raiz antiga: apague `data/pki/web-ca.key` e `data/pki/web-ca.pem`, rode
  `systemctl --user restart dgx-cp` e importe o novo `web-ca.pem` no PC. O log informa os endereços que a raiz atual não
  cobre.
- **Seu próprio certificado.** Em `cp.local.env` defina `DGX_CP_TLS_CERT=/path/fullchain.pem` e
  `DGX_CP_TLS_KEY=/path/key.pem` (sem senha, legíveis pelo usuário da instalação), depois
  `systemctl --user restart dgx-cp`. O painel e o ComfyUI o usam, e nenhuma raiz local é criada. Reinicie de novo após
  cada renovação. Se os arquivos não puderem ser lidos, o HTTPS fica desligado e o log diz por quê;
  `http://127.0.0.1:8080` continua funcionando por um túnel.
- Confiança num PC com Windows, para a raiz, uma vez (não precisa de direitos de administrador; Chrome e Edge a usam, o
  Firefox tem a própria lista):
  ```powershell
  scp <user>@<node>:dgx/data/pki/web-ca.pem spark-web-ca.pem
  Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
  ```
  Compare a impressão digital durante a importação com
  `openssl x509 -noout -fingerprint -sha256 -in ~/dgx/data/pki/web-ca.pem` no nó.
- No HTTPS o cookie de sessão é sempre `Secure`. Um endereço extra indisponível (cabo do link, mudança de DHCP) não
  impede o plano de controle de iniciar; ele é ignorado com um aviso no log.

<a id="node-network-from-the-dashboard-wi-fi-ipv4"></a>

## Rede do nó pelo painel (Wi-Fi, IPv4)

Nodes → «Network» (só admins, nó online): interfaces Ethernet e Wi-Fi, conexão a um Wi-Fi (busca de redes, SSID,
senha), IPv4 por DHCP ou endereço estático, gateway e DNS. Funciona pelo NetworkManager no nó.

- Opcional. Uma regra do polkit dá ao agente o direito de mudar a rede, uma vez por nó (precisa de sudo):
  `bash ~/dgx/scripts/network-admin.sh on` (use sua pasta de instalação, por exemplo `~/dgx`) (`off` remove,
  `status` confere). Sem ela a página é só leitura. Quatro ações do NetworkManager são permitidas
  (`network-admin.sh rule` mostra a regra). Antes da 0.4.2 todas as ações eram permitidas; rode `on` de novo para
  restringir uma regra antiga.
- Cada mudança roda sob um checkpoint do NetworkManager: se você não apertar «Keep» em 90 segundos, o nó restaura
  sozinho as configurações anteriores. Um endereço ou senha errados não isolam o nó para sempre.
- O link QSFP direto (`dgx-link`) nunca é alterado. A interface pela qual o agente alcança o plano de controle, ou pela
  qual seu navegador está conectado, só muda com uma caixa marcada explicitamente.
- A senha do Wi-Fi vai para o nó pela memória do plano de controle e nunca é gravada no registro, nos logs ou nos
  argumentos de processos; no nó ela fica só no perfil do NetworkManager (0600).
- Num evento: conecte o Spark ao Wi-Fi do local com «Network» → «Wi-Fi network…» → escolha a rede → senha → «Connect»,
  e depois «Keep» quando o painel abrir no novo endereço. Uma rede à qual o nó já se conectou (existe um perfil do
  NetworkManager) não precisa de senha: a salva é usada; uma senha nova a substitui no mesmo perfil, sem duplicatas.

## Offline (isolado)

Um pacote gerado com `--engine …` contém tudo: wheels Python, o binário do agente, a UI, imagens dos serviços e dos
motores. Os pesos dos modelos são `source_kind=local` (uma pasta no nó) ou baixados antes na página Weights. Os
conjuntos de dados dos benchmarks de qualidade ficam em cache em `data/bench/datasets` na primeira execução num nó com
internet; você pode levar essa pasta para um nó offline junto com o pacote.

### Um kit para um evento: pacote + modelos prontos (`scripts/kit.py`)

Em casa, num nó com modelos funcionando (um disco externo de ~150 GB):

```bash
python3 scripts/kit.py export --out /media/$USER/SSD/dgx-kit --models model-a,model-b
```

O kit contém `manifest.json` (definições dos modelos com rascunhos e configurações de decodificação especulativa,
ambientes dos motores, nomes no gateway), `files/` (pesos, todos os fragmentos GGUF, rascunhos, montagens, caches JIT do
vLLM já aquecidos; sem eles o primeiro início passa uns 20 minutos compilando), um pacote `release.sh` com as imagens
dos motores dos modelos e o `kit.py`. Pesos do Hugging Face e de URL viram locais, então nada é baixado offline.
Exportar de novo copia só o que mudou.

Num nó limpo sem internet:

```bash
tar -xf /media/$USER/SSD/dgx-kit/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh --lan
python3 /media/$USER/SSD/dgx-kit/kit.py import --start --client-key client
```

O import confere os tamanhos (`kit.py verify`) e grava só nas pastas dos modelos (`mount_allowed_roots`) e nos caches
JIT; um caminho fora delas no manifesto interrompe a importação antes do primeiro arquivo. Os arquivos vão para os
mesmos caminhos (para outro usuário, a pasta pessoal nos caminhos e configurações é trocada pela dele). A importação
registra os ambientes a partir das imagens carregadas (sem pull), cria os modelos (vLLM com `HF_HUB_OFFLINE=1`), os
publica no gateway com os nomes anteriores, os inicia um por um e cria uma chave do gateway em `~/dgx/client.key`
(0600) para o seu app cliente. O endereço do gateway é o IP do nó na rede do evento, porta 4000 (instale com `--lan`:
sem ele o gateway escuta só em 127.0.0.1).

**Um nó do cluster vira independente (à mão, até existir um modo no painel).** Os pesos já estão no nó, então não é
preciso copiar nada: no primeiro nó rode
`kit.py export --out ~/kit-spark2 --models <os modelos do nó> --manifest-only`, copie a pasta para o nó (`scp -r`) e lá
rode `bash install.sh --uninstall` (o agente do cluster), uma instalação completa a partir do pacote (`install.sh`) e
`kit.py import --kit ~/kit-spark2 --start`. Arquivos que já estão no nó com o tamanho certo não são copiados. De volta
ao cluster: `install.sh --uninstall` e depois `install.sh --join 10.10.10.1 --code <código>`.

<a id="backups"></a>

## Backups

Toda noite o plano de controle grava `data/backups/dgx-backup-<hora>.tar.gz` (14 são mantidos): o registro, as chaves,
a CA do cluster, os segredos do gateway e o banco dele. Quem tem um arquivo desses tem as chaves, então criptografe os
backups antes de copiá-los para qualquer lugar:

```bash
cd ~/dgx && export DGX_DATA_DIR=~/dgx/data
.venv/bin/dgx-cp backup-key new      # imprime a chave secreta uma vez: guarde-a no seu gerenciador de senhas
.venv/bin/dgx-cp backup-key show     # se a criptografia está ligada, e com qual chave pública
```

A partir daí os backups são `….tar.gz.age`, e os já feitos são criptografados na hora. A chave secreta não fica
guardada no nó, e sem ela os backups não abrem. Se você já tem uma chave [age](https://age-encryption.org), use
`backup-key set age1…`; `backup-key off` desliga a criptografia para os backups novos. As cópias feitas antes das
atualizações (`pre-upgrade-*.sqlite`) ficam no nó sem criptografia: a reversão precisa delas.

Restaurar (o estado atual é guardado à parte, não apagado):

```bash
cd ~/dgx && export DGX_STAGE_DIR=~/dgx
bash scripts/spark/restore.sh                                                     # lista
bash scripts/spark/restore.sh --check --key key.txt data/backups/<arquivo>.age    # só conferir
bash scripts/spark/restore.sh --key key.txt data/backups/<arquivo>.age            # sem --key, pede a chave
```

## O que o agente permite (`policy.json`)

O agente confere sozinho os comandos do plano de controle. Sem configurações, ele só monta, baixa e apaga na pasta
pessoal do usuário da instalação, em `/mnt`, `/media`, `/srv` e `/data`. A pasta do próprio gerenciador e os arquivos
ocultos da pasta pessoal (`.ssh`, `.config`; `.cache` é permitida) ficam sempre fechados, também por links simbólicos.

Se seus pesos estão em outro lugar, ou você quer regras mais rígidas, crie `policy.json` na pasta de estado do agente
nesse nó (`~/dgx/agent-state/policy.json`). Vale a partir do próximo comando, e o painel não pode alterá-lo:

```json
{
  "roots": ["/home/me/models", "/home/me/.cache", "/opt/models"],
  "images": ["dgx-kit/", "vllm/vllm-openai"],
  "agent_update": false
}
```

- `roots` substitui a lista padrão de pastas.
- `images` limita quais imagens podem rodar: um prefixo que termina em `/`, ou um nome completo sem tag. Vazio
  significa qualquer uma.
- `agent_update: false` proíbe atualizar este agente pelo painel.
- `relaxed_containers: true` inicia os motores como antes da 0.4.3. Por padrão eles rodam sem os privilégios extras do
  Docker (`--cap-drop ALL`, `no-new-privileges`) e com memória compartilhada própria em vez da do host. Use só se uma
  imagem de motor não funcionar assim.

Um erro de digitação no arquivo faz o agente recusar comandos e informar o erro, em vez de abrir o nó.

## Podman

Podman sem root com GPU no DGX OS não foi testado em hardware; é candidato para uma versão futura. Por enquanto usa-se
o Docker.
