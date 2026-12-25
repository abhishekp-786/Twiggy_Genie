$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    $pythonCommand = Get-Command python -ErrorAction Stop
    $python = $pythonCommand.Source
}

& $python -c "import anyio, fastapi, httpx, jsonschema, mcp, psycopg, pydantic, uvicorn"
if ($LASTEXITCODE -ne 0) {
    throw "Project dependencies are missing for '$python'. Run: $python -m pip install -r requirements.txt"
}

& $python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000 --reload
