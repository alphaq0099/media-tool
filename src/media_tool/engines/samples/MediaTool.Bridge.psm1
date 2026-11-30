<#
.SYNOPSIS
    Helpers for writing a Media Tool script engine in PowerShell.

.DESCRIPTION
    The host writes one JSON object per line to this process's stdin. Import this
    module, call Read-MtConfig once, then handle plan/run/stop messages. Reply with
    Write-MtPlanned, Write-MtIssues, Write-MtProgress, Write-MtEvent or
    Write-MtResult, one object per line.

.EXAMPLE
    Import-Module "$PSScriptRoot\MediaTool.Bridge.psm1"
    $config = Read-MtConfig
#>

function Write-MtMessage {
    param([Parameter(Mandatory)] [hashtable] $Message)
    $json = $Message | ConvertTo-Json -Compress -Depth 20
    [Console]::Out.WriteLine($json)
    [Console]::Out.Flush()
}

function Read-MtMessage {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { return $null }
    if ([string]::IsNullOrWhiteSpace($line)) { return @{ type = 'empty' } }
    return $line | ConvertFrom-Json -AsHashtable
}

function Read-MtConfig {
    $message = Read-MtMessage
    if ($null -eq $message -or $message.type -ne 'config') {
        throw 'The first bridge message must be config.'
    }
    return $message
}

function Read-MtSecret {
    $message = Read-MtMessage
    if ($null -eq $message -or $message.type -ne 'secret') {
        throw 'Expected a secret message.'
    }
    return $message
}

function Write-MtProgress {
    param([int] $Done, [int] $Total, [string] $Label = '')
    Write-MtMessage @{ type = 'progress'; done = $Done; total = $Total; label = $Label }
}

function Write-MtEvent {
    param([string] $Event, [hashtable] $Data = @{})
    Write-MtMessage @{ type = 'event'; event = $Event; data = $Data }
}

function Write-MtLog {
    param([string] $Message, [string] $Level = 'info')
    Write-MtMessage @{ type = 'log'; level = $Level; message = $Message }
}

function Write-MtIssues {
    param([object[]] $Issues = @())
    Write-MtMessage @{ type = 'issues'; issues = $Issues }
}

function Write-MtPlanned {
    param([object[]] $Items = @(), [object[]] $Issues = @(), [string] $Summary = '')
    Write-MtMessage @{
        type = 'planned'; items = $Items; issues = $Issues
        summary = $Summary
        estimated_bytes = 0
    }
}

function Write-MtResult {
    param([bool] $Ok, [string] $Target = '', [long] $BytesWritten = 0, [string] $Message = '')
    Write-MtMessage @{
        type = 'result'; ok = $Ok; target = $Target
        bytes_written = $BytesWritten; message = $Message
    }
}

Export-ModuleMember -Function Read-MtMessage, Read-MtConfig, Read-MtSecret,
    Write-MtMessage, Write-MtProgress, Write-MtEvent, Write-MtLog, Write-MtIssues,
    Write-MtPlanned, Write-MtResult
