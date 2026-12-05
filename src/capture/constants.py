"""Centralised identifiers for the capture bridge.

Everything marked PLACEHOLDER is swapped when the extension is published
(EXTENSION_BRIDGE_PROTOCOL.md section 11, open question 1). Nothing here is a
secret: the Chromium dev ``key`` is a *public* key whose derived id is stable
for unpacked loads.
"""

HOST_NAME = "io.github.satwikbasu.ferry"
"""Native-messaging host name. Chrome allows lowercase letters, digits, '_' and
'.', not starting/ending with a dot and no '..'."""
HOST_DESCRIPTION = "Hands your YouTube Music sign-in to the Ferry app on this computer."
PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 1024 * 1024  # 1 MB, both directions and on IPC

# Hosts registered by earlier builds (before the rename to Ferry). Removed on
# startup by src/utils/carry_over.py; never registered again.
LEGACY_HOST_NAMES = ("com.playlist_migrator.capture",)

# --- Chromium family -------------------------------------------------------
# Public key for the extension manifest ("key" field) and the id Chromium
# derives from it (sha256 of the DER key, first 16 bytes, hex -> a..p). The
# key pins the id of a "Load unpacked" install of the Ferry Connector. The
# private half was discarded: it is only needed to sign a .crx, and the store
# signs uploads with its own key.
UNPACKED_EXTENSION_KEY = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA1c76U0/k6L7Eq16pSh7Z6fPNbYhPUBcB3Vya4Mvx"
    "FYjh+XmU6fQngUEGJwUNT8LSt8NtNssW5d+P2Kfik4MPVI2JzBLTA0ceu4iCfL88rEZynUeMEA1O71flUPKT"
    "4wPsCFIjaIVhOeeGgsN3pqz5jUPzwuaiNy4vxWgFSrN76iXW9f69PNCOM6aDkviGIbupdw+N1Syi0q1j3Lbg"
    "ZTuqCNmwH3ewJXWuGjTG7rZfWy76qfd2+K7bEd09fqF07kecbEP/ESh3gxQRwe7xHDfBdavQkRW+kurcS02N"
    "M4A8Yg2P7QPREuwtvFEnMV94m6x0Qyva262TMzveO0Hsqo1XHQIDAQAB"
)
UNPACKED_EXTENSION_ID = "bamfnfeochhdfijpkdkmbiddnndmhgif"
# PLACEHOLDER store ids, used only to build store links once
# EXTENSION_PUBLISHED is True. Not allowed by the host until they are real.
CHROME_WEB_STORE_ID = "a" * 32  # PLACEHOLDER
EDGE_ADDONS_ID = "b" * 32  # PLACEHOLDER

# --- Firefox (deferred: kept compiling, not offered) -----------------------
FIREFOX_GECKO_ID = "connector@ferry.satwikbasu"  # PLACEHOLDER until AMO

CHROMIUM_ALLOWED_EXTENSION_IDS = (UNPACKED_EXTENSION_ID,)
FIREFOX_ALLOWED_EXTENSIONS = (FIREFOX_GECKO_ID,)

# --- Files under ~/.ferry -------------------------------------
SESSION_FILE_NAME = "youtube_session.enc"
RUN_DIR_NAME = "run"
SOCKET_NAME = "capture.sock"
KEY_FILE_NAME = "capture.key"
INFO_FILE_NAME = "capture.json"
NATIVE_HOSTS_DIR_NAME = "native_hosts"

# --- Install path ------------------------------------------------------------
# False until the extension is listed in the stores. Meanwhile the app guides
# a "Load unpacked" install of the extension/ folder (its manifest "key" pins
# UNPACKED_EXTENSION_ID, which the native host allows), instead of
# sending people to store pages that don't exist yet. Firefox is hidden: an
# unsigned add-on only loads temporarily and is gone after a browser restart.
EXTENSION_PUBLISHED = False
