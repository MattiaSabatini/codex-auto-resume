@echo off
rem Codex Auto-Resume for Windows - Copyright (C) 2026 Mattia Sabatini - GPL-3.0-or-later
rem Start the GUI without a console window.
where pythonw >nul 2>nul && (start "" pythonw "%~dp0codex_resume_gui.py" %*) || (start "" pyw "%~dp0codex_resume_gui.py" %*)
