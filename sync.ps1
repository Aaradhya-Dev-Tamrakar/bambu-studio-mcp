param (
    [Alias("m")]
    [string]$Message,
    [switch]$WhatIf,
    [switch]$PullOnly,
    [switch]$Status,
    [switch]$Help,
    [switch]$SkipCI,
    [switch]$PR,
    [int]$Issue,
    [string]$Reviewer
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

function Invoke-Checked {
    param (
        [Parameter(Mandatory = $true)][string]$Program,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program $($Arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
}

if ($Help) {
    @"
Usage: .\sync.bat [options]

  -m, -Message <text>   Conventional commit message.
  -WhatIf               Preview the current branch and changed paths.
  -PullOnly             Fast-forward the current branch from origin.
  -Status               Show branch and working-tree status.
  -SkipCI               Add [skip ci] for documentation-only changes.
  -PR -Issue <number>   Open a PR after commit/push; body closes the issue.
  -Reviewer <handle>    Optional reviewer for -PR.
  /?, -help, --help     Show this help.

Commit/push is blocked on main. PRs are created from issue branches.
"@
    exit 0
}

$branch = (& git branch --show-current).Trim()
if ($LASTEXITCODE -ne 0 -or -not $branch) {
    throw "This directory is not on a Git branch."
}

if ($Status) {
    Write-Host "Branch: $branch"
    Invoke-Checked -Program "git" -Arguments @("status", "--short", "--branch")
    exit 0
}

if ($PullOnly) {
    Invoke-Checked -Program "git" -Arguments @("pull", "--ff-only", "origin", $branch)
    exit 0
}

if ($branch -eq "main") {
    throw "Refusing to commit or push on main; create an issue branch first."
}

$changes = @(& git status --porcelain)
if ($LASTEXITCODE -ne 0) {
    throw "Could not inspect Git status."
}
if ($changes.Count -eq 0) {
    if ($PR) {
        throw "No changes to commit; create the PR separately with gh pr create."
    }
    Write-Host "Working tree is clean."
    exit 0
}

if ($WhatIf) {
    Write-Host "[WhatIf] Branch: $branch"
    $changes | ForEach-Object { Write-Host "[WhatIf] $_" }
    if ($Message) { Write-Host "[WhatIf] Commit: $Message" }
    exit 0
}

if ($SkipCI) {
    $codePaths = $changes | Where-Object { $_ -match '(^|\s)(src/|tests/|pyproject\.toml|uv\.lock|\.github/workflows/)' }
    if ($codePaths.Count -gt 0) {
        throw "-SkipCI is limited to documentation-only changes."
    }
    if ($Message -notmatch '\[skip ci\]') {
        $Message = "$Message [skip ci]".Trim()
    }
}

if ($PR -and -not $Issue) {
    throw "-PR requires -Issue <number>."
}

Invoke-Checked -Program "uv" -Arguments @("run", "ruff", "check", "src", "tests")
Invoke-Checked -Program "uv" -Arguments @("run", "ruff", "format", "--check", "src", "tests")
Invoke-Checked -Program "uv" -Arguments @("run", "pytest")
Invoke-Checked -Program "git" -Arguments @("diff", "--check")

$stagedBefore = @(& git diff --cached --name-only)
if ($stagedBefore.Count -gt 0) {
    throw "Pre-staged changes exist; unstage or review them before sync."
}

Invoke-Checked -Program "git" -Arguments @("add", "-A")
Invoke-Checked -Program "git" -Arguments @("diff", "--cached", "--check")
if (-not $Message) {
    $Message = "feat(bambu-studio-mcp): update server package"
}
Invoke-Checked -Program "git" -Arguments @("commit", "-m", $Message)

$upstream = & git rev-parse --abbrev-ref --symbolic-full-name "@{u}" 2>$null
if ($LASTEXITCODE -eq 0 -and $upstream) {
    Invoke-Checked -Program "git" -Arguments @("push")
} else {
    Invoke-Checked -Program "git" -Arguments @("push", "--set-upstream", "origin", $branch)
}

if ($PR) {
    $scratch = Join-Path $PSScriptRoot "scratch"
    New-Item -ItemType Directory -Force -Path $scratch | Out-Null
    $bodyPath = Join-Path $scratch "pr_body.md"
    $body = @'
## Summary
- Publish the safe, local Bambu Studio MCP server and its Windows setup workflow.
- Keep physical printing and heater control manual.

Closes #ISSUE_NUMBER

## Verification
- `uv run ruff check src tests` — passed.
- `uv run ruff format --check src tests` — passed.
- `uv run pytest` — passed.
'@ -replace "ISSUE_NUMBER", [string]$Issue
    [System.IO.File]::WriteAllText($bodyPath, $body, [System.Text.UTF8Encoding]::new($false))
    $prArgs = @("pr", "create", "--base", "main", "--head", $branch, "--title", $Message, "--assignee", "AaradhyaDT", "--label", "enhancement", "--body-file", $bodyPath)
    if ($Reviewer) {
        $prArgs += @("--reviewer", $Reviewer)
    }
    Invoke-Checked -Program "gh" -Arguments $prArgs
}
