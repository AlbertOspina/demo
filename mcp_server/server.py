"""
Servidor MCP aislado de Gestión de Clientes (MariaDB).

Arquitectura y comunicación:
- Es el ÚNICO proceso del sistema con acceso a `DATABASE_URL` (cargada desde `mcp_server/.env`).
- Se comunica con el Cliente MCP del backend Flask mediante el protocolo JSON-RPC 2.0
  sobre transporte Streamable HTTP (`http://127.0.0.1:7001/mcp`) o `stdio`.
- Expone las tres primitivas oficiales del Model Context Protocol (MCP):
    1. Tools     -> Invocadas dinámicamente por Gemini durante el bucle ReAct (`tools/call`).
    2. Resources -> Leídos determinísticamente por el backend antes de invocar a Gemini (`resources/read`).
    3. Prompts   -> Plantillas parametrizables resueltas bajo demanda (`prompts/get`).

Ejecución estándar (Streamable HTTP en http://127.0.0.1:7001/mcp):
    python -m mcp_server.server

Ejecución con parámetros personalizados:
    python -m mcp_server.server --host 127.0.0.1 --port 7001 --transport streamable-http
"""
import argparse
import logging
import os
from pathlib import Path
from typing import Any, Dict, List

from dotenv import load_dotenv
from mcp.server import MCPServer

from mcp_server.db import ESTADOS_VALIDOS, crear_repositorio_clientes

# Configuración de logging descriptivo del MCP Server para trazabilidad lado servidor
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("mcp_server.server")

# Cargar exclusivamente el .env interno del MCP Server (aislamiento estricto de DATABASE_URL)
_env_mcp = Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=_env_mcp, override=False)

# Instancia del servidor MCP que registra el catálogo de Tools, Resources y Prompts
# y genera automáticamente los esquemas JSON (inputSchema) a partir de los type hints de Python.
mcp = MCPServer(
    name="ServicioClientes",
    description=(
        "Servidor MCP aislado conectado a MariaDB para la gestión de clientes. "
        "Expone Tools, Resources normativos y Prompts reutilizables."
    ),
)
db_repo = crear_repositorio_clientes()


# ==============================================================================
# PRIMITIVA 1: TOOLS (Herramientas invocadas por Gemini vía JSON-RPC tools/call)
# ==============================================================================

@mcp.tool()
def obtener_cliente(cliente_id: int) -> Dict[str, Any]:
    """Busca y retorna todos los datos de un cliente dado su identificador único (ID)."""
    logger.info(f"[MCP SERVER | tools/call] Ejecutando 'obtener_cliente' con cliente_id={cliente_id}")
    try:
        registro = db_repo.obtener_cliente(cliente_id)
    except Exception as e:
        logger.error(f"[MCP SERVER | tools/call] Error en 'obtener_cliente({cliente_id})': {e}")
        return {"error": f"No se pudo consultar el cliente {cliente_id}: {str(e)}"}

    if not registro:
        logger.info(f"[MCP SERVER | tools/call] Cliente ID {cliente_id} no encontrado en BD.")
        return {"error": f"Cliente con ID {cliente_id} no encontrado."}

    logger.info(
        f"[MCP SERVER | tools/call] 'obtener_cliente({cliente_id})' resuelto -> "
        f"nombre='{registro.get('nombre')}', estado='{registro.get('estado')}'"
    )
    return registro


@mcp.tool()
def listar_clientes_morosos(limite: int = 10) -> List[Dict[str, Any]]:
    """Retorna una lista de clientes con estado MOROSO ordenada por días de mora (límite 1..100)."""
    logger.info(f"[MCP SERVER | tools/call] Ejecutando 'listar_clientes_morosos' con limite={limite}")
    resultados = db_repo.listar_clientes_morosos(limite=limite)
    logger.info(f"[MCP SERVER | tools/call] 'listar_clientes_morosos' devolvió {len(resultados)} registro(s).")
    return resultados


@mcp.tool()
def actualizar_estado_cliente(cliente_id: int, nuevo_estado: str) -> Dict[str, Any]:
    """Actualiza el estado comercial de un cliente (ACTIVO, MOROSO o VIP)."""
    logger.info(
        f"[MCP SERVER | tools/call] Ejecutando 'actualizar_estado_cliente' "
        f"con cliente_id={cliente_id}, nuevo_estado='{nuevo_estado}'"
    )
    estado_norm = (nuevo_estado or "").strip().upper()
    if estado_norm not in ESTADOS_VALIDOS:
        logger.warning(f"[MCP SERVER | tools/call] Estado inválido rechazado: '{nuevo_estado}'")
        return {"error": "Estado inválido. Debe ser ACTIVO, MOROSO o VIP."}

    try:
        actualizado = db_repo.actualizar_estado_cliente(cliente_id, estado_norm)
    except Exception as e:
        logger.error(f"[MCP SERVER | tools/call] Error al actualizar cliente {cliente_id}: {e}")
        return {"error": f"Error al actualizar el cliente {cliente_id}: {str(e)}"}

    if not actualizado:
        logger.info(f"[MCP SERVER | tools/call] No existe cliente ID {cliente_id} para actualizar.")
        return {"error": f"Cliente con ID {cliente_id} no existe."}

    logger.info(
        f"[MCP SERVER | tools/call] Cliente ID {cliente_id} actualizado a estado='{actualizado.get('estado')}'."
    )
    return {"mensaje": "Actualización exitosa", "cliente": actualizado}


@mcp.tool()
def buscar_clientes(termino: str, limite: int = 20) -> List[Dict[str, Any]]:
    """Busca clientes por coincidencia parcial en nombre, correo o estado (límite 1..100)."""
    logger.info(f"[MCP SERVER | tools/call] Ejecutando 'buscar_clientes' con termino='{termino}', limite={limite}")
    resultados = db_repo.buscar_clientes(termino=termino, limite=limite)
    logger.info(f"[MCP SERVER | tools/call] 'buscar_clientes' devolvió {len(resultados)} coincidencia(s).")
    return resultados


# ==============================================================================
# PRIMITIVA 2: RESOURCES (Contexto de solo lectura vía JSON-RPC resources/read)
# ==============================================================================

@mcp.resource("clientes://politicas/descuentos")
def politicas_descuentos() -> str:
    """Reglas de negocio oficiales para el otorgamiento de descuentos comerciales."""
    logger.info("[MCP SERVER | resources/read] Sirviendo recurso estático 'clientes://politicas/descuentos'")
    return (
        "POLÍTICA COMERCIAL DE DESCUENTOS:\n"
        "1. Clientes con estado VIP: Descuento base del 10% al 20% autorizado de forma expedita.\n"
        "2. Clientes con estado ACTIVO: Descuentos de hasta un 5% sujeto a volumen.\n"
        "3. Clientes con estado MOROSO: PROHIBIDO cualquier tipo de descuento mientras existan saldos impagos "
        "o días de mora mayores a 0.\n"
        "4. Excepciones de mora solo se aprueban por Comité de Riesgos tras liquidación total de la deuda."
    )


@mcp.resource("clientes://{cliente_id}/perfil")
def perfil_cliente(cliente_id: int) -> str:
    """Ficha informativa estática para contextualización directa del cliente."""
    logger.info(f"[MCP SERVER | resources/read] Sirviendo plantilla 'clientes://{cliente_id}/perfil'")
    reg = db_repo.obtener_perfil_cliente(cliente_id)
    if not reg:
        logger.info(f"[MCP SERVER | resources/read] Perfil no encontrado para cliente_id={cliente_id}")
        return f"Perfil no encontrado para cliente {cliente_id}."
    return f"CLIENTE ID: {reg['id']} | RAZÓN SOCIAL: {reg['nombre']} | CLASIFICACIÓN: {reg['estado']}"


# ==============================================================================
# PRIMITIVA 3: PROMPTS (Plantillas reutilizables vía JSON-RPC prompts/get)
# ==============================================================================

@mcp.prompt()
def redactar_recordatorio_pago(cliente_id: int) -> str:
    """Genera la directiva para estructurar un cobro administrativo cordial pero formal."""
    logger.info(f"[MCP SERVER | prompts/get] Generando prompt 'redactar_recordatorio_pago' para cliente_id={cliente_id}")
    return (
        f"Por favor consulta los datos del cliente {cliente_id} mediante la herramienta 'obtener_cliente'. "
        "Posteriormente, redacta un correo formal de recordatorio de cobro enfatizando el saldo acumulado "
        "y los días de mora registrados, manteniendo un tono profesional conforme a las normas corporativas."
    )


@mcp.prompt()
def evaluar_descuento(cliente_id: int, porcentaje: float) -> str:
    """Genera la directiva para evaluar si un porcentaje de descuento cumple la política vigente."""
    logger.info(
        f"[MCP SERVER | prompts/get] Generando prompt 'evaluar_descuento' "
        f"para cliente_id={cliente_id}, porcentaje={porcentaje}%"
    )
    return (
        f"Consulta los datos actuales del cliente {cliente_id} utilizando la herramienta 'obtener_cliente'. "
        f"Evalúa si se puede otorgar un descuento del {porcentaje}% aplicando estrictamente la política "
        "comercial de descuentos vigente. Justifica tu decisión citando el estado, saldo y días de mora."
    )


def main() -> None:
    """
    Punto de entrada del servidor MCP.
    Por defecto arranca con transporte Streamable HTTP en http://127.0.0.1:7001/mcp
    exponiendo el endpoint JSON-RPC 2.0 sobre Starlette/Uvicorn.
    """
    default_host = os.environ.get("MCP_HOST", "127.0.0.1")
    default_port = int(os.environ.get("MCP_PORT", "7001"))

    parser = argparse.ArgumentParser(description="Servidor MCP de Gestión de Clientes (MariaDB)")
    parser.add_argument(
        "--transport",
        choices=["streamable-http", "stdio"],
        default="streamable-http",
        help="Transporte MCP a utilizar (por defecto: streamable-http).",
    )
    parser.add_argument(
        "--host",
        default=default_host,
        help=f"Host para transporte streamable-http (por defecto: {default_host}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=default_port,
        help=f"Puerto para transporte streamable-http (por defecto: {default_port}).",
    )
    args = parser.parse_args()

    if args.transport == "streamable-http":
        logger.info(
            f"[MCP SERVER START] Iniciando 'ServicioClientes' por Streamable HTTP en "
            f"http://{args.host}:{args.port}/mcp"
        )
        mcp.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        logger.info("[MCP SERVER START] Iniciando 'ServicioClientes' por transporte stdio")
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
