# Gopher (FL Studio 2026) bridge over Windows UI Automation - v0.5.1 (no foreground input; status also reports
# gopher_document_present, dialog_open and fl_main_windows for the Python-side open_panel action, which sends Alt+F1)
# Part of "Selekta MCP Studio FL Community". Called by gopher.py; prints one JSON object.
# Uses the visible Gopher panel only: automation ids chat-input, chat-submit, new-chat-button, fl-bridge-status.
# Never reads the WebView document URL (it contains session data).
# Approval buttons are touched ONLY by the explicit actions 'approve' / 'deny' (see below), never by send/read.
#
# Request state machine (state file, written atomically; old requests go to request_history.jsonl):
#   send    -> sending -> pending (message visible in the chat) | failed (not in chat, text still in box) | unknown
#              refused while the recorded request is sending/pending/awaiting_approval/unknown
#   senddraft -> only after a send that ended with PANEL_CLOSED_ITSELF, with the same RequestId: presses the button for the text
#              that send left in the input, never writes text
#   read    -> pending | awaiting_approval | completed | unknown   (never 'completed' for approvals or progress;
#              only text AFTER our whole message counts; without our message in the chat the result is unknown)
#   newchat -> refused while a request is unresolved; ok only if the dialog was confirmed and is gone, the input
#              is back and the last lines of the old conversation are gone
#   completed = stable text (4 identical reads, 8 if a progress line appeared), not a signal from Gopher.
#              The count is kept in the state file, so short reads (even TimeoutSec 0) accumulate across calls.
#   approve / deny -> only for the RECORDED request, only when it is awaiting_approval, only with the same RequestId,
#              our whole message visible before the prompt, the prompt text on screen exactly equal to
#              ExpectedPromptB64 (the caller echoes what it was shown), and EXACTLY ONE enabled Button inside the
#              Gopher document whose accessible name is in the allowlist (approve: Approve/Allow/Zezwol/Zatwierdz;
#              deny: Deny/Reject/Odmow). The button is activated with InvokePattern only (no focus, no foreground
#              call, no keys, no mouse). Anything else is refused with outcome not_executed and nothing is clicked.
#              Afterwards the panel is re-read (bounded by TimeoutSec) and the new status is returned.
[CmdletBinding()]
param(
    [ValidateSet('status', 'open', 'send', 'senddraft', 'read', 'newchat', 'approve', 'deny')][string]$Action = 'status',
    [string]$QuestionB64 = '',
    [string]$ExpectedPromptB64 = '',
    [string]$RequestId = '',
    [int]$TimeoutSec = 30,
    [string]$StateFile = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes

$AE = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$CT = [System.Windows.Automation.ControlType]
$Boilerplate = @('Gopher is an AI-supported agent.', '.', ',')
$ApprovalRegex = '(?i)^(selected:\s*$|(selected:\s*)?(approve|approved|deny|denied|reject|allow|zatwierd\w*|odrzu\w*)\b)'
# progress indicators shown while Gopher works: a single braille spinner character, "Controlling FL Studio..."
$ProgressRegex = '^[\u2800-\u28FF]$|^(?i)(controlling fl studio|loading|thinking)'
$SpinnerRegex = '^[\u2800-\u28FF]$'
# a new enabled button like "Stop" / "Stop generating" means Gopher is still generating
$BusyButtonRegex = '(?i)^(stop|cancel generation|zatrzymaj)'
# accessible names of the only buttons 'approve' / 'deny' may activate (exact, case-insensitive; ASCII source file:
# non-ASCII letters are built from code points)
$ApproveNames = @('approve', 'allow', ('zezw' + [char]0x00F3 + 'l'), ('zatwierd' + [char]0x017A))
$DenyNames = @('deny', 'reject', ('odm' + [char]0x00F3 + 'w'))
# a recorded request in one of these states blocks a new message and a new chat
$BlockingStatuses = @('sending', 'pending', 'awaiting_approval', 'unknown')
# stable identical reads needed before a reply counts as complete (more if a progress line was seen)
$StableReads = 4
$StableReadsAfterProgress = 8

function Write-Result($obj) {
    Write-Output ($obj | ConvertTo-Json -Depth 6 -Compress)
    exit 0
}

function Get-FLProcess {
    $procs = @(Get-Process -Name FL64, FL -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowHandle -ne [IntPtr]::Zero })
    # nothing was typed or pressed yet: for an action this is a refusal, not an unclear result
    $state = if (@('send', 'senddraft', 'newchat', 'approve', 'deny') -contains $Action) { 'not_executed' } else { 'unknown' }
    if ($procs.Count -eq 0) { Write-Result @{ ok = $false; status = $state; outcome = 'not_executed'; code = 'FL_NOT_RUNNING'; error = 'FL Studio is not running.' } }
    if ($procs.Count -gt 1) {
        Write-Result @{ ok = $false; status = $state; outcome = 'not_executed'; code = 'SEVERAL_FL'; error = ('Several FL Studio instances are running (PIDs ' + (($procs | ForEach-Object { $_.Id }) -join ', ') + '). Close the extra ones.') }
    }
    return $procs[0]
}

function Find-ById($root, [string]$id) {
    $cond = New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $id)
    return $root.FindFirst($Scope::Descendants, $cond)
}

function Get-FLWindows($proc) {
    # FL (Delphi) owns several top-level windows; MainWindowHandle may be the hidden application window.
    $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $proc.Id)
    $wins = @($AE::RootElement.FindAll($Scope::Children, $cond))
    $main = @($wins | Where-Object { $_.Current.ClassName -eq 'TFruityLoopsMainForm' })
    return @($main + @($wins | Where-Object { $_.Current.ClassName -ne 'TFruityLoopsMainForm' }))
}

function Find-InFL($proc, [string]$id) {
    foreach ($w in (Get-FLWindows $proc)) {
        $e = Find-ById $w $id
        if ($e -ne $null) { return @{ root = $w; element = $e } }
    }
    return $null
}

function Test-GopherDocument($proc) {
    # the panel's WebView document is named "Gopher" when the panel is open (even while it re-renders)
    $cond = New-Object System.Windows.Automation.AndCondition(
        (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::Document)),
        (New-Object System.Windows.Automation.PropertyCondition($AE::NameProperty, 'Gopher')))
    foreach ($w in (Get-FLWindows $proc)) {
        if ($w.FindFirst($Scope::Descendants, $cond) -ne $null) { return $true }
    }
    return $false
}

function Get-GopherDocument($proc) {
    $cond = New-Object System.Windows.Automation.AndCondition(
        (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::Document)),
        (New-Object System.Windows.Automation.PropertyCondition($AE::NameProperty, 'Gopher')))
    foreach ($w in (Get-FLWindows $proc)) {
        $d = $w.FindFirst($Scope::Descendants, $cond)
        if ($d -ne $null) { return @{ root = $w; doc = $d } }
    }
    return $null
}

function Get-Panel($proc, [bool]$openIfMissing) {
    $hit = Find-InFL $proc 'chat-input'
    # the panel re-renders (e.g. right after "new chat"): wait for the input before assuming it is closed
    for ($i = 0; $i -lt 8 -and $hit -eq $null; $i++) {
        Start-Sleep -Milliseconds 400
        $hit = Find-InFL $proc 'chat-input'
    }
    # Deliberately never open/restore/focus a window. The argument is retained
    # for compatibility; a missing panel is an unmet prerequisite, not a hotkey fallback.
    if ($hit -eq $null) {
        $wins = Get-FLWindows $proc
        $root = if ($wins.Count -gt 0) { $wins[0] } else { $AE::FromHandle($proc.MainWindowHandle) }
        return @{ root = $root; chatInput = $null; windows = $wins.Count }
    }
    return @{ root = $hit.root; chatInput = $hit.element; windows = (Get-FLWindows $proc).Count }
}

function Get-Document($element) {
    $walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
    $node = $element
    while ($node -ne $null) {
        try { if ($node.Current.ControlType -eq $CT::Document) { return $node } } catch {}
        $node = $walker.GetParent($node)
    }
    return $null
}

function Test-PanelTextNode([string]$kind, [bool]$hasNamedListParent) {
    # Chromium exposes prose inside <li> as ListItem.Name, and only inline code
    # as child Text nodes. Read the whole item once, never just those fragments.
    return (-not $hasNamedListParent -and $kind -in @('ControlType.Text', 'ControlType.ListItem'))
}

function Get-PanelState($doc) {
    $texts = New-Object System.Collections.Generic.List[string]
    $buttons = New-Object System.Collections.Generic.List[string]
    $all = $doc.FindAll($Scope::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    foreach ($e in $all) {
        try {
            $ct = $e.Current.ControlType
            $name = $e.Current.Name
            if (-not $name) { continue }
            $name = $name.Trim()
            if (-not $name) { continue }
            $listParent = $false
            if ($ct -eq $CT::Text -or $ct -eq $CT::ListItem) {
                $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
                $parent = $walker.GetParent($e)
                while ($parent -ne $null -and $parent.Current.ControlType -ne $CT::Document) {
                    if ($parent.Current.ControlType -eq $CT::ListItem -and $parent.Current.Name.Trim()) {
                        $listParent = $true; break
                    }
                    $parent = $walker.GetParent($parent)
                }
            }
            if (Test-PanelTextNode $ct.ProgrammaticName $listParent) { $texts.Add($name) }
            elseif ($ct -eq $CT::Button -and $e.Current.IsEnabled) { $buttons.Add($name) }  # decided/disabled prompts drop out
        } catch {}
    }
    return @{ texts = @($texts); buttons = @($buttons) }
}

function Get-BridgeStatus($root) {
    $s = Find-ById $root 'fl-bridge-status'
    if ($s -eq $null) { return $null }
    $parts = @()
    foreach ($v in @($s.Current.Name, $s.Current.HelpText)) { if ($v) { $parts += $v.Trim() } }
    try {
        $full = $s.GetCurrentPropertyValue($AE::FullDescriptionProperty)
        if ($full) { $parts += ([string]$full).Trim() }
    } catch {}
    return (($parts | Select-Object -Unique) -join ' | ')
}

function Read-State {
    if (-not $StateFile -or -not (Test-Path -LiteralPath $StateFile)) { return $null }
    return ([IO.File]::ReadAllText($StateFile, [Text.Encoding]::UTF8) | ConvertFrom-Json)
}

function Write-State($state) {
    # atomic: write a temp file next to the target, then replace
    $tmp = $StateFile + '.tmp'
    [IO.File]::WriteAllText($tmp, ($state | ConvertTo-Json -Depth 5 -Compress), [Text.Encoding]::UTF8)
    Move-Item -LiteralPath $tmp -Destination $StateFile -Force
}

function Normalize-Text([string]$s) {
    if ($null -eq $s) { return '' }
    return ($s -replace '\s+', ' ').Trim()
}

function Test-IsEcho([string]$t, [string]$question) {
    # single-line check (kept for callers); multi-line echoes are consumed in Get-NewContent
    $tn = Normalize-Text $t; $qn = Normalize-Text $question
    if ($tn -eq $qn) { return $true }
    if ($tn.Length -ge 20 -and $qn.StartsWith($tn)) { return $true }
    return $false
}

function Get-FirstNewIndex($beforeTexts, $afterTexts) {
    $i = 0
    while ($i -lt $beforeTexts.Count -and $i -lt $afterTexts.Count -and $beforeTexts[$i] -eq $afterTexts[$i]) { $i++ }
    return $i
}

function Find-EchoSpan($texts, [int]$start, [string]$question) {
    # Our WHOLE message as consecutive text nodes (split anywhere), searched from $start.
    # Returns @{ first; last } or $null. A fixed prefix alone never matches: every character must be there.
    $qn = Normalize-Text $question
    if (-not $qn) { return $null }
    # Exact pre-submit ValuePattern readback is already mandatory. Markdown can
    # change the accessible rendering of code, so new tagged requests use BOTH
    # unique boundary receipts rather than requiring a byte-identical rendering.
    $beginMatch = [regex]::Match($question, '^STUDIO REQUEST BEGIN ([a-f0-9]{12})\r?\n')
    if ($beginMatch.Success) {
        $rid = $beginMatch.Groups[1].Value
        $begin = 'STUDIO REQUEST BEGIN ' + $rid
        $end = 'STUDIO REQUEST END ' + $rid
        if ($question.TrimEnd().EndsWith($end)) {
            for ($k = $start; $k -lt $texts.Count; $k++) {
                $tn = Normalize-Text $texts[$k]
                if (-not ($tn -eq $begin -or $tn.StartsWith($begin + ' '))) { continue }
                for ($j = $k; $j -lt $texts.Count; $j++) {
                    $tail = Normalize-Text $texts[$j]
                    if ($tail -eq $end -or $tail.EndsWith(' ' + $end)) {
                        return @{ first = $k; last = $j }
                    }
                }
            }
        }
        return $null
    }
    for ($k = $start; $k -lt $texts.Count; $k++) {
        $rest = $qn; $j = $k; $first = $true
        while ($rest -and $j -lt $texts.Count) {
            $tn = Normalize-Text $texts[$j]
            if (-not $tn) { $j++; continue }
            if (-not $rest.StartsWith($tn)) { break }
            if ($first -and $tn.Length -lt 8 -and $tn -ne $rest) { break }
            $rest = $rest.Substring($tn.Length).TrimStart(); $j++; $first = $false
        }
        if (-not $rest) { return @{ first = $k; last = $j - 1 } }
    }
    return $null
}

function Get-NewContent($beforeTexts, $beforeButtons, $after, [string]$question) {
    # Only text AFTER our own message counts as its answer; without our message in the chat nothing is
    # correlated (echo_found = false) and the read can never be 'completed'.
    $i = Get-FirstNewIndex $beforeTexts $after.texts
    $span = Find-EchoSpan $after.texts $i $question
    $from = if ($span) { $span.last + 1 } else { $i }
    $answer = @(); $approvalTexts = @(); $answerAfterApproval = 0
    $progressAtEnd = $false; $progressSeen = $false; $spinnerVisible = $false
    for ($j = $from; $j -lt $after.texts.Count; $j++) {
        $t = $after.texts[$j]
        if ($Boilerplate -contains $t) { continue }
        if ($t.Length -le 40 -and $t -match $ProgressRegex) {
            $progressAtEnd = $true; $progressSeen = $true
            if ($t -match $SpinnerRegex) { $spinnerVisible = $true }   # animated; gone when Gopher is done
            continue
        }
        if ($t.Length -le 40 -and $t -match $ApprovalRegex) { $approvalTexts += $t; $answerAfterApproval = 0; $progressAtEnd = $false; continue }
        $answer += $t
        $answerAfterApproval++
        $progressAtEnd = $false
    }
    $newButtons = @($after.buttons | Where-Object { $beforeButtons -notcontains $_ })
    $approvalButtons = @($newButtons | Where-Object { $_ -match $ApprovalRegex })   # enabled, new approval controls
    $busyButtons = @($newButtons | Where-Object { $_ -match $BusyButtonRegex })
    $awaiting = ($approvalButtons.Count -gt 0) -or ($approvalTexts.Count -gt 0 -and $answerAfterApproval -eq 0)
    return @{
        echo_found = ($span -ne $null)
        answer_lines = $answer
        new_buttons = $newButtons
        approval_texts = $approvalTexts
        approval_buttons = $approvalButtons
        awaiting_approval = $awaiting
        in_progress = ($progressAtEnd -or $spinnerVisible -or $busyButtons.Count -gt 0)
        progress_seen = $progressSeen
    }
}

function Get-TextsBelow($texts, [string]$prompt, $buttonNames) {
    # what stands after the last showing of the prompt, without button names, progress lines and boilerplate
    $below = @()
    foreach ($raw in $texts) {
        $t = Normalize-Text $raw
        if ($t -ceq $prompt) { $below = @(); continue }
        if (-not $t -or $Boilerplate -contains $t -or $buttonNames -contains $t.ToLowerInvariant()) { continue }
        if ($t.Length -le 40 -and $t -match $ProgressRegex) { continue }
        $below += $t
    }
    return $below
}

function Resolve-Status($new, [int]$stable) {
    # awaiting_approval: an approval prompt is showing and no answer followed it yet
    # completed: a real answer line (not echo/boilerplate/approval/progress), no visible progress, and N identical
    # reads (N = 4, or 8 if a progress line appeared during this request: a pause in generation looks the same).
    # This is "stable text", not a signal from Gopher that it finished: verify project changes with fl_state.
    if (-not $new.echo_found) { return 'pending' }   # keep polling: our message may still be rendering
    if ($new.awaiting_approval -and $stable -ge 1) { return 'awaiting_approval' }
    $need = if ($new.progress_seen) { $StableReadsAfterProgress } else { $StableReads }
    if (-not $new.awaiting_approval -and -not $new.in_progress -and $new.answer_lines.Count -gt 0 -and $stable -ge $need) { return 'completed' }
    return 'pending'
}

function Test-EchoPresent($beforeTexts, $afterTexts, [string]$question) {
    # did our whole message appear as a new chat entry? (the only positive proof that Gopher accepted it)
    $i = Get-FirstNewIndex $beforeTexts $afterTexts
    return ((Find-EchoSpan @($afterTexts) $i $question) -ne $null)
}

function Resolve-ReadStatus([string]$status, $new) {
    # final status of a read: an answer or approval that cannot be tied to our message is never trusted
    if (-not $new.echo_found) { return 'unknown' }
    return $status
}

function Resolve-NewChatOutcome($beforeTexts, $afterTexts, [bool]$dialogSeen, [bool]$confirmed, [bool]$dialogOpen, [bool]$ready) {
    # ok only with positive evidence: the dialog (if any) was confirmed and is gone, the input is back and the
    # last lines of the old conversation (any length) are gone. No old lines / no change = not proven.
    $old = @($beforeTexts | Where-Object { $Boilerplate -notcontains $_ -and $_ -ne 'Create New Chat' } | Select-Object -Last 5)
    $still = @($old | Where-Object { @($afterTexts) -contains $_ })
    $cleared = ($old.Count -gt 0 -and $still.Count -eq 0)
    $err = $null
    if ($dialogOpen) { $err = 'The "Create New Chat" dialog is still open.' }
    elseif ($dialogSeen -and -not $confirmed) { $err = 'The confirmation dialog appeared but Confirm was not clicked.' }
    elseif (-not $ready) { $err = 'The chat input did not come back.' }
    elseif ($old.Count -eq 0) { $err = 'No earlier conversation text was visible, so a change cannot be proven (the chat may already have been empty).' }
    elseif (-not $cleared) { $err = 'Text of the old conversation is still visible: a new chat was not confirmed.' }
    return @{ ok = ($err -eq $null); cleared = $cleared; error = $err }
}

function Resolve-SendOutcome($inputRead, [bool]$echoSeen, [string]$question) {
    # sent: our message is visible in the chat.  not_sent: no echo AND the input still holds exactly our text.
    # unknown: anything else (input unreadable, input empty but no echo, other text) - never report it as safe.
    if ($echoSeen) { return 'sent' }
    if (-not $inputRead.ok) { return 'unknown' }
    if ((Normalize-Text $inputRead.value) -eq (Normalize-Text $question)) { return 'not_sent' }
    return 'unknown'
}

function Test-BlockingStatus([string]$status) {
    return ($BlockingStatuses -contains $status)
}

function Read-InputValue($proc) {
    # re-find the input every time: the WebView may replace the element when it re-renders
    try {
        $hit = Find-InFL $proc 'chat-input'
        if ($hit -eq $null) { return @{ ok = $false; value = $null } }
        $v = $hit.element.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
        return @{ ok = $true; value = [string]$v }
    } catch { return @{ ok = $false; value = $null } }
}

function Get-ChatDoc($proc, $panel) {
    $g = Get-GopherDocument $proc
    if ($g -ne $null) { return $g.doc }
    if ($panel -and $panel.chatInput) { $d = Get-Document $panel.chatInput; if ($d -ne $null) { return $d } }
    return $panel.root
}

function Wait-Echo($proc, $panel, $beforeTexts, [string]$question, [int]$tries) {
    for ($k = 0; $k -lt $tries; $k++) {
        Start-Sleep -Milliseconds 300
        try {
            $texts = (Get-PanelState (Get-ChatDoc $proc $panel)).texts
            if (Test-EchoPresent $beforeTexts $texts $question) { return $true }
        } catch {}
    }
    return $false
}

function Archive-State($state, [string]$reason) {
    # keep a history of requests instead of silently deleting them
    if (-not $StateFile) { return }
    $hist = Join-Path (Split-Path -Parent $StateFile) 'request_history.jsonl'
    $rec = [ordered]@{ archived_at = (Get-Date).ToString('o'); reason = $reason; request_id = $state.request_id
                       status = $state.status; sent_at = $state.sent_at; fl_pid = $state.fl_pid; fl_title = $state.fl_title }
    [IO.File]::AppendAllText($hist, (($rec | ConvertTo-Json -Compress) + "`n"), [Text.Encoding]::UTF8)
}

function Get-FLTitle($proc) {
    try { $w = @(Get-FLWindows $proc); if ($w.Count -gt 0) { return [string]$w[0].Current.Name } } catch {}
    return $null
}

function Send-Message($proc, $panel, [string]$question, $beforeTexts, [bool]$draftReady = $false) {
    # Only accessibility patterns; never focus, restore, click coordinates or type keys.
    # "not_sent" is returned only BEFORE invoking submit. After invocation,
    # absent echo is unknown even if the input still contains our text.
    $method = 'uia_patterns_only'
    try {
        $vp = $panel.chatInput.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
        if (-not $draftReady) {
            if (-not [string]::IsNullOrWhiteSpace([string]$vp.Current.Value)) {
                return @{ outcome = 'not_sent'; method = $method; code = 'EXISTING_DRAFT_PRESERVED' }
            }
            $vp.SetValue($question)
            Start-Sleep -Milliseconds 200
        }
        if ($vp.Current.Value -cne $question) {
            return @{ outcome = 'not_sent'; method = $method; code = 'INPUT_VALUE_NOT_CONFIRMED' }
        }
    } catch {
        return @{ outcome = 'not_sent'; method = $method; code = 'INPUT_PATTERN_UNAVAILABLE' }
    }
    # An unpinned panel slides away when the text is set (FL 26.2.3); the text stays in it, and the caller opens it again
    # and asks for 'senddraft'. Both are found again until the button is active and the input still holds exactly this question.
    $submit = $null
    for ($k = 0; $k -lt 8 -and $submit -eq $null; $k++) {
        try {
            if ($k -ge 2 -and (Find-InFL $proc 'chat-input') -eq $null) { break }
            $hit = Find-InFL $proc 'chat-submit'
            if ($hit -ne $null -and $hit.element.Current.IsEnabled) {
                $held = Read-InputValue $proc
                if ($held.ok -and $held.value -ceq $question) { $submit = $hit.element }
            }
        } catch {}
        if ($submit -eq $null) { Start-Sleep -Milliseconds 400 }
    }
    if ($submit -eq $null) {
        $gone = $false
        try { $gone = ((Find-InFL $proc 'chat-input') -eq $null) } catch {}
        return @{ outcome = 'not_sent'; method = $method; code = $(if ($gone) { 'PANEL_CLOSED_ITSELF' } else { 'SUBMIT_REQUIRES_INPUT_EVENT' }) }
    }
    $invoke = $null
    try { $invoke = $submit.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern) } catch {}
    if ($invoke -eq $null) {
        return @{ outcome = 'not_sent'; method = $method; code = 'SUBMIT_PATTERN_UNAVAILABLE' }
    }
    try { $invoke.Invoke() } catch {
        return @{ outcome = 'unknown'; method = $method; code = 'SUBMIT_INVOCATION_UNCERTAIN' }
    }
    Start-Sleep -Milliseconds 700
    $gone = $false
    try { $gone = ((Find-InFL $proc 'chat-input') -eq $null) } catch {}
    if ($gone) { return @{ outcome = 'unknown'; method = $method; code = 'PANEL_HIDDEN_AFTER_SUBMIT' } }   # pressed once; 'read' proves it
    if (Wait-Echo $proc $panel $beforeTexts $question 10) {
        return @{ outcome = 'sent'; method = $method }
    }
    return @{ outcome = 'unknown'; method = $method; code = 'SUBMIT_WITHOUT_RECEIPT' }
}

try {
    $proc = Get-FLProcess

    if ($Action -eq 'status') {
        $panel = Get-Panel $proc $false
        $state = Read-State
        $inputValue = $null; $submitEnabled = $null; $submitFound = $false
        if ($panel.chatInput -ne $null) {
            try { $inputValue = $panel.chatInput.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch {}
            $sub = Find-ById $panel.root 'chat-submit'
            if ($sub -ne $null) { $submitFound = $true; $submitEnabled = $sub.Current.IsEnabled }
        }
        # for open_panel (Alt+F1 is a toggle): is a Gopher document or its "Create New Chat" Confirm/Cancel dialog
        # present although the input is missing? The status read itself must have worked for these to count.
        $gopherDocument = $false; $dialogOpen = $false
        if ($panel.chatInput -eq $null) {
            $gd = Get-GopherDocument $proc
            if ($gd -ne $null) {
                $gopherDocument = $true
                try {
                    $ps = Get-PanelState $gd.doc
                    $dialogOpen = (($ps.texts -contains 'Create New Chat') -or ($ps.buttons -contains 'Confirm'))
                } catch { $dialogOpen = $null }
            }
        }
        $mainHandles = @(Get-FLWindows $proc | Where-Object { $_.Current.ClassName -eq 'TFruityLoopsMainForm' } |
            ForEach-Object { [int64]$_.Current.NativeWindowHandle })
        Write-Result @{
            gopher_document_present = $gopherDocument
            dialog_open = $dialogOpen
            fl_main_windows = $mainHandles
            input_text = $inputValue
            submit_found = $submitFound
            submit_enabled = $submitEnabled
            ok = $true
            fl_running = $true
            fl_pid = $proc.Id
            panel_open = ($panel.chatInput -ne $null)
            fl_windows = $panel.windows
            bridge_status = (Get-BridgeStatus $panel.root)
            pending_request = if ($state) { @{ request_id = $state.request_id; status = $state.status; sent_at = $state.sent_at } } else { $null }
        }
    }

    if ($Action -eq 'newchat') {
        # Gopher asks "Create New Chat - This will clear your current chat history" (Confirm / Cancel).
        # Only that exact dialog is confirmed: it clears the Gopher chat, never the FL project.
        # Refused while a request is unresolved: clearing the chat would hide its outcome, and does not cancel
        # anything Gopher already did in FL. Resolve it first (gopher_ask reply or resolve).
        $prev = Read-State
        if ($prev -and (Test-BlockingStatus $prev.status) -and -not $Force) {
            Write-Result @{ ok = $false; status = $prev.status; request_id = $prev.request_id
                            error = ('Gopher request ' + $prev.request_id + ' is ' + $prev.status + '. Resolve it first (gopher_ask reply, or resolve after checking the project); a new chat would not undo it.') }
        }
        $g = Get-GopherDocument $proc
        if ($g -eq $null) { Write-Result @{ ok = $false; error = 'Gopher panel not found. Open and pin it first.' } }
        $beforeTexts = @((Get-PanelState $g.doc).texts)
        $dialogSeen = ($beforeTexts -contains 'Create New Chat')
        if (-not $dialogSeen) {
            $btn = Find-ById $g.root 'new-chat-button'
            if ($btn -eq $null) { Write-Result @{ ok = $false; error = 'new-chat-button not found.' } }
            $btn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
            Start-Sleep -Milliseconds 600
        }
        $confirmed = $false
        for ($i = 0; $i -lt 8 -and -not $confirmed; $i++) {
            $d = Get-GopherDocument $proc          # re-found: the WebView may re-render
            if ($d -ne $null -and (Get-PanelState $d.doc).texts -contains 'Create New Chat') {
                $dialogSeen = $true
                $bcond = New-Object System.Windows.Automation.AndCondition(
                    (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::Button)),
                    (New-Object System.Windows.Automation.PropertyCondition($AE::NameProperty, 'Confirm')))
                $cb = $d.doc.FindFirst($Scope::Descendants, $bcond)
                if ($cb -ne $null) {
                    $cb.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                    $confirmed = $true
                }
            }
            if (-not $confirmed) { Start-Sleep -Milliseconds 300 }
        }
        Start-Sleep -Milliseconds 800
        $ready = $false
        for ($i = 0; $i -lt 12 -and -not $ready; $i++) {   # wait until the fresh chat's input exists again
            if ((Find-InFL $proc 'chat-input') -ne $null) { $ready = $true } else { Start-Sleep -Milliseconds 400 }
        }
        $afterTexts = @()
        $g2 = Get-GopherDocument $proc
        if ($g2 -ne $null) { $afterTexts = @((Get-PanelState $g2.doc).texts) }
        $dialogOpen = ($afterTexts -contains 'Create New Chat')
        $out = Resolve-NewChatOutcome $beforeTexts $afterTexts $dialogSeen $confirmed $dialogOpen $ready
        if ($out.ok -and $prev) {
            Archive-State $prev 'new_chat'
            Remove-Item -LiteralPath $StateFile -Force
        }
        Write-Result @{ ok = $out.ok; new_chat = $out.ok; confirm_dialog_seen = $dialogSeen; confirm_dialog_confirmed = $confirmed
                        dialog_still_open = $dialogOpen; input_ready = $ready; old_conversation_cleared = $out.cleared
                        error = $out.error; bridge_status = (Get-BridgeStatus $g.root) }
    }

    $panel = Get-Panel $proc $true
    if ($panel.chatInput -eq $null) {
        Write-Result @{ ok = $false; status = $(if ($Action -eq 'read') { 'unknown' } else { 'not_executed' }); code = 'PANEL_UNAVAILABLE'; desktop_input = 'none'; error = 'Gopher panel unavailable. No window or keyboard fallback was attempted.' }
    }
    $bridge = Get-BridgeStatus $panel.root

    if ($Action -eq 'open') { Write-Result @{ ok = $true; panel_open = $true; bridge_status = $bridge } }

    if ($Action -eq 'send' -or $Action -eq 'senddraft') {
        if (-not $QuestionB64 -or -not $StateFile -or -not $RequestId) {
            Write-Result @{ ok = $false; error = 'send needs QuestionB64, RequestId and StateFile.' }
        }
        # 'sending' blocks too: if a previous send was interrupted, its message may have reached Gopher
        $prev = Read-State
        if ($prev -and (Test-BlockingStatus $prev.status) -and -not $Force) {
            Write-Result @{ ok = $false; status = $prev.status; request_id = $prev.request_id
                            error = ('Previous Gopher request ' + $prev.request_id + ' is ' + $prev.status + '. Resolve it with gopher_ask reply, or resolve after checking the project, before sending another message.') }
        }
        $draftReady = ($Action -eq 'senddraft')
        if ($draftReady -and (-not $prev -or $prev.request_id -ne $RequestId -or $prev.status -ne 'failed' -or $prev.code -ne 'PANEL_CLOSED_ITSELF')) {
            Write-Result @{ ok = $false; status = 'not_executed'; code = 'NO_DRAFT'; request_id = $RequestId; error = 'There is no text of this request waiting in the panel. Nothing was sent.' }
        }
        if ($prev -and -not $draftReady) { Archive-State $prev 'superseded' }
        $question = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($QuestionB64))
        $before = Get-PanelState (Get-ChatDoc $proc $panel)
        Write-State @{ request_id = $RequestId; fl_pid = $proc.Id; fl_title = (Get-FLTitle $proc); question = $question
                       texts = $before.texts; buttons = $before.buttons; status = 'sending'; sent_at = (Get-Date).ToString('o') }
        $res = Send-Message $proc $panel $question $before.texts $draftReady
        $st = Read-State
        if ($res.outcome -eq 'not_sent') {
            $st.status = 'failed'; $st | Add-Member -NotePropertyName code -NotePropertyValue $res.code -Force; Write-State $st
            Write-Result @{ ok = $false; status = 'not_executed'; code = $res.code; desktop_input = 'none'; request_id = $RequestId; input_method = $res.method
                            error = $(if ($res.code -eq 'PANEL_CLOSED_ITSELF') { 'Nothing was sent: FL closed the Gopher panel when the text was written into it, because the panel is not pinned (the pin is in its top right corner). Ask the user to open Gopher in FL (Alt+F1) and click the pin, then ask again.' } else { 'Submit was not invoked: accessibility-only input is unavailable or did not enable submission. Draft text may remain; no keyboard fallback was attempted.' }) }
        }
        if ($res.outcome -eq 'unknown') {
            $st.status = 'unknown'; Write-State $st
            Write-Result @{ ok = $false; status = 'unknown'; code = $res.code; request_id = $RequestId; input_method = $res.method
                            error = 'Could not confirm that Gopher received the message (it is not visible in the chat, but the input box does not simply still hold it). Call gopher_ask reply to see whether Gopher answers; do not resend.' }
        }
        $st.status = 'pending'; Write-State $st
        Write-Result @{ ok = $true; status = 'pending'; request_id = $RequestId; input_method = $res.method; send_confirmed = $true; bridge_status = $bridge }
    }

    if ($Action -eq 'read') {
        $state = Read-State
        if (-not $state) { Write-Result @{ ok = $false; status = 'unknown'; error = 'No Gopher request on record (send a message first).' } }
        if ($RequestId -and $state.request_id -ne $RequestId) {
            Write-Result @{ ok = $false; status = $state.status; request_id = $state.request_id
                            error = 'Requested id does not match the recorded Gopher request.' }
        }
        if ($state.fl_pid -ne $proc.Id) {
            $state.status = 'unknown'; Write-State $state
            Write-Result @{ ok = $false; status = 'unknown'; request_id = $state.request_id
                            error = 'FL Studio was restarted since the message was sent; the outcome is unknown. Check the project with fl_state.' }
        }
        if ($state.status -eq 'failed') {
            Write-Result @{ ok = $false; status = 'failed'; request_id = $state.request_id; error = 'That message was not sent.' }
        }
        $recorded = [string]$state.status
        $beforeTexts = @($state.texts); $beforeButtons = @($state.buttons); $question = [string]$state.question

        $deadline = (Get-Date).AddSeconds([Math]::Max(0, $TimeoutSec))
        $prevSig = $null; $stable = 0; $status = 'pending'; $new = $null
        # carry the stability count across reads: several short reads (even wait_s=0) add up like one long one
        if ($state.PSObject.Properties['last_sig']) { $prevSig = [string]$state.last_sig; $stable = [int]$state.stable_reads }
        do {
            $after = Get-PanelState (Get-ChatDoc $proc $panel)   # re-found each time: the panel may re-render
            $sig = ($after.texts -join "`n") + "`n#" + ($after.buttons -join '|')
            if ($sig -eq $prevSig) { $stable++ } else { $stable = 0 }
            $prevSig = $sig
            $new = Get-NewContent $beforeTexts $beforeButtons $after $question
            $status = Resolve-Status $new $stable
            if ($status -ne 'pending') { break }
            if ((Get-Date) -ge $deadline) { break }
            Start-Sleep -Seconds 1
        } while ($true)

        # nothing is 'completed' or 'awaiting_approval' unless our own whole message is visible before it
        $status = Resolve-ReadStatus $status $new
        $echoSeen = [bool]$new.echo_found

        $state.status = $status
        $state | Add-Member -NotePropertyName last_sig -NotePropertyValue $prevSig -Force
        $state | Add-Member -NotePropertyName stable_reads -NotePropertyValue $stable -Force
        $state | Add-Member -NotePropertyName updated_at -NotePropertyValue ((Get-Date).ToString('o')) -Force
        Write-State $state
        Write-Result @{
            ok = $true
            status = $status
            complete = ($status -eq 'completed')
            completion_basis = if ($status -eq 'completed') { 'stable_text' } else { $null }
            message_seen_in_chat = $echoSeen
            progress_seen = $new.progress_seen
            request_id = $state.request_id
            answer_lines = $new.answer_lines
            approval_texts = $new.approval_texts
            approval_buttons = $new.approval_buttons
            approval_prompt_seen = ($status -eq 'awaiting_approval')
            new_buttons = $new.new_buttons
            bridge_status = $bridge
            sent_at = $state.sent_at
        }
    }

    if ($Action -eq 'approve' -or $Action -eq 'deny') {
        # Explicit, owner-authorised decision on Gopher's permission prompt (the Python caller enforces the policy
        # switch, the prompt allowlist and the mutation lock). Every check below must hold, else nothing is clicked.
        $names = if ($Action -eq 'approve') { $ApproveNames } else { $DenyNames }
        function Refuse([string]$code, [string]$msg, $extra) {
            $r = @{ ok = $false; status = 'not_executed'; outcome = 'not_executed'; code = $code; desktop_input = 'none'; error = $msg; action = $Action }
            if ($extra) { foreach ($k in $extra.Keys) { $r[$k] = $extra[$k] } }
            Write-Result $r
        }
        $state = Read-State
        if (-not $state) { Refuse 'NO_REQUEST' 'No Gopher request on record.' $null }
        if ([string]$state.status -ne 'awaiting_approval') {
            Refuse 'NOT_AWAITING_APPROVAL' ('The recorded request is ' + $state.status + ', not awaiting_approval. Nothing was clicked.') @{ request_id = $state.request_id; recorded_status = $state.status }
        }
        if (-not $RequestId -or [string]$state.request_id -ne $RequestId) {
            Refuse 'REQUEST_MISMATCH' 'RequestId does not equal the recorded request. Nothing was clicked.' @{ recorded_request_id = $state.request_id }
        }
        if (-not $ExpectedPromptB64) { Refuse 'EXPECTED_PROMPT_REQUIRED' 'The caller must pass the prompt text it was shown.' $null }
        $expected = (Normalize-Text ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($ExpectedPromptB64))))
        if (-not $expected) { Refuse 'EXPECTED_PROMPT_REQUIRED' 'The expected prompt is empty.' $null }
        if ($state.fl_pid -ne $proc.Id) {
            $state.status = 'unknown'; Write-State $state
            Write-Result @{ ok = $false; status = 'unknown'; outcome = 'not_executed'; code = 'FL_RESTARTED'; request_id = $state.request_id; desktop_input = 'none'
                            error = 'FL Studio was restarted since the message was sent; nothing was clicked.' }
        }
        $gdoc = Get-GopherDocument $proc
        if ($gdoc -eq $null) { Refuse 'PANEL_UNAVAILABLE' 'The Gopher document was not found in FL. Nothing was clicked.' $null }
        $beforeTexts = @($state.texts); $beforeButtons = @($state.buttons); $question = [string]$state.question
        $after = Get-PanelState $gdoc.doc
        $new = Get-NewContent $beforeTexts $beforeButtons $after $question
        if (-not $new.echo_found) {
            Refuse 'MESSAGE_NOT_VISIBLE' 'Our own message is not visible before the prompt, so the prompt cannot be tied to this request. Nothing was clicked.' $null
        }
        # the prompt: approval texts shown after our message that are not themselves a button name
        $allNames = @($ApproveNames + $DenyNames)
        $prompts = @($new.approval_texts | ForEach-Object { Normalize-Text $_ } | Where-Object { $allNames -notcontains $_.ToLowerInvariant() })
        if ($prompts.Count -ne 1 -or $prompts[0] -cne $expected) {
            Refuse 'PROMPT_MISMATCH' 'The prompt on screen is not exactly the prompt the caller was shown. Nothing was clicked.' @{ prompts_shown = $prompts; expected_prompt = $expected }
        }
        # Anything readable after the prompt may be another, unknown request to which the button belongs.
        $below = @(Get-TextsBelow $after.texts $expected $allNames)
        if ($below.Count -gt 0) {
            Refuse 'TEXT_AFTER_PROMPT' 'There is more text below the known prompt, so it is not certain what the button belongs to. Nothing was clicked; the user decides in the Gopher panel.' @{ texts_below = $below; expected_prompt = $expected }
        }
        $buttonCond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::Button)
        $found = @()
        foreach ($b in @($gdoc.doc.FindAll($Scope::Descendants, $buttonCond))) {
            try {
                if (-not $b.Current.IsEnabled) { continue }
                $bn = (Normalize-Text $b.Current.Name).ToLowerInvariant()
                if ($names -contains $bn) { $found += $b }
            } catch {}
        }
        if ($found.Count -ne 1) {
            $named = @()
            try {
                foreach ($e in @($gdoc.doc.FindAll($Scope::Descendants, [System.Windows.Automation.Condition]::TrueCondition))) {
                    try {
                        $en = (Normalize-Text $e.Current.Name).ToLowerInvariant()
                        if ($names -contains $en) { $named += ($e.Current.ControlType.ProgrammaticName + ' enabled=' + $e.Current.IsEnabled) }
                    } catch {}
                }
            } catch {}
            $code = if ($found.Count -eq 0) { 'NO_MATCHING_BUTTON' } else { 'AMBIGUOUS_BUTTON' }
            Refuse $code ('Found ' + $found.Count + ' enabled Button(s) named ' + ($names -join '/') + ' in the Gopher panel; exactly one is required. Nothing was clicked.') @{ matching_buttons = $found.Count; enabled_buttons = @($after.buttons); same_name_elements = $named }
        }
        $target = $found[0]
        $buttonName = Normalize-Text $target.Current.Name
        $invoke = $null
        try { $invoke = $target.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern) } catch {}
        if ($invoke -eq $null) {
            Refuse 'INVOKE_PATTERN_UNAVAILABLE' 'The button has no Invoke pattern; no other way of pressing it is attempted. Nothing was clicked.' @{ button = $buttonName }
        }
        $decision = @{ decision = $Action; button = $buttonName; prompt = $expected; at = (Get-Date).ToString('o') }
        try { $invoke.Invoke() } catch {
            $state.status = 'unknown'
            $state | Add-Member -NotePropertyName last_decision -NotePropertyValue $decision -Force
            Write-State $state
            Write-Result @{ ok = $false; status = 'unknown'; outcome = 'unknown'; code = 'INVOKE_UNCERTAIN'; request_id = $state.request_id; button = $buttonName; desktop_input = 'none'
                            error = 'Invoking the button raised an error; whether it took effect is unknown.' }
        }
        # re-read like the reader (bounded): the decided prompt's buttons drop out, then Gopher continues
        $deadline = (Get-Date).AddSeconds([Math]::Max(0, $TimeoutSec))
        $prevSig = $null; $stable = 0; $status = 'pending'; $new2 = $null
        do {
            Start-Sleep -Milliseconds 700
            $after2 = Get-PanelState (Get-ChatDoc $proc $panel)
            $sig = ($after2.texts -join "`n") + "`n#" + ($after2.buttons -join '|')
            if ($sig -eq $prevSig) { $stable++ } else { $stable = 0 }
            $prevSig = $sig
            $new2 = Get-NewContent $beforeTexts $beforeButtons $after2 $question
            $adj = $new2.Clone()
            $adj.awaiting_approval = ($new2.approval_buttons.Count -gt 0)   # a decided prompt's text alone no longer blocks
            $status = Resolve-Status $adj $stable
            if ($status -ne 'pending') { break }
            if ((Get-Date) -ge $deadline) { break }
        } while ($true)
        $status = Resolve-ReadStatus $status $new2
        $state.status = $status
        $state | Add-Member -NotePropertyName last_sig -NotePropertyValue $prevSig -Force
        $state | Add-Member -NotePropertyName stable_reads -NotePropertyValue $stable -Force
        $state | Add-Member -NotePropertyName updated_at -NotePropertyValue ((Get-Date).ToString('o')) -Force
        $state | Add-Member -NotePropertyName last_decision -NotePropertyValue $decision -Force
        Write-State $state
        Write-Result @{
            ok = $true; status = $status; complete = ($status -eq 'completed'); outcome = 'applied'; action = $Action
            decision = $Action; button = $buttonName; prompt = $expected
            request_id = $state.request_id; message_seen_in_chat = [bool]$new2.echo_found
            answer_lines = $new2.answer_lines; approval_texts = $new2.approval_texts; approval_buttons = $new2.approval_buttons
            new_buttons = $new2.new_buttons; sent_at = $state.sent_at
        }
    }
}
catch {
    Write-Result @{ ok = $false; status = 'unknown'; error = ($_.Exception.Message) }
}
