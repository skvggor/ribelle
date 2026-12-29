"""Port for signaling when a CD backup finishes."""

from typing import Protocol


class CompletionSoundPlayer(Protocol):
    """Play an audible notification when ripping finishes."""

    def play(self) -> bool:
        """Play the completion sound and return whether playback succeeded."""
