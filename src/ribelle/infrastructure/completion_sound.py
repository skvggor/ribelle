"""Completion sound playback using standard Linux audio utilities."""

from pathlib import Path
from subprocess import CalledProcessError, run

DEFAULT_SOUND_FILE = Path("/usr/share/sounds/freedesktop/stereo/complete.oga")


class SystemCompletionSound:
    """Play a system completion sound via PipeWire, PulseAudio, or libcanberra."""

    def __init__(self, sound_file: Path = DEFAULT_SOUND_FILE) -> None:
        self._sound_file = sound_file

    def play(self) -> bool:
        commands: list[list[str]] = []
        if self._sound_file.is_file():
            sound_path = str(self._sound_file)
            commands.extend(
                [
                    ["pw-play", sound_path],
                    ["paplay", sound_path],
                ]
            )
        commands.append(["canberra-gtk-play", "--id", "complete"])

        for command in commands:
            try:
                run(command, check=True, capture_output=True, text=True)
            except (CalledProcessError, OSError):
                continue
            return True
        return False
