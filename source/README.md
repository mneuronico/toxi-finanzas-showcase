# TOXI Finanzas — Codigo Fuente

Esta carpeta contiene el codigo fuente completo de TOXI Finanzas. Incluye solo lo necesario para ejecutar la aplicacion localmente.

## Requisitos

- Python 3.7 o superior
- Git (opcional, solo si vas a usar la sincronizacion en la nube)
- Librerias Python:
  - pysqlcipher3
  - python-dotenv

## Instalacion

1. Abre una terminal dentro de esta carpeta `source/`.
2. (Opcional) Crea y activa un entorno virtual.
3. Instala las dependencias:

```bash
pip install pysqlcipher3 python-dotenv
```

## Configuracion

La aplicacion usa variables de entorno para seguridad y funciones opcionales.
Crea un archivo `.env` en esta misma carpeta con al menos:

```env
APP_AUTH_PASSWORD=tu_clave_admin
APP_GUEST_PASSWORD=tu_clave_invitado

# Opcional: email de notificaciones
EMAIL_APP_PASSWORD=tu_app_password_de_gmail
```

Notas:
- `APP_AUTH_PASSWORD` tambien se usa como clave de cifrado de la base de datos.
- Si no configuras `EMAIL_APP_PASSWORD`, la app funciona igual pero sin emails.

## Ejecutar

Desde esta carpeta:

```bash
python app.py
```

El servidor corre en `http://127.0.0.1:8000`.

## Funcionalidades principales

- Gestion de proyectos con moneda (USD/ARS) y estados de ciclo de vida.
- Distribucion de pagos por prioridad: gastos, montos fijos, porcentajes absolutos, porcentajes variables, reparto equitativo.
- Deudas entre participantes con saldos parciales y cancelaciones.
- Netting de ciclos de deuda (mismo tipo de moneda o cruzada con tipo de cambio).
- Integracion de monotributo al registrar pagos con facturacion.
- Resumen global por participante y moneda.
- Encriptacion AES-256 de la base de datos.
- Acceso admin / invitado.
- Sincronizacion a Git del archivo `data.db` (opcional).

## Notas importantes

- La base de datos se crea automaticamente como `data.db` al primer arranque.
- Si usas la sincronizacion a Git, asegurese de tener un remoto configurado y el repo inicializado.
- Este codigo se publica en el showcase para fines de portfolio; los datos reales de la empresa no se comparten aqui.
