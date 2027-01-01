<!-- translated from docs/install.md @ f3ef48f -->
> Traducción del inglés. Si hay diferencias, prevalece el [texto en inglés](../../install.md).

# Instalar AIPossum Manager en DGX OS

Un solo comando, con o sin acceso a Internet. Son dos pasos: construir un paquete donde tengas Internet y luego
instalarlo en el nodo.

## 1. El paquete (`scripts/release.sh`)

En una máquina arm64 con Docker e Internet (el propio Spark sirve, desde la carpeta de fuentes):

```bash
bash scripts/release.sh                                   # código, agente, UI, wheels de Python, imágenes de servicios
bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 # más imágenes de motores, para un nodo sin ninguna red (decenas de GB)
bash scripts/release.sh --no-images                       # sin imágenes: install.sh descarga él mismo las mismas versiones
```

Para cada versión posterior a v0.4.0, GitHub también construye un paquete sin imágenes: Releases → Assets. Junto a él
hay una suma de comprobación (`.sha256`) y la firma del propietario (`.sha256.sig`). En un nodo donde el gestor ya
funciona, comprueba un paquete descargado con `~/dgx/.venv/bin/dgx-cp verify-package <paquete>.tar`. Antes de la
primera instalación, usa OpenSSH:

```bash
P=dgx-spark-manager-<version>-<commit>-arm64.tar
echo 'aipossum-release ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E' > signers
ssh-keygen -Y verify -f signers -I aipossum-release -n aipossum-release -s $P.sha256.sig < $P.sha256 && sha256sum -c $P.sha256
```

El resultado es `dist/dgx-spark-manager-<version>-<commit>-arm64.tar`. Contiene:

| | |
|---|---|
| `agent/dgx-agent` | el binario estático del agente |
| `ui/dist` | el panel construido |
| `wheels/` | el plano de control y todas sus dependencias (cp312, aarch64), para `pip install --no-index` |
| `cp/`, `db/`, `scripts/`, `openapi.yaml` | fuentes del plano de control, migraciones, scripts auxiliares |
| `images/` + `manifest` | `docker save` de las imágenes de servicios: la pasarela (LiteLLM), Postgres 16, Prometheus, el sandbox de benchmarks python:3.12-slim, SearXNG; con `--engine`, también los motores |
| `install.sh`, `SHA256SUMS`, `VERSION` | instalador, sumas de comprobación, versión |

## 2. Instalación (`install.sh`)

Como usuario normal del grupo `docker` (no root):

```bash
tar -xf dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check     # solo comprobaciones, no cambia nada
bash install.sh             # instala en ~/dgx; ejecutarlo otra vez con el mismo paquete o uno más nuevo actualiza
```

**Versiones nuevas.** Una vez al día el gestor pregunta a GitHub el número de la última versión y muestra a los admins
la barra «Version … is available». GitHub solo ve la dirección de la petición; nada se descarga ni se instala por sí
solo. Para desactivarlo: Nodes → «Manager version», o `DGX_UPDATE_CHECK=0` en `cp.local.env`.

**Actualización con un clic** (admins): Nodes → «Manager version» → «Update to …». El gestor descarga el paquete de la
versión, comprueba la firma del propietario y lo instala con el mismo `install.sh`. El panel no está disponible durante
uno o dos minutos; los modelos y la pasarela siguen funcionando. Si la nueva versión necesita reiniciar la pasarela,
pregunta antes. Si la nueva versión no arranca, no está lista o el agente del nodo no se reconecta en tres minutos,
vuelven el programa, los ajustes y el registro anteriores; lo mismo ocurre tras un corte de luz en mitad de una
instalación. En un nodo sin Internet, usa «Update from a file…» con los tres archivos de la página de la versión
(`.tar`, `.sha256`, `.sha256.sig`); si la versión cambia la de Prometheus, carga antes su imagen. El registro de
instalación es `data/updates/install.log`. El botón solo existe en instalaciones hechas desde un paquete
(`install.sh`). Los agentes de otros nodos se actualizan después desde la misma tabla de Nodes.

Comprueba un paquete descargado con su firma (sección 1): `SHA256SUMS` dentro del archivo protege contra daños, no
contra sustituciones.

Comprobaciones: arm64, Docker sin sudo, el runtime de nvidia, python3 ≥ 3.12 con venv, ≥ 10 GB de disco, puertos
libres (plano de control 8080, HTTPS 8443, ComfyUI/MCP 8444, gRPC 18443, pasarela 4000 y su base de datos 15432,
Prometheus 9090/9091), systemd `--user`, linger, las sumas de comprobación del paquete. La carpeta `--dir` debe ser
nueva, estar vacía o ser una instalación anterior; el instalador no cambia nada en una carpeta que pertenece a otra cosa.

Después: `docker load` de las imágenes → código en `~/dgx` → un venv con los wheels del paquete → `cp.env` → el Postgres
propio de la pasarela (`dgx-gateway-db`, 127.0.0.1:15432) y su clave maestra (generada en el nodo,
`data/gateway/*.env`, 0600) → el primer admin (contraseña en `~/dgx/admin.pw`, 0600) → las unidades `dgx-cp` y
`dgx-agent` (systemd `--user`) → emparejamiento del agente → `/readyz` y el nodo en línea. Los secretos nunca se
imprimen. Si la instalación se interrumpe, ejecuta el mismo comando otra vez: cada paso comprueba su propio resultado y
sigue desde donde falló.

**Actualización**: el mismo `install.sh` desde un paquete nuevo. Los servicios se detienen, el registro se copia en
`data/backups/pre-upgrade-*.sqlite` (con el `cp.env` anterior al lado) y se sustituye el código. `data/`, las claves,
el estado del agente, los usuarios, todas las direcciones y puertos y la imagen de la pasarela se conservan, así que los
clientes de la pasarela no notan nada. Los modelos y la pasarela son contenedores; una actualización no los reinicia. No
hace falta la contraseña de admin.

Desde 0.4.3 una actualización desde la consola es tan segura como el botón: primero se aparta la versión anterior, y si
la nueva no arranca, no está lista o su agente no se reconecta, vuelven el programa, los ajustes y el registro
anteriores. Ctrl+C también los trae de vuelta; una sesión SSH cortada no interrumpe la actualización.

**Quién escucha tras la instalación** (el instalador imprime la misma lista):

| Dirección | Qué | Con `--lan` |
|---|---|---|
| `127.0.0.1:8080` | panel y API por HTTP, pasarela a través del plano de control en `/gateway/v1` | sin cambios |
| `127.0.0.1:8443` | panel por HTTPS, también `/gateway/v1` | `0.0.0.0` |
| `127.0.0.1:8444` | ComfyUI y MCP por HTTPS | `0.0.0.0` |
| `127.0.0.1:4000` | pasarela de modelos (LiteLLM), HTTP | `0.0.0.0` |
| `127.0.0.1:18443` | canal de agentes, mTLS | sin cambios |
| `127.0.0.1:15432`, `9090`, `9091`, `18000…` | base de datos de la pasarela, Prometheus, métricas del plano de control, motores de modelos | sin cambios |

Por defecto no se puede llegar a nada desde la red. Desde un PC, usa un túnel:
`ssh -L 8443:127.0.0.1:8443 <usuario>@<nodo>` y abre `https://localhost:8443`. Para abrir el nodo a la red local:
`bash install.sh --lan` (cerrar de nuevo con `--no-lan`); uno a uno: `--https ADDR:PORT|off`, `--comfy ADDR:PORT|off`,
`--gateway-host ADDR`. En `:4000` las claves de los clientes viajan sin cifrar; por la red es más seguro
`https://<nodo>:8443/gateway/v1`. `--link-addr` abre además 8080 y 18443 en la dirección del enlace directo.

**Tus propios ajustes del plano de control** van en `~/dgx/cp.local.env` (líneas `KEY=value`, luego
`systemctl --user restart dgx-cp`). Prevalecen sobre `cp.env`, y las actualizaciones nunca tocan este archivo; las
líneas añadidas antes a `cp.env` se mueven allí automáticamente. Ejemplos: `DGX_LOG_FORMAT=text` para un registro de
texto en vez de JSON (`journalctl --user -u dgx-cp`); `DGX_TRUSTED_PROXIES=10.0.0.5` para la dirección de tu propio
proxy inverso, la única fuente de la que el plano de control acepta `X-Forwarded-For` y `X-Forwarded-Proto`. El proxy
debe pasar el `Host` original, porque `Origin` se comprueba contra él.

**Una vez, con sudo:** `sudo loginctl enable-linger $USER` (los servicios arrancan al iniciar sin sesión); si falta
venv, `sudo apt install python3-venv`; si Docker necesita sudo, `sudo usermod -aG docker $USER`. El usuario debe estar
en el grupo docker **antes** de que arranque `user@UID` (el gestor de systemd `--user`); si no, tu shell puede usar
Docker pero el agente no («permission denied … docker.sock» al instalar un entorno). install.sh lo comprueba y pide
`sudo reboot` (o `sudo systemctl restart user@$(id -u)`). En un nodo aislado no se pueden instalar entornos con origen
pull (por ejemplo `llama.cpp:cuda13` desde ghcr.io); usa imágenes del paquete o del kit
(`docker images | grep dgx-kit`, origen build).

**Opciones:** `--dir`, `--cp-port`, `--grpc-port`, `--gateway-port 0` (sin pasarela), `--no-prometheus`,
`--node-name`, `--suffix` (nombres de unidades y etiqueta de contenedores del agente propios, para una segunda
instalación junto a la primera), las direcciones de arriba.

**Desinstalar:** `bash install.sh --uninstall` detiene y elimina todo lo que pertenece a esta instalación: unidades, la
pasarela, su base de datos, Prometheus, el servicio de búsqueda del chat y los contenedores de modelos (`--keep-models`
los conserva). La carpeta de datos y los volúmenes de Docker se quedan, y su lista se imprime al final; volver a ejecutar
`install.sh` continúa con ellos. `--uninstall --purge` borra también los datos (registro, claves, copias, volúmenes)
tras una confirmación (sin terminal, `--yes`). Los pesos de los modelos y las imágenes de Docker nunca se borran.

### Una instalación de prueba junto a un sistema en marcha

Una segunda instalación en el mismo Spark no molesta a la que funciona: su propia carpeta, puertos, unidades y
etiquetas de contenedores del agente (`DGX_AGENT_SCOPE`). La pasarela y Prometheus son uno por nodo, así que se
desactivan:

```bash
bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
  --suffix -test --node-name spark-test
bash install.sh --uninstall --purge --dir ~/dgx-test --suffix -test
```

<a id="a-second-node-two-sparks-direct-qsfp-link"></a>

## Un segundo nodo (dos Spark, enlace QSFP directo)

Hasta dos Spark unidos con un cable QSFP. El plano de control, la pasarela y Prometheus solo corren en el primer nodo;
el segundo solo ejecuta el agente. El agente del segundo nodo y sus motores trabajan por el enlace directo: el gRPC
(mTLS) y el emparejamiento del agente van a la dirección de enlace del primer nodo, y los motores escuchan en la
dirección de enlace del segundo (`DGX_AGENT_BIND`), donde los alcanzan la pasarela, Prometheus, el chat y el benchmark.
No se abre nada nuevo en la red local.

1. **Direcciones del enlace** (sudo, una vez; sobreviven a los reinicios). La interfaz es el puerto ConnectX con el
   cable (`ip -br link`, por ejemplo `enp1s0f0np0`):

   ```
   # primer nodo
   sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name dgx-link ipv4.method manual \
     ipv4.addresses 10.10.10.1/30 ipv6.method link-local 802-3-ethernet.mtu 9000
   sudo nmcli con up dgx-link
   # segundo nodo: lo mismo con 10.10.10.2/30
   ```
   Comprueba con `ping -c 3 10.10.10.2` desde el primer nodo.

2. **El primer nodo acepta al segundo:** `bash install.sh --link-addr 10.10.10.1` (una actualización conserva los
   datos). El plano de control empieza a escuchar en `10.10.10.1:18443` (gRPC) y `10.10.10.1:8080` (la API para el
   emparejamiento); la pasarela y los modelos no se reinician.

3. **Código de emparejamiento:** en el panel del primer nodo → Nodes → «Add node», nombre `spark-2`. El código es de un
   solo uso y vale 15 minutos. El código en sí nunca cruza la red: ambos nodos lo usan para demostrar quiénes son, así
   que nadie en el enlace puede colar su propia clave o certificado. Para ello ambos lados deben ser 0.4.3 o más nuevos.

4. **El segundo nodo:** desde el paquete (o con el binario del agente del primer nodo, `--agent-bin`):
   `bash install.sh --join 10.10.10.1 --code <código>`. La dirección para los motores se detecta automáticamente
   (`ip route get`); si no, `--bind 10.10.10.2`. Si el segundo nodo ya ejecuta un sistema independiente, ejecuta allí
   primero `bash install.sh --uninstall`.

   Después el agente se actualiza sin consola: en cuanto el primer nodo está actualizado, la página Nodes muestra
   «Update to …» para el segundo. Los modelos siguen funcionando; si la nueva versión no se reconecta en un minuto, el
   agente vuelve solo a la anterior.

5. **Imágenes y pesos:** el segundo nodo necesita los suyos. Las imágenes de motores se instalan como siempre (Engines →
   instalar en el nodo); las imágenes construidas localmente se copian automáticamente desde el primer nodo. Pesos de
   modelos locales: `rsync` a la misma ruta; los pesos de Hugging Face los descarga el agente.

## El panel en la red local (HTTPS)

Una instalación nueva sirve HTTPS solo en `127.0.0.1:8443`; para la red local usa `bash install.sh --lan` o
`--https 0.0.0.0:8443`. Una actualización no cambia la dirección ni activa HTTPS por sí sola.

- HTTP en `127.0.0.1:8080` se queda (túneles, scripts, el agente del nodo de control); HTTPS es el mismo plano de
  control en el mismo proceso.
- El certificado del nodo `data/pki/web.pem` (hoja + raíz, público) con la clave `data/pki/web.key` (0600) lo firma la
  raíz local del panel `data/pki/web-ca.pem` (clave `web-ca.key`, 0600, no la copies nunca). No es la CA del clúster.
  La raíz está limitada por NameConstraints a los nombres de este nodo, localhost y las redes en las que está el nodo,
  así que ni siquiera su clave puede falsificar el sitio de otro. Las raíces creadas antes de 0.4.3 cubren además todas
  las direcciones privadas y `.local`; se quedan como están. El SAN de la hoja contiene el nombre de host,
  nombredehost.local, localhost y las direcciones IPv4 de las interfaces físicas; añade nombres con
  `DGX_CP_TLS_NAMES=a,b` en `cp.local.env`. La hoja se vuelve a emitir cuando el plano de control arranca a menos de
  30 días de su caducidad o ve una dirección nueva (DHCP de Wi-Fi, el enlace QSFP). Mientras el nodo siga en las mismas
  redes, no hay que hacer nada en el PC: la confianza en la raíz (10 años) se mantiene.
- Si te mudas a otra red o quieres restringir una raíz antigua: borra `data/pki/web-ca.key` y `data/pki/web-ca.pem`,
  ejecuta `systemctl --user restart dgx-cp` e importa el nuevo `web-ca.pem` en el PC. El registro nombra las
  direcciones que la raíz actual no cubre.
- **Tu propio certificado.** En `cp.local.env` define `DGX_CP_TLS_CERT=/path/fullchain.pem` y
  `DGX_CP_TLS_KEY=/path/key.pem` (sin frase de paso, legibles por el usuario de la instalación) y luego
  `systemctl --user restart dgx-cp`. El panel y ComfyUI lo usan, y no se crea ninguna raíz local. Reinicia de nuevo tras
  cada renovación. Si los archivos no se pueden leer, HTTPS queda desactivado y el registro dice por qué;
  `http://127.0.0.1:8080` sigue funcionando por un túnel.
- Confianza en un PC con Windows, para la raíz, una vez (no hacen falta permisos de administrador; Chrome y Edge la
  usan, Firefox tiene su propia lista):
  ```powershell
  scp <user>@<node>:dgx/data/pki/web-ca.pem spark-web-ca.pem
  Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
  ```
  Compara la huella durante la importación con `openssl x509 -noout -fingerprint -sha256 -in ~/dgx/data/pki/web-ca.pem`
  en el nodo.
- En HTTPS la cookie de sesión siempre es `Secure`. Una dirección adicional no disponible (cable del enlace, cambio de
  DHCP) no impide que arranque el plano de control; se omite con un aviso en el registro.

<a id="node-network-from-the-dashboard-wi-fi-ipv4"></a>

## Red del nodo desde el panel (Wi-Fi, IPv4)

Nodes → «Network» (solo admins, nodo en línea): interfaces Ethernet y Wi-Fi, conexión a una Wi-Fi (búsqueda de redes,
SSID, contraseña), IPv4 por DHCP o dirección estática, puerta de enlace y DNS. Funciona mediante NetworkManager en el
nodo.

- Opcional. Una regla de polkit da al agente el derecho a cambiar la red, una vez por nodo (necesita sudo):
  `bash ~/dgx/scripts/network-admin.sh on` (usa tu carpeta de instalación, por ejemplo `~/dgx`) (`off` la quita,
  `status` la comprueba). Sin ella la página es de solo lectura. Se permiten cuatro acciones de NetworkManager
  (`network-admin.sh rule` muestra la regla). Antes de 0.4.2 se permitían todas las acciones; ejecuta `on` otra vez para
  restringir una regla antigua.
- Cada cambio se ejecuta bajo un punto de control de NetworkManager: si no pulsas «Keep» en 90 segundos, el nodo
  restaura solo los ajustes anteriores. Una dirección o contraseña incorrecta no deja al nodo aislado para siempre.
- El enlace QSFP directo (`dgx-link`) nunca se cambia. La interfaz por la que el agente llega al plano de control, o por
  la que está conectado tu navegador, solo cambia con una casilla explícita.
- La contraseña de la Wi-Fi viaja al nodo en la memoria del plano de control y nunca se escribe en el registro, los
  logs ni los argumentos de procesos; en el nodo solo se guarda en el perfil de NetworkManager (0600).
- En un evento: conecta el Spark a la Wi-Fi del recinto con «Network» → «Wi-Fi network…» → elige la red → contraseña →
  «Connect», y luego «Keep» cuando el panel se abra en la nueva dirección. Una red a la que el nodo ya se conectó (existe
  un perfil de NetworkManager) no necesita contraseña: se usa la guardada; una contraseña nueva la sustituye en el mismo
  perfil, sin duplicados.

## Sin conexión (aislado)

Un paquete construido con `--engine …` lo contiene todo: wheels de Python, el binario del agente, la UI, imágenes de
servicios y de motores. Los pesos de los modelos son `source_kind=local` (una carpeta en el nodo) o se descargan antes
en la página Weights. Los conjuntos de datos de los benchmarks de calidad se guardan en caché en `data/bench/datasets`
en la primera ejecución en un nodo con Internet; puedes llevar esa carpeta a un nodo sin conexión junto con el paquete.

### Un kit para un evento: paquete + modelos listos (`scripts/kit.py`)

En casa, en un nodo con modelos que funcionan (un disco externo de ~150 GB):

```bash
python3 scripts/kit.py export --out /media/$USER/SSD/dgx-kit --models model-a,model-b
```

El kit contiene `manifest.json` (definiciones de modelos con borradores y ajustes de decodificación especulativa,
entornos de motores, nombres en la pasarela), `files/` (pesos, todos los fragmentos GGUF, borradores, montajes, cachés
JIT de vLLM calientes; sin ellas el primer arranque pasa unos 20 minutos compilando), un paquete de `release.sh` con
las imágenes de motores de los modelos y `kit.py`. Los pesos de Hugging Face y de URL pasan a ser locales, así que sin
conexión no se descarga nada. Exportar de nuevo solo copia lo que cambió.

En un nodo limpio sin Internet:

```bash
tar -xf /media/$USER/SSD/dgx-kit/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh --lan
python3 /media/$USER/SSD/dgx-kit/kit.py import --start --client-key client
```

import comprueba los tamaños (`kit.py verify`) y solo escribe en carpetas de modelos (`mount_allowed_roots`) y cachés
JIT; una ruta fuera de ellas en el manifiesto detiene la importación antes del primer archivo. Los archivos van a las
mismas rutas (para otro usuario, la carpeta personal en rutas y ajustes se sustituye por la suya). La importación
registra los entornos a partir de las imágenes cargadas (sin pull), crea los modelos (vLLM con `HF_HUB_OFFLINE=1`), los
publica en la pasarela con sus nombres anteriores, los arranca uno a uno y crea una clave de pasarela en
`~/dgx/client.key` (0600) para tu aplicación cliente. La dirección de la pasarela es la IP del nodo en la red del evento,
puerto 4000 (instala con `--lan`: sin él la pasarela solo escucha en 127.0.0.1).

**Un nodo del clúster pasa a ser independiente (a mano, hasta que haya un modo en el panel).** Los pesos ya están en el
nodo, así que no hay que copiar nada: en el primer nodo ejecuta
`kit.py export --out ~/kit-spark2 --models <los modelos del nodo> --manifest-only`, copia la carpeta al nodo
(`scp -r`) y allí ejecuta `bash install.sh --uninstall` (el agente del clúster), una instalación completa desde el
paquete (`install.sh`) y `kit.py import --kit ~/kit-spark2 --start`. Los archivos que ya están en el nodo con el tamaño
correcto no se copian. De vuelta al clúster: `install.sh --uninstall` y luego
`install.sh --join 10.10.10.1 --code <código>`.

<a id="backups"></a>

## Copias de seguridad

Cada noche el plano de control escribe `data/backups/dgx-backup-<hora>.tar.gz` (se guardan 14): el registro, las
claves, la CA del clúster, los secretos de la pasarela y su base de datos. Quien tiene ese archivo tiene las claves, así
que cifra las copias antes de llevarlas a cualquier sitio:

```bash
cd ~/dgx && export DGX_DATA_DIR=~/dgx/data
.venv/bin/dgx-cp backup-key new      # imprime la clave secreta una vez: guárdala en tu gestor de contraseñas
.venv/bin/dgx-cp backup-key show     # si el cifrado está activo y con qué clave pública
```

Desde entonces las copias son `….tar.gz.age`, y las ya hechas se cifran enseguida. La clave secreta no se guarda en el
nodo, y sin ella las copias no se pueden abrir. Si ya tienes una clave [age](https://age-encryption.org), usa
`backup-key set age1…`; `backup-key off` desactiva el cifrado para las copias nuevas. Las copias hechas antes de las
actualizaciones (`pre-upgrade-*.sqlite`) se quedan en el nodo sin cifrar: la reversión las necesita.

Restaurar (el estado actual se aparta, no se borra):

```bash
cd ~/dgx && export DGX_STAGE_DIR=~/dgx
bash scripts/spark/restore.sh                                                     # lista
bash scripts/spark/restore.sh --check --key key.txt data/backups/<archivo>.age    # solo comprobar
bash scripts/spark/restore.sh --key key.txt data/backups/<archivo>.age            # sin --key pide la clave
```

## Lo que permite el agente (`policy.json`)

El agente comprueba por sí mismo las órdenes del plano de control. Sin ajustes, solo monta, descarga y borra en la
carpeta personal del usuario de la instalación, `/mnt`, `/media`, `/srv` y `/data`. La carpeta del propio gestor y los
archivos ocultos de la carpeta personal (`.ssh`, `.config`; `.cache` está permitido) están siempre cerrados, también a
través de enlaces simbólicos.

Si tus pesos están en otro sitio, o quieres reglas más estrictas, crea `policy.json` en la carpeta de estado del agente
en ese nodo (`~/dgx/agent-state/policy.json`). Se aplica desde la orden siguiente, y el panel no puede cambiarlo:

```json
{
  "roots": ["/home/me/models", "/home/me/.cache", "/opt/models"],
  "images": ["dgx-kit/", "vllm/vllm-openai"],
  "agent_update": false
}
```

- `roots` sustituye la lista de carpetas por defecto.
- `images` limita qué imágenes pueden ejecutarse: un prefijo que termina en `/`, o un nombre completo sin etiqueta.
  Vacío significa cualquiera.
- `agent_update: false` prohíbe actualizar este agente desde el panel.
- `relaxed_containers: true` arranca los motores como antes de 0.4.3. Por defecto se ejecutan sin los privilegios
  adicionales de Docker (`--cap-drop ALL`, `no-new-privileges`) y con su propia memoria compartida en lugar de la del
  host. Úsalo solo si una imagen de motor no funciona así.

Una errata en el archivo hace que el agente rechace órdenes e indique el error, en lugar de abrir el nodo.

## Podman

Podman sin root con GPU en DGX OS no se ha probado en hardware; es candidato para una versión posterior. Por ahora se
usa Docker.
