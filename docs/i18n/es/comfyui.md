<!-- translated from docs/comfyui.md @ 7a7a863 -->
> Traducción del inglés. Si hay diferencias, prevalece el [texto en inglés](../../comfyui.md).

# ComfyUI en el gestor

ComfyUI funciona como un motor gestionado (`comfyui`): un contenedor en el nodo que elijas, con una reserva de memoria,
que se inicia y detiene desde la página Models. La carpeta de modelos de ComfyUI se gestiona en la página Weights.

## Acceso

El gestor sirve ComfyUI en su propio puerto HTTPS (por defecto `8444` en la dirección HTTPS del panel;
`DGX_COMFY_LISTEN=host:port` en `cp.local.env` lo cambia y `off` lo desactiva). El certificado es el del panel.

- Navegador: `https://<host>:8444/<nombre del modelo>/`. Se inicia sesión igual que en el panel (operators y admins).
- Agentes y scripts: crea una clave de agente en la tarjeta del modelo ComfyUI y envía `Authorization: Bearer dgxk_…`.
  - La clave solo llega a la API por lotes: `prompt`, `queue`, `history`, `view`, `upload/image`, `object_info`,
    `interrupt`, `free` y `ws`, en `https://<host>:8444/<nombre del modelo>/api/…`.
  - Las páginas, los ajustes y el Manager de ComfyUI no son accesibles con una clave.

## Servidor MCP para agentes

`https://<host>:8444/mcp` habla MCP sobre Streamable HTTP (respuestas JSON, sin SSE) y usa la misma clave de agente.

```sh
claude mcp add --transport http comfyui https://<host>:8444/mcp --header "Authorization: Bearer $COMFY_KEY"
```

Los clientes de Node.js deben confiar en la raíz del panel: `NODE_EXTRA_CA_CERTS=web-ca.pem`.

Los flujos de trabajo vienen del propio ComfyUI:

1. Guarda el flujo de trabajo en la interfaz de ComfyUI.
2. Ejecuta ese mismo flujo allí una vez y deja que termine con éxito.

Su grafo de API de esa ejecución se convierte en plantilla. La plantilla se fija en `user/<user>/dgx-templates/`, así
que sobrevive a un reinicio de ComfyUI. Una ejecución correcta más reciente en la interfaz la sustituye; las plantillas
fijadas con `pin_run` se quedan como están.

Las ejecuciones se asocian a los flujos guardados por el propio grafo, porque las plantillas integradas de ComfyUI a
menudo comparten el mismo id de flujo. También funciona ejecutar una plantilla y luego guardarla sin cambios. Si
modificaste mucho un flujo sin guardarlo, guárdalo y vuelve a ejecutarlo, o usa `pin_run`.

Los nodos que llaman a API de pago de comfy.org (OpenAI y otras) usan el inicio de sesión de comfy.org de la sesión del
navegador, así que no funcionan en ejecuciones de agentes.

| Herramienta | Qué hace |
|---|---|
| `list_workflows` | Lista los flujos guardados y las plantillas fijadas. Cuando `runnable` es false, `reason_text` dice por qué (`not_run`, `run_failed`). `unsaved_runs` lista grafos que se ejecutaron pero nunca se guardaron. |
| `recent_runs` | Lista las ejecuciones recientes desde la interfaz y desde agentes: estado, error de nodo, qué flujo, archivos de salida. |
| `describe_workflow` | Lista las entradas que se pueden cambiar, con claves `<id del nodo>.<entrada>` o `<título del nodo>.<entrada>`, y sus valores actuales. |
| `run_workflow` | Pone ejecuciones en cola. Acepta `params` o `batch` (una lista de objetos params), más `count`. Si pone en cola más de una, las semillas se aleatorizan salvo que `randomize_seed` sea false. |
| `get_results` | Devuelve el estado de cada ejecución y sus archivos de salida como URL del proxy, que se descargan con la misma clave. `wait_s` espera a que terminen; `inline_images` devuelve hasta 8 imágenes en la respuesta. |
| `upload_image` | Sube una imagen de entrada para `LoadImage`. |
| `queue_status` | Muestra la cola en curso y pendiente y la VRAM libre. |
| `pin_run` | Fija una ejecución correcta concreta como plantilla con nombre, incluida la ejecución de un flujo no guardado. |

Todas las herramientas aceptan un `instance` opcional (el nombre del modelo ComfyUI). Solo hace falta si hay más de un ComfyUI en marcha.
