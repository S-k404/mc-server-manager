"""Take secrets and addresses out of text before it is logged, shown in a bug report, or pasted somewhere.

No dependencies on the rest of mc (errlog.py and core.py's tool log both use it, and neither may import the heavy modules in the
middle of handling an error). `support.redact` is the same function.
"""
import re
from pathlib import Path

_HEX = r"[0-9A-Fa-f]{1,4}"
# a full address (8 groups) or one with "::" in it. Times like 12:30:00 and MAC addresses have neither, so they stay readable.
_IPV6 = re.compile(rf"(?<![\w:.])(?:(?:{_HEX}:){{7}}{_HEX}|(?:{_HEX}:){{1,7}}:(?:{_HEX}(?::{_HEX}){{0,6}})?|:(?::{_HEX}){{1,7}})(?![\w:])")


def _ipv6(match):
    return match.group(0) if match.group(0) == "::1" else "<ip>"            # loopback is not a secret


_IPV4_OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"

REDACTIONS = [
    (re.compile(r"https://(?:[\w-]+\.)?discord(?:app)?\.com/api/webhooks/\S+"), "<discord webhook>"),
    # WireGuard private keys: 43 base64 characters and "=", which can start with + or / (a \b would miss those)
    (re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{43}="), "<key>"),
    # NAME=value for any name that holds a secret: RCON_PASSWORD, HTTPPROXY_PASSWORD, rcon.password, webhook_token, curseforge_key, ...
    (re.compile(r"(?i)([\w.-]*(?:password|passwd|secret|token|api[_-]?key|curseforge[_-]?key)[\w.-]*)(\s*[=:]\s*)\S+"), r"\1\2<hidden>"),
    # CurseForge API keys ($2a$10$... format)
    (re.compile(r"\$2[aby]\$[0-9]{2}\$[A-Za-z0-9./]{20,}"), "<curseforge-key>"),
    (re.compile(r"(?i)(/register|/login)\s+\S+(\s+\S+)?"), r"\1 <hidden>"),                     # EasyAuth passwords typed in chat
    (re.compile(r"(?i)\b(https?://[^\s:/@]+):[^\s@/]+@"), r"\1:<hidden>@"),                     # user:password@host (sign-in proxy)
    (re.compile(rf"\b(?!127\.){_IPV4_OCTET}(?:\.{_IPV4_OCTET}){{3}}\b"), "<ip>"),               # LAN and public addresses
    (_IPV6, _ipv6),
]


def redact(text):
    """`text` with secrets, IP addresses (not loopback) and this user's home folder replaced by placeholders."""
    for pattern, repl in REDACTIONS:
        text = pattern.sub(repl, text)
    return text.replace(str(Path.home()), "~")
