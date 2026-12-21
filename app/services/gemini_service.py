"""
Capa de Servicio: Orquestador ReAct (Reasoning and Acting) con Gemini y MCP.

Coordina el flujo completo de una consulta sin acoplarse a detalles de red HTTP
ni a la base de datos MariaDB:
1. Abre sesión con los servidores MCP mediante `McpRepository` (descubrimiento).
2. Inyecta determinísticamente Resources normativos en `systemInstruction`.
3. Resuelve opcionalmente una plantilla Prompt MCP (`prompts/get`).
4. Ejecuta el bucle ReAct con `GeminiRepository`: envía `tools`, intercepta `functionCall`,
   delega su ejecución al MCP Server (`tools/call`) y devuelve `functionResponse` a Gemini
   hasta obtener la respuesta final en lenguaje natural.
"""
import asyncio
import logging
from typing import Any, Dict, List, Optional

from app.repositories.gemini_repository import GeminiRepository, GeminiRepositoryError
from app.repositories.mcp_repository import McpRepository, McpRepositoryError

logger = logging.getLogger("gemini.ia")

URI_POLITICAS_DESCUENTOS = "clientes://politicas/descuentos"


class GeminiServiceError(Exception):
    """Excepción para errores de lógica de negocio en la capa de Gemini."""
    pass


class GeminiService:
    """
    Capa de Servicio para la orquestación de consultas ReAct con la IA de Gemini
    utilizando un Cliente MCP (McpRepository) para explotar Tools, Resources y Prompts.
    """

    def __init__(
        self,
        gemini_repository: Optional[GeminiRepository] = None,
        mcp_repository: Optional[McpRepository] = None,
    ):
        self.gemini_repository = gemini_repository or GeminiRepository()
        self.mcp_repository = mcp_repository or McpRepository()

    def listar_tools_mcp(self, conversacion_id: str = "discovery") -> List[Dict[str, Any]]:
        """Descubre y retorna el catálogo actual de herramientas expuestas por los servidores MCP."""
        logger.info(f"[SERVICE | CONV: {conversacion_id}] Iniciando descubrimiento de Tools MCP...")
        try:
            return self.mcp_repository.listar_tools_disponibles(conversacion_id=conversacion_id)
        except McpRepositoryError as e:
            raise GeminiServiceError(str(e))

    def listar_resources_mcp(self, conversacion_id: str = "discovery") -> List[Dict[str, Any]]:
        """Descubre y retorna el catálogo actual de resources y plantillas URI MCP."""
        logger.info(f"[SERVICE | CONV: {conversacion_id}] Iniciando descubrimiento de Resources MCP...")
        try:
            return self.mcp_repository.listar_resources_disponibles(conversacion_id=conversacion_id)
        except McpRepositoryError as e:
            raise GeminiServiceError(str(e))

    def listar_prompts_mcp(self, conversacion_id: str = "discovery") -> List[Dict[str, Any]]:
        """Descubre y retorna el catálogo actual de prompts reutilizables MCP."""
        logger.info(f"[SERVICE | CONV: {conversacion_id}] Iniciando descubrimiento de Prompts MCP...")
        try:
            return self.mcp_repository.listar_prompts_disponibles(conversacion_id=conversacion_id)
        except McpRepositoryError as e:
            raise GeminiServiceError(str(e))

    async def _procesar_consulta_async(
        self,
        mensaje: str,
        conversacion_id: str,
        cliente_id: Optional[int] = None,
        prompt_mcp: Optional[str] = None,
        prompt_args: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Ejecuta el ciclo ReAct completo manteniendo abierta la sesión MCP durante toda la consulta."""
        herramientas_utilizadas: List[Dict[str, Any]] = []
        recursos_inyectados: List[str] = []
        max_iteraciones = 5
        iteracion = 0

        logger.info(
            f"[PASO 1/5 | CONV: {conversacion_id}] Conectando al/los servidor(es) MCP y "
            f"descubriendo capacidades (cliente_id={cliente_id}, prompt_mcp={prompt_mcp})..."
        )

        try:
            # La sesión MCP permanece viva mientras se leen Resources, se resuelven Prompts
            # y se ejecutan todas las iteraciones del bucle ReAct con Gemini.
            async with self.mcp_repository.conectar_servidores(conversacion_id=conversacion_id) as mcp_ctx:
                tools = mcp_ctx.obtener_tools_gemini()
                total_decls = len(tools[0]["function_declarations"]) if tools else 0
                logger.info(
                    f"[PASO 1/5 | CONV: {conversacion_id}] Descubrimiento listo: "
                    f"{total_decls} tool(s) adaptada(s) al esquema de Gemini."
                )

                # PASO 2: Lectura determinista de Resources MCP antes de llamar al LLM.
                # Esto garantiza que las políticas comerciales viajen siempre en `systemInstruction`
                # sin depender de que el modelo decida consultarlas por su cuenta.
                logger.info(
                    f"[PASO 2/5 | CONV: {conversacion_id}] Leyendo Resources MCP para construir systemInstruction..."
                )
                partes_instruccion: List[str] = [
                    "Eres el asesor de operaciones y cobranza de la empresa. "
                    "Responde siempre en español de forma clara, precisa y profesional "
                    "basándote en la información obtenida mediante las herramientas MCP."
                ]

                texto_politicas = await mcp_ctx.leer_recurso(URI_POLITICAS_DESCUENTOS, conversacion_id=conversacion_id)
                if texto_politicas:
                    recursos_inyectados.append(URI_POLITICAS_DESCUENTOS)
                    partes_instruccion.append(f"Directrices de gobernanza obligatorias:\n{texto_politicas}")

                if cliente_id is not None:
                    uri_perfil = f"clientes://{cliente_id}/perfil"
                    texto_perfil = await mcp_ctx.leer_recurso(uri_perfil, conversacion_id=conversacion_id)
                    if texto_perfil:
                        recursos_inyectados.append(uri_perfil)
                        partes_instruccion.append(f"Ficha actual del cliente:\n{texto_perfil}")

                instruccion_sistema = "\n\n".join(partes_instruccion)
                logger.info(
                    f"[PASO 2/5 | CONV: {conversacion_id}] Contexto normativo construido con "
                    f"{len(recursos_inyectados)} resource(s): {recursos_inyectados}"
                )

                # PASO 3: Resolución opcional de una plantilla Prompt MCP (`prompts/get`)
                texto_prompt_mcp: Optional[str] = None
                mensaje_usuario = mensaje.strip()
                if prompt_mcp:
                    logger.info(
                        f"[PASO 3/5 | CONV: {conversacion_id}] Resolviendo plantilla Prompt MCP '{prompt_mcp}'..."
                    )
                    args_resueltos = dict(prompt_args or {})
                    if cliente_id is not None and "cliente_id" not in args_resueltos:
                        args_resueltos["cliente_id"] = cliente_id
                    texto_prompt_mcp = await mcp_ctx.obtener_prompt(
                        prompt_mcp,
                        argumentos=args_resueltos,
                        conversacion_id=conversacion_id,
                    )
                    if not texto_prompt_mcp:
                        raise GeminiServiceError(f"No se pudo resolver el prompt MCP '{prompt_mcp}'.")
                    if mensaje_usuario:
                        mensaje_usuario = f"{texto_prompt_mcp}\n\nInstrucción adicional: {mensaje_usuario}"
                    else:
                        mensaje_usuario = texto_prompt_mcp
                else:
                    logger.info(
                        f"[PASO 3/5 | CONV: {conversacion_id}] Sin plantilla Prompt MCP; usando mensaje directo del usuario."
                    )

                contents: List[Dict[str, Any]] = [
                    {
                        "role": "user",
                        "parts": [{"text": mensaje_usuario}],
                    }
                ]

                # PASO 4 y 5: Bucle ReAct entre Gemini y el MCP Server
                while iteracion < max_iteraciones:
                    iteracion += 1
                    logger.info(
                        f"[PASO 4/5 | CONV: {conversacion_id}] Iteración ReAct {iteracion}/{max_iteraciones}: "
                        f"enviando contexto y tools a Gemini..."
                    )

                    payload: Dict[str, Any] = {
                        "contents": contents,
                        "systemInstruction": {
                            "parts": [{"text": instruccion_sistema}],
                        },
                    }
                    if tools:
                        payload["tools"] = tools

                    try:
                        response_gemini = self.gemini_repository.generar_contenido(
                            payload,
                            conversacion_id=conversacion_id,
                        )
                    except GeminiRepositoryError as e:
                        raise GeminiServiceError(str(e))

                    candidates = response_gemini.get("candidates", [])
                    if not candidates:
                        raise GeminiServiceError("La API de Gemini no devolvió ningún candidato de respuesta.")

                    candidate = candidates[0]
                    content = candidate.get("content", {})
                    parts = content.get("parts", [])

                    # Conservar la respuesta del modelo en el historial para mantener continuidad del bucle ReAct
                    contents.append(content)

                    tool_calls = [p.get("functionCall") for p in parts if "functionCall" in p]

                    if not tool_calls:
                        # Gemini decidió que ya tiene suficiente contexto y devolvió la respuesta final en texto
                        textos = [p.get("text", "") for p in parts if "text" in p]
                        respuesta_final = "\n".join(textos).strip()
                        logger.info(
                            f"[PASO 5/5 | CONV: {conversacion_id}] Respuesta final generada por Gemini "
                            f"en {iteracion} iteración(es) usando {len(herramientas_utilizadas)} tool(s) MCP."
                        )
                        return {
                            "conversacion_id": conversacion_id,
                            "mensaje": mensaje_usuario,
                            "respuesta": respuesta_final,
                            "cliente_relacionado": cliente_id,
                            "recursos_inyectados": recursos_inyectados,
                            "prompt_utilizado": prompt_mcp,
                            "herramientas_utilizadas": herramientas_utilizadas,
                            "total_herramientas": len(herramientas_utilizadas),
                        }

                    # Gemini solicitó una o más herramientas -> enrutarlas al MCP Server vía `tools/call`
                    logger.info(
                        f"[PASO 4/5 | CONV: {conversacion_id}] Gemini solicitó {len(tool_calls)} "
                        f"herramienta(s): {[tc.get('name') for tc in tool_calls]}. Delegando al MCP Server..."
                    )
                    function_response_parts = []
                    for tc in tool_calls:
                        fn_name = tc.get("name", "")
                        fn_args = tc.get("args", {}) or {}
                        servidor_mcp = mcp_ctx.obtener_servidor_de_tool(fn_name)

                        resultado = await mcp_ctx.ejecutar_tool(
                            fn_name,
                            fn_args,
                            conversacion_id=conversacion_id,
                        )
                        herramientas_utilizadas.append({
                            "nombre": fn_name,
                            "servidor_mcp": servidor_mcp,
                            "argumentos": fn_args,
                            "resultado": resultado,
                        })

                        function_response_parts.append({
                            "functionResponse": {
                                "name": fn_name,
                                "response": {
                                    "name": fn_name,
                                    "content": resultado,
                                },
                            }
                        })

                    # Reinyectar el resultado de las tools MCP al historial para la siguiente iteración ReAct
                    contents.append({
                        "role": "user",
                        "parts": function_response_parts,
                    })

                raise GeminiServiceError("Se excedió el número máximo de ciclos de llamadas a herramientas (tools).")

        except McpRepositoryError as e:
            raise GeminiServiceError(str(e))

    def procesar_consulta(
        self,
        mensaje: str,
        conversacion_id: str,
        cliente_id: Optional[int] = None,
        prompt_mcp: Optional[str] = None,
        prompt_args: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Punto de entrada síncrono invocado por Flask (ejecuta el flujo asíncrono MCP con asyncio.run)."""
        if (not mensaje or not mensaje.strip()) and not prompt_mcp:
            raise GeminiServiceError("El mensaje de consulta no puede estar vacío si no se indica 'prompt_mcp'.")

        return asyncio.run(
            self._procesar_consulta_async(
                mensaje=mensaje or "",
                conversacion_id=conversacion_id,
                cliente_id=cliente_id,
                prompt_mcp=prompt_mcp,
                prompt_args=prompt_args,
            )
        )
