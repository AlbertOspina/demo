-- Esquema MariaDB para la Prueba de Concepto: Gestión de Clientes con Gemini y MCP Server
-- Compatible con MariaDB 10.4+ / MySQL 8.0+

CREATE TABLE IF NOT EXISTS clientes (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nombre VARCHAR(100) NOT NULL,
    correo VARCHAR(100) NOT NULL UNIQUE,
    estado VARCHAR(20) NOT NULL DEFAULT 'ACTIVO',
    saldo DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    dias_mora INT NOT NULL DEFAULT 0,
    fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    fecha_actualizacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT chk_clientes_estado CHECK (estado IN ('ACTIVO', 'MOROSO', 'VIP')),
    CONSTRAINT chk_clientes_dias_mora CHECK (dias_mora >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Índices para consultas frecuentes desde las herramientas MCP
CREATE INDEX IF NOT EXISTS idx_clientes_estado ON clientes (estado);
CREATE INDEX IF NOT EXISTS idx_clientes_dias_mora ON clientes (dias_mora);
