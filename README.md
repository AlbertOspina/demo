# Gestión de Clientes con Gemini y MCP Server (PoC MariaDB)

Esta aplicación implementa una **Prueba de Concepto (PoC)** de gestión de clientes construida bajo una **arquitectura por capas / MVC** (**Controlador → Servicio → Repositorio → Modelo**) en Flask, integrada con **Google Gemini** (bucle ReAct) y el **Model Context Protocol (MCP)** mediante **Streamable HTTP** (`JSON-RPC 2.0`).

Siguiendo el principio de **"una sola puerta"** y aislamiento de secretos:
- El **MCP Server (`mcp_server/server.py`, puerto `7001`)** es el **único proceso** conectado a la base de datos **MariaDB** (`DATABASE_URL` reside exclusivamente en `mcp_server/.env`).
- El **Backend Host (`main.py`, puerto `7000`)** posee `GEMINI_API_KEY`, expone la API REST pública protegida por `Demo-Api-Auth` y actúa como **MCP Client** consumiendo las tres primitivas MCP: **Tools**, **Resources** y **Prompts**.

---

## Arquitectura del Sistema

| Componente | Puerto / Ubicación | Responsabilidad principal | Acceso a credenciales |
| :--- | :--- | :--- | :--- |
| **Base de Datos (MariaDB)** | Local (`127.0.0.1:3306`) | Almacena la tabla `clientes` (`id`, `nombre`, `correo`, `estado`, `saldo`, `dias_mora`). | Administrada nativamente por MariaDB. |
| **MCP Server** (`ServicioClientes`) | `http://127.0.0.1:7001/mcp` | Único proceso conectado a MariaDB. Expone Tools, Resources y Prompts por Streamable HTTP. | Posee exclusivamente `DATABASE_URL` (`mcp_server/.env`). |
| **Backend Flask MVC** | `http://localhost:7000` | API REST pública, bucle ReAct con Gemini y Cliente MCP (`McpRepository`). | Posee `GEMINI_API_KEY` y `DEMO_API_AUTH` (`.env`). Sin acceso a BD. |
| **API de Gemini** | Nube de Google | Analiza el contexto, aplica las políticas inyectadas y emite `functionCall`. | Autenticada mediante API Key. |

```text
[ Cliente HTTP / cURL / Frontend ]
                │  (Header: Demo-Api-Auth)
                ▼
[ Backend Flask MVC :7000 ]
  └── GeminiController -> GeminiService -> GeminiRepository (REST Gemini)
                                        -> McpRepository (MCP Client)
                                                │ Streamable HTTP (JSON-RPC 2.0)
                                                ▼
                                    [ MCP Server :7001/mcp ]
                                      ├── Tools: obtener_cliente, listar_clientes_morosos,
                                      │          actualizar_estado_cliente, buscar_clientes
                                      ├── Resources: clientes://politicas/descuentos,
                                      │              clientes://{cliente_id}/perfil
                                      ├── Prompts: redactar_recordatorio_pago,
                                      │            evaluar_descuento
                                      └── ClienteDbRepository (PyMySQL parametrizado)
                                                │
                                                ▼
                                          [ MariaDB ]
```

---

## Estructura del Proyecto

```text
demo/
├── docs/
│   └── flujo_mcp.md              <- Diagramas de flujo y secuencia (Client MCP ↔ Server MCP)
├── database/
│   ├── schema.sql                <- DDL MariaDB (tabla `clientes`, CHECKs e índices)
│   ├── seed_data.sql             <- 12 registros semilla idempotentes (ON DUPLICATE KEY UPDATE)
│   ├── seed_clientes.json        <- Datos semilla en formato JSON (pruebas aisladas)
│   ├── init_db.py                <- Script para crear la tabla y poblar MariaDB
│   └── README.md                 <- Guía de carga de base de datos
├── mcp_server/
│   ├── __init__.py
│   ├── .env.example              <- Plantilla exclusiva del MCP Server (DATABASE_URL)
│   ├── db.py                     <- Repositorio MariaDB (PyMySQL parametrizado) y modo JSON test
│   └── server.py                 <- Servidor MCP Streamable HTTP (:7001/mcp)
├── app/
│   ├── models/
│   │   └── response_dto.py       <- DTO estándar de respuesta REST
│   ├── middlewares/
│   │   └── auth.py               <- Autenticación por cabecera Demo-Api-Auth
│   ├── repositories/
│   │   ├── gemini_repository.py  <- Cliente REST hacia Google Gemini API
│   │   └── mcp_repository.py     <- Cliente MCP (Tools, Resources y Prompts)
│   ├── services/
│   │   └── gemini_service.py     <- Orquestador ReAct + inyección determinista de Resources
│   └── controllers/
│       └── gemini_controller.py  <- Rutas /api/gemini/*
├── mcp_servers.json              <- Registro de servidores MCP (Streamable HTTP :7001)
├── main.py                       <- Backend Flask MVC (:7000)
├── requirements.txt              <- Dependencias (flask, requests, python-dotenv, mcp, pymysql)
├── .env.example                  <- Plantilla del backend (SIN DATABASE_URL)
├── test_gemini.py                <- Pruebas e2e Gemini + MCP Server (Streamable HTTP)
└── README.md                     <- Documentación del proyecto
```

---

## Instalación y Puesta en Marcha

### 1. Instalar dependencias

```bash
pip install -r requirements.txt
```

### 2. Configurar variables de entorno (aislamiento de secretos)

- **MCP Server (`mcp_server/.env`)** — copiar desde `mcp_server/.env.example`:
  ```env
  DATABASE_URL=mysql://usuario:password@127.0.0.1:3306/tu_base_de_datos
  MCP_HOST=127.0.0.1
  MCP_PORT=7001
  ```

- **Backend Flask (`.env`)** — copiar desde `.env.example`:
  ```env
  GEMINI_API_KEY=tu_api_key_aqui
  GEMINI_MODEL=gemini-2.5-flash
  PORT=7000
  DEMO_API_AUTH=mi_token_secreto_123
  MCP_SERVERS_CONFIG=mcp_servers.json
  ```

### 3. Crear la tabla y poblar los datos en MariaDB

Con tu base de datos ya creada en MariaDB, ejecuta:

```bash
python database/init_db.py
```

*(También puedes ejecutar manualmente `database/schema.sql` y `database/seed_data.sql` desde tu cliente SQL favorito. Ver `database/README.md`).*

### 4. Iniciar los dos servicios (Terminales separadas)

**Terminal 1 — MCP Server (puerto 7001):**
```bash
python -m mcp_server.server
```

**Terminal 2 — Backend Flask MVC (puerto 7000):**
```bash
python main.py
```

---

## Pruebas de Validación con `curl`

Todos los endpoints `/api/*` requieren el header `Demo-Api-Auth: <DEMO_API_AUTH>`. El endpoint raíz `GET /` es público.

### Prueba 1: Tool calling básico (consultar cliente 1)
```bash
curl -X POST http://localhost:7000/api/gemini/consulta \
  -H "Content-Type: application/json" \
  -H "Demo-Api-Auth: mi_token_secreto_123" \
  -d '{"mensaje": "¿Cuál es el saldo actual y estado del cliente con ID 1?"}'
```

### Prueba 2: Resource normativo + Tool (evaluar descuento a cliente moroso)
```bash
curl -X POST http://localhost:7000/api/gemini/consulta \
  -H "Content-Type: application/json" \
  -H "Demo-Api-Auth: mi_token_secreto_123" \
  -d '{"mensaje": "El cliente 2 solicita un 15% de descuento. ¿Se lo podemos otorgar?", "cliente_id": 2}'
```

### Prueba 3: Uso de plantilla Prompt MCP
```bash
curl -X POST http://localhost:7000/api/gemini/consulta \
  -H "Content-Type: application/json" \
  -H "Demo-Api-Auth: mi_token_secreto_123" \
  -d '{"cliente_id": 4, "prompt_mcp": "redactar_recordatorio_pago"}'
```

### Prueba 4: Manejo controlado de errores (cliente inexistente)
```bash
curl -X POST http://localhost:7000/api/gemini/consulta \
  -H "Content-Type: application/json" \
  -H "Demo-Api-Auth: mi_token_secreto_123" \
  -d '{"mensaje": "Dame un resumen del cliente con ID 999"}'
```

### Descubrimiento dinámico de primitivas MCP
```bash
curl -H "Demo-Api-Auth: mi_token_secreto_123" http://localhost:7000/api/gemini/tools
curl -H "Demo-Api-Auth: mi_token_secreto_123" http://localhost:7000/api/gemini/resources
curl -H "Demo-Api-Auth: mi_token_secreto_123" http://localhost:7000/api/gemini/prompts
```

---

## Pruebas Automatizadas

```bash
python test_gemini.py
```

`test_gemini.py` levanta automáticamente el MCP Server en un puerto local de pruebas (`7099`) respaldado por `database/seed_clientes.json` (mediante `MCP_TEST_DB_JSON`) para verificar Tools, Resources, Prompts, inyección de políticas, transporte Streamable HTTP y el bucle ReAct sin requerir cuota de Gemini ni modificar tu MariaDB real.
