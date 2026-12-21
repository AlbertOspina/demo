"""
Capa de Controlador REST (MVC): Endpoints del flujo Gemini + MCP.

Recibe las peticiones HTTP autenticadas (cabecera `Demo-Api-Auth`), valida el contrato
de entrada JSON, genera un `conversacion_id` para correlacionar todos los logs del flujo
(Controller -> Service -> MCP Client -> MCP Server -> Gemini) y devuelve `ResponseDTO`.
"""
import logging
import uuid
from typing import Optional
from flask import Blueprint, request, jsonify, Response
from app.services.gemini_service import GeminiService, GeminiServiceError
from app.models import ResponseDTO
from app.middlewares import requiere_autenticacion

logger = logging.getLogger("app.controller.gemini")


class GeminiController:
    """
    Capa de Controlador para las consultas asistidas por la IA de Gemini.
    Gestiona los endpoints REST, asegura el ID de conversación y responde con ResponseDTO.
    """

    def __init__(self, service: Optional[GeminiService] = None):
        self.service = service or GeminiService()

    def consultar(self) -> Response:
        """POST /api/gemini/consulta - Consulta en lenguaje natural asistida por Gemini y MCP."""
        response_dto = ResponseDTO(
            code=200,
            message="Ok",
            data=None,
            total=None
        )

        datos = request.get_json(silent=True)
        if not datos or not isinstance(datos, dict):
            response_dto.code = 400
            response_dto.message = "El cuerpo de la petición debe ser un objeto JSON válido con el campo 'mensaje' o 'prompt_mcp'."
            return jsonify(response_dto.to_dict()), 400

        mensaje = str(datos.get("mensaje") or "").strip()
        prompt_mcp = datos.get("prompt_mcp")
        prompt_mcp = str(prompt_mcp).strip() if prompt_mcp else None
        prompt_args = datos.get("prompt_args")

        if prompt_args is not None and not isinstance(prompt_args, dict):
            response_dto.code = 400
            response_dto.message = "El campo 'prompt_args' debe ser un objeto JSON."
            return jsonify(response_dto.to_dict()), 400

        if not mensaje and not prompt_mcp:
            response_dto.code = 400
            response_dto.message = "El campo 'mensaje' es obligatorio y no puede estar vacío (a menos que se envíe 'prompt_mcp')."
            return jsonify(response_dto.to_dict()), 400

        cliente_id_raw = datos.get("cliente_id")
        cliente_id: Optional[int] = None
        if cliente_id_raw is not None and str(cliente_id_raw).strip() != "":
            try:
                cliente_id = int(cliente_id_raw)
            except (TypeError, ValueError):
                response_dto.code = 400
                response_dto.message = "El campo 'cliente_id' debe ser un número entero válido."
                return jsonify(response_dto.to_dict()), 400

        # Identificador único de trazabilidad que se propaga a todas las capas del flujo
        conversacion_id = str(datos.get("conversacion_id") or f"conv-{uuid.uuid4().hex[:8]}").strip()
        logger.info(
            f"[HTTP IN | CONV: {conversacion_id}] POST /api/gemini/consulta recibido "
            f"(cliente_id={cliente_id}, prompt_mcp={prompt_mcp})"
        )

        try:
            resultado = self.service.procesar_consulta(
                mensaje=mensaje,
                conversacion_id=conversacion_id,
                cliente_id=cliente_id,
                prompt_mcp=prompt_mcp,
                prompt_args=prompt_args,
            )
            response_dto.data = resultado
            response_dto.message = "Consulta procesada correctamente por la IA."
            logger.info(f"[HTTP OUT | CONV: {conversacion_id}] Respondiendo 200 OK al cliente HTTP.")
            return jsonify(response_dto.to_dict()), 200

        except GeminiServiceError as e:
            logger.error(f"[HTTP OUT | CONV: {conversacion_id}] Error controlado (500): {e}")
            response_dto.code = 500
            response_dto.message = str(e)
            return jsonify(response_dto.to_dict()), 500
        except Exception as e:
            logger.exception(f"[HTTP OUT | CONV: {conversacion_id}] Error no controlado (500): {e}")
            response_dto.code = 500
            response_dto.message = f"Error no controlado al procesar consulta: {str(e)}"
            return jsonify(response_dto.to_dict()), 500

    def listar_tools(self) -> Response:
        """GET /api/gemini/tools - Lista las herramientas descubiertas dinámicamente vía MCP."""
        response_dto = ResponseDTO(code=200, message="Ok", data=None, total=None)
        conversacion_id = f"tools-{uuid.uuid4().hex[:8]}"
        logger.info(f"[HTTP IN | CONV: {conversacion_id}] GET /api/gemini/tools")

        try:
            tools = self.service.listar_tools_mcp(conversacion_id=conversacion_id)
            response_dto.data = tools
            response_dto.total = len(tools)
            response_dto.message = "Herramientas MCP descubiertas correctamente."
            logger.info(f"[HTTP OUT | CONV: {conversacion_id}] Devueltas {len(tools)} tool(s) MCP.")
            return jsonify(response_dto.to_dict()), 200
        except GeminiServiceError as e:
            logger.error(f"[HTTP OUT | CONV: {conversacion_id}] Error al descubrir tools: {e}")
            response_dto.code = 500
            response_dto.message = str(e)
            return jsonify(response_dto.to_dict()), 500
        except Exception as e:
            logger.exception(f"[HTTP OUT | CONV: {conversacion_id}] Error no controlado: {e}")
            response_dto.code = 500
            response_dto.message = f"Error no controlado al descubrir tools MCP: {str(e)}"
            return jsonify(response_dto.to_dict()), 500

    def listar_resources(self) -> Response:
        """GET /api/gemini/resources - Lista los resources y plantillas URI descubiertos vía MCP."""
        response_dto = ResponseDTO(code=200, message="Ok", data=None, total=None)
        conversacion_id = f"resources-{uuid.uuid4().hex[:8]}"
        logger.info(f"[HTTP IN | CONV: {conversacion_id}] GET /api/gemini/resources")

        try:
            resources = self.service.listar_resources_mcp(conversacion_id=conversacion_id)
            response_dto.data = resources
            response_dto.total = len(resources)
            response_dto.message = "Resources MCP descubiertos correctamente."
            logger.info(f"[HTTP OUT | CONV: {conversacion_id}] Devueltos {len(resources)} resource(s) MCP.")
            return jsonify(response_dto.to_dict()), 200
        except GeminiServiceError as e:
            logger.error(f"[HTTP OUT | CONV: {conversacion_id}] Error al descubrir resources: {e}")
            response_dto.code = 500
            response_dto.message = str(e)
            return jsonify(response_dto.to_dict()), 500
        except Exception as e:
            logger.exception(f"[HTTP OUT | CONV: {conversacion_id}] Error no controlado: {e}")
            response_dto.code = 500
            response_dto.message = f"Error no controlado al descubrir resources MCP: {str(e)}"
            return jsonify(response_dto.to_dict()), 500

    def listar_prompts(self) -> Response:
        """GET /api/gemini/prompts - Lista los prompts reutilizables descubiertos vía MCP."""
        response_dto = ResponseDTO(code=200, message="Ok", data=None, total=None)
        conversacion_id = f"prompts-{uuid.uuid4().hex[:8]}"
        logger.info(f"[HTTP IN | CONV: {conversacion_id}] GET /api/gemini/prompts")

        try:
            prompts = self.service.listar_prompts_mcp(conversacion_id=conversacion_id)
            response_dto.data = prompts
            response_dto.total = len(prompts)
            response_dto.message = "Prompts MCP descubiertos correctamente."
            logger.info(f"[HTTP OUT | CONV: {conversacion_id}] Devueltos {len(prompts)} prompt(s) MCP.")
            return jsonify(response_dto.to_dict()), 200
        except GeminiServiceError as e:
            logger.error(f"[HTTP OUT | CONV: {conversacion_id}] Error al descubrir prompts: {e}")
            response_dto.code = 500
            response_dto.message = str(e)
            return jsonify(response_dto.to_dict()), 500
        except Exception as e:
            logger.exception(f"[HTTP OUT | CONV: {conversacion_id}] Error no controlado: {e}")
            response_dto.code = 500
            response_dto.message = f"Error no controlado al descubrir prompts MCP: {str(e)}"
            return jsonify(response_dto.to_dict()), 500


def registrar_rutas_gemini(controller: Optional[GeminiController] = None) -> Blueprint:
    """Crea y registra las rutas HTTP bajo `/api/gemini` protegidas por `Demo-Api-Auth`."""
    ctrl = controller or GeminiController()
    bp = Blueprint(f"gemini_{id(ctrl)}", __name__, url_prefix="/api/gemini")

    @bp.route("/consulta", methods=["POST"])
    @requiere_autenticacion
    def consulta():
        return ctrl.consultar()

    @bp.route("/tools", methods=["GET"])
    @requiere_autenticacion
    def tools():
        return ctrl.listar_tools()

    @bp.route("/resources", methods=["GET"])
    @requiere_autenticacion
    def resources():
        return ctrl.listar_resources()

    @bp.route("/prompts", methods=["GET"])
    @requiere_autenticacion
    def prompts():
        return ctrl.listar_prompts()

    return bp
