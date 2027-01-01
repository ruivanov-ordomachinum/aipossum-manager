<!-- translated from public/SECURITY.md @ f3ef48f -->
> Traducción del inglés. Si hay diferencias, prevalece el [texto en inglés](../../../SECURITY.md).

# Seguridad

## Informar de una vulnerabilidad

Informa de las vulnerabilidades en privado con el botón «Report a vulnerability» de GitHub (pestaña Security de este
repositorio). No abras una issue pública para ellas.

## Notas de despliegue

- **Los operadores y los admins controlan de hecho el nodo.** Eligen imágenes de contenedores, comandos y montajes, y
  el usuario del agente está en el grupo `docker`, lo que equivale a root. Da esos roles solo a personas a las que
  darías un shell.
- El agente comprueba las órdenes del plano de control según las reglas propias del nodo: carpetas, imágenes y si el
  panel puede actualizar el agente (`policy.json`, consulta [install.md](install.md)). Las claves y las carpetas del
  sistema están siempre cerradas. Los motores se ejecutan sin capacidades de Linux adicionales y con
  `no-new-privileges`, pero en la red del host, así que pueden llegar a servicios en 127.0.0.1. Esto limita el daño de
  un plano de control robado; no es un sandbox. Por defecto el plano de control también puede sustituir al agente, así
  que define `"agent_update": false` si no quieres confiarle eso.
- Por defecto todo escucha solo en 127.0.0.1. `install.sh --lan` abre tres puertos a la red: `:8443` (panel, HTTPS),
  `:8444` (ComfyUI y su servidor MCP, HTTPS) y `:4000` (pasarela de modelos, HTTP simple, así que las claves de los
  clientes se pueden leer en la red). Por la red, es mejor la misma pasarela en `https://<nodo>:8443/gateway/v1`. El
  instalador imprime al final cada dirección que escucha. El gestor está pensado para una red local de confianza: no
  expongas estos puertos a Internet.
- Con un segundo nodo (`--link-addr`), el plano de control escucha también en la dirección del enlace directo: `:18443`
  (mTLS) y `:8080` (HTTP, para el emparejamiento). El código de emparejamiento nunca se envía: ambos lados demuestran
  que lo conocen, y el agente rechaza una respuesta alterada. Las imágenes de motores construidas localmente también se
  copian por este puerto HTTP sin firma, así que usa un cable directo, no una red compartida.
- Detrás de tu propio proxy inverso, define `DGX_TRUSTED_PROXIES` en `cp.local.env`. Si no, las direcciones de clientes
  reenviadas se ignoran.
- Los secretos se generan en el nodo y nunca salen de él: `~/dgx/admin.pw`, `data/gateway/*.env` (clave maestra de la
  pasarela, contraseña de la base de datos), `data/keys/secrets.key` (cifra los tokens de HF), `data/pki/*.key`. Todos
  son 0600. Mantenlos fuera del control de versiones. Las copias de seguridad nocturnas en `data/backups` contienen
  estas claves. Ejecuta `dgx-cp backup-key new` para cifrarlas con una clave que no se guarda en el nodo; hasta entonces
  no están cifradas, así que protege cada copia.
- Cambia la contraseña inicial de admin tras el primer inicio de sesión. Las actualizaciones y los scripts del nodo no
  la necesitan.
- Un token de descarga guardado solo se envía a sus propios hosts (Hugging Face por defecto) y solo por HTTPS.
- HTTPS usa una raíz local `data/pki/web-ca.pem`. Sus NameConstraints solo permiten los nombres del nodo, `localhost` y
  las redes en las que está el nodo (raíces creadas antes de 0.4.3: todas las direcciones privadas y `.local`). Confía
  en esa raíz en tu PC en lugar de desactivar la comprobación de certificados, o usa tu propio certificado
  (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- Los agentes se conectan al plano de control por mTLS con certificados de su propia CA de clúster, así que un nodo se
  puede revocar desde el panel.
- El código que escriben los modelos durante los benchmarks se ejecuta en un sandbox de Docker sin red, con límites de
  CPU y tiempo.
- Una vez al día el gestor pregunta a `api.github.com` el número de la última versión, para avisar a un admin de una
  versión nueva. La petición no lleva datos de la instalación, y nada se descarga ni se instala. Se desactiva en la
  página Nodes o con `DGX_UPDATE_CHECK=0` en `cp.local.env`.
- Una actualización solo empieza cuando un admin pulsa el botón. El gestor instala un paquete solo si su suma de
  comprobación está firmada con la clave de versiones integrada en la versión en marcha (`cp/dgx_cp/relsig.py`) y su
  versión es más nueva. Esa clave no se guarda en GitHub, así que el acceso al repositorio por sí solo no basta para
  publicar una actualización.
- Análisis de dependencias e imágenes: `.github/workflows/security.yml` (pip-audit, govulncheck, npm audit) y
  `scripts/spark/vulncheck.sh` (trivy en el nodo).
