# Novamarket AI Agents

Sistema multi-agente que procesa pedidos de Shopify, los valida y solo entonces
los envía a Dropi. Política central: **Cero Ventas Ficticias**.

## Resumen del proyecto

**Autor:** Brayan Chacón — Técnico en Programación de Software (SENA).
Lo construí para mi propia tienda en línea de pagos contraentrega, donde cada
pedido falso o con dirección inventada cuesta un envío perdido.

**El problema:** en contraentrega, el vendedor paga el flete aunque el cliente
no exista o no reciba. Revisar cada pedido a mano no escala.

**La solución:** cuatro agentes coordinados que, antes de despachar, comprueban
que la dirección exista (Google Maps) y que el cliente confirme por WhatsApp.
Solo si las dos comprobaciones pasan, el pedido llega al proveedor. Si algo
falla o es dudoso, el sistema se detiene y le pregunta a una persona.

| | |
|---|---|
| **Lenguaje** | Python 3.12 |
| **Orquestación** | LangGraph (máquina de estados con pausas y reanudación) |
| **Servidor** | FastAPI + Uvicorn, webhooks firmados de Shopify y WhatsApp |
| **Datos** | SQLite (persistencia de pedidos entre procesos), Pydantic |
| **Integraciones** | Shopify Admin, WhatsApp Cloud, Google Maps Geocoding, Dropi |
| **Pruebas** | 521 pruebas automáticas con pytest, todas en verde |
| **Tamaño** | unas 7.500 líneas de código y 5.200 de pruebas |

**Qué demuestra:**

- Diseño de un flujo con reglas de negocio que no se pueden saltar por error.
- Integración con APIs externas, con reintentos y manejo de caídas.
- Verificación de firmas en webhooks e idempotencia ante mensajes repetidos.
- Pruebas automáticas extensas, incluidas pruebas por mutación.
- Manejo cuidadoso de claves y datos personales: nada sensible en el repositorio.

**Probarlo en un minuto** (no pide claves ni internet, todo corre simulado):

```bash
pip install -r requirements.txt
python main.py        # corre los 8 escenarios de principio a fin
pytest                # corre las 521 pruebas
```

## Instalación

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Fase 1: **todo mockeado** (Shopify, Google Maps, WhatsApp, Dropi). No requiere
ninguna clave de API ni conexión a internet.

## Ejecución

### Demo

Corre los 8 escenarios de principio a fin, simulando al cliente y el paso del
tiempo. Usa una base de datos aparte (`demo.sqlite`), que se borra en cada
corrida.

```bash
python main.py                  # los 8 escenarios y el resumen
python main.py --list           # lista los escenarios simulados
```

### Uso real

Cada comando es un **proceso independiente**. Entre uno y otro no queda nada en
memoria: que el pedido siga vivo lo garantiza el checkpointer.

```bash
python main.py --order NM-1001                  # arranca el pedido y sale
python main.py --pending                        # qué hay esperando y por qué
python main.py --reply +573114567890 "Si"       # entra un WhatsApp → reanuda
python main.py --human <thread_id> "detener"    # responde un escalamiento
python main.py --sweep                          # vence las esperas cumplidas
python main.py --sweep --interval 300           # ...cada 5 min, en bucle
python main.py --sync-retry                     # reintenta escrituras en Shopify
python main.py --reset                          # borra la base de datos
```

### La bandeja del equipo

La pantalla de trabajo diario:

```bash
python main.py --bandeja
python main.py --copiar NM-1001          # deja el mensaje en el portapapeles
```

Separa lo pendiente en dos, y en ese orden:

1. **Requieren tu decisión** — escalamientos: una API caída, un dato que
   falta, una dirección dudosa. Esto es lo que bloquea, va primero.
2. **Esperando respuesta del cliente** — con el teléfono, cuánto falta para
   que venza, y **el mensaje exacto listo para pegar en WhatsApp**.

Sirve para operar **sin la API de WhatsApp**: el sistema filtra las
direcciones falsas —que es donde está el fraude— y una persona envía los
mensajes desde el WhatsApp normal. Al recibir la respuesta:

```bash
python main.py --reply "+573114567890" "Si, confirmo"
```

y el flujo continúa solo hasta Dropi. Con ese modo se puede empezar a operar
hoy, sin esperar la verificación de Meta ni la aprobación de plantillas.

El mensaje **se reconstruye** desde el estado, no se guarda: así la bandeja
siempre muestra lo que enviaría el Concierge hoy, sin una copia que se pueda
desactualizar cuando cambie la plantilla.

### Servidor de webhooks

```bash
python main.py --serve --port 8000
```

| Endpoint | Quién lo llama |
|---|---|
| `POST /webhooks/shopify/orders-create` | Shopify, al crearse un pedido |
| `GET /webhooks/whatsapp` | Meta, una sola vez al registrar el webhook |
| `POST /webhooks/whatsapp` | Meta, con cada mensaje entrante |
| `GET /health` | Tu monitoreo |

Necesita `SHOPIFY_WEBHOOK_SECRET`, `WHATSAPP_APP_SECRET` y
`WHATSAPP_VERIFY_TOKEN` en `.env`. Sin ellos, esos endpoints responden **503**.

El servidor **ya trae el barrido de vencimientos adentro**
(`NOVAMARKET_SWEEP_INTERVAL`, 300s por defecto; 0 lo apaga). Va bajo el mismo
candado que los webhooks, así que no hace falta un cron aparte — y de hecho no
conviene: dos procesos escribiendo el mismo SQLite se pisan. `--sweep` existe
para cuando el servidor no está corriendo.

Puedes cerrar la terminal entre `--order` y `--reply`. Reiniciar el equipo,
incluso. El pedido sigue exactamente donde quedó.

## Qué está conectado al mundo real

`NOVAMARKET_LIVE` es una **lista blanca, vacía por defecto**. Lo que no esté
ahí usa mocks.

```bash
NOVAMARKET_LIVE=              # todo simulado (por defecto)
NOVAMARKET_LIVE=maps          # solo geocodificación real
NOVAMARKET_LIVE=maps,dropi    # ...y órdenes reales en Dropi
```

Cerrado por defecto a propósito: un despliegue mal configurado se queda
simulado, no mandándole WhatsApps a clientes reales. Y las integraciones cuyo
cliente real aún no existe (`whatsapp`, `dropi`, `shopify_write`) **se niegan
en voz alta** si las activas — seguir usando el mock en silencio sería peor,
porque creerías que estás en producción.

`GET /health` y el arranque de `--serve` reportan el estado de cada una, para
poder comprobarlo **antes** de apuntarle una tienda real.

### Calibrar el umbral antes de confiar en él

El umbral de precisión (`ROOFTOP` o `RANGE_INTERPOLATED`) es una decisión de
diseño, no una medición. En Colombia las direcciones se escriben de muchas
formas y Google no siempre devuelve la precisión máxima aunque la casa exista.
Un umbral mal calibrado rechaza ventas buenas, que es tan malo como despachar
falsas.

```bash
python main.py --calibrar direcciones.txt
```

Geocodifica direcciones reales tuyas y reporta qué porcentaje pasaría, con qué
precisión resolvió cada una y por qué se rechazó cada rechazada. Usa
`verification.evaluate_result()`, **exactamente la misma función** que el nodo
del grafo — si midiera otra cosa, no serviría de nada.

Paso a paso completo en [`docs/PRUEBA_CON_TIENDA_REAL.md`](docs/PRUEBA_CON_TIENDA_REAL.md).

## El equipo

| Agente | Nodos del grafo | Responsabilidad |
|---|---|---|
| **Gerente** | `intake`, `human_review`, `halt`, `finish` | Recibe el JSON de Shopify, exige datos completos, habla con el humano y cierra el pedido. No ejecuta tareas de los demás. |
| **Verificación** | `verify_address` | Geocodifica con Google Maps. Decide si la dirección es real **y precisa**. |
| **Concierge** | `concierge_send`, `concierge_await` | Escribe por WhatsApp y exige un "sí" explícito. |
| **Logística** | `push_to_dropi` | Transcribe el pedido a Dropi. Solo se ejecuta si las dos compuertas pasaron. |

## Por qué LangGraph y no CrewAI

El flujo es una máquina de estados con **compuertas duras**, no una conversación
entre agentes. Con delegación jerárquica vía LLM existe el riesgo real de que el
orquestador "razone" que puede saltarse un paso. Aquí el ruteo es
`graph.py:_router()`: código determinista, auditable línea por línea.

Además, `push_to_dropi` reafirma ambas compuertas al entrar y lanza
`GateViolationError` si no se cumplen. Aunque alguien recablee mal el grafo, un
pedido no verificado revienta en vez de despacharse.

## El flujo

```
START → intake ──dato faltante──→ human_review
          │                            ↑ │
          ↓ datos completos            │ │ reanuda
      verify_address ──API caída──→ ───┤ │
          │        └──dirección inválida──→ halt (FIN)
          ↓ real y precisa               │
      concierge_send  ←──reintento──┐    │
          ↓  (envía el WhatsApp)    │    │
      concierge_await ──ambiguo─────┘    │
          │        ├──ambiguo agotado──→ ┤
          │        └──"no" / silencio──→ halt (FIN)
          ↓ "sí" explícito
      push_to_dropi ──API caída────────→ ┘
          ↓
       finish (FIN)
```

## Persistencia y espera asíncrona

Este es el punto que separa una demo de un sistema que funciona.

**El problema.** El cliente contesta en horas, o nunca. Un agente que se queda
bloqueado esperando no sirve: el proceso se reinicia, el servidor se cae, el
deploy pasa. Con estado en RAM, cada reinicio pierde todos los pedidos en vuelo.

**La solución.** `concierge_await` se congela con `interrupt()` de LangGraph.
El estado completo queda en SQLite. El proceso puede morirse. Cuando entra el
webhook de WhatsApp, `Command(resume=texto)` retoma exactamente donde quedó.

### Por qué el Concierge son dos nodos y no uno

Cuando LangGraph reanuda un nodo interrumpido, lo **re-ejecuta desde su primera
línea**. Si el envío del WhatsApp viviera en el mismo nodo que el `interrupt`,
cada reanudación le mandaría el mensaje otra vez al cliente.

```
concierge_send   → efecto secundario (enviar). Se checkpointea y no se repite.
concierge_await  → solo espera y clasifica. Re-ejecutarlo es inofensivo.
```

Está verificado empíricamente y protegido por
`test_no_se_reenvia_el_mensaje_al_reanudar`.

### Dos pausas, dos actores

| Pausa | Payload `kind` | Quién la resuelve |
|---|---|---|
| Esperando al cliente | `ESPERANDO_RESPUESTA_CLIENTE` | El webhook de WhatsApp, o el barrido de vencimientos |
| Esperando al equipo | `DATO_FALTANTE` / `FALLA_DE_API` / `EXCEPCIÓN_LÓGICA` | Una persona |

No se cruzan: un mensaje del cliente **no puede** responder un escalamiento
humano, ni un escalamiento humano caduca solo.

### La ventana de 24 horas

`customer_reply_timeout_hours = 24` no es un número arbitrario: es la ventana de
sesión de la WhatsApp Cloud API. Pasada esa ventana ya no se puede responder con
texto libre, solo con una plantilla aprobada por Meta.

Al vencer, `sweep_timeouts()` reanuda el pedido con el centinela
`TIMEOUT_SENTINEL`. El Concierge lo trata como silencio: reescribe si le quedan
intentos, y si no, detiene el pedido. El silencio nunca es consentimiento.

### Idempotencia

Shopify reintenta sus webhooks. Sin protección, un reintento crearía **una
segunda orden en Dropi** para el mismo pedido. `start_order()` indexa por
`order_id`: un duplicado devuelve el estado existente y no reenvía nada.

### El runtime

`runtime.Orchestrator` es la capa que en producción consumen cuatro entradas:

```python
webhook orders/create de Shopify  →  start_order(raw_order)
webhook de mensajes de WhatsApp   →  deliver_customer_reply(phone, text)
cron cada N minutos               →  sweep_timeouts()
bandeja del equipo                →  pending() / resolve_human(thread, answer)
```

Ninguna bloquea. Cada llamada empuja el grafo hasta la siguiente pausa y
devuelve un `Outcome` que dice qué está esperando y por qué.

## Los webhooks

Tres reglas gobiernan `webhooks.py`:

1. **Falla cerrado.** Sin secreto configurado el endpoint responde 503. Un
   secreto ausente jamás significa "acepta todo": significa "no puedo verificar
   quién me está escribiendo, no proceso nada".
2. **Comparación en tiempo constante.** `hmac.compare_digest`, nunca `==`.
3. **Deduplicación por identificador de evento.** Shopify y Meta reintentan sus
   webhooks sin avisar. Un reintento no vuelve a aplicarse.

### La firma va sobre los bytes crudos

Shopify firma HMAC-SHA256 en base64 (`X-Shopify-Hmac-Sha256`); Meta, en
hexadecimal con prefijo `sha256=` (`X-Hub-Signature-256`). En ambos casos sobre
el **cuerpo tal como llegó**. Si se reserializa desde el JSON parseado,
cualquier diferencia de espacios o de orden de claves cambia la firma y todo se
rechaza. Hay tests con vectores de valor conocido que fijan los dos algoritmos.

### Normalización de teléfonos

Este detalle rompe integraciones en silencio:

```
Shopify   →  "+57 311 456 7890"   o   "3114567890"
WhatsApp  →  "573114567890"        (sin "+", en el campo `from`)
```

Si los formatos no coinciden exactamente, el mensaje entrante no encuentra su
pedido y el cliente queda esperando para siempre. `utils.normalize_phone()` los
lleva a E.164 y se aplica **en la escritura y en la lectura**. Un número de 10
dígitos que empieza por 3 se asume celular colombiano
(`NOVAMARKET_COUNTRY_CODE`); cualquier otro largo se deja como está, porque es
preferible no encontrar el pedido a enrutarlo al cliente equivocado.

### Qué cuenta como respuesta del cliente

| Llega | Se interpreta como |
|---|---|
| `text` | El texto, al clasificador |
| `button` (Quick Reply de plantilla) | El título del botón |
| `interactive.button_reply` / `list_reply` | El título |
| `audio`, `image`, `location`… | Marcador ambiguo → se repregunta |
| `statuses` (entregado / leído) | **Nada.** No es una respuesta |
| Sin `type` | **Nada.** No se puede saber qué es |

Un acuse de entrega no confirma un pedido. Una nota de voz tampoco, pero
tampoco es silencio: el cliente está ahí, así que se repregunta y queda
registrado en la bitácora qué tipo de mensaje llegó.

### Presupuesto de tiempo

Shopify corta a los 5 segundos y cuenta la entrega como fallida. El
procesamiento va síncrono porque con las APIs reales cabe de sobra, y porque así
un fallo devuelve error y Shopify reintenta — que es lo que queremos, ya que
`start_order` es idempotente. Si el volumen crece, el paso siguiente es encolar
el evento y responder 200 de inmediato.

## La red de seguridad

Un webhook se pierde por muchas razones: el servidor caído, el PC apagado, o
Shopify que agota sus reintentos (19 intentos en 48h) y **desactiva el webhook
solo**. Esos pedidos quedan en la tienda sin que nadie los valide.

```bash
python main.py --backfill              # informa qué se escapó
python main.py --backfill --aplicar    # los procesa
```

Compara los pedidos de Shopify contra el registro local y encuentra los que
nunca entraron. Convierte un fallo de infraestructura en un retraso en vez de
en una venta perdida.

### Tres decisiones de diseño

**No aplica nada por defecto.** Procesar un pedido le escribe al cliente por
WhatsApp. Una lista mal filtrada sería un envío masivo, así que primero
informa y tú decides. Hay que añadir `--aplicar` a propósito.

**No rescata pedidos viejos** (`NOVAMARKET_BACKFILL_DIAS`, 7 por defecto). Un
WhatsApp preguntando por una compra de hace dos meses no lo entiende nadie y
parece una estafa.

**Un pedido rescatado no es un pedido privilegiado.** Pasa por las mismas dos
compuertas que uno que entró por webhook. Hay un test que lo vigila.

Ante una fecha ilegible, se revisa igual: descartar en silencio sería perder
una venta.

### Cómo se leen los pedidos

Vía GraphQL de la Admin API, traducidos por `order_from_graphql()` a la misma
forma que tiene el payload de un webhook. Así `normalize_order()` —ya probado
contra pedidos reales— sigue siendo el único sitio que entiende el formato de
Shopify. Se usa GraphQL y no REST porque Shopify tiene REST en modo legado.

Necesita `SHOPIFY_STORE_DOMAIN` y `SHOPIFY_ADMIN_TOKEN`, y `shopify_read` en
`NOVAMARKET_LIVE`. Sin eso lee de los mocks.

## El rastro en Shopify

Cuando un pedido se cierra —despachado o detenido— el sistema lo etiqueta y le
deja una nota en la tienda, para que quien abra el pedido entienda qué pasó sin
consultar a nadie.

| Pedido | Etiquetas | Nota |
|---|---|---|
| Despachado | `novamarket-verificado`, `dropi-1facf926` | Dirección verificada, compra confirmada, id de Dropi |
| Detenido | `novamarket-detenido`, `novamarket-ciudad-no-coincide` | El motivo concreto: *"dice Medellín pero geocodifica en Bogotá"* |

**Cancelar es opt-in.** Etiquetar y anotar es reversible; cancelar no —
dispara reembolsos y reposición de inventario. Por defecto el pedido solo queda
marcado y la cancelación la decide una persona. Se activa con
`NOVAMARKET_CANCELAR_DETENIDOS=true`.

### El rastro es contabilidad, no parte de la decisión

La escritura de vuelta ocurre **fuera del grafo**, en el `Orchestrator`. El
grafo decide; esto anota. La diferencia importa cuando la Admin API falla:

- El pedido **no** se invalida: ya se despachó o ya se detuvo, correctamente.
- **No** se escala a un humano: sería ruido por algo cosmético.
- El fallo se guarda en `sync_failures` y se reintenta con
  `python main.py --sync-retry`, que reescribe **la decisión original**, no la
  que se tomaría hoy.

`GET /health` reporta cuántas escrituras quedan pendientes.

## Reglas de corte

**Agente de Verificación** rechaza cuando:

| Señal de Google | Motivo |
|---|---|
| `ZERO_RESULTS` | La dirección no existe |
| `GEOMETRIC_CENTER` | Es el centro de una vía, no un inmueble |
| `APPROXIMATE` | Es el centroide de un barrio o ciudad |
| País fuera de `allowed_countries` | Fuera de la zona de operación |
| Ciudad ≠ ciudad declarada | Indicador típico de dato falso |
| Más de un resultado | Dirección ambigua → decide un humano |
| `partial_match` | **Ni acepta ni rechaza: decide un humano** (ver abajo) |

### Por qué `partial_match` va a revisión y no a rechazo

Decisión tomada con datos, no por criterio. Se midieron 29 direcciones
colombianas reales contra la API de Google:

- La bandera provocó **9 de los 16 rechazos**
- Y no atrapó **ninguno** de los 5 casos de control que debían fallar — esos
  los rechazó la precisión (`APPROXIMATE` / `GEOMETRIC_CENTER`)
- En Bucaramanga la dispara el complemento (*"Barrio Cabecera"*, *"frente al
  parque"*); en Bogotá apareció también en direcciones sin complemento

Un test pareado —la misma dirección con y sin texto extra— dio resultado
**mixto**: en 2 casos la causa era el complemento, en 2 no. No hay evidencia
suficiente para decidir automáticamente, y la sonda no puede zanjarlo porque
usa números de casa inventados.

Así que no se decide: se escala. Eso **no rompe "Cero Ventas Ficticias"**
—nada se despacha sin que una persona lo apruebe— y cada caso revisado es un
dato para calibrar. Configurable con `NOVAMARKET_PARTIAL_MATCH`
(`revisar` por defecto, `detener`, `aceptar`).

El orden de los chequeos importa: `partial_match` se evalúa **al final**, solo
cuando precisión, país y ciudad ya cuadran. Ponerlo antes ocultaba 2
direcciones que geocodificaban en otra ciudad.

### Un "aprobar" abre una sola compuerta

Cada escalamiento declara qué significa aprobarlo (`approve_action`). Aprobar
una dirección dudosa marca `address_verified` y **no** da por confirmada la
compra: el Concierge sigue teniendo que preguntarle al cliente. Sin eso, un
"aprobar" de dirección despacharía mercancía que nadie confirmó.

**Agente Concierge** clasifica la respuesta con estas reglas, en este orden:

1. Coincidencia por **palabra completa**, nunca por substring — `"No, yo no
   confirmo nada"` contiene "confirmo" y un matcher ingenuo lo aprobaría.
2. Marcas de incertidumbre ("no sé", "tal vez", "déjame ver") → **nunca un sí**.
3. Pedir cambio de dirección **invalida** la confirmación: lo verificado fue la
   dirección anterior.
4. La negación gana sobre la afirmación.
5. El silencio no es consentimiento.
6. Tras `max_confirm_attempts` ambiguo → decide un humano.

Todos los umbrales viven en `src/novamarket/config.py`, en un solo lugar.

## Reintentos: solo lo que se cura solo, y solo en lecturas

Un parpadeo de red no debería despertar a nadie. Pero insistir tampoco es
gratis, así que hay dos criterios.

**Qué se reintenta** (3 intentos, espera 0.5s → 1s → 2s):

| Se reintenta | No se reintenta |
|---|---|
| Timeout, corte de red | HTTP 400, 403 — la petición o la clave están mal |
| HTTP 5xx, 429 | `REQUEST_DENIED`, `INVALID_REQUEST` |
| `OVER_QUERY_LIMIT`, `UNKNOWN_ERROR` | |

Reintentar un 401 solo gasta tiempo: la credencial no va a arreglarse sola.

**Dónde se reintenta:** solo en **lecturas**. La geocodificación sí; crear la
orden en Dropi y enviar el WhatsApp **no**.

El motivo es que son escrituras no idempotentes: si la orden se creó pero la
respuesta se perdió, un reintento despacharía la mercancía **dos veces**; con
WhatsApp, el cliente recibiría el mensaje duplicado y desconfiaría. Ante la
duda, escala — es más barato que un envío doble. (Poder reintentar eso exige
una clave de idempotencia del lado de Dropi: está en la lista de preguntas.)

Cuando se agotan, el escalamiento dice **cuántas veces se intentó**, para que
quien lo revise sepa que no fue un tropiezo aislado.

⚠️ Shopify corta el webhook a los 5 segundos. Con los valores por defecto el
peor caso agrega 1.5s, que cabe. Subir `NOVAMARKET_REINTENTOS` puede hacer que
Shopify dé la entrega por fallida y reintente el webhook completo.

## Human-in-the-Loop

Ante una API caída, un dato faltante o una ambigüedad no resoluble, el agente
llama a `escalate()` y el grafo se detiene. No se asume ni se inventa ningún
valor. El escalamiento sobrevive a los reinicios como cualquier otra pausa.

Cuando el escalamiento pide un dato concreto (el teléfono del cliente, un
`city_id` de Dropi), se usa `DATO_FALTANTE` y no una pregunta sí/no: una
aprobación a ciegas no resolvería nada y el pedido volvería a escalar en bucle.

## Escenarios de prueba

| Pedido | Qué ejercita | Resultado esperado |
|---|---|---|
| NM-1001 | Camino feliz | Enviado a Dropi |
| NM-1002 | "Calle Falsa 123, Springfield" | Detenido: dirección inexistente |
| NM-1003 | Solo el barrio, sin número | Detenido: dirección imprecisa |
| NM-1004 | `"No, yo no confirmo nada"` | Detenido: cliente rechazó |
| NM-1005 | Cliente nunca contesta | Detenido: venció la ventana dos veces |
| NM-1006 | Falta el teléfono | Human-in-the-Loop → Dropi |
| NM-1007 | Google Maps HTTP 500 | Human-in-the-Loop |
| NM-1008 | Dice Medellín, geocodifica en Bogotá | Detenido: ciudad no coincide |

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

231 tests, sin credenciales ni red. Cubren las dos compuertas por separado, la
defensa en profundidad del Agente Logístico, la persistencia entre procesos, la
verificación de firmas de los webhooks, la escritura de vuelta a Shopify y el
grafo completo sobre los 8 escenarios.

Los dos que más importan:

- `test_invariante_cero_ventas_ficticias` recorre **todos** los pedidos sin
  intervención humana y exige que cualquiera que haya llegado a Dropi tenga las
  dos compuertas en `True`. Si mañana alguien agrega un agente o una rama al
  grafo, ese test es el que se cae.
- `test_sobrevive_a_procesos_distintos_del_sistema_operativo` arranca un pedido
  con un proceso y lo termina con otro. Lo único que los conecta es el archivo
  SQLite.

### Verificados por mutación

Un test que pasa no prueba que detecte nada. Se rompió cada garantía a propósito
y se confirmó que la suite falla en los 30 casos:

| Mutación introducida | Tests que fallan |
|---|---|
| Evaluar la afirmación antes que la negación | 10 |
| Buscar por substring en vez de palabra completa | 3 |
| Desactivar el filtro de precisión (`location_type`) | 4 |
| Desactivar el cruce de ciudad | 2 |
| Tratar una API caída como dirección inválida | 1 |
| Quitar la defensa en profundidad de Logística | 2 |
| Inventar un `city_id` cuando la ciudad no existe | 2 |
| Dejar que un pedido detenido siga al siguiente agente | 8 |
| Volver a `MemorySaver` | 4 |
| Enviar el WhatsApp dentro del nodo que espera | 2 |
| Quitar la idempotencia del webhook de Shopify | 2 |
| Vencer las esperas sin mirar el plazo | 1 |
| Enrutar el mensaje entrante al pedido equivocado | 9 |
| Tratar el centinela de vencimiento como respuesta del cliente | 5 |
| Dejar que un escalamiento humano caduque solo | 1 |
| Aceptar cualquier firma de Shopify | 3 |
| Aceptar cualquier firma de Meta | 1 |
| Firmar en hexadecimal en vez de base64 | 12 |
| Fallar abierto cuando no hay secreto configurado | 1 |
| Quitar la deduplicación de eventos repetidos | 2 |
| No normalizar el teléfono entre Shopify y WhatsApp | 6 |
| Tratar como mensaje cualquier cosa que llegue | 2 |
| Ignorar los botones de las plantillas | 2 |
| Cancelar los detenidos sin que nadie lo haya activado | 1 |
| Cancelar también los pedidos aprobados | 1 |
| Dejar que un fallo de Shopify tumbe el pedido | 6 |
| Perder en silencio la escritura que falló | 5 |
| Etiquetar el pedido antes de que haya una decisión | 5 |
| Apagar el barrido de fondo del servidor | 1 |
| No sanear las etiquetas antes de mandarlas a Shopify | 4 |

Tres filas salieron de huecos reales encontrados por este ejercicio:

- La suite original **no** detectaba el cambio a substring. Se agregó
  `test_se_busca_por_palabra_completa`, con frases donde un patrón aparece
  dentro de otra palabra (`"nombre"` contiene `no`, `"necesito"` contiene `si`,
  `"aclaro"` contiene `claro`).
- Tampoco detectaba que un escalamiento humano se marcara como espera de
  cliente, lo que permitiría que un WhatsApp cualquiera decidiera en nombre del
  equipo. Se agregó `test_un_whatsapp_no_puede_responder_un_escalamiento_humano`.
- El test de la nota de voz solo miraba el veredicto, así que no notaba si el
  sistema dejaba de registrar **qué** había llegado. Para quien revise el caso
  no es lo mismo un cliente callado que uno que mandó un audio; ahora se
  verifica que el tipo quede en la bitácora.

## Estructura

```
main.py                      CLI: demo y comandos de uso real
requirements.txt             dependencias de ejecución
requirements-dev.txt         + pytest
pytest.ini / conftest.py     configuración de tests (layout src/)
.env.example
tests/
  factories.py               constructores de pedidos y respuestas de Google
  test_concierge_classify.py clasificación de la respuesta del cliente
  test_concierge_flow.py     compuerta #2, nodo por nodo
  test_verification_gates.py compuerta #1 completa
  test_logistics_guard.py    defensa en profundidad
  test_persistence.py        reinicio, idempotencia, vencimientos, procesos
  test_webhooks.py           firmas, deduplicación, payloads, barrido
  test_shopify_writeback.py  etiquetas, notas, cancelación, reintentos
  test_live_mode.py          la lista blanca de integraciones reales
  test_real_payloads.py      pedidos con la forma real de Shopify
  test_flow_end_to_end.py    el runtime sobre los 8 escenarios
direcciones.txt              tus direcciones para calibrar (en .gitignore: es PII)
docs/
  PRUEBA_CON_TIENDA_REAL.md  cómo conectar tu tienda sin tocar a los clientes
  PENDIENTES_EXTERNOS.md     plantillas de WhatsApp y qué pedirle a Dropi
  direcciones-formatos-colombia.txt   sonda de nomenclatura colombiana
src/novamarket/
  config.py                  todos los umbrales de negocio
  state.py                   OrderState, OrderStatus, HaltReason, WaitKind
  graph.py                   cableado del grafo y ruteo determinista
  runtime.py                 Orchestrator: arranca y despierta pedidos
  webhooks.py                servidor FastAPI: Shopify y WhatsApp
  persistence.py             checkpointer SQLite + registro de pedidos
  simulator.py               hace de webhook y de cron (solo demo y tests)
  console_ui.py              impresión paso a paso
  utils.py
  agents/
    _common.py               emit / halt / escalate
    manager.py               Gerente
    verification.py          Google Maps
    concierge.py             WhatsApp (enviar + esperar)
    logistics.py             Dropi
  tools/                     adaptadores (una API por archivo)
  mocks/                     datos simulados
```

## Pendientes antes de producción

### Necesito datos tuyos

1. **Verificar el esquema de Dropi.** Los nombres de campo en
   `tools/dropi.py:build_payload` están modelados sobre la forma típica del
   endpoint de órdenes, pero deben confirmarse contra la documentación de la
   cuenta. Están marcados en el docstring del módulo.
2. **Catálogo real de `city_id`.** `mocks/dropi.py` trae 7 ciudades. En
   producción se resuelve contra el endpoint de ciudades de Dropi; si la ciudad
   no aparece, el Agente Logístico escala pidiendo el id, sin adivinar.
3. **Plantilla de WhatsApp aprobada por Meta.** La Cloud API no permite iniciar
   una conversación con texto libre. `build_confirmation_message` tendrá que
   convertirse en los parámetros de una plantilla aprobada, y la aprobación
   tarda días.
4. Credenciales: Shopify Admin token, Google Maps API key, WABA ID + token de
   WhatsApp, token de Dropi.

### Ingeniería

5. **Exponer el servidor.** Los endpoints existen y están probados, pero Shopify
   y Meta necesitan una URL pública con HTTPS. Para desarrollo sirve `ngrok` o
   `cloudflared`; para producción, un dominio con certificado.
6. **Postgres.** Cambiar `SqliteSaver` por `PostgresSaver` y mover
   `order_threads` a la misma base. SQLite no sirve para varias instancias
   escribiendo a la vez, y hoy el servidor serializa los eventos con un candado
   justamente por eso.
7. **Bandeja del equipo.** `--pending` es una lista en consola; falta la
   interfaz y la alerta a quien esté de guardia.
8. Reintentos con backoff en las APIs, y auditoría consultable desde fuera (hoy
   la bitácora vive en el estado del grafo).
9. Decidir si activar `NOVAMARKET_CANCELAR_DETENIDOS`, y si el reintento de
   escritura a Shopify debe correr solo en vez de a mano.

### Decisiones de negocio

- ¿Qué pasa con un pedido detenido? ¿Se cancela en Shopify, se reembolsa?
- ¿En qué ciudades operan? Hoy `allowed_countries = CO`, sin filtro de ciudad.
- ¿Quién está de guardia y por dónde le llega el escalamiento?
- ¿Aceptas aprobación manual? Hoy **sí**, y queda registrada en las notas de
  Dropi. Si tu política es cero excepciones, se quita en una línea.
- ¿LLM en el Concierge? Hoy es determinista y funciona, pero los clientes reales
  escriben cosas como *"listo pero mándamelo el viernes a la oficina"*, que hoy
  cae en ambiguo y escala.
