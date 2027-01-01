<!-- translated from public/SECURITY.md @ f3ef48f -->
> Tradução do inglês. Em caso de divergência, vale o [texto em inglês](../../../SECURITY.md).

# Segurança

## Como relatar uma vulnerabilidade

Relate vulnerabilidades em privado pelo botão «Report a vulnerability» do GitHub (aba Security deste repositório). Não
abra uma issue pública para elas.

## Notas de implantação

- **Operadores e admins controlam o nó na prática.** Eles escolhem imagens de contêineres, comandos e montagens, e o
  usuário do agente está no grupo `docker`, o que equivale a root. Dê esses papéis só a pessoas a quem você daria um
  shell.
- O agente confere os comandos do plano de controle com as regras do próprio nó: pastas, imagens e se o painel pode
  atualizar o agente (`policy.json`, veja [install.md](install.md)). Chaves e pastas do sistema ficam sempre fechadas.
  Os motores rodam sem capabilities extras do Linux e com `no-new-privileges`, mas na rede do host, então conseguem
  alcançar serviços em 127.0.0.1. Isso limita o estrago de um plano de controle roubado; não é um sandbox. Por padrão o
  plano de controle também pode substituir o agente; defina `"agent_update": false` se não quiser confiar isso a ele.
- Por padrão tudo escuta só em 127.0.0.1. `install.sh --lan` abre três portas para a rede: `:8443` (painel, HTTPS),
  `:8444` (ComfyUI e seu servidor MCP, HTTPS) e `:4000` (gateway de modelos, HTTP simples, então as chaves dos clientes
  podem ser lidas na rede). Pela rede, prefira o mesmo gateway em `https://<nó>:8443/gateway/v1`. O instalador imprime
  no fim cada endereço em escuta. O gerenciador foi feito para uma rede local confiável: não exponha essas portas à
  internet.
- Com um segundo nó (`--link-addr`), o plano de controle também escuta no endereço do link direto: `:18443` (mTLS) e
  `:8080` (HTTP, para o pareamento). O código de pareamento nunca é enviado: os dois lados provam que o conhecem, e o
  agente rejeita uma resposta alterada. Imagens de motores compiladas localmente também são copiadas por essa porta HTTP
  sem assinatura, então use um cabo direto, não uma rede compartilhada.
- Atrás do seu próprio proxy reverso, defina `DGX_TRUSTED_PROXIES` em `cp.local.env`. Caso contrário, os endereços de
  clientes repassados são ignorados.
- Os segredos são gerados no nó e nunca saem dele: `~/dgx/admin.pw`, `data/gateway/*.env` (chave mestra do gateway,
  senha do banco), `data/keys/secrets.key` (criptografa os tokens do HF), `data/pki/*.key`. Todos são 0600. Mantenha-os
  fora do controle de versão. Os backups noturnos em `data/backups` contêm essas chaves. Rode `dgx-cp backup-key new`
  para criptografá-los com uma chave que não fica no nó; até lá eles não estão criptografados, então proteja cada cópia.
- Troque a senha inicial de admin depois do primeiro login. Atualizações e scripts do nó não precisam dela.
- Um token de download salvo só é enviado aos próprios hosts (Hugging Face por padrão) e só por HTTPS.
- O HTTPS usa uma raiz local `data/pki/web-ca.pem`. Seus NameConstraints só permitem os nomes do nó, `localhost` e as
  redes em que o nó está (raízes criadas antes da 0.4.3: todos os endereços privados e `.local`). Confie nessa raiz no
  seu PC em vez de desligar a verificação de certificados, ou use seu próprio certificado (`DGX_CP_TLS_CERT`,
  `DGX_CP_TLS_KEY`).
- Os agentes se conectam ao plano de controle por mTLS com certificados da própria CA de cluster dele, então um nó pode
  ser revogado pelo painel.
- O código escrito pelos modelos durante os benchmarks roda num sandbox do Docker sem rede, com limites de CPU e tempo.
- Uma vez por dia o gerenciador pergunta a `api.github.com` o número da versão mais recente, para avisar um admin sobre
  uma versão nova. A requisição não leva dados sobre a instalação, e nada é baixado nem instalado. Desative na página
  Nodes ou com `DGX_UPDATE_CHECK=0` em `cp.local.env`.
- Uma atualização só começa quando um admin aperta o botão. O gerenciador só instala um pacote se a soma de verificação
  dele estiver assinada com a chave de versões embutida na versão em execução (`cp/dgx_cp/relsig.py`) e a versão for
  mais nova. Essa chave não fica no GitHub, então só ter acesso ao repositório não basta para publicar uma atualização.
- Verificação de dependências e imagens: `.github/workflows/security.yml` (pip-audit, govulncheck, npm audit) e
  `scripts/spark/vulncheck.sh` (trivy no nó).
