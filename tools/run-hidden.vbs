' Launch a PowerShell script completely silently (0ms console flash on Windows).
' Usage: wscript.exe //B //Nologo run-hidden.vbs "C:\path\to\script.ps1"
If WScript.Arguments.Count >= 1 Then
    Dim sh, cmd
    Set sh = CreateObject("WScript.Shell")
    cmd = "powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & WScript.Arguments(0) & """"
    sh.Run cmd, 0, True
End If
