; Zuvo installer look ("Signal" identity: ink black, lime orb).
; electron-builder picks this file up from installer/ (buildResources) and puts it in front of its own script,
; so these defines are set before any Modern UI page is created. Pictures: installerSidebar.bmp,
; uninstallerSidebar.bmp, installerHeader.bmp (made by installer/art/make-installer-art.py).

; Dark welcome/finish pages and a dark header strip, light text on ink black.
!define MUI_BGCOLOR "07080A"
!define MUI_TEXTCOLOR "F2F4EE"
!define MUI_INSTFILESPAGE_PROGRESSBAR "smooth"
!define MUI_INSTFILESPAGE_COLORS "D4FF3F 07080A"
!define MUI_FINISHPAGE_LINK_COLOR "D4FF3F"
!define MUI_ABORTWARNING
!define MUI_ABORTWARNING_TEXT "Stop installing Zuvo?"

!ifndef BUILD_UNINSTALLER
  ; ---- install pages ----
  !define MUI_WELCOMEPAGE_TITLE "Meet Zuvo."
  !define MUI_WELCOMEPAGE_TITLE_3LINES
  !define MUI_WELCOMEPAGE_TEXT "Zuvo runs your PC by voice. Say what you need and it opens apps, clicks, types and checks its own work.$\r$\n$\r$\nInstalling takes about a minute. The first time Zuvo opens, it sets up its voice and speech model on its own. That part needs the internet and a few more minutes.$\r$\n$\r$\nClick Next to begin."

  !define MUI_DIRECTORYPAGE_TEXT_TOP "Pick where Zuvo lives. The default folder is fine for almost everyone."

  ; Header text for the copy step. electron-builder inserts this macro right before its install-files page.
  !macro customPageAfterChangeDir
    !define MUI_PAGE_HEADER_TEXT "Bringing Zuvo online"
    !define MUI_PAGE_HEADER_SUBTEXT "Copying Zuvo onto this PC. Hang tight."
    !define MUI_INSTFILESPAGE_FINISHHEADER_TEXT "Zuvo is installed"
    !define MUI_INSTFILESPAGE_FINISHHEADER_SUBTEXT "All files are in place."
  !macroend

  !define MUI_FINISHPAGE_TITLE "Zuvo is ready."
  !define MUI_FINISHPAGE_TITLE_3LINES
  !define MUI_FINISHPAGE_TEXT "Zuvo opens as a small bar on your screen. Talk to it or type to it.$\r$\n$\r$\nThe first start does a one-time setup of its voice. You will see the steps and a progress bar while it works."
  !define MUI_FINISHPAGE_RUN_TEXT "Start Zuvo now"

  !macro customWelcomePage
    !insertmacro skipPageIfUpdated
    !insertmacro MUI_PAGE_WELCOME
  !macroend

  ; Same as electron-builder's own finish page, plus a show function that makes the
  ; "Start Zuvo now" check box readable on the dark page (themed check boxes ignore text colours).
  !macro customFinishPage
    !ifndef HIDE_RUN_AFTER_FINISH
      Function StartApp
        ${if} ${isUpdated}
          StrCpy $1 "--updated"
        ${else}
          StrCpy $1 ""
        ${endif}
        ${StdUtils.ExecShellAsUser} $0 "$launchLink" "open" "$1"
      FunctionEnd

      !define MUI_FINISHPAGE_RUN
      !define MUI_FINISHPAGE_RUN_FUNCTION "StartApp"
    !endif
    !define MUI_PAGE_CUSTOMFUNCTION_SHOW jarvisFinishShow
    !insertmacro MUI_PAGE_FINISH

    Function jarvisFinishShow
      !ifndef HIDE_RUN_AFTER_FINISH
        System::Call 'UXTHEME::SetWindowTheme(p$mui.FinishPage.Run,w" ",w" ")'
        SetCtlColors $mui.FinishPage.Run "D4FF3F" "07080A"
      !endif
    FunctionEnd
  !macroend
!else
  ; ---- uninstall pages ----
  !define MUI_WELCOMEPAGE_TITLE "Signing off?"
  !define MUI_WELCOMEPAGE_TITLE_3LINES
  !define MUI_WELCOMEPAGE_TEXT "This removes the Zuvo app from this PC.$\r$\n$\r$\nClick Next to continue."
  !define MUI_FINISHPAGE_TITLE "Zuvo is uninstalled."
  !define MUI_FINISHPAGE_TITLE_3LINES
  !define MUI_FINISHPAGE_TEXT "Thanks for the help. Zuvo has been removed from this PC."
!endif

; Up to 4.0.0-beta.1 the program file was Jarvis.exe; from beta.2 it is Zuvo.exe. The installer only knows to
; close Zuvo.exe, so close a running Jarvis.exe (and the backend it started) first, or its files stay locked.
; Data folders (%APPDATA%\Jarvis, %LOCALAPPDATA%\Jarvis) and the install folder are unchanged.
!macro customInit
  nsExec::Exec 'taskkill /IM Jarvis.exe /T /F'
  Pop $0
  Sleep 800
!macroend
