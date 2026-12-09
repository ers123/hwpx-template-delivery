param(
  [Parameter(Mandatory)][string]$AllowList,   # text file: one absolute path per line, appended by hancom_finalize.py as it goes
  [Parameter(Mandatory)][int]$ParentPid,      # stop when this process ends
  [Parameter(Mandatory)][string]$LogPath,
  [int]$Seconds = 1800                         # hard stop
)
# Answers Hangul's file-access prompt ("접근을 허용하십시오") with "접근 허용" - this one file only, never "모두 허용" -
# and only when the prompt names a path listed in $AllowList exactly (the files hancom_finalize.py itself opens or
# saves). Any other prompt is left for the user and logged as IGNORED. Every action is logged.
# Started by hancom_finalize.py when HWPX_ALLOW_PROMPT=1 and Hancom's security module is not registered.
# Finds the prompt through Win32 window enumeration (visible HwndWrapper windows of Hwp.exe other than the
# document frame) and UI Automation; clicks the button at its own on-screen rectangle.
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type @"
using System;using System.Text;using System.Collections.Generic;using System.Runtime.InteropServices;
public class HwpPrompt{[DllImport("user32.dll")]public static extern bool SetCursorPos(int x,int y);[DllImport("user32.dll")]public static extern void mouse_event(uint f,uint x,uint y,uint d,UIntPtr e);[DllImport("user32.dll")]public static extern bool SetForegroundWindow(IntPtr h);
public delegate bool P(IntPtr h,IntPtr l);
[DllImport("user32.dll")]static extern bool EnumWindows(P p,IntPtr l);
[DllImport("user32.dll")]static extern int GetWindowText(IntPtr h,StringBuilder s,int n);
[DllImport("user32.dll")]static extern int GetClassName(IntPtr h,StringBuilder s,int n);
[DllImport("user32.dll")]static extern bool IsWindowVisible(IntPtr h);
[DllImport("user32.dll")]static extern uint GetWindowThreadProcessId(IntPtr h,out uint p);
public static List<IntPtr> Dialogs(uint pid){var r=new List<IntPtr>();EnumWindows((h,l)=>{uint p;GetWindowThreadProcessId(h,out p);if(p==pid&&IsWindowVisible(h)){var t=new StringBuilder(256);var c=new StringBuilder(256);GetWindowText(h,t,256);GetClassName(h,c,256);if(c.ToString().StartsWith("HwndWrapper")&&!t.ToString().Contains(" - "))r.Add(h);}return true;},IntPtr.Zero);return r;}}
"@
$AE=[System.Windows.Automation.AutomationElement]
$TS=[System.Windows.Automation.TreeScope]
$BTN=[System.Windows.Automation.ControlType]::Button
$end=(Get-Date).AddSeconds($Seconds)
function Log($m){ ("{0} {1}" -f (Get-Date -Format s),$m) | Add-Content -Path $LogPath -Encoding utf8 }
function Norm($p){ ($p.Trim() -replace '/','\').ToLowerInvariant() }
Log "allow-prompt start (parent $ParentPid)"
while((Get-Date) -lt $end -and (Get-Process -Id $ParentPid -ErrorAction SilentlyContinue)){
  $allowed=@{}
  if(Test-Path $AllowList){ foreach($l in Get-Content -Path $AllowList -Encoding utf8){ if($l.Trim()){ $allowed[(Norm $l)]=$true } } }
  foreach($proc in @(Get-Process Hwp -ErrorAction SilentlyContinue)){
    foreach($h in [HwpPrompt]::Dialogs([uint32]$proc.Id)){
      try{
        $w=$AE::FromHandle($h)
        $lines=@(); $ok=$null
        foreach($x in $w.FindAll($TS::Descendants,[System.Windows.Automation.Condition]::TrueCondition)){
          $n=$x.Current.Name
          if(-not $n){ continue }
          $lines+=($n -split "`r?`n")
          if($x.Current.ControlType -eq $BTN -and $n -match '^접근 허용' -and $n -notmatch '모두'){ $ok=$x }
        }
        if(-not (($lines -join ' ') -match '접근을 허용하십시오') -or -not $ok){ continue }
        $file=$null
        foreach($l in $lines){ if($allowed.ContainsKey((Norm $l))){ $file=$l.Trim(); break } }
        if($file){
          [void][HwpPrompt]::SetForegroundWindow($h); Start-Sleep -Milliseconds 200
          $r=$ok.Current.BoundingRectangle
          [void][HwpPrompt]::SetCursorPos([int]($r.X+$r.Width/2),[int]($r.Y+$r.Height/2)); Start-Sleep -Milliseconds 250
          [HwpPrompt]::mouse_event(2,0,0,0,[UIntPtr]::Zero); Start-Sleep -Milliseconds 80; [HwpPrompt]::mouse_event(4,0,0,0,[UIntPtr]::Zero)
          Log ("ALLOWED(1 file): " + $file)
          Start-Sleep -Milliseconds 1500
        } else { Log ("IGNORED (not a file of this run): " + ($lines -join ' | ')); Start-Sleep 3 }
      }catch{ Log ("err: " + $_) }
    }
  }
  Start-Sleep -Milliseconds 500
}
Log "allow-prompt end"
