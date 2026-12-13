from __future__ import annotations

import base64
import ctypes
import json
import os
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from oilwatch import secretstore
from oilwatch.config import CHECKOUT_ROOT
from oilwatch.credentials import (
    ENVELOPE_FORMAT,
    ENVELOPE_KEY,
    CredentialManager,
    CredentialStoreUnreadable,
    get_credential_manager,
    get_supplier_credentials,
    store_supplier_credentials,
)


def fake_protect(data: bytes) -> bytes:
    return b"FAKE:" + data[::-1]


def fake_unprotect(data: bytes) -> bytes:
    if not data.startswith(b"FAKE:"):
        raise OSError("not a fake blob")
    return data[5:][::-1]


class EncryptionAtRestTests(unittest.TestCase):
    """The credential file is encrypted at rest; legacy files still load."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "supplier_credentials.json"
        for patcher in (
            patch("oilwatch.credentials.secretstore.available", return_value=True),
            patch("oilwatch.credentials.secretstore.protect", side_effect=fake_protect),
            patch("oilwatch.credentials.secretstore.unprotect", side_effect=fake_unprotect),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_save_writes_an_encrypted_envelope(self) -> None:
        manager = CredentialManager(self.path)
        manager.set_credentials("scottish_fuels", "hunter2")

        raw = self.path.read_text(encoding="utf-8")
        stored = json.loads(raw)
        self.assertEqual(stored[ENVELOPE_KEY], ENVELOPE_FORMAT)
        self.assertIn("blob", stored)
        self.assertNotIn("hunter2", raw, "the password must not appear in the file")
        self.assertTrue(manager.is_encrypted)

    def test_round_trip_through_the_file(self) -> None:
        CredentialManager(self.path).set_credentials("scottish_fuels", "hunter2")
        reopened = CredentialManager(self.path)
        creds = reopened.get_credentials("scottish_fuels")
        assert creds is not None
        self.assertEqual(creds["password"], "hunter2")
        self.assertTrue(reopened.is_encrypted)

    def test_legacy_plaintext_still_loads(self) -> None:
        self.path.write_text(
            json.dumps(
                {
                    "email": "owner@example.com",
                    "credentials": {
                        "valueoils": {"email": "owner@example.com", "password": "plain"}
                    },
                }
            ),
            encoding="utf-8",
        )
        manager = CredentialManager(self.path)
        creds = manager.get_credentials("valueoils")
        assert creds is not None
        self.assertEqual(creds["password"], "plain")
        self.assertFalse(manager.is_encrypted)

    def test_a_legacy_file_is_rewritten_encrypted_on_the_next_save(self) -> None:
        """Upgrading the format is a side effect of saving, not a command.

        ``resave()`` existed only to do this, had no caller, and its advertised
        upgrade already happens on any save — so this pins the upgrade itself,
        through the path that actually runs.
        """
        self.path.write_text(
            json.dumps({"credentials": {"valueoils": {"password": "plain"}}}), encoding="utf-8"
        )
        manager = CredentialManager(self.path)
        self.assertFalse(manager.is_encrypted)

        manager.set_credentials("oilfast", "hunter3")

        reopened = CredentialManager(self.path)
        self.assertTrue(reopened.is_encrypted)
        creds = reopened.get_credentials("valueoils")
        assert creds is not None
        self.assertEqual(creds["password"], "plain")

    def test_undecryptable_blob_reports_instead_of_crashing(self) -> None:
        """A file from another machine or Windows account must not crash the CLI."""
        blob = base64.b64encode(b"not-a-fake-blob").decode("ascii")
        self.path.write_text(
            json.dumps({ENVELOPE_KEY: ENVELOPE_FORMAT, "blob": blob}), encoding="utf-8"
        )

        manager = CredentialManager(self.path)
        self.assertIsNotNone(manager.load_error)
        self.assertIsNone(manager.get_credentials("valueoils"))

    def test_falls_back_to_plaintext_when_dpapi_unavailable(self) -> None:
        """No key store means plain text - said out loud, and owner-only on POSIX.

        Refusing would lock the connectors out of the accounts they sign in with,
        so the fallback is deliberate. An unencrypted secret that lands with no
        notice is the other failure, so it is named in the log; and the atomic
        write goes through ``mkstemp``, whose 0600 survives ``os.replace``, which
        is the protection the file actually has on a box without DPAPI.
        """
        with (
            patch("oilwatch.credentials.secretstore.available", return_value=False),
            self.assertLogs("oilwatch.credentials", level="WARNING") as captured,
        ):
            manager = CredentialManager(self.path)
            manager.set_credentials("valueoils", "plain")
        self.assertFalse(manager.is_encrypted)
        self.assertIn("plain", self.path.read_text(encoding="utf-8"))
        self.assertIn("unencrypted", "\n".join(captured.output))
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_no_leftover_temp_file_beside_the_store(self) -> None:
        """The write goes through a temp file, and the temp file must not stay.

        Nothing should be left in ``config/`` for the next reader — or the next
        ``git status`` — to trip over.
        """
        CredentialManager(self.path).set_credentials("valueoils", "hunter2")

        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), [self.path.name])


class _FakeCrypt32:
    """The two-call contract ``secretstore`` asks of ``ctypes.windll``.

    The real API is "fill an output blob", which ctypes cannot express in a fake;
    what is modelled instead is exactly what the code takes from it — a boolean
    success and an output blob — plus a record of the arguments, so a case can say
    what was passed rather than only that nothing raised. ``output`` is handed back
    as ciphertext, so a round trip proves the buffer path, not a no-op.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.succeeds = True
        self.output = b"encrypted-for-this-user"

    def _record(self, function: str):
        def call(*args):
            self.calls.append((function, args))
            if not self.succeeds:
                return False
            out_blob = args[-1]._obj
            cipher = secretstore._blob_from_bytes(self.output)
            out_blob.cbData = cipher.cbData
            out_blob.pbData = cipher.pbData
            return True

        return call

    def __getattr__(self, name: str):
        if name in {"CryptProtectData", "CryptUnprotectData"}:
            return self._record(name)
        raise AttributeError(name)


class DpapiWalkTests(unittest.TestCase):
    """Every line of the DPAPI walk, run on this box rather than on Windows only.

    These were two cases carrying ``@unittest.skipUnless(secretstore.available())``,
    so on Linux — where the app now runs — they checked nothing: coverage measured
    68% of ``secretstore.py`` missing, both failure branches and the buffer
    handshake among it. What is faked is ``ctypes.windll`` inside the module's own
    ``ctypes``, so ``available`` keeps answering for the real platform and the code
    between ``available()`` and the call is the code that ships.
    """

    def setUp(self) -> None:
        self.crypt32 = _FakeCrypt32()
        self.freed: list[bytes] = []
        patcher = patch.object(
            secretstore.ctypes,
            "windll",
            _Windll(self.crypt32, local_free=self._record_free),
            create=True,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        availability = patch.object(secretstore, "available", return_value=True)
        availability.start()
        self.addCleanup(availability.stop)

    def _record_free(self, pointer) -> None:
        # kernel32.LocalFree receives the pointer DPAPI allocated; the bytes behind
        # it are what unprotect handed back, so recording them proves the free took
        # the returned blob rather than a copy or a NULL.
        self.freed.append(ctypes.string_at(pointer))

    def test_protect_asks_for_a_silent_call_and_passes_the_secret(self) -> None:
        """A prompt would hang an unattended run, and the secret must actually cross."""
        secret = b'{"credentials": {"valueoils": {"password": "hunter2"}}}'

        self.assertEqual(secretstore.protect(secret), b"encrypted-for-this-user")

        ((function, args),) = self.crypt32.calls
        self.assertEqual(function, "CryptProtectData")
        self.assertEqual(args[-2], secretstore.CRYPTPROTECT_UI_FORBIDDEN)
        passed = ctypes.string_at(args[0]._obj.pbData, args[0]._obj.cbData)
        self.assertEqual(passed, secret, "the plaintext never reached crypt32")

    def test_unprotect_returns_the_decrypted_bytes_and_frees_the_blob(self) -> None:
        """DPAPI allocates the result, so the free is part of the contract, not tidying."""
        self.assertEqual(secretstore.unprotect(b"ciphertext"), b"encrypted-for-this-user")

        self.assertEqual(
            self.freed, [b"encrypted-for-this-user"], "the returned blob was not freed"
        )

    def test_a_failed_protect_call_is_an_error_naming_the_windows_code(self) -> None:
        """A save that silently wrote plaintext would call a broken DPAPI a success."""
        self.crypt32.succeeds = False
        with (
            patch.object(secretstore.ctypes, "get_last_error", return_value=13, create=True),
            self.assertRaises(OSError) as caught,
        ):
            secretstore.protect(b"secret")
        self.assertEqual(caught.exception.args, (13, "CryptProtectData failed"))

    def test_a_failed_unprotect_call_is_an_error_naming_the_windows_code(self) -> None:
        self.crypt32.succeeds = False
        with (
            patch.object(secretstore.ctypes, "get_last_error", return_value=13, create=True),
            self.assertRaises(OSError) as caught,
        ):
            secretstore.unprotect(b"ciphertext")
        self.assertEqual(caught.exception.args, (13, "CryptUnprotectData failed"))


class _Windll:
    """``ctypes.windll`` with crypt32 and a recording kernel32.LocalFree."""

    def __init__(self, crypt32: _FakeCrypt32, *, local_free) -> None:
        self.crypt32 = crypt32
        self.kernel32 = types.SimpleNamespace(LocalFree=local_free)


class KeyStoreAvailabilityTests(unittest.TestCase):
    """What ``available`` says, on either platform, without a skip."""

    def test_only_windows_can_reach_dpapi(self) -> None:
        with patch.object(secretstore.sys, "platform", "linux"):
            self.assertFalse(secretstore.available())

    def test_windows_with_the_dll_api_is_available(self) -> None:
        """The positive half of the gate: the platform alone is not enough, nor too much."""
        with (
            patch.object(secretstore.sys, "platform", "win32"),
            patch.object(secretstore.ctypes, "windll", types.SimpleNamespace(), create=True),
        ):
            self.assertTrue(secretstore.available())

    def test_protect_refuses_where_there_is_no_key_store(self) -> None:
        with (
            patch.object(secretstore, "available", return_value=False),
            self.assertRaises(OSError) as caught,
        ):
            secretstore.protect(b"secret")
        self.assertIn("only available on Windows", str(caught.exception))

    def test_unprotect_refuses_where_there_is_no_key_store(self) -> None:
        with (
            patch.object(secretstore, "available", return_value=False),
            self.assertRaises(OSError) as caught,
        ):
            secretstore.unprotect(b"ciphertext")
        self.assertIn("only available on Windows", str(caught.exception))


class LoadFailureTests(unittest.TestCase):
    """A credentials file that cannot be read or parsed must not crash the CLI.

    Reporting instead of crashing is only half of it: the *other* half is not
    writing over it. A file that reads as an empty store is one the quote path
    answers by generating a fresh password, which is how a store that merely
    got truncated turns into a supplier account whose password no longer
    matches what is on disk.
    """

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "supplier_credentials.json"

    def test_an_unreadable_file_is_reported(self) -> None:
        self.path.mkdir()  # reading a directory is an OSError, as a locked file is

        manager = CredentialManager(self.path, encrypt=False)

        error = manager.load_error
        assert error is not None, "an unreadable file should be reported"
        self.assertIn("could not read", error)
        self.assertEqual(manager.list_suppliers(), [])

    def test_a_corrupt_file_is_reported_rather_than_read_as_empty(self) -> None:
        for content, expected in (
            ("this is not json", "could not parse"),
            ('["not", "an", "object"]', "not a credentials store"),
        ):
            with self.subTest(content=content):
                self.path.write_text(content, encoding="utf-8")

                manager = CredentialManager(self.path, encrypt=False)

                # Readable as "nothing here" for every caller that only asks for
                # a credential, so the CLI still runs...
                self.assertEqual(manager.list_suppliers(), [])
                self.assertIsNone(manager.get_credentials("valueoils"))
                # ...and unmistakable for the one that decides whether to write.
                error = manager.load_error
                assert error is not None, "a corrupt store must say so"
                self.assertIn(expected, error)

    def test_a_store_that_could_not_be_read_is_never_written_over(self) -> None:
        """The write is what turns a readable-in-principle file into a lost one.

        The file may hold the other suppliers' accounts, and the entry this
        process would write is a password generated seconds ago for one of them.
        Refusing keeps the original bytes for whoever can repair them.
        """
        original = '{"credentials": {"valueoils": {"password": "hun'
        self.path.write_text(original, encoding="utf-8")
        manager = CredentialManager(self.path, encrypt=False)

        with self.assertRaises(CredentialStoreUnreadable) as raised:
            manager.set_credentials("valueoils", "a-freshly-generated-one")

        self.assertIn("refusing to write", str(raised.exception))
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)


class ManagerApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "supplier_credentials.json"
        self.manager = CredentialManager(self.path, encrypt=False)

    def test_a_generated_password_is_stored_and_returned(self) -> None:
        password = self.manager.generate_and_store_password("scottish_fuels", "Scottish Fuels")

        prefix, _, random_part = password.partition("!")
        self.assertEqual(prefix.lower(), "scottishfuels")
        self.assertEqual(len(random_part), 8)
        stored = self.manager.get_credentials("scottish_fuels")
        assert stored is not None
        self.assertEqual(stored["password"], password)

    def test_created_at_is_a_real_timestamp(self) -> None:
        """A field named created_at must hold a time, not a random token.

        It used to be ``secrets.token_hex(8)``, which nothing could read a
        creation time out of.
        """
        self.manager.set_credentials("valueoils", "hunter2")

        saved = json.loads(self.path.read_text(encoding="utf-8"))["credentials"]
        # Raises ValueError if it is not an ISO-8601 timestamp.
        self.assertIsInstance(datetime.fromisoformat(saved["valueoils"]["created_at"]), datetime)

    def test_list_and_has_credentials(self) -> None:
        self.assertFalse(self.manager.has_credentials("valueoils"))
        self.assertEqual(self.manager.list_suppliers(), [])

        self.manager.set_credentials("valueoils", "hunter2")

        self.assertTrue(self.manager.has_credentials("valueoils"))
        self.assertEqual(self.manager.list_suppliers(), ["valueoils"])

    def test_the_default_store_does_not_follow_the_working_directory(self) -> None:
        """A spawned process does not inherit the repository as its cwd.

        A cwd-relative store made an MCP-spawned quote run miss the saved
        account and generate a new password into the wrong directory instead of
        signing in with the one it had.
        """
        decoy = tempfile.TemporaryDirectory()
        self.addCleanup(decoy.cleanup)
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(decoy.name)

        with patch("oilwatch.credentials.secretstore.available", return_value=False):
            manager = CredentialManager()

        self.assertEqual(
            manager.config_path, CHECKOUT_ROOT / "config" / "supplier_credentials.json"
        )

    def test_the_module_wrappers_store_and_read_credentials(self) -> None:
        with patch("oilwatch.credentials._default_manager", self.manager):
            store_supplier_credentials(
                "valueoils", "hunter2", supplier_name="ValueOils", email="owner@example.test"
            )
            store_supplier_credentials("oilfast", "hunter3")

            stored = get_supplier_credentials("valueoils")
            plain = get_supplier_credentials("oilfast")

        self.assertEqual(stored, {"email": "owner@example.test", "password": "hunter2"})
        assert plain is not None
        self.assertEqual(plain["password"], "hunter3")
        # The supplier name is the only difference between the two calls; it is
        # kept as a note on the account.
        saved = json.loads(self.path.read_text(encoding="utf-8"))["credentials"]
        self.assertEqual(saved["valueoils"]["notes"], "Auto-generated for ValueOils")
        self.assertEqual(saved["oilfast"]["notes"], "")

    def test_the_default_manager_is_built_once(self) -> None:
        with (
            patch("oilwatch.credentials._default_manager", None),
            patch("oilwatch.credentials.CredentialManager") as manager_cls,
        ):
            first = get_credential_manager()
            second = get_credential_manager()

        manager_cls.assert_called_once_with()
        self.assertIs(first, second)
        self.assertIs(second, manager_cls.return_value)


if __name__ == "__main__":
    unittest.main()
