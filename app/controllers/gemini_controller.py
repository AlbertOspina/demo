import uuid
from typing import Optional
from flask import Blueprint, request, jsonify, Response
from app.services.gemini_service import GeminiService, GeminiServiceError
from app.models import ResponseDTO
from app.middlewares import requiere_autenticacion


class GeminiController:
    """
    Capa de Controlador para las consultas asistidas por la IA de Gemini.
    Gestiona los endpoints REST, asegura el ID de conversación y responde con ResponseDTO.
    """

    def __init__(self, service: Optional[GeminiService] = None):
        self.service = service or GeminiService()

    def consultar(self) -> Response:
        """POST /api/gemini/consulta y POST /api/consultar - Consulta en lenguaje natural."""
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

        conversacion_id = str(datos.get("conversacion_id") or f"conv-{uuid.uuid4().hex[:8]}").strip()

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
            return jsonify(response_dto.to_dict()), 200

        except GeminiServiceError as e:
            response_dto.code = 500
            response_dto.message = str(e)
            return jsonify(response_dto.to_dict()), 500
        except Exception as e:
            response_dto.code = 500
            response_dto.message = f"Error no controlado al procesar consulta: {str(e)}"
            return jsonify(response_dto.to_dict()), 500

    def listar_tools(self) -> Response:
        """GET /api/gemini/tools - Lista las herramientas descubiertas dinámicamente vía MCP."""
        response_dto = ResponseDTO(code=200, message="Ok", data=None, total=None)
        conversacion_id = f"tools-{uuid.uuid4().hex[:8]}"

        try:
            tools = self.service.listar_tools_mcp(conversacion_id=conversacion_id)
            response_dto.data = tools
            response_dto.total = len(tools)
            response_dto.message = "Herramientas MCP descubiertas correctamente."
            return jsonify(response_dto.to_dict()), 200
        except GeminiServiceError as e:
            response_dto.code = 500
            response_dto.message = str(e)
            return jsonify(response_dto.to_dict()), 500
        except Exception as e:
            response_dto.code = 500
            response_dto.message = f"Error no controlado al descubrir tools MCP: {str(e)}"
            return jsonify(response_dto.to_dict()), 500

    def listar_resources(self) -> Response:
        """GET /api/gemini/resources - Lista los resources y plantillas URI descubiertos vía MCP."""
        response_dto = ResponseDTO(code=200, message="Ok", data=None, total=None)
        conversacion_id = f"resources-{uuid.uuid4().hex[:8]}"

        try:
            resources = self.service.listar_resources_mcp(conversacion_id=conversacion_id)
            response_dto.data = resources
            response_dto.total = len(resources)
            response_dto.message = "Resources MCP descubiertos correctamente."
            return jsonify(response_dto.to_dict()), 200
        except GeminiServiceError as e:
            response_dto.code = 500
            response_dto.message = str(e)
            return jsonify(response_dto.to_dict()), 500
        except Exception as e:
            response_dto.code = 500
            response_dto.message = f"Error no controlado al descubrir resources MCP: {str(e)}"
            return jsonify(response_dto.to_dict()), 500

    def listar_prompts(self) -> Response:
        """GET /api/gemini/prompts - Lista los prompts reutilizables descubiertos vía MCP."""
        response_dto = ResponseDTO(code=200, message="Ok", data=None, total=None)
        conversacion_id = f"prompts-{uuid.uuid4().hex[:8]}"

        try:
            prompts = self.service.listar_prompts_mcp(conversacion_id=conversacion_id)
            response_dto.data = prompts
            response_dto.total = len(prompts)
            response_dto.message = "Prompts MCP descubiertos correctamente."
            return jsonify(response_dto.to_dict()), 200
        except GeminiServiceError as e:
            response_dto.code = 500
            response_dto.message = str(e)
            return jsonify(response_dto.to_dict()), 500
        except Exception as e:
            response_dto.code = 500
            response_dto.message = f"Error no controlado al descubrir prompts MCP: {str(e)}"
            return jsonify(response_dto.to_dict()), 500


def registrar_rutas_gemini(controller: Optional[GeminiController] = None) -> Blueprint:
    """Crea y registra las rutas HTTP bajo /api/gemini con los métodos de GeminiController."""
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

