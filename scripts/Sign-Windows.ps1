param(
    [string] $Python = ".venv\Scripts\python.exe",
    [string] $TimeServer = "http://timestamp.digicert.com"
)
$ErrorActionPreference = "Stop"
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $version = & $Python -c "from agentx import __version__; print(__version__)"
    if ($LASTEXITCODE) { throw "Missing Python environment" }
    $exe = Get-Item -LiteralPath "dist\AgentX-Windows-$version.exe"
    if ($exe.VersionInfo.FileVersion -ne $version) { throw "Unexpected Windows version" }
    $pin = "8F7E03565F90F48A3F3983BC1B94015BCA5C22AB83C5754854857B9CAD8FB7B8"
    $hash = [Security.Cryptography.SHA256]::Create()
    $certs = @(Get-ChildItem -Path Cert:\CurrentUser\My -CodeSigningCert | Where-Object {
        $_.HasPrivateKey -and ([BitConverter]::ToString($hash.ComputeHash($_.RawData))).Replace("-", "") -eq $pin
    })
    if ($certs.Count -ne 1) { throw "AgentX code signing identity missing" }
    $cert = $certs[0]
    $tool = Get-ChildItem -Path "${env:ProgramFiles(x86)}\Windows Kits\10\bin" -Filter signtool.exe -Recurse -File |
        Where-Object { $_.FullName -match '\\x64\\signtool.exe$' } |
        Sort-Object { [version]$_.Directory.Parent.Name } | Select-Object -Last 1
    if (!$tool) { throw "Install the Windows SDK to obtain SignTool" }
    $signature = Get-AuthenticodeSignature -LiteralPath $exe.FullName
    if ($signature.Status -eq "NotSigned") {
        # /sha1 selects the certificate by Windows thumbprint. Both digests use SHA256.
        & $tool.FullName sign /sha1 $cert.Thumbprint /fd SHA256 /d "AgentX Windows" /tr $TimeServer /td SHA256 $exe.FullName
        if ($LASTEXITCODE) { throw "Authenticode signing or RFC 3161 timestamp failed" }
        $signature = Get-AuthenticodeSignature -LiteralPath $exe.FullName
    }
    if ($signature.SignerCertificate.Thumbprint -ne $cert.Thumbprint -or !$signature.TimeStamperCertificate -or
        $signature.Status -in @("HashMismatch", "NotSigned")) {
        throw "Missing release signature, timestamp or incorrect digest"
    }
    $test = Start-Process -FilePath $exe.FullName -ArgumentList "--self-test" -Wait -PassThru -WindowStyle Hidden
    if ($test.ExitCode -ne 0) { throw "Signed EXE self-test failed" }
    $digest = (Get-FileHash -LiteralPath $exe.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    [System.IO.File]::WriteAllText("$($exe.FullName).sha256", "$digest  $($exe.Name)`n")
    & $Python -m scripts.sign_release sign
    if ($LASTEXITCODE) { throw "Could not sign the AgentX update manifest" }
    Write-Output "$($exe.Name) $digest"
    Write-Output "RFC 3161 signer: $($signature.TimeStamperCertificate.Subject)"
} finally {
    Pop-Location
}
