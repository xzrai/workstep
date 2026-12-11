"""Repository health guard: personal home paths must not enter tracked sources."""
import unittest

from scripts.check_repository_health import find_personal_home_users, find_public_ip_leaks

MAC_HOME = "/Users/"
LINUX_HOME = "/home/"
WIN_HOME = "C:/Users/"
PERSON = "some" + "one"


class PersonalHomePathTests(unittest.TestCase):
    def test_generic_fixture_users_pass(self):
        text = f"{MAC_HOME}example/app {LINUX_HOME}demo/.qoder {MAC_HOME}me/proj"
        self.assertEqual(find_personal_home_users(text), [])

    def test_real_macos_user_is_flagged(self):
        self.assertEqual(find_personal_home_users(f"path = '{MAC_HOME}{PERSON}/Desktop'"), [PERSON])

    def test_real_linux_and_windows_users_are_flagged(self):
        text = f"{LINUX_HOME}{PERSON}/project and {WIN_HOME}{PERSON}/project"
        self.assertEqual(find_personal_home_users(text), [PERSON])

    def test_dot_directories_are_ignored(self):
        self.assertEqual(find_personal_home_users(f"{LINUX_HOME}.workstep/data"), [])


def _ipv4(*parts):
    return ".".join(str(part) for part in parts)


class PublicIpLeakTests(unittest.TestCase):
    def test_real_public_ipv4_is_flagged_with_line(self):
        real = _ipv4(203, 0, 114, 9)  # global, outside documentation ranges
        self.assertEqual(find_public_ip_leaks(f"host = '{real}'\n"), [(1, real)])

    def test_documentation_and_private_ipv4_pass(self):
        text = " ".join(
            [
                _ipv4(198, 51, 100, 20),
                _ipv4(192, 0, 2, 8),
                _ipv4(203, 0, 113, 7),
                _ipv4(192, 168, 100, 21),
                _ipv4(10, 200, 0, 2),
                _ipv4(127, 0, 0, 1),
            ]
        )
        self.assertEqual(find_public_ip_leaks(text), [])

    def test_shared_infrastructure_and_versions_pass(self):
        text = f"dns {_ipv4(8, 8, 8, 8)} stun {_ipv4(3, 22, 142, 132)} Chrome/120.0.0.0"
        self.assertEqual(find_public_ip_leaks(text), [])

    def test_real_public_ipv6_is_flagged(self):
        real = ":".join(["2001", "4860", "4860", "", "8888"])
        leaks = find_public_ip_leaks(f"addr {real}\n")
        self.assertEqual(len(leaks), 1)
        self.assertEqual(leaks[0][0], 1)

    def test_documentation_and_local_ipv6_pass(self):
        text = " ".join(["2001:db8:3::1", "::1", "fe80::1", "fd00::2", "240e:1234::1"])
        self.assertEqual(find_public_ip_leaks(text), [])


if __name__ == "__main__":
    unittest.main()
