@echo off
setlocal
cd /d "%~dp0"
title Mustek ScanExpress A3 USB - driver installation (Windows 7)

net session >nul 2>&1
if errorlevel 1 goto need_admin

echo Installing driver for Mustek ScanExpress A3 USB...
echo Hamrick Software package, built-in Windows usbscan.sys.
echo Using the Windows 7 pnputil syntax: pnputil -i -a
echo.
pnputil -i -a "%~dp0scadrv60.inf"
if errorlevel 1 goto failed

echo.
echo Done. If the scanner is connected but was not recognized,
echo unplug the USB cable and plug it back in.
echo Now start the scanner application from the program folder (see README).
echo.
pause
exit /b 0

:need_admin
echo.
echo Administrator rights are required.
echo Close this window, right-click install_driver.cmd and choose
echo "Run as administrator".
echo.
pause
exit /b 1

:failed
echo.
echo Driver installation failed.
echo Make sure the scanner is connected, then run this file as administrator.
echo Manual installation: Device Manager - USB Scanner - Update driver -
echo Browse my computer - select this driver folder.
echo.
pause
exit /b 1
