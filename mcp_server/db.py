"""
Capa de acceso a datos (Repositorio) exclusiva del MCP Server.

Principio arquitectónico:
- Este módulo es el ÚNICO punto de toda la aplicación que conoce `DATABASE_URL`
  y establece conexiones TCP hacia MariaDB mediante PyMySQL.
- El backend Flask (`app/`) nunca importa este módulo ni conoce credenciales de BD.
- Todas las consultas SQL usan parámetros (`%s`) para mitigar inyección SQL y
  acotan el volumen de filas (`LIMIT`) para proteger la ventana de contexto del LLM.
"""
import json
import logging
import os
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

import pymysql

logger = logging.getLogger("mcp_server.db")

ESTADOS_VALIDOS = ("ACTIVO", "MOROSO", "VIP")
LIMITE_MIN = 1
LIMITE_MAX = 100


def _normalizar_limite(limite: int, default: int = 10) -> int:
    """Acota el límite de filas devueltas para proteger la ventana de contexto del LLM."""
    try:
        valor = int(limite)
    except (TypeError, ValueError):
        return default
    return max(LIMITE_MIN, min(valor, LIMITE_MAX))


def _serializar_fila(fila: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Convierte tipos no JSON (como Decimal de MariaDB) a tipos nativos de Python."""
    if fila is None:
        return None
    resultado: Dict[str, Any] = {}
    for clave, valor in fila.items():
        if isinstance(valor, Decimal):
            resultado[clave] = float(valor)
        else:
            resultado[clave] = valor
    return resultado


def parsear_database_url(database_url: str) -> Dict[str, Any]:
    """
    Convierte una URI mysql:// o mariadb:// en parámetros de conexión PyMySQL.
    Decodifica usuario/contraseña con unquote() para soportar caracteres especiales.
    """
    parsed = urlparse(database_url.strip())
    if parsed.scheme not in ("mysql", "mariadb"):
        raise ValueError(
            f"Esquema de DATABASE_URL no soportado: '{parsed.scheme}'. "
            "Use 'mysql://' o 'mariadb://'."
        )
    database = parsed.path.lstrip("/")
    if not database:
        raise ValueError("DATABASE_URL debe especificar el nombre de la base de datos.")

    return {
        "host": parsed.hostname or "127.0.0.1",
        "port": parsed.port or 3306,
        "user": unquote(parsed.username) if parsed.username else "root",
        "password": unquote(parsed.password) if parsed.password else "",
        "database": database,
        "charset": "utf8mb4",
        "cursorclass": pymysql.cursors.DictCursor,
        "autocommit": False,
    }


class ClienteDbRepository:
    """Repositorio de clientes sobre MariaDB con consultas estrictamente parametrizadas."""

    def __init__(self, database_url: Optional[str] = None) -> None:
        self._database_url_override = database_url

    def _get_connection(self) -> pymysql.connections.Connection:
        """Abre una conexión nueva a MariaDB usando DATABASE_URL (sin registrar contraseñas en logs)."""
        db_url = (self._database_url_override or os.environ.get("DATABASE_URL", "")).strip()
        if not db_url:
            raise ValueError("DATABASE_URL no configurada en las variables de entorno del MCP Server.")
        params = parsear_database_url(db_url)
        logger.debug(
            f"[DB CONNECT] Conectando a MariaDB {params['host']}:{params['port']}/{params['database']}"
        )
        return pymysql.connect(**params)

    def obtener_cliente(self, cliente_id: int) -> Optional[Dict[str, Any]]:
        logger.info(f"[DB QUERY] SELECT cliente por id={cliente_id}")
        conn = self._get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, nombre, correo, estado, saldo, dias_mora "
                    "FROM clientes WHERE id = %s",
                    (int(cliente_id),),
                )
                return _serializar_fila(cur.fetchone())
        finally:
            conn.close()

    def listar_clientes_morosos(self, limite: int = 10) -> List[Dict[str, Any]]:
        limite_seguro = _normalizar_limite(limite, default=10)
        logger.info(f"[DB QUERY] SELECT clientes MOROSO ordenados por dias_mora DESC (LIMIT {limite_seguro})")
        conn = self._get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, nombre, correo, estado, saldo, dias_mora "
                    "FROM clientes "
                    "WHERE estado = 'MOROSO' "
                    "ORDER BY dias_mora DESC, saldo DESC "
                    "LIMIT %s",
                    (limite_seguro,),
                )
                return [_serializar_fila(row) for row in cur.fetchall() if row is not None]
        finally:
            conn.close()

    def actualizar_estado_cliente(self, cliente_id: int, nuevo_estado: str) -> Optional[Dict[str, Any]]:
        estado_norm = nuevo_estado.strip().upper()
        if estado_norm not in ESTADOS_VALIDOS:
            raise ValueError(f"Estado inválido '{nuevo_estado}'. Debe ser ACTIVO, MOROSO o VIP.")

        logger.info(f"[DB QUERY] UPDATE clientes SET estado='{estado_norm}' WHERE id={cliente_id}")
        conn = self._get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE clientes SET estado = %s WHERE id = %s",
                    (estado_norm, int(cliente_id)),
                )
                # MariaDB no soporta RETURNING en UPDATE; consultamos el registro actualizado
                cur.execute(
                    "SELECT id, nombre, estado FROM clientes WHERE id = %s",
                    (int(cliente_id),),
                )
                actualizado = cur.fetchone()
                if not actualizado:
                    conn.rollback()
                    return None
                conn.commit()
                return _serializar_fila(actualizado)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def obtener_perfil_cliente(self, cliente_id: int) -> Optional[Dict[str, Any]]:
        logger.info(f"[DB QUERY] SELECT perfil resumido para cliente id={cliente_id}")
        conn = self._get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, nombre, estado FROM clientes WHERE id = %s",
                    (int(cliente_id),),
                )
                return _serializar_fila(cur.fetchone())
        finally:
            conn.close()

    def buscar_clientes(self, termino: str, limite: int = 20) -> List[Dict[str, Any]]:
        limite_seguro = _normalizar_limite(limite, default=20)
        termino_limpio = (termino or "").strip()
        patron = f"%{termino_limpio}%"
        logger.info(f"[DB QUERY] SELECT clientes con filtro termino='{termino_limpio}' (LIMIT {limite_seguro})")

        conn = self._get_connection()
        try:
            with conn.cursor() as cur:
                if not termino_limpio:
                    cur.execute(
                        "SELECT id, nombre, correo, estado, saldo, dias_mora "
                        "FROM clientes ORDER BY id ASC LIMIT %s",
                        (limite_seguro,),
                    )
                else:
                    cur.execute(
                        "SELECT id, nombre, correo, estado, saldo, dias_mora "
                        "FROM clientes "
                        "WHERE nombre LIKE %s OR correo LIKE %s OR estado LIKE %s "
                        "ORDER BY id ASC LIMIT %s",
                        (patron, patron, patron, limite_seguro),
                    )
                return [_serializar_fila(row) for row in cur.fetchall() if row is not None]
        finally:
            conn.close()


class JsonTestClienteDbRepository:
    """
    Repositorio en memoria/JSON para pruebas automatizadas aisladas sin MariaDB real.
    Se activa únicamente mediante la variable de entorno MCP_TEST_DB_JSON.
    """

    def __init__(self, json_path: Path | str) -> None:
        self._path = Path(json_path)
        self._clientes: List[Dict[str, Any]] = json.loads(self._path.read_text(encoding="utf-8"))
        logger.info(f"[DB TEST MODE] Cargados {len(self._clientes)} clientes desde '{self._path.name}'")

    def obtener_cliente(self, cliente_id: int) -> Optional[Dict[str, Any]]:
        cid = int(cliente_id)
        for cliente in self._clientes:
            if int(cliente["id"]) == cid:
                return dict(cliente)
        return None

    def listar_clientes_morosos(self, limite: int = 10) -> List[Dict[str, Any]]:
        limite_seguro = _normalizar_limite(limite, default=10)
        morosos = [dict(c) for c in self._clientes if c.get("estado") == "MOROSO"]
        morosos.sort(key=lambda c: (-int(c.get("dias_mora", 0)), -float(c.get("saldo", 0.0))))
        return morosos[:limite_seguro]

    def actualizar_estado_cliente(self, cliente_id: int, nuevo_estado: str) -> Optional[Dict[str, Any]]:
        estado_norm = nuevo_estado.strip().upper()
        if estado_norm not in ESTADOS_VALIDOS:
            raise ValueError(f"Estado inválido '{nuevo_estado}'. Debe ser ACTIVO, MOROSO o VIP.")
        cid = int(cliente_id)
        for cliente in self._clientes:
            if int(cliente["id"]) == cid:
                cliente["estado"] = estado_norm
                return {
                    "id": cliente["id"],
                    "nombre": cliente["nombre"],
                    "estado": cliente["estado"],
                }
        return None

    def obtener_perfil_cliente(self, cliente_id: int) -> Optional[Dict[str, Any]]:
        cliente = self.obtener_cliente(cliente_id)
        if not cliente:
            return None
        return {
            "id": cliente["id"],
            "nombre": cliente["nombre"],
            "estado": cliente["estado"],
        }

    def buscar_clientes(self, termino: str, limite: int = 20) -> List[Dict[str, Any]]:
        limite_seguro = _normalizar_limite(limite, default=20)
        termino_norm = (termino or "").strip().lower()
        if not termino_norm:
            return [dict(c) for c in sorted(self._clientes, key=lambda c: int(c["id"]))[:limite_seguro]]
        coincidencias = [
            dict(c)
            for c in self._clientes
            if termino_norm in str(c.get("nombre", "")).lower()
            or termino_norm in str(c.get("correo", "")).lower()
            or termino_norm in str(c.get("estado", "")).lower()
        ]
        coincidencias.sort(key=lambda c: int(c["id"]))
        return coincidencias[:limite_seguro]


def crear_repositorio_clientes() -> ClienteDbRepository | JsonTestClienteDbRepository:
    """Crea el repositorio de datos del MCP Server (MariaDB en ejecución normal o JSON en tests)."""
    test_json = os.environ.get("MCP_TEST_DB_JSON", "").strip()
    if test_json:
        return JsonTestClienteDbRepository(test_json)
    return ClienteDbRepository()
