@echo off
setlocal
REM Activate the Conda environment named env3 and start the monitor.
cd /d "%~dp0"

REM Find Conda's batch entry point. Anaconda Prompt setups often keep it off PATH.
set "CONDA_BAT="
where conda.bat >nul 2>nul && for /f "delims=" %%C in ('where conda.bat') do if not defined CONDA_BAT set "CONDA_BAT=%%C"
if not defined CONDA_BAT if exist "%USERPROFILE%\anaconda3\condabin\conda.bat" set "CONDA_BAT=%USERPROFILE%\anaconda3\condabin\conda.bat"
if not defined CONDA_BAT if exist "%USERPROFILE%\miniconda3\condabin\conda.bat" set "CONDA_BAT=%USERPROFILE%\miniconda3\condabin\conda.bat"
if not defined CONDA_BAT if exist "%LOCALAPPDATA%\anaconda3\condabin\conda.bat" set "CONDA_BAT=%LOCALAPPDATA%\anaconda3\condabin\conda.bat"
if not defined CONDA_BAT if exist "%LOCALAPPDATA%\miniconda3\condabin\conda.bat" set "CONDA_BAT=%LOCALAPPDATA%\miniconda3\condabin\conda.bat"

if not defined CONDA_BAT (
    echo Could not locate Conda. Install location not found in PATH or common folders.
    echo Edit this batch file and set CONDA_BAT to your condabin\conda.bat path.
    pause
    exit /b 1
)

call "%CONDA_BAT%" activate env3
if errorlevel 1 (
    echo Could not activate Conda environment "env3".
    echo Confirm it exists with: conda env list
    pause
    exit /b 1
)

echo Starting monitor.py in Conda environment env3...
python "%~dp0monitor.py"
pause
