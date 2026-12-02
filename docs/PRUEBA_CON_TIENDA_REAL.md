# Probar con tu tienda real

Objetivo: que pedidos de verdad entren al sistema y se verifiquen contra
Google Maps de verdad, **sin que nada salga hacia tus clientes**.

---

## Qué queda conectado y qué no

| Integración | En esta prueba | Consecuencia |
|---|---|---|
| Shopify (entrada de pedidos) | **REAL** | Los pedidos de tu tienda entran al sistema |
| Google Maps (geocodificación) | **REAL** | Solo lectura. No le escribe a nadie |
| WhatsApp | mock | **Ningún cliente recibe nada** |
| Dropi | mock | **No se crea ninguna orden real** |
| Escritura de vuelta a Shopify | mock | **No se etiqueta ni se cancela nada en tu tienda** |

Esto no es una promesa: es cómo está configurado el código. `NOVAMARKET_LIVE`
es una lista blanca vacía por defecto, y las integraciones sin cliente real
**se niegan en voz alta** si las activas por error. Lo puedes verificar tú
mismo en `GET /health` antes de conectar nada.

---

## Paso 0 — Calibrar el umbral (hazlo ANTES de todo lo demás)

Este es el paso que decide si la prueba tiene sentido.

El Agente de Verificación exige que Google devuelva `ROOFTOP` o
`RANGE_INTERPOLATED`. Ese umbral lo elegí yo, no lo medí con tus datos. En
Colombia las direcciones se escriben de muchas formas (*"Cra 27 #36-14 apto
502 barrio Sotomayor"*) y Google no siempre devuelve la precisión máxima
aunque la casa exista.

**Si el umbral está mal calibrado, vas a rechazar ventas buenas.** Eso es
tan malo como despachar ventas falsas.

1. Saca de Shopify entre 30 y 50 direcciones de pedidos que **sí** se
   entregaron. Órdenes → Exportar, o cópialas a mano.
2. Pégalas en `direcciones.txt` (ya está creado, con el formato explicado
   dentro). Está en `.gitignore` porque son datos personales de tus clientes.
3. Con la clave de Google ya puesta (paso 1), corre:

   ```bash
   python main.py --calibrar direcciones.txt
   ```

### Si todavía no tienes pedidos

Entonces esa medición no la puedes hacer. Hay una sonda que responde una
pregunta más pequeña pero útil:

```bash
python main.py --calibrar docs/direcciones-formatos-colombia.txt
```

29 direcciones con vías reales de ciudades colombianas, cubriendo las formas
en que se escribe una dirección aquí: nomenclatura completa, abreviaturas
(`Cra`, `Cl`, `Kra`), letras y *bis*, diagonales, complementos de apartamento
y torre, barrio en vez de número, y lo que la gente escribe de verdad en un
checkout (`cra27 36 14 bucaramanga`). Al final trae cuatro casos de control
que **deben** rechazarse.

No reemplaza la medición con tus clientes. Responde otra cosa:

| Archivo | Pregunta que responde |
|---|---|
| `direcciones.txt` | ¿Pasan las direcciones **de mis clientes**? |
| `docs/direcciones-formatos-colombia.txt` | ¿Google entiende la **nomenclatura colombiana**? |

La segunda sirve para descartar temprano lo peor: si Google devuelve
`GEOMETRIC_CENTER` para casi toda dirección colombiana estándar, el umbral no
sirve para este mercado y más vale saberlo antes de construir encima.

Te va a decir qué porcentaje pasa, con qué precisión resolvió cada una, y por
qué se rechazó cada rechazada.

**Cómo leer el resultado:**

- **Pasa más del 90%** — el umbral está bien. Sigue.
- **Pasa entre 70% y 90%** — revisa las rechazadas una por una. Si son
  direcciones reales que sí se entregaron, el umbral está apretado.
- **Pasa menos del 70%** — el umbral no sirve para tu mercado. Antes de
  conectar nada hay que aflojarlo en `src/novamarket/config.py`
  (`accepted_location_types`, o dejar de rechazar `partial_match`) y volver a
  medir.

No sigas al paso 4 sin haber hecho esto. Conectar el webhook con un umbral
mal calibrado solo produce ruido.

---

## Paso 1 — Clave de Google Maps

Es una credencial ligada a tu cuenta de Google y a tu facturación: la tienes
que crear tú. Toma unos 10 minutos.

### 1. Entrar

Ve a **console.cloud.google.com** e inicia sesión con tu cuenta de Google.

### 2. Crear un proyecto

Arriba a la izquierda, al lado del logo, hay un selector de proyecto. Clic →
**Proyecto nuevo** → ponle un nombre (`novamarket`) → **Crear**. Espera unos
segundos y asegúrate de que quede seleccionado en ese mismo selector.

### 3. Activar la facturación

Menú ☰ → **Facturación** → vincular o crear una cuenta de facturación. Pide
tarjeta.

Sí, aunque uses el nivel gratuito: Google no habilita las APIs de Maps sin una
cuenta de facturación asociada. Hay una franja gratuita mensual que para
calibrar 29 direcciones —o para cientos de pedidos al mes— no vas a agotar.

### 4. Habilitar la Geocoding API

Menú ☰ → **API y servicios** → **Biblioteca** → busca `Geocoding API` → entra
→ **Habilitar**.

Cuidado con cuál eliges: es *Geocoding API*, no "Maps JavaScript API" ni
"Places API". Si habilitas la equivocada, la clave existe pero devuelve
`REQUEST_DENIED`.

### 5. Crear la clave

Menú ☰ → **API y servicios** → **Credenciales** → **+ Crear credenciales** →
**Clave de API**.

Aparece un cuadro con la clave, empieza por `AIza...`. Cópiala.

### 6. Restringirla

En ese mismo cuadro, **Editar clave de API**:

- **Restricciones de API** → *Restringir clave* → marca solo **Geocoding API**
- Guardar

Sin esto, una clave filtrada le sirve a cualquiera para todo Maps Platform, y
lo pagas tú.

### 7. Ponerle tope

**API y servicios** → **Geocoding API** → **Cuotas** → pon un límite diario
(1000 solicitudes/día sobra). Y en **Facturación → Presupuestos y alertas**,
crea una alerta.

Esto es lo que convierte un error tonto en un aviso por correo en vez de en
una factura.

### 8. Pegarla en `.env`

Abre el archivo `.env` en la raíz del proyecto y pégala después del `=`, sin
comillas ni espacios:

```
GOOGLE_MAPS_API_KEY=AIzaSyD-xxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

### Si algo no funciona

Corre la sonda y mira la columna *Motivo*:

| Lo que ves en todas las líneas | Qué pasa |
|---|---|
| `REQUEST_DENIED` | La clave está mal pegada, o no habilitaste *Geocoding API*, o la restringiste a otra API |
| `OVER_DAILY_LIMIT` | Falta activar la facturación, o el tope de cuota quedó en 0 |
| `ERROR` con "falta GOOGLE_MAPS_API_KEY" | El `.env` está vacío o no se está leyendo |

---

## Paso 2 — Configurar `.env`

```bash
NOVAMARKET_LIVE=maps
GOOGLE_MAPS_API_KEY=tu-clave-aqui

SHOPIFY_WEBHOOK_SECRET=lo-sacas-en-el-paso-5
WHATSAPP_APP_SECRET=cualquier-cosa-por-ahora
WHATSAPP_VERIFY_TOKEN=cualquier-cosa-por-ahora
```

`NOVAMARKET_LIVE=maps` y nada más. Ni `whatsapp`, ni `dropi`, ni
`shopify_write`.

Los dos secretos de WhatsApp pueden ser cualquier cadena en esta prueba: no
vas a registrar ese webhook todavía, pero sin ellos el endpoint responde 503 y
el arranque te lo avisa.

---

## Paso 3 — Verificar antes de conectar

```bash
python main.py --serve
```

Al arrancar imprime el estado de cada integración. Y en otra terminal:

```bash
curl http://127.0.0.1:8000/health
```

```json
{
  "integraciones": {
    "maps": "live",
    "whatsapp": "mock",
    "dropi": "mock",
    "shopify_write": "mock"
  }
}
```

**Si ves algo distinto a eso, para y revisa `.env` antes de seguir.**

---

## Paso 4 — Exponer el servidor

Shopify necesita una URL pública con HTTPS.

```bash
ngrok http 8000
```

Te da una URL tipo `https://abc123.ngrok-free.app`. En el plan gratuito la URL
**cambia cada vez que reinicias ngrok**, y toca volver a registrar el webhook.
Déjalo corriendo mientras dure la prueba.

---

## Paso 5 — Registrar el webhook en Shopify

En el panel de tu tienda: **Configuración → Notificaciones**, sección de
webhooks, al final de la página.

- Evento: **creación de pedido** (`orders/create`)
- Formato: **JSON**
- URL: `https://abc123.ngrok-free.app/webhooks/shopify/orders-create`

Al guardar, en esa misma página aparece la **clave con la que se firman tus
webhooks**. Cópiala a `SHOPIFY_WEBHOOK_SECRET` en `.env` y **reinicia el
servidor** (el secreto se lee al arrancar).

### Primera comprobación: la notificación de prueba

Shopify tiene un botón para enviar una notificación de prueba. Úsalo.

Ojo con lo que vas a ver: el pedido de ejemplo de Shopify trae una dirección
de fuera de Colombia. Con `allowed_countries=CO`, el sistema lo va a
**detener** por `PAIS_NO_HABILITADO`. Eso no es un fallo — es la compuerta
funcionando. Lo que estás comprobando en este paso es que la firma se valida
y que el pedido entra.

---

## Paso 6 — Un pedido de verdad

En el panel: **Pedidos → Crear pedido**. Ponle un producto, una dirección
colombiana real (la tuya sirve) y tu propio teléfono. Guárdalo como pendiente.

En la terminal del servidor vas a ver el flujo completo paso a paso:

```
GERENTE       • Pedido 5678901234567 recibido de Shopify | ...
GERENTE       ✓ Datos completos. Delegando al Agente de Verificacion.
VERIFICACION  … Geocodificando: "Carrera 27 # 36-14, Bucaramanga, ..."
VERIFICACION  • Google devolvio: "Cra. 27 #36-14, Bucaramanga, ..." [ROOFTOP]
VERIFICACION  ✓ Direccion REAL y PRECISA. Delegando al Agente Concierge.
CONCIERGE     … Mensaje de confirmacion enviado a +57311... (intento 1/2)
```

Ahí se detiene, esperando una respuesta que nunca va a llegar (WhatsApp está
mockeado). Para simular que el cliente contesta, en otra terminal:

```bash
python main.py --reply +573114567890 "Si, confirmo"
```

Y el pedido termina su recorrido hasta Dropi (simulado).

---

## Qué mirar

1. **¿La dirección real geocodificó bien?** Es lo que viniste a comprobar.
2. **¿El teléfono se leyó correctamente?** Shopify lo guarda en sitios
   distintos según cómo se hizo la compra. Si ves un escalamiento por
   `DATO_FALTANTE` en el teléfono con un pedido que sí lo tiene, dímelo:
   falta un caso que no contemplé.
3. **¿Cuántos pedidos escalan?** `python main.py --pending`
4. **¿Alguno se detuvo por algo que no debía?** Ese es el dato de oro.

---

## Cómo parar

```bash
python main.py --reset     # borra los pedidos de prueba
```

Quita `NOVAMARKET_LIVE=maps` del `.env` y vuelves al modo completamente
simulado. Borra el webhook en Shopify y apaga ngrok.

Nada de lo que hiciste tocó tu tienda: no se etiquetó ni se canceló ningún
pedido, porque `shopify_write` estuvo en mock todo el tiempo.

---

## Qué NO hacer todavía

- **No pongas `whatsapp` en `NOVAMARKET_LIVE`.** No hay cliente real todavía;
  se va a negar. Y aunque lo hubiera, la Cloud API no te deja iniciar una
  conversación sin la plantilla aprobada (ver `PENDIENTES_EXTERNOS.md`).
- **No pongas `dropi`.** Mismo caso, y ahí sí se despacharía mercancía.
- **No pongas `shopify_write`** hasta que quieras que el sistema empiece a
  etiquetar pedidos de verdad.
- **No actives `NOVAMARKET_CANCELAR_DETENIDOS`** en una prueba. Cancelar es
  irreversible.

---

## Después de la prueba, cuéntame

Lo que más me sirve para seguir:

- El resumen de `--calibrar` (el porcentaje y los motivos de rechazo).
- Cualquier pedido que se haya detenido por algo que a ti te parezca correcto.
- Si el teléfono se leyó bien en todos los casos.

Con eso ajusto el umbral con datos tuyos en vez de con mi criterio.
