<!-- translated from docs/comfyui.md @ 7a7a863 -->
> Tradução do inglês. Em caso de divergência, vale o [texto em inglês](../../comfyui.md).

# ComfyUI no gerenciador

O ComfyUI roda como um motor gerenciado (`comfyui`): um contêiner no nó que você escolher, com reserva de memória,
iniciado e parado na página Models. A pasta de modelos do ComfyUI é gerenciada na página Weights.

## Acesso

O gerenciador serve o ComfyUI em uma porta HTTPS própria (padrão `8444` no endereço HTTPS do painel;
`DGX_COMFY_LISTEN=host:port` em `cp.local.env` a altera, `off` a desativa). O certificado é o do painel.

- Navegador: `https://<host>:8444/<nome do modelo>/`. O login é o mesmo do painel (operators e admins).
- Agentes e scripts: crie uma chave de agente no cartão do modelo ComfyUI e envie `Authorization: Bearer dgxk_…`.
  - A chave só alcança a API em lote: `prompt`, `queue`, `history`, `view`, `upload/image`, `object_info`,
    `interrupt`, `free` e `ws`, em `https://<host>:8444/<nome do modelo>/api/…`.
  - As páginas, as configurações e o Manager do ComfyUI não ficam acessíveis com uma chave.

## Servidor MCP para agentes

`https://<host>:8444/mcp` fala MCP sobre Streamable HTTP (respostas JSON, sem SSE) e usa a mesma chave de agente.

```sh
claude mcp add --transport http comfyui https://<host>:8444/mcp --header "Authorization: Bearer $COMFY_KEY"
```

Clientes Node.js precisam confiar na raiz do painel: `NODE_EXTRA_CA_CERTS=web-ca.pem`.

Os workflows vêm do próprio ComfyUI:

1. Salve o workflow na interface do ComfyUI.
2. Execute esse mesmo workflow lá uma vez e deixe-o terminar com sucesso.

O grafo de API dessa execução vira um template. O template é fixado em `user/<user>/dgx-templates/`, então sobrevive a
um reinício do ComfyUI. Uma execução bem-sucedida mais recente na interface o substitui; templates fixados com
`pin_run` ficam como estão.

As execuções são associadas aos workflows salvos pelo próprio grafo, porque os templates embutidos do ComfyUI muitas
vezes compartilham o mesmo id de workflow. Executar um template e depois salvá-lo sem mudanças também funciona. Se você
alterou muito um workflow sem salvar, salve e execute de novo, ou use `pin_run`.

Nós que chamam APIs pagas do comfy.org (OpenAI e outras) usam o login do comfy.org da sessão do navegador, por isso não
funcionam em execuções de agentes.

| Ferramenta | O que faz |
|---|---|
| `list_workflows` | Lista workflows salvos e templates fixados. Quando `runnable` é false, `reason_text` diz por quê (`not_run`, `run_failed`). `unsaved_runs` lista grafos executados mas nunca salvos. |
| `recent_runs` | Lista execuções recentes da interface e de agentes: estado, erro de nó, qual workflow, arquivos de saída. |
| `describe_workflow` | Lista as entradas que podem ser alteradas, com chaves `<id do nó>.<entrada>` ou `<título do nó>.<entrada>`, e seus valores atuais. |
| `run_workflow` | Coloca execuções na fila. Aceita `params` ou `batch` (uma lista de objetos params), mais `count`. Quando enfileira mais de uma, as seeds são aleatórias, a menos que `randomize_seed` seja false. |
| `get_results` | Retorna o estado de cada execução e seus arquivos de saída como URLs do proxy, baixados com a mesma chave. `wait_s` espera as execuções terminarem; `inline_images` retorna até 8 imagens na resposta. |
| `upload_image` | Envia uma imagem de entrada para `LoadImage`. |
| `queue_status` | Mostra a fila em execução e pendente e a VRAM livre. |
| `pin_run` | Fixa uma execução bem-sucedida específica como template com nome, inclusive a execução de um workflow não salvo. |

Toda ferramenta aceita um `instance` opcional (o nome do modelo ComfyUI). Só é preciso quando há mais de um ComfyUI rodando.
