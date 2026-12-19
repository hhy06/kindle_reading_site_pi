# 通过 GitHub 同步代码并在树莓派上（重新）启动 systemd 服务。
#
# 用法（在项目根目录，工作区需已提交且干净）：
#   powershell -ExecutionPolicy Bypass -File deploy\deploy.ps1
#
# 可选参数：
#   -User pi -HostName 192.168.1.99 -RemoteDir /home/pi/software/kindle_reading -Branch master

param(
    [string]$User = "pi",
    [string]$HostName = "192.168.1.99",
    [string]$RemoteDir = "/home/pi/software/kindle_reading",
    [string]$Branch = "master"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Target = "${User}@${HostName}"

function Invoke-Checked {
    param(
        [string]$Command,
        [string[]]$Arguments
    )
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "命令失败（退出码 $LASTEXITCODE）：$Command $($Arguments -join ' ')"
    }
}

Push-Location $ProjectRoot
try {
    Write-Host "==> 检查本地仓库"
    $currentBranch = (& git rev-parse --abbrev-ref HEAD).Trim()
    if ($LASTEXITCODE -ne 0) { throw "无法读取当前 Git 分支" }
    if ($currentBranch -ne $Branch) {
        throw "当前分支是 $currentBranch，部署要求 $Branch"
    }

    $changes = @(& git status --porcelain)
    if ($LASTEXITCODE -ne 0) { throw "无法读取本地 Git 状态" }
    if ($changes.Count -gt 0) {
        throw "本地工作区有未提交修改，请先 commit 再部署"
    }

    Write-Host "==> 推送 $Branch 到 GitHub"
    $gitArgs = @("push", "origin", $Branch)
    Invoke-Checked git $gitArgs
}
finally {
    Pop-Location
}

Write-Host "==> 树莓派拉取并安装服务：$Target`:$RemoteDir"

$remoteScript = @'
set -eu

cd '__REMOTE_DIR__'

if [ ! -d .git ]; then
    echo '远端目录不是 Git 工作副本' >&2
    exit 1
fi

branch="$(git rev-parse --abbrev-ref HEAD)"
if [ "$branch" != '__BRANCH__' ]; then
    echo "远端当前分支是 $branch，部署要求 __BRANCH__" >&2
    exit 1
fi

if [ -n "$(git status --porcelain)" ]; then
    echo '远端工作区有未提交修改，已中止部署' >&2
    exit 1
fi

git pull --ff-only origin '__BRANCH__'

sudo install -m 644 deploy/kindle-reading.service /etc/systemd/system/kindle-reading.service
sudo systemctl daemon-reload
sudo systemctl enable kindle-reading
sudo systemctl restart kindle-reading
sleep 1
systemctl --no-pager --lines=15 status kindle-reading || true
'@

$remoteScript = $remoteScript.Replace('__REMOTE_DIR__', $RemoteDir).Replace('__BRANCH__', $Branch)
$remoteBytes = [System.Text.Encoding]::UTF8.GetBytes(($remoteScript -replace "`r`n", "`n"))
$encoded = [Convert]::ToBase64String($remoteBytes) -replace '\s', ''
$remoteCommand = "echo $encoded | base64 -d | bash -s"
$sshArgs = @($Target, $remoteCommand)
Invoke-Checked ssh $sshArgs

Write-Host ""
Write-Host "完成。检查地址： http://${HostName}:8473/"
Write-Host "查看日志： ssh $Target 'journalctl -u kindle-reading -f'"
