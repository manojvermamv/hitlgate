# CLI in a PowerShell script: gate a deploy on a human, fail closed on timeout.
#
#   Copy-Item .env.example .env.local    # fill TELEGRAM_BOT_TOKEN + HITL_ALLOWED_USERS
#   .\examples\cli_shell.ps1 staging
#
# Exit codes: 0 approved, 3 denied, 4 timed out, 5 cancelled, 2 config error.
param([string]$Env_ = "staging", [string]$Timeout = "10m")

Write-Host "About to deploy to $Env_."

& hitl ask "Deploy to $Env_?" `
  --option approve="Approve deploy" `
  --option deny="Reject" `
  --timeout $Timeout `
  --source deploy-script `
  --context examples/deploy-context.json `
  --json
$code = $LASTEXITCODE

switch ($code) {
  0 { Write-Host "approved -> deploying" }
  3 { Write-Error "denied by a human -> stopping"; exit 3 }
  4 { Write-Error "no answer in $Timeout -> refused (deny on timeout)"; exit 4 }
  default { Write-Error "could not ask (exit $code)"; exit $code }
}
