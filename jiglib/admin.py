"""Operator-only dashboard password setup; no password in arguments or project files."""

import getpass
import hashlib
import json
import os
import secrets
import stat
import sys
import warnings
from dataclasses import dataclass

from . import gateway, runtime

ROUNDS = 600_000
SCHEME = f"pbkdf2-sha256:{ROUNDS}"


def derive(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ROUNDS)


@dataclass(frozen=True, repr=False)
class Password:
    salt: bytes
    digest: bytes

    @classmethod
    def create(cls, password: str) -> "Password":
        salt = secrets.token_bytes(16)
        return cls(salt, derive(password, salt))

    def matches(self, candidate: object) -> bool:
        if not isinstance(candidate, str) or not candidate:
            return False
        try:
            return secrets.compare_digest(self.digest, derive(candidate, self.salt))
        except UnicodeEncodeError:
            return False

    @property
    def revision(self) -> str:
        # Bind sign-ins to this particular setup without saving the verifier in the session store.
        return hashlib.sha256(self.salt + self.digest).hexdigest()


def stored(email: str) -> Password | None:
    """Read afresh so a reset or removal takes effect without restarting any runners."""
    path = runtime.HOME / "admin.json"
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
            return None
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            return None
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or data.get("email") != email or data.get("scheme") != SCHEME:
            return None
        salt, digest = bytes.fromhex(data["salt"]), bytes.fromhex(data["digest"])
        return Password(salt, digest) if len(salt) == 16 and len(digest) == 32 else None
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        return None


def set_password() -> None:
    email = gateway.admin_email()
    if not email or gateway.email_of(email) != email:
        raise SystemExit("jig: admin_email (or JIG_ADMIN) must be a valid email address")
    if "JIG_ADMIN_PASSWORD" in os.environ:
        raise SystemExit("jig: unset JIG_ADMIN_PASSWORD first; it overrides the saved password")
    if not sys.stdin or not sys.stdin.isatty():
        raise SystemExit("jig: set the administrator password in an interactive terminal")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass(f"New dashboard password for {email}: ")
            if len(password) < 8 or not password.strip():
                raise SystemExit("jig: use at least 8 characters and not just spaces")
            if password != getpass.getpass("Confirm password: "):
                raise SystemExit("jig: passwords differ; nothing changed")
    except (EOFError, KeyboardInterrupt, OSError, getpass.GetPassWarning):
        raise SystemExit("jig: secure password entry cancelled or unavailable; nothing changed") from None
    credential = Password.create(password)
    record = {"email": email, "scheme": SCHEME, "salt": credential.salt.hex(), "digest": credential.digest.hex()}
    try:
        runtime.private(runtime.HOME / "admin.json", json.dumps(record))
    except OSError as e:
        raise SystemExit(f"jig: cannot save administrator settings: {e.strerror}") from None
    if stored(email) != credential:
        raise SystemExit("jig: cannot verify the saved administrator settings; check ~/.jig/admin.json permissions")
    print(f"Administrator password set for {email}. Sign in again to see All wishes.")
