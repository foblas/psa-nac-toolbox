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


$files = @("dropbearmulti")

foreach ($name in $files) {
    $path = Join-Path $PSScriptRoot $name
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
Write-Host "Run this on the NAC to enable exec"
Write-Host "  chmod 700 /tmp/ssh/dropbear /tmp/ssh/dropbearkey"

Write-Host ""
Write-Host "Run these commands on the NAC to disable the transfer port"
Write-Host "  iptables -D INPUT -p tcp --dport ${port} -j ACCEPT"
Write-Host "  iptables -D OUTPUT -p tcp --sport ${port} -j ACCEPT"

Write-Host ""
Write-Host "Run these commands on the NAC to accept a connection"
Write-Host "  mkdir -p /tmp/ssh"
Write-Host "  iptables -I INPUT 1 -p tcp --dport 2222 -j ACCEPT"
Write-Host "  iptables -I OUTPUT 1 -p tcp --sport 2222 -j ACCEPT"

Write-Host ""
Write-Host "Start SSH on the NAC"
Write-Host "chmod +x /tmp/ssh/dropbearkey"
Write-Host "/tmp/ssh/dropbearkey -t ed25519 -f /tmp/ssh/hostkey"
Write-Host "/tmp/ssh/dropbear -F -B -p 2222 -r /tmp/ssh/hostkey"
Write-Host "chmod +x /tmp/ssh/start.sh"
