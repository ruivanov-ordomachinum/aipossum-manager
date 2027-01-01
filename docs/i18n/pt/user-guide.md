<!-- translated from docs/user-guide.md @ 7a7a863 -->
> Tradução do inglês. Em caso de divergência, vale o [texto em inglês](../../user-guide.md).

# Guia do painel

O painel abre em `https://<nó>:8443` (ou `https://localhost:8443` por um túnel). Entre com a conta criada pelo
instalador (`admin`, senha em `~/dgx/admin.pw`) e troque a senha. O idioma (inglês ou russo) e o tema (claro, escuro ou
o do sistema) são escolhidos na barra superior e salvos por usuário. A interface existe em inglês e em russo; os nomes
das páginas e dos botões aparecem aqui como na interface em inglês.

**Papéis.** *Viewers* veem tudo, menos segredos. *Operators* também iniciam e param modelos, usam o chat e rodam
benchmarks. *Admins* também gerenciam nós, motores, chaves do gateway, usuários, a rede dos nós e as atualizações.

## Overview

O estado de todo o cluster num relance: saúde, memória, temperatura e carga de cada nó, modelos ativos e o gráfico
**Cluster load** com uma linha por nó (GPU, CPU, memória, temperatura) ou por modelo (tokens por segundo). Uma linha
cinza tracejada mostra o total do cluster.

## Models

Cada modelo é um cartão com estado, nó, motor, orçamento de memória e gráficos (vazão, latência, tempo até o primeiro
token, acertos de cache, aceitação especulativa).

- **Criar** um modelo: escolha um ambiente de motor, os pesos (pasta local, arquivo ou snapshot do Hugging Face, ou uma
  URL), o orçamento de memória, os argumentos do motor e as configurações de amostragem padrão. Para decodificação
  especulativa, adicione um modelo draft (local ou do Hugging Face); métodos como DFlash e DSpark são detectados a partir do draft.
- A checklist de prontidão mostra o que ainda falta: pesos, ambiente, memória. Antes de iniciar, o gerenciador verifica
  se o modelo cabe na memória livre do nó.
- **Start**, **Stop**, **Restart**. Os parâmetros são alterados com o modelo parado.
- **Publish** torna o modelo visível para os clientes do gateway com seu nome público. Modelos publicados são
  protegidos por padrão contra paradas térmicas. Renomear um modelo publicado reinicia o gateway por alguns segundos.
- **Replicas** rodam o mesmo modelo no segundo nó; o gateway distribui as requisições entre eles.
- Se um nó se perde, seus modelos vão para o outro nó, se couberem.
- **Open in chat** num cartão abre o chat de teste com aquele modelo.

## Chat

Um chat de teste para operators e admins: converse com um modelo diretamente ou pelo gateway, escolha o modo de
raciocínio de modelos que pensam, veja o uso do contexto, repita, copie e exporte a conversa em Markdown. A busca web
opcional (🌐) usa o seu próprio SearXNG no nó e exige um modelo com chamada de ferramentas.

## Requests

O registro de requisições do gateway (modelo, chave, estado, tokens, latência), mais duas seções para admins:

- **Gateway keys:** criar chaves para aplicativos clientes, limitá-las a certos modelos, rotacioná-las (a chave antiga
  ainda funciona por uma hora) e revogá-las.
- **Gateway routes:** um nome público para vários modelos, com pesos ou uma ordem de fallback.

## Benchmark

Velocidade (código, prosa, contexto longo, uma curva de carga com 1/2/4/8 clientes), agulha no palheiro, testes de
código em sandbox sem rede e conjuntos de qualidade (GSM8K, MMLU-Pro, IFEval). Os resultados ficam no histórico para
comparação. Um modelo protegido que atende clientes é testado com cuidado: sem testes pesados, primeiro um período
tranquilo, e a execução para se chegar tráfego de clientes.

## Weights

A biblioteca de pesos de cada nó: o que está no disco, quais modelos usam e quanto espaço ocupa. Baixe pesos com
antecedência do Hugging Face ou de uma URL e apague os que nenhum modelo usa. Tokens do Hugging Face são guardados
criptografados. A pasta de modelos do ComfyUI também é gerenciada aqui.

## Engines

Os ambientes de motores (imagens de contêiner `engine:version`) e onde estão instalados: instalar num nó, ver a memória
por ambiente e desinstalar os que nenhum modelo usa. Imagens compiladas localmente num nó são copiadas para o outro automaticamente.

## Nodes

- **Add node** dá um código de pareamento de uso único para o segundo Spark (veja [install.md](../../install.md#a-second-node-two-sparks-direct-qsfp-link)).
- **Reconnect** pareia de novo um nó que ficou desligado por mais tempo que a validade do certificado, mantendo sua identidade.
- **Network** muda as configurações de Wi-Fi e IPv4 com reversão automática (veja [install.md](../../install.md#node-network-from-the-dashboard-wi-fi-ipv4)).
- **Manager version** mostra a versão instalada, procura novas versões e atualiza o gerenciador e os agentes com um
  clique, com reversão automática.

## Alerts

Alertas abertos e seu histórico (temperatura, memória, disco, nó perdido), e os **Thresholds** que os disparam. Uma
temperatura de aviso bloqueia novos inícios; uma crítica para os modelos não protegidos.

## Users

Admins criam usuários, definem papéis, redefinem senhas e desativam contas. O último admin ativo não pode ser desativado.

## ComfyUI

O ComfyUI roda como um modelo do motor `comfyui` e tem uma página própria em `https://<nó>:8444/<nome do modelo>/`. Os
agentes o controlam pelo servidor MCP. Veja [comfyui.md](comfyui.md).
