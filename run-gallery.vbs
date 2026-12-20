' Photo Gallery - silent launcher, no black console window.
' Runs the local server with pythonw (windowless Python), hidden;
' the gallery opens in the browser. Close it from the UI button.
Option Explicit
Dim shell, fso, here, pyw, cmd
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = here

Function FindPythonw()
    Dim exec, line, candidate
    ' 1) pythonw on PATH (same folder as python.exe)
    On Error Resume Next
    Set exec = shell.Exec("cmd /c where pythonw 2>nul")
    If Err.Number = 0 Then
        Do While Not exec.StdOut.AtEndOfStream
            line = Trim(exec.StdOut.ReadLine())
            If Len(line) > 0 And fso.FileExists(line) Then
                FindPythonw = line
                Exit Function
            End If
        Loop
    End If
    On Error GoTo 0
    ' 2) next to python.exe on PATH
    On Error Resume Next
    Set exec = shell.Exec("cmd /c where python 2>nul")
    If Err.Number = 0 Then
        Do While Not exec.StdOut.AtEndOfStream
            line = Trim(exec.StdOut.ReadLine())
            If Len(line) > 0 Then
                candidate = fso.GetParentFolderName(line) & "\pythonw.exe"
                If fso.FileExists(candidate) Then
                    FindPythonw = candidate
                    Exit Function
                End If
            End If
        Loop
    End If
    On Error GoTo 0
    ' 3) py launcher, windowless variant; last resort: PATH lookup
    FindPythonw = "pyw"
End Function

pyw = FindPythonw()
cmd = """" & pyw & """ -m photo_sorter gui"
' 0 = hidden window, False = do not wait
shell.Run cmd, 0, False
