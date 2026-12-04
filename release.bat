@echo off
rem release.bat - publish the current Release build of File Server to GitHub,
rem where App Store picks it up (catalog entry "filetransfer").
rem Usage:  release.bat ["release notes"]
rem
rem Bump [assembly: AssemblyVersion("x.y.z.0")] in Properties\AssemblyInfo.cs and
rem build Release in VS2008 first. The first run also creates the GitHub
rem repository and pushes the source (a release needs at least one commit).
setlocal
cd /d "%~dp0"

set REPO=oseart55/FileTransfer
set EXE=bin\Release\FileServer.exe
set DLL=bin\Release\FsTls.dll
set NOTES=%~1
if "%NOTES%"=="" set NOTES=File Server update

where gh >nul 2>nul || (echo GitHub CLI 'gh' not found. & exit /b 1)

set FULLVER=
for /f tokens^=2^ delims^=^" %%v in ('findstr /b /c:"[assembly: AssemblyVersion(" "Properties\AssemblyInfo.cs"') do set FULLVER=%%v
if "%FULLVER%"=="" (echo Could not read AssemblyVersion from Properties\AssemblyInfo.cs & exit /b 1)
for /f "tokens=1-3 delims=." %%a in ("%FULLVER%") do set TAG=v%%a.%%b.%%c

if not exist "%EXE%" (echo Missing %EXE% - build Release first. & exit /b 1)
if not exist "%DLL%" (echo Missing %DLL% - build the whole solution ^(FsTls too^) in Release first. & exit /b 1)

rem Make sure the exe really is this version (i.e. Release was rebuilt after the bump).
set EXEVER=
for /f "usebackq delims=" %%v in (`powershell -NoProfile -Command "[Reflection.AssemblyName]::GetAssemblyName((Resolve-Path '%EXE%')).Version.ToString()"`) do set EXEVER=%%v
if not "%EXEVER%"=="%FULLVER%" (
    echo.
    echo The built exe is version %EXEVER%, but AssemblyInfo.cs says %FULLVER%.
    echo Rebuild Release in Visual Studio first, then run this again.
    exit /b 1
)

rem First release: create the repository and push the source.
gh repo view %REPO% >nul 2>nul
if errorlevel 1 (
    where git >nul 2>nul || (echo git not found - needed to create the repository. & exit /b 1)
    echo.
    echo %REPO% doesn't exist yet. It will be created as a PUBLIC repository
    echo ^(App Store downloads releases without signing in^) with this folder's source.
    choice /m "Create %REPO%"
    if errorlevel 2 exit /b 1
    if not exist .git git init -q
    git add -A || exit /b 1
    git commit -q -m "File Server %FULLVER%" || exit /b 1
    git branch -M main
    gh repo create %REPO% --public --source . --remote origin --push --description "Wi-Fi file transfer for the MC55A: a small server on the device, a drag-and-drop file manager on the PC." || exit /b 1
)

gh release view %TAG% --repo %REPO% >nul 2>nul
if not errorlevel 1 (
    echo.
    echo %TAG% is already published. Bump AssemblyVersion in Properties\AssemblyInfo.cs,
    echo rebuild Release, then run this again.
    exit /b 1
)

echo.
echo   Repository : %REPO%
echo   Version    : %FULLVER%  (tag %TAG%)
echo   Files      : FileServer.exe, FsTls.dll
echo   Notes      : %NOTES%
echo.
choice /m "Publish %TAG%"
if errorlevel 2 exit /b 1

gh release create %TAG% "%EXE%" "%DLL%" --repo %REPO% --title %TAG% --notes "%NOTES%"
if errorlevel 1 (echo. & echo Release failed. & exit /b 1)
echo.
echo Published %TAG%. On the device: App Store - Refresh - File Server.
