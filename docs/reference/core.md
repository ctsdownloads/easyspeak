# Core API

The `core` package holds the voice-control engine: wake-word detection,
transcription, command routing, speech output, the panel indicator, and the
GNOME Shell extension lifecycle. Plugins receive an [`EasySpeak`][core.main.EasySpeak]
instance and use its small public API (`speak`, `host_run`, `transcribe`,
`wait_for_speech`, `record_until_silence`, `deactivate`, ...) to act on commands.

## core.main

::: core.main

## core.cli

::: core.cli

## core.instance

::: core.instance

## core.config

::: core.config

## core.settings

::: core.settings

## core.settings_dialog

::: core.settings_dialog

## core.settings_window

::: core.settings_window

## core.log

::: core.log

## core.speech

::: core.speech

## core.i18n

::: core.i18n

## core.conversation

::: core.conversation

## core.wakeword

::: core.wakeword

## core.tray

::: core.tray

## core.control

::: core.control

## core.statusnotifier

::: core.statusnotifier

## core.about

::: core.about

## core.hotkey

::: core.hotkey

## core.mediakeys

::: core.mediakeys

## core.gnome_extension

::: core.gnome_extension

## core.autostart

::: core.autostart

## core.desktop_integration

::: core.desktop_integration
