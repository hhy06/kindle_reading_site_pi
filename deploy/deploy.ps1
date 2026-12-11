# 把项目同步到树莓派并（重新）启动 systemd 服务。
#
# 用法（在项目根目录）：
#   powershell -ExecutionPolicy Bypass -File deploy\deploy.ps1
#
# 可选参数：
#   -User pi -HostName 192.168.1.99 -RemoteDir /home/pi/software/kindle_reading

param(
    [string]$User = "pi",
    [string]$HostName = "192.168.1.99",
    [string]$RemoteDir = "/home/pi/software/kindle_reading"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Target = "${User}@${HostName}"

Write-Host "==> 目标：$Target`:$RemoteDir"

# 不把本机的 Python 缓存带过去
Get-ChildItem -Path (Join-Path $ProjectRoot "app") -Filter "__pycache__" -Directory -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force

Write-Host "==> 创建远端目录"
ssh $Target "mkdir -p '$RemoteDir/app' '$RemoteDir/data'"

Write-Host "==> 上传代码和配置"
scp (Join-Path $ProjectRoot "run.py") "${Target}:$RemoteDir/"
scp (Join-Path $ProjectRoot "config.json") "${Target}:$RemoteDir/"
scp (Join-Path $ProjectRoot "README.md") "${Target}:$RemoteDir/"
scp -r (Join-Path $ProjectRoot "app") "${Target}:$RemoteDir/"
scp (Join-Path $PSScriptRoot "kindle-reading.service") "${Target}:/tmp/kindle-reading.service"

Write-Host "==> 安装并重启服务"
ssh $Target @"
sudo install -m 644 /tmp/kindle-reading.service /etc/systemd/system/kindle-reading.service
sudo systemctl daemon-reload
sudo systemctl enable kindle-reading
sudo systemctl restart kindle-reading
sleep 1
systemctl --no-pager --lines=15 status kindle-reading || true
"@

Write-Host ""
Write-Host "完成。检查地址： http://${HostName}:8473/"
Write-Host "查看日志： ssh $Target 'journalctl -u kindle-reading -f'"
