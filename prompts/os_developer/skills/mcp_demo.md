---
name: MCP: demo
description: Herramientas del servidor MCP "demo" (2 disponibles). Se usan con la herramienta `mcp_call`.
enabled: true
---

# Servidor MCP: demo

Archivo generado solo por Atlas al registrar este MCP (ver
`core/mcp_client.py::escribir_skill`) -- se reescribe entero cada vez que se
vuelve a registrar el servidor, así que no tiene sentido editarlo a mano.

Se llama con la herramienta `mcp_call`: pon el nombre exacto de una
herramienta de abajo en `herramienta`, y sus parámetros (si necesita) como
texto JSON en `argumentos`. Si esta misión tiene más de un MCP activo a la
vez, indica también `servidor: "demo"`.

## Herramientas disponibles

- **`encender_luz()`**: enciende
- **`apagar_luz()`**: apaga
