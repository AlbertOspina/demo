-- Datos semilla idempotentes para la tabla `clientes` en MariaDB.
-- Incluye los 3 clientes base del documento de la PoC (IDs 1, 2 y 3),
-- Distribuidora Norte (ejemplo del flujo JSON-RPC en la sección 4)
-- y registros adicionales para probar filtros, mora y políticas de descuento.

INSERT INTO clientes (id, nombre, correo, estado, saldo, dias_mora) VALUES
    (1, 'Tecnología Global S.A.', 'finanzas@tecglobal.com', 'ACTIVO', 0.00, 0),
    (2, 'Servicios Industriales MX', 'compras@indmx.com', 'MOROSO', 4500.00, 35),
    (3, 'Soluciones Corporativas Alfa', 'direccion@solucionesalfa.com', 'VIP', 12000.00, 0),
    (4, 'Distribuidora Norte', 'contacto@norte.com', 'MOROSO', 8500.50, 45),
    (5, 'Logística Andina Ltda.', 'tesoreria@logisticaandina.com', 'ACTIVO', 1250.00, 0),
    (6, 'Inversiones Pacífico S.A.', 'cuentas@inverspacifico.com', 'VIP', 34800.75, 0),
    (7, 'Comercializadora El Sol', 'pagos@elsolcomercial.com', 'MOROSO', 2390.40, 62),
    (8, 'Ingeniería y Redes del Sur', 'admin@redesdelsur.com', 'ACTIVO', 780.00, 0),
    (9, 'Farmacéutica Central S.A.S.', 'facturacion@farmacentral.com', 'VIP', 21400.00, 0),
    (10, 'Constructora Horizonte', 'cartera@horizonteconst.com', 'MOROSO', 15200.00, 90),
    (11, 'Alimentos del Valle', 'proveedores@alimentosvalle.com', 'MOROSO', 3150.25, 18),
    (12, 'Telecomunicaciones Nova', 'finanzas@novatel.com', 'ACTIVO', 0.00, 0)
ON DUPLICATE KEY UPDATE
    nombre = VALUES(nombre),
    correo = VALUES(correo),
    estado = VALUES(estado),
    saldo = VALUES(saldo),
    dias_mora = VALUES(dias_mora);
