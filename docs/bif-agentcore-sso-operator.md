# Piloto AgentCore desde SSO del operador

El host Lightsail devuelve una identidad de servicio de otra cuenta. No utilizarla para investigación ni copiar credenciales de SSM/WordPress. El lanzador `intelligence.agentcore_sso_operator` usa el perfil SSO bakata en el equipo del operador, exige el rol SSO CodexAdmin de nuestra cuenta y asume exclusivamente bakata-agentcore-prod-pilot durante 900 s. Verifica la identidad efectiva; el cliente AgentCore no reintenta. La credencial permanece en memoria del proceso local. SSH usa alias bakata-prod, host key ya conocida, sin agent forwarding, sin port forwarding; el código PHP usa identificadores hex y un checkout de producción exacto. El flujo preflight no reserva ni invoca búsqueda; execute-once reutiliza la reserva durable y cierre del PR #194.

Ejecutar desde una copia de trabajo independiente, Python 3.12 con SDK en venv local. Para Windows PowerShell:

```powershell
aws sso login --profile bakata
py -3.12 -m venv .venv-agentcore
.\.venv-agentcore\Scripts\python.exe -m pip install -r services/intelligence/requirements-agentcore-pilot.txt
$env:PYTHONPATH = (Join-Path $PWD 'services/intelligence')
.\.venv-agentcore\Scripts\python.exe -m intelligence.agentcore_sso_operator --profile bakata --expected-head <commit-produccion> --identity <sha-identidad> --request <sha-solicitud> --preflight
```

Reemplazar los placeholders con los valores verificados. Solo si preflight pasa, sustituir --preflight por --execute-once una vez. No redirigir salida de referencias a archivos, logs o SSM; revisar enlaces en terminal. El estado y los contadores quedan en MariaDB; precios, equivalencias y demanda permanecen no verificados. Si hay un fallo de ejecución o confirmación, consultar expediente, no repetir. Si cambia la observación, crear una solicitud nueva; no reutilizar digest viejo. El piloto conserva el límite acumulado de tres intentos. No habilita ejecución recurrente ni acceso BBA.

Producción 49f338d: SDK 1.44.19 en entorno aislado, rol restringido IAM simulado, solicitud 324 vigente sin intentos al comprobar. El lanzador se prueba offline; requiere la sesión local SSO para la prueba real. No se modifica producción para desplegar este lanzador local.
