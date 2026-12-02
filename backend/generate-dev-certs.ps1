$ErrorActionPreference = "Stop"

$certDir = Join-Path $PSScriptRoot "nginx\certs"
New-Item -ItemType Directory -Force -Path $certDir | Out-Null

$keyPath = Join-Path $certDir "localhost.key"
$certPath = Join-Path $certDir "localhost.crt"

if ((Test-Path $keyPath) -and (Test-Path $certPath)) {
    Write-Host "Local TLS certificate already exists."
    exit 0
}

docker run --rm `
    -v "${certDir}:/certs" `
    alpine:3.21 `
    sh -c "apk add --no-cache openssl >/dev/null && openssl req -x509 -nodes -days 365 -newkey rsa:2048 -keyout /certs/localhost.key -out /certs/localhost.crt -subj '/CN=localhost' -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1'"

if ($LASTEXITCODE -ne 0) {
    throw "Failed to generate local TLS certificate."
}

Write-Host "Local TLS certificate generated successfully."
