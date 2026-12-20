"""
Servidor MCP aislado de Gestión de Clientes (MariaDB).
Único proceso con acceso a DATABASE_URL. Expone las tres primitivas MCP
(Tools, Resources y Prompts) mediante Streamable HTTP (puerto 7001) o stdio.

Ejecución estándar (Streamable HTTP en http://127.0.0.1:7001/mcp):
    python -m mcp_server.server

Ejecución con parámetros personalizados:
    python -m mcp_server.server --host 127.0.0.1 --port 7001 --transport streamable-http
"""
import argparse
import os
from pathlib import Path
from typing import Any, Dict, List

from dotenv import load_dotenv
from mcp.server import MCPServer

from mcp_server.db import ESTADOS_VALIDOS, crear_repositorio_clientes

# Cargar exclusivamente el .env del MCP Server para mantener aislamiento de secretos
load_dotenv(dotenv_path=Path(__file__).resolve().parent / ".env", override=False)

mcp = MCPServer(
    name="ServicioClientes",
    description=(
        "Servidor MCP aislado conectado a MariaDB para la gestión de clientes. "
        "Expone Tools, Resources normativos y Prompts reutilizables."
    ),
)
db_repo = crear_repositorio_clientes()


@mcp.tool()
def obtener_cliente(cliente_id: int) -> Dict[str, Any]:
    """Busca y retorna todos los datos de un cliente dado su identificador único (ID)."""
    try:
        registro = db_repo.obtener_cliente(cliente_id)
    except Exception as e:
        return {"error": f"No se pudo consultar el cliente {cliente_id}: {str(e)}"}

    if not registro:
        return {"error": f"Cliente con ID {cliente_id} no encontrado."}
    return registro


@mcp.tool()
def listar_clientes_morosos(limite: int = 10) -> List[Dict[str, Any]]:
    """Retorna una lista de clientes con estado MOROSO ordenada por días de mora (límite 1..100)."""
    return db_repo.listar_clientes_morosos(limite=limite)


@mcp.tool()
def actualizar_estado_cliente(cliente_id: int, nuevo_estado: str) -> Dict[str, Any]:
    """Actualiza el estado comercial de un cliente (ACTIVO, MOROSO o VIP)."""
    estado_norm = (nuevo_estado or "").strip().upper()
    if estado_norm not in ESTADOS_VALIDOS:
        return {"error": "Estado inválido. Debe ser ACTIVO, MOROSO o VIP."}

    try:
        actualizado = db_repo.actualizar_estado_cliente(cliente_id, estado_norm)
    except Exception as e:
        return {"error": f"Error al actualizar el cliente {cliente_id}: {str(e)}"}

    if not actualizado:
        return {"error": f"Cliente con ID {cliente_id} no existe."}

    return {"mensaje": "Actualización exitosa", "cliente": actualizado}


@mcp.tool()
def buscar_clientes(termino: str, limite: int = 20) -> List[Dict[str, Any]]:
    """Busca clientes por coincidencia parcial en nombre, correo o estado (límite 1..100)."""
    return db_repo.buscar_clientes(termino=termino, limite=limite)


@mcp.resource("clientes://politicas/descuentos")
def politicas_descuentos() -> str:
    """Reglas de negocio oficiales para el otorgamiento de descuentos comerciales."""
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
    reg = db_repo.obtener_perfil_cliente(cliente_id)
    if not reg:
        return f"Perfil no encontrado para cliente {cliente_id}."
    return f"CLIENTE ID: {reg['id']} | RAZÓN SOCIAL: {reg['nombre']} | CLASIFICACIÓN: {reg['estado']}"


@mcp.prompt()
def redactar_recordatorio_pago(cliente_id: int) -> str:
    """Genera la directiva para estructurar un cobro administrativo cordial pero formal."""
    return (
        f"Por favor consulta los datos del cliente {cliente_id} mediante la herramienta 'obtener_cliente'. "
        "Posteriormente, redacta un correo formal de recordatorio de cobro enfatizando el saldo acumulado "
        "y los días de mora registrados, manteniendo un tono profesional conforme a las normas corporativas."
    )


@mcp.prompt()
def evaluar_descuento(cliente_id: int, porcentaje: float) -> str:
    """Genera la directiva para evaluar si un porcentaje de descuento cumple la política vigente."""
    return (
        f"Consulta los datos actuales del cliente {cliente_id} utilizando la herramienta 'obtener_cliente'. "
        f"Evalúa si se puede otorgar un descuento del {porcentaje}% aplicando estrictamente la política "
        "comercial de descuentos vigente. Justifica tu decisión citando el estado, saldo y días de mora."
    )


def main() -> None:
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
        print(f"[*] Iniciando MCP Server 'ServicioClientes' en http://{args.host}:{args.port}/mcp")
        mcp.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
