# Identificador de verificación QR

Los cuerpos de `POST /api/v1/qr`, `/qr/resolve`, `/qr/file` y `/qr/diploma` usan:

```json
{"id_verificacion": "<identificador cifrado del QR>"}
```

Firma envía el mismo campo a `POST /v1/diplomas/verificacion/archivo` de Diplomas. El callback de Diplomas a `/api/v1/qr/resolve` también lo usa. Las respuestas que antes devolvían `res.token` ahora devuelven `res.id_verificacion`.

Es un dato cifrado y validado criptográficamente que autoriza consultar su documento. El cambio de nombre no altera su contenido ni lo convierte en un ID numérico de base de datos. La autenticación Bearer, cuando corresponda, permanece exclusivamente en el encabezado `Authorization`; no se renombra `access_token`.

Nuevos QR usan `?id_verificacion=...`. Frontend sigue leyendo `?token=...` de QR ya emitidos y lo transforma al nuevo campo antes de llamar API. Los valores cifrados existentes y los enlaces almacenados no se regeneran ni se modifican.

Actualizar Swagger de Firma y Diplomas en gateway. Los cuerpos con el nombre anterior ya no satisfacen el contrato. Publicar backends y cliente actualizados para evitar mezclar ambos formatos. No registrar el identificador en logs ni exponerlo como credencial de otro documento.
