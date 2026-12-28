"""Which folders can be the family's file share (no network)."""

import socket

import pytest

from app.files.service import FileShareError, clean_path


def test_network_shares_are_accepted_and_tidied() -> None:
    assert clean_path(r"\\synology\Private Share\Jarvis") == (
        r"\\synology\Private Share\Jarvis",
        r"\\synology\private share\jarvis",
    )
    # Pasted with quotes, forward slashes or a trailing slash.
    assert clean_path('"//synology/Private Share/Jarvis/"')[0] == r"\\synology\Private Share\Jarvis"


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\james\Documents",  # a drive on this PC
        r"\\localhost\C$\Windows",  # this PC
        r"\\127.0.0.1\share",
        r"\\?\C:\Windows",  # Windows' long-path prefix
        r"\\.\pipe\x",
        r"\\synology\C$",  # a hidden admin share
        r"\\synology",  # no share name
        r"\\synology\share\..\other",
        "relative\\folder",
    ],
)
def test_other_paths_are_refused(path: str) -> None:
    with pytest.raises(FileShareError):
        clean_path(path)


def test_this_pc_by_name_is_refused() -> None:
    with pytest.raises(FileShareError):
        clean_path(rf"\\{socket.gethostname()}\Users")
