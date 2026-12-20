import os
import logging
from flask import Flask, jsonify
from dotenv import load_dotenv
from app.controllers import GeminiController, registrar_rutas_gemini
from app.models import ResponseDTO

# Configuración de logging detallado para la aplicación y llamadas a la IA
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("app.main")


def create_app() -> Flask:
    """Fábrica de la aplicación web Flask."""
    # Cargar variables de entorno desde archivo .env si existe (sin DATABASE_URL)
    load_dotenv()

    app = Flask(__name__)

    # Registrar el Blueprint del controlador de Gemini (IA ReAct + Cliente MCP)
    app.register_blueprint(registrar_rutas_gemini(GeminiController()))

    # Ruta raíz informativa con la documentación de los endpoints
    @app.route("/", methods=["GET"])
    def index():
        response_dto = ResponseDTO(
            code=200,
            message="Ok",
            data={
                "aplicacion": "API REST de Gestión de Clientes con Gemini y MCP Server (PoC)",
                "arquitectura": "Por capas / MVC (Controlador -> Servicio -> Repositorio -> Modelo)",
                "transporte_mcp": "Streamable HTTP (JSON-RPC 2.0) -> http://127.0.0.1:7001/mcp",
                "persistencia_mcp": "MariaDB aislada exclusivamente en mcp_server/",
                "endpoints": {
                    "POST /api/gemini/consulta": "Consultar al agente ReAct (Gemini + MCP: Tools, Resources, Prompts)",
                    "GET /api/gemini/tools": "Listar herramientas descubiertas dinámicamente vía MCP",
                    "GET /api/gemini/resources": "Listar resources y plantillas URI descubiertos vía MCP",
                    "GET /api/gemini/prompts": "Listar prompts reutilizables descubiertos vía MCP",
                },
                "estado": "activo"
            },
            total=None
        )
        return jsonify(response_dto.to_dict()), 200

    # Manejo de rutas inexistentes (404)
    @app.errorhandler(404)
    def ruta_no_encontrada(error):
        response_dto = ResponseDTO(
            code=404,
            message="Recurso no encontrado. Consulte GET / para ver los endpoints disponibles.",
            data=None,
            total=None
        )
        return jsonify(response_dto.to_dict()), 404

    # Manejo de errores internos del servidor (500)
    @app.errorhandler(500)
    def error_servidor(error):
        response_dto = ResponseDTO(
            code=500,
            message="Error interno del servidor.",
            data=None,
            total=None
        )
        return jsonify(response_dto.to_dict()), 500

    return app


if __name__ == "__main__":
    app = create_app()
    puerto = int(os.environ.get("PORT", 7000))
    print(f"[*] Iniciando backend REST/MVC en http://localhost:{puerto}")
    print("[*] Asegúrate de tener el MCP Server corriendo en http://127.0.0.1:7001/mcp")
    print("[*] Presione CTRL+C para detener el servidor.")
    app.run(host="0.0.0.0", port=puerto, debug=False)
