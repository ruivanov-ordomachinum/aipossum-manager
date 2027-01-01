<!-- translated from public/README.md @ f1cd1c3 -->
> Traducción del inglés. Si hay diferencias, prevalece el [texto en inglés](../../../README.md).

# AIPossum Manager para NVIDIA DGX Spark

Un plano de control autoalojado para ejecutar LLM y ComfyUI en una o dos máquinas NVIDIA DGX Spark (GB10). Incluye un
panel web, gestión del ciclo de vida de los modelos, motores vLLM y llama.cpp aislados en contenedores y una pasarela
LiteLLM compatible con OpenAI con claves de API. También trae telemetría, alertas y un conjunto de benchmarks.

> Proyecto comunitario independiente. No está afiliado a NVIDIA ni cuenta con su respaldo o soporte. «NVIDIA» y
> «DGX Spark» son marcas comerciales de NVIDIA Corporation.

**[Prueba la demo](https://ruivanov-ordomachinum.github.io/aipossum-manager/)**: el panel real en tu navegador, con datos inventados de dos Spark. No hay nada que instalar.

## Funciones

- **Panel (10 idiomas, claro/oscuro):** nodos, gráficos de GPU/CPU/memoria/temperatura, rendimiento por modelo, alertas.
- **Modelos:** a partir de pesos locales o de Hugging Face. Iniciar, detener, reiniciar, comprobaciones de salud,
  comprobación de memoria antes del arranque, traslado automático si se pierde un nodo, réplicas en dos nodos, modelos protegidos.
- **Motores:** vLLM y llama.cpp como imágenes de contenedor compiladas para GB10 (`docker/`), además de decodificación
  especulativa (drafts DFlash/DSpark/EAGLE). El script `scripts/spark/vllm-update.py` añade una versión o una nightly de vLLM con un solo comando.
- **ComfyUI:** generación de imágenes y vídeo junto a tus LLM, tras el mismo inicio de sesión, con un servidor MCP para agentes de IA. [Más abajo](#comfyui).
- **Biblioteca de pesos:** inventario, descarga y borrado de pesos por nodo; los tokens de Hugging Face se guardan cifrados.
- **Pasarela:** LiteLLM en `:4000/v1` con su propio Postgres, claves virtuales (crear, rotar, restringir), rutas con
  respaldo y registro de peticiones.
- **Chat y benchmark:** chat de prueba (directo o a través de la pasarela, con búsqueda web opcional mediante tu propio
  SearXNG), benchmarks de velocidad, «aguja en un pajar», pruebas de código en un entorno aislado, GSM8K, MMLU-Pro e IFEval.
- **Operación:** política térmica, copias de seguridad nocturnas (cifradas si quieres), un kit sin conexión para
  instalaciones sin red (`scripts/kit.py`), actualización del gestor y de los agentes desde versiones firmadas, desde el
  panel o la consola (una versión defectuosa se revierte), ajustes de red de los nodos (Wi-Fi/IPv4 con reversión
  automática), HTTPS en la red local con una CA local limitada por nombres.

## ComfyUI

La generación de imágenes y vídeo funciona bajo el mismo gestor que tus LLM:

- **Se inicia y se detiene como un modelo**, en el nodo que elijas. Tú indicas cuánta memoria reservarle, y el gestor la cuenta
  junto con la de los LLM antes de cada arranque.
- **Se abre tras el inicio de sesión del panel** en `https://<nodo>:8444/<nombre del modelo>/`, para operadores y administradores.
- **Los archivos de modelos** están en la página Weights: ordenados por categoría y descargados de Hugging Face, Civitai o un
  enlace. La página también muestra qué modelos les faltan a tus workflows guardados.
- **Los agentes de IA** usan el servidor MCP integrado en `https://<nodo>:8444/mcp`: ejecutan tus workflows guardados con nuevos
  prompts y ajustes, ponen series en cola y recogen los resultados. Una clave de agente solo da acceso a la generación, no a
  las páginas de ComfyUI.

Para configurarlo, ejecuta `bash scripts/spark/build-comfyui.sh` en el nodo (unos 10 minutos) y añade la imagen en la página Engines.
Después indica la carpeta de modelos en la página Weights y crea un modelo con el motor `comfyui`. ComfyUI-Manager no está
incluido, así que los nodos personalizados necesitan tu propia imagen. Detalles: [comfyui.md](comfyui.md).

## Requisitos

- NVIDIA DGX Spark u otro sistema GB10 con DGX OS (Ubuntu 24.04, arm64), controlador de NVIDIA y Docker.
  `nvidia-smi` debe funcionar.
- Python ≥ 3.12 con venv, servicios de usuario de systemd (`loginctl enable-linger`), ≥ 10 GB libres más espacio para
  modelos e imágenes de motores.
- Hasta dos nodos; un segundo Spark se conecta por un enlace QSFP directo.

## Inicio rápido

En una máquina arm64 con Docker y acceso a Internet (el propio Spark sirve):

```bash
bash scripts/release.sh             # genera dist/dgx-spark-manager-<versión>-<commit>-arm64.tar
tar -xf dist/dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check             # solo comprobaciones, no cambia nada
bash install.sh                     # instala en ~/dgx como servicios systemd --user, accesible solo desde esta máquina
bash install.sh --lan               # lo mismo, abierto a la red local: panel :8443, ComfyUI :8444, pasarela :4000
```

Las versiones posteriores a v0.4.0 también ofrecen en Assets un paquete listo sin imágenes, para nodos con acceso a Internet.

La primera contraseña de administrador está en `~/dgx/admin.pw` (0600). El panel se sirve en `https://localhost:8443`
y la pasarela en `http://localhost:4000/v1`; con `--lan`, sustituye `localhost` por la dirección del nodo. Sin esa
opción, usa un túnel: `ssh -L 8443:127.0.0.1:8443 <usuario>@<nodo>`. Para actualizar se usa el mismo script; una actualización fallida se revierte. Tus
propios ajustes van en `~/dgx/cp.local.env`.

Las imágenes de los motores no se publican. Compílalas en el nodo, desde `docker/` o con
`vllm-update.py`, `build-llamacpp.sh` y `build-comfyui.sh` de `scripts/spark/`, y añádelas en la página Engines.

La guía completa está en [install.md](install.md): actualizaciones, un segundo nodo, confianza
HTTPS en Windows e instalación sin red.

Los nombres internos (servicios `dgx-cp` y `dgx-agent`, `~/dgx`, imágenes `dgx-kit/*`) son anteriores al nombre
AIPossum y se mantienen por compatibilidad con las instalaciones existentes.

## Estructura del repositorio

| Ruta | Contenido |
|---|---|
| `cp/` | Plano de control (Python, FastAPI): API REST, planificador, gestión de la pasarela |
| `agent/` | Agente de nodo (Go): telemetría, contenedores, pesos; gRPC con mTLS hacia el plano de control |
| `ui/` | Panel (React + Vite) |
| `db/migrations/` | Esquema del registro SQLite |
| `docker/` | Imágenes de motores para GB10 |
| `scripts/` | Publicación, instalación, kit sin conexión, scripts de nodo (`scripts/spark/`) |
| `openapi.yaml`, `proto/` | Contratos REST y gRPC |

Cómo encajan las piezas: [arquitectura](architecture.md). Recorrido por las páginas: [guía del panel](user-guide.md).
Toda la documentación: [`docs/`](../../README.md). Los documentos de diseño originales y las maquetas de la interfaz se
guardan en ruso en [`docs/design/`](../../design/).

## Desarrollo

```bash
cd cp && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
cd agent && go test ./...
cd ui && npm ci && npm run build
bash scripts/gate0.sh               # comprobaciones de coherencia de los contratos
```

## Seguridad

Lee [SECURITY.md](SECURITY.md) antes de exponer un nodo a una red que no controlas.

## Agradecimientos

Saludos y respeto a [q-a-z](https://github.com/q-a-z), autor de **[DGX-kit](https://github.com/q-a-z/dgx-kit)**. Es el
proyecto que inspiró este: primero hicimos funcionar nuestro Spark con él, y nos mostró lo bueno que puede ser un panel
autoalojado para esta máquina. Las ideas de poner todos los modelos detrás de una única dirección LiteLLM compatible
con OpenAI y de probar los modelos directamente desde el panel vienen de allí. Échale un vistazo, ¡y gracias!

AIPossum Manager es un proyecto aparte. Informa de sus errores aquí, no en DGX-kit.

## Licencia

[Apache License 2.0](../../../LICENSE).
