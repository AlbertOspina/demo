"""
Script de inicialización y carga de datos semilla para MariaDB.

Lee DATABASE_URL desde variables de entorno o desde mcp_server/.env,
ejecuta database/schema.sql y database/seed_data.sql de forma idempotente,
y muestra un resumen de los clientes cargados por estado.

Uso:
    python database/init_db.py
"""
import os
import sys
from pathlib import Path
from typing import Dict, List
from urllib.parse import unquote, urlparse

import pymysql
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent


def _cargar_env_mcp() -> None:
    """Carga variables exclusivamente desde mcp_server/.env (aislamiento de secretos)."""
    env_path = PROJECT_ROOT / "mcp_server" / ".env"
    if env_path.exists():
        load_dotenv(dotenv_path=env_path, override=False)


def _parsear_database_url(database_url: str) -> Dict[str, object]:
    """Convierte una URI mysql:// o mariadb:// en parámetros de conexión PyMySQL."""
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
        "autocommit": False,
        "cursorclass": pymysql.cursors.DictCursor,
    }


def _dividir_sentencias_sql(contenido: str) -> List[str]:
    """Divide un script SQL en sentencias individuales omitiendo comentarios de línea."""
    lineas_limpias: List[str] = []
    for linea in contenido.splitlines():
        strip_linea = linea.strip()
        if strip_linea.startswith("--") or not strip_linea:
            continue
        lineas_limpias.append(linea)

    bloque = "\n".join(lineas_limpias)
    return [stmt.strip() for stmt in bloque.split(";") if stmt.strip()]


def _ejecutar_archivo_sql(cursor: pymysql.cursors.Cursor, ruta: Path) -> int:
    """Ejecuta todas las sentencias contenidas en un archivo .sql."""
    contenido = ruta.read_text(encoding="utf-8")
    sentencias = _dividir_sentencias_sql(contenido)
    for sentencia in sentencias:
        cursor.execute(sentencia)
    return len(sentencias)


def main() -> None:
    _cargar_env_mcp()
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        print(
            "[ERROR] Variable DATABASE_URL no configurada.\n"
            "Cree mcp_server/.env a partir de mcp_server/.env.example o exporte DATABASE_URL.",
            file=sys.stderr,
        )
        sys.exit(1)

    schema_path = BASE_DIR / "schema.sql"
    seed_path = BASE_DIR / "seed_data.sql"
    conn_params = _parsear_database_url(database_url)

    print(f"[*] Conectando a MariaDB en {conn_params['host']}:{conn_params['port']}/{conn_params['database']}...")
    conn = pymysql.connect(**conn_params)
    try:
        with conn.cursor() as cur:
            n_schema = _ejecutar_archivo_sql(cur, schema_path)
            print(f"[OK] {schema_path.name} ejecutado ({n_schema} sentencia(s)).")

            n_seed = _ejecutar_archivo_sql(cur, seed_path)
            print(f"[OK] {seed_path.name} ejecutado ({n_seed} sentencia(s)).")

            conn.commit()

            cur.execute("SELECT COUNT(*) AS total FROM clientes")
            total = cur.fetchone()["total"]

            cur.execute(
                "SELECT estado, COUNT(*) AS cantidad, COALESCE(SUM(saldo), 0) AS saldo_total "
                "FROM clientes GROUP BY estado ORDER BY estado"
            )
            resumen = cur.fetchall()

        print(f"\n[*] Resumen de datos en tabla `clientes` (total: {total}):")
        for fila in resumen:
            print(
                f"    - {fila['estado']:<7}: {fila['cantidad']} cliente(s) "
                f"| Saldo total: {float(fila['saldo_total']):,.2f}"
            )
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
