' LLM Service Manager - launcher (zero window)
' Start tray & web manager unconditionally (each has single-instance guard,
' so re-running is harmless). Only opens a browser tab when page is not up.
Set ws = CreateObject("WScript.Shell")
ws.Run """C:\Users\28169\AppData\Local\Programs\Python\Python312\pythonw.exe"" ""D:\workspace\atom++\services\service_tray.py""", 0, False
ws.Run """C:\Users\28169\AppData\Local\Programs\Python\Python312\pythonw.exe"" ""D:\workspace\atom++\services\web_manager.py""", 0, False
Set http = CreateObject("MSXML2.XMLHTTP")
On Error Resume Next
http.open "GET", "http://127.0.0.1:8890/api/status", False
http.send
If Err.Number <> 0 Or http.status <> 200 Then
  WScript.Sleep 2500
  ws.Run "http://localhost:8890", 1, False
End If
