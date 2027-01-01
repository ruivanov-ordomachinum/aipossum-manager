<!-- translated from docs/architecture.md @ f3ef48f -->
> Tradução do inglês. Em caso de divergência, vale o [texto em inglês](../../architecture.md).

# Arquitetura

O AIPossum Manager executa LLMs e outros servidores de modelos em uma ou duas máquinas NVIDIA DGX Spark (GB10). Esta
página descreve o sistema como ele é construído hoje. Os documentos de projeto originais (especificação v0.3, ADRs,
plano por etapas) ficam em [`design/`](../../design/) como registro histórico.

## Componentes

```mermaid
flowchart LR
  subgraph clients[Clientes]
    B[Navegador]
    A[Aplicativos com chave do gateway]
    M[Agentes MCP]
  end
  subgraph n1[Nó 1: nó de controle]
    CP[Plano de controle<br/>dgx-cp]
    AG1[Agente<br/>dgx-agent]
    GW[Gateway<br/>LiteLLM :4000]
    PG[(Postgres do gateway)]
    PR[(Prometheus)]
    E1[Contêineres de motores<br/>vLLM · llama.cpp · ComfyUI]
  end
  subgraph n2[Nó 2: opcional]
    AG2[Agente<br/>dgx-agent]
    E2[Contêineres de motores]
  end
  B -- HTTPS :8443 --> CP
  M -- HTTPS :8444 /mcp --> CP
  A -- :4000 ou :8443/gateway/v1 --> GW
  CP -- proxy /gateway/v1 --> GW
  GW --> PG
  GW --> E1
  GW -- link QSFP --> E2
  AG1 -- gRPC mTLS :18443 --> CP
  AG2 -- gRPC mTLS via QSFP --> CP
  AG1 --> E1
  AG2 --> E2
  PR -- scrape --> E1
  PR -- scrape --> E2
  CP -- PromQL --> PR
```

| Componente | O que é | Onde roda |
|---|---|---|
| **Plano de controle** (`cp/`, serviço `dgx-cp`) | Python 3.12, FastAPI, um processo. API REST `/api/v1`, o painel, o proxy `/gateway/v1`, o proxy ComfyUI/MCP, o servidor gRPC dos agentes, o agendador e todas as tarefas em segundo plano. | Nó 1, systemd `--user` |
| **Registro** | SQLite (`data/registry.sqlite`), esquema em `db/migrations/` (aplicadas em ordem, nunca editadas). Nós, modelos, motores, pesos, usuários, chaves, alertas, operações, execuções de benchmark. | Nó 1 |
| **Agente** (`agent/`, serviço `dgx-agent`) | Binário Go estático. Abre um único fluxo gRPC com mTLS de saída para o plano de controle e não tem porta de controle de entrada. Envia telemetria, roda os contêineres dos motores via Docker, inventaria e baixa pesos, aplica configurações de rede via NetworkManager e se atualiza sozinho. | Cada nó |
| **Gateway** (`dgx-gateway`) | Contêiner LiteLLM, API compatível com OpenAI em `:4000/v1`. Chaves virtuais, rotas com fallback, registro de requisições. Modelos e chaves ficam em um Postgres próprio (`dgx-gateway-db`), gerido pelo plano de controle, então iniciar ou parar um modelo não reinicia o gateway. | Nó 1 |
| **Prometheus** (`dgx-prometheus`) | O único armazenamento de métricas (30 dias). Encontra os alvos dos motores pela descoberta de serviços HTTP do plano de controle; as regras de alerta são geradas a partir do registro. | Nó 1 |
| **Motores** | Um contêiner por modelo em execução, a partir de uma imagem por `engine:version` (vLLM, llama.cpp, ComfyUI). Várias versões do mesmo motor podem rodar lado a lado. Portas 18000–18999. | Qualquer nó |
| **Painel** (`ui/`) | Aplicação de página única React + Vite, servida pelo plano de controle. Inglês/russo, tema claro/escuro. | Navegador |
| **Serviços opcionais** | SearXNG para a busca web no chat de teste (`127.0.0.1:18888`), um contêiner sandbox Python para os testes de código do benchmark (sem rede). | Nó 1 |

## Rede e portas

Depois de uma instalação padrão, tudo escuta em `127.0.0.1`. `install.sh --lan` abre o painel, o ComfyUI e o gateway
para a rede local.

| Porta | Serviço | Padrão | Com `--lan` |
|---|---|---|---|
| 8080 | Painel e API por HTTP, `/gateway/v1` | 127.0.0.1 | sem mudança |
| 8443 | Painel e API por HTTPS, `/gateway/v1` | 127.0.0.1 | 0.0.0.0 |
| 8444 | ComfyUI e MCP por HTTPS | 127.0.0.1 | 0.0.0.0 |
| 4000 | Gateway (LiteLLM), HTTP | 127.0.0.1 | 0.0.0.0 |
| 18443 | Canal dos agentes, gRPC com mTLS | 127.0.0.1 | sem mudança |
| 15432, 9090, 9091 | Postgres do gateway, Prometheus, métricas do plano de controle | 127.0.0.1 | sem mudança |
| 18000–18999 | Contêineres de motores | 127.0.0.1 (nó 1) ou o endereço do link (nó 2) | sem mudança |

Com dois nós, o segundo Spark é ligado por um cabo QSFP direto (por exemplo `10.10.10.1` ↔ `10.10.10.2`). O plano de
controle também escuta em seu endereço do link para o pareamento (`8080`) e o canal dos agentes (`18443`). Os motores
do nó 2 escutam no endereço do link do nó 2; o gateway, o Prometheus, o chat e o benchmark chegam a eles pelo link.
Nada novo é aberto na rede local.

## Modelo de segurança

- **Usuários:** contas locais (argon2id) com os papéis viewer, operator e admin. O painel usa um cookie de sessão
  HttpOnly; scripts usam JWTs de curta duração (`dgx-cp admin-token` no nó). As tentativas de login são limitadas.
- **Agentes:** uma CA de cluster dentro do plano de controle (`data/pki/`) emite a cada agente um certificado (30 dias,
  renovado automaticamente em 80 %). O pareamento usa um código de uso único da página Nodes (15 minutos); o código
  nunca passa pela rede, os dois lados provam que o conhecem. Um nó revogado é recusado a cada conexão. Um nó desligado
  por mais tempo que a validade do certificado é pareado de novo com «Reconnect».
- **HTTPS do painel:** uma raiz local separada (`data/pki/web-ca.pem`) limitada por NameConstraints aos nomes do nó,
  a `localhost` e às redes em que o nó está. Confie nela uma vez no seu PC; o certificado do nó é reemitido
  automaticamente. Você também pode usar seu próprio certificado (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- **Clientes do gateway:** chaves virtuais do LiteLLM, criadas e rotacionadas na página do gateway. Em `:4000` elas
  trafegam sem criptografia; em rede, prefira `https://<nó>:8443/gateway/v1`.
- **ComfyUI e MCP:** login do painel no navegador, ou uma chave de agente por instância (`dgxk_…`) que só alcança a API
  em lote e `/mcp`.
- **Segredos em disco:** tokens do Hugging Face e outros segredos são criptografados com AES-GCM (`data/keys/secrets.key`).
- **Regras do nó:** o agente confere cada comando com as regras do próprio nó em `policy.json` (pastas permitidas,
  imagens, se o painel pode atualizar o agente). As chaves e os arquivos do próprio gerenciador ficam sempre fechados.
- **Backups:** criptografados com uma chave [age](https://age-encryption.org) cuja parte secreta não fica no nó
  (`dgx-cp backup-key new`).
- **Versões:** os pacotes são assinados pelo proprietário; o gerenciador verifica a assinatura antes de uma atualização
  com um clique.

Leia o [SECURITY.md](SECURITY.md) antes de expor um nó a uma rede que você não controla.

## Ciclo de vida de um modelo

1. **Motor.** Um ambiente é uma imagem de contêiner para `engine:version`. Ela é baixada, compilada a partir de
   `docker/` ou copiada do nó 1 para o nó 2 quando só o nó 1 a tem.
2. **Pesos.** Os pesos de um modelo são locais (uma pasta no nó), do Hugging Face (arquivo ou snapshot, com token
   criptografado opcional) ou de uma URL. O agente os baixa para o cache de pesos e confere os hashes. Os drafts da
   decodificação especulativa são baixados do mesmo jeito.
3. **Alocação.** O agendador escolhe um nó que tenha o motor e memória livre suficiente (a memória do GB10 é
   unificada; o CUDA precisa de memória *livre*, não *disponível*, então o agente primeiro tira do page cache os
   arquivos de pesos que estão nele). Prefere o nó que já tem os pesos.
4. **Início.** O agente confere o comando com o `policy.json` do nó, inicia o contêiner com os argumentos, montagens e
   caches JIT gerados (sem capabilities extras do Linux, com `no-new-privileges`) e informa o estado. O prazo de início
   é estendido enquanto o motor ainda compila kernels.
5. **Serviço.** Um modelo publicado aparece no gateway com seu nome público. As métricas vão para o Prometheus.
6. **Realocação.** Se um nó para de enviar heartbeats por 30 segundos, seus modelos passam a `needs_relocation` e vão
   para o outro nó, se couberem. Quando o nó perdido volta, os contêineres que sobraram nele são parados.
7. **Política térmica.** Limites por sensor: um aviso bloqueia novos inícios, uma temperatura crítica para os modelos
   não protegidos. Modelos publicados no gateway são protegidos por padrão.

## Operação

- **Instalação e atualização:** `scripts/release.sh` gera um pacote offline; `install.sh` o instala ou atualiza em
  `~/dgx` como serviços de usuário do systemd. Uma atualização que falha é revertida. Veja [install.md](install.md).
- **Atualizações com um clique:** uma vez por dia o gerenciador pergunta ao GitHub se há uma nova versão. Um admin
  atualiza na página Nodes; se a nova versão não iniciar ou o agente não se reconectar, a versão, as configurações e o
  registro anteriores são restaurados. Os agentes dos outros nós são atualizados na mesma página e revertem sozinhos.
- **Backups:** o registro, as chaves, a CA do cluster e o banco do gateway são copiados toda noite para
  `data/backups/` (14 são mantidos) e criptografados assim que houver uma chave de backup; `scripts/spark/restore.sh` os
  restaura. Veja [install.md](install.md#backups).
- **Kit offline:** `scripts/kit.py export|verify|import` copia um pacote, imagens de motores, pesos e caches JIT já
  aquecidos para um disco externo e os restaura em um nó sem internet.
- **Rede do nó:** configurações de Wi-Fi e IPv4 na página Nodes, aplicadas sob um checkpoint do NetworkManager que
  reverte após 90 segundos se não for confirmado. O link QSFP nunca é alterado.
- **Observabilidade:** gráficos de nós e modelos, alertas (o plano de controle consulta o Prometheus), registro de
  requisições do gateway, logs JSON com `trace_id` (`journalctl --user -u dgx-cp`).

## Estrutura do repositório

| Caminho | Conteúdo |
|---|---|
| `cp/` | Plano de controle (Python) |
| `agent/` | Agente de nó (Go) |
| `ui/` | Painel (React + Vite) |
| `db/migrations/` | Esquema do registro |
| `docker/` | Receitas de imagens de motores para GB10 |
| `scripts/` | `release.sh`, `install.sh`, `kit.py`, scripts de nó em `scripts/spark/` |
| `openapi.yaml`, `proto/agent.proto` | Contratos REST e gRPC |
| `docs/` | Esta documentação; `docs/design/` guarda os documentos de projeto originais e os mockups da interface |
