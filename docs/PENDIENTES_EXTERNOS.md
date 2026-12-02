# Trámites externos — listos para copiar y pegar

Dos cosas bloquean la Fase 3 y ninguna se resuelve desde el código.

---

## 1. WhatsApp Cloud API

### Orden de los pasos

El orden importa: no puedes crear plantillas hasta tener los pasos 1-4.

1. **Cuenta de Meta Business** en `business.facebook.com`.
2. **Verificación del negocio** (Business Verification). Piden RUT/Cámara de
   Comercio y un comprobante de domicilio del negocio. Es el paso más lento.
   Sin esto quedas con límites muy bajos de mensajes por día.
3. **App + producto WhatsApp** en `developers.facebook.com`. Al agregarlo se
   crea la WhatsApp Business Account (WABA).
4. **Número de teléfono.** Tiene que ser un número que **no** esté registrado
   hoy en WhatsApp normal ni en WhatsApp Business (o migrarlo, y al migrarlo
   pierdes el acceso desde la app del celular). Aquí también se aprueba el
   **nombre para mostrar**, que es lo que rechazan con más frecuencia: usa el
   nombre comercial real, sin lemas ni "Ofertas" ni emojis.
5. **Método de pago.** Meta cobra por conversación iniciada.
6. **Plantillas** — recién aquí va lo de abajo.

### Alternativa: un BSP

Twilio, 360dialog, Gupshup, Wati, Infobip. Te montan los pasos 3-5 en horas en
vez de días, a cambio de un sobrecosto por mensaje. Si quieres salir rápido a
producción, vale la pena; el código no cambia, solo el cliente HTTP en
`tools/whatsapp.py`.

### Recomendación fuerte: botones de respuesta rápida

Una plantilla puede llevar **Quick Reply buttons**. Si el cliente toca un botón,
el webhook recibe un identificador fijo en vez de texto libre.

Esto ataca directamente el punto más frágil del sistema. Hoy
`classify_reply()` tiene que adivinar si `"listo pero mándamelo el viernes"` es
un sí. Con botones, la mayoría de los clientes responde de forma inequívoca, y
el clasificador de texto queda solo para los que igual escriben a mano.

**No elimines el clasificador**: mucha gente responde escribiendo aunque tenga
el botón enfrente. Los botones reducen los escalamientos, no los eliminan.

### Plantilla a registrar

| Campo | Valor |
|---|---|
| Nombre | `confirmacion_pedido_contraentrega` |
| Categoría | **UTILITY** (no MARKETING) |
| Idioma | Español (`es`, o la variante regional si aparece) |

**Cuerpo:**

```
Hola {{1}}, te escribimos de Novamarket para confirmar tu pedido {{2}}.

Producto: {{3}}
Total a pagar contra entrega: {{4}}
Dirección de entrega: {{5}}

¿Confirmas la compra y la dirección?
```

**Botones (Quick Reply):**

- `Sí, confirmo`
- `No, cancelar`

**Valores de ejemplo** (Meta los exige para revisar):

| Variable | Ejemplo |
|---|---|
| `{{1}}` | Laura |
| `{{2}}` | NM-1001 |
| `{{3}}` | Audífonos Bluetooth Pro x1 |
| `{{4}}` | $189.900 COP |
| `{{5}}` | Cra. 27 #36-14, Bucaramanga, Santander |

### Por qué esta plantilla y no otra

Las causas de rechazo más comunes, ya evitadas arriba:

- **Categoría equivocada.** Confirmar un pedido existente es UTILITY. Si la
  marcas MARKETING te la pueden rechazar y además cuesta más.
- **El cuerpo empieza o termina con una variable.** Este empieza con "Hola" y
  termina con la pregunta.
- **Variables consecutivas.** Aquí todas van separadas por texto.
- **Contenido promocional dentro de una plantilla UTILITY.** No hay descuentos
  ni invitaciones a comprar: solo confirma algo que el cliente ya hizo.
- **Faltan los valores de ejemplo.** Están arriba.

### El detalle que cambia el diseño del Concierge

La ventana de 24h para texto libre **se abre cuando el cliente responde**, no
cuando tú escribes.

Consecuencia para `max_confirm_attempts = 2`:

- Si el cliente respondió algo ambiguo → la ventana está abierta → la
  repregunta (`build_clarification_message`) puede ir como texto libre. ✅
- Si el cliente **no** respondió y vence el plazo → la ventana nunca se abrió →
  el segundo intento **también tiene que ser una plantilla**.

Por eso conviene registrar una segunda plantilla:

| Campo | Valor |
|---|---|
| Nombre | `recordatorio_confirmacion_pedido` |
| Categoría | **UTILITY** |

```
Hola {{1}}, no hemos recibido tu confirmación del pedido {{2}}.

Para poder despacharlo necesitamos que nos confirmes. Si no recibimos respuesta, cancelaremos el pedido.
```

Con los mismos dos botones.

---

## 2. Documentación de la API de Dropi

Escríbele a tu ejecutivo de cuenta o al soporte de Dropi. Texto listo:

> Buen día. Estamos integrando nuestra tienda con Dropi por API y necesitamos
> la documentación técnica. Concretamente:
>
> 1. URL base de la API y método de autenticación (tipo de token y en qué
>    encabezado va).
> 2. Endpoint de **creación de órdenes**, con la lista completa de campos
>    obligatorios y opcionales, y el tipo de dato de cada uno.
> 3. Endpoint del **catálogo de ciudades y departamentos**, para resolver el
>    identificador de ciudad de cada pedido.
> 4. El valor exacto del campo que marca una orden como **pago contra entrega**.
> 5. Si existe **ambiente de pruebas**, o cómo crear una orden de prueba que no
>    se despache.
> 6. Si existe **webhook de cambios de estado** de la guía, para actualizar el
>    pedido de nuestro lado.
> 7. Límites de peticiones por minuto.
>
> Gracias.

### Qué hago yo cuando llegue

Pégame la respuesta o el enlace a la documentación y ajusto:

- `tools/dropi.py:build_payload` — los nombres de campo reales.
- `tools/dropi.py:resolve_city_id` — pasa de un diccionario fijo a consultar el
  catálogo real, con caché.
- `mocks/dropi.py` — respuestas de ejemplo tomadas de la documentación, no
  inventadas.

Mientras tanto el código está marcado: el docstring de `tools/dropi.py` dice
explícitamente que esos nombres de campo son una hipótesis sin confirmar.

---

## Mientras esperas

Nada de esto bloquea el trabajo de ingeniería que queda. Se puede avanzar ya en:

- Los dos endpoints de webhook (Shopify `orders/create` con verificación HMAC, y
  mensajes entrantes de WhatsApp). Las funciones destino ya existen en
  `runtime.py`.
- El cron que dispara `sweep_timeouts()`.
- El cambio de SQLite a Postgres.
- La escritura de vuelta a Shopify (etiquetar o cancelar los pedidos detenidos).
