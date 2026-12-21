"""
Capa de Repositorio: Cliente MCP (Model Context Protocol).

Responsabilidad en la arquitectura:
- Lee el registro de servidores MCP desde `mcp_servers.json` (o configuración inyectada).
- Negocia el transporte configurado (`streamable-http` o `stdio`) sin acoplar el backend
  al motor de base de datos ni a `DATABASE_URL`.
- Ejecuta el handshake oficial JSON-RPC 2.0 (`initialize`) con cada servidor MCP.
- Descubre dinámicamente las tres primitivas MCP:
    * Tools (`tools/list`) -> traducidas a `function_declarations` para Gemini.
    * Resources y Resource Templates (`resources/list`, `resources/templates/list`).
    * Prompts (`prompts/list`).
- Enruta cada llamada en tiempo de ejecución (`tools/call`, `resources/read`, `prompts/get`)
  hacia la sesión `ClientSession` del servidor MCP propietario y cierra la sesión limpiamente
  al salir del bloque `async with` (enviando HTTP `DELETE` en Streamable HTTP).
"""
import asyncio
import json
import logging
import os
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

logger = logging.getLogger("gemini.mcp")

# Campos de JSON Schema estándar (Draft 2020-12) emitidos por MCP que la API REST
# de Gemini puede rechazar dentro de `tools[].function_declarations[].parameters`.
_CAMPOS_SCHEMA_NO_SOPORTADOS = {
    "$schema",
    "$defs",
    "definitions",
    "title",
    "additionalProperties",
    "default",
    "examples",
}


class McpRepositoryError(Exception):
    """Excepción para errores de conexión, configuración o ejecución en el Cliente MCP."""
    pass


def sanitizar_schema_gemini(schema: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Traduce y limpia un JSON Schema proveniente de MCP (`inputSchema`) para hacerlo
    compatible con el subconjunto aceptado por la API REST de Gemini:
    - Elimina metadatos no soportados (`$schema`, `title`, `additionalProperties`, etc.).
    - Convierte los tipos a mayúsculas (`object` -> `OBJECT`, `integer` -> `INTEGER`, etc.).
    """
    if not schema or not isinstance(schema, dict):
        return {"type": "OBJECT", "properties": {}}

    limpio: Dict[str, Any] = {}
    for clave, valor in schema.items():
        if clave in _CAMPOS_SCHEMA_NO_SOPORTADOS:
            continue

        if clave == "type" and isinstance(valor, str):
            limpio["type"] = valor.upper()
        elif clave == "properties" and isinstance(valor, dict):
            limpio["properties"] = {
                prop_nombre: sanitizar_schema_gemini(prop_schema)
                for prop_nombre, prop_schema in valor.items()
                if isinstance(prop_schema, dict)
            }
        elif clave == "items" and isinstance(valor, dict):
            limpio["items"] = sanitizar_schema_gemini(valor)
        else:
            limpio[clave] = valor

    if limpio.get("type") == "OBJECT" and "properties" not in limpio:
        limpio["properties"] = {}

    return limpio


def extraer_resultado_mcp(call_result: Any) -> Any:
    """
    Convierte el objeto `CallToolResult` devuelto por el servidor MCP en estructuras
    Python serializables a JSON (dict, list o str) listas para enviarse a Gemini como
    `functionResponse`. Soporta tanto `structured_content` como bloques `content[].text`.
    """
    is_error = bool(getattr(call_result, "is_error", False) or getattr(call_result, "isError", False))
    structured = getattr(call_result, "structured_content", None)
    if structured is None:
        structured = getattr(call_result, "structuredContent", None)

    if structured is not None and not is_error:
        if isinstance(structured, dict) and list(structured.keys()) == ["result"]:
            return structured["result"]
        return structured

    content_blocks = getattr(call_result, "content", None) or []

    textos: List[str] = []
    for block in content_blocks:
        texto = getattr(block, "text", None)
        if texto is not None:
            textos.append(texto)

    parsed: Any = None
    if len(textos) == 1:
        try:
            parsed = json.loads(textos[0])
        except (ValueError, TypeError):
            parsed = textos[0]
    elif len(textos) > 1:
        elementos = []
        for t in textos:
            try:
                elementos.append(json.loads(t))
            except (ValueError, TypeError):
                elementos.append(t)
        parsed = elementos
    else:
        parsed = {"mensaje": "La herramienta MCP no devolvió contenido."}

    if is_error:
        return {"error": parsed}

    return parsed


def _extraer_texto_resource(resource_result: Any) -> Optional[str]:
    """Extrae el texto legible desde un objeto `ReadResourceResult` del SDK MCP."""
    contents = getattr(resource_result, "contents", None) or []
    textos: List[str] = []
    for item in contents:
        texto = getattr(item, "text", None)
        if texto is not None:
            textos.append(str(texto))
    if not textos:
        return None
    return "\n".join(textos).strip()


def _extraer_texto_prompt(prompt_result: Any) -> Optional[str]:
    """Extrae las instrucciones concatenadas desde un objeto `GetPromptResult` del SDK MCP."""
    messages = getattr(prompt_result, "messages", None) or []
    textos: List[str] = []
    for msg in messages:
        content = getattr(msg, "content", None)
        if isinstance(content, str):
            textos.append(content)
        elif hasattr(content, "text") and content.text is not None:
            textos.append(str(content.text))
        elif isinstance(content, list):
            for part in content:
                texto = getattr(part, "text", None)
                if texto is not None:
                    textos.append(str(texto))
    if not textos:
        return None
    return "\n".join(textos).strip()


def _coincide_uri_template(uri_template: str, uri: str) -> bool:
    """
    Compara una URI concreta (ej. `clientes://2/perfil`) contra una plantilla URI
    descubierta (ej. `clientes://{cliente_id}/perfil`) para enrutar `resources/read`
    al servidor MCP correcto cuando existen múltiples servidores conectados.
    """
    if "{" not in uri_template or "}" not in uri_template:
        return uri_template == uri
    partes_tpl = uri_template.split("/")
    partes_uri = uri.split("/")
    if len(partes_tpl) != len(partes_uri):
        return False
    for pt, pu in zip(partes_tpl, partes_uri):
        if pt.startswith("{") and pt.endswith("}"):
            if not pu:
                return False
            continue
        if pt != pu:
            return False
    return True


class McpSessionContext:
    """
    Contexto vivo de sesiones MCP abiertas durante una consulta.

    Mantiene tablas de enrutamiento en memoria:
    - `tool_name`     -> `(servidor_nombre, ClientSession)`
    - `resource_uri`  -> `(servidor_nombre, ClientSession)` (estáticos + plantillas)
    - `prompt_name`   -> `(servidor_nombre, ClientSession)`
    """

    def __init__(self) -> None:
        self._catalogo_tools: List[Dict[str, Any]] = []
        self._mapa_tool_a_servidor: Dict[str, Tuple[str, ClientSession]] = {}

        self._catalogo_resources: List[Dict[str, Any]] = []
        self._mapa_resource_a_servidor: Dict[str, Tuple[str, ClientSession]] = {}
        self._plantillas_resource: List[Tuple[str, str, ClientSession]] = []

        self._catalogo_prompts: List[Dict[str, Any]] = []
        self._mapa_prompt_a_servidor: Dict[str, Tuple[str, ClientSession]] = {}

        self._sesiones: List[Tuple[str, ClientSession]] = []

    def registrar_sesion(self, servidor_nombre: str, session: ClientSession) -> None:
        self._sesiones.append((servidor_nombre, session))

    def registrar_tool(self, servidor_nombre: str, session: ClientSession, tool: Any) -> None:
        nombre = tool.name
        descripcion = getattr(tool, "description", "") or ""
        input_schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None) or {}

        if nombre in self._mapa_tool_a_servidor:
            servidor_previo = self._mapa_tool_a_servidor[nombre][0]
            logger.warning(
                f"Colisión de herramienta MCP '{nombre}': registrada previamente por '{servidor_previo}', "
                f"sobrescrita por '{servidor_nombre}'."
            )

        self._mapa_tool_a_servidor[nombre] = (servidor_nombre, session)
        self._catalogo_tools.append({
            "nombre": nombre,
            "descripcion": descripcion,
            "servidor_mcp": servidor_nombre,
            "input_schema": input_schema,
        })

    def registrar_resource(self, servidor_nombre: str, session: ClientSession, resource: Any) -> None:
        uri = str(getattr(resource, "uri", ""))
        nombre = getattr(resource, "name", "") or uri
        descripcion = getattr(resource, "description", "") or ""
        mime_type = getattr(resource, "mime_type", None) or getattr(resource, "mimeType", None)

        self._mapa_resource_a_servidor[uri] = (servidor_nombre, session)
        self._catalogo_resources.append({
            "tipo": "estatico",
            "nombre": nombre,
            "uri": uri,
            "descripcion": descripcion,
            "mime_type": mime_type,
            "servidor_mcp": servidor_nombre,
        })

    def registrar_resource_template(self, servidor_nombre: str, session: ClientSession, template: Any) -> None:
        uri_tpl = str(getattr(template, "uri_template", None) or getattr(template, "uriTemplate", "") or "")
        nombre = getattr(template, "name", "") or uri_tpl
        descripcion = getattr(template, "description", "") or ""
        mime_type = getattr(template, "mime_type", None) or getattr(template, "mimeType", None)

        self._plantillas_resource.append((uri_tpl, servidor_nombre, session))
        self._catalogo_resources.append({
            "tipo": "plantilla",
            "nombre": nombre,
            "uri": uri_tpl,
            "descripcion": descripcion,
            "mime_type": mime_type,
            "servidor_mcp": servidor_nombre,
        })

    def registrar_prompt(self, servidor_nombre: str, session: ClientSession, prompt: Any) -> None:
        nombre = prompt.name
        descripcion = getattr(prompt, "description", "") or ""
        argumentos_raw = getattr(prompt, "arguments", None) or []
        argumentos = [
            {
                "nombre": getattr(arg, "name", ""),
                "descripcion": getattr(arg, "description", "") or "",
                "requerido": bool(getattr(arg, "required", False)),
            }
            for arg in argumentos_raw
        ]

        self._mapa_prompt_a_servidor[nombre] = (servidor_nombre, session)
        self._catalogo_prompts.append({
            "nombre": nombre,
            "descripcion": descripcion,
            "argumentos": argumentos,
            "servidor_mcp": servidor_nombre,
        })

    def obtener_servidor_de_tool(self, nombre: str) -> Optional[str]:
        entrada = self._mapa_tool_a_servidor.get(nombre)
        return entrada[0] if entrada else None

    def listar_tools_catalogo(self) -> List[Dict[str, Any]]:
        """Retorna el catálogo legible de herramientas descubiertas y su servidor MCP dueño."""
        return [
            {
                "nombre": item["nombre"],
                "descripcion": item["descripcion"],
                "servidor_mcp": item["servidor_mcp"],
                "parametros": sanitizar_schema_gemini(item["input_schema"]),
            }
            for item in self._catalogo_tools
        ]

    def listar_resources_catalogo(self) -> List[Dict[str, Any]]:
        """Retorna el catálogo legible de resources estáticos y plantillas descubiertas."""
        return list(self._catalogo_resources)

    def listar_prompts_catalogo(self) -> List[Dict[str, Any]]:
        """Retorna el catálogo legible de prompts descubiertos."""
        return list(self._catalogo_prompts)

    def obtener_tools_gemini(self) -> List[Dict[str, Any]]:
        """Traduce las herramientas descubiertas por MCP al formato `function_declarations` de Gemini."""
        if not self._catalogo_tools:
            return []

        declarations = [
            {
                "name": item["nombre"],
                "description": item["descripcion"],
                "parameters": sanitizar_schema_gemini(item["input_schema"]),
            }
            for item in self._catalogo_tools
        ]
        return [{"function_declarations": declarations}]

    async def ejecutar_tool(self, nombre: str, args: Dict[str, Any], conversacion_id: str) -> Any:
        """
        Enruta una solicitud `tools/call` hacia el servidor MCP propietario de la herramienta
        y devuelve el resultado parseado para reinyectarlo al modelo Gemini.
        """
        entrada = self._mapa_tool_a_servidor.get(nombre)
        if not entrada:
            resultado_error = {"error": f"Herramienta MCP desconocida o no disponible: {nombre}"}
            logger.warning(f"[{conversacion_id}] {resultado_error['error']}")
            return resultado_error

        servidor_nombre, session = entrada
        argumentos = args if isinstance(args, dict) else {}

        logger.info(
            f"\n-------------------- [MCP TOOL CALL (tools/call) | CONV: {conversacion_id}] --------------------\n"
            f"Servidor MCP destino: {servidor_nombre}\n"
            f"Herramienta: {nombre}\n"
            f"Argumentos: {json.dumps(argumentos, ensure_ascii=False)}\n"
            f"-----------------------------------------------------------------------------------------------"
        )

        try:
            # Envía petición JSON-RPC 2.0 `tools/call` por el canal Streamable HTTP / stdio activo
            call_result = await session.call_tool(nombre, arguments=argumentos)
            resultado = extraer_resultado_mcp(call_result)
        except Exception as e:
            logger.error(f"[{conversacion_id}] Error al ejecutar tool MCP '{nombre}' en '{servidor_nombre}': {str(e)}")
            resultado = {"error": f"Excepción al invocar servidor MCP '{servidor_nombre}': {str(e)}"}

        logger.info(
            f"\n-------------------- [MCP TOOL RESULT | CONV: {conversacion_id}] --------------------\n"
            f"Servidor MCP origen: {servidor_nombre}\n"
            f"Herramienta: {nombre}\n"
            f"Resultado: {json.dumps(resultado, indent=2, ensure_ascii=False)}\n"
            f"------------------------------------------------------------------------------------"
        )
        return resultado

    def _candidatos_resource(self, uri: str) -> List[Tuple[str, ClientSession]]:
        """Resuelve qué servidor MCP es propietario de la URI (coincidencia exacta, plantilla o fallback)."""
        if uri in self._mapa_resource_a_servidor:
            return [self._mapa_resource_a_servidor[uri]]

        coincidencias = [
            (servidor, session)
            for uri_tpl, servidor, session in self._plantillas_resource
            if _coincide_uri_template(uri_tpl, uri)
        ]
        if coincidencias:
            return coincidencias

        return list(self._sesiones)

    async def leer_recurso(self, uri: str, conversacion_id: str) -> Optional[str]:
        """
        Ejecuta una lectura determinista `resources/read` sobre el servidor MCP correspondiente.
        Esta llamada ocurre en el backend ANTES de invocar a Gemini para inyectar reglas fijas.
        """
        logger.info(f"[MCP CLIENT | CONV: {conversacion_id}] Solicitando resources/read para URI='{uri}'...")
        for servidor_nombre, session in self._candidatos_resource(uri):
            try:
                result = await session.read_resource(uri)
                texto = _extraer_texto_resource(result)
                if texto is not None:
                    logger.info(
                        f"[MCP RESOURCE READ | CONV: {conversacion_id}] "
                        f"Recibido desde '{servidor_nombre}' URI='{uri}' ({len(texto)} caracteres)."
                    )
                    return texto
            except Exception as e:
                logger.warning(
                    f"[MCP RESOURCE READ | CONV: {conversacion_id}] "
                    f"No se pudo leer '{uri}' en '{servidor_nombre}': {str(e)}"
                )
        return None

    async def obtener_prompt(
        self,
        nombre: str,
        argumentos: Optional[Dict[str, Any]],
        conversacion_id: str,
    ) -> Optional[str]:
        """
        Resuelve una plantilla Prompt MCP (`prompts/get`) en el servidor propietario.
        Nota del protocolo MCP: todos los valores de `arguments` deben viajar como strings.
        """
        entrada = self._mapa_prompt_a_servidor.get(nombre)
        if not entrada:
            logger.warning(f"[MCP PROMPT | CONV: {conversacion_id}] Prompt desconocido: '{nombre}'")
            return None

        servidor_nombre, session = entrada
        args_str: Dict[str, str] = {
            str(k): str(v) for k, v in (argumentos or {}).items() if v is not None
        }

        logger.info(
            f"[MCP CLIENT | CONV: {conversacion_id}] Solicitando prompts/get '{nombre}' "
            f"a '{servidor_nombre}' con args={json.dumps(args_str, ensure_ascii=False)}..."
        )
        try:
            prompt_result = await session.get_prompt(nombre, arguments=args_str or None)
            texto = _extraer_texto_prompt(prompt_result)
            logger.info(
                f"[MCP PROMPT GET | CONV: {conversacion_id}] "
                f"Prompt '{nombre}' resuelto correctamente desde '{servidor_nombre}'."
            )
            return texto
        except Exception as e:
            logger.error(
                f"[MCP PROMPT GET | CONV: {conversacion_id}] "
                f"Error al obtener prompt '{nombre}' en '{servidor_nombre}': {str(e)}"
            )
            return None


class McpRepository:
    """
    Capa de Repositorio que actúa como Cliente MCP.

    Lee la lista de servidores habilitados desde `mcp_servers.json` (ubicado por defecto
    en la raíz del proyecto o indicado por `MCP_SERVERS_CONFIG`), establece las sesiones
    MCP activas y expone métodos de descubrimiento y ejecución desacoplados.
    """

    DEFAULT_CONFIG_FILENAME = "mcp_servers.json"

    def __init__(
        self,
        config_path: Optional[Path | str] = None,
        servers_config: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self._project_root = Path(__file__).resolve().parents[2]
        self._servers_config_override = servers_config
        self._config_path = self._resolver_config_path(config_path)

    def _resolver_config_path(self, config_path: Optional[Path | str]) -> Path:
        raw = str(config_path) if config_path else os.environ.get("MCP_SERVERS_CONFIG", self.DEFAULT_CONFIG_FILENAME)
        path = Path(raw)
        if not path.is_absolute():
            path = self._project_root / path
        return path

    def cargar_configuracion_servidores(self) -> List[Dict[str, Any]]:
        """Carga la lista de servidores MCP habilitados desde memoria o desde `mcp_servers.json`."""
        if self._servers_config_override is not None:
            servidores = self._servers_config_override
        else:
            if not self._config_path.exists():
                raise McpRepositoryError(
                    f"No se encontró el archivo de configuración de servidores MCP en '{self._config_path}'."
                )
            try:
                data = json.loads(self._config_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                raise McpRepositoryError(f"Error al leer la configuración MCP '{self._config_path}': {str(e)}")

            servidores = data.get("servers", [])
            if not isinstance(servidores, list):
                raise McpRepositoryError("El campo 'servers' de la configuración MCP debe ser una lista.")

        habilitados = [s for s in servidores if s.get("habilitado", True)]
        logger.info(
            f"[MCP CONFIG] Cargados {len(habilitados)} servidor(es) MCP habilitado(s) "
            f"(fuente: {'memoria' if self._servers_config_override is not None else self._config_path.name})."
        )
        return habilitados

    def _construir_stdio_params(self, cfg: Dict[str, Any]) -> StdioServerParameters:
        """Construye los parámetros de subproceso para servidores configurados con transporte `stdio`."""
        command = str(cfg.get("command", "")).strip()
        if not command:
            raise McpRepositoryError(f"El servidor MCP '{cfg.get('nombre')}' requiere 'command' para transporte stdio.")

        # Resolver 'python' al intérprete del entorno virtual actual (compatibilidad Windows)
        if command.lower() in ("python", "python3"):
            command = sys.executable

        args = [str(a) for a in cfg.get("args", [])]
        cwd = cfg.get("cwd") or str(self._project_root)

        env_extra = cfg.get("env")
        env_final: Optional[Dict[str, str]] = None
        if isinstance(env_extra, dict) and env_extra:
            env_final = dict(os.environ)
            env_final.update({str(k): str(v) for k, v in env_extra.items()})

        return StdioServerParameters(
            command=command,
            args=args,
            env=env_final,
            cwd=cwd,
        )

    @asynccontextmanager
    async def conectar_servidores(self, conversacion_id: str) -> AsyncIterator[McpSessionContext]:
        """
        Gestor de contexto asíncrono que administra el ciclo de vida completo de la sesión MCP:
        1. Lee servidores habilitados en `mcp_servers.json`.
        2. Abre el canal de transporte (`streamable_http_client` o `stdio_client`) dentro de `AsyncExitStack`.
        3. Crea `ClientSession` y ejecuta el handshake JSON-RPC `initialize` + `notifications/initialized`.
        4. Descubre dinámicamente `tools/list`, `resources/list`, `resources/templates/list` y `prompts/list`.
        5. Entrega `McpSessionContext` al llamador y al finalizar cierra ordenadamente todas las sesiones.
        """
        servidores = self.cargar_configuracion_servidores()
        if not servidores:
            raise McpRepositoryError("No hay servidores MCP habilitados en la configuración.")

        ctx = McpSessionContext()
        errores_conexion: List[str] = []

        async with AsyncExitStack() as stack:
            conectados = 0

            for cfg in servidores:
                nombre = str(cfg.get("nombre") or "mcp-sin-nombre")
                transporte = str(cfg.get("transporte") or "streamable-http").strip().lower()

                try:
                    # 1. Apertura del transporte configurado
                    if transporte == "stdio":
                        params = self._construir_stdio_params(cfg)
                        logger.info(
                            f"[MCP CONNECT | CONV: {conversacion_id}] Abriendo transporte stdio "
                            f"con servidor '{nombre}' ({params.command} {' '.join(params.args)})..."
                        )
                        read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
                    elif transporte == "streamable-http":
                        url = str(cfg.get("url", "")).strip()
                        if not url:
                            raise McpRepositoryError(f"El servidor MCP '{nombre}' requiere 'url' para streamable-http.")
                        logger.info(
                            f"[MCP CONNECT | CONV: {conversacion_id}] Abriendo transporte Streamable HTTP "
                            f"con servidor '{nombre}' en {url}..."
                        )
                        # `streamable_http_client` negocia la sesión HTTP (header Mcp-Session-Id)
                        # y expone los canales asíncronos (read_stream, write_stream) de JSON-RPC 2.0.
                        streams = await stack.enter_async_context(streamable_http_client(url))
                        read_stream, write_stream = streams[0], streams[1]
                    else:
                        raise McpRepositoryError(f"Transporte MCP no soportado '{transporte}' en servidor '{nombre}'.")

                    # 2. Handshake de sesión MCP (JSON-RPC: initialize -> notifications/initialized)
                    session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
                    await session.initialize()
                    ctx.registrar_sesion(nombre, session)
                    logger.info(
                        f"[MCP HANDSHAKE | CONV: {conversacion_id}] Sesión JSON-RPC inicializada con '{nombre}'."
                    )

                    # 3. Descubrimiento dinámico de capacidades (Tools, Resources, Templates, Prompts)
                    tools_result = await session.list_tools()
                    for tool in tools_result.tools:
                        ctx.registrar_tool(nombre, session, tool)
                    num_tools = len(tools_result.tools)

                    num_resources = 0
                    try:
                        resources_result = await session.list_resources()
                        for resource in resources_result.resources:
                            ctx.registrar_resource(nombre, session, resource)
                        num_resources += len(resources_result.resources)
                    except Exception as e:
                        logger.debug(f"[{conversacion_id}] Servidor '{nombre}' sin list_resources: {e}")

                    try:
                        templates_result = await session.list_resource_templates()
                        for tpl in templates_result.resource_templates:
                            ctx.registrar_resource_template(nombre, session, tpl)
                        num_resources += len(templates_result.resource_templates)
                    except Exception as e:
                        logger.debug(f"[{conversacion_id}] Servidor '{nombre}' sin list_resource_templates: {e}")

                    num_prompts = 0
                    try:
                        prompts_result = await session.list_prompts()
                        for prompt in prompts_result.prompts:
                            ctx.registrar_prompt(nombre, session, prompt)
                        num_prompts = len(prompts_result.prompts)
                    except Exception as e:
                        logger.debug(f"[{conversacion_id}] Servidor '{nombre}' sin list_prompts: {e}")

                    conectados += 1
                    logger.info(
                        f"[MCP DISCOVERY | CONV: {conversacion_id}] Descubrimiento completado en '{nombre}' "
                        f"({transporte}): {num_tools} tool(s), {num_resources} resource(s)/plantilla(s), "
                        f"{num_prompts} prompt(s)."
                    )

                except Exception as e:
                    mensaje_err = f"Servidor '{nombre}' ({transporte}): {str(e)}"
                    errores_conexion.append(mensaje_err)
                    logger.warning(f"[MCP DISCOVERY | CONV: {conversacion_id}] No se pudo conectar {mensaje_err}")

            if conectados == 0:
                detalle = "; ".join(errores_conexion)
                raise McpRepositoryError(f"No se pudo conectar a ningún servidor MCP habilitado. Detalle: {detalle}")

            try:
                yield ctx
            finally:
                # Al salir del AsyncExitStack se cierran las sesiones ClientSession y en Streamable HTTP
                # se envía HTTP DELETE al servidor MCP para liberar el Mcp-Session-Id.
                logger.info(f"[MCP DISCONNECT | CONV: {conversacion_id}] Cerrando sesión(es) MCP activas.")

    def listar_tools_disponibles(self, conversacion_id: str = "discovery") -> List[Dict[str, Any]]:
        """Helper síncrono para consultar el catálogo de herramientas descubiertas por MCP."""
        async def _descubrir() -> List[Dict[str, Any]]:
            async with self.conectar_servidores(conversacion_id=conversacion_id) as mcp_ctx:
                return mcp_ctx.listar_tools_catalogo()

        return asyncio.run(_descubrir())

    def listar_resources_disponibles(self, conversacion_id: str = "discovery") -> List[Dict[str, Any]]:
        """Helper síncrono para consultar el catálogo de resources y plantillas MCP."""
        async def _descubrir() -> List[Dict[str, Any]]:
            async with self.conectar_servidores(conversacion_id=conversacion_id) as mcp_ctx:
                return mcp_ctx.listar_resources_catalogo()

        return asyncio.run(_descubrir())

    def listar_prompts_disponibles(self, conversacion_id: str = "discovery") -> List[Dict[str, Any]]:
        """Helper síncrono para consultar el catálogo de prompts MCP."""
        async def _descubrir() -> List[Dict[str, Any]]:
            async with self.conectar_servidores(conversacion_id=conversacion_id) as mcp_ctx:
                return mcp_ctx.listar_prompts_catalogo()

        return asyncio.run(_descubrir())
