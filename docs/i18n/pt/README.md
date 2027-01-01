<!-- translated from public/README.md @ f1cd1c3 -->
> Tradução do inglês. Em caso de divergência, vale o [texto em inglês](../../../README.md).

# AIPossum Manager para NVIDIA DGX Spark

Um plano de controle auto-hospedado para executar LLMs e o ComfyUI em uma ou duas máquinas NVIDIA DGX Spark (GB10). Você
tem um painel web, gestão do ciclo de vida dos modelos, motores vLLM e llama.cpp isolados em contêineres e um gateway
LiteLLM compatível com OpenAI com chaves de API. Telemetria, alertas e um conjunto de benchmarks estão incluídos.

> Projeto comunitário independente. Não é afiliado à NVIDIA nem endossado ou suportado por ela. “NVIDIA” e
> “DGX Spark” são marcas registradas da NVIDIA Corporation.

**[Experimente a demo](https://ruivanov-ordomachinum.github.io/aipossum-manager/)**: o painel real no seu navegador, com dados inventados de dois Spark. Nada para instalar.

## Recursos

- **Painel (10 idiomas, claro/escuro):** nós, gráficos de GPU/CPU/memória/temperatura, vazão por modelo, alertas.
- **Modelos:** a partir de pesos locais ou do Hugging Face. Iniciar, parar, reiniciar, verificações de saúde,
  verificação de memória antes do início, realocação automática quando um nó se perde, réplicas em dois nós, modelos protegidos.
- **Motores:** vLLM e llama.cpp como imagens de contêiner compiladas para GB10 (`docker/`), além de decodificação
  especulativa (drafts DFlash/DSpark/EAGLE). O script `scripts/spark/vllm-update.py` adiciona uma nova versão ou nightly do vLLM com um comando.
- **ComfyUI:** geração de imagens e vídeos ao lado dos seus LLMs, atrás do mesmo login, com um servidor MCP para agentes de IA. [Mais abaixo](#comfyui).
- **Biblioteca de pesos:** inventário, download e exclusão de pesos por nó; tokens do Hugging Face são guardados criptografados.
- **Gateway:** LiteLLM em `:4000/v1` com Postgres próprio, chaves virtuais (criar, rotacionar, restringir), rotas com
  fallback e registro de requisições.
- **Chat e benchmark:** chat de teste (direto ou pelo gateway, com busca web opcional pelo seu próprio SearXNG),
  benchmarks de velocidade, “agulha no palheiro”, testes de código em sandbox, GSM8K, MMLU-Pro e IFEval.
- **Operação:** política térmica, backups noturnos (criptografados se você quiser), um kit offline para instalações sem
  rede (`scripts/kit.py`), atualização do gerenciador e dos agentes a partir de versões assinadas, pelo painel ou pelo
  console (uma versão com defeito é revertida), configurações de rede dos nós (Wi-Fi/IPv4 com reversão automática),
  HTTPS na rede local com uma CA local limitada por nomes.

## ComfyUI

A geração de imagens e vídeos funciona sob o mesmo gerenciador que os seus LLMs:

- **Inicia e para como um modelo**, no nó que você escolher. Você define quanta memória reservar para ele, e o gerenciador a conta
  junto com a dos LLMs antes de cada início.
- **Abre atrás do login do painel** em `https://<nó>:8444/<nome do modelo>/`, para operadores e administradores.
- **Os arquivos de modelos** ficam na página Weights: organizados por categoria, baixados do Hugging Face, do Civitai ou de um
  link. A página também mostra quais modelos faltam aos seus workflows salvos.
- **Agentes de IA** usam o servidor MCP integrado em `https://<nó>:8444/mcp`: executam seus workflows salvos com novos prompts e
  ajustes, colocam séries na fila e recolhem os resultados. Uma chave de agente dá acesso só à geração, não às páginas do
  ComfyUI.

Para configurar, execute `bash scripts/spark/build-comfyui.sh` no nó (cerca de 10 minutos) e adicione a imagem na página Engines. Depois
defina a pasta de modelos na página Weights e crie um modelo com o motor `comfyui`. O ComfyUI-Manager não está incluído, então
nós personalizados precisam da sua própria imagem. Detalhes: [comfyui.md](comfyui.md).

## Requisitos

- NVIDIA DGX Spark ou outro sistema GB10 com DGX OS (Ubuntu 24.04, arm64), driver NVIDIA e Docker.
  `nvidia-smi` precisa funcionar.
- Python ≥ 3.12 com venv, serviços de usuário do systemd (`loginctl enable-linger`), ≥ 10 GB livres mais espaço para
  modelos e imagens de motores.
- Até dois nós; um segundo Spark se conecta por um link QSFP direto.

## Início rápido

Em uma máquina arm64 com Docker e acesso à internet (o próprio Spark serve):

```bash
bash scripts/release.sh             # gera dist/dgx-spark-manager-<versão>-<commit>-arm64.tar
tar -xf dist/dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check             # só verificações, não muda nada
bash install.sh                     # instala em ~/dgx como serviços systemd --user, acessível só desta máquina
bash install.sh --lan               # o mesmo, aberto para a rede local: painel :8443, ComfyUI :8444, gateway :4000
```

As versões posteriores à v0.4.0 também trazem em Assets um pacote pronto sem imagens, para nós com acesso à internet.

A primeira senha de administrador está em `~/dgx/admin.pw` (0600). O painel fica em `https://localhost:8443` e o
gateway em `http://localhost:4000/v1`; com `--lan`, troque `localhost` pelo endereço do nó. Sem essa opção, use um
túnel: `ssh -L 8443:127.0.0.1:8443 <usuário>@<nó>`. Para atualizar, use o mesmo script; uma atualização que falha é revertida. Suas próprias configurações
ficam em `~/dgx/cp.local.env`.

As imagens dos motores não são publicadas. Compile-as no nó, a partir de `docker/` ou com
`vllm-update.py`, `build-llamacpp.sh` e `build-comfyui.sh` de `scripts/spark/`, e depois adicione-as na página Engines.

O guia completo está em [install.md](install.md): atualizações, um segundo nó, confiança HTTPS
no Windows e instalação sem rede.

Os nomes internos (serviços `dgx-cp` e `dgx-agent`, `~/dgx`, imagens `dgx-kit/*`) são anteriores ao nome AIPossum e
foram mantidos por compatibilidade com as instalações existentes.

## Estrutura do repositório

| Caminho | Conteúdo |
|---|---|
| `cp/` | Plano de controle (Python, FastAPI): API REST, agendador, gestão do gateway |
| `agent/` | Agente de nó (Go): telemetria, contêineres, pesos; gRPC com mTLS para o plano de controle |
| `ui/` | Painel (React + Vite) |
| `db/migrations/` | Esquema do registro SQLite |
| `docker/` | Imagens de motores para GB10 |
| `scripts/` | Publicação, instalação, kit offline, scripts de nó (`scripts/spark/`) |
| `openapi.yaml`, `proto/` | Contratos REST e gRPC |

Como as partes se encaixam: [arquitetura](architecture.md). Um passeio pelas páginas: [guia do painel](user-guide.md).
Toda a documentação: [`docs/`](../../README.md). Os documentos de projeto originais e os mockups da interface estão
guardados em russo em [`docs/design/`](../../design/).

## Desenvolvimento

```bash
cd cp && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
cd agent && go test ./...
cd ui && npm ci && npm run build
bash scripts/gate0.sh               # verificações de consistência dos contratos
```

## Segurança

Leia o [SECURITY.md](SECURITY.md) antes de expor um nó a uma rede que você não controla.

## Agradecimentos

Saudações e respeito a [q-a-z](https://github.com/q-a-z), autor do **[DGX-kit](https://github.com/q-a-z/dgx-kit)**.
Foi o projeto que inspirou este: primeiro rodamos nosso Spark com ele, e ele mostrou como pode ser bom um painel
auto-hospedado para esta máquina. As ideias de colocar todos os modelos atrás de um único endereço LiteLLM compatível
com OpenAI e de testar os modelos direto do painel vêm de lá. Dê uma olhada, e obrigado!

O AIPossum Manager é um projeto separado. Relate os bugs dele aqui, não no DGX-kit.

## Licença

[Apache License 2.0](../../../LICENSE).
