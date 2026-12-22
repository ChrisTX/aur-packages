"""Untrusted text made safe to read on a terminal: what could hide or reorder it is shown instead.

A review must show what a file has: an escape sequence can print a line black on black or move the
cursor over it, a carriage return overwrite it, and Unicode's direction controls and zero-width
characters show another order or name than the shell reads. Everything the review shows goes through
here, before the highlighting is added. Run as a script it's the filter of the preview (view.py), so
it only imports the standard library.
"""

import hashlib
import re
import sys

# C0 and C1 controls but tab and newline, DEL; zero-width characters, direction controls, the BOM
HIDDEN = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f]"
)


def name(match: re.Match[str]) -> str:
    code = ord(match[0])
    # As less and cat -v show them: ^[ for escape
    return f"^{chr(code ^ 0x40)}" if code < 0x80 else f"<U+{code:04X}>"


def reveal(text: str) -> str:
    """Text with its control and invisible characters written out."""
    return HIDDEN.sub(name, text)


def readable(content: bytes) -> str:
    """A file's content to read: a binary one (with a NUL byte, as git tells them) is only named as
    such, never left out silently; other bytes that aren't UTF-8 are escaped."""
    if b"\0" in content:
        checksum = hashlib.sha256(content).hexdigest()
        return f"(binary, not shown: {len(content)} bytes, sha256 {checksum})\n"
    return reveal(content.decode("utf-8", "backslashreplace"))


if __name__ == "__main__":
    sys.stdout.buffer.write(readable(sys.stdin.buffer.read()).encode())
