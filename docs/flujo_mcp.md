# Diagrama de Flujo: Descubrimiento y Comunicación Client MCP ↔ Server MCP

Este documento ilustra paso a paso cómo el **Backend Flask MVC (MCP Client, puerto `7000`)** descubre capacidades y se comunica mediante **Streamable HTTP (`JSON-RPC 2.0`)** con el **MCP Server aislado (`ServicioClientes`, puerto `7001`)** y **Google Gemini** durante una consulta.

---

## 1. Diagrama de Flujo Completo (End-to-End)

```mermaid
flowchart TD
    A["Cliente HTTP envía POST /api/gemini/consulta\n(Header: Demo-Api-Auth)"] --> B["GeminiController valida JSON\ny genera conversacion_id"]
    B --> C["GeminiService.procesar_consulta()\ninicia flujo asíncrono"]
    C --> D["McpRepository lee mcp_servers.json\n(obtiene URL http://127.0.0.1:7001/mcp)"]
    D --> E["streamable_http_client() abre sesión\nHTTP y recibe Mcp-Session-Id"]
    E --> F["Handshake JSON-RPC 2.0:\ninitialize -> notifications/initialized"]
    F --> G["Descubrimiento dinámico en MCP Server:\n1. tools/list\n2. resources/list\n3. resources/templates/list\n4. prompts/list"]
    G --> H["McpSessionContext registra catálogos\ny traduce inputSchema -> function_declarations"]
    H --> I["Lectura determinista de Resources:\nresources/read clientes://politicas/descuentos"]
    I --> J{"¿La petición incluye\ncliente_id?"}
    J -- "Sí" --> K["resources/read clientes://{id}/perfil\n(MCP Server consulta MariaDB)"]
    J -- "No" --> L{"¿La petición incluye\nprompt_mcp?"}
    K --> L
    L -- "Sí" --> M["prompts/get nombre + args\n(MCP Server devuelve directiva)"]
    L -- "No" --> N["Construye payload para Gemini:\nsystemInstruction + contents + tools"]
    M --> N
    N --> O["GeminiRepository envía POST\na Google Gemini API (generateContent)"]
    O --> P{"¿Gemini devolvió\nfunctionCall?"}
    P -- "Sí" --> Q["McpSessionContext enruta tools/call\nal MCP Server propietario"]
    Q --> R["MCP Server ejecuta SQL parametrizado\nen MariaDB (ClienteDbRepository)"]
    R --> S["MCP Server retorna CallToolResult\n(JSON-RPC 2.0)"]
    S --> T["GeminiService añade functionResponse\nal historial contents"]
    T --> O
    P -- "No (texto final)" --> U["Cierre limpio de sesión MCP\n(HTTP DELETE libera Mcp-Session-Id)"]
    U --> V["GeminiController responde HTTP 200\ncon ResponseDTO y trazabilidad"]
```

---

## 2. Diagrama de Secuencia: Mensajes JSON-RPC 2.0 (Puerto 7000 ↔ Puerto 7001)

```mermaid
sequenceDiagram
    autonumber
    participant User as Cliente HTTP
    participant Ctrl as GeminiController (:7000)
    participant Svc as GeminiService (ReAct)
    participant McpC as McpRepository (MCP Client)
    participant McpS as MCP Server (:7001/mcp)
    participant DB as MariaDB (Aislada)
    participant LLM as Google Gemini API

    User->>Ctrl: POST /api/gemini/consulta (Demo-Api-Auth)
    Ctrl->>Svc: procesar_consulta(mensaje, cliente_id, conversacion_id)
    Svc->>McpC: conectar_servidores(conversacion_id)

    Note over McpC,McpS: Fase 1 — Conexión y Handshake Streamable HTTP
    McpC->>McpS: POST /mcp (JSON-RPC: initialize)
    McpS-->>McpC: 200 OK + Header Mcp-Session-Id + capabilities
    McpC->>McpS: POST /mcp (JSON-RPC: notifications/initialized)

    Note over McpC,McpS: Fase 2 — Descubrimiento Dinámico
    McpC->>McpS: POST /mcp (tools/list)
    McpS-->>McpC: Lista de Tools + inputSchema
    McpC->>McpS: POST /mcp (resources/list & resources/templates/list)
    McpS-->>McpC: Políticas estáticas + plantilla perfil
    McpC->>McpS: POST /mcp (prompts/list)
    McpS-->>McpC: Plantillas de prompts disponibles

    Note over Svc,McpS: Fase 3 — Inyección Determinista de Contexto
    Svc->>McpC: leer_recurso("clientes://politicas/descuentos")
    McpC->>McpS: POST /mcp (resources/read)
    McpS-->>McpC: Texto de política comercial
    opt cliente_id presente
        Svc->>McpC: leer_recurso("clientes://{id}/perfil")
        McpC->>McpS: POST /mcp (resources/read)
        McpS->>DB: SELECT id, nombre, estado WHERE id = %s
        DB-->>McpS: Fila del cliente
        McpS-->>McpC: Ficha de perfil del cliente
    end

    Note over Svc,LLM: Fase 4 — Bucle ReAct (Reasoning and Acting)
    Svc->>LLM: generateContent(systemInstruction, contents, tools)
    LLM-->>Svc: functionCall("obtener_cliente", {cliente_id: 2})
    Svc->>McpC: ejecutar_tool("obtener_cliente", {cliente_id: 2})
    McpC->>McpS: POST /mcp (tools/call)
    McpS->>DB: SELECT id, nombre, correo, estado, saldo, dias_mora WHERE id = %s
    DB-->>McpS: Datos completos del cliente
    McpS-->>McpC: CallToolResult (JSON)
    McpC-->>Svc: Dict Python serializado
    Svc->>LLM: generateContent(historial + functionResponse)
    LLM-->>Svc: Respuesta final en lenguaje natural

    Note over McpC,McpS: Fase 5 — Cierre Limpio de Sesión
    McpC->>McpS: DELETE /mcp (Mcp-Session-Id)
    McpS-->>McpC: 200 OK (sesión liberada)
    Svc-->>Ctrl: Resultado + herramientas_utilizadas + recursos_inyectados
    Ctrl-->>User: 200 OK (ResponseDTO)
```

---

## 3. Correlación de Logs en Consola

Al ejecutar ambos procesos en terminales separadas, puedes seguir cada paso de los diagramas anteriores mediante las etiquetas de log:

| Etiqueta en log | Proceso | Significado |
| :--- | :--- | :--- |
| `[HTTP IN / OUT \| CONV: ...]` | Backend (`main.py`) | Entrada y salida HTTP en `GeminiController`. |
| `[PASO 1/5]` .. `[PASO 5/5]` | Backend (`main.py`) | Avance secuencial de la orquestación en `GeminiService`. |
| `[MCP CONFIG]` / `[MCP CONNECT]` / `[MCP HANDSHAKE]` | Backend (`main.py`) | Lectura de `mcp_servers.json`, apertura Streamable HTTP y `initialize`. |
| `[MCP DISCOVERY]` | Backend (`main.py`) | Resumen de Tools, Resources y Prompts descubiertos dinámicamente. |
| `[MCP RESOURCE READ]` / `[MCP PROMPT GET]` | Backend (`main.py`) | Lectura determinista de Resources y resolución de Prompts. |
| `[MCP TOOL CALL]` / `[MCP TOOL RESULT]` | Backend (`main.py`) | Solicitud `tools/call` enviada al servidor y resultado recibido. |
| `[MCP SERVER \| tools/call]` / `[resources/read]` / `[prompts/get]` | MCP Server (`mcp_server/server.py`) | Primitiva atendida del lado del servidor MCP. |
| `[DB QUERY]` | MCP Server (`mcp_server/db.py`) | Consulta SQL parametrizada ejecutada sobre MariaDB. |
| `[MCP DISCONNECT]` | Backend (`main.py`) | Cierre ordenado de la sesión MCP (`HTTP DELETE`). |
