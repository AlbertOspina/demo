# Base de Datos MariaDB — Esquema y Datos Semilla

Esta carpeta contiene el DDL y los datos semilla necesarios para poblar la base de datos MariaDB utilizada exclusivamente por el **MCP Server** (`mcp_server/server.py`).

## Archivos

| Archivo | Descripción |
| :--- | :--- |
| `schema.sql` | Crea la tabla `clientes` (InnoDB, `utf8mb4`) con restricciones `CHECK` para `estado` (`ACTIVO`, `MOROSO`, `VIP`) y `dias_mora >= 0`, además de índices. |
| `seed_data.sql` | Inserta de forma idempotente (`ON DUPLICATE KEY UPDATE`) 12 clientes de prueba, incluyendo los registros base del documento de la PoC (IDs 1–3) y `Distribuidora Norte` (ID 4). |
| `seed_clientes.json` | Mismos datos semilla en formato JSON para inspección o pruebas aisladas sin conexión a MariaDB. |
| `init_db.py` | Script en Python que lee `DATABASE_URL` desde `mcp_server/.env` (o variable de entorno), ejecuta `schema.sql` y `seed_data.sql`, e imprime un resumen. |

## Opción 1: Inicialización automática con Python

1. Configura `mcp_server/.env` a partir de `mcp_server/.env.example`:
   ```env
   DATABASE_URL=mysql://usuario:password@127.0.0.1:3306/tu_base_de_datos
   ```
   *(El esquema `mariadb://` también es soportado).*

2. Asegúrate de que la base de datos ya exista en MariaDB y ejecuta:
   ```bash
   python database/init_db.py
   ```

## Opción 2: Ejecución manual con cliente SQL

Desde HeidiSQL, DBeaver o el cliente CLI de MariaDB, ejecuta primero `schema.sql` y luego `seed_data.sql` sobre la base de datos seleccionada:

```sql
SOURCE database/schema.sql;
SOURCE database/seed_data.sql;
```
