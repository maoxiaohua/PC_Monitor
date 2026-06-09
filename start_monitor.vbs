' ============================================================
' PC Health Monitor - 无窗口启动器
' 双击此文件即可在后台启动监控（不会显示 CMD 黑窗）
' ============================================================

Dim fso, scriptDir, monitorScript, WshShell

Set fso = CreateObject("Scripting.FileSystemObject")

' 获取本 VBS 所在目录（而非当前工作目录）
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
monitorScript = scriptDir & "\pc_monitor.py"

Set WshShell = CreateObject("WScript.Shell")

' 使用 pythonw.exe 无窗口启动（无黑窗）
WshShell.Run "pythonw """ & monitorScript & """", 0, False

Set WshShell = Nothing
Set fso = Nothing
