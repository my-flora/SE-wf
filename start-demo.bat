@echo off
chcp 65001 >nul
cd /d %~dp0
rem Demo mode: idea -> spec still uses the model (multi-agent discussion, about
rem 1min), but task decomposition and real code execution use deterministic
rem engines (decomposition <0.05s, execution instant) so the live demo never
rem waits or fails on a bad network.
set SE_WORKFLOW_RULE_DECOMPOSE=1
set SE_WORKFLOW_RULE_EXECUTE=1
rem Requires Python 3.10+. A plain `python` may land on 3.8/3.9, which are not
rem supported (no Path.write_text(newline=)). Prefer the py launcher's newest 3.x.
set "PYRUN=python"
py -3 -c "import sys" >nul 2>nul && set "PYRUN=py -3"
echo ============================================
echo   SE Workflow  -  DEMO MODE
echo   Idea to spec   : LLM  (multi-agent, about 1min)
echo   Task decomp.   : rule engine (instant)
echo   Real execution : offline template (instant)
echo   Open:  http://127.0.0.1:8000
echo   Keep this window open while demoing.
echo ============================================
%PYRUN% -c "import sys;print('   Python', sys.version.split()[0], '->', sys.executable)"
start "" /B cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8000"
%PYRUN% app.py --port 8000
echo.
echo Server stopped. Press any key to close.
pause >nul
