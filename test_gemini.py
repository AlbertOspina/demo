"""
Pruebas automatizadas para la integración de Gemini con arquitectura por capas/MVC
y el MCP Server aislado (mcp_server/server.py) por transporte Streamable HTTP.

Levanta el servidor MCP real en un puerto de prueba (127.0.0.1:7099/mcp) respaldado
por una copia temporal de database/seed_clientes.json vía MCP_TEST_DB_JSON para no
tocar la base de datos MariaDB real ni consumir cuota de la API de Gemini.
"""
import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
import requests
from flask import Flask

from main import create_app
from app.middlewares.auth import AUTH_ENV_VAR, AUTH_HEADER_NAME
from app.repositories.gemini_repository import GeminiRepository
from app.repositories.mcp_repository import McpRepository, sanitizar_schema_gemini
from app.services.gemini_service import GeminiService, URI_POLITICAS_DESCUENTOS
from app.controllers.gemini_controller import (
    GeminiController,
    registrar_rutas_gemini,
)

TEST_PORT = 7099
TEST_MCP_URL = f"http://127.0.0.1:{TEST_PORT}/mcp"


class MockGeminiRepository(GeminiRepository):
    """Repositorio mock que simula las respuestas de Gemini y registra cada payload."""

    def __init__(self):
        super().__init__(api_key="fake_key_for_test")
        self.llamadas = []
        self._tool_siguiente = None

    def programar_tool(self, nombre: str, args: dict):
        self._tool_siguiente = (nombre, args)

    def generar_contenido(self, payload, conversacion_id):
        self.llamadas.append({
            "payload": payload,
            "conversacion_id": conversacion_id,
        })

        contents = payload.get("contents", [])
        ultimo_mensaje = contents[-1]
        parts = ultimo_mensaje.get("parts", [])

        # Si ya recibimos functionResponse, devolver respuesta final coherente
        for p in parts:
            if "functionResponse" in p:
                fr = p["functionResponse"]
                contenido = fr["response"]["content"]
                if isinstance(contenido, dict) and "error" in contenido:
                    texto = f"No se encontró información: {contenido['error']}"
                elif isinstance(contenido, dict) and contenido.get("estado") == "MOROSO":
                    texto = (
                        f"El cliente {contenido.get('nombre')} está MOROSO "
                        f"(saldo {contenido.get('saldo')}, mora {contenido.get('dias_mora')} días). "
                        "Según la política comercial de descuentos, está PROHIBIDO otorgar descuento."
                    )
                else:
                    texto = f"Resultado obtenido vía MCP ({fr['name']}): {contenido}"

                return {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"text": texto}],
                            }
                        }
                    ]
                }

        # Primera iteración: solicitar llamada a la tool programada
        nombre_tool, args_tool = self._tool_siguiente or ("obtener_cliente", {"cliente_id": 1})
        return {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {
                                "functionCall": {
                                    "name": nombre_tool,
                                    "args": args_tool,
                                }
                            }
                        ],
                    }
                }
            ]
        }


def _esperar_servidor_mcp(url: str, timeout_s: float = 15.0) -> None:
    """Espera a que el puerto HTTP del MCP Server acepte conexiones."""
    inicio = time.time()
    while time.time() - inicio < timeout_s:
        try:
            resp = requests.get(url, timeout=1.0)
            if resp.status_code in (200, 400, 404, 405, 406):
                return
        except requests.RequestException:
            time.sleep(0.25)
    raise RuntimeError(f"El MCP Server de pruebas no respondió en {url} dentro de {timeout_s}s.")


def test_sanitizar_schema_gemini():
    print("\n=== 0. Probando sanitización de JSON Schema MCP -> Gemini ===")
    schema_mcp = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ObtenerClienteArgs",
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "cliente_id": {
                "title": "Cliente Id",
                "type": "integer",
                "description": "ID del cliente",
            }
        },
        "required": ["cliente_id"],
    }
    limpio = sanitizar_schema_gemini(schema_mcp)
    assert limpio["type"] == "OBJECT"
    assert "$schema" not in limpio
    assert "title" not in limpio
    assert "additionalProperties" not in limpio
    assert limpio["properties"]["cliente_id"]["type"] == "INTEGER"
    assert "title" not in limpio["properties"]["cliente_id"]
    print("  [OK] Schema MCP sanitizado correctamente para Gemini.")


def test_gemini_capas_y_mcp_streamable_http():
    project_root = Path(__file__).resolve().parent
    seed_src = project_root / "database" / "seed_clientes.json"
    seed_tmp = project_root / "database" / "_tmp_test_seed.json"
    shutil.copy2(seed_src, seed_tmp)

    env = dict(os.environ)
    env["MCP_TEST_DB_JSON"] = str(seed_tmp)
    env["PYTHONUNBUFFERED"] = "1"

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "mcp_server.server",
            "--transport",
            "streamable-http",
            "--host",
            "127.0.0.1",
            "--port",
            str(TEST_PORT),
        ],
        cwd=str(project_root),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        print(f"\n=== 1. Iniciando MCP Server real por Streamable HTTP ({TEST_MCP_URL}) ===")
        _esperar_servidor_mcp(TEST_MCP_URL)
        print("  [OK] MCP Server levantado y escuchando.")

        mcp_repo = McpRepository(
            servers_config=[
                {
                    "nombre": "clientes-mcp",
                    "transporte": "streamable-http",
                    "url": TEST_MCP_URL,
                    "habilitado": True,
                }
            ]
        )
        mock_gemini_repo = MockGeminiRepository()
        gemini_service = GeminiService(
            gemini_repository=mock_gemini_repo,
            mcp_repository=mcp_repo,
        )
        gemini_controller = GeminiController(service=gemini_service)

        # 2. Descubrimiento de Tools, Resources y Prompts
        print("\n=== 2. Probando descubrimiento dinámico de las 3 primitivas MCP ===")
        tools = gemini_service.listar_tools_mcp(conversacion_id="test-tools")
        nombres_tools = {t["nombre"] for t in tools}
        assert {
            "obtener_cliente",
            "listar_clientes_morosos",
            "actualizar_estado_cliente",
            "buscar_clientes",
        }.issubset(nombres_tools)
        print(f"  [OK] {len(tools)} Tools descubiertas: {sorted(nombres_tools)}")

        resources = gemini_service.listar_resources_mcp(conversacion_id="test-resources")
        uris_resources = {r["uri"] for r in resources}
        assert URI_POLITICAS_DESCUENTOS in uris_resources
        assert "clientes://{cliente_id}/perfil" in uris_resources
        print(f"  [OK] {len(resources)} Resources/plantillas descubiertos: {sorted(uris_resources)}")

        prompts = gemini_service.listar_prompts_mcp(conversacion_id="test-prompts")
        nombres_prompts = {p["nombre"] for p in prompts}
        assert {"redactar_recordatorio_pago", "evaluar_descuento"}.issubset(nombres_prompts)
        print(f"  [OK] {len(prompts)} Prompts descubiertos: {sorted(nombres_prompts)}")

        # 3. Prueba 1: Tool calling básico (cliente 1)
        print("\n=== 3. Prueba 1: Consulta básica cliente 1 (Tool + Resource normativo) ===")
        mock_gemini_repo.programar_tool("obtener_cliente", {"cliente_id": 1})
        res_p1 = gemini_service.procesar_consulta(
            "¿Cuál es el saldo actual y estado del cliente con ID 1?",
            conversacion_id="conv-p1",
        )
        assert URI_POLITICAS_DESCUENTOS in res_p1["recursos_inyectados"]
        assert res_p1["herramientas_utilizadas"][0]["nombre"] == "obtener_cliente"
        assert res_p1["herramientas_utilizadas"][0]["resultado"]["nombre"] == "Tecnología Global S.A."
        sys_instr_p1 = mock_gemini_repo.llamadas[0]["payload"]["systemInstruction"]["parts"][0]["text"]
        assert "POLÍTICA COMERCIAL DE DESCUENTOS" in sys_instr_p1
        print("  [OK] Tool 'obtener_cliente(1)' ejecutada y política comercial inyectada en systemInstruction.")

        # 4. Prueba 2: Resource de perfil + Tool para cliente MOROSO (ID 2)
        print("\n=== 4. Prueba 2: Evaluación de descuento para cliente moroso (ID 2) ===")
        mock_gemini_repo.llamadas.clear()
        mock_gemini_repo.programar_tool("obtener_cliente", {"cliente_id": 2})
        res_p2 = gemini_service.procesar_consulta(
            "El cliente 2 solicita un 15% de descuento. ¿Se lo podemos otorgar?",
            conversacion_id="conv-p2",
            cliente_id=2,
        )
        assert URI_POLITICAS_DESCUENTOS in res_p2["recursos_inyectados"]
        assert "clientes://2/perfil" in res_p2["recursos_inyectados"]
        assert "PROHIBIDO" in res_p2["respuesta"]
        sys_instr_p2 = mock_gemini_repo.llamadas[0]["payload"]["systemInstruction"]["parts"][0]["text"]
        assert "Servicios Industriales MX" in sys_instr_p2
        print("  [OK] Perfil 'clientes://2/perfil' y política inyectados; descuento rechazado correctamente.")

        # 5. Prueba 3: Cliente inexistente (999)
        print("\n=== 5. Prueba 3: Manejo controlado de errores (cliente ID 999) ===")
        mock_gemini_repo.programar_tool("obtener_cliente", {"cliente_id": 999})
        res_p3 = gemini_service.procesar_consulta(
            "Dame un resumen del cliente con ID 999",
            conversacion_id="conv-p3",
        )
        assert "error" in res_p3["herramientas_utilizadas"][0]["resultado"]
        assert "no encontrado" in res_p3["respuesta"].lower()
        print("  [OK] Cliente 999 manejado de forma controlada sin excepciones.")

        # 6. Prueba directa de Tools adicionales (morosos, buscar, actualizar estado válido/inválido)
        print("\n=== 6. Probando Tools listar_clientes_morosos, buscar_clientes y actualizar_estado_cliente ===")

        async def _probar_tools():
            async with mcp_repo.conectar_servidores(conversacion_id="conv-tools") as mcp_ctx:
                morosos = await mcp_ctx.ejecutar_tool("listar_clientes_morosos", {"limite": 3}, "conv-tools")
                busqueda = await mcp_ctx.ejecutar_tool("buscar_clientes", {"termino": "Norte"}, "conv-tools")
                err_estado = await mcp_ctx.ejecutar_tool(
                    "actualizar_estado_cliente",
                    {"cliente_id": 1, "nuevo_estado": "INVALIDO"},
                    "conv-tools",
                )
                upd_ok = await mcp_ctx.ejecutar_tool(
                    "actualizar_estado_cliente",
                    {"cliente_id": 1, "nuevo_estado": "VIP"},
                    "conv-tools",
                )
                return morosos, busqueda, err_estado, upd_ok

        morosos, busqueda, err_estado, upd_ok = asyncio.run(_probar_tools())
        assert len(morosos) == 3
        assert morosos[0]["dias_mora"] >= morosos[1]["dias_mora"]
        assert any("Distribuidora Norte" in c["nombre"] for c in busqueda)
        assert "error" in err_estado
        assert upd_ok["cliente"]["estado"] == "VIP"
        print("  [OK] Tools de listado, búsqueda y actualización (válida e inválida) verificadas.")

        # 7. Endpoints REST (Flask MVC + Auth)
        print("\n=== 7. Probando endpoints REST (/api/gemini/*) ===")
        app = Flask(__name__)
        app.register_blueprint(registrar_rutas_gemini(gemini_controller))
        client = app.test_client()

        res_sin_auth = client.post("/api/gemini/consulta", json={"mensaje": "test"})
        assert res_sin_auth.status_code == 401
        print("  [OK] Rechazó /api/gemini/consulta sin cabecera Demo-Api-Auth (401).")

        os.environ[AUTH_ENV_VAR] = "token_poc_test"
        headers_auth = {AUTH_HEADER_NAME: "token_poc_test"}

        res_tools = client.get("/api/gemini/tools", headers=headers_auth)
        assert res_tools.status_code == 200 and res_tools.get_json()["total"] == 4

        res_resources = client.get("/api/gemini/resources", headers=headers_auth)
        assert res_resources.status_code == 200 and res_resources.get_json()["total"] == 2

        res_prompts = client.get("/api/gemini/prompts", headers=headers_auth)
        assert res_prompts.status_code == 200 and res_prompts.get_json()["total"] == 2

        mock_gemini_repo.programar_tool("obtener_cliente", {"cliente_id": 4})
        res_consulta_prompt = client.post(
            "/api/gemini/consulta",
            json={"cliente_id": 4, "prompt_mcp": "redactar_recordatorio_pago"},
            headers=headers_auth,
        )
        assert res_consulta_prompt.status_code == 200
        body = res_consulta_prompt.get_json()
        assert body["data"]["prompt_utilizado"] == "redactar_recordatorio_pago"
        assert "Distribuidora Norte" in body["data"]["respuesta"]
        assert "obtener_cliente" in body["data"]["mensaje"]

        res_vacio = client.post("/api/gemini/consulta", json={"mensaje": "   "}, headers=headers_auth)
        assert res_vacio.status_code == 400

        full_client = create_app().test_client()
        res_root = full_client.get("/")
        assert res_root.status_code == 200 and res_root.get_json()["code"] == 200
        res_404 = full_client.get("/api/clientes")
        assert res_404.status_code == 404

        print("  [OK] Endpoints /api/gemini/{consulta,tools,resources,prompts} y main.py verificados.")

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        if seed_tmp.exists():
            seed_tmp.unlink()

    print("\n>>> TODAS LAS PRUEBAS DE GEMINI Y MCP SERVER (STREAMABLE HTTP) PASARON EXITOSAMENTE. <<<\n")


if __name__ == "__main__":
    test_sanitizar_schema_gemini()
    test_gemini_capas_y_mcp_streamable_http()
