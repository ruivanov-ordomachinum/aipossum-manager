<!-- translated from docs/architecture.md @ f3ef48f -->
> Traducción del inglés. Si hay diferencias, prevalece el [texto en inglés](../../architecture.md).

# Arquitectura

AIPossum Manager ejecuta LLM y otros servidores de modelos en una o dos máquinas NVIDIA DGX Spark (GB10). Esta página
describe el sistema tal como está construido hoy. Los documentos de diseño originales (especificación v0.3, ADR, plan
por etapas) se conservan en [`design/`](../../design/) como registro histórico.

## Componentes

```mermaid
flowchart LR
  subgraph clients[Clientes]
    B[Navegador]
    A[Aplicaciones con clave de pasarela]
    M[Agentes MCP]
  end
  subgraph n1[Nodo 1: nodo de control]
    CP[Plano de control<br/>dgx-cp]
    AG1[Agente<br/>dgx-agent]
    GW[Pasarela<br/>LiteLLM :4000]
    PG[(Postgres de la pasarela)]
    PR[(Prometheus)]
    E1[Contenedores de motores<br/>vLLM · llama.cpp · ComfyUI]
  end
  subgraph n2[Nodo 2: opcional]
    AG2[Agente<br/>dgx-agent]
    E2[Contenedores de motores]
  end
  B -- HTTPS :8443 --> CP
  M -- HTTPS :8444 /mcp --> CP
  A -- :4000 o :8443/gateway/v1 --> GW
  CP -- proxy /gateway/v1 --> GW
  GW --> PG
  GW --> E1
  GW -- enlace QSFP --> E2
  AG1 -- gRPC mTLS :18443 --> CP
  AG2 -- gRPC mTLS por QSFP --> CP
  AG1 --> E1
  AG2 --> E2
  PR -- scrape --> E1
  PR -- scrape --> E2
  CP -- PromQL --> PR
```

| Componente | Qué es | Dónde se ejecuta |
|---|---|---|
| **Plano de control** (`cp/`, servicio `dgx-cp`) | Python 3.12, FastAPI, un solo proceso. API REST `/api/v1`, el panel, el proxy `/gateway/v1`, el proxy de ComfyUI/MCP, el servidor gRPC de los agentes, el planificador y todas las tareas en segundo plano. | Nodo 1, systemd `--user` |
| **Registro** | SQLite (`data/registry.sqlite`), esquema en `db/migrations/` (se aplican en orden y nunca se editan). Nodos, modelos, motores, pesos, usuarios, claves, alertas, operaciones, ejecuciones de benchmark. | Nodo 1 |
| **Agente** (`agent/`, servicio `dgx-agent`) | Binario estático de Go. Abre un único flujo gRPC con mTLS saliente hacia el plano de control y no tiene puerto de control entrante. Envía telemetría, ejecuta los contenedores de motores con Docker, inventaría y descarga pesos, aplica ajustes de red con NetworkManager y se actualiza a sí mismo. | Cada nodo |
| **Pasarela** (`dgx-gateway`) | Contenedor de LiteLLM, API compatible con OpenAI en `:4000/v1`. Claves virtuales, rutas con respaldo, registro de peticiones. Modelos y claves viven en su propio Postgres (`dgx-gateway-db`), gestionado por el plano de control, así que iniciar o detener un modelo no reinicia la pasarela. | Nodo 1 |
| **Prometheus** (`dgx-prometheus`) | El único almacén de métricas (30 días). Encuentra los motores mediante el descubrimiento de servicios HTTP del plano de control; las reglas de alerta se generan desde el registro. | Nodo 1 |
| **Motores** | Un contenedor por modelo en ejecución, a partir de una imagen por `engine:version` (vLLM, llama.cpp, ComfyUI). Varias versiones de un motor pueden funcionar a la vez. Puertos 18000–18999. | Cualquier nodo |
| **Panel** (`ui/`) | Aplicación de una sola página con React + Vite, servida por el plano de control. Diez idiomas, tema claro/oscuro. | Navegador |
| **Servicios opcionales** | SearXNG para la búsqueda web en el chat de prueba (`127.0.0.1:18888`), un contenedor aislado de Python para las pruebas de código del benchmark (sin red). | Nodo 1 |

## Red y puertos

Tras una instalación predeterminada, todo escucha en `127.0.0.1`. `install.sh --lan` abre el panel, ComfyUI y la
pasarela a la red local.

| Puerto | Servicio | Predeterminado | Con `--lan` |
|---|---|---|---|
| 8080 | Panel y API por HTTP, `/gateway/v1` | 127.0.0.1 | sin cambios |
| 8443 | Panel y API por HTTPS, `/gateway/v1` | 127.0.0.1 | 0.0.0.0 |
| 8444 | ComfyUI y MCP por HTTPS | 127.0.0.1 | 0.0.0.0 |
| 4000 | Pasarela (LiteLLM), HTTP | 127.0.0.1 | 0.0.0.0 |
| 18443 | Canal de los agentes, gRPC con mTLS | 127.0.0.1 | sin cambios |
| 15432, 9090, 9091 | Postgres de la pasarela, Prometheus, métricas del plano de control | 127.0.0.1 | sin cambios |
| 18000–18999 | Contenedores de motores | 127.0.0.1 (nodo 1) o la dirección del enlace (nodo 2) | sin cambios |

Con dos nodos, el segundo Spark se conecta con un cable QSFP directo (por ejemplo `10.10.10.1` ↔ `10.10.10.2`). El
plano de control escucha también en su dirección del enlace para el emparejamiento (`8080`) y el canal de los agentes
(`18443`). Los motores del nodo 2 escuchan en la dirección del enlace del nodo 2; la pasarela, Prometheus, el chat y el
benchmark llegan a ellos por el enlace. No se abre nada nuevo en la red local.

## Modelo de seguridad

- **Usuarios:** cuentas locales (argon2id) con los roles viewer, operator y admin. El panel usa una cookie de sesión
  HttpOnly; los scripts usan JWT de corta duración (`dgx-cp admin-token` en el nodo). Los intentos de inicio de sesión
  están limitados.
- **Agentes:** una CA de clúster dentro del plano de control (`data/pki/`) emite a cada agente un certificado (30 días,
  renovado automáticamente al 80 %). El emparejamiento usa un código de un solo uso de la página Nodes (15 minutos); el
  código nunca cruza la red, ambos lados demuestran que lo conocen. Un nodo revocado se rechaza en cada conexión. Un
  nodo apagado más tiempo que la vigencia de su certificado se vuelve a emparejar con «Reconnect».
- **HTTPS del panel:** una raíz local aparte (`data/pki/web-ca.pem`) limitada por NameConstraints a los nombres del
  nodo, `localhost` y las redes en las que está el nodo. Confía en ella una vez en tu PC; el certificado del nodo se
  vuelve a emitir automáticamente. También puedes usar tu propio certificado (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- **Clientes de la pasarela:** claves virtuales de LiteLLM, creadas y rotadas en la página de la pasarela. En `:4000`
  viajan sin cifrar; en red es mejor `https://<nodo>:8443/gateway/v1`.
- **ComfyUI y MCP:** inicio de sesión del panel en el navegador, o una clave de agente por instancia (`dgxk_…`) que solo
  llega a la API por lotes y a `/mcp`.
- **Secretos en disco:** los tokens de Hugging Face y otros secretos se cifran con AES-GCM (`data/keys/secrets.key`).
- **Reglas del nodo:** el agente comprueba cada orden según las reglas propias del nodo en `policy.json` (carpetas
  permitidas, imágenes, si el panel puede actualizar el agente). Las claves y los archivos del propio gestor están
  siempre cerrados.
- **Copias de seguridad:** cifradas con una clave [age](https://age-encryption.org) cuya parte secreta no se guarda en
  el nodo (`dgx-cp backup-key new`).
- **Versiones:** los paquetes los firma el propietario; el gestor verifica la firma antes de una actualización con un clic.

Lee [SECURITY.md](SECURITY.md) antes de exponer un nodo a una red que no controlas.

## Ciclo de vida de un modelo

1. **Motor.** Un entorno es una imagen de contenedor para `engine:version`. Se descarga, se compila desde `docker/` o se
   copia del nodo 1 al nodo 2 cuando solo el nodo 1 la tiene.
2. **Pesos.** Los pesos de un modelo son locales (una carpeta en el nodo), de Hugging Face (archivo o snapshot, con un
   token cifrado opcional) o de una URL. El agente los descarga en la caché de pesos y comprueba los hashes. Los drafts
   para la decodificación especulativa se descargan igual.
3. **Ubicación.** El planificador elige un nodo que tenga el motor y memoria libre suficiente (la memoria del GB10 es
   unificada; CUDA necesita memoria *libre*, no *disponible*, así que el agente primero saca de la caché de páginas los
   archivos de pesos almacenados en ella). Prefiere el nodo que ya tiene los pesos.
4. **Arranque.** El agente comprueba la orden según el `policy.json` del nodo, inicia el contenedor con los
   argumentos, montajes y cachés JIT generados (sin capacidades de Linux adicionales, con `no-new-privileges`) e
   informa de su estado. El plazo de arranque se amplía mientras el motor sigue compilando kernels.
5. **Servicio.** Un modelo publicado aparece en la pasarela con su nombre público. Las métricas van a Prometheus.
6. **Traslado.** Si un nodo deja de enviar latidos durante 30 segundos, sus modelos pasan a `needs_relocation` y se
   trasladan al otro nodo si caben. Cuando el nodo perdido vuelve, se detienen los contenedores que le quedaban.
7. **Política térmica.** Umbrales por sensor: un aviso bloquea nuevos arranques y una temperatura crítica detiene los
   modelos no protegidos. Los modelos publicados en la pasarela están protegidos por defecto.

## Operación

- **Instalación y actualización:** `scripts/release.sh` construye un paquete sin conexión; `install.sh` lo instala o
  actualiza en `~/dgx` como servicios de usuario de systemd. Una actualización fallida se revierte. Consulta
  [install.md](install.md).
- **Actualizaciones con un clic:** el gestor consulta GitHub una vez al día en busca de una nueva versión. Un admin
  actualiza desde la página Nodes; si la nueva versión no arranca o el agente no se vuelve a conectar, se restauran la
  versión, los ajustes y el registro anteriores. Los agentes de otros nodos se actualizan desde la misma página y se
  revierten solos.
- **Copias de seguridad:** el registro, las claves, la CA del clúster y la base de datos de la pasarela se copian cada
  noche en `data/backups/` (se guardan 14) y se cifran en cuanto hay una clave de copias; `scripts/spark/restore.sh` las
  restaura. Consulta [install.md](install.md#backups).
- **Kit sin conexión:** `scripts/kit.py export|verify|import` copia un paquete, imágenes de motores, pesos y cachés JIT
  ya calientes a un disco externo y los restaura en un nodo sin Internet.
- **Red del nodo:** ajustes de Wi-Fi e IPv4 desde la página Nodes, aplicados bajo un checkpoint de NetworkManager que
  se revierte a los 90 segundos si no se confirma. El enlace QSFP nunca se modifica.
- **Observabilidad:** gráficos de nodos y modelos, alertas (el plano de control consulta Prometheus), registro de
  peticiones de la pasarela, registros JSON con `trace_id` (`journalctl --user -u dgx-cp`).

## Estructura del repositorio

| Ruta | Contenido |
|---|---|
| `cp/` | Plano de control (Python) |
| `agent/` | Agente de nodo (Go) |
| `ui/` | Panel (React + Vite) |
| `db/migrations/` | Esquema del registro |
| `docker/` | Recetas de imágenes de motores para GB10 |
| `scripts/` | `release.sh`, `install.sh`, `kit.py`, scripts de nodo en `scripts/spark/` |
| `openapi.yaml`, `proto/agent.proto` | Contratos REST y gRPC |
| `docs/` | Esta documentación; `docs/design/` guarda los documentos de diseño originales y las maquetas de la interfaz |
