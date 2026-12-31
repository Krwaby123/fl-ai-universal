# Require an actual interpreter response, including for WindowsApps aliases.
$status = 0
$gitApp = Get-Command -Name git.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$foundGit = $false
if ($gitApp) {
    try {
        $version = & $gitApp.Source --version 2>$null
        $foundGit = ($LASTEXITCODE -eq 0 -and $version -match '^git version ')
    } catch { $foundGit = $false }
}
if ($foundGit) {
    Write-Output '[GIT=OK]'
} else {
    Write-Output '[GIT=MISSING] Git is unavailable.'
    $status = 1
}

$foundPython = $false
foreach ($runner in 'python', 'python3', 'py -3') {
    $app = Get-Command (($runner -split ' ')[0] + '.exe') -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$app) { continue }
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $app.Source
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.EnvironmentVariables['PYTHON_MANAGER_AUTOMATIC_INSTALL'] = 'false'
    $info.EnvironmentVariables.Remove('PYLAUNCHER_ALLOW_INSTALL')
    $info.Arguments = if ($runner -eq 'py -3') { '-3 ' } else { '' }
    $info.Arguments += '-I -B -X utf8 -c "import sys; print(''ready'' if sys.version_info >= (3, 9) else ''old'')"'
    try {
        $proc = [Diagnostics.Process]::Start($info)
        $output = $proc.StandardOutput.ReadToEndAsync()
        if (!$proc.WaitForExit(10000)) { $proc.Kill(); continue }
        if ($proc.ExitCode -eq 0 -and $output.Wait(1000) -and $output.Result.Trim() -eq 'ready') {
            $foundPython = $true
            Write-Output "[PYTHON=$runner] ready"
            break
        }
    } catch { continue }
}
if (!$foundPython) { Write-Output '[PYTHON=MISSING]' }
if (!$foundPython) { exit 1 }
exit $status
