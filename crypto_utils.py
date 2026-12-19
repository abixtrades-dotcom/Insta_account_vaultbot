"""
Encryption helpers. Everything written to Neon is encrypted with a Fernet key
that lives only in your environment variables (MASTER_KEY), never in the database.

To generate a key once:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
Save the output as the MASTER_KEY environment variable on Render. Losing this key
means losing access to every stored password, so keep a backup of it somewhere safe.
"""
import os
from cryptography.fernet import Fernet

_key = os.environ.get("MASTER_KEY")
if not _key:
    raise RuntimeError(
        "MASTER_KEY environment variable is not set. Generate one with "
        "Fernet.generate_key() and set it in Render's environment settings."
    )

_fernet = Fernet(_key.encode() if isinstance(_key, str) else _key)


def encrypt(plain_text: str) -> bytes:
    return _fernet.encrypt(plain_text.encode())


def decrypt(cipher_bytes: bytes) -> str:
    return _fernet.decrypt(bytes(cipher_bytes)).decode()
