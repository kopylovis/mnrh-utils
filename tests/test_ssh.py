import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh"))
argv, sys.argv = sys.argv, sys.argv[:1]
import ssh
sys.argv = argv


class SshTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def keygen(self, passphrase):
        key = self.root / "id_ed25519"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-C", "t", "-f", key], check=True)
        return str(key)

    def test_empty_fingerprint_is_not_in_agent(self):
        agent = "256 SHA256:abc t (ED25519)"
        with patch.object(ssh, "run", side_effect=lambda cmd: agent if cmd[0] == "ssh-add" else ""):
            self.assertFalse(ssh.in_agent(str(self.root / "missing.pub")))

    def test_restores_pub_of_encrypted_key(self):
        key = self.keygen("secret")
        pub = Path(key + ".pub")
        original = pub.read_text().split()[:2]
        pub.unlink()
        with redirect_stdout(io.StringIO()):
            ssh.ensure_pub(key, str(pub))
        self.assertEqual(pub.read_text().split()[:2], original)

    def test_keychain_refusal_drops_random_passphrase(self):
        key = self.keygen("random-pass")
        real = ssh.sh

        def fake(cmd, **kw):
            return (1, "refused") if cmd[0] == "ssh-add" else real(cmd, **kw)

        with patch.object(ssh, "sh", side_effect=fake), redirect_stdout(io.StringIO()) as out:
            ssh.add_to_keychain(key, "random-pass")
        self.assertFalse(ssh.encrypted(key))
        self.assertIn("без пароля", out.getvalue())

    def test_allowed_signer_starts_on_new_line(self):
        allowed = self.root / "allowed_signers"
        allowed.write_text("a@b ssh-ed25519 AAAA")
        pub = self.root / "k.pub"
        pub.write_text("ssh-ed25519 BBBB comment\n")
        with patch.object(ssh, "ALLOWED", str(allowed)), patch.object(ssh, "run", return_value="me@x\n"):
            ssh.add_allowed_signer(str(pub))
        self.assertEqual(allowed.read_text(), "a@b ssh-ed25519 AAAA\nme@x ssh-ed25519 BBBB\n")


if __name__ == "__main__":
    unittest.main()
