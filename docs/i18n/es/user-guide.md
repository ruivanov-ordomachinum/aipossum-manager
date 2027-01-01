<!-- translated from docs/user-guide.md @ 7a7a863 -->
> Traducción del inglés. Si hay diferencias, prevalece el [texto en inglés](../../user-guide.md).

# Guía del panel

El panel se abre en `https://<nodo>:8443` (o `https://localhost:8443` a través de un túnel). Inicia sesión con la
cuenta que creó el instalador (`admin`, contraseña en `~/dgx/admin.pw`) y cambia la contraseña. El idioma (inglés o
ruso) y el tema (claro, oscuro o el del sistema) se eligen en la barra superior y se guardan por usuario. La interfaz
existe en inglés y en ruso; los nombres de páginas y botones aparecen aquí tal como se ven en la interfaz en inglés.

**Roles.** Los *viewers* lo ven todo salvo los secretos. Los *operators* además inician y detienen modelos, usan el
chat y lanzan benchmarks. Los *admins* además gestionan nodos, motores, claves de la pasarela, usuarios, la red de los
nodos y las actualizaciones.

## Overview

El estado de todo el clúster de un vistazo: salud, memoria, temperatura y carga de cada nodo, modelos activos y el
gráfico **Cluster load** con una línea por nodo (GPU, CPU, memoria, temperatura) o por modelo (tokens por segundo).
Una línea gris discontinua muestra el total del clúster.

## Models

Cada modelo es una tarjeta con su estado, nodo, motor, presupuesto de memoria y gráficos (rendimiento, latencia,
tiempo hasta el primer token, aciertos de caché, aceptación especulativa).

- **Crear** un modelo: elige un entorno de motor, los pesos (carpeta local, archivo o snapshot de Hugging Face, o una
  URL), el presupuesto de memoria, los argumentos del motor y los ajustes de muestreo por defecto. Para la
  decodificación especulativa, añade un modelo draft (local o de Hugging Face); métodos como DFlash y DSpark se
  detectan a partir del draft.
- La lista de preparación muestra lo que aún falta: pesos, entorno, memoria. Antes de un arranque, el gestor comprueba
  que el modelo quepa en la memoria libre del nodo.
- **Start**, **Stop**, **Restart**. Los parámetros se cambian con el modelo detenido.
- **Publish** hace visible el modelo a los clientes de la pasarela con su nombre público. Los modelos publicados están
  protegidos por defecto contra paradas térmicas. Renombrar un modelo publicado reinicia la pasarela unos segundos.
- **Replicas** ejecutan el mismo modelo en el segundo nodo; la pasarela reparte las peticiones entre ellos.
- Si se pierde un nodo, sus modelos se trasladan al otro nodo si caben.
- **Open in chat** en una tarjeta abre el chat de prueba con ese modelo.

## Chat

Un chat de prueba para operators y admins: habla con un modelo directamente o a través de la pasarela, elige el modo de
razonamiento de los modelos que piensan, mira el uso del contexto, reintenta, copia y exporta la conversación en
Markdown. La búsqueda web opcional (🌐) usa tu propio SearXNG en el nodo y necesita un modelo con llamadas a herramientas.

## Requests

El registro de peticiones de la pasarela (modelo, clave, estado, tokens, latencia), más dos secciones para admins:

- **Gateway keys:** crear claves para aplicaciones cliente, limitarlas a ciertos modelos, rotarlas (la clave antigua
  sigue funcionando una hora) y revocarlas.
- **Gateway routes:** un nombre público para varios modelos, con pesos o un orden de respaldo.

## Benchmark

Velocidad (código, prosa, contexto largo, una curva de carga con 1/2/4/8 clientes), aguja en un pajar, pruebas de
código en un entorno aislado sin red y conjuntos de calidad (GSM8K, MMLU-Pro, IFEval). Los resultados quedan en el
historial para comparar. Un modelo protegido que atiende a clientes se prueba con cuidado: sin pruebas pesadas,
primero un periodo tranquilo, y la ejecución se detiene si llega tráfico de clientes.

## Weights

La biblioteca de pesos de cada nodo: qué hay en el disco, qué modelos lo usan y cuánto espacio ocupa. Descarga pesos
por adelantado desde Hugging Face o una URL y borra los que ningún modelo usa. Los tokens de Hugging Face se guardan
cifrados. La carpeta de modelos de ComfyUI también se gestiona aquí.

## Engines

Los entornos de motores (imágenes de contenedor `engine:version`) y dónde están instalados: instalar en un nodo, ver la
memoria por entorno y desinstalar los que ningún modelo necesita. Las imágenes compiladas localmente en un nodo se
copian al otro automáticamente.

## Nodes

- **Add node** da un código de emparejamiento de un solo uso para el segundo Spark (ver [install.md](../../install.md#a-second-node-two-sparks-direct-qsfp-link)).
- **Reconnect** vuelve a emparejar un nodo que estuvo apagado más tiempo que la vigencia de su certificado, conservando su identidad.
- **Network** cambia los ajustes de Wi-Fi e IPv4 con reversión automática (ver [install.md](../../install.md#node-network-from-the-dashboard-wi-fi-ipv4)).
- **Manager version** muestra la versión instalada, busca nuevas versiones y actualiza el gestor y los agentes con un
  clic, con reversión automática.

## Alerts

Alertas abiertas y su historial (temperatura, memoria, disco, nodo perdido), y los **Thresholds** que las disparan. Una
temperatura de aviso bloquea nuevos arranques; una crítica detiene los modelos no protegidos.

## Users

Los admins crean usuarios, asignan roles, restablecen contraseñas y desactivan cuentas. El último admin activo no se
puede desactivar.

## ComfyUI

ComfyUI se ejecuta como un modelo del motor `comfyui` y tiene su propia página en `https://<nodo>:8444/<nombre del modelo>/`.
Los agentes lo controlan mediante el servidor MCP. Consulta [comfyui.md](comfyui.md).
