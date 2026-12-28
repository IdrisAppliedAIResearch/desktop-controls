# dsh-mobile-lock.ps1
# Re-applies the dsh web mobile patches after an @deepseek-ai/dsh update
# (npm updates overwrite dsh-web-frontend/dist/index.html and its assets).
#
# What it applies (all scoped so the desktop layout is unaffected):
#   1. Locked viewport meta  -> no pinch zoom, no iOS auto-zoom on input focus.
#   2. Document scroll lock  -> html/body/#root pinned to the screen,
#      internal app panes keep their own scroll.
#   3. dsh-mobile-rail.js    -> on narrow screens (< 900px) the frame's
#      three-column grid is condensed: the collapsed left sidebar rail
#      (56px) and any open right sidebar lose their grid tracks and become
#      fixed edge overlay drawers, reachable from slim vertical rail tabs
#      on the left/right edges. The master
#      copy is the file of that name next to this script.
#
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File dsh-mobile-lock.ps1
#
# No server restart is needed (index.html is read per request). Do a hard
# refresh in the phone browser after running this.

$ErrorActionPreference = 'Stop'

$masterRail = "$PSScriptRoot\dsh-mobile-rail.js"
if (-not (Test-Path $masterRail)) {
    Write-Error "master copy not found: $masterRail"
    exit 1
}

# The global npm root differs between node installs (user npm vs. tool
# prefixes like hermes). Try each candidate; the first with the dsh web
# frontend wins.
$candidateRoots = @(
    (Join-Path $env:APPDATA 'npm\node_modules'),
    (& npm root -g).Trim()
)
$found = $false
foreach ($root in $candidateRoots) {
    $distIndex = Join-Path $root '@deepseek-ai\dsh\node_modules\@deepseek-ai\dsh-web-frontend\dist\index.html'
    if (Test-Path $distIndex) { $found = $true; break }
}
if (-not $found) {
    Write-Error ("dsh web frontend not found under any npm root: " + ($candidateRoots -join '; ') + " - did dsh change the layout?")
    exit 1
}
$distAssets = Join-Path (Split-Path $distIndex) 'assets'

$html = Get-Content $distIndex -Raw
$changed = $false

# --- 1) viewport meta ----------------------------------------------------
$plainMeta = '<meta name="viewport" content="width=device-width, initial-scale=1" />'
$lockedMeta = '<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover" />'
if ($html.Contains($plainMeta)) {
    $html = $html.Replace($plainMeta, $lockedMeta)
    $changed = $true
    Write-Host "updated viewport meta"
} elseif ($html -match 'maximum-scale=1, user-scalable=no, viewport-fit=cover') {
    Write-Host "viewport meta already locked"
} else {
    Write-Warning "could not find a known viewport meta line; skipping meta update"
}

# --- 2) style block (scroll lock + rail CSS) ------------------------------
$styleBlock = @'
    <style>
      /* dsh-mobile-lock v7: BEGIN - re-apply after dsh updates:
         powershell -NoProfile -ExecutionPolicy Bypass -File dsh-mobile-lock.ps1 */
      /* dsh-mobile-lock: pin the document to the screen resolution.
         Locks zoom (no pinch / no iOS auto-zoom on input focus) and
         prevents document-level scrolling; the app's own panes keep
         their internal scroll. */
      html, body {
        width: 100% !important;
        height: 100% !important;
        margin: 0 !important;
        overflow: hidden !important;
        overscroll-behavior: none !important;
        touch-action: manipulation;
      }
      #root {
        width: 100% !important;
        height: 100% !important;
        overflow: hidden !important;
      }
      /* dsh-mobile-rail: on narrow screens the frame grid (ui-layout
         AppFrame: [sidebar | center | rightbar]) is condensed by
         dsh-mobile-rail.js: the collapsed 56px left sidebar rail and an
         open right sidebar lose their grid tracks (zeroed) and become
         fixed edge overlay drawers, reachable from slim vertical rail
         tabs on the left/right edges. */
      @media (max-width: 900px) {
        .dsh-mob-rail .dsh-mob-zeroed {
          overflow: hidden !important;
        }
        .dsh-mob-rail .dsh-mob-drawer {
          position: fixed !important;
          top: 0 !important;
          bottom: 0 !important;
          width: var(--dsh-mob-drawer-w, min(88vw, 420px));
          max-width: 88vw;
          overflow: hidden auto !important;
          background: var(--dsw-alias-bg-base, #141414) !important;
          z-index: 1400;
          visibility: hidden;
          transition: transform .22s ease, visibility 0s linear .22s;
        }
        .dsh-mob-rail .dsh-mob-drawer.dsh-mob-drawer-left {
          left: 0 !important;
          right: auto !important;
          box-shadow: 12px 0 32px rgb(0 0 0 / 45%) !important;
          transform: translateX(-105%);
        }
        .dsh-mob-rail .dsh-mob-drawer.dsh-mob-drawer-right {
          right: 0 !important;
          left: auto !important;
          box-shadow: -12px 0 32px rgb(0 0 0 / 45%) !important;
          transform: translateX(105%);
        }
        .dsh-mob-rail .dsh-mob-drawer.dsh-mob-drawer-open {
          transform: none;
          visibility: visible;
          transition: transform .22s ease, visibility 0s;
        }
        .dsh-mob-rail .dsh-mob-drawer[hidden] {
          display: block !important;
        }
        .dsh-mob-rail-btn {
          position: fixed;
          top: 50%;
          transform: translateY(-50%);
          width: 22px;
          height: 72px;
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          gap: 4px;
          padding: 0;
          background: var(--dsw-alias-bg-layer-1, #1f1f1f);
          border: 0.5px solid var(--dsw-alias-border-l2, #3a3a3a);
          color: var(--dsw-alias-label-primary, #eeeeee);
          z-index: 1401;
          cursor: pointer;
          transition: left .22s ease, right .22s ease, background .15s ease;
        }
        .dsh-mob-rail-btn i {
          width: 4px;
          height: 4px;
          border-radius: 50%;
          background: currentColor;
          display: block;
        }
        .dsh-mob-rail-btn.dsh-mob-rail-btn-left {
          left: 0;
          border-left: 0;
          border-radius: 0 10px 10px 0;
        }
        .dsh-mob-rail-btn.dsh-mob-rail-btn-right {
          right: 0;
          border-right: 0;
          border-radius: 10px 0 0 10px;
        }
        .dsh-mob-rail-btn:hover {
          background: var(--dsw-alias-interactive-bg-hover, #2a2a2a);
        }
        /* dsh-mobile-lock: the app's portaled overlays (ui-primitives Modal
           z 1000, Menu/Toast/Tooltip portals z 1100, all portaled under
           document.body) must paint above the edge drawers (z 1400), or an
           open drawer hides the left/right edge of dialogs opened from the
           rail (e.g. the workspace directory picker). z-index only takes
           effect on the already-positioned portal roots; static body
           children are unaffected. The menu backing (macOS-only, inert) and
           the rail tabs themselves are excluded. */
        .dsh-mob-rail body > *:not(#root):not(.dsh-mob-rail-btn):not([data-menu-backing]) {
          z-index: 1500 !important;
        }
        /* dsh-mobile-lock: explicit grid placement. When a side column is an
           out-of-flow fixed drawer the remaining in-flow columns auto-place
           starting at column 1: the centre collapses into the zeroed track
           (width 0) and the (usually empty) rightbar takes the full-width
           track, so every main-panel render is invisible. Pin centre and
           rightbar to their own tracks. */
        .dsh-mob-rail [data-dsh-mob-center] {
          grid-column: 2 !important;
        }
        .dsh-mob-rail [data-rightbar-col] {
          grid-column: 3 !important;
        }
      }
      /* dsh-mobile-lock v7: END */
    </style>
'@

$blockVersion = 'v7'
if ($html.Contains("dsh-mobile-lock ${blockVersion}: BEGIN")) {
    Write-Host "style block already applied"
} elseif ($html -match '(?s)<style>\s*/\* dsh-mobile-lock.*?</style>') {
    $html = [regex]::Replace($html, '(?s)<style>\s*/\* dsh-mobile-lock.*?</style>', $styleBlock)
    $changed = $true
    Write-Host "replaced style block"
} else {
    $html = [regex]::Replace($html, '(?s)(<meta name="viewport"[^>]*?/?>)', [System.Text.RegularExpressions.MatchEvaluator] { param($m) $m.Groups[1].Value + "`n" + $styleBlock }, [System.Text.RegularExpressions.RegexOptions]::None)
    $changed = $true
    Write-Host "inserted style block"
}

# --- 3) script tag (version query param cache-busts the JS asset) -----------
$scriptTag = '<script defer src="./assets/dsh-mobile-rail.js?v=7"></script>'
$tagRe = '(?s)<script defer src="\./assets/dsh-mobile-rail\.js[^"]*"></script>'
if ($html -match $tagRe) {
    # replace any previous version of the tag (plain or ?v=N)
    $html = [regex]::Replace($html, $tagRe, $scriptTag, 1)
    $changed = $true
    Write-Host "updated script tag"
} elseif (-not $html.Contains($scriptTag)) {
    # insert after the app's module script, or fall back to before </head>
    if ($html -match '(?s)(<script type="module"[^>]*>.*?</script>)') {
        $html = [regex]::Replace($html, '(?s)(<script type="module"[^>]*>.*?</script>)', "$`1`n    $scriptTag", 1)
    } else {
        $html = [regex]::Replace($html, '(</head>)', "  $scriptTag`n  $`1", 1)
    }
    $changed = $true
    Write-Host "inserted script tag"
} else {
    Write-Host "script tag already present"
}

if ($changed) {
    Set-Content -Path $distIndex -Value $html -Encoding UTF8
    Write-Host "updated $distIndex"
} else {
    Write-Host "index.html already fully patched"
}

# --- 4) rail JS asset --------------------------------------------------------
$targetJs = Join-Path $distAssets 'dsh-mobile-rail.js'
$needCopy = -not (Test-Path $targetJs)
if (-not $needCopy) {
    $a = (Get-FileHash $masterRail).Hash
    $b = (Get-FileHash $targetJs).Hash
    if ($a -ne $b) { $needCopy = $true }
}
if ($needCopy) {
    Copy-Item $masterRail $targetJs -Force
    Write-Host "copied dsh-mobile-rail.js to dist/assets"
} else {
    Write-Host "dsh-mobile-rail.js already up to date"
}

Write-Host ""
Write-Host "Done. No server restart needed. Hard-refresh the phone browser (close tab, reopen)."


