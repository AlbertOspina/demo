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
        try:
            return self.mcp_repository.listar_tools_disponibles(conversacion_id=conversacion_id)
        except McpRepositoryError as e:
            raise GeminiServiceError(str(e))

    def listar_resources_mcp(self, conversacion_id: str = "discovery") -> List[Dict[str, Any]]:
        """Descubre y retorna el catálogo actual de resources y plantillas URI MCP."""
        try:
            return self.mcp_repository.listar_resources_disponibles(conversacion_id=conversacion_id)
        except McpRepositoryError as e:
            raise GeminiServiceError(str(e))

    def listar_prompts_mcp(self, conversacion_id: str = "discovery") -> List[Dict[str, Any]]:
        """Descubre y retorna el catálogo actual de prompts reutilizables MCP."""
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
        """
        Orquesta el ciclo ReAct con la API de Gemini apoyado en las tres primitivas MCP:
        1. Conecta a los servidores MCP habilitados y descubre Tools, Resources y Prompts.
        2. Lee determinísticamente los Resources normativos (y perfil si hay cliente_id) e inyecta en systemInstruction.
        3. Si se indica prompt_mcp, resuelve la plantilla Prompt y la integra al mensaje del usuario.
        4. Ejecuta el bucle de Function Calling delegando cada tool al servidor MCP propietario.
        """
        herramientas_utilizadas: List[Dict[str, Any]] = []
        recursos_inyectados: List[str] = []
        max_iteraciones = 5
        iteracion = 0

        try:
            async with self.mcp_repository.conectar_servidores(conversacion_id=conversacion_id) as mcp_ctx:
                tools = mcp_ctx.obtener_tools_gemini()

                # Lectura determinista del Resource normativo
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

                # Resolución opcional de plantilla Prompt MCP
                texto_prompt_mcp: Optional[str] = None
                mensaje_usuario = mensaje.strip()
                if prompt_mcp:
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

                contents: List[Dict[str, Any]] = [
                    {
                        "role": "user",
                        "parts": [{"text": mensaje_usuario}],
                    }
                ]

                while iteracion < max_iteraciones:
                    iteracion += 1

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

                    contents.append(content)

                    tool_calls = [p.get("functionCall") for p in parts if "functionCall" in p]

                    if not tool_calls:
                        textos = [p.get("text", "") for p in parts if "text" in p]
                        respuesta_final = "\n".join(textos).strip()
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
        """Punto de entrada síncrono para procesar consultas desde la capa Controller."""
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
