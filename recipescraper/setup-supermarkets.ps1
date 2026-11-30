# setup-supermarkets.ps1
# One-shot setup for the Recipes-Meal-Planner grocery ordering providers.
#
# Run from inside the recipescraper folder:
#   powershell -ExecutionPolicy Bypass -File .\setup-supermarkets.ps1
#
# What it does:
#   1. Installs everything the providers need (basketeer, open-supermarkets,
#      playwright + Chromium, asdabot). Re-running is safe; installs are
#      idempotent and anything already installed is left alone.
#   2. Signs in to each supermarket you have an account with, skipping any
#      whose session already exists. Passwords are asked for interactively
#      (masked input), held only in this terminal session, and cleared at
#      the end. Nothing is written to disk and nothing is sent to chat.
#   3. Prints a status summary at the end.
#
# Morrisons and Waitrose have no sign-in step here: their adapters open a
# visible Chrome window with a saved profile, so you sign in on the site
# itself during the first supervised dry run. Aldi / Lidl have no online
# ordering, so there is nothing to set up for them.

$ErrorActionPreference = "Stop"

function Write-Step($msg) { Write-Host "`n== $msg ==" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "  OK: $msg" -ForegroundColor Green }
function Write-Skip($msg) { Write-Host "  SKIP: $msg" -ForegroundColor Yellow }
function Write-Info($msg) { Write-Host "  $msg" }

# --- 0. Sanity checks -------------------------------------------------------
if (-not (Test-Path ".\run_grocery_order.py")) {
    Write-Host "Run this from inside the recipescraper folder (where run_grocery_order.py lives)." -ForegroundColor Red
    exit 1
}
foreach ($cmd in @("node", "npm", "npx")) {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
        Write-Host "Cannot find '$cmd' on PATH. Install Node.js LTS first (winget install OpenJS.NodeJS.LTS), then restart this terminal." -ForegroundColor Red
        exit 1
    }
}

# --- 1. Installs ------------------------------------------------------------
Write-Step "Installing provider tools (safe to re-run)"
npm install -g basketeer open-supermarkets
npm install basketeer
npm install -D playwright
npx playwright install chromium

$venvPython = ".\.venv\Scripts\python.exe"
if (Test-Path $venvPython) {
    & $venvPython -m pip install asdabot==1.0.2
} else {
    Write-Info "No .venv found here; installing asdabot with system Python instead."
    python -m pip install asdabot==1.0.2
}

# --- 2. Helpers -------------------------------------------------------------
function Get-Password($prompt) {
    $secure = Read-Host $prompt -AsSecureString
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}

function Invoke-OpenSupermarketsLogin($providerId, $label, $sessionFile) {
    if (Test-Path $sessionFile) {
        Write-Skip "$label already signed in (session file exists)."
        return
    }
    $email = Read-Host "$label account email (blank to skip $label)"
    if ([string]::IsNullOrWhiteSpace($email)) {
        Write-Skip "$label skipped (no email given)."
        return
    }
    $password = Get-Password "$label password"
    $env:SUPERMARKET_EMAIL = $email
    $env:SUPERMARKET_PASSWORD = $password
    try {
        supermarket -p $providerId login
        if (Test-Path $sessionFile) { Write-Ok "$label signed in." }
        else { Write-Info "$label login ran but no session file appeared at $sessionFile - check the output above." }
    } finally {
        Remove-Item Env:\SUPERMARKET_EMAIL -ErrorAction SilentlyContinue
        Remove-Item Env:\SUPERMARKET_PASSWORD -ErrorAction SilentlyContinue
    }
}

# --- 3. Logins --------------------------------------------------------------
Write-Step "Signing in (existing sessions are skipped)"

# Tesco via basketeer - real Chrome window, sign in there.
$tescoSession = Join-Path $HOME ".basketeer\session.json"
if (Test-Path $tescoSession) {
    Write-Skip "Tesco already signed in (session file exists)."
} else {
    Write-Info "Tesco: a Chrome window will open - sign in to Tesco there."
    npx basketeer login
    if (Test-Path $tescoSession) { Write-Ok "Tesco signed in." }
}

# Sainsbury's and Ocado via the open-supermarkets CLI.
Invoke-OpenSupermarketsLogin "sainsburys" "Sainsbury's" (Join-Path $HOME ".sainsburys\session.json")
Invoke-OpenSupermarketsLogin "ocado" "Ocado" (Join-Path $HOME ".ocado\session.json")

# Asda via asdabot - browser sign-in; needs a saved delivery address on the
# Asda account before slots can be listed.
$asdaSession = Join-Path $HOME ".config\asdabot\account.json"
if (Test-Path $asdaSession) {
    Write-Skip "Asda already signed in (session file exists)."
} else {
    $asdabotExe = ".\.venv\Scripts\asdabot.exe"
    if (Test-Path $asdabotExe) { & $asdabotExe auth login }
    else { asdabot auth login }
    if (Test-Path $asdaSession) { Write-Ok "Asda signed in." }
}

Write-Info "Morrisons / Waitrose: no sign-in step here - you sign in on the site itself during the first supervised dry run."

# --- 4. Summary -------------------------------------------------------------
Write-Step "Status"
$checks = @(
    @{ Name = "Tesco";       File = (Join-Path $HOME ".basketeer\session.json") },
    @{ Name = "Sainsbury's"; File = (Join-Path $HOME ".sainsburys\session.json") },
    @{ Name = "Ocado";       File = (Join-Path $HOME ".ocado\session.json") },
    @{ Name = "Asda";        File = (Join-Path $HOME ".config\asdabot\account.json") }
)
foreach ($c in $checks) {
    if (Test-Path $c.File) { Write-Ok "$($c.Name): signed in." }
    else { Write-Host "  NOT SIGNED IN: $($c.Name)" -ForegroundColor Yellow }
}
Write-Info "Morrisons / Waitrose: ready once you have signed in on their sites during a dry run."
Write-Host "`nDone. Next step is a dry run from a weekly meal plan - nothing is ordered until you approve it." -ForegroundColor Cyan
