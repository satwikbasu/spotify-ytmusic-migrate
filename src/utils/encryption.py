"""Token Encryption Utilities Module.

This module provides utilities for encrypting and decrypting sensitive data
such as OAuth tokens and credentials using Fernet symmetric encryption.

Fernet guarantees that encrypted data cannot be manipulated or read without the key.
It uses AES 128 encryption in CBC mode with PKCS7 padding, and HMAC using SHA256 for authentication.
"""

import logging
import os
import json
from typing import Dict, Any

from cryptography.fernet import Fernet, InvalidToken

from config.app_config import APP_DATA_DIR, APP_ID, LEGACY_APP_ID

try:
    import keyring
    import keyring.errors
except Exception:  # keyring missing or broken: file fallback is used
    keyring = None

logger = logging.getLogger(__name__)

KEYRING_SERVICE = APP_ID  # "ferry"
LEGACY_KEYRING_SERVICE = LEGACY_APP_ID  # "playlist_migrator", before the rename
KEYRING_ACCOUNT = "master_key"

# Set once the "no OS keystore" warning has been logged in this process.
_fallback_warned = False


# Default path for the master encryption key
DEFAULT_KEY_DIR = APP_DATA_DIR
DEFAULT_KEY_PATH = os.path.join(DEFAULT_KEY_DIR, "master.key")


def generate_key() -> bytes:
    """Generate a new Fernet encryption key.
    
    Creates a new random 32-byte (256-bit) encryption key suitable for
    Fernet symmetric encryption. This key should be kept secret and stored
    securely.
    
    Returns:
        bytes: A new Fernet encryption key (URL-safe base64-encoded 32 bytes).
        
    Example:
        >>> key = generate_key()
        >>> len(key)
        44  # Base64-encoded 32 bytes
    """
    return Fernet.generate_key()


def save_key(key: bytes, key_path: str) -> None:
    """Save an encryption key to a file.
    
    Writes the encryption key to the specified file path. Creates parent
    directories if they don't exist. The file is created with restricted
    permissions (0o600 on Unix-like systems) for security.
    
    Args:
        key (bytes): The encryption key to save.
        key_path (str): Path where the key should be saved. Supports ~ for home directory.
        
    Raises:
        IOError: If the key cannot be written to the file.
        OSError: If parent directories cannot be created.
        
    Example:
        >>> key = generate_key()
        >>> save_key(key, "~/.ferry/master.key")
    """
    try:
        # Expand user home directory if present
        expanded_path = os.path.expanduser(key_path)
        
        # Create parent directories if they don't exist
        parent_dir = os.path.dirname(expanded_path)
        if parent_dir and not os.path.exists(parent_dir):
            os.makedirs(parent_dir, mode=0o700)
            logger.debug("Created directory: %s", parent_dir)
        
        # Write key to file
        # Create with owner-only permissions from the start (no window where
        # the file is world-readable). The mode is ignored on Windows.
        fd = os.open(expanded_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'wb') as key_file:
            key_file.write(key)
        
        # Set restrictive file permissions (owner read/write only)
        # This only works on Unix-like systems; Windows handles permissions differently
        try:
            os.chmod(expanded_path, 0o600)
        except (OSError, AttributeError):
            # Windows doesn't support chmod in the same way
            pass
        
        logger.debug("Encryption key saved to: %s", expanded_path)
        
    except IOError as e:
        raise IOError(f"Failed to save encryption key to {key_path}: {str(e)}") from e
    except OSError as e:
        raise OSError(f"Failed to create directory for encryption key: {str(e)}") from e


def load_key(key_path: str) -> bytes:
    """Load an encryption key from a file.
    
    Reads the encryption key from the specified file path. The path can
    include ~ to reference the user's home directory.
    
    Args:
        key_path (str): Path to the key file. Supports ~ for home directory.
        
    Returns:
        bytes: The encryption key read from the file.
        
    Raises:
        FileNotFoundError: If the key file doesn't exist.
        IOError: If the key cannot be read from the file.
        
    Example:
        >>> key = load_key("~/.ferry/master.key")
    """
    expanded_path = os.path.expanduser(key_path)
    
    if not os.path.exists(expanded_path):
        raise FileNotFoundError(
            f"Encryption key not found at: {expanded_path}. "
            f"Please generate a new key using generate_key() and save_key()."
        )
    
    try:
        with open(expanded_path, 'rb') as key_file:
            key = key_file.read()
        
        if not key:
            raise IOError(f"Encryption key file is empty: {expanded_path}")
        
        return key
        
    except IOError as e:
        raise IOError(f"Failed to load encryption key from {key_path}: {str(e)}") from e


def encrypt_data(data: str, key: bytes) -> bytes:
    """Encrypt string data using Fernet symmetric encryption.
    
    Encrypts the provided string data using the Fernet cipher with the given key.
    The data is first encoded to UTF-8 bytes before encryption.
    
    Args:
        data (str): The string data to encrypt.
        key (bytes): The Fernet encryption key.
        
    Returns:
        bytes: The encrypted data as bytes (URL-safe base64-encoded).
        
    Raises:
        ValueError: If the key is invalid or data cannot be encrypted.
        
    Example:
        >>> key = generate_key()
        >>> encrypted = encrypt_data("sensitive data", key)
    """
    try:
        # Create Fernet cipher instance
        cipher = Fernet(key)
        
        # Encode string to bytes and encrypt
        encrypted_bytes = cipher.encrypt(data.encode('utf-8'))
        
        return encrypted_bytes
        
    except Exception as e:
        raise ValueError(f"Failed to encrypt data: {str(e)}") from e


def decrypt_data(encrypted_data: bytes, key: bytes) -> str:
    """Decrypt bytes using Fernet symmetric encryption.
    
    Decrypts the provided encrypted bytes using the Fernet cipher with the given key.
    The decrypted bytes are decoded from UTF-8 to a string.
    
    Args:
        encrypted_data (bytes): The encrypted data to decrypt.
        key (bytes): The Fernet encryption key.
        
    Returns:
        str: The decrypted data as a string.
        
    Raises:
        InvalidToken: If the data cannot be decrypted (wrong key or corrupted data).
        ValueError: If the decrypted data cannot be decoded as UTF-8.
        
    Example:
        >>> key = generate_key()
        >>> encrypted = encrypt_data("sensitive data", key)
        >>> original = decrypt_data(encrypted, key)
    """
    try:
        # Create Fernet cipher instance
        cipher = Fernet(key)
        
        # Decrypt and decode to string
        decrypted_bytes = cipher.decrypt(encrypted_data)
        decrypted_string = decrypted_bytes.decode('utf-8')
        
        return decrypted_string
        
    except InvalidToken as e:
        raise InvalidToken(
            "Failed to decrypt data. The encryption key may be incorrect or the data may be corrupted."
        ) from e
    except UnicodeDecodeError as e:
        raise ValueError(f"Decrypted data is not valid UTF-8: {str(e)}") from e


def encrypt_json_file(file_path: str, key: bytes) -> None:
    """Encrypt a JSON file and save as an encrypted file.
    
    Reads a JSON file, encrypts its contents, and saves the encrypted data
    to a new file with a .enc extension. The original unencrypted file is
    deleted after successful encryption for security.
    
    Process:
    1. Read and parse JSON file
    2. Convert to JSON string
    3. Encrypt the string
    4. Write encrypted data to .enc file
    5. Delete original file
    
    Args:
        file_path (str): Path to the JSON file to encrypt. Supports ~ for home directory.
        key (bytes): The Fernet encryption key.
        
    Raises:
        FileNotFoundError: If the source file doesn't exist.
        json.JSONDecodeError: If the file is not valid JSON.
        IOError: If file operations fail.
        
    Example:
        >>> key = load_key("~/.ferry/master.key")
        >>> encrypt_json_file("~/youtube_oauth.json", key)
        # Creates ~/youtube_oauth.json.enc and deletes ~/youtube_oauth.json
    """
    expanded_path = os.path.expanduser(file_path)
    encrypted_path = f"{expanded_path}.enc"
    
    if not os.path.exists(expanded_path):
        raise FileNotFoundError(f"File not found: {expanded_path}")
    
    try:
        # Step 1: Read and parse JSON file
        with open(expanded_path, 'r', encoding='utf-8') as f:
            json_data = json.load(f)
        
        # Step 2: Convert to JSON string
        json_string = json.dumps(json_data, indent=2)
        
        # Step 3: Encrypt the string
        encrypted_data = encrypt_data(json_string, key)
        
        # Step 4: Write encrypted data to .enc file
        with open(encrypted_path, 'wb') as f:
            f.write(encrypted_data)
        
        logger.debug("Encrypted file created: %s", encrypted_path)
        
        # Step 5: Delete original file for security
        os.remove(expanded_path)
        logger.debug("Original file deleted: %s", expanded_path)
        
    except json.JSONDecodeError as e:
        raise json.JSONDecodeError(
            f"Invalid JSON in file {file_path}: {e.msg}",
            e.doc,
            e.pos
        ) from e
    except IOError as e:
        raise IOError(f"Failed to encrypt file {file_path}: {str(e)}") from e
    except Exception as e:
        # Clean up encrypted file if something went wrong after creation
        if os.path.exists(encrypted_path):
            try:
                os.remove(encrypted_path)
            except OSError:
                pass
        raise IOError(f"Unexpected error encrypting file {file_path}: {str(e)}") from e


def decrypt_json_file(encrypted_path: str, key: bytes) -> Dict[str, Any]:
    """Decrypt an encrypted file and return the JSON data.
    
    Reads an encrypted file (typically with .enc extension), decrypts its contents,
    and parses the decrypted data as JSON.
    
    Process:
    1. Read encrypted file
    2. Decrypt the data
    3. Parse decrypted string as JSON
    4. Return dictionary
    
    Args:
        encrypted_path (str): Path to the encrypted file. Supports ~ for home directory.
        key (bytes): The Fernet encryption key.
        
    Returns:
        Dict[str, Any]: The decrypted JSON data as a dictionary.
        
    Raises:
        FileNotFoundError: If the encrypted file doesn't exist.
        InvalidToken: If decryption fails (wrong key or corrupted data).
        json.JSONDecodeError: If the decrypted data is not valid JSON.
        IOError: If file operations fail.
        
    Example:
        >>> key = load_key("~/.ferry/master.key")
        >>> data = decrypt_json_file("~/youtube_oauth.json.enc", key)
        >>> print(data['access_token'])
    """
    expanded_path = os.path.expanduser(encrypted_path)
    
    if not os.path.exists(expanded_path):
        raise FileNotFoundError(f"Encrypted file not found: {expanded_path}")
    
    try:
        # Step 1: Read encrypted file
        with open(expanded_path, 'rb') as f:
            encrypted_data = f.read()
        
        if not encrypted_data:
            raise IOError(f"Encrypted file is empty: {expanded_path}")
        
        # Step 2: Decrypt the data
        decrypted_string = decrypt_data(encrypted_data, key)
        
        # Step 3: Parse as JSON
        json_data = json.loads(decrypted_string)
        
        return json_data
        
    except InvalidToken:
        raise  # Re-raise InvalidToken as-is with original message
    except json.JSONDecodeError as e:
        raise json.JSONDecodeError(
            f"Decrypted data from {encrypted_path} is not valid JSON: {e.msg}",
            e.doc,
            e.pos
        ) from e
    except IOError as e:
        raise IOError(f"Failed to decrypt file {encrypted_path}: {str(e)}") from e


def _keyring_account(key_path: str) -> str:
    """Keystore account name. The default path uses the plain name; any other
    path (tests, custom setups) gets its own entry so keys never mix."""
    if os.path.abspath(os.path.expanduser(key_path)) == os.path.abspath(DEFAULT_KEY_PATH):
        return KEYRING_ACCOUNT
    return f"{KEYRING_ACCOUNT}:{os.path.abspath(os.path.expanduser(key_path))}"


def _keystore_available() -> bool:
    """True if keyring has a real backend (not the fail/null placeholders)."""
    if keyring is None:
        return False
    try:
        backend = keyring.get_keyring()
        if getattr(backend, "priority", 1) <= 0:
            return False
        name = type(backend).__module__
        return not (name.endswith(".fail") or name.endswith(".null"))
    except Exception:
        return False


def _restrict_permissions(path: str) -> None:
    """Make a key file owner-only (POSIX). Windows ignores chmod semantics."""
    try:
        os.chmod(path, 0o600)
    except (OSError, AttributeError):
        pass


def _file_key_fallback(key_path: str) -> bytes:
    """Load or create the key as an owner-only file, warning once."""
    global _fallback_warned
    if not _fallback_warned:
        _fallback_warned = True
        if keyring is None:
            # The usual cause on Windows/macOS: the OS keystore exists, but the
            # Python package that talks to it isn't installed in this
            # environment (an older venv). Say so, instead of pointing at the
            # keystore itself.
            logger.warning(
                "The 'keyring' package is not installed, so the master "
                "encryption key is kept in a file (%s) instead of the OS "
                "keystore. Run: pip install -r requirements.txt",
                key_path,
            )
        else:
            logger.warning(
                "No usable OS keystore found; the master encryption key is stored "
                "in a file (%s) restricted to your user account. Anyone who can "
                "read that file as you can decrypt saved credentials. Install or "
                "unlock a keystore (Windows Credential Manager, macOS Keychain, "
                "or a Secret Service such as GNOME Keyring) to remove this "
                "limitation.",
                key_path,
            )
    try:
        key = load_key(key_path)
    except FileNotFoundError:
        logger.debug("Generating new master key file")
        key = generate_key()
        save_key(key, key_path)
    _restrict_permissions(os.path.expanduser(key_path))
    return key


def ensure_master_key(key_path: str = DEFAULT_KEY_PATH) -> bytes:
    """Return the master encryption key, creating it if necessary.

    The key lives in the OS keystore (Windows Credential Manager, macOS
    Keychain, Secret Service) via ``keyring``. A legacy plaintext key file at
    ``key_path`` is moved into the keystore with the same bytes and then
    deleted, so existing encrypted data stays readable. If no usable keystore
    exists, or it errors, the key is kept in an owner-only file at ``key_path``
    and a one-time warning is logged. This function does not raise because the
    keystore is missing.

    Args:
        key_path: Legacy/fallback key file. Defaults to ~/.ferry/master.key.

    Returns:
        bytes: The master encryption key.
    """
    if not _keystore_available():
        return _file_key_fallback(key_path)

    account = _keyring_account(key_path)
    expanded = os.path.expanduser(key_path)
    try:
        stored = keyring.get_password(KEYRING_SERVICE, account)
        if stored:
            key = stored.encode()
            if os.path.exists(expanded):
                try:
                    same = load_key(expanded) == key
                except (IOError, OSError):
                    same = False
                if same:
                    os.remove(expanded)
                    logger.info("Removed leftover plaintext master key file")
                else:
                    # Nothing reads data with this key any more (the keystore
                    # key wins), so it is only a plaintext secret on disk.
                    try:
                        os.remove(expanded)
                    except OSError as err:
                        logger.warning("Could not remove a stray master key file at %s (%s)",
                                       expanded, type(err).__name__)
                    else:
                        logger.warning(
                            "Removed a stray master key file at %s that didn't match the "
                            "keystore key. Anything saved with it (such as a YouTube Music "
                            "session) is set up again by connecting once more.", expanded)
            logger.debug("Loaded master key from OS keystore")
            return key

        migrating = os.path.exists(expanded)
        key = load_key(key_path) if migrating else generate_key()
        keyring.set_password(KEYRING_SERVICE, account, key.decode())
        if keyring.get_password(KEYRING_SERVICE, account) != key.decode():
            raise keyring.errors.KeyringError("keystore read-back mismatch")
        if migrating:
            os.remove(expanded)
            logger.info("Moved master key from file into the OS keystore")
        else:
            logger.debug("Generated new master key in OS keystore")
        return key
    except Exception as e:
        logger.debug("OS keystore failed (%s); using file fallback", e)
        return _file_key_fallback(key_path)


def delete_master_key(key_path: str = DEFAULT_KEY_PATH) -> None:
    """Forget the master key everywhere it can live: the OS keystore entry for
    ``key_path`` and the fallback/legacy key file. Used by "Delete everything";
    afterwards ``ensure_master_key`` makes a fresh key. Never raises."""
    if keyring is not None:
        try:
            keyring.delete_password(KEYRING_SERVICE, _keyring_account(key_path))
        except Exception as e:  # not found / no keystore: nothing to forget
            logger.debug("No keystore master key removed (%s)", type(e).__name__)
    try:
        os.remove(os.path.expanduser(key_path))
    except OSError:
        pass
