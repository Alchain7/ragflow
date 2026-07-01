[CmdletBinding()]
param(
    [ValidateSet(
        "plan",
        "precheck",
        "backup",
        "stop-all",
        "stop-deps",
        "set-image",
        "pull-image",
        "build-image",
        "start-deps",
        "start-all",
        "init-db",
        "mysql-dry-run",
        "mysql-migrate",
        "health"
    )]
    [string]$Action = "plan",

    [string]$ProjectRoot = "",
    [string]$ProjectName = "docker",
    [string]$BackupDir = "",

    [string]$ComposeFile = "docker\docker-compose.yml",
    [string]$BaseComposeFile = "docker\docker-compose-base.yml",
    [string]$RagflowImage = "infiniflow/ragflow:v0.26.0",

    [string]$MysqlHost = "127.0.0.1",
    [int]$MysqlPort = 5455,
    [string]$MysqlUser = "root",
    [string]$MysqlPassword = "infini_rag_flow",
    [string]$MysqlDatabase = "rag_flow",

    [switch]$Force
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

if ([string]::IsNullOrWhiteSpace($BackupDir)) {
    if ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
        $scriptDir = if (-not [string]::IsNullOrWhiteSpace($PSScriptRoot)) {
            $PSScriptRoot
        } else {
            Split-Path -Parent $MyInvocation.MyCommand.Path
        }
        $ProjectRoot = (Resolve-Path (Join-Path $scriptDir "..\..")).Path
    } else {
        $ProjectRoot = (Resolve-Path $ProjectRoot).Path
    }
    $BackupDir = Join-Path $ProjectRoot ("backup\upgrade_0231_to_0260_" + (Get-Date -Format "yyyyMMdd_HHmmss"))
} elseif ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
    $scriptDir = if (-not [string]::IsNullOrWhiteSpace($PSScriptRoot)) {
        $PSScriptRoot
    } else {
        Split-Path -Parent $MyInvocation.MyCommand.Path
    }
    $ProjectRoot = (Resolve-Path (Join-Path $scriptDir "..\..")).Path
} else {
    $ProjectRoot = (Resolve-Path $ProjectRoot).Path
}

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Write-Warn {
    param([string]$Message)
    Write-Host "WARN: $Message" -ForegroundColor Yellow
}

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [Parameter(Mandatory = $true)][string[]]$Args
    )

    Write-Host "> $Exe $($Args -join ' ')" -ForegroundColor DarkGray
    & $Exe @Args
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $Exe $($Args -join ' ')"
    }
}

function Invoke-Compose {
    param(
        [Parameter(Mandatory = $true)][string]$File,
        [Parameter(Mandatory = $true)][string[]]$Args
    )

    Invoke-Checked "docker" (@("compose", "-p", $ProjectName, "-f", $File) + $Args)
}

function Get-EnvValue {
    param([string]$Name)

    $line = Get-Content (Join-Path $ProjectRoot "docker\.env") |
        Where-Object { $_ -match "^$([regex]::Escape($Name))=" } |
        Select-Object -First 1
    if (-not $line) { return "" }
    return ($line -split "=", 2)[1]
}

function Require-ProjectRoot {
    if (-not (Test-Path (Join-Path $ProjectRoot "pyproject.toml"))) {
        throw "ProjectRoot does not look like RAGFlow root: $ProjectRoot"
    }
    if (-not (Test-Path (Join-Path $ProjectRoot "docker\.env"))) {
        throw "Missing docker\.env under: $ProjectRoot"
    }
}

function Get-UpgradeVolumes {
    @(
        [pscustomobject]@{ Base = "mysql_data"; File = "mysql_backup.tar.gz"; Description = "MySQL database" },
        [pscustomobject]@{ Base = "minio_data"; File = "minio_backup.tar.gz"; Description = "MinIO object storage" },
        [pscustomobject]@{ Base = "redis_data"; File = "redis_backup.tar.gz"; Description = "Redis or Valkey cache/queue" },
        [pscustomobject]@{ Base = "esdata01"; File = "es_backup.tar.gz"; Description = "Elasticsearch indices" }
    )
}

function Get-VolumeName {
    param([string]$BaseName)
    return "${ProjectName}_${BaseName}"
}

function Test-VolumeExists {
    param([string]$Volume)
    $null = & docker volume inspect $Volume 2>$null
    return ($LASTEXITCODE -eq 0)
}

function Get-ContainersUsingVolume {
    param([string]$Volume)

    $rows = @()
    $containers = & docker ps --format "{{.ID}}|{{.Names}}"
    foreach ($line in $containers) {
        if ([string]::IsNullOrWhiteSpace($line)) {
            continue
        }

        $parts = $line -split "\|", 2
        $containerId = $parts[0]
        $containerName = $parts[1]

        $inspectJson = & docker inspect $containerId
        if ($LASTEXITCODE -ne 0) {
            continue
        }

        $inspect = $inspectJson | ConvertFrom-Json
        foreach ($mount in $inspect[0].Mounts) {
            $mountName = ""
            $mountSource = ""
            if ($null -ne $mount.Name) { $mountName = [string]$mount.Name }
            if ($null -ne $mount.Source) { $mountSource = [string]$mount.Source }

            if ($mountName -eq $Volume -or $mountSource.Contains($Volume)) {
                $rows += [pscustomobject]@{
                    Container = $containerName
                    Volume    = $Volume
                    Source    = $mountSource
                }
            }
        }
    }

    return $rows
}

function Assert-VolumesNotInUse {
    $using = @()
    foreach ($item in Get-UpgradeVolumes) {
        $volume = Get-VolumeName $item.Base
        if (Test-VolumeExists $volume) {
            $using += @(Get-ContainersUsingVolume $volume)
        }
    }

    if ($using.Count -gt 0 -and -not $Force) {
        $using | Format-Table -AutoSize
        throw "Some backup volumes are used by running containers. Stop RAGFlow first, or rerun with -Force if you understand the risk."
    }
}

function Show-Plan {
    Write-Host @"
RAGFlow v0.23.1 -> v0.26.0 helper

Typical safe order:

  1. .\tools\scripts\upgrade_0231_to_0260.ps1 -Action precheck
  2. .\tools\scripts\upgrade_0231_to_0260.ps1 -Action stop-all
  3. .\tools\scripts\upgrade_0231_to_0260.ps1 -Action backup -BackupDir D:\ragflow_backup_0231
  4. Upgrade the code tree to v0.26.0 and merge docker/conf changes.
  5. .\tools\scripts\upgrade_0231_to_0260.ps1 -Action set-image
  6. Pull or build the RAGFlow image:
       .\tools\scripts\upgrade_0231_to_0260.ps1 -Action pull-image
       OR
       .\tools\scripts\upgrade_0231_to_0260.ps1 -Action build-image -Force
  7. Start dependencies:
       .\tools\scripts\upgrade_0231_to_0260.ps1 -Action start-deps
  8. Initialize and migrate MySQL:
       .\tools\scripts\upgrade_0231_to_0260.ps1 -Action init-db
       .\tools\scripts\upgrade_0231_to_0260.ps1 -Action mysql-dry-run
       .\tools\scripts\upgrade_0231_to_0260.ps1 -Action mysql-migrate -Force
  9. Start RAGFlow app or start local backend/frontend.
 10. .\tools\scripts\upgrade_0231_to_0260.ps1 -Action health

Never use docker compose down -v during upgrade unless you intentionally want to delete data.
"@
}

function Run-Precheck {
    Write-Step "Project"
    Write-Host "ProjectRoot: $ProjectRoot"
    if (Test-Path (Join-Path $ProjectRoot ".git")) {
        & git -C $ProjectRoot branch --show-current
        & git -C $ProjectRoot rev-parse --short HEAD
    }

    Write-Step "RAGFlow version in pyproject.toml"
    Get-Content (Join-Path $ProjectRoot "pyproject.toml") |
        Select-String -Pattern '^version\s*='

    Write-Step "docker/.env values"
    Get-Content (Join-Path $ProjectRoot "docker\.env") |
        Select-String -Pattern "^(RAGFLOW_IMAGE|STACK_VERSION|EXPOSE_MYSQL_PORT|REDIS_PORT|MINIO_PORT|MINIO_CONSOLE_PORT|ES_PORT|DOC_ENGINE)="

    Write-Step "Docker images"
    & docker images --format "{{.Repository}}:{{.Tag}} {{.ID}}" |
        Select-String -Pattern "ragflow|elasticsearch|mysql|minio|valkey|redis"

    Write-Step "Expected Docker volumes"
    foreach ($item in Get-UpgradeVolumes) {
        $volume = Get-VolumeName $item.Base
        $exists = Test-VolumeExists $volume
        Write-Host ("{0,-24} {1,-8} {2}" -f $volume, $(if ($exists) { "exists" } else { "missing" }), $item.Description)
    }

    Write-Step "Running containers"
    & docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Image}}\t{{.Ports}}"
}

function Backup-Volumes {
    Write-Step "Checking running containers that use target volumes"
    Assert-VolumesNotInUse

    Write-Step "Backing up Docker volumes"
    New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
    Write-Host "BackupDir: $BackupDir"

    foreach ($item in Get-UpgradeVolumes) {
        $volume = Get-VolumeName $item.Base
        if (-not (Test-VolumeExists $volume)) {
            Write-Warn "Volume does not exist, skipped: $volume"
            continue
        }

        Write-Host "Backing up $volume -> $($item.File)"
        Invoke-Checked "docker" @(
            "run", "--rm",
            "-v", "${volume}:/source:ro",
            "-v", "$($BackupDir):/backup",
            "alpine",
            "tar", "czf", "/backup/$($item.File)", "-C", "/source", "."
        )
    }

    Write-Host ""
    Write-Host "Backup completed: $BackupDir" -ForegroundColor Green
}

function Set-RagflowImage {
    $envPath = Join-Path $ProjectRoot "docker\.env"
    Write-Step "Updating docker/.env RAGFLOW_IMAGE"
    $content = Get-Content -Raw -Path $envPath
    if ($content -match "(?m)^RAGFLOW_IMAGE=") {
        $content = [regex]::Replace($content, "(?m)^RAGFLOW_IMAGE=.*$", "RAGFLOW_IMAGE=$RagflowImage")
    } else {
        $content = $content.TrimEnd() + "`r`nRAGFLOW_IMAGE=$RagflowImage`r`n"
    }
    Set-Content -Path $envPath -Value $content -Encoding UTF8
    Write-Host "RAGFLOW_IMAGE=$RagflowImage"
}

function Build-RagflowImage {
    if (-not $Force) {
        $answer = Read-Host "Build Docker image '$RagflowImage' from current source? This can take a long time. Type YES to continue"
        if ($answer -ne "YES") {
            Write-Warn "Cancelled."
            return
        }
    }
    Write-Step "Building RAGFlow image"
    Invoke-Checked "docker" @("build", "-t", $RagflowImage, ".")
}

function Run-InitDb {
    Write-Step "Initializing database tables via v0.26.0 code"
    $env:PYTHONPATH = $ProjectRoot
    $env:NLTK_DATA = Join-Path $ProjectRoot "nltk_data"
    $env:PYTHONUTF8 = "1"
    Invoke-Checked "uv" @(
        "run", "python", "-c",
        "from api.db.db_models import init_database_tables as init_web_db; init_web_db()"
    )
}

function Run-MysqlMigration {
    param([bool]$Execute)

    if ($Execute -and -not $Force) {
        $answer = Read-Host "Run MySQL model-provider data migration against ${MysqlHost}:${MysqlPort}/${MysqlDatabase}? Type YES to continue"
        if ($answer -ne "YES") {
            Write-Warn "Cancelled."
            return
        }
    }

    $args = @(
        "run", "python", "tools/scripts/mysql_migration.py",
        "--stages", "tenant_model_provider,tenant_model_instance,tenant_model,model_id_config",
        "--host", $MysqlHost,
        "--port", "$MysqlPort",
        "--user", $MysqlUser,
        "--password", $MysqlPassword,
        "--database", $MysqlDatabase,
        "--database-version", "v0.26.0"
    )

    if ($Execute) {
        $args += @("--execute", "--mark-database-version-on-success")
    }

    Write-Step $(if ($Execute) { "Running MySQL migration" } else { "Dry-running MySQL migration" })
    Invoke-Checked "uv" $args
}

function Run-Health {
    $apiPort = Get-EnvValue "SVR_HTTP_PORT"
    if ([string]::IsNullOrWhiteSpace($apiPort)) { $apiPort = "9380" }

    Write-Step "Docker compose status"
    if (Test-Path (Join-Path $ProjectRoot $BaseComposeFile)) {
        Invoke-Compose $BaseComposeFile @("ps")
    }

    Write-Step "RAGFlow API version"
    try {
        & curl.exe --noproxy "*" -s "http://127.0.0.1:${apiPort}/api/v1/system/version"
        Write-Host ""
    } catch {
        Write-Warn "API version check failed. API Server may not be running on $apiPort."
    }

    Write-Step "RAGFlow healthz"
    try {
        & curl.exe --noproxy "*" -s "http://127.0.0.1:${apiPort}/api/v1/system/healthz"
        Write-Host ""
    } catch {
        Write-Warn "Health check failed. API Server may not be running on $apiPort."
    }
}

Require-ProjectRoot
Push-Location $ProjectRoot
try {
    switch ($Action) {
        "plan" { Show-Plan }
        "precheck" { Run-Precheck }
        "backup" { Backup-Volumes }
        "stop-all" { Invoke-Compose $ComposeFile @("down") }
        "stop-deps" { Invoke-Compose $BaseComposeFile @("stop", "mysql", "es01", "redis", "minio") }
        "set-image" { Set-RagflowImage }
        "pull-image" { Invoke-Checked "docker" @("pull", $RagflowImage) }
        "build-image" { Build-RagflowImage }
        "start-deps" { Invoke-Compose $BaseComposeFile @("up", "-d", "mysql", "es01", "redis", "minio") }
        "start-all" { Invoke-Compose $ComposeFile @("up", "-d") }
        "init-db" { Run-InitDb }
        "mysql-dry-run" { Run-MysqlMigration -Execute:$false }
        "mysql-migrate" { Run-MysqlMigration -Execute:$true }
        "health" { Run-Health }
    }
} finally {
    Pop-Location
}
