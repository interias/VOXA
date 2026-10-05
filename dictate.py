from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from dataclasses import dataclass

from app.core import (
    DictationConfig,
    RecordingOverlayController,
    build_config,
    finalize_recording,
    get_foreground_window_handle,
    list_audio_devices,
    list_system_audio_devices,
    reset_recording_state,
    start_recording_process,
    start_recording,
    stop_recording_process,
    stop_recording,
    paste_clipboard,
    play_sound,
    set_clipboard_text,
    transcribe_recording,
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    MSG,
    type_text_unicode,
)
from app.services import AgentService
from app.services.transcript_refine_service import TranscriptRefineService
WM_HOTKEY = 0x0312
MB_OK = 0x00000000


@dataclass(frozen=True)
class HotkeyConfig:
    modifiers: int = MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT
    virtual_key: int = 0x20
    hotkey_id: int = 1
    paste_after_transcription: bool = True




def run_action(
    action: str, *, audio_device: str | None = None, skip_clipboard: bool = False
) -> str | list[str]:
    config = build_config(audio_device)

    if action == "start":
        return start_recording(config)
    if action == "stop":
        stop_recording(config)
        finalize_recording(config)
        return transcribe_recording(
            config,
            update_clipboard=not skip_clipboard,
            clipboard_setter=set_clipboard_text,
        )
    if action == "transcribe":
        return transcribe_recording(
            config,
            update_clipboard=not skip_clipboard,
            clipboard_setter=set_clipboard_text,
        )
    if action == "list-devices":
        return list_audio_devices(config)
    if action == "list-system-devices":
        return list_system_audio_devices()
    if action == "reset":
        return reset_recording_state(config)

    raise RuntimeError(f"Unbekannte Aktion: {action}")


class DictationHotkeyService:
    def __init__(
        self,
        config: DictationConfig,
        *,
        paste_after_transcription: bool = True,
        process_starter=None,
        process_stopper=None,
        transcriber=None,
        paster=None,
        typer=None,
        sound_player=None,
        target_window_getter=None,
        recording_overlay=None,
    ) -> None:
        refine_service = TranscriptRefineService()
        self._agent = AgentService(
            config,
            paste_after_transcription=paste_after_transcription,
            process_starter=process_starter or start_recording_process,
            process_stopper=process_stopper or stop_recording_process,
            transcriber=transcriber or transcribe_recording,
            paster=paster or paste_clipboard,
            typer=typer or type_text_unicode,
            sound_player=sound_player or play_sound,
            clipboard_setter=set_clipboard_text,
            target_window_getter=target_window_getter or get_foreground_window_handle,
            time_sleep=time.sleep,
            transcript_refine=refine_service if refine_service.enabled else None,
            recording_overlay=recording_overlay,
        )

    def handle_toggle(self) -> str:
        return self._agent.toggle()

    def shutdown(self) -> None:
        self._agent.shutdown()

    def snapshot(self):
        return self._agent.snapshot()


def run_hotkey_loop(
    config: DictationConfig, *, paste_after_transcription: bool = True
) -> int:
    if os.name != "nt":
        raise RuntimeError("Der globale Hotkey-Modus wird nur unter Windows unterstuetzt.")

    hotkey = HotkeyConfig(paste_after_transcription=paste_after_transcription)
    user32 = ctypes.windll.user32

    if not user32.RegisterHotKey(
        None, hotkey.hotkey_id, hotkey.modifiers, hotkey.virtual_key
    ):
        raise RuntimeError(
            "Globaler Hotkey konnte nicht registriert werden. Pruefe, ob Ctrl+Shift+Space bereits belegt ist."
        )

    service = DictationHotkeyService(
        config,
        paste_after_transcription=paste_after_transcription,
        recording_overlay=RecordingOverlayController(),
    )
    print("Dictation-Hotkey aktiv: Ctrl+Shift+Space. Beenden mit Ctrl+C.")
    sys.stdout.flush()

    message = MSG()
    try:
        while True:
            result = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
            if result == -1:
                raise RuntimeError("Windows-Nachrichtenschleife ist fehlgeschlagen.")
            if result == 0:
                return 0
            if message.message == WM_HOTKEY and message.wParam == hotkey.hotkey_id:
                try:
                    service.handle_toggle()
                except RuntimeError as exc:
                    play_sound("error")
                    print(str(exc), file=sys.stderr)
    except KeyboardInterrupt:
        return 0
    finally:
        service.shutdown()
        user32.UnregisterHotKey(None, hotkey.hotkey_id)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Lokale Dictation mit ffmpeg und faster-whisper"
    )
    parser.add_argument(
        "action",
        choices=[
            "start",
            "stop",
            "transcribe",
            "list-devices",
            "list-system-devices",
            "hotkey",
            "reset",
        ],
    )
    parser.add_argument("--audio-device")
    parser.add_argument("--skip-clipboard", action="store_true")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    config = build_config(args.audio_device)

    try:
        if args.action == "hotkey":
            return run_hotkey_loop(
                config, paste_after_transcription=not args.skip_clipboard
            )

        result = run_action(
            args.action,
            audio_device=args.audio_device,
            skip_clipboard=args.skip_clipboard,
        )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if isinstance(result, list):
        for item in result:
            print(item)
    elif result:
        print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
