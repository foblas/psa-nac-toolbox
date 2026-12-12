$ip = Read-Host "Enter target IP address"
$port = Read-Host "Enter target port"

if ($port -notmatch '^\d+$') {
    Write-Error "Invalid port: $port"
    exit 1
}

Write-Host ""
Write-Host "Run these commands on the NAC to accept a connection"
Write-Host "  mkdir -p /tmp/ssh"
Write-Host "  iptables -I INPUT 1 -p tcp --dport ${port} -j ACCEPT"
Write-Host "  iptables -I OUTPUT 1 -p tcp --sport ${port} -j ACCEPT"


$nacFiles = Join-Path $PSScriptRoot "..\..\nac-uart-manager\src\nac_manager\nac_files"
$files = @(
    (Join-Path $nacFiles "tmp\ssh\dropbearmulti"),
    (Join-Path $PSScriptRoot "start.sh")
)

foreach ($path in $files) {
    $name = Split-Path $path -Leaf
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        Write-Warning "File not found: $path -- skipping"
        continue
    }

    Write-Host ""
    Write-Host "On the target (NAC), start the listener:"
    Write-Host "  busybox nc -l -p ${port} > /tmp/ssh/${name}"
    Read-Host "Press Enter once it is running to transfer '$name'"

    Write-Host "Transferring '$name' to ${ip}:${port} ..."
    try {
        $client = [System.Net.Sockets.TcpClient]::new($ip, [int]$port)
        try {
            $stream = $client.GetStream()
            $file = [System.IO.File]::OpenRead($path)
            try {
                $file.CopyTo($stream)
                $stream.Flush()
            }
            finally {
                $file.Dispose()
            }
        }
        finally {
            $client.Dispose()
        }
        Write-Host "Finished transferring '$name'."
    }
    catch {
        Write-Error "Failed to transfer '$name': $_"
    }
}

Write-Host ""
Write-Host "Run these commands on the NAC to disable the transfer port"
Write-Host "  iptables -D INPUT -p tcp --dport ${port} -j ACCEPT"
Write-Host "  iptables -D OUTPUT -p tcp --sport ${port} -j ACCEPT"

Write-Host ""
Write-Host "Start SSH on the NAC (port 2222)"
Write-Host "  sh /tmp/ssh/start.sh"
